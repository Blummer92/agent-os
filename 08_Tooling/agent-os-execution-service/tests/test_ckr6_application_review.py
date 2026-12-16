"""Selected -> launch -> provider -> worker -> receipt -> independent QA.

These tests use synthetic evidence. They prove fail-closed classification and
scope binding, not that a live Coder provider actually read or applied a lesson.
"""
from dataclasses import replace

import pytest

from agent_os_execution_service.ckr6_application_review import review_lesson_application
from agent_os_execution_service.ckr6_lesson_fulfillment import (
    ApprovedCriterion, CriterionProof, LandingSubject, LessonCheck, LookupEvidence,
)
from agent_os_execution_service.ckr_guidance_delivery import (
    LAUNCH_BOUND, ResolvedGuidance, SelectedLesson, compose_context, guidance_identity_sha256,
)
from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from agent_os_execution_service.lesson_learning_loop import serialize_receipt_comment
from _scheduler_coding_worker_fixtures import worker_request, verified_result

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
REV = "2026-12-14T13:00:00Z"
PR = 4351
RESULT_ID = 12347


def context(*, two=False):
    rows = [
        ("LL-15", "Reuse the existing validator.", "Do not bypass validation."),
    ]
    if two:
        rows.append(("LL-82", "Test mutation boundaries.", "Do not weaken the guard."))
    guidance = tuple(
        ResolvedGuidance(name, REV, advice, guard, guidance_digest(name, REV, advice, guard))
        for name, advice, guard in rows
    )
    selected = tuple(SelectedLesson(g.lesson_id, g.source_revision, g.digest) for g in guidance)
    subject = LandingSubject(REPO, (4332,), PR, HEAD, "task.4351")
    result = {
        "status": "sufficient", "operation": "issue-start", "repository": REPO,
        "issue_number": PR, "request_comment_id": 4321,
        "selected_lesson_ids": [s.lesson_id for s in selected],
        "selected_lessons": [
            {"lesson_id": s.lesson_id, "source_revision": s.source_revision,
             "guidance_sha256": s.guidance_sha256}
            for s in selected
        ],
    }
    lookup = LookupEvidence(subject, 4321, sha256_text(canonical_json(result)), selected)
    identity = guidance_identity_sha256(
        [(s.lesson_id, s.source_revision, s.guidance_sha256) for s in selected]
    )
    prompt = compose_context("Follow current GitHub scope.", "Review the changed implementation.", guidance)
    launch = {
        "classification": LAUNCH_BOUND,
        "guidance_identity_sha256": identity,
        "launch_context_sha256": sha256_text(prompt),
    }
    provider_claim = {
        "event": "advisory-guidance-composed", "lesson_count": len(selected),
        "context_sha256": sha256_text(prompt), "guidance_identity_sha256": identity,
        "selection_provenance": "verified",
    }
    request = replace(
        worker_request(), task_id=subject.task_id,
        issue_or_handoff_identity="issue:4332", allowed_paths=("src",),
        request_id="",
    )
    worker = verified_result(
        request, repository=REPO,
        files_inspected=("src/example.py",), files_changed=("src/example.py",),
        tests_run=("pytest",), test_result_ids=("regression.test",),
        result_sha_or_none=HEAD,
    )
    receipts = {
        s.lesson_id: serialize_receipt_comment({
            "ckr6_result_comment_id": RESULT_ID,
            "lesson_id": s.lesson_id,
            "source_revision": REV,
            "task_ref": f"https://github.com/{REPO}/pull/{PR}",
            "disposition": "applied", "reason_code": "guided-decision",
            "decision": "Reused the validator; confirmed the guardrail with a regression.",
            "outcome_ref": f"https://github.com/{REPO}/pull/{PR}",
        })
        for s in selected
    }
    proof = tuple(
        CriterionProof(
            lookup, s, ApprovedCriterion(f"criterion.{i}", "c" * 64),
            991, 1, 992, 993 + i, "d" * 64,
        )
        for i, s in enumerate(selected)
    )
    return {
        "lookup": lookup, "result": result, "result_comment_id": RESULT_ID,
        "launch_binding": launch, "provider_claim": provider_claim,
        "provider_observations": (prompt,), "resolved_guidance": guidance,
        "worker_request": request, "worker_result": worker,
        "receipt_comments": receipts,
        "independent_qa": LessonCheck(True, "all-criteria-independently-verified", proof),
    }


