"""PR #4437 independent QA Q-07: operator transitions commit with their audit.

Approve, reject, pause, resume, cancel and workflow cancel used to persist the
transition and then write the audit in a separate step, so an audit write
failure left a durable, unaudited transition (QA D6c/e/f/g/i). Each now
commits the transition and its exact audit in one transaction: an audit
fault leaves no transition, and success leaves exactly one audit row.
"""
from __future__ import annotations

import json
import sqlite3

import pytest
import yaml
from workflow_scheduler.audit.audit_logger import AuditEvent
from workflow_scheduler.cli import WorkflowSchedulerCLI
from workflow_scheduler.models import ApprovalDecision, ApprovalRequest, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


def prepare(tmp_path):
    db = str(tmp_path / "operator.sqlite")
    cli = WorkflowSchedulerCLI(db_path=db)
    plan = {
        "workflow_id": "wf", "title": "Operator", "created_by": "test", "mode": "Draft",
        "tasks": [
            {"id": "first", "type": "test", "owner": "system", "action": "read:first",
             "idempotency_key": "first", "approval_required": True},
            {"id": "second", "type": "test", "owner": "system", "action": "read:second",
             "idempotency_key": "second", "depends_on": ["first"]},
        ],
    }
    path = tmp_path / "workflow.yaml"
    path.write_text(yaml.safe_dump(plan), encoding="utf-8")
    assert cli.create_workflow(str(path))["status"] == "pass"
    assert cli.run_workflow("wf")["status"] == "blocked"
    assert cli.repository.get_task("first").status is TaskStatus.APPROVAL_PENDING
    return cli, db


def fail_audit(db, event_type):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TRIGGER qa4437_fail BEFORE INSERT ON audit_log "
            f"WHEN NEW.event_type = '{event_type}' "
            "BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END")


def heal(db):
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER qa4437_fail")


def snapshot(db):
    with sqlite3.connect(db) as conn:
        tasks = conn.execute("SELECT id, status FROM tasks ORDER BY id").fetchall()
        workflow = conn.execute("SELECT status FROM workflows").fetchall()
        approvals = conn.execute(
            "SELECT id, decision FROM approval_requests ORDER BY id").fetchall()
    return tasks, workflow, approvals


def audit_count(db, event_type, task_id=None):
    sql = "SELECT COUNT(*) FROM audit_log WHERE event_type = ?"
    args = [event_type]
    if task_id is not None:
        sql += " AND task_id = ?"
        args.append(task_id)
    with sqlite3.connect(db) as conn:
        return conn.execute(sql, args).fetchone()[0]


@pytest.mark.parametrize(("operation", "event", "status"), [
    # An approval of a running workflow's wait continues the workflow.
    (lambda cli: cli.approve("first", "owner"), "task_approved",
     {TaskStatus.APPROVED, TaskStatus.COMPLETED}),
    (lambda cli: cli.reject("first", "owner", "no"), "task_cancelled", {TaskStatus.CANCELLED}),
], ids=["approve", "reject"])
def test_decision_and_its_audit_commit_together(tmp_path, operation, event, status):
    """D6c/e/f: an audit fault leaves the approval undecided and the task pending."""
    cli, db = prepare(tmp_path)
    before = snapshot(db)
    fail_audit(db, event)
    with pytest.raises(sqlite3.IntegrityError):
        operation(cli)
    assert snapshot(db) == before
    assert audit_count(db, event, "first") == 0
    heal(db)
    result = operation(cli)
    assert result["status"] == "pass"
    assert cli.repository.get_task("first").status in status
    assert audit_count(db, event, "first") == 1


@pytest.mark.parametrize(("operation", "event"), [
    (lambda cli: cli.pause_task("second"), "task_paused"),
    (lambda cli: cli.cancel_task("second", "stop"), "task_cancelled"),
], ids=["pause", "cancel"])
def test_task_operator_transition_and_its_audit_commit_together(tmp_path, operation, event):
    """D6g: an audit fault leaves the task exactly as it was."""
    cli, db = prepare(tmp_path)
    before = snapshot(db)
    fail_audit(db, event)
    with pytest.raises(sqlite3.IntegrityError):
        operation(cli)
    assert snapshot(db) == before
    heal(db)
    assert operation(cli)["status"] == "pass"
    assert audit_count(db, event, "second") == 1


def test_resume_and_its_audit_commit_together(tmp_path):
    cli, db = prepare(tmp_path)
    assert cli.pause_task("second")["status"] == "pass"
    before = snapshot(db)
    fail_audit(db, "task_resumed")
    with pytest.raises(sqlite3.IntegrityError):
        cli.resume_task("second")
    assert snapshot(db) == before
    assert cli.repository.get_task("second").status is TaskStatus.PAUSED
    heal(db)
    assert cli.resume_task("second")["status"] == "pass"
    assert audit_count(db, "task_resumed", "second") == 1


