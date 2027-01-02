"""Later-assignment lesson discovery and pinned selection.

Collected through test_ckr6_production_lesson_selection.py.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _protected_coding_fixture,
    _terminal_lines,
    _qa_reader_with,
    _qa_attest_ports,
    _delivery,
    _selection,
    _expected,
    _settled,
    _lesson_evidence,
    _install_connection_subject,
)


def test_stage_1_a_later_assignment_selects_the_active_lesson_without_being_told_its_id(later):
    run = later()
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    lesson = _expected(run.page)[0]
    assert proof.status == "sufficient" and proof.selected_lesson_ids == (lesson,)
    payload, session_payload = run.asked
    assert payload == session_payload, "the worker's session is asked exactly the producer's question"
    assert payload["capability_keywords"] == [MATCHING]
    assert "known_knowledge_refs" not in payload and lesson not in json.dumps(payload)


@pytest.mark.parametrize("criterion, active", [(MATCHING, False), (UNRELATED, True)],
                         ids=["still-dormant", "unrelated-work"])
def test_stage_1_a_dormant_or_irrelevant_lesson_is_not_selected(later, criterion, active):
    run = later(criterion, active=active)
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    assert proof.status == "not-needed" and proof.selected_lesson_ids == ()
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] not in launch["prompt"]


def test_stage_1_a_ticked_box_alone_does_not_make_a_published_lesson_selectable(later, activations):
    run = later(active=True)
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    assert proof.status == "not-needed" and proof.selected_lesson_ids == ()
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] not in launch["prompt"]


def test_stage_1_a_witnessed_lesson_is_selected_and_delivered(later, activations):
    later.page["properties"]["Surface Before Work?"]["checkbox"] = True
    activations(later.page)
    run = later(active=True)
    assert run.reconcile()[0] == "verified-current-head"
    assert _selection(run).selected_lesson_ids == (_expected(run.page)[0],)
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] in launch["prompt"]


def test_stage_1_a_lesson_withdrawn_after_admission_is_never_delivered(later, activations):
    later.page["properties"]["Surface Before Work?"]["checkbox"] = True
    activations(later.page)
    run = later(active=True)
    activations()  # the owner removes the record; the signed admission still names the lesson
    run.reconcile()
    assert run.launches() == []


def test_stage_1_long_criteria_are_read_whole_or_not_at_all():
    from agent_os_execution_service.ckr6_production.autonomous_producer import DirectCkr6Blocked, _criterion_hint_groups
    words = " ".join(f"word{n}" for n in range(300))
    long_criterion, short_criterion = _criterion_hint_groups(
        (SimpleNamespace(text=words), SimpleNamespace(text="Short.")),
    )
    assert " ".join(long_criterion) == words and max(map(len, long_criterion)) <= bridge.MAX_TEXT
    assert short_criterion == ("Short.",)
    with pytest.raises(DirectCkr6Blocked, match="criteria-oversized"):
        _criterion_hint_groups(tuple(SimpleNamespace(text=f"Criterion {n}") for n in range(bridge.MAX_HINTS + 1)))


def test_stage_2_the_selection_names_the_exact_revision_and_digest(later):
    run = later()
    run.reconcile()
    assert tuple(tuple(item) for item in _selection(run).selection) == (_expected(run.page),)


def test_stage_2_a_lesson_edited_after_selection_is_never_launched(later):
    run = later()
    run.page["last_edited_time"] = "2027-01-01T00:00:00.000Z"
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []


def test_stage_3_and_4_the_launch_is_bound_and_the_worker_process_received_that_text(later):
    run = later()
    run.reconcile()
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    task = repository.get_task(run.request.task_id)
    repository.close()
    recorded = _delivery(task)
    assert recorded["guidance_identity_sha256"] == guidance_identity_sha256([_expected(run.page)])
    # Received by the local process. What the model behind the real executable saw is not observable,
    # so the durable record claims a bound launch and nothing more.
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] in launch["prompt"]
    assert recorded["classification"] == LAUNCH_BOUND == "launch-bound-provider-receipt-unverified"


__all__ = [
    "test_stage_1_a_later_assignment_selects_the_active_lesson_without_being_told_its_id",
    "test_stage_1_a_dormant_or_irrelevant_lesson_is_not_selected",
    "test_stage_1_a_ticked_box_alone_does_not_make_a_published_lesson_selectable",
    "test_stage_1_a_witnessed_lesson_is_selected_and_delivered",
    "test_stage_1_a_lesson_withdrawn_after_admission_is_never_delivered",
    "test_stage_1_long_criteria_are_read_whole_or_not_at_all",
    "test_stage_2_the_selection_names_the_exact_revision_and_digest",
    "test_stage_2_a_lesson_edited_after_selection_is_never_launched",
    "test_stage_3_and_4_the_launch_is_bound_and_the_worker_process_received_that_text",
]