def evaluate(**changes):
    inputs = context()
    inputs.update(changes)
    return review_lesson_application(**inputs)


def test_complete_synthetic_evidence_never_claims_causal_application_or_authority():
    state = evaluate()
    assert state.reason == "application-evidence-complete-causality-unproven"
    assert all(dict(state.steps).values())
    assert state.selected_lesson_ids == ("LL-15",)
    output = state.as_dict()
    assert output["causal_application_proven"] is False
    assert output["merge_authorized"] is False
    assert output["execution_authorized"] is False
    assert "Reuse the existing validator." not in str(output)


@pytest.mark.parametrize("mutation,reason", [
    ({"launch_binding": None}, "launch-unverified"),
    ({"provider_claim": {"applied": True}}, "provider-receipt-unverified"),
    ({"provider_observations": ()}, "provider-receipt-unverified"),
    ({"provider_observations": ("unrelated",)}, "provider-receipt-unverified"),
    ({"provider_observations": None}, "provider-receipt-unverified"),
    ({"independent_qa": {"passed": True}}, "guardrail-qa-unverified"),
    ({"independent_qa": LessonCheck(False, "failed")}, "guardrail-qa-unverified"),
    ({"independent_qa": None}, "guardrail-qa-unverified"),
    ({"receipt_comments": {}}, "use-receipts-unverified"),
    ({"receipt_comments": None}, "use-receipts-unverified"),
])
def test_missing_proof_or_self_report_never_verifies_use(mutation, reason):
    assert evaluate(**mutation).reason == reason


def test_claude_worker_without_tests_preserves_change_report_and_requires_independent_qa():
    data = context()
    result = replace(data["worker_result"], tests_run=(), test_result_ids=(), result_id="")
    report = review_lesson_application(**{**data, "worker_result": result})
    assert report.reason == "application-evidence-complete-causality-unproven"
    assert dict(report.steps)["coder_change_reported"] is True
    no_qa = review_lesson_application(**{**data,
        "worker_result": result, "independent_qa": None,
    })
    assert no_qa.reason == "guardrail-qa-unverified"
    assert dict(no_qa.steps)["coder_change_reported"] is True


def test_worker_missing_patch_reference_cannot_claim_a_change():
    data = context()
    worker = replace(data["worker_result"], patch_identity_or_none=None, result_id="")
    report = review_lesson_application(**{**data, "worker_result": worker})
    assert report.reason == "coder-change-unverified"
    assert dict(report.steps)["coder_change_reported"] is False


def test_result_revision_or_digest_replay_cannot_satisfy_current_lookup():
    data = context()
    stale = dict(data["result"])
    stale["selected_lessons"] = [dict(stale["selected_lessons"][0], source_revision="2020-01-01T00:00:00Z")]
    report = review_lesson_application(**{**data, "result": stale})
    assert report.reason == "selection-unverified"
    assert not any(dict(report.steps).values())


def test_qa_proof_for_different_head_cannot_satisfy_review():
    data = context()
    old_lookup = data["lookup"]
    wrong_subject = replace(old_lookup.subject, head_sha="f" * 40)
    altered = replace(old_lookup, subject=wrong_subject)
    wrong_proof = CriterionProof(
        altered, old_lookup.selected[0], ApprovedCriterion("criterion.0", "c" * 64),
        991, 1, 992, 993, "d" * 64,
    )
    report = review_lesson_application(**{**data,
        "independent_qa": LessonCheck(True, "all-criteria-independently-verified", (wrong_proof,))
    })
    assert report.reason == "guardrail-qa-unverified"


