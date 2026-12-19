"""PR #4437 negative writer mutation lane: observable contracts of the claim,
settlement, approval-decision and workflow writers.

Each test pins a behaviour a surviving mutant changed at 09b7b02: exact
refusal messages, every audit validator condition on its own, the claim's
holder binding, snapshot fencing of workflow writes and the content of the
audit rows these writers commit. Real SQLite only; no provider dispatch.
"""
from __future__ import annotations

import json
import re
import sqlite3
from types import SimpleNamespace

import pytest
from workflow_scheduler.audit.audit_logger import AuditEvent
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus,
    WorkflowMode, WorkflowPlan, WorkflowStatus,
)
from workflow_scheduler.repository import SQLiteRepository

from _holder_cgroup import FakeHolderCgroup

REQ = "req-job"


@pytest.fixture(autouse=True)
def holder(monkeypatch, tmp_path):
    cgroup = FakeHolderCgroup(monkeypatch, tmp_path, SQLiteRepository)
    yield cgroup


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "qa4437-negative.sqlite")


def raw(db, sql, args=()):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


def write(db, sql, args=()):
    with sqlite3.connect(db) as conn:
        conn.execute(sql, args)


def worker(repo, *, status=WorkflowStatus.RUNNING):
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=status, tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="coding-worker:fix",
        idempotency_key=REQ, mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQ}))


def pending(repo, task_id="t1", *, approval=True):
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf1", title="t", created_by="owner", tasks=[task_id]))
    repo.create_task(Task(
        id=task_id, workflow_id="wf1", type="test", owner="owner", action="read:x",
        idempotency_key=task_id, status=TaskStatus.APPROVAL_PENDING))
    if approval:
        repo.create_approval_request(ApprovalRequest(
            id="ap-" + task_id, task_id=task_id, requested_by="owner"))


def event(event_type, *, task_id="t1", workflow_id="wf1", status_after="approved",
          details=None):
    return AuditEvent(timestamp="2026-12-19T00:00:00Z", event_type=event_type,
                      task_id=task_id, workflow_id=workflow_id,
                      status_before="approval_pending", status_after=status_after,
                      details={} if details is None else details)


def traced(repo, call):
    sent = []
    conn = repo._get_connection()
    conn.set_trace_callback(sent.append)
    try:
        result = call()
    finally:
        conn.set_trace_callback(None)
    return result, sent


_KEYWORDS = frozenset("""
    SELECT FROM WHERE AND OR NOT EXISTS IN IS NULL UPDATE SET INSERT INTO VALUES
    ORDER BY DESC ASC LIMIT CASE WHEN THEN ELSE END BEGIN IMMEDIATE COMMIT ROLLBACK
    COALESCE REPLACE
""".split())


def noncanonical(sent):
    """Words breaking the one SQL spelling: KEYWORDS upper, identifiers lower."""
    bad = {}
    for statement in sent:
        text = re.sub(r"'(?:[^']|'')*'", "''", statement)
        words = [w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text)
                 if w != (w.upper() if w.upper() in _KEYWORDS else w.lower())]
        if words:
            bad[statement] = words
    return bad


# ------------------------------------------------------------ try_claim_execution
@pytest.mark.parametrize(("option", "message"), [
    ("prearm_external_reconciliation", "external recovery prearm must be a bool"),
    ("forbid_simulated_production", "simulation production fence must be a bool"),
])
def test_claim_option_type_errors_name_the_option(db, option, message):
    repo = SQLiteRepository(db)
    worker(repo)
    with pytest.raises(ValueError, match="^" + message + "$"):
        repo.try_claim_execution("job", **{option: 1})
    repo.close()


def test_a_failed_prearmed_claim_never_rebinds_the_holder(db, holder):
    """A losing prearmed claim must not replace the winner's holder binding."""
    repo = SQLiteRepository(db)
    worker(repo)
    token = repo.try_claim_execution("job", prearm_external_reconciliation=True)
    assert token
    before = raw(db, "SELECT * FROM coding_worker_claim_holders")
    holder.become("/agent-os/loser")
    assert repo.try_claim_execution("job", prearm_external_reconciliation=True) is None
    assert raw(db, "SELECT * FROM coding_worker_claim_holders") == before
    repo.close()


