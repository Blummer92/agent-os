"""Focused fail-closed tests for the route-neutral CKR6 assignment completion."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import assignment_completion as mod
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome

REPO, ISSUE, PR = "Blummer92/agent-os", 4254, 4255
BASE, A, B, M = "0" * 40, "a" * 40, "b" * 40, "e" * 40
CLAIM = {
    "workflow_id": "workflow-4267", "task_id": "stage-b-1", "owner": "system",
    "request_id": "req-1", "repository": REPO, "pr_number": PR, "head_sha": A,
    "issue_number": ISSUE, "assignment_id": "task-4254-direct",
}
ASSIGNMENT = SimpleNamespace(repository=REPO, pr_number=PR, linked_issue_numbers=(ISSUE,),
                             task_id=CLAIM["assignment_id"])


class Transport:
    def __init__(self):
        self.head = B
        self.compare = {
            (BASE, A): {"status": "ahead", "merge_base_commit": {"sha": BASE}, "files": []},
            (A, B): {"status": "ahead", "merge_base_commit": {"sha": A},
                     "files": [{"filename": "src/b.py", "status": "modified"}]},
        }
        self.issue = {"number": ISSUE, "state": "closed", "state_reason": "completed"}

    def read_pull(self, pr):
        assert pr == PR
        return {"head": {"sha": self.head}}

    def read_base_comparison(self, base, head):
        return self.compare.get((base, head), {"status": "diverged"})

    def read_issue(self, number):
        assert number == ISSUE
        return dict(self.issue)


def _outcome(**changes):
    values = dict(
        assignment_id=CLAIM["assignment_id"], repository=REPO, issue_number=ISSUE, pr_number=PR,
        head_sha=B, event_id="qa-1",
        candidate={"evidence_refs": [f"https://github.com/{REPO}/pull/{PR}/commits/{B}"]},
        qa_verdict="pass", qa_evidence_id="qa-run:1.1:2")
    values.update(changes)
    return VerifiedEngineeringOutcome(**values)


@pytest.fixture
def ctx(monkeypatch):
    task = SimpleNamespace(payload={"result": {
        "coding_worker_base_sha": BASE, "coding_worker_files_changed": ["src/b.py"],
        "coding_worker_result_sha": B,
    }})
    state = SimpleNamespace(task=task, qa=_outcome(), learning="learning-proposal-staged",
                            audit=[], transport=Transport())
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    monkeypatch.setattr(dispatch, "require_completed_coding_task", lambda _r, _c: state.task)
    host = SimpleNamespace(after_verified_qa=lambda _m, *, expected_outcome: state.learning)
    state.completion = mod.AssignmentCompletion(
        scheduler_repository=object(), scheduler_claim=dict(CLAIM),
        task_metadata=TrustedTaskMetadata(task_id="stage-b-1", repository=REPO,
                                          linked_issue_numbers=(ISSUE,), task_reference="stage"),
        trusted_coder_host=host, read_verified_qa=lambda _t: state.qa,
        transport=state.transport, audit_log=SimpleNamespace(write=state.audit.append))
    return state


def _proof(head=B, pr=PR):
    return SimpleNamespace(pr_number=pr, head_sha=head)


def _merged(**changes):
    pull = {"number": PR, "state": "closed", "merged": True, "merge_commit_sha": M,
            "head": {"sha": B}, "base": {"ref": "main"}}
    pull.update(changes)
    return pull


def test_completion_refuses_a_different_owner_assignment(ctx):
    from copy import copy
    foreign = copy(ASSIGNMENT)
    foreign.task_id = CLAIM["task_id"]
    assert ctx.completion.after_coding(foreign, _proof()) is None
    assert ctx.completion.terminal(foreign, _merged()) is None
    assert ctx.audit == []


def test_after_coding_happy_path_and_verdicts(ctx):
    assert ctx.completion.after_coding(ASSIGNMENT, _proof()).state == "awaiting-governed-merge"
    ctx.qa = _outcome(qa_verdict="fail")
    assert ctx.completion.after_coding(ASSIGNMENT, _proof()).state == "repair-task-approval-required"
    ctx.qa = None
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.reason) == ("qa-pending", "learning-qa-evidence-unavailable")


def test_verified_autonomous_zero_selection_reaches_post_qa_ckr5(ctx):
    """Use the authenticated head proof, never an arbitrary worker assertion."""
    from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateReceipt

    observed = []
    ctx.completion._host = SimpleNamespace(after_verified_qa=lambda metadata, **kwargs: (
        observed.append((metadata, kwargs)) or "learning-outcome-recorded"))
    proof = AggregateReceipt(
        repository=REPO, pr_number=PR, head_sha=B,
        producer_run_id="123", receipt_digest="d" * 64,
        status="not-needed", task_approval_id="owner-record",
        issue_number=ISSUE, result_digest="e" * 64)
    step = ctx.completion.after_coding(ASSIGNMENT, proof)
    assert step.state == "awaiting-governed-merge"
    assert len(observed) == 1
    assert observed[0][0].task_id == CLAIM["assignment_id"]
    assert observed[0][1]["expected_outcome"] == ctx.qa
    assert observed[0][1]["trusted_head_proof"] is proof

    proof_with_lessons = mod.AggregateReceipt(
        repository=REPO, pr_number=PR, head_sha=B,
        producer_run_id="124", receipt_digest="f" * 64,
        status="sufficient", task_approval_id="owner-record",
        issue_number=ISSUE, result_digest="1" * 64,
        selection=(("LL-7", "revision", "a" * 64),),
        selected_lesson_ids=("LL-7",))
    step = ctx.completion.after_coding(ASSIGNMENT, proof_with_lessons)
    assert step.state == "awaiting-governed-merge"
    assert "trusted_head_proof" not in observed[1][1]


@pytest.mark.parametrize("learning", [
    "learning-intake-unavailable", "learning-host-disabled",
    "learning-evidence-changed", "learning-preflight-binding-invalid",
    "learning-stage-unconfirmed",
    "learning-handoff-unavailable:learning-stage-conflict",
])
def test_passed_qa_cannot_claim_merge_handoff_without_staged_learning(ctx, learning):
    """Even a valid no-lesson disposition must be recorded, not inferred."""
    ctx.learning = learning
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.head_sha, step.reason) == ("learning-pending", B, learning)
    assert ctx.audit == []


@pytest.mark.parametrize("learning", [
    "learning-outcome-recorded", "learning-event-already-staged",
    "learning-proposal-staged",
])
def test_verified_staged_lesson_decision_allows_governed_merge_handoff(ctx, learning):
    ctx.learning = learning
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.head_sha, step.reason) == (
        "awaiting-governed-merge", B, learning,
    )


def test_failed_qa_still_requires_repair_when_learning_staging_unavailable(ctx):
    ctx.qa = _outcome(qa_verdict="fail")
    ctx.learning = "learning-intake-unavailable"
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.head_sha, step.reason) == (
        "repair-task-approval-required", B, "learning-intake-unavailable",
    )


@pytest.mark.parametrize("verdict", [None, "qualified", True])
def test_missing_or_ambiguous_verdict_is_pending_never_pass(ctx, verdict):
    ctx.qa = _outcome(qa_verdict=verdict)
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.reason) == ("qa-pending", "qa-verdict-missing")


@pytest.mark.parametrize("change", [
    "files", "result-sha", "renamed", "extra-file", "merge-base", "behind", "oversized",
    "base-not-ancestor", "no-result-files", "missing-result-sha", "boolean-result-sha",
])
def test_published_commit_must_be_exactly_the_verified_worker_output(ctx, change):
    delta = ctx.transport.compare[(A, B)]
    result = ctx.task.payload["result"]
    if change == "files":
        result["coding_worker_files_changed"] = ["src/a.py"]
    elif change == "result-sha":
        result["coding_worker_result_sha"] = "c" * 40
    elif change == "missing-result-sha":
        result["coding_worker_result_sha"] = None
    elif change == "boolean-result-sha":
        result["coding_worker_result_sha"] = True
    elif change == "renamed":
        delta["files"][0]["status"] = "renamed"
    elif change == "extra-file":
        delta["files"].append({"filename": "src/other.py", "status": "added"})
    elif change == "merge-base":
        delta["merge_base_commit"] = {"sha": BASE}
    elif change == "behind":
        delta["status"] = "diverged"
    elif change == "oversized":
        delta["files"] = [{"filename": f"f{i}", "status": "modified"} for i in range(300)]
        result["coding_worker_files_changed"] = [f"f{i}" for i in range(300)]
    elif change == "base-not-ancestor":
        ctx.transport.compare[(BASE, A)] = {"status": "diverged"}
    elif change == "no-result-files":
        result["coding_worker_files_changed"] = []
    assert ctx.completion.after_coding(ASSIGNMENT, _proof()).state == "coding-output-unattributed"


@pytest.mark.parametrize("evidence_id", [None, "", " ", False, 1])
def test_qa_without_v2_evidence_identity_never_enters_learning(ctx, evidence_id):
    ctx.qa = _outcome(qa_evidence_id=evidence_id)
    step = ctx.completion.after_coding(ASSIGNMENT, _proof())
    assert (step.state, step.reason) == ("qa-pending", "learning-qa-evidence-binding-invalid")
    assert ctx.audit == []


def test_shared_qa_validator_requires_v2_verdict_and_evidence(ctx):
    metadata = ctx.completion._metadata
    for broken, expected in (
        (_outcome(qa_verdict=None), "qa-verdict-missing"),
        (_outcome(qa_verdict="skip"), "qa-verdict-missing"),
        (_outcome(qa_evidence_id=None), "learning-qa-evidence-binding-invalid"),
    ):
        ctx.qa = broken
        status, verified = mod.verify_task_qa_outcome(
            metadata, task_id=CLAIM["assignment_id"], pr=PR, head=B,
            read_verified_qa=lambda _task: ctx.qa,
            read_current_pr_head=lambda _pr: B)
        assert (status, verified) == (expected, None)


def test_unsettled_foreign_or_unpublished_coding_is_not_continued(ctx):
    assert ctx.completion.after_coding(ASSIGNMENT, _proof(head=A)).state == "coding-output-unpublished"
    assert ctx.completion.after_coding(ASSIGNMENT, _proof(pr=PR + 1)) is None
    other = SimpleNamespace(repository=REPO, pr_number=PR, linked_issue_numbers=(ISSUE + 1,))
    assert ctx.completion.after_coding(other, _proof()) is None
    ctx.task = None
    assert ctx.completion.after_coding(ASSIGNMENT, _proof()) is None


def test_terminal_requires_merged_qa_pass_staged_learning_and_closed_issue(ctx):
    step = ctx.completion.terminal(ASSIGNMENT, _merged())
    assert step.state == "terminal-completed" and ctx.audit == [step.terminal]
    record = step.terminal
    assert record["terminal_id"] == mod.terminal_id(REPO, PR, M)
    assert record["qa_evidence_id"] == "qa-run:1.1:2"
    assert ctx.completion.terminal(ASSIGNMENT, _merged()).terminal == record  # stable identity


@pytest.mark.parametrize("pull, state", [
    ({"merged": False, "merge_commit_sha": None}, "pr-closed-unmerged"),
    ({"base": {"ref": "release"}}, "merged-evidence-invalid"),
    ({"merge_commit_sha": "short"}, "merged-evidence-invalid"),
])
def test_terminal_refuses_unmerged_or_malformed_merges(ctx, pull, state):
    assert ctx.completion.terminal(ASSIGNMENT, _merged(**pull)).state == state
    assert ctx.audit == []


def test_open_or_foreign_pull_is_not_terminal(ctx):
    assert ctx.completion.terminal(ASSIGNMENT, _merged(state="open")) is None
    assert ctx.completion.terminal(ASSIGNMENT, _merged(number=PR + 1)) is None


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