def test_two_selected_lessons_require_two_correlated_receipts_and_two_proofs():
    data = context(two=True)
    assert review_lesson_application(**data).reason == "application-evidence-complete-causality-unproven"
    one = {"LL-15": data["receipt_comments"]["LL-15"]}
    assert review_lesson_application(**{**data, "receipt_comments": one}).reason == "use-receipts-unverified"
    only_one_proof = (data["independent_qa"].proofs[0],)
    assert review_lesson_application(**{**data, "independent_qa":
        LessonCheck(True, "all-criteria-independently-verified", only_one_proof)
    }).reason == "guardrail-qa-unverified"


def test_owner_receipt_correlated_but_never_substitutes_for_provider_delivery():
    data = context()
    report = review_lesson_application(**{**data, "provider_observations": ()})
    assert dict(report.steps)["use_receipts_correlated"] is True
    assert dict(report.steps)["provider_received"] is False
    assert report.reason == "provider-receipt-unverified"


def test_skipped_receipt_is_not_reported_as_applied():
    data = context()
    from agent_os_execution_service.lesson_learning_loop import parse_receipt_comment
    receipt = parse_receipt_comment(data["receipt_comments"]["LL-15"])
    receipt.update(disposition="skipped", reason_code="not-relevant-to-task")
    report = review_lesson_application(**{**data, "receipt_comments": {
        "LL-15": serialize_receipt_comment(receipt),
    }})
    assert report.reason == "use-receipts-unverified"


def test_worker_identity_mismatch_does_not_qualify_implementation():
    data = context()
    other = replace(data["worker_request"], task_id="other-task", request_id="")
    report = review_lesson_application(**{**data, "worker_request": other})
    assert report.reason == "coder-change-unverified"
    assert dict(report.steps)["coder_change_reported"] is False


def test_out_of_scope_code_change_is_not_behavioral_evidence():
    data = context()
    result = replace(data["worker_result"], files_changed=("private/secret.py",), result_id="")
    report = review_lesson_application(**{**data, "worker_result": result})
    assert report.reason == "coder-change-unverified"


def test_provider_received_prompt_must_match_recorded_launch():
    data = context()
    claim = {**data["provider_claim"], "context_sha256": "f" * 64}
    report = review_lesson_application(**{**data, "provider_claim": claim})
    assert report.reason == "provider-receipt-unverified"

# Positive and negative mutation-regression matrix. Every case mutates one
# evidence dimension; no assertions rely on total mutant percentages.
def test_review_reports_exact_subject_identity_and_all_steps():
    data = context(two=True)
    report = review_lesson_application(**data)
    assert report.pr_number == PR
    assert report.head_sha == HEAD
    assert report.selected_lesson_ids == ("LL-15", "LL-82")
    assert report.as_dict()["pr_number"] == PR
    assert report.as_dict()["head_sha"] == HEAD
    assert report.as_dict()["selected_lesson_ids"] == ["LL-15", "LL-82"]
    assert report.as_dict()["steps"] == {
        "selection_verified": True,
        "launch_bound": True,
        "provider_received": True,
        "coder_change_reported": True,
        "use_receipts_correlated": True,
        "guardrail_qa_verified": True,
    }


@pytest.mark.parametrize("lookup,result_comment_id", [
    (None, RESULT_ID),
    ({"selected": ()}, RESULT_ID),
    (replace(context()["lookup"], selected=[]), RESULT_ID),
    (replace(context()["lookup"], selected=("LL-15",)), RESULT_ID),
    (replace(context()["lookup"], selected=()), RESULT_ID),
    (replace(context()["lookup"], subject=replace(context()["lookup"].subject,
             linked_issue_numbers=())), RESULT_ID),
    (context()["lookup"], 0),
    (context()["lookup"], -1),
    (context()["lookup"], False),
    (context()["lookup"], "12347"),
])
def test_selection_shape_missing_or_unbound_is_not_verified(lookup, result_comment_id):
    data = context()
    report = review_lesson_application(**{**data, "lookup": lookup,
                                          "result_comment_id": result_comment_id})
    assert report.reason == "selection-unverified"
    assert report.as_dict()["steps"]["selection_verified"] is False


