"""F-07: canonical SQLite ordinary completion and audit must share one commit."""
from __future__ import annotations

import sqlite3

import pytest

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.audit import AuditLogger, AuditEvent
from workflow_scheduler.execution import Executor
from workflow_scheduler.models import Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


class Adapter(TaskAdapter):
    def execute(self, task):
        return {"success": True, "output": {"checked": True}}


@pytest.fixture
def repo(tmp_path):
    store = SQLiteRepository(str(tmp_path / "task.sqlite"))
    yield store
    store.close()


def new_task(repo, name="worker"):
    task = Task(
        id=name, workflow_id="workflow", type="test", owner="owner",
        action="read:test", idempotency_key=name,
    )
    repo.create_task(task)
    return task


def test_exact_sqlite_completion_and_audit_commit_together(repo):
    task = new_task(repo)
    logger = AuditLogger(repo)
    result = Executor(Adapter(), repo, logger).execute(task)
    assert result.success is True
    persisted = repo.get_task(task.id)
    assert persisted.status is TaskStatus.COMPLETED
    assert persisted.lease_lock is None
    assert persisted.payload["result"] == {"checked": True}
    events = [entry for entry in logger.get_events(task_id=task.id)
              if entry.event_type == "task_completed"]
    assert len(events) == 1
    assert events[0].status_before == TaskStatus.RUNNING.value
    assert events[0].status_after == TaskStatus.COMPLETED.value
    assert events[0].details == {"result": {"checked": True}}


def test_rejected_completion_audit_preserves_original_claim(repo):
    task = new_task(repo)
    with sqlite3.connect(repo.db_path) as external:
        external.execute(
            "CREATE TRIGGER deny_completion_audit BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type = 'task_completed' "
            "BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END"
        )
    logger = AuditLogger(repo)
    outcome = Executor(Adapter(), repo, logger).execute(task)
    assert outcome.success is False
    assert outcome.status == "blocked"
    assert outcome.blockers == ["audit_persistence_failed"]
    still_held = repo.get_task(task.id)
    assert still_held.status is TaskStatus.RUNNING
    assert still_held.lease_lock is not None
    assert repo.try_claim_execution(task.id) is None
    assert not [entry for entry in repo.get_audit_log(task_id=task.id)
                if entry["event_type"] == "task_completed"]


def test_wrong_claim_cannot_settle_or_insert_completion_audit(repo):
    task = new_task(repo)
    token = repo.try_claim_execution(task.id)
    assert token
    claimed = repo.get_task(task.id)
    claimed.mark_completed(result={"checked": True})
    event = AuditEvent(
        timestamp="2026-12-18T00:00:00Z", event_type="task_completed",
        task_id=task.id, workflow_id=task.workflow_id,
        status_before=TaskStatus.RUNNING.value,
        status_after=TaskStatus.COMPLETED.value,
        details={"result": {"checked": True}},
    )
    assert repo.update_claimed_task(
        claimed, "wrong-token", completion_audit=event,
    ) is False
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert not [entry for entry in repo.get_audit_log(task_id=task.id)
                if entry["event_type"] == "task_completed"]


def test_claimed_completion_refuses_forged_or_incomplete_audit(repo):
    task = new_task(repo)
    token = repo.try_claim_execution(task.id)
    claimed = repo.get_task(task.id)
    claimed.mark_completed(result={"checked": True})
    forged = AuditEvent(
        timestamp="2026-12-18T00:00:00Z", event_type="task_completed",
        task_id="different", workflow_id=task.workflow_id,
        status_before=TaskStatus.RUNNING.value,
        status_after=TaskStatus.COMPLETED.value,
        details={"result": {"checked": True}},
    )
    with pytest.raises(ValueError, match="completion audit"):
        repo.update_claimed_task(claimed, token, completion_audit=forged)
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
