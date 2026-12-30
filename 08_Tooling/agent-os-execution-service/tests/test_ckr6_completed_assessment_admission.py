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
