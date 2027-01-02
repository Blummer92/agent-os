"""QA handoff, governed completion, audit, and retirement.

Imported by test_ckr6_autonomous_e2e.py so existing exact pytest/JUnit test IDs remain stable.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _CONTEXT,
    _SOURCE,
    _ts,
    _ancestors,
    _child_reserve_dispatch,
    _protected_coding_fixture,
    _completion_world,
    _states,
    _drive_to_published_b,
    _terminal_lines,
)


def test_completed_coding_continues_to_qa_merge_closure_and_retirement(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    assert _states(world) == ["qa-pending"]  # COMPLETED task never re-enters coding
    assert _states(world) == ["qa-pending"]
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    assert _states(world) == ["awaiting-governed-merge"]
    assert len(ctx.staged) == 1 and ctx.launches == [ctx.launches[0]]
    # Governed merge happens outside the host; the issue is still open.
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    assert _states(world) == ["merged-closure-pending"]
    assert not ctx.audit_path.read_text()
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "completed"
    assert _states(world) == ["terminal-completed"]
    lines = _terminal_lines(ctx.audit_path)
    assert len(lines) == 1 and lines[0]["outcome"] == "terminal-completed"
    assert lines[0]["merged_head"] == B and lines[0]["merge_commit"] == MAIN
    assert lines[0]["qa_evidence_id"] == "qa-run:456.1:789"
    assert world.store.retired(REPO, PR) == (MAIN, lines[0]["terminal_id"])
    assert world.host.reconcile() == ()  # retired: out of the sweep, still not revoked
    assert world.store.read_active(REPO, PR) is not None
    assert ("agent-os-ckr6-status[bot]", f"/repos/{REPO}/issues/{ISSUE}") not in world.gh.writes
    assert len(ctx.launches) == 1
    ctx.repository.close()


def test_failed_independent_qa_requires_new_repair_approval(world, tmp_path):
    ctx = _completion_world(world, tmp_path, verdict="fail")
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["repair-task-approval-required"]
    assert len(ctx.staged) == 1 and len(ctx.launches) == 1  # no repair loop
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "completed"
    assert _states(world) == ["merged-qa-not-passed"]
    assert world.store.retired(REPO, PR) is None
    ctx.repository.close()


def test_unattributed_published_commit_never_reaches_qa(world, tmp_path):
    ctx = _completion_world(world, tmp_path, result_sha=C)
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["coding-output-unattributed"]
    assert ctx.staged == []
    ctx.repository.close()


def test_closed_unmerged_pr_is_not_retired(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    ctx.publish_qa()
    world.gh.pr_state = "closed"
    assert _states(world) == ["pr-closed-unmerged"]
    assert world.store.retired(REPO, PR) is None
    ctx.repository.close()


def test_crash_between_terminal_audit_and_retirement_recovers_once(world, tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedApprovalState

    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "not_planned"
    original = ProtectedApprovalState.retire

    def crash(*_args, **_kwargs):
        raise RuntimeError("host killed after the audit write")

    monkeypatch.setattr(ProtectedApprovalState, "retire", crash)
    assert _states(world) == ["retry-pending"]
    assert world.store.retired(REPO, PR) is None
    monkeypatch.setattr(ProtectedApprovalState, "retire", original)
    assert _states(world) == ["terminal-closed-not_planned"]
    lines = _terminal_lines(ctx.audit_path)
    assert len(lines) == 2 and lines[0] == lines[1]  # at-least-once, same terminal id
    assert world.store.retired(REPO, PR) == (MAIN, lines[0]["terminal_id"])
    assert _states(world) == []
    ctx.repository.close()


def test_restarted_host_resumes_completion_without_recoding(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    assert _states(world) == ["qa-pending"]
    # Host restart: fresh service objects on the same protected volume.
    world.host = world.producer
    ctx.install(world.host)
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    assert len(ctx.launches) == 1 and len(ctx.staged) == 1
    ctx.repository.close()


__all__ = [
    "test_completed_coding_continues_to_qa_merge_closure_and_retirement",
    "test_failed_independent_qa_requires_new_repair_approval",
    "test_unattributed_published_commit_never_reaches_qa",
    "test_closed_unmerged_pr_is_not_retired",
    "test_crash_between_terminal_audit_and_retirement_recovers_once",
    "test_restarted_host_resumes_completion_without_recoding",
]
