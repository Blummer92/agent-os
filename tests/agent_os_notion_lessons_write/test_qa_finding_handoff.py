"""Synthetic QA finding tests. Never contact GitHub or Notion or issue grants."""
from copy import deepcopy

import pytest

from scripts.agent_os_notion_lessons_write.qa_finding_handoff import (
    evaluate_read_only_finding,
)
from scripts.agent_os_notion_lessons_write.qa_readiness import inspect_completed_run
from tests.agent_os_notion_lessons_write.test_qa_readiness import (
    EVENT, PR, RUN, WORKFLOW_REF,
)

HEAD = "a" * 40
BASE = {
    "schema_version": "agent-os-independent-learning-finding-v1",
    "repository": "Blummer92/agent-os",
    "assignment_id": "task-4202",
    "event_id": "independent-qa:1001.1:1203",
    "issue_number": 4202,
    "pr_number": 4192,
    "head_sha": HEAD,
    "validation_run_id": 1001,
    "validation_run_attempt": 1,
    "qa_evidence_id": "qa-run:1001.1:1203",
    "qa_verdict": "pass",
    "decision": "new-lesson-candidate",
    "proposal_digest": "b" * 64,
    "existing_set_complete": True,
    "publication_authorized": False,
    "activation_authorized": False,
}


def evaluate(record=None, *, read=None, authenticate=None):
    row = deepcopy(BASE if record is None else record)
    if read is None:
        read = lambda pr, head: deepcopy(row)
    return evaluate_read_only_finding(
        expected_repository="Blummer92/agent-os",
        expected_pr_number=4192, expected_head_sha=HEAD,
        validation_run_id=1001, validation_run_attempt=1,
        read_attested=read,
        authenticate_attested=authenticate,
    )


def test_no_issuer_is_configured_by_default():
    assert evaluate().disposition == "independent-lesson-finding-unavailable"
    assert evaluate(read=lambda pr, head: deepcopy(BASE)).disposition == (
        "independent-lesson-finding-unavailable"
    )


def test_verified_candidate_returns_stable_non_authorizing_review_key():
    first = evaluate(authenticate=lambda row: True)
    second = evaluate(authenticate=lambda row: True)
    assert first.disposition == "independent-lesson-candidate-reviewable"
    assert first.review_key == second.review_key
    assert first.review_key.startswith("ckr5-review-")
    assert len(first.review_key) == 76


@pytest.mark.parametrize(("changes", "reason"), [
    ({"head_sha": "c" * 40}, "independent-lesson-finding-unverified"),
    ({"pr_number": 13}, "independent-lesson-finding-unverified"),
    ({"validation_run_id": 2}, "independent-lesson-finding-unverified"),
    ({"validation_run_attempt": 2}, "independent-lesson-finding-unverified"),
    ({"repository": "outsider/repo"}, "independent-lesson-finding-unverified"),
    ({"schema_version": "other"}, "independent-lesson-finding-unverified"),
    ({"proposal_digest": "invalid"}, "independent-lesson-finding-unverified"),
    ({"qa_evidence_id": "self-reported"}, "independent-lesson-finding-unverified"),
    ({"publication_authorized": True}, "independent-lesson-finding-unverified"),
    ({"activation_authorized": True}, "independent-lesson-finding-unverified"),
    ({"existing_set_complete": False}, "independent-lesson-catalog-incomplete"),
    ({"qa_verdict": "fail"}, "independent-qa-not-passed"),
    ({"decision": "hold"}, "no-new-lesson-to-review"),
    ({"decision": "link-existing-lesson"}, "no-new-lesson-to-review"),
    ({"decision": "revise-existing-lesson"}, "no-new-lesson-to-review"),
    ({"decision": "no-lesson-warranted"}, "no-new-lesson-to-review"),
])
def test_refusal_and_noncreate_dispositions(changes, reason):
    record = {**BASE, **changes}
    assert evaluate(record, authenticate=lambda row: True).disposition == reason


def test_extra_fields_cannot_claim_verification_or_mutation():
    assert evaluate(
        {**BASE, "verified": True}, authenticate=lambda row: True,
    ).disposition == "independent-lesson-finding-unverified"


def test_wrong_issuer_or_tampered_signature_refused():
    assert evaluate(authenticate=lambda row: False).disposition == (
        "independent-lesson-finding-unverified"
    )


def test_replay_changes_to_a_valid_finding_fail_closed():
    calls = 0

    def read(_pr, _head):
        nonlocal calls
        calls += 1
        row = deepcopy(BASE)
        if calls > 1:
            row["proposal_digest"] = "c" * 64
        return row

    assert evaluate(read=read, authenticate=lambda row: True).disposition == (
        "independent-lesson-finding-changed"
    )