@pytest.mark.parametrize("key,value", [
    ("request_comment_id", 67890),
    ("repository", "another/example"),
    ("issue_number", 9999),
    ("status", "not-needed"),
    ("selected_lesson_ids", ["LL-999"]),
])
def test_result_changed_one_claim_at_a_time_is_rejected(key, value):
    data = context()
    altered = {**data["result"], key: value}
    report = review_lesson_application(**{**data, "result": altered})
    assert report.reason == "selection-unverified"


def test_lookup_digest_or_selected_revision_must_match():
    data = context()
    modified = [
        replace(data["lookup"], result_sha256="e" * 64),
        replace(data["lookup"], selected=(replace(data["lookup"].selected[0], source_revision="old"),)),
    ]
    for lookup in modified:
        report = review_lesson_application(**{**data, "lookup": lookup})
        assert report.reason == "selection-unverified"


@pytest.mark.parametrize("mutate", [
    lambda x: {**x, "classification": "provider-received-verified"},
    lambda x: {**x, "guidance_identity_sha256": "a" * 64},
    lambda x: {**x, "launch_context_sha256": "a" * 63},
    lambda x: {**x, "launch_context_sha256": "z" * 64},
    lambda x: {**x, "unexpected": True},
    lambda x: {k: v for k, v in x.items() if k != "classification"},
])
def test_durable_launch_binding_requires_every_exact_dimension(mutate):
    data = context()
    report = review_lesson_application(**{**data, "launch_binding": mutate(data["launch_binding"])})
    assert report.reason == "launch-unverified"
    assert dict(report.steps)["launch_bound"] is False


def test_provider_receipt_uses_same_recorded_prompt_not_unrelated_valid_context():
    data = context()
    altered = replace(data["resolved_guidance"][0], source_revision="2020-01-01")
    for changed in (
        {"resolved_guidance": (altered,)},
        {"resolved_guidance": None},
        {"resolved_guidance": ()},
        {"provider_claim": None},
        {"provider_observations": ("not the delivered prompt",)},
    ):
        state = review_lesson_application(**{**data, **changed})
        assert state.reason == "provider-receipt-unverified"
        assert dict(state.steps)["provider_received"] is False


@pytest.mark.parametrize("change", [
    {"repository": "other/project"},
    {"task_id": "different-task"},
    {"base_sha": "f" * 40},
    {"workspace_identity": "other-workspace"},
    {"request_id": "other-request"},
    {"result_sha_or_none": "f" * 40},
    {"files_changed": ()},
    {"files_changed": ("private/secret.py",)},
    {"patch_identity_or_none": None},
    {"status": __import__("agent_os_execution_service.coding_worker_contract", fromlist=["CodingWorkerStatus"]).CodingWorkerStatus.NO_CHANGE_NEEDED},
])
def test_worker_must_prove_same_request_head_patch_and_approved_scope(change):
    data = context()
    worker = replace(data["worker_result"], **change, result_id="")
    report = review_lesson_application(**{**data, "worker_result": worker})
    assert report.reason == "coder-change-unverified"
    assert dict(report.steps)["coder_change_reported"] is False


def test_worker_request_cannot_widen_scope_or_switch_issues():
    data = context()
    for change in (
        {"issue_or_handoff_identity": "issue:9999"},
        {"allowed_paths": ("different",)},
        {"task_id": "another-task"},
    ):
        request = replace(data["worker_request"], **change, request_id="")
        report = review_lesson_application(**{**data, "worker_request": request})
        assert report.reason == "coder-change-unverified"


