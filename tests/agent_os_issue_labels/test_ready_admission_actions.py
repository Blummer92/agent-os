"""Regression tests for the fixed Ready-for-Review admission consumer (#3446)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from scripts.agent_os_issue_labels import ready_admission_actions as ra
from scripts.agent_os_issue_labels.ready_for_review_admission import (
    evaluate_provisional_ready_reconciliation,
)

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
BODY = "Refs #3463. Distinct from #3446.\n"
PR = 3481


def transport(**overrides):
    value = {
        "status": "accepted",
        "reason": ra.READY_ADMISSION_REASON,
        "repository": REPO,
        "issue_number": 3446,
        "comment_id": 9001,
        "logical_trigger_id_or_none": "issue-comment-trigger:" + "1" * 64,
        "ready_admission_pr_number_or_none": PR,
        "ready_admission_head_sha_or_none": HEAD,
        "ready_admission_body_sha256_or_none": ra.body_revision(BODY),
    }
    value.update(overrides)
    return value



def test_parse_trigger_preserves_exact_accepted_identity():
    source = transport()
    trigger, refusal = ra.parse_trigger(source, repository=REPO)
    assert refusal is None
    assert trigger == ra.ReadyAdmissionTrigger(
        repository=REPO,
        issue_number=3446,
        comment_id=9001,
        logical_trigger_id=source["logical_trigger_id_or_none"],
        pr_number=PR,
        head_sha=HEAD,
        body_sha256=ra.body_revision(BODY),
    )


@pytest.mark.parametrize(
    "changes, refusal",
    [
        ({"status": "rejected"}, "transport-not-ready-admission"),
        ({"reason": "accepted-envelope"}, "transport-not-ready-admission"),
        ({"repository": "Blummer92/other"}, "repository-mismatch"),
        ({"ready_admission_pr_number_or_none": True}, "transport-malformed"),
        ({"ready_admission_pr_number_or_none": 0}, "transport-malformed"),
        ({"issue_number": True}, "transport-malformed"),
        ({"issue_number": None}, "transport-malformed"),
        ({"comment_id": True}, "transport-malformed"),
        ({"comment_id": None}, "transport-malformed"),
        ({"ready_admission_head_sha_or_none": "A" * 40}, "transport-malformed"),
        ({"ready_admission_head_sha_or_none": "a" * 39}, "transport-malformed"),
        ({"ready_admission_body_sha256_or_none": "Z" * 64}, "transport-malformed"),
        ({"ready_admission_body_sha256_or_none": "a" * 63}, "transport-malformed"),
        ({"logical_trigger_id_or_none": None}, "transport-malformed"),
        ({"logical_trigger_id_or_none": ""}, "transport-malformed"),
    ],
)
def test_parse_trigger_refuses_invalid_exact_fields_without_creating_identity(changes, refusal):
    trigger, reason = ra.parse_trigger(transport(**changes), repository=REPO)
    assert trigger is None
    assert reason == refusal


def test_parse_trigger_refuses_non_mapping_input():
    for malformed in (None, (), [], "", 3):
        assert ra.parse_trigger(malformed, repository=REPO) == (None, "transport-malformed")


def snapshot(**overrides):
    value = ra.PullRequestReadySnapshot(
        repository=REPO, pr_number=PR, state="open", draft=True, merged=False, head_sha=HEAD,
        title="#3463: routing", body=BODY, requested_changes=False, blocking_unresolved=0,
        focused_status="success", aggregate_status="skipped", validation_head_sha=HEAD)
    return replace(value, **overrides)


class Provider:
    def __init__(self, snap=None, error=None):
        self.snap, self.error, self.calls = snap, error, 0

    def read_pull_request(self, repository, pr_number):
        self.calls += 1
        if self.error:
            raise self.error
        return self.snap


def run(t=None, snap=None, error=None):
    return ra.consume_ready_admission_envelope(transport() if t is None else t, repository=REPO,
                                       provider=Provider(snap or snapshot(), error))


@pytest.mark.parametrize("snap", [snapshot(), snapshot(body=BODY + "edited")])
def test_transport_compatibility_alias_preserves_receipt_and_reasons(snap):
    assert ra.evaluate_ready_admission is ra.consume_ready_admission_envelope
    old = ra.evaluate_ready_admission(transport(), repository=REPO, provider=Provider(snap))
    new = ra.consume_ready_admission_envelope(transport(), repository=REPO, provider=Provider(snap))
    assert old == new
    assert old["ready_for_review_authorized"] is False


def assert_non_authorizing(receipt):
    for flag in ("ready_for_review_authorized", "merge_authorized", "issue_closure_authorized",
                 "workflow_authorized", "protected_setting_authorized", "production_authorized",
                 "external_system_write_authorized", "side_effects_performed"):
        assert receipt[flag] is False


def test_eligible_provisional_ready_admission_is_bound_and_reversible():
    receipt = run()
    assert receipt["transition_admissible"] is True
    assert receipt["provisional_ready"] is True
    assert receipt["rollback_to_draft_required"] is True
    assert receipt["reason_codes"] == ["provisional-ready-aggregate-trigger-admitted"]
    assert receipt["expected_head_sha"] == receipt["observed_head_sha"] == HEAD
    assert receipt["observed_body_sha256"] == ra.body_revision(BODY)
    assert_non_authorizing(receipt)
    json.dumps(receipt)


def test_exact_head_green_aggregate_is_ordinary_ready():
    receipt = run(snap=snapshot(aggregate_status="success"))
    assert receipt["transition_admissible"] is True
    assert receipt["provisional_ready"] is False
    assert receipt["rollback_to_draft_required"] is False


def test_stale_head_refused():
    receipt = run(snap=snapshot(head_sha="b" * 40, validation_head_sha="b" * 40))
    assert receipt["transition_admissible"] is False
    assert "stale-head" in receipt["reason_codes"]


def test_stale_body_refused():
    receipt = run(snap=snapshot(body=BODY + "edited"))
    assert receipt["transition_admissible"] is False
    assert "stale-body-revision" in receipt["reason_codes"]


@pytest.mark.parametrize("body", ["Closes #2880", "fixes #1", "Resolves https://github.com/Blummer92/agent-os/issues/7"], ids=["closes","fixes","resolves-url"])
def test_unauthorized_closing_reference_refused(body):
    receipt = run(t=transport(ready_admission_body_sha256_or_none=ra.body_revision(body)), snap=snapshot(body=body))
    assert receipt["transition_admissible"] is False
    assert "unauthorized-closing-reference" in receipt["reason_codes"]


def test_canonical_qualified_closing_reference_fails_closed_as_unauthorized():
    # Before #3590 the detector raised on this body and the action reported
    # pr-evidence-invalid; it now parses it and refuses on the contract reason.
    body = "Resolves Blummer92/agent-os#7"
    receipt = run(t=transport(ready_admission_body_sha256_or_none=ra.body_revision(body)), snap=snapshot(body=body))
    assert receipt["transition_admissible"] is False
    assert "unauthorized-closing-reference" in receipt["reason_codes"]
    assert "pr-evidence-invalid" not in receipt["reason_codes"]


def test_review_blockers_refused():
    assert "requested-changes-unresolved" in run(snap=snapshot(requested_changes=True))["reason_codes"]
    assert "blocking-review-conversation-unresolved" in run(snap=snapshot(blocking_unresolved=2))["reason_codes"]


def test_failed_or_missing_validation_refused_and_manual_review_pr_stays_blocked():
    failed = run(snap=snapshot(focused_status="failure"))
    assert failed["transition_admissible"] is False
    assert "focused-validation-not-green" in failed["reason_codes"]
    failing_aggregate = run(snap=snapshot(aggregate_status="failure"))
    assert failing_aggregate["transition_admissible"] is False
    assert "authoritative-aggregate-not-green" in failing_aggregate["reason_codes"]


def test_already_ready_or_merged_pr_refused():
    assert "pr-not-draft" in run(snap=snapshot(draft=False))["reason_codes"]
    assert "pr-not-draft" in run(snap=snapshot(merged=True, state="closed"))["reason_codes"]


def test_wrong_repository_or_pr_identity_refused():
    assert "repository-mismatch" in run(snap=snapshot(repository="Blummer92/other"))["reason_codes"]
    assert "pr-identity-mismatch" in run(snap=snapshot(pr_number=PR + 1))["reason_codes"]
    other = ra.evaluate_ready_admission(transport(repository="Blummer92/other"), repository=REPO,
                                        provider=Provider(snapshot()))
    assert other["transition_admissible"] is False
    assert other["reason_codes"] == ["repository-mismatch"]


@pytest.mark.parametrize("bad", [
    None, [], "x", {},
    transport(status="blocked"),
    transport(reason="accepted-envelope"),
    transport(ready_admission_pr_number_or_none=True),
    transport(ready_admission_pr_number_or_none=0),
    transport(ready_admission_head_sha_or_none="A" * 40),
    transport(ready_admission_head_sha_or_none="a" * 39),
    transport(ready_admission_body_sha256_or_none="z" * 64),
    transport(logical_trigger_id_or_none=None),
])
def test_forged_or_malformed_transport_never_reads_github(bad):
    provider = Provider(snapshot())
    receipt = ra.evaluate_ready_admission(bad, repository=REPO, provider=provider)
    assert receipt["transition_admissible"] is False
    assert provider.calls == 0
    assert_non_authorizing(receipt)


def test_unavailable_or_invalid_evidence_fails_closed():
    assert run(error=RuntimeError("boom"))["reason_codes"] == ["pr-evidence-unavailable"]
    assert "validation-status-uninterpretable" in run(snap=snapshot(aggregate_status="weird"))["reason_codes"]


# ---- host-side consumption gate -------------------------------------------------

TRIGGER_ID = transport()["logical_trigger_id_or_none"]


def verify(receipt, **overrides):
    kwargs = dict(repository=REPO, pr_number=PR, expected_trigger_id=TRIGGER_ID,
                  current_head_sha=HEAD, current_body=BODY, fresh_snapshot=snapshot())
    kwargs.update(overrides)
    return ra.verify_ready_admission_receipt(receipt, **kwargs)


def test_receipt_flag_vocabulary_is_identical_in_issuer_and_verifier():
    receipt = run()
    assert all(receipt[name] is False for name in ra._NON_AUTHORIZING_FLAGS)
    assert set(ra._NON_AUTHORIZING_FLAGS) == {
        "ready_for_review_authorized", "merge_authorized",
        "issue_closure_authorized", "workflow_authorized",
        "protected_setting_authorized", "production_authorized",
        "external_system_write_authorized", "side_effects_performed",
    }
    assert verify(receipt) == (True, ())
    for name in ra._NON_AUTHORIZING_FLAGS:
        malformed = dict(receipt, **{name: True})
        assert "receipt-malformed" in verify(malformed)[1]


def test_host_accepts_only_fresh_matching_admitting_receipt():
    assert verify(run()) == (True, ())


def test_host_rejects_missing_forged_stale_duplicate_and_non_admitting_receipts():
    receipt = run()
    assert verify(None) == (False, ("receipt-missing",))
    forged = dict(receipt, transition_admissible=True, reason_codes=["x"])
    assert "receipt-forged" in verify(forged)[1]
    authority = dict(receipt, merge_authorized=True)
    assert "receipt-malformed" in verify(authority)[1]
    assert "receipt-stale-head" in verify(receipt, current_head_sha="b" * 40)[1]
    assert "receipt-stale-body" in verify(receipt, current_body=BODY + "edit")[1]
    assert "receipt-duplicate" in verify(receipt, consumed_receipt_ids=frozenset({receipt["receipt_id"]}))[1]
    assert "receipt-identity-mismatch" in verify(receipt, pr_number=PR + 1)[1]
    assert "receipt-trigger-mismatch" in verify(receipt, expected_trigger_id="other")[1]
    refused = run(snap=snapshot(body=BODY + "edited"))
    assert verify(refused, current_body=BODY + "edited")[0] is False


def test_host_rejects_non_admitting_receipt_with_only_receipt_not_admitting():
    # Isolated regression for the receipt-not-admitting safeguard (#3446):
    # an otherwise valid receipt whose only defect is transition_admissible=False
    # must be refused for exactly that reason, not by an unrelated refusal.
    # The pre-existing refused-receipt case also carries a stale body, so it
    # cannot detect removal of this safeguard on its own.
    receipt = run()
    assert verify(receipt) == (True, ())
    non_admitting = dict(receipt, transition_admissible=False)
    core = {k: v for k, v in non_admitting.items()
            if k not in {"receipt_id", "ready_for_review_authorized", "merge_authorized",
                         "issue_closure_authorized", "workflow_authorized",
                         "protected_setting_authorized", "production_authorized",
                         "external_system_write_authorized", "side_effects_performed"}}
    non_admitting["receipt_id"] = "ready-admission-receipt:" + hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert verify(non_admitting) == (False, ("receipt-not-admitting",))


def _remint(receipt, **changes):
    minted = dict(receipt, **changes)
    core = {k: minted[k] for k in minted
            if k not in {"receipt_id", "ready_for_review_authorized", "merge_authorized",
                         "issue_closure_authorized", "workflow_authorized",
                         "protected_setting_authorized", "production_authorized",
                         "external_system_write_authorized", "side_effects_performed"}}
    minted["receipt_id"] = "ready-admission-receipt:" + hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return minted


def test_host_recompute_refuses_self_minted_self_consistent_receipt():
    # SC-11 H-1 regression: the receipt id is an unkeyed hash, so a caller
    # can mint a self-consistent admitting receipt. Closure-style recompute
    # from fresh evidence must refuse every field the canonical evaluator
    # would not emit from that evidence.
    receipt = run()
    assert verify(receipt) == (True, ())
    for changes in (
        {"focused_status": "failure", "aggregate_status": "failure",
         "reason_codes": ["self-minted"]},
        {"aggregate_status": "success", "provisional_ready": False,
         "rollback_to_draft_required": False,
         "reason_codes": ["draft-final-candidate-ready-converged"],
         "next_action": "perform-ready-for-review-at-exact-head"},
        {"reason_codes": ["provisional-ready-aggregate-trigger-admitted", "extra"]},
        {"next_action": "perform-ready-for-review-at-exact-head"},
        {"provisional_ready": False, "rollback_to_draft_required": False},
    ):
        ok, reasons = verify(_remint(receipt, **changes))
        assert ok is False, changes
        assert "receipt-recompute-mismatch" in reasons, changes
        assert "receipt-forged" not in reasons, changes  # hash is self-consistent


def test_host_recompute_refuses_extra_key_and_missing_evidence():
    receipt = run()
    extra = _remint(receipt, host_note="trust me")
    ok, reasons = verify(extra)
    assert ok is False and "receipt-malformed" in reasons
    ok, reasons = verify(receipt, fresh_snapshot=None)
    assert (ok, reasons) == (False, ("receipt-evidence-invalid",))
    ok, reasons = verify(receipt, fresh_snapshot=snapshot(pr_number=PR + 1))
    assert ok is False and "receipt-evidence-invalid" in reasons
    ok, reasons = verify(receipt, fresh_snapshot=snapshot(blocking_unresolved=True))
    assert ok is False and "receipt-evidence-invalid" in reasons


def test_host_recompute_refuses_when_fresh_evidence_no_longer_admits():
    # Genuine receipt, drifted evidence: each blocker that appeared after
    # production must refuse, including title closing references the old
    # self-consistency gate never rechecked.
    receipt = run()
    for snap in (
        snapshot(requested_changes=True),
        snapshot(blocking_unresolved=1),
        snapshot(draft=False),
        snapshot(merged=True, state="closed"),
        snapshot(title="Closes #2880"),
        snapshot(focused_status="failure"),
        snapshot(aggregate_status="failure"),
        snapshot(validation_head_sha="b" * 40),
    ):
        ok, reasons = verify(receipt, fresh_snapshot=snap)
        assert ok is False, snap
        assert "receipt-evidence-not-admitting" in reasons, snap
        assert "receipt-recompute-mismatch" in reasons, snap


def test_host_recompute_refuses_invalid_binding_inputs():
    # Review F-1: binding forms parse_trigger would never accept (empty or
    # non-string trigger id, malformed repository/head) must not verify
    # even with a matching minted receipt and honest admitting evidence.
    receipt = run()
    for overrides in (
        {"expected_trigger_id": ""},
        {"expected_trigger_id": None},
        {"expected_trigger_id": 123},
        {"repository": "a/b/c"},
        {"repository": "a /b"},
        {"repository": 5},
        {"current_head_sha": "A" * 40},
        {"pr_number": True},
    ):
        ok, reasons = verify(_remint(receipt), **overrides)
        assert ok is False, overrides
        assert reasons == ("receipt-evidence-invalid",), overrides


def test_host_recompute_genuine_final_candidate_receipt_accepts():
    receipt = run(snap=snapshot(aggregate_status="success"))
    assert verify(receipt, fresh_snapshot=snapshot(aggregate_status="success")) == (True, ())
    # Status progression since production is drift: re-request, never guess.
    ok, reasons = verify(run(), fresh_snapshot=snapshot(aggregate_status="success"))
    assert ok is False and "receipt-recompute-mismatch" in reasons


def test_provisional_ready_failure_requires_rollback_to_draft():
    failed = evaluate_provisional_ready_reconciliation(
        repository=REPO, pr_number=PR, pr_lifecycle_state="ready", expected_head_sha=HEAD,
        observed_head_sha=HEAD, validation_head_sha=HEAD, aggregate_status="failure")
    assert failed.rollback_to_draft_required is True
    unavailable = evaluate_provisional_ready_reconciliation(
        repository=REPO, pr_number=PR, pr_lifecycle_state="ready", expected_head_sha=HEAD,
        observed_head_sha=HEAD, validation_head_sha=HEAD, aggregate_status="pending")
    assert unavailable.rollback_to_draft_required is True


def test_repeated_identical_request_yields_identical_receipt_id():
    assert run()["receipt_id"] == run()["receipt_id"]


def test_main_writes_receipt_and_fails_closed_without_github_client(tmp_path, monkeypatch):
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    source, out = tmp_path / "transport.json", tmp_path / "receipt.json"
    source.write_text(json.dumps(transport()), encoding="utf-8")
    assert ra.main(["--transport", str(source), "--repository", REPO, "--output", str(out)]) == 0
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert receipt["transition_admissible"] is False
    assert receipt["reason_codes"] == ["pr-evidence-unavailable"]


def test_pygithub_provider_maps_evidence_read_only():
    class Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    commit = Obj(
        get_check_runs=lambda: [Obj(id=11, name=ra.FOCUSED_CHECK_NAME, status="completed", conclusion="success"),
                                Obj(id=12, name=ra.AGGREGATE_JOB_NAME, status="completed", conclusion="skipped")],
        get_statuses=lambda: [])
    pr = Obj(head=Obj(sha=HEAD), draft=True, state="open", merged=False, title="t", body=BODY,
             get_reviews=lambda: [Obj(state="CHANGES_REQUESTED", user=Obj(login="r"))])
    repo = Obj(get_pull=lambda n: pr, get_commit=lambda sha: commit)

    class Requester:
        def graphql_query(self, query, variables):
            assert "mutation" not in query
            return {}, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False},
                "nodes": [{"isResolved": False, "isOutdated": False}, {"isResolved": True, "isOutdated": False}]}}}}}

    client = Obj(get_repo=lambda name: repo, requester=Requester())
    snap = ra.PyGithubReadyAdmissionProvider(client).read_pull_request(REPO, PR)
    assert (snap.focused_status, snap.aggregate_status) == ("success", "skipped")
    assert snap.requested_changes is True and snap.blocking_unresolved == 1
    assert snap.validation_head_sha == HEAD


# --- #3446 / #3587: aggregate evidence is the authoritative status only --------


class _Run:
    def __init__(self, run_id, name, conclusion, status="completed"):
        self.id, self.name, self.conclusion, self.status = run_id, name, conclusion, status


def _plan(run_id, conclusion, status="completed"):
    return _Run(run_id, ra.FOCUSED_CHECK_NAME, conclusion, status)


def _job(run_id, conclusion, status="completed"):
    return _Run(run_id, ra.AGGREGATE_JOB_NAME, conclusion, status)


def _status(status_id, state, context=ra.AGGREGATE_CONTEXT):
    # Created by the source the identity contract binds in this phase.
    from scripts.agent_os_aggregate_gate import AUTHORITATIVE_PUBLISHER as source

    return {"id": status_id, "context": context, "state": state,
            "creator": {"login": source.login, "id": source.user_id}}


@pytest.mark.parametrize(
    ("runs", "statuses", "expected_aggregate"),
    [
        # Authoritative status governs; the newest status wins (#2761).
        ([_job(1, "skipped")], [_status(5, "success")], "success"),
        ([_job(1, "success")], [_status(5, "success"), _status(6, "failure")], "failure"),
        ([], [_status(6, "success"), _status(5, "pending")], "success"),
        ([], [_status(5, "pending")], "pending"),
        ([], [_status(5, "error")], "failure"),
        # A non-authoritative aggregate job success is never success evidence.
        ([_job(1, "success")], [], "missing"),
        ([_job(1, "success")], [_status(5, "success", context="other/context")], "missing"),
        # Non-success job states still surface so the evaluator fails closed.
        ([_job(1, "failure")], [], "failure"),
        ([_job(1, None, status="in_progress")], [], "pending"),
        ([_job(1, "skipped")], [], "skipped"),
        ([], [], "missing"),
        # QA findings: unknown newest state and unorderable ids fail closed.
        ([], [_status(2, "weird"), _status(1, "success")], "failure"),
        ([], [{"id": None, "context": ra.AGGREGATE_CONTEXT, "state": "success"}], "failure"),
        ([], [{"id": True, "context": ra.AGGREGATE_CONTEXT, "state": "success"}], "failure"),
        ([], [_status(3, "success"), _status(3, "failure")], "failure"),
        ([], [_status(3, "failure"), _status(3, "success")], "failure"),
        # Ids of other contexts never affect the authoritative read.
        ([], [_status(5, "success"), {"id": None, "context": "ci/other", "state": "failure"}], "success"),
    ],
)
def test_aggregate_comes_only_from_the_authoritative_status(runs, statuses, expected_aggregate):
    assert ra.resolve_validation_evidence(runs, statuses)[1] == expected_aggregate


@pytest.mark.parametrize(
    ("runs", "expected_focused"),
    [
        ([_plan(1, "success")], "success"),
        ([_plan(1, "failure")], "failure"),
        ([_plan(1, None, status="queued")], "pending"),
        ([], "missing"),
        # A skipped plan check (dispatch run) is never evidence.
        ([_plan(1, "skipped")], "missing"),
        ([_plan(1, "failure"), _plan(2, "skipped")], "failure"),
        ([_plan(2, "skipped"), _plan(1, "success")], "success"),
        # Duplicates resolve by newest check-run id, independent of order.
        ([_plan(1, "failure"), _plan(2, "success")], "success"),
        ([_plan(2, "success"), _plan(1, "failure")], "success"),
        ([_plan(1, "success"), _plan(2, "failure")], "failure"),
        ([_plan(2, "failure"), _plan(1, "success")], "failure"),
    ],
)
def test_focused_resolution_is_order_independent_and_ignores_skipped(runs, expected_focused):
    assert ra.resolve_validation_evidence(runs, [])[0] == expected_focused
    assert ra.resolve_validation_evidence(list(reversed(runs)), [])[0] == expected_focused


@pytest.mark.parametrize("bad_id", [None, "7", -1, True])
def test_unidentifiable_check_run_fails_closed(bad_id):
    focused, aggregate = ra.resolve_validation_evidence(
        [_Run(bad_id, ra.FOCUSED_CHECK_NAME, "success"), _Run(bad_id, ra.AGGREGATE_JOB_NAME, "success")], [])
    assert (focused, aggregate) == ("failure", "failure")


def test_non_authoritative_aggregate_success_never_yields_final_ready():
    # A diagnostic dispatch's aggregate job success without the authoritative
    # status previously took final-candidate mode and admitted non-provisional
    # Ready. It now yields at most the reversible provisional trigger.
    focused, aggregate = ra.resolve_validation_evidence([_plan(1, "success"), _job(2, "success")], [])
    receipt = run(snap=snapshot(focused_status=focused, aggregate_status=aggregate))
    assert receipt["provisional_ready"] is True
    assert receipt["rollback_to_draft_required"] is True
    assert "draft-final-candidate-ready-converged" not in receipt["reason_codes"]


def test_authoritative_success_still_converges():
    focused, aggregate = ra.resolve_validation_evidence(
        [_plan(1, "success"), _job(2, "skipped")], [_status(9, "success")])
    receipt = run(snap=snapshot(focused_status=focused, aggregate_status=aggregate))
    assert receipt["transition_admissible"] is True
    assert receipt["provisional_ready"] is False
    assert "draft-final-candidate-ready-converged" in receipt["reason_codes"]


def test_skipped_plan_and_no_status_admit_nothing():
    focused, aggregate = ra.resolve_validation_evidence([_plan(1, "skipped"), _job(2, "skipped")], [])
    receipt = run(snap=snapshot(focused_status=focused, aggregate_status=aggregate))
    assert receipt["transition_admissible"] is False
    assert "focused-validation-not-green" in receipt["reason_codes"]


def test_pygithub_provider_ignores_non_authoritative_aggregate_job_success():
    class Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    commit = Obj(
        get_check_runs=lambda: [Obj(id=1, name=ra.FOCUSED_CHECK_NAME, status="completed", conclusion="success"),
                                Obj(id=2, name=ra.AGGREGATE_JOB_NAME, status="completed", conclusion="success")],
        get_statuses=lambda: [Obj(id=3, context="ci/other", state="success")])
    pr = Obj(head=Obj(sha=HEAD), draft=True, state="open", merged=False, title="t", body=BODY,
             get_reviews=lambda: [])
    repo = Obj(get_pull=lambda n: pr, get_commit=lambda sha: commit)

    class Requester:
        def graphql_query(self, query, variables):
            return {}, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False}, "nodes": []}}}}}

    snap = ra.PyGithubReadyAdmissionProvider(Obj(get_repo=lambda name: repo, requester=Requester())).read_pull_request(REPO, PR)
    assert (snap.focused_status, snap.aggregate_status) == ("success", "missing")


def test_host_rejects_individual_snapshot_type_and_binding_errors():
    class Text(str):
        pass

    class Number(int):
        pass

    original = snapshot()
    binding = dict(repository=REPO, pr_number=PR, current_head_sha=HEAD, current_body=BODY)
    assert ra._fresh_snapshot_valid(original, **binding) is True
    from dataclasses import fields
    for item in fields(original):
        field = item.name
        value = getattr(original, field)
        invalid = {bool: int, str: Text, int: Number}[type(value)](value)
        assert not ra._fresh_snapshot_valid(replace(original, **{field: invalid}), **binding), field
    for changes in (dict(pr_number=PR + 1), dict(repository="Other/repo"),
                    dict(head_sha="b" * 40), dict(body="edited"), dict(blocking_unresolved=-1)):
        assert not ra._fresh_snapshot_valid(replace(original, **changes), **binding)
    assert ra._fresh_snapshot_valid(snapshot(body=""), **{**binding, "current_body": None})


def test_receipt_requires_distinct_identity_and_revision_bindings():
    receipt = run()
    for field, reason in [
        ("repository", "receipt-identity-mismatch"), ("pr_number", "receipt-identity-mismatch"),
        ("expected_head_sha", "receipt-stale-head"), ("observed_head_sha", "receipt-stale-head"),
        ("expected_body_sha256", "receipt-stale-body"), ("observed_body_sha256", "receipt-stale-body"),
        ("schema_version", "receipt-malformed"), ("operation", "receipt-malformed"),
    ]:
        assert verify({**receipt, field: None}) == (
            False, (("receipt-malformed", "receipt-forged") if reason == "receipt-malformed"
                    else ("receipt-forged", reason)) + ("receipt-recompute-mismatch",)
        ), field
    assert verify(receipt, current_body=1) == (False, ("receipt-malformed",))
    assert verify(dict(receipt, reason_codes=object())) == (
        False, ("receipt-malformed", "receipt-recompute-mismatch"))
    assert verify(receipt, pr_number=0) == (False, ("receipt-evidence-invalid",))
    assert verify(receipt, pr_number=1)[1][0] == "receipt-identity-mismatch"


def test_host_recomputation_binds_trigger_and_fails_closed_on_invalid_evidence(monkeypatch):
    from unittest.mock import Mock

    receipt = run()
    produce = Mock(side_effect=ValueError("invalid"))
    monkeypatch.setattr(ra, "_produce_receipt", produce)
    assert verify(receipt) == (False, ("receipt-evidence-invalid",))
    trigger = ra.ReadyAdmissionTrigger(
        repository=REPO, issue_number=0, comment_id=0, logical_trigger_id=TRIGGER_ID,
        pr_number=PR, head_sha=HEAD, body_sha256=ra.body_revision(BODY))
    produce.assert_called_once_with(trigger, repository=REPO, snap=snapshot())


def test_producer_passes_canonical_evidence_and_binds_failure(monkeypatch):
    from unittest.mock import Mock

    evaluate = Mock(side_effect=ValueError("invalid"))
    monkeypatch.setattr(ra, "evaluate_ready_for_review_admission", evaluate)
    provider = Mock()
    for status, mode in (("success", ra.FINAL_CANDIDATE_MODE), ("skipped", ra.DRAFT_FOCUSED_MODE)):
        snap = snapshot(aggregate_status=status)
        provider.read_pull_request.return_value = snap
        receipt = ra.consume_ready_admission_envelope(transport(), repository=REPO, provider=provider)
        provider.read_pull_request.assert_called_once_with(REPO, PR)
        evaluate.assert_called_once_with(
            repository=REPO, pr_number=PR, pr_lifecycle_state="draft",
            expected_head_sha=HEAD, observed_head_sha=HEAD, validation_head_sha=HEAD,
            validation_admission_mode=mode, aggregate_status=status, focused_status="success",
            requested_changes=False, blocking_unresolved=0, ready_for_review_authority_supplied=True,
            pr_title=snap.title, pr_body=BODY, closure_admissions=())
        assert receipt["repository"] == REPO and receipt["pr_number"] == PR
        assert receipt["observed_head_sha"] == HEAD
        assert receipt["observed_body_sha256"] == ra.body_revision(BODY)
        assert receipt["reason_codes"] == ["pr-evidence-invalid"]
        assert receipt["transition_admissible"] is False
        assert receipt["next_action"] == "reacquire-pr-and-resubmit-ready-admission"
        evaluate.reset_mock()
        provider.reset_mock()


def test_cli_serializes_the_bound_receipt_and_uses_read_only_provider(tmp_path, monkeypatch, capsys):
    from unittest.mock import Mock
    from scripts.agent_os_github_issue_provider import auth

    client = object()
    build = Mock(return_value=client)
    factory = Mock(return_value=Provider(snapshot()))
    monkeypatch.setattr(auth, "build_token_client", build)
    monkeypatch.setattr(ra, "PyGithubReadyAdmissionProvider", factory)
    from types import SimpleNamespace
    monkeypatch.setattr(ra, "os", SimpleNamespace(environ={"SYNTHETIC": "only"}))
    src, dst = tmp_path / "in.json", tmp_path / "nested" / "receipts" / "out.json"
    request = transport(logical_trigger_id_or_none="issue-comment-trigger:café")
    src.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    args = ["--transport", str(src), "--repository", REPO, "--output", str(dst)]
    assert ra.main(args) == 0
    build.assert_called_once_with({"SYNTHETIC": "only"}, user_agent="agent-os-ready-admission/1")
    factory.assert_called_once_with(client)
    expected = ra.consume_ready_admission_envelope(request, repository=REPO, provider=Provider(snapshot()))
    assert dst.read_bytes() == (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode()
    assert capsys.readouterr().out == json.dumps(expected, sort_keys=True) + "\n"
    src.write_text("{", encoding="utf-8")
    assert ra.main(args) == 0
    assert json.loads(dst.read_text()) == ra.consume_ready_admission_envelope(None, repository=REPO, provider=Provider())


# --- Exact receipt and refusal provenance: recovered Ready mutant scopes. ---

def test_default_receipt_flags_are_explicitly_not_provisional_or_rollback():
    receipt = ra._receipt(
        None, repository=REPO, admitted=False, reasons=("transport-malformed",),
        next_action="resubmit-fixed-ready-admission-request",
    )
    assert receipt["provisional_ready"] is False
    assert receipt["rollback_to_draft_required"] is False
    assert receipt["transition_admissible"] is False
    assert receipt["pr_number"] is None
    assert_non_authorizing(receipt)


@pytest.mark.parametrize("bad", [
    None,
    [],
    transport(ready_admission_pr_number_or_none=0),
    transport(ready_admission_head_sha_or_none="invalid"),
])
def test_malformed_transport_receipt_keeps_exact_refusal_and_identity(bad):
    provider = Provider(snapshot())
    receipt = ra.consume_ready_admission_envelope(
        bad, repository=REPO, provider=provider)
    assert provider.calls == 0
    assert receipt["repository"] == REPO
    assert receipt["pr_number"] is None
    assert receipt["logical_trigger_id"] is None
    assert receipt["expected_head_sha"] is None
    assert receipt["expected_body_sha256"] is None
    assert receipt["reason_codes"] == ["transport-malformed"]
    assert receipt["next_action"] == "resubmit-fixed-ready-admission-request"
    assert receipt["transition_admissible"] is False
    assert receipt["provisional_ready"] is False
    assert receipt["rollback_to_draft_required"] is False
    assert_non_authorizing(receipt)


def test_pr_read_exception_receipt_retains_request_binding_and_next_action():
    provider = Provider(error=RuntimeError("synthetic read failure"))
    receipt = ra.consume_ready_admission_envelope(
        transport(), repository=REPO, provider=provider)
    assert provider.calls == 1
    assert receipt["repository"] == REPO
    assert receipt["pr_number"] == PR
    assert receipt["logical_trigger_id"] == TRIGGER_ID
    assert receipt["expected_head_sha"] == HEAD
    assert receipt["expected_body_sha256"] == ra.body_revision(BODY)
    assert receipt["reason_codes"] == ["pr-evidence-unavailable"]
    assert receipt["next_action"] == "retry-with-fresh-ready-admission-request"
    assert receipt["observed_head_sha"] is None
    assert receipt["observed_body_sha256"] is None
    assert receipt["transition_admissible"] is False
    assert_non_authorizing(receipt)


@pytest.mark.parametrize("snap,reason", [
    (snapshot(head_sha="b" * 40), "stale-head"),
    (snapshot(body=BODY + "edited"), "stale-body-revision"),
    (snapshot(pr_number=PR + 1), "pr-identity-mismatch"),
    (snapshot(repository="Blummer92/other"), "repository-mismatch"),
])
def test_binding_refusal_preserves_exact_observation_and_repair_route(snap, reason):
    receipt = run(snap=snap)
    assert receipt["repository"] == REPO
    assert receipt["pr_number"] == PR
    assert receipt["logical_trigger_id"] == TRIGGER_ID
    assert receipt["expected_head_sha"] == HEAD
    assert receipt["expected_body_sha256"] == ra.body_revision(BODY)
    assert receipt["observed_head_sha"] == snap.head_sha
    assert receipt["observed_body_sha256"] == ra.body_revision(snap.body)
    assert receipt["focused_status"] == snap.focused_status
    assert receipt["aggregate_status"] == snap.aggregate_status
    assert reason in receipt["reason_codes"]
    assert receipt["next_action"] == "reacquire-pr-and-resubmit-ready-admission"
    assert receipt["transition_admissible"] is False
    assert receipt["provisional_ready"] is False
    assert receipt["rollback_to_draft_required"] is False
    assert_non_authorizing(receipt)


@pytest.mark.parametrize("snap", [
    snapshot(), snapshot(aggregate_status="success"),
    snapshot(draft=False), snapshot(requested_changes=True),
])
def test_canonical_receipt_preserves_status_and_action_even_when_refused(snap):
    receipt = run(snap=snap)
    assert receipt["repository"] == REPO
    assert receipt["pr_number"] == PR
    assert receipt["logical_trigger_id"] == TRIGGER_ID
    assert receipt["expected_head_sha"] == HEAD
    assert receipt["expected_body_sha256"] == ra.body_revision(BODY)
    assert receipt["observed_head_sha"] == HEAD
    assert receipt["observed_body_sha256"] == ra.body_revision(BODY)
    assert receipt["focused_status"] == snap.focused_status
    assert receipt["aggregate_status"] == snap.aggregate_status
    assert isinstance(receipt["next_action"], str) and receipt["next_action"]
    assert_non_authorizing(receipt)


def test_main_help_documentation_is_stable_and_side_effect_free(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit) as caught:
        ra.main(["--help"])
    assert caught.value.code == 0
    out = capsys.readouterr()
    assert "Evaluate one fixed Ready-for-Review admission request" in out.out.splitlines()
    for flag in ("--transport", "--repository", "--output"):
        assert flag in out.out


@pytest.mark.parametrize("missing", ["--transport", "--repository", "--output"])
def test_main_requires_each_canonical_input(missing, tmp_path, capsys):
    args = ["--transport", str(tmp_path / "in.json"),
            "--repository", REPO, "--output", str(tmp_path / "out.json")]
    pos = args.index(missing)
    del args[pos:pos + 2]
    with pytest.raises(SystemExit) as caught:
        ra.main(args)
    assert caught.value.code == 2
    assert missing in capsys.readouterr().err
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("snap", [
    snapshot(draft=False),
    snapshot(draft=True, state="closed"),
    snapshot(draft=True, merged=True, state="closed"),
])
def test_non_draft_snapshots_use_canonical_lifecycle_contract(monkeypatch, snap):
    """The evaluator's exact non-Draft vocabulary is part of the Ready contract."""
    from unittest.mock import Mock

    evaluator = Mock(wraps=ra.evaluate_ready_for_review_admission)
    monkeypatch.setattr(ra, "evaluate_ready_for_review_admission", evaluator)
    receipt = run(snap=snap)
    evaluator.assert_called_once()
    assert evaluator.call_args.kwargs["pr_lifecycle_state"] == "not-draft"
    assert "pr-not-draft" in receipt["reason_codes"]
    assert receipt["transition_admissible"] is False
    assert_non_authorizing(receipt)


