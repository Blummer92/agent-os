import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_preflight import (
    FailedRepairAttempt,
    LessonRetrievalStatus,
    RepairContext,
    RetryReentryOutcome,
)
from agent_memory_context_manager.repair_lesson_activation import (
    RepairLessonDisposition,
    activate_repair_retry_lessons,
)


def request(**overrides):
    data = dict(
        task_reference="issue:#1873",
        ecosystem_hints=("python",),
        capability_keywords=("testing",),
        target_path_hints=(),
        canonical_rule_refs=(),
        known_knowledge_refs=(),
        specialized_knowledge_required=None,
    )
    data.update(overrides)
    return CodingKnowledgeRequest(**data)


def failed(attempt_id="attempt-1"):
    return FailedRepairAttempt(attempt_id, "repair hypothesis", "validation remained red")


def _title(text):
    return {"type": "title", "title": [{"plain_text": text}]}


def _rich(text):
    return {"type": "rich_text", "rich_text": [{"plain_text": text}]}


def _select(name):
    return {"type": "select", "select": {"name": name}}


def live_row():
    return {
        "object": "page",
        "url": "https://www.notion.so/lesson-51",
        "last_edited_time": "2026-09-04T19:00:00Z",
        "properties": {
            "Lesson ID": _rich("LL-51"),
            "Lesson Learned": _title("Failed repairs must re-enter CKR6"),
            "Status": _select("Applied"),
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Area": _select("Testing"),
            "Applies To": {"type": "multi_select", "multi_select": [{"name": "Notion"}]},
            "Learning Type": _select("Testing lesson"),
            "Source Link": {"type": "url", "url": "https://github.com/Blummer92/agent-os/issues/1362"},
            "Guardrail": _rich("Do not mutate again before retry-specific lesson re-entry."),
            "What To Do Next Time": _rich("Preserve the failed hypothesis, consume CKR6, then continue."),
        },
    }


def test_failed_attempt_automatically_reads_and_records_consumed_before_next_mutation():
    calls = []

    def read(query):
        calls.append(query)
        return {"results": [live_row()], "has_more": False}

    result = activate_repair_retry_lessons(request(), failed(), execute_read=read)
    assert len(calls) == 1
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.CONSUMED
    assert result.lesson_disposition is RepairLessonDisposition.CONSUMED
    assert result.boundary.mutation_admissible is True


def test_each_new_failed_attempt_requires_its_own_activation():
    first = activate_repair_retry_lessons(request(), failed("attempt-1"), execute_read=lambda _: {"results": [live_row()], "has_more": False})
    second = activate_repair_retry_lessons(request(), failed("attempt-2"), execute_read=lambda _: {"results": [live_row()], "has_more": False})
    assert first.attempt.attempt_id != second.attempt.attempt_id
    assert first.attempt.retry_reentry_outcome is RetryReentryOutcome.CONSUMED
    assert second.attempt.retry_reentry_outcome is RetryReentryOutcome.CONSUMED
    assert first.boundary.mutation_admissible is True
    assert second.boundary.mutation_admissible is True


def test_specialized_required_unavailable_fails_closed_and_blocks_mutation():
    result = activate_repair_retry_lessons(
        request(specialized_knowledge_required=True),
        failed(),
        execute_read=None,
    )
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.INSUFFICIENT
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.lesson_disposition is RepairLessonDisposition.CAPABILITY_UNAVAILABLE
    assert result.boundary.mutation_admissible is False
    assert result.boundary.blocking_attempt_id == "attempt-1"


def test_explicit_opt_out_still_requires_a_completed_read():
    calls = []
    result = activate_repair_retry_lessons(
        request(
            ecosystem_hints=(),
            capability_keywords=(),
            specialized_knowledge_required=False,
        ),
        failed(),
        execute_read=lambda query: calls.append(query) or {"results": [], "has_more": False},
        repair_context=RepairContext.CI_DIAGNOSIS,
    )
    assert len(calls) == 1
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.NOT_NEEDED
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.NOT_MATERIAL
    assert result.lesson_disposition is RepairLessonDisposition.NO_RELEVANT_LESSON
    assert result.boundary.mutation_admissible is True


def test_activation_is_retry_specific_and_rejects_already_satisfied_attempt():
    done = FailedRepairAttempt(
        "attempt-1",
        "repair hypothesis",
        "validation remained red",
        RetryReentryOutcome.CONSUMED,
    )
    try:
        activate_repair_retry_lessons(request(), done, execute_read=lambda _: {"results": [], "has_more": False})
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "already has" in str(exc)