@pytest.mark.parametrize("change", [
    {"ckr6_result_comment_id": 9999},
    {"lesson_id": "LL-82"},
    {"source_revision": "2020-01-01T00:00:00Z"},
    {"task_ref": "https://github.com/Blummer92/agent-os/pull/9999"},
    {"outcome_ref": None},
    {"disposition": "skipped", "reason_code": "not-relevant-to-task"},
])
def test_receipt_claim_cannot_be_replayed_to_wrong_result_lesson_or_task(change):
    from agent_os_execution_service.lesson_learning_loop import parse_receipt_comment
    data = context()
    receipt = parse_receipt_comment(data["receipt_comments"]["LL-15"])
    receipt.update(change)
    body = serialize_receipt_comment(receipt)
    review = review_lesson_application(**{**data, "receipt_comments": {"LL-15": body}})
    assert review.reason == "use-receipts-unverified"


def test_corrupt_receipt_does_not_count_as_use():
    data = context()
    for forged in ("", "not json", "{\"applied\":true}", None):
        report = review_lesson_application(**{**data, "receipt_comments": {"LL-15": forged}})
        assert report.reason == "use-receipts-unverified"


@pytest.mark.parametrize("field", ["workflow_run_id", "run_attempt", "job_id", "artifact_id"])
@pytest.mark.parametrize("bad", [0, False])
def test_independent_qa_rejects_zero_and_boolean_evidence_identifiers(field, bad):
    data = context()
    proof = replace(data["independent_qa"].proofs[0], **{field: bad})
    qa = LessonCheck(True, "all-criteria-independently-verified", (proof,))
    report = review_lesson_application(**{**data, "independent_qa": qa})
    assert report.reason == "guardrail-qa-unverified"
    assert dict(report.steps)["guardrail_qa_verified"] is False


def test_untrusted_qa_or_missing_guardrail_proof_cannot_grant_pass():
    data = context()
    samples = (
        None,
        {"passed": True},
        LessonCheck(True, "all-criteria-independently-verified", ()),
        LessonCheck(True, "verified-complete-no-match", data["independent_qa"].proofs),
        LessonCheck(False, "all-criteria-independently-verified", data["independent_qa"].proofs),
    )
    for qa in samples:
        report = review_lesson_application(**{**data, "independent_qa": qa})
        assert report.reason == "guardrail-qa-unverified"
        assert report.as_dict()["merge_authorized"] is False


def test_smallest_valid_result_comment_id_is_admitted_as_selection_only():
    data = context()
    result = review_lesson_application(**{**data, "result_comment_id": 1})
    assert result.reason == "use-receipts-unverified"
    assert result.as_dict()["steps"]["selection_verified"] is True
    assert result.as_dict()["steps"]["use_receipts_correlated"] is False


@pytest.mark.parametrize("key,value", [
    ("request_comment_id", 9001),
    ("repository", "another/project"),
    ("issue_number", 9001),
])
def test_selection_identity_rejects_single_changed_claim_even_with_consistent_hash(key, value):
    data = context()
    altered = {**data["result"], key: value}
    matching_hash = replace(data["lookup"], result_sha256=sha256_text(canonical_json(altered)))
    report = review_lesson_application(**{**data, "result": altered, "lookup": matching_hash})
    assert report.reason == "selection-unverified"
    assert report.as_dict()["steps"]["selection_verified"] is False


def test_uppercase_nonhex_launch_digest_cannot_pass_launch_guard():
    data = context()
    launch = {**data["launch_binding"], "launch_context_sha256": "X" * 64}
    state = review_lesson_application(**{**data, "launch_binding": launch})
    assert state.reason == "launch-unverified"
    assert state.as_dict()["steps"]["launch_bound"] is False


def test_independently_valid_provider_receipt_for_different_launch_is_not_delivery():
    data = context()
    # The provider submission matches the original valid claim, but this
    # scheduler launch binding points to different (syntactically valid) bytes.
    launch = {**data["launch_binding"], "launch_context_sha256": "a" * 64}
    report = review_lesson_application(**{**data, "launch_binding": launch})
    assert report.reason == "provider-receipt-unverified"
    assert report.as_dict()["steps"]["launch_bound"] is True
    assert report.as_dict()["steps"]["provider_received"] is False