def test_unprearmed_claim_binds_no_holder(db):
    repo = SQLiteRepository(db)
    worker(repo)
    assert repo.try_claim_execution("job")
    assert raw(db, "SELECT * FROM coding_worker_claim_holders") == []
    repo.close()


def test_claim_sends_canonical_sql(db):
    repo = SQLiteRepository(db)
    worker(repo)
    token, sent = traced(repo, lambda: repo.try_claim_execution(
        "job", prearm_external_reconciliation=True))
    assert token and any(s.startswith("UPDATE tasks SET status") for s in sent)
    assert noncanonical(sent) == {}
    repo.close()


# ------------------------------------------------------ settle_unconfirmed_execution
def authorized(db):
    repo = SQLiteRepository(db)
    worker(repo)
    repo.create_approval_request(ApprovalRequest(
        id="ap", task_id="job", requested_by="owner", decision=ApprovalDecision.APPROVED))
    token = repo.try_claim_execution("job", prearm_external_reconciliation=True)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    return repo, token


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_settlement_refuses_non_finite_results(db, value):
    repo, token = authorized(db)
    with pytest.raises(ValueError, match="^unconfirmed settlement output invalid$"):
        repo.settle_unconfirmed_execution(
            "job", REQ, claim_token=token, success=True, output={"value": value})
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "running"
    repo.close()


@pytest.mark.parametrize("success", [True, False])
def test_settlement_audit_row_and_envelope_name_the_task_workflow(db, success):
    repo, token = authorized(db)
    output = {"proof": True} if success else None
    (settled, sent) = traced(repo, lambda: repo.settle_unconfirmed_execution(
        "job", REQ, claim_token=token, success=success, output=output))
    assert settled is True
    assert noncanonical(sent) == {}
    kind = "task_completed" if success else "task_failed"
    [row] = raw(db, "SELECT workflow_id, details FROM audit_log WHERE event_type=?", (kind,))
    assert row["workflow_id"] == "wf"
    assert json.loads(row["details"])["workflow_id"] == "wf"
    payload = json.loads(raw(db, "SELECT payload FROM tasks")[0]["payload"])
    assert payload == ({"coding_worker_request_id": REQ, "result": output} if success else {
        "coding_worker_request_id": REQ,
        "error": "coding-worker-independently-verified-failure"})
    repo.close()


@pytest.mark.parametrize("payload", [
    {"coding_worker_request_id": REQ, "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": "other", "external_execution_state": "dispatch_reserved"},
    {"coding_worker_request_id": REQ},
])
def test_settlement_refuses_each_state_or_request_defect(db, payload):
    repo, token = authorized(db)
    write(db, "UPDATE tasks SET payload=?", (json.dumps(payload),))
    assert repo.settle_unconfirmed_execution(
        "job", REQ, claim_token=token, success=True, output={"proof": True}) is False
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "running"
    assert repo._get_connection().in_transaction is False
    repo.close()


# ---------------------------------------------------- try_decide_pending_approval
def test_unsupported_decision_message_is_exact(db):
    repo = SQLiteRepository(db)
    pending(repo)
    with pytest.raises(ValueError, match="^Unsupported approval decision$"):
        repo.try_decide_pending_approval("t1", "owner", ApprovalDecision.PENDING)
    repo.close()


@pytest.mark.parametrize("bad", [
    pytest.param(lambda: (event("task_approved", status_after="cancelled"),), id="status-after"),
    pytest.param(lambda: (AuditEvent(timestamp="t", event_type="task_approved", task_id="t1",
                                     workflow_id="wf1", status_before="approval_pending",
                                     status_after="approved", details=[]),), id="details-type"),
    pytest.param(lambda: (event("task_approved", workflow_id=7),), id="workflow-type"),
    pytest.param(lambda: (event("task_approved", task_id="other"),), id="task-id"),
    pytest.param(lambda: (event("task_cancelled"),), id="event-type"),
    pytest.param(lambda: (SimpleNamespace(event_type="task_approved", task_id="t1",
                                          workflow_id="wf1", status_after="approved",
                                          details={}),), id="not-an-event"),
    pytest.param(lambda: (event("task_approved"), event("task_approved")), id="two-events"),
    pytest.param(lambda: [event("task_approved")], id="list"),
    pytest.param(lambda: (event("task_approved", workflow_id="wf-other"),), id="other-workflow"),
])
def test_each_decision_audit_defect_is_refused_unchanged(db, bad):
    repo = SQLiteRepository(db)
    pending(repo)
    before = (raw(db, "SELECT id, status, payload FROM tasks"),
              raw(db, "SELECT id, decision FROM approval_requests"))
    with pytest.raises(ValueError, match="^Task and transition audit mismatch$"):
        repo.try_decide_pending_approval(
            "t1", "owner", ApprovalDecision.APPROVED, audit_events=bad())
    assert (raw(db, "SELECT id, status, payload FROM tasks"),
            raw(db, "SELECT id, decision FROM approval_requests")) == before
    assert raw(db, "SELECT id FROM audit_log WHERE event_type='task_approved'") == []
    assert repo._get_connection().in_transaction is False
    repo.close()