def test_verified_no_match_admits_retry_even_when_specialized_declared():
    # #2142: a completed search finding nothing applicable is a verified
    # no-match, distinct from capability failure, and does not block repair.
    result = activate_repair_retry_lessons(
        request(specialized_knowledge_required=True),
        failed(),
        execute_read=lambda _: {"results": [], "has_more": False},
    )
    assert result.lesson_result.lesson_retrieval_status is LessonRetrievalStatus.NOT_NEEDED
    assert result.lesson_result.selection_reason_codes == (
        "no-applicable-lesson-after-complete-snapshot",
    )
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.NOT_MATERIAL
    assert result.lesson_disposition is RepairLessonDisposition.NO_RELEVANT_LESSON
    assert result.boundary.mutation_admissible is True


def test_unsatisfied_explicit_lesson_requirement_still_blocks_retry():
    result = activate_repair_retry_lessons(
        request(
            specialized_knowledge_required=True,
            known_knowledge_refs=("LL-51",),
        ),
        failed(),
        execute_read=lambda _: {"results": [], "has_more": False},
    )
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.boundary.mutation_admissible is False


def test_unreadable_row_in_snapshot_still_blocks_retry():
    result = activate_repair_retry_lessons(
        request(specialized_knowledge_required=True),
        failed(),
        execute_read=lambda _: {"results": [{"object": "page"}], "has_more": False},
    )
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.boundary.mutation_admissible is False


@pytest.mark.parametrize("field,value,error", [
    ("request", None, TypeError),
    ("attempt", None, TypeError),
    ("repair_context", RepairContext.NONE, ValueError),
    ("repair_context", "failed-pr-repair", ValueError),
])
def test_bad_retry_context_cannot_dispatch_a_read(field, value, error):
    calls = []
    inputs = {"request": request(), "attempt": failed(),
              "repair_context": RepairContext.FAILED_PR_REPAIR}
    inputs[field] = value
    with pytest.raises(error):
        activate_repair_retry_lessons(
            **inputs, execute_read=lambda query: calls.append(query),
        )
    assert calls == []


def test_sparse_repair_forces_retrieval_and_records_only_the_current_attempt():
    query = request(ecosystem_hints=(), capability_keywords=())
    previous = failed("this-attempt")
    calls = []
    result = activate_repair_retry_lessons(
        query, previous, execute_read=lambda item: (calls.append(item) or {"results": [], "has_more": False}),
    )
    assert len(calls) == 1
    assert result.attempt.attempt_id == previous.attempt_id
    assert previous.retry_reentry_outcome is None
    assert query.specialized_knowledge_required is None
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.NOT_MATERIAL
    assert result.lesson_disposition is RepairLessonDisposition.NO_RELEVANT_LESSON
    assert result.boundary.mutation_admissible is True


@pytest.mark.parametrize("case,disposition", [
    ("missing-primary", RepairLessonDisposition.UNVERIFIABLE_RELEVANT_LESSON),
    ("conflicting-revision", RepairLessonDisposition.CANDIDATE_DATA_DEFECT),
])
def test_repair_activation_reports_distinct_source_defects_without_admitting(case, disposition):
    first, second = live_row(), live_row()
    if case == "missing-primary":
        first["properties"]["Source Link"]["url"] = None
        rows = [first]
    else:
        second["last_edited_time"] = "2026-09-05T19:00:00Z"
        rows = [first, second]
    result = activate_repair_retry_lessons(
        request(), failed(), execute_read=lambda _: {"results": rows, "has_more": False},
    )
    assert result.lesson_disposition is disposition
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.boundary.mutation_admissible is False
    assert result.boundary.blocking_attempt_id == "attempt-1"
    assert result.lesson_result.selected_lesson_ids == ()
    assert result.lesson_result.authority_created is False


@pytest.mark.parametrize("read_response", [
    {"results": [], "has_more": True},
    {"results": "malformed", "has_more": False},
])
def test_incomplete_negative_snapshot_blocks_retry(read_response):
    result = activate_repair_retry_lessons(
        request(specialized_knowledge_required=False), failed(),
        execute_read=lambda _: read_response,
    )
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.boundary.mutation_admissible is False


@pytest.mark.parametrize("diagnostics", [
    {"read_count": 0},
    {"read_count": 1, "incomplete_reason_code": "unknown-incomplete"},
])
def test_retry_rejects_not_needed_without_completed_read(monkeypatch, diagnostics):
    from dataclasses import replace

    from agent_memory_context_manager import repair_lesson_activation as activation

    reader = lambda _: {"results": [], "has_more": False}
    query = request(specialized_knowledge_required=False)
    complete = activate_repair_retry_lessons(query, failed(), execute_read=reader)
    assert complete.boundary.mutation_admissible is True
    unverified = replace(complete.lesson_result, retrieval_diagnostics=diagnostics)
    monkeypatch.setattr(activation, "orchestrate_lesson_retrieval", lambda *args, **kwargs: unverified)

    result = activate_repair_retry_lessons(query, failed(), execute_read=reader)
    assert result.attempt.retry_reentry_outcome is RetryReentryOutcome.UNAVAILABLE_OR_FAILED
    assert result.boundary.mutation_admissible is False