def test_corrupt_receipt_flag_is_a_literal_false_not_none_or_truthy():
    data = context()
    from agent_os_execution_service.lesson_learning_loop import parse_receipt_comment
    receipt = parse_receipt_comment(data["receipt_comments"]["LL-15"])
    bad_revision = dict(receipt, source_revision="2020-01-01")
    examples = (
        {"LL-15": serialize_receipt_comment(bad_revision)},
        {"LL-15": None},
        {"LL-15": ""},
        {"LL-15": "invalid"},
        {},
    )
    for item in examples:
        state = review_lesson_application(**{**data, "receipt_comments": item})
        assert state.reason == "use-receipts-unverified"
        assert state.as_dict()["steps"]["use_receipts_correlated"] is False


def test_lookup_with_invalid_subject_fails_closed_without_attribute_errors():
    data = context()
    invalid = replace(data["lookup"], subject=object())
    report = review_lesson_application(**{**data, "lookup": invalid})
    assert report.reason == "selection-unverified"
    assert report.as_dict()["steps"]["selection_verified"] is False


def test_valid_provider_observation_for_other_guidance_cannot_replace_selected_guidance():
    data = context()
    other = ResolvedGuidance(
        "LL-15", REV, "Do the opposite of the selected lesson.",
        "Different guardrail.", guidance_digest(
            "LL-15", REV, "Do the opposite of the selected lesson.", "Different guardrail.",
        ),
    )
    alternate_prompt = compose_context(
        "Follow current GitHub scope.", "Review the changed implementation.", (other,),
    )
    alternate_identity = guidance_identity_sha256([
        (other.lesson_id, other.source_revision, other.digest),
    ])
    # The independent observation is internally consistent, but it is NOT
    # the selected lesson. A changed provider claim cannot replace CKR6.
    altered = {
        "resolved_guidance": (other,),
        "provider_claim": {
            **data["provider_claim"],
            "context_sha256": sha256_text(alternate_prompt),
            "guidance_identity_sha256": alternate_identity,
        },
        "provider_observations": (alternate_prompt,),
        "launch_binding": {
            **data["launch_binding"], "launch_context_sha256": sha256_text(alternate_prompt),
        },
    }
    report = review_lesson_application(**{**data, **altered})
    assert report.reason == "provider-receipt-unverified"
    assert report.as_dict()["steps"]["provider_received"] is False


@pytest.mark.parametrize("identity", [
    str(PR), f"issue:{PR}", "4332", "issue:4332",
])
def test_canonical_numeric_and_prefixed_issue_handoff_identities(identity):
    """A genuine worker request may name the PR or approved parent issue."""
    data = context()
    request = replace(
        data["worker_request"], issue_or_handoff_identity=identity,
        request_id="",
    )
    result = replace(
        data["worker_result"], request_id=request.request_id, result_id="",
    )
    review = review_lesson_application(**{
        **data, "worker_request": request, "worker_result": result,
    })
    assert review.as_dict()["steps"]["coder_change_reported"] is True
    assert review.reason == "application-evidence-complete-causality-unproven"


@pytest.mark.parametrize("identity", [
    "None", "issue:None", "99999", "issue:99999", "no-issue",
])
def test_forged_worker_handoff_reference_not_accepted(identity):
    data = context()
    request = replace(
        data["worker_request"], issue_or_handoff_identity=identity,
        request_id="",
    )
    result = replace(
        data["worker_result"], request_id=request.request_id, result_id="",
    )
    review = review_lesson_application(**{
        **data, "worker_request": request, "worker_result": result,
    })
    assert review.reason == "coder-change-unverified"
    assert review.as_dict()["steps"]["coder_change_reported"] is False
