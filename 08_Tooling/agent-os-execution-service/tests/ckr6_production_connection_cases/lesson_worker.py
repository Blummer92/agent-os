"""Lesson delivery, assessment and worker use.

Collected through test_ckr6_production_lesson_worker.py.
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


def test_stage_4_the_worker_assesses_the_signed_lesson_before_it_can_edit(later):
    run = later()
    run.reconcile()
    (launch,) = run.launches()
    assert "--setting-sources=" in launch["argv"] and "mcp__*" not in " ".join(launch["argv"])
    evidence = _lesson_evidence(run)
    assert evidence["outcome"] == "sufficient" and _expected(run.page)[0] in evidence["selected_lesson_ids"]
    assert evidence["guidance_identity_sha256"] == guidance_identity_sha256([_expected(run.page)])
    assert _settled(run).status.value == "completed"
    # The worker's own report of request IDs never upgrades the delivery claim.
    assert _delivery(_settled(run))["classification"] == LAUNCH_BOUND


@pytest.mark.parametrize("decision, reason", [
    ("not_relevant", "ckr6-lesson-required-agent-lesson-not-relevant"),
    ("uncertain", "ckr6-lesson-required-agent-lesson-uncertain"),
])
def test_stage_4_a_refused_assessment_blocks_only_this_attempt(later, decision, reason):
    run = later(decision=decision)
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert _settled(run).status.value == "governance_blocked"
    # The Scheduler's own audit names the reason, not only the worker receipt.
    assert reason.encode() in (run.tmp_path / "scheduler" / "tasks.sqlite").read_bytes()
    assert run.connection()._receipts.read(run.request).blocked_reason_or_none == reason
    assert _lesson_evidence(run)["outcome"] == "refused"
    # The signed admission stays what it was. Nothing relabels it ``not-needed``.
    assert _selection(run).status == "sufficient"
    run.reconcile()
    assert len(run.launches()) == 1, "a refused attempt is never repeated on its own"


@pytest.mark.parametrize("criterion", [MATCHING, UNRELATED], ids=["lesson-exists", "no-lesson-applies"])
def test_stage_4_a_failed_search_starts_nothing_and_can_be_repaired(later, criterion):
    """Even for work no lesson fits: an unread catalogue proves nothing about it."""
    def unavailable(_query):
        raise TimeoutError
    run = later(criterion, outage=unavailable)
    for _ in range(2):
        run.reconcile()
        run.world.tick()
    with pytest.raises(Exception):
        _selection(run)
    assert run.launches() == [] and _settled(run).status.value == "draft"

    run.outage = None
    for _ in range(8):
        if run.world.gh.dispatches:
            run.produced = run.world.run_producer()
        run.world.tick(600)
        run.reconcile()
        if run.launches():
            break
    assert _selection(run).status == ("sufficient" if criterion is MATCHING else "not-needed")
    assert len(run.launches()) == 1 and _settled(run).status.value == "completed"


def test_stage_4_verified_unrelated_work_codes_without_a_lesson_session(later):
    run = later(UNRELATED)
    assert run.reconcile()[0] == "verified-current-head"
    assert _selection(run).status == "not-needed"
    (launch,) = run.launches()
    assert "mcp__*" in " ".join(launch["argv"]) and "--mcp-config" not in launch["argv"]
    assert _settled(run).status.value == "completed" and _lesson_evidence(run) is None


def test_stage_4_an_admission_replaced_during_the_session_admits_nothing(later, monkeypatch):
    """Still verifiable, but no longer the one this launch was admitted under."""
    run = later()
    service = type(run.world.host)
    verify = service.verify_coding_head

    def replaced(self, pr_number, head):
        proof, approval = verify(self, pr_number, head)
        return (proof, approval) if not run.launches() else (proof, "another approval")
    monkeypatch.setattr(service, "verify_coding_head", replaced)
    run.reconcile()
    assert len(run.launches()) == 1
    assert run.connection()._receipts.read(run.request).blocked_reason_or_none == "ckr6-lesson-admission-not-current"


def test_stage_4_an_unpinned_model_refuses_the_launch_and_leaves_the_claim_unused(later):
    run = later()
    connection = run.connection
    run.connection = lambda **changes: connection(**{"worker_environment": {"PATH": "/usr/bin:/bin"}, **changes})
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []
    run.connection = connection
    run.reconcile()
    assert len(run.launches()) == 1, "correcting the host is enough"
    assert _settled(run).status.value == "completed"


def test_stage_5_receiving_a_lesson_is_not_evidence_of_using_it(later):
    """The existing review, fed this run's real selection, launch record and worker output."""
    from agent_os_execution_service.ckr6_application_review import review_lesson_application
    from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject, LookupEvidence
    from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text
    from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson

    run = later()
    run.reconcile()
    assert len(run.launches()) == 1
    lesson, revision, digest = _expected(run.page)
    result = {"status": "sufficient", "operation": "issue-start", "repository": REPO, "issue_number": PR,
              "request_comment_id": 1, "selected_lesson_ids": [lesson],
              "selected_lessons": [{"lesson_id": lesson, "source_revision": revision, "guidance_sha256": digest}]}
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    recorded = _delivery(repository.get_task(run.request.task_id))
    repository.close()
    review = review_lesson_application(
        lookup=LookupEvidence(LandingSubject(REPO, (ISSUE,), PR, A, "task-later"), 1,
                              sha256_text(canonical_json(result)), (SelectedLesson(lesson, revision, digest),)),
        result=result, result_comment_id=2, launch_binding=recorded,
        worker_request=run.request, worker_result=run.connection()._receipts.read(run.request))
    assert dict(review.steps) == {
        "selection_verified": True, "launch_bound": True, "provider_received": False,
        "coder_change_reported": False, "use_receipts_correlated": False, "guardrail_qa_verified": False}
    assert review.reason == "provider-receipt-unverified"


# ---------------------------------------------------------------------- installation


__all__ = [
    "test_stage_4_the_worker_assesses_the_signed_lesson_before_it_can_edit",
    "test_stage_4_a_refused_assessment_blocks_only_this_attempt",
    "test_stage_4_a_failed_search_starts_nothing_and_can_be_repaired",
    "test_stage_4_verified_unrelated_work_codes_without_a_lesson_session",
    "test_stage_4_an_admission_replaced_during_the_session_admits_nothing",
    "test_stage_4_an_unpinned_model_refuses_the_launch_and_leaves_the_claim_unused",
    "test_stage_5_receiving_a_lesson_is_not_evidence_of_using_it",
]