# --- mutmut survivor killers (#4544 campaign, round 1) ---

@pytest.mark.parametrize("field,value,error,message", [
    ("request", None, TypeError, "request must be a CodingKnowledgeRequest"),
    ("attempt", None, TypeError, "attempt must be a FailedRepairAttempt"),
    ("repair_context", RepairContext.NONE, ValueError,
     "repair_context must be a repair or CI diagnosis context"),
])
def test_activation_rejection_messages_are_exact(field, value, error, message):
    inputs = {"request": request(), "attempt": failed(),
              "repair_context": RepairContext.FAILED_PR_REPAIR}
    inputs[field] = value
    with pytest.raises(error) as excinfo:
        activate_repair_retry_lessons(**inputs, execute_read=None)
    assert str(excinfo.value) == message


def test_already_satisfied_attempt_message_is_exact():
    done = FailedRepairAttempt(
        "attempt-1", "repair hypothesis", "validation remained red",
        RetryReentryOutcome.CONSUMED,
    )
    with pytest.raises(ValueError) as excinfo:
        activate_repair_retry_lessons(request(), done, execute_read=None)
    assert str(excinfo.value) == (
        "failed attempt already has a CKR6 retry re-entry outcome"
    )


def test_admitted_boundary_reason_names_the_recorded_outcome():
    consumed = activate_repair_retry_lessons(
        request(), failed(),
        execute_read=lambda _: {"results": [live_row()], "has_more": False},
    )
    assert consumed.boundary.reason_codes == ("retry-ckr6-reentry-consumed",)
    no_match = activate_repair_retry_lessons(
        request(specialized_knowledge_required=True), failed(),
        execute_read=lambda _: {"results": [], "has_more": False},
    )
    assert no_match.boundary.reason_codes == ("retry-ckr6-reentry-not-material",)


def test_blocked_boundary_reason_is_exact():
    result = activate_repair_retry_lessons(
        request(specialized_knowledge_required=True), failed(), execute_read=None,
    )
    assert result.boundary.reason_codes == (
        "retry-ckr6-reentry-unavailable-or-failed",
    )


def test_unverified_not_needed_reason_code_is_exact(monkeypatch):
    from dataclasses import replace

    from agent_memory_context_manager import repair_lesson_activation as activation

    reader = lambda _: {"results": [], "has_more": False}
    query = request(specialized_knowledge_required=False)
    complete = activate_repair_retry_lessons(query, failed(), execute_read=reader)
    unverified = replace(
        complete.lesson_result, retrieval_diagnostics={"read_count": 0},
    )
    monkeypatch.setattr(
        activation, "orchestrate_lesson_retrieval", lambda *a, **k: unverified,
    )
    result = activate_repair_retry_lessons(query, failed(), execute_read=reader)
    assert result.lesson_result.selection_reason_codes == (
        "retry-assessment-completion-unverified",
    )
    assert result.boundary.reason_codes == (
        "retry-ckr6-reentry-unavailable-or-failed",
    )


@pytest.mark.parametrize("reason,disposition", [
    ("stale-relevant-candidate", RepairLessonDisposition.STALE_RELEVANT_LESSON),
    ("canonical-authority-conflict",
     RepairLessonDisposition.CANONICAL_AUTHORITY_CONFLICT),
    ("candidate-data-defect", RepairLessonDisposition.CANDIDATE_DATA_DEFECT),
    ("duplicate-identity-conflict", RepairLessonDisposition.CANDIDATE_DATA_DEFECT),
    ("malformed-candidate-row", RepairLessonDisposition.CANDIDATE_DATA_DEFECT),
    ("some-other-reason", RepairLessonDisposition.GOVERNANCE_INSUFFICIENT),
])
def test_disposition_reason_codes_are_exact(reason, disposition):
    from types import SimpleNamespace

    from agent_memory_context_manager.repair_lesson_activation import (
        _lesson_disposition,
    )

    result = SimpleNamespace(
        lesson_retrieval_status=LessonRetrievalStatus.INSUFFICIENT,
        selection_reason_codes=(reason,),
        selected_lesson_ids=(),
    )
    assert _lesson_disposition(result) is disposition