def test_decision_on_a_missing_task_is_refused(db):
    repo = SQLiteRepository(db)
    assert repo.try_decide_pending_approval("missing", "owner", ApprovalDecision.APPROVED) is False
    assert repo._get_connection().in_transaction is False
    repo.close()


@pytest.mark.parametrize(("status", "token"), [
    (TaskStatus.APPROVAL_PENDING, "held"),
    (TaskStatus.APPROVED, None),
])
def test_decision_requires_an_unclaimed_pending_task(db, status, token):
    repo = SQLiteRepository(db)
    pending(repo)
    write(db, "UPDATE tasks SET status=?, execution_claim_token=? WHERE id='t1'",
          (status.value, token))
    assert repo.try_decide_pending_approval("t1", "owner", ApprovalDecision.APPROVED) is False
    assert raw(db, "SELECT decision FROM approval_requests")[0]["decision"] == "pending"
    repo.close()


def test_decision_without_a_request_creates_and_decides_one(db):
    repo = SQLiteRepository(db)
    pending(repo, approval=False)
    (decided, sent) = traced(repo, lambda: repo.try_decide_pending_approval(
        "t1", "owner", ApprovalDecision.APPROVED,
        audit_events=(event("task_approved", details={"approved_by": "owner"}),)))
    assert decided is True
    assert noncanonical(sent) == {}
    [request] = raw(db, "SELECT id, task_id, requested_by, decision, approver FROM approval_requests")
    assert type(request["id"]) is str and len(request["id"]) == 32
    assert request["task_id"] == "t1" and request["requested_by"] == "owner"
    assert request["decision"] == "approved" and request["approver"] == "owner"
    [audit] = raw(db, "SELECT workflow_id, details FROM audit_log WHERE event_type='task_approved'")
    assert audit["workflow_id"] == "wf1"
    assert json.loads(audit["details"])["details"] == {"approved_by": "owner"}
    repo.close()


def test_decided_request_is_never_redecided(db):
    repo = SQLiteRepository(db)
    pending(repo)
    write(db, "UPDATE approval_requests SET decision='rejected'")
    assert repo.try_decide_pending_approval("t1", "owner", ApprovalDecision.APPROVED) is False
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "approval_pending"
    repo.close()


@pytest.mark.parametrize("table", ["approval_requests", "tasks"])
def test_decision_reports_failure_when_an_update_is_silently_ignored(db, table):
    repo = SQLiteRepository(db)
    pending(repo)
    write(db, f"CREATE TRIGGER qa_ignore BEFORE UPDATE ON {table} "
              "BEGIN SELECT RAISE(IGNORE); END")
    assert repo.try_decide_pending_approval("t1", "owner", ApprovalDecision.APPROVED) is False
    write(db, "DROP TRIGGER qa_ignore")
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "approval_pending"
    assert raw(db, "SELECT decision FROM approval_requests")[0]["decision"] == "pending"
    repo.close()


@pytest.mark.parametrize(("decision", "reason", "expected"), [
    (ApprovalDecision.REJECTED, "too risky", "too risky"),
    (ApprovalDecision.REJECTED, None, None),
    (ApprovalDecision.APPROVED, "fine", None),
])
def test_only_a_rejection_with_a_reason_records_the_cancellation_reason(
        db, decision, reason, expected):
    repo = SQLiteRepository(db)
    pending(repo)
    assert repo.try_decide_pending_approval("t1", "owner", decision, reason) is True
    payload = json.loads(raw(db, "SELECT payload FROM tasks")[0]["payload"])
    assert payload.get("cancellation_reason") == expected
    assert set(payload) <= {"cancellation_reason"}
    repo.close()


