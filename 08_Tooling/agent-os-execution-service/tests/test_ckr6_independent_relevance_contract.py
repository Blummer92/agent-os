"""Regression contract: a Coder hint cannot suppress independent CKR6 relevance checks.

These are offline provider-backed tests. They do not claim a live Notion
deployment, hosted Coder invocation, or authorization to write lessons.
"""
from __future__ import annotations

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_preflight import (
    FailedRepairAttempt,
    LessonRetrievalStatus,
    RepairContext,
    plan_lesson_preflight,
)
from agent_memory_context_manager.repair_lesson_activation import activate_repair_retry_lessons
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.issue_start_lesson_preflight import (
    activate_issue_start_lesson_preflight,
    resolve_issue_start_materiality,
)
from test_issue_start_lesson_preflight import _lesson


def _read(rows, calls):
    def execute(query):
        calls.append(query)
        return {"results": list(rows), "has_more": False, "next_cursor": None}
    return execute


def _issue_start(*, execute_read, **kwargs):
    return activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=4254,
        task_reference="issue:#4254",
        execute_read=execute_read,
        **kwargs,
    )


def test_false_and_missing_hints_cannot_cancel_issue_start_assessment():
    assert resolve_issue_start_materiality(
        False, known_knowledge_refs=(), library_hints=(),
    ) == (True, "independent-assessment-required")
    assert resolve_issue_start_materiality(
        None, known_knowledge_refs=(), library_hints=(),
    ) == (True, "independent-assessment-required")


def test_false_cannot_hide_relevant_current_lesson_before_coding():
    calls = []
    result = _issue_start(
        specialized_knowledge_required=False,
        capability_keywords=("automation", "repair", "lessons"),
        execute_read=_read([_lesson()], calls),
    )
    assert len(calls) == 1
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["selected_lesson_ids"] == ["LL-63"]
    assert result["substantial_hypothesis_admissible"] is True


def test_no_lesson_needs_complete_canonical_read_before_not_needed():
    calls = []
    result = _issue_start(
        specialized_knowledge_required=False,
        execute_read=_read([], calls),
    )
    assert len(calls) == 1
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["selection_reason_codes"] == [
        "no-applicable-lesson-after-complete-snapshot"
    ]
    assert result["retrieval_diagnostics"]["read_count"] == 1
    assert result["selected_lesson_ids"] == []
    assert result["substantial_hypothesis_admissible"] is True


def test_missing_hints_with_nonempty_corpus_does_not_claim_no_lessons():
    calls = []
    result = _issue_start(
        specialized_knowledge_required=False,
        execute_read=_read([_lesson()], calls),
    )
    assert len(calls) == 1
    assert result["lesson_retrieval_status"] in {"insufficient", "manual-review"}
    assert result["substantial_hypothesis_admissible"] is False


def test_false_cannot_turn_unavailable_notion_into_not_needed():
    result = _issue_start(specialized_knowledge_required=False, execute_read=None)
    assert result["lesson_retrieval_status"] == "insufficient"
    assert result["substantial_hypothesis_admissible"] is False


def test_ckr6_bridge_cannot_be_told_to_skip_required_issue_start_read(monkeypatch):
    envelope = bridge.parse_envelope({
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4254,
        "task_reference": "issue:#4254",
        "specialized_knowledge_required": False,
    })
    assert bridge.classify_envelope(envelope)["retrieval_required"] is True
    calls = []
    from types import SimpleNamespace
    monkeypatch.setattr(
        bridge, "resolve_lesson_read_route",
        lambda: SimpleNamespace(execute_read=_read([], calls), reason_code="configured"),
    )
    result = bridge.execute_envelope(envelope, retrieval_required=False)
    assert len(calls) == 1
    assert result["status"] == "not-needed"


def test_failed_repair_false_is_not_an_opt_out():
    request = CodingKnowledgeRequest(
        task_reference="issue:#4254", specialized_knowledge_required=False,
    )
    assert plan_lesson_preflight(
        request, repair_context=RepairContext.FAILED_PR_REPAIR,
    ).retrieval_required is True
    calls = []
    result = activate_repair_retry_lessons(
        request,
        FailedRepairAttempt("attempt-1", "first patch", "CI still red"),
        execute_read=_read([], calls),
        repair_context=RepairContext.FAILED_PR_REPAIR,
    )
    assert len(calls) == 1
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.NOT_NEEDED
    assert result.boundary.mutation_admissible is True
    assert result.lesson_result.selection_reason_codes == (
        "no-applicable-lesson-after-complete-snapshot",
    )


def test_failed_repair_false_unavailable_source_blocks():
    result = activate_repair_retry_lessons(
        CodingKnowledgeRequest(
            task_reference="issue:#4254", specialized_knowledge_required=False,
        ),
        FailedRepairAttempt("attempt-2", "first patch", "CI still red"),
        execute_read=None,
    )
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.INSUFFICIENT
    assert result.boundary.mutation_admissible is False


def test_incomplete_snapshot_is_not_valid_negative_evidence():
    calls = []
    def incomplete(query):
        calls.append(query)
        return {"results": [], "has_more": True, "next_cursor": None}
    result = _issue_start(specialized_knowledge_required=False, execute_read=incomplete)
    assert len(calls) == 1
    assert result["lesson_retrieval_status"] != "not-needed"
    assert result["substantial_hypothesis_admissible"] is False