def test_callback_error_is_unavailable_not_authorized():
    def broken(_row):
        raise RuntimeError("secret unavailable")

    assert evaluate(authenticate=broken).disposition == (
        "independent-lesson-finding-unavailable"
    )


def test_malformed_reader_output_fails_closed():
    assert evaluate(
        read=lambda _pr, _head: ["untrusted"], authenticate=lambda row: True,
    ).disposition == "independent-lesson-finding-unverified"


def test_digest_changes_produce_distinct_review_identity():
    first = evaluate(authenticate=lambda row: True)
    second = evaluate(
        {**BASE, "proposal_digest": "c" * 64},
        authenticate=lambda row: True,
    )
    assert first.review_key != second.review_key


def test_workflow_ingress_requires_issuer_even_when_validation_is_green():
    def read(path):
        return {"/actions/runs/1001": RUN, "/pulls/4192": PR}[path]

    def read_attested(pr, head):
        assert (pr, head) == (4192, HEAD)
        return deepcopy(BASE)

    result = inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_attested_finding=read_attested,
        authenticate_attested_finding=lambda row: True,
    )
    assert result == "independent-lesson-candidate-reviewable"


def test_ingress_rejects_stale_pr_before_evaluating_finding():
    def read(path):
        return {"/actions/runs/1001": RUN,
                "/pulls/4192": {**PR, "head": {**PR["head"], "sha": "c" * 40}}}[path]

    called = []

    def read_attested(pr, head):
        called.append((pr, head))
        return deepcopy(BASE)

    assert inspect_completed_run(
        EVENT, event_name="workflow_run", workflow_ref=WORKFLOW_REF,
        read=read, read_attested_finding=read_attested,
        authenticate_attested_finding=lambda row: True,
    ) == "untrusted-or-stale-pr-head"
    assert called == []


def test_no_new_workflow_or_notional_publication_path():
    # This module's output is a bounded, deterministic review locator only.
    result = evaluate(authenticate=lambda row: True)
    assert result.review_key is not None
    assert not hasattr(result, "publish")
    assert not hasattr(result, "authorize")


# Mutation-campaign regression controls (CI-only positive and negative lanes).
from scripts.agent_os_notion_lessons_write.qa_finding_handoff import _positive


@pytest.mark.parametrize(("value", "allowed"), [
    (0, False), (-1, False), (1, True), (2**63 - 1, True),
    (2**63, False), (2**64, False), (True, False), ("1", False),
])
def test_exact_positive_integer_bounds(value, allowed):
    assert _positive(value) is allowed


def test_missing_issuer_must_not_invoke_untrusted_record_reader():
    reads = []

    def read(pr, head):
        reads.append((pr, head))
        return deepcopy(BASE)

    assert evaluate(read=read).disposition == "independent-lesson-finding-unavailable"
    assert reads == []


def test_authenticator_receives_full_detached_record_twice():
    witnessed = []

    def authenticate(row):
        witnessed.append(deepcopy(row))
        return row == BASE

    result = evaluate(authenticate=authenticate)
    assert result.disposition == "independent-lesson-candidate-reviewable"
    assert witnessed == [BASE, BASE]


def test_review_identity_uses_exact_frozen_canonical_serialization():
    # A pinned independent protocol oracle detects changed field names,
    # omitted identity bindings, sort order, JSON separators and encoding.
    expected = (
        "ckr5-review-"
        "098e56287294778e103bbed8f47533bdf314bf332f42f2ffe891cf6012197f98"
    )
    assert evaluate(authenticate=lambda row: row == BASE).review_key == expected


def _evaluate_input(**changed):
    defaults = dict(
        expected_repository="Blummer92/agent-os",
        expected_pr_number=4192,
        expected_head_sha=HEAD,
        validation_run_id=1001,
        validation_run_attempt=1,
        read_attested=lambda pr, head: deepcopy(BASE),
        authenticate_attested=lambda row: row == BASE,
    )
    defaults.update(changed)
    return evaluate_read_only_finding(**defaults).disposition


@pytest.mark.parametrize(("arguments", "expected"), [
    ({"expected_repository": "outsider/repo"}, "independent-lesson-finding-unverified"),
    ({"expected_pr_number": 0}, "independent-lesson-finding-unverified"),
    ({"expected_pr_number": True}, "independent-lesson-finding-unverified"),
    ({"expected_head_sha": 10}, "independent-lesson-finding-unverified"),
    ({"validation_run_id": 0}, "independent-lesson-finding-unverified"),
    ({"validation_run_id": 2**63}, "independent-lesson-finding-unverified"),
    ({"validation_run_attempt": 0}, "independent-lesson-finding-unverified"),
    ({"validation_run_attempt": True}, "independent-lesson-finding-unverified"),
    ({"validation_run_attempt": 2**63}, "independent-lesson-finding-unverified"),
])
def test_input_identity_fail_closed(arguments, expected):
    assert _evaluate_input(**arguments) == expected


