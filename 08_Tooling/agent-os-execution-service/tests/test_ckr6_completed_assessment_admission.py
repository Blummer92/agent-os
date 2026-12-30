"""Completed-assessment admission regression tests for #4254."""

import pytest

from agent_memory_context_manager.lesson_retrieval_orchestrator import (
    COMPLETE_ASSESSMENT_NOT_NEEDED_REASON,
)
from agent_os_execution_service import ckr6_github_bridge as bridge

from test_ckr6_model_gateway import (
    build,
    not_needed_result,
    request,
    repair,
)


def completed_result(envelope, request_id, **changes):
    result = not_needed_result(envelope, request_id)
    result.update(
        retrieval_required=True,
        notion_read_performed=True,
        selected_lessons=[],
    )
    if envelope.operation == "issue-start":
        result["reason_codes"] = [
            COMPLETE_ASSESSMENT_NOT_NEEDED_REASON
        ]
    else:
        result.update(
            materiality_source=bridge.FAILED_REPAIR_ASSESSMENT_COMPLETE,
            lesson_disposition="not-material",
            retry_reentry_outcome="not-material",
        )
    result.update(changes)
    return result


@pytest.mark.parametrize("factory", [request, repair])
def test_completed_assessment_can_admit(factory):
    gateway, store, backend, _ = build(producer=completed_result)
    outcome = gateway.invoke(factory(library_hints=()))

    assert outcome.admitted is True
    assert len(backend.calls) == 1
    assert outcome.admission.selected_lesson_ids == ()


@pytest.mark.parametrize("factory", [request, repair])
def test_completed_empty_snapshot_cannot_dismiss_explicit_library(factory):
    gateway, store, backend, _ = build(producer=completed_result)
    outcome = gateway.invoke(factory(library_hints=("pydantic",)))

    assert outcome.admitted is False
    assert outcome.reason == "materiality-downgrade"
    assert backend.calls == []


@pytest.mark.parametrize("factory", [request, repair])
def test_legacy_not_needed_cannot_admit(factory):
    gateway, store, backend, _ = build(producer=not_needed_result)
    outcome = gateway.invoke(factory())

    assert outcome.admitted is False
    assert outcome.reason == "repository-r07-boundary-not-admitted"
    assert backend.calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"notion_read_performed": False},
        {"notion_read_performed": None},
        {"retrieval_required": False},
        {"retrieval_required": None},
        {"selected_lesson_ids": ["LL-FORGED"]},
        {"execution_authorized": True},
    ],
)
@pytest.mark.parametrize("factory", [request, repair])
def test_missing_or_forged_assessment_evidence_cannot_admit(
    factory, change
):
    def producer(envelope, request_id):
        return completed_result(envelope, request_id, **change)

    gateway, store, backend, _ = build(producer=producer)
    outcome = gateway.invoke(factory())

    assert outcome.admitted is False
    assert backend.calls == []


# --- mutmut survivor killers (#4544 campaign, round 1) ---

def _complete_payload(**changes):
    payload = {
        "operation": "failed-repair",
        "status": "not-needed",
        "selected_lesson_ids": [],
        "selected_lessons": [],
        "retrieval_required": True,
        "notion_read_performed": True,
        "materiality_source": bridge.FAILED_REPAIR_ASSESSMENT_COMPLETE,
        "lesson_disposition": "no-relevant-lesson",
        "retry_reentry_outcome": "not-material",
        "reason_codes": ["retry-ckr6-reentry-not-material"],
    }
    payload.update(changes)
    return payload


def test_complete_assessment_proof_accepts_verified_no_match():
    assert bridge.result_proves_complete_assessment(_complete_payload()) is True


@pytest.mark.parametrize("changes", [
    {"status": "sufficient"},
    {"status": "insufficient"},
    {"selected_lesson_ids": ["LL-1"]},
    {"materiality_source": "caller-asserted-material"},
    {"operation": "lesson-candidate"},
    {"operation": "unknown-operation"},
])
def test_complete_assessment_proof_refuses_forged_shapes(changes):
    assert bridge.result_proves_complete_assessment(
        _complete_payload(**changes)
    ) is False


@pytest.mark.parametrize("operation,flag", [
    ("issue-start", "substantial_hypothesis_admissible"),
    ("failed-repair", "mutation_admissible"),
])
@pytest.mark.parametrize("status", ["insufficient", "manual-review", "unavailable-safe-fallback"])
def test_blocked_status_never_admits_whatever_the_flag_claims(operation, flag, status):
    payload = {"operation": operation, "status": status, flag: True,
               "selected_lesson_ids": [], "retrieval_required": True,
               "notion_read_performed": True}
    assert bridge.ckr6_result_admits_boundary(payload) is False


@pytest.mark.parametrize("payload,operation,message", [
    ({"substantial_hypothesis_admissible": "yes"}, "issue-start",
     "CKR6 result admission flag must be a boolean"),
    ({"substantial_hypothesis_admissible": True, "mutation_admissible": True},
     "issue-start", "issue-start result must not claim mutation admission"),
    ({"substantial_hypothesis_admissible": True, "status": 7}, "issue-start",
     "CKR6 result status must be a string"),
    ({"substantial_hypothesis_admissible": True, "status": "insufficient"},
     "issue-start", "CKR6 result status contradicts its admission flag"),
    ({"substantial_hypothesis_admissible": True}, "failed-repair",
     "failed-repair result must not claim first-hypothesis admission"),
    ({"mutation_admissible": "yes"}, "failed-repair",
     "CKR6 result admission flag must be a boolean"),
    ({"mutation_admissible": True, "status": "bogus"}, "failed-repair",
     "CKR6 result status contradicts its admission flag"),
    ({"mutation_admissible": True, "status": "insufficient",
      "retry_reentry_outcome": "not-material"}, "failed-repair",
     "CKR6 result status contradicts its admission flag"),
    ({"mutation_admissible": True, "status": "insufficient",
      "retry_reentry_outcome": "unavailable-or-failed"}, "failed-repair",
     "CKR6 result status contradicts its admission flag"),
    ({"substantial_hypothesis_admissible": True}, "lesson-candidate",
     "learning result must not claim admission"),
])
def test_admission_semantics_error_messages_are_exact(payload, operation, message):
    with pytest.raises(ValueError) as excinfo:
        bridge._check_admission_semantics(payload, operation)
    assert str(excinfo.value) == message


@pytest.mark.parametrize("status", ["sufficient", "not-needed"])
def test_unknown_operation_never_admits(status):
    payload = {"operation": "lesson-candidate", "status": status,
               "selected_lesson_ids": ["LL-51"], "selected_lessons": [],
               "retrieval_required": True, "notion_read_performed": True,
               "substantial_hypothesis_admissible": True,
               "mutation_admissible": True}
    assert bridge.ckr6_result_admits_boundary(payload) is False