# --- Remaining exact-head #4470 Ready boundary and lazy-client oracles. ---


@pytest.mark.parametrize("changes,reason", [
    ({"issue_number": "3446"}, "transport-malformed"),
    ({"comment_id": "9001"}, "transport-malformed"),
    ({"logical_trigger_id_or_none": 0}, "transport-malformed"),
    ({"ready_admission_body_sha256_or_none": "z" * 64}, "transport-malformed"),
])
def test_parse_trigger_rejects_truthy_wrong_types_with_exact_reason(changes, reason):
    trigger, refusal = ra.parse_trigger(transport(**changes), repository=REPO)
    assert trigger is None
    assert refusal == reason


def test_parse_trigger_accepts_pr_one_and_preserves_original_ingress_identity():
    original = transport(ready_admission_pr_number_or_none=1)
    trigger, refusal = ra.parse_trigger(original, repository=REPO)
    assert refusal is None
    assert trigger == ra.ReadyAdmissionTrigger(
        repository=REPO, issue_number=3446, comment_id=9001,
        logical_trigger_id=original["logical_trigger_id_or_none"],
        pr_number=1, head_sha=HEAD, body_sha256=ra.body_revision(BODY),
    )


def test_main_malformed_transport_never_initializes_github(tmp_path, monkeypatch, capsys):
    from scripts.agent_os_github_issue_provider import auth

    calls = []
    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Invalid transport must not authenticate")

    monkeypatch.setattr(auth, "build_token_client", forbidden)
    source, output = tmp_path / "input.json", tmp_path / "result.json"
    argv = ["--transport", str(source), "--repository", REPO,
            "--output", str(output)]
    for bad in (b"{", bytes([255]), b"null", b"[]", b'{"status":"blocked"}'):
        source.write_bytes(bad)
        assert ra.main(argv) == 0
        receipt = json.loads(output.read_text(encoding="utf-8"))
        assert receipt["reason_codes"] in (
            ["transport-malformed"], ["transport-not-ready-admission"])
        assert receipt["next_action"] == "resubmit-fixed-ready-admission-request"
        assert receipt["transition_admissible"] is False
        assert_non_authorizing(receipt)
    assert calls == []
    assert len(capsys.readouterr().out.splitlines()) == 5