def test_workflow_cancel_and_its_audit_commit_together(tmp_path):
    """D6i: a workflow audit fault leaves the workflow and every task untouched."""
    cli, db = prepare(tmp_path)
    before = snapshot(db)
    fail_audit(db, "workflow_cancelled")
    with pytest.raises(sqlite3.IntegrityError):
        cli.cancel_workflow("wf", "stop")
    assert snapshot(db) == before
    heal(db)
    assert cli.cancel_workflow("wf", "stop")["status"] == "pass"
    assert audit_count(db, "workflow_cancelled") == 1
    assert audit_count(db, "task_cancelled") == 2


def test_cascade_cancel_never_leaves_a_cancelled_task_unaudited(tmp_path):
    """D6i: a fault on one cascaded task audit leaves that task uncancelled, not
    cancelled without its audit; every cancelled task has exactly one audit."""
    cli, db = prepare(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TRIGGER qa4437_fail BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type = 'task_cancelled' AND NEW.task_id = 'second' "
            "BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        cli.cancel_workflow("wf", "stop")
    for task_id in ("first", "second"):
        status = cli.repository.get_task(task_id).status
        audited = audit_count(db, "task_cancelled", task_id)
        assert (status is TaskStatus.CANCELLED) == (audited == 1)
        assert audited <= 1
    assert cli.repository.get_task("second").status is not TaskStatus.CANCELLED


def test_decision_audit_must_match_the_decision(tmp_path):
    cli, db = prepare(tmp_path)
    task = cli.repository.get_task("first")
    wrong = AuditEvent(timestamp="2026-12-19T00:00:00Z", event_type="task_cancelled",
                       task_id="first", workflow_id=task.workflow_id,
                       status_before="approval_pending", status_after="cancelled", details={})
    before = snapshot(db)
    with pytest.raises(ValueError, match="Task and transition audit mismatch"):
        cli.repository.try_decide_pending_approval(
            "first", "owner", ApprovalDecision.APPROVED, audit_events=(wrong,))
    for bad in ((), (wrong, wrong), [wrong]):
        with pytest.raises(ValueError, match="Task and transition audit mismatch"):
            cli.repository.try_decide_pending_approval(
                "first", "owner", ApprovalDecision.REJECTED, audit_events=bad)
    assert snapshot(db) == before


def test_workflow_audit_must_be_one_matching_cancel_event(tmp_path):
    cli, db = prepare(tmp_path)
    workflow = cli.repository.get_workflow("wf")
    workflow.mark_cancelled(reason="stop")
    event = AuditEvent(timestamp="2026-12-19T00:00:00Z", event_type="workflow_cancelled",
                       task_id=None, workflow_id="other", status_before="running",
                       status_after="cancelled", details={})
    before = snapshot(db)
    with pytest.raises(ValueError, match="Workflow and transition audit mismatch"):
        cli.repository.update_workflow(workflow, audit_events=(event,))
    assert snapshot(db) == before


def test_update_approval_decision_changes_only_the_latest_pending_request(tmp_path):
    """D6b: the legacy writer no longer flips every request for the task."""
    repo = SQLiteRepository(str(tmp_path / "approvals.sqlite"))
    try:
        repo.create_approval_request(ApprovalRequest(
            id="a-old", task_id="t", requested_by="x", decision=ApprovalDecision.REJECTED))
        repo.create_approval_request(ApprovalRequest(
            id="b-new", task_id="t", requested_by="x"))
        updated = repo.update_approval_decision("t", ApprovalDecision.APPROVED, "owner")
        assert updated.id == "b-new" and updated.decision is ApprovalDecision.APPROVED
        rows = dict(sqlite3.connect(repo.db_path).execute(
            "SELECT id, decision FROM approval_requests").fetchall())
        assert rows == {"a-old": "rejected", "b-new": "approved"}
        # A decided request is never flipped again.
        again = repo.update_approval_decision("t", ApprovalDecision.REJECTED, "owner")
        assert again.decision is ApprovalDecision.APPROVED
    finally:
        repo.close()


def test_audit_rows_carry_the_committed_transition(tmp_path):
    cli, db = prepare(tmp_path)
    assert cli.approve("first", "owner")["status"] == "pass"
    with sqlite3.connect(db) as conn:
        details = json.loads(conn.execute(
            "SELECT details FROM audit_log WHERE event_type='task_approved'").fetchone()[0])
    assert details["status_before"] == "approval_pending"
    assert details["status_after"] == "approved"
    assert details["details"] == {"approved_by": "owner"}