# ------------------------------------------------------------------ update_workflow
def cancelled(repo, **changes):
    workflow = repo.get_workflow("wf")
    workflow.mark_cancelled(reason="stop")
    values = dict(timestamp="2026-12-19T00:00:00Z", event_type="workflow_cancelled",
                  task_id=None, workflow_id="wf", status_before="running",
                  status_after="cancelled", details={"reason": "stop"})
    values.update(changes)
    return workflow, AuditEvent(**values)


@pytest.mark.parametrize("bad", [
    pytest.param(lambda ev: (AuditEvent(**{**ev.__dict__, "status_after": "running"}),),
                 id="status-after"),
    pytest.param(lambda ev: (AuditEvent(**{**ev.__dict__, "details": []}),), id="details-type"),
    pytest.param(lambda ev: (AuditEvent(**{**ev.__dict__, "event_type": "workflow_paused"}),),
                 id="event-type"),
    pytest.param(lambda ev: (AuditEvent(**{**ev.__dict__, "task_id": "job"}),), id="task-id"),
    pytest.param(lambda ev: (SimpleNamespace(**ev.__dict__),), id="not-an-event"),
    pytest.param(lambda ev: (ev, ev), id="two-events"),
    pytest.param(lambda ev: [ev], id="list"),
    pytest.param(lambda ev: (AuditEvent(**{**ev.__dict__, "workflow_id": "other"}),),
                 id="other-workflow"),
])
def test_each_workflow_audit_defect_is_refused_unchanged(db, bad):
    repo = SQLiteRepository(db)
    worker(repo)
    workflow, ev = cancelled(repo)
    with pytest.raises(ValueError, match="^Workflow and transition audit mismatch$"):
        repo.update_workflow(workflow, audit_events=bad(ev))
    assert raw(db, "SELECT status FROM workflows")[0]["status"] == "running"
    assert raw(db, "SELECT id FROM audit_log WHERE event_type='workflow_cancelled'") == []
    repo.close()


def test_workflow_audit_requires_a_cancelled_workflow(db):
    repo = SQLiteRepository(db)
    worker(repo)
    _, ev = cancelled(repo)
    workflow = repo.get_workflow("wf")
    workflow.mark_paused(reason="hold")
    with pytest.raises(ValueError, match="^Workflow and transition audit mismatch$"):
        repo.update_workflow(workflow, audit_events=(ev,))
    assert raw(db, "SELECT status FROM workflows")[0]["status"] == "running"
    repo.close()


def test_workflow_cancel_audit_row_carries_the_workflow_and_details(db):
    repo = SQLiteRepository(db)
    worker(repo)
    workflow, ev = cancelled(repo)
    (written, sent) = traced(repo, lambda: repo.update_workflow(workflow, audit_events=(ev,)))
    assert written is True
    assert noncanonical(sent) == {}
    [row] = raw(db, "SELECT task_id, workflow_id, details FROM audit_log "
                    "WHERE event_type='workflow_cancelled'")
    assert row["task_id"] is None and row["workflow_id"] == "wf"
    envelope = json.loads(row["details"])
    assert envelope["details"] == {"reason": "stop"}
    assert envelope["status_after"] == "cancelled"
    repo.close()


def test_stale_loaded_workflow_snapshot_is_refused(db):
    repo = SQLiteRepository(db)
    worker(repo, status=WorkflowStatus.PENDING)
    stale = repo.get_workflow("wf")
    write(db, "UPDATE workflows SET status='running', updated_at='2099-01-01T00:00:00.000000Z'")
    stale.mark_running()
    assert repo.update_workflow(stale) is False
    assert raw(db, "SELECT status FROM workflows")[0]["status"] == "running"
    repo.close()


def test_written_workflow_keeps_fencing_later_writes(db):
    """After a write, the same object is fenced by what it wrote."""
    repo = SQLiteRepository(db)
    worker(repo, status=WorkflowStatus.PENDING)
    workflow = repo.get_workflow("wf")
    workflow.mark_running()
    assert repo.update_workflow(workflow) is True
    write(db, "UPDATE workflows SET updated_at='2099-01-01T00:00:00.000000Z'")
    workflow.mark_paused(reason="hold")
    assert repo.update_workflow(workflow) is False
    assert raw(db, "SELECT status FROM workflows")[0]["status"] == "running"
    repo.close()


