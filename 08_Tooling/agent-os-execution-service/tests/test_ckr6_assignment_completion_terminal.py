"""Terminal and retirement contracts for the CKR6 assignment-completion route."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import assignment_completion as mod
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome
from test_ckr6_assignment_completion import (
    A, B, BASE, M, REPO, ISSUE, PR, CLAIM, ASSIGNMENT,
    Transport, _outcome, _proof, _merged, ctx,
)

@pytest.mark.parametrize("setup, state", [
    ("qa-fail", "merged-qa-not-passed"),
    ("qa-missing", "merged-qa-unverified"),
    ("qa-other-head", "merged-qa-unverified"),
    ("task-unsettled", "merged-coding-unsettled"),
    ("learning", "learning-pending"),
    ("issue-open", "merged-closure-pending"),
    ("issue-is-pr", "merged-evidence-invalid"),
])
def test_terminal_never_retires_before_every_obligation(ctx, setup, state):
    if setup == "qa-fail":
        ctx.qa = _outcome(qa_verdict="fail")
    elif setup == "qa-missing":
        ctx.qa = None
    elif setup == "qa-other-head":
        ctx.qa = _outcome(head_sha=A)
    elif setup == "task-unsettled":
        ctx.task = None
    elif setup == "learning":
        ctx.learning = "learning-stage-unconfirmed"
    elif setup == "issue-open":
        ctx.transport.issue["state"] = "open"
    elif setup == "issue-is-pr":
        ctx.transport.issue["pull_request"] = {}
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == state and step.terminal is None and ctx.audit == []


@pytest.mark.parametrize("learning", [
    "learning-proposal-staged", "learning-outcome-recorded", "learning-event-already-staged",
])
def test_recorded_learning_retires_the_assignment_whatever_the_publisher_does(ctx, learning):
    ctx.learning = learning
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "terminal-completed" and step.terminal["learning_status"] == learning


@pytest.mark.parametrize("learning", [
    "learning-publication-verified", "learning-publication-blocked",
    "learning-existing-lesson-verified", "learning-publication-queued",
    "learning-publication-unconfirmed",
])
def test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded(ctx, learning):
    ctx.learning = learning
    assert ctx.completion.after_coding(ASSIGNMENT, _proof()).state == "learning-pending"
    assert ctx.completion.terminal(ASSIGNMENT, _merged()).state == "learning-pending"
    assert ctx.audit == []


@pytest.mark.parametrize("learning", [
    "learning-stage-unconfirmed", "learning-handoff-unavailable", "learning-host-disabled",
    "learning-handoff-unavailable:journal-entry-corrupt",
    "learning-evidence-changed",
])
def test_unstaged_learning_blocks_retirement(ctx, learning):
    ctx.learning = learning
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "learning-pending" and ctx.audit == []


def test_issue_readback_must_name_the_issue(ctx):
    ctx.transport.issue.pop("number")
    assert ctx.completion.terminal(ASSIGNMENT, _merged()).state == "merged-evidence-invalid"


@pytest.mark.parametrize("reason, state", [
    ("not_planned", "terminal-closed-not_planned"), (None, "terminal-closed-unspecified"),
])
def test_non_completed_closure_is_a_distinct_terminal(ctx, reason, state):
    ctx.transport.issue["state_reason"] = reason
    assert ctx.completion.terminal(ASSIGNMENT, _merged()).state == state


@pytest.mark.parametrize("change", [
    {"task_id": "other"}, {"linked_issue_numbers": (ISSUE + 1,)},
])
def test_bindings_must_match_the_original_claim(change):
    values = dict(task_id="stage-b-1", repository=REPO, linked_issue_numbers=(ISSUE,),
                  task_reference="stage")
    values.update(change)
    with pytest.raises(ValueError, match="completion-bindings-invalid"):
        mod.AssignmentCompletion(
            scheduler_repository=object(), scheduler_claim=dict(CLAIM),
            task_metadata=TrustedTaskMetadata(**values),
            trusted_coder_host=SimpleNamespace(after_verified_qa=lambda *_a, **_k: None),
            read_verified_qa=lambda _t: None, transport=Transport(),
            audit_log=SimpleNamespace(write=lambda _r: None))


@pytest.mark.parametrize("change", [
    "result-sha", "missing-result-sha", "files", "foreign-commit", "merge-base",
])
def test_terminal_rechecks_worker_attribution_before_audit(ctx, change):
    result = ctx.task.payload["result"]
    if change == "result-sha":
        result["coding_worker_result_sha"] = "c" * 40
    elif change == "missing-result-sha":
        result["coding_worker_result_sha"] = None
    elif change == "files":
        result["coding_worker_files_changed"] = ["other.py"]
    elif change == "foreign-commit":
        ctx.transport.compare[(A, B)]["files"] = [
            {"filename": "other.py", "status": "modified"}]
    elif change == "merge-base":
        ctx.transport.compare[(A, B)]["merge_base_commit"] = {"sha": BASE}
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "merged-coding-unattributed"
    assert step.terminal is None and ctx.audit == []


# Captured at import, before the ``ctx`` fixture replaces it with a stub.
from agent_os_execution_service.ckr6_scheduler_dispatch import (  # noqa: E402
    require_completed_coding_task as _real_require_completed_coding_task,
)


@pytest.mark.parametrize("task_owner, continues", [("system", True), ("other-owner", False)])
def test_after_coding_uses_the_real_owner_check(ctx, monkeypatch, task_owner, continues):
    """The autonomous route must not continue a task owned by another Scheduler claim."""
    from workflow_scheduler.models import TaskMode, TaskStatus
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch

    monkeypatch.setattr(dispatch, "require_completed_coding_task",
                        _real_require_completed_coding_task)
    monkeypatch.setattr(dispatch, "require_protected_scheduler_store", lambda _repo: None)
    task = SimpleNamespace(
        id=CLAIM["task_id"], workflow_id=CLAIM["workflow_id"], owner=task_owner,
        idempotency_key=CLAIM["request_id"], action="coding-worker:implement",
        mode=TaskMode.PRODUCTION, production_ready=True, status=TaskStatus.COMPLETED,
        lease_lock=None, payload={"coding_worker_request_id": CLAIM["request_id"],
                                  "result": ctx.task.payload["result"]})
    ctx.completion._repository = SimpleNamespace(
        get_task=lambda tid: task if tid == CLAIM["task_id"] else None)
    consulted = []
    ctx.completion._read_qa = lambda t: consulted.append(t) or ctx.qa
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    if continues:
        assert step.state == "awaiting-governed-merge"
        assert consulted
    else:
        assert step is None
        assert consulted == []


def test_terminal_exact_steps_and_record(ctx):
    # Every terminal branch pins state, head, reason, and terminal exactly.
    def step_tuple(step):
        return (step.state, step.head_sha, step.reason, step.terminal)
    assert step_tuple(ctx.completion.terminal(
        ASSIGNMENT, _merged(merged=False))) == (
        "pr-closed-unmerged", B, None, None)
    for pull in ({"state": "merged"}, {"base": {"ref": "other"}},
                 {"merge_commit_sha": "nope"}, {"merge_commit_sha": None},
                 {"head": {"sha": "nope"}}, {"head": {"sha": None}},
                 {"head": None}):
        assert step_tuple(ctx.completion.terminal(
            ASSIGNMENT, _merged(**pull))) == (
            "merged-evidence-invalid", pull.get("head", {"sha": B}) and
            (pull["head"] or {}).get("sha") if "head" in pull else B,
            None, None), pull
    ctx.task = None
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "merged-coding-unsettled", B, None, None)


def test_terminal_exact_qa_learning_and_issue_branches(ctx):
    def step_tuple(step):
        return (step.state, step.head_sha, step.reason, step.terminal)
    ctx.qa = None
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "merged-qa-unverified"
    assert step.head_sha == B and step.terminal is None
    assert isinstance(step.reason, str) and step.reason
    ctx.qa = _outcome(qa_verdict="fail")
    ctx.learning = "learning-proposal-staged"
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "merged-qa-not-passed", B, "learning-proposal-staged", None)
    ctx.qa = _outcome()
    ctx.learning = "learning-stage-unconfirmed"
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "learning-pending", B, "learning-stage-unconfirmed", None)
    ctx.learning = "learning-proposal-staged"
    ctx.transport.issue = {"number": ISSUE + 1, "state": "closed",
                           "state_reason": "completed"}
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "merged-evidence-invalid", B, None, None)
    ctx.transport.issue = {"number": ISSUE, "state": "closed",
                           "state_reason": "completed",
                           "pull_request": {}}
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "merged-evidence-invalid", B, None, None)
    ctx.transport.issue = {"number": ISSUE, "state": "open",
                           "state_reason": None}
    assert step_tuple(ctx.completion.terminal(ASSIGNMENT, _merged())) == (
        "merged-closure-pending", B, None, None)
    # Exact terminal record, including non-string state_reason handling.
    ctx.transport.issue = {"number": ISSUE, "state": "closed",
                           "state_reason": "completed"}
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    expected = {
        "event": "ckr6-assignment-terminal",
        "schema": mod.TERMINAL_SCHEMA,
        "terminal_id": mod.terminal_id(REPO, PR, M),
        "assignment_id": CLAIM["assignment_id"],
        "repository": REPO,
        "issue_number": ISSUE,
        "pr_number": PR,
        "merged_head": B,
        "merge_commit": M,
        "issue_state": "closed",
        "state_reason": "completed",
        "qa_evidence_id": "qa-run:1.1:2",
        "learning_status": "learning-proposal-staged",
        "outcome": "terminal-completed",
    }
    assert (step.state, step.head_sha, step.reason) == (
        "terminal-completed", B, None)
    assert step.terminal == expected
    assert ctx.audit == [expected]
    ctx.transport.issue = {"number": ISSUE, "state": "closed",
                           "state_reason": 7}
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "terminal-closed-unspecified"
    assert step.terminal["state_reason"] is None
    assert step.terminal["outcome"] == "terminal-closed-unspecified"
    ctx.transport.issue = {"number": ISSUE, "state": "closed",
                           "state_reason": ""}
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "terminal-closed-unspecified"
    assert step.terminal["state_reason"] == ""


def test_terminal_unattributed_exact_and_learning_call_binding(ctx):
    ctx.task.payload["result"]["coding_worker_result_sha"] = "c" * 40
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert (step.state, step.head_sha, step.reason, step.terminal) == (
        "merged-coding-unattributed", B, None, None)
    # The learning port receives this exact outcome and metadata.
    ctx.task.payload["result"]["coding_worker_result_sha"] = B
    seen = []
    ctx.completion._host = SimpleNamespace(
        after_verified_qa=lambda metadata, *, expected_outcome: (
            seen.append((metadata, expected_outcome))
            or "learning-proposal-staged"))
    assert ctx.completion.terminal(ASSIGNMENT, _merged()).state == \
        "terminal-completed"
    assert len(seen) == 1
    assert seen[0][1] is ctx.qa
    assert seen[0][0].task_id == CLAIM["assignment_id"]
    assert seen[0][0].repository == REPO