def test_main_accepted_transport_unavailable_client_keeps_exact_provenance(tmp_path, monkeypatch):
    from scripts.agent_os_github_issue_provider import auth

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic read client unavailable")

    monkeypatch.setattr(auth, "build_token_client", unavailable)
    source, output = tmp_path / "input.json", tmp_path / "result.json"
    source.write_text(json.dumps(transport()), encoding="utf-8")
    assert ra.main(["--transport", str(source), "--repository", REPO,
                    "--output", str(output)]) == 0
    receipt = json.loads(output.read_text(encoding="utf-8"))
    assert receipt["reason_codes"] == ["pr-evidence-unavailable"]
    assert receipt["next_action"] == "retry-with-fresh-ready-admission-request"
    assert receipt["pr_number"] == PR
    assert receipt["logical_trigger_id"] == TRIGGER_ID
    assert receipt["expected_head_sha"] == HEAD
    assert receipt["expected_body_sha256"] == ra.body_revision(BODY)
    assert receipt["transition_admissible"] is False
    assert_non_authorizing(receipt)


def test_environment_provider_reads_exactly_the_requested_pull_request(monkeypatch):
    """The lazy client must not drop or replace the repository or PR it was asked for."""
    from scripts.agent_os_github_issue_provider import auth

    client, expected, reads = object(), snapshot(), []

    class Recorder:
        def __init__(self, received):
            assert received is client

        def read_pull_request(self, repository, pr_number):
            reads.append((repository, pr_number))
            return expected

    monkeypatch.setattr(auth, "build_token_client", lambda env, *, user_agent: client)
    monkeypatch.setattr(ra, "PyGithubReadyAdmissionProvider", Recorder)
    assert ra._EnvironmentReadyAdmissionProvider().read_pull_request(REPO, PR) is expected
    assert reads == [(REPO, PR)]