def test_workflow_write_always_advances_the_stored_stamp(db):
    repo = SQLiteRepository(db)
    worker(repo, status=WorkflowStatus.PENDING)
    workflow = repo.get_workflow("wf")
    before = raw(db, "SELECT updated_at FROM workflows")[0]["updated_at"]
    workflow.updated_at = workflow.updated_at  # unchanged in memory
    assert repo.update_workflow(workflow) is True
    after = raw(db, "SELECT updated_at FROM workflows")[0]["updated_at"]
    assert after > before
    repo.close()


def test_workflow_completion_check_runs_inside_the_write_transaction(db, monkeypatch):
    repo = SQLiteRepository(db)
    worker(repo)
    write(db, "UPDATE tasks SET status='completed'")
    workflow = repo.get_workflow("wf")
    workflow.mark_completed(completed_task_ids=["job"])
    seen = []
    original = SQLiteRepository._completion_matches_persisted_tasks

    def observed(cursor, workflow_id, task_ids):
        seen.append(cursor.connection.in_transaction)
        return original(cursor, workflow_id, task_ids)

    monkeypatch.setattr(SQLiteRepository, "_completion_matches_persisted_tasks",
                        staticmethod(observed))
    assert repo.update_workflow(workflow) is True
    assert seen == [True]
    repo.close()


# ---------------------------------------------------- operator audit validation
def test_claimed_settlement_never_accepts_an_operator_audit(db):
    repo = SQLiteRepository(db)
    worker(repo)
    token = repo.try_claim_execution("job")
    task = repo.get_task("job")
    task.status = TaskStatus.PAUSED
    paused = AuditEvent(timestamp="t", event_type="task_paused", task_id="job",
                        workflow_id="wf", status_before="running", status_after="paused",
                        details={})
    with pytest.raises(ValueError, match="^Unsupported atomic audit target status$"):
        repo.update_claimed_task(task, token, audit_events=(paused,))
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "running"
    repo.close()


def test_unclaimed_operator_pause_is_audited_atomically(db):
    repo = SQLiteRepository(db)
    worker(repo)
    task = repo.get_task("job")
    task.mark_paused()
    paused = AuditEvent(timestamp="t", event_type="task_paused", task_id="job",
                        workflow_id="wf", status_before="draft", status_after="paused",
                        details={})
    assert repo.update_task(task, audit_events=(paused,)) is True
    assert [r["event_type"] for r in raw(db, "SELECT event_type FROM audit_log")] == ["task_paused"]
    repo.close()


# ------------------------------------------------- survivors reported at 10dfbdd
def test_workflow_completion_sends_canonical_sql(db):
    repo = SQLiteRepository(db)
    worker(repo)
    write(db, "UPDATE tasks SET status='completed'")
    workflow = repo.get_workflow("wf")
    workflow.mark_completed(completed_task_ids=["job"])
    updated, sent = traced(repo, lambda: repo.update_workflow(workflow))
    assert updated is True
    assert "BEGIN IMMEDIATE" in sent
    assert noncanonical(sent) == {}
    repo.close()


def test_settlement_refuses_an_unheld_claim_before_reading_its_payload(db):
    repo, token = authorized(db)
    write(db, "UPDATE tasks SET execution_claim_token='other', payload='not json'")
    assert repo.settle_unconfirmed_execution(
        "job", REQ, claim_token=token, success=True, output={"proof": True}) is False
    assert raw(db, "SELECT status FROM tasks")[0]["status"] == "running"
    assert repo._get_connection().in_transaction is False
    repo.close()


@pytest.mark.parametrize(("status", "token"), [
    (TaskStatus.APPROVAL_PENDING, "held"),
    (TaskStatus.QUEUED, None),
])
def test_decision_refuses_a_wrong_task_before_checking_its_audit(db, status, token):
    repo = SQLiteRepository(db)
    pending(repo)
    write(db, "UPDATE tasks SET status=?, execution_claim_token=? WHERE id='t1'",
          (status.value, token))
    assert repo.try_decide_pending_approval(
        "t1", "owner", ApprovalDecision.APPROVED,
        audit_events=(event("task_approved", workflow_id="other"),)) is False
    assert raw(db, "SELECT decision FROM approval_requests")[0]["decision"] == "pending"
    repo.close()