def _read_identity_run(path, source, pr):
    if path == "/actions/runs/" + str(source["id"]):
        return deepcopy(source)
    if path == "/pulls/" + str(pr["number"]):
        return deepcopy(pr)
    raise AssertionError("unanticipated GitHub source lookup: " + path)


def _inspect_variation(event=EVENT, source=RUN, pr=PR):
    return inspect_completed_run(
        deepcopy(event),
        event_name="workflow_run",
        workflow_ref=WORKFLOW_REF,
        read=lambda path: _read_identity_run(path, source, pr),
    )


def test_missing_workflow_run_stays_untrusted_completion_event():
    event = deepcopy(EVENT)
    event.pop("workflow_run")
    assert _inspect_variation(event=event) == "untrusted-completion-event"


def test_wrong_source_repo_stays_untrusted_completion_event():
    event = deepcopy(EVENT)
    event["repository"] = {"id": 1}
    assert _inspect_variation(event=event) == "untrusted-completion-event"


@pytest.mark.parametrize(("key", "value"), [
    ("id", 0), ("id", 2**63), ("id", 2**64),
    ("run_attempt", 0), ("run_attempt", 2**31),
    ("run_attempt", 3**31),
    ("run_attempt", True),
    ("head_sha", 10),
])
def test_invalid_workflow_run_notice_binding(key, value):
    event = deepcopy(EVENT)
    event["workflow_run"][key] = value
    assert _inspect_variation(event=event) == "invalid-run-binding"


@pytest.mark.parametrize(("key", "value"), [
    ("id", 1), ("id", 2**63 - 1),
    ("run_attempt", 63), ("run_attempt", 2**31 - 1),
])
def test_boundary_valid_run_identity_not_rejected(key, value):
    event = deepcopy(EVENT)
    event["workflow_run"][key] = value
    source = deepcopy(RUN)
    source[key] = value
    assert _inspect_variation(event=event, source=source) == (
        "independent-lesson-finding-unavailable"
    )


@pytest.mark.parametrize(("attribute", "value"), [
    ("head_sha", "c" * 40),
    ("status", "queued"),
])
def test_mismatch_in_exact_source_run_fails_independently(attribute, value):
    source = deepcopy(RUN)
    source[attribute] = value
    assert _inspect_variation(source=source) == "untrusted-or-stale-source-run"


@pytest.mark.parametrize(("value", "expected"), [
    (0, "ambiguous-pr-binding"),
    (True, "ambiguous-pr-binding"),
    (10_000_000, "ambiguous-pr-binding"),
    (1, "independent-lesson-finding-unavailable"),
    (9_999_999, "independent-lesson-finding-unavailable"),
])
def test_pr_number_boundary_is_enforced(value, expected):
    event = deepcopy(EVENT)
    event["workflow_run"]["pull_requests"] = [{"number": value}]
    source = deepcopy(RUN)
    source["pull_requests"] = [{"number": value}]
    pr = deepcopy(PR)
    pr["number"] = value
    assert _inspect_variation(event=event, source=source, pr=pr) == expected


@pytest.mark.parametrize("part", ["base", "head"])
def test_each_pr_repository_must_independently_match(part):
    pr = deepcopy(PR)
    # The baseline fixture aliases both repo dicts. Replace one independently.
    pr[part]["repo"] = {"id": 2}
    assert pr["head" if part == "base" else "base"]["repo"]["id"] == RUN["repository"]["id"]
    assert _inspect_variation(pr=pr) == "untrusted-or-stale-pr-head"


def test_wrong_base_branch_fails_without_changing_repository_id():
    pr = deepcopy(PR)
    pr["base"]["ref"] = "feature"
    assert _inspect_variation(pr=pr) == "untrusted-or-stale-pr-head"


def test_malformed_head_refuses_before_protected_reader_is_touched():
    reads = []

    def reader(pr, head):
        reads.append((pr, head))
        return deepcopy(BASE)

    result = _evaluate_input(
        expected_head_sha="g" * 40, read_attested=reader,
    )
    assert result == "independent-lesson-finding-unverified"
    assert reads == []


def test_invalid_expected_repository_refuses_before_protected_reader():
    reads = []

    def reader(pr, head):
        reads.append((pr, head))
        return deepcopy(BASE)

    result = _evaluate_input(
        expected_repository="untrusted/other", read_attested=reader,
    )
    assert result == "independent-lesson-finding-unverified"
    assert reads == []
