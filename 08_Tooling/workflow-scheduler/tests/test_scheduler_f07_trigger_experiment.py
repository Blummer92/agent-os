"""F-07 trigger alternative: isolated, non-deployed SQLite proof-of-concept.

Uses the real SQLiteRepository and AuditEvent reader. Installing the trigger is
test-only: no migration or production source is changed in this experiment.
Two documented expected failures demonstrate the current integration hazards.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.models import Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

TRIGGER_SQL = """
CREATE TRIGGER f07_completion_trial
AFTER UPDATE OF status ON tasks
WHEN OLD.status = 'running'
 AND NEW.status = 'completed'
 AND OLD.execution_claim_token IS NOT NULL
 AND NEW.execution_claim_token IS NULL
 AND OLD.lease_lock IS NOT NULL
 AND NEW.lease_lock IS NULL
BEGIN
 INSERT INTO audit_log
   (timestamp, event_type, task_id, workflow_id, details, created_at)
 VALUES (
   NEW.updated_at, 'task_completed', NEW.id, NEW.workflow_id,
   json_object(
     '__workflow_scheduler_audit_envelope_version__', 1,
     'timestamp', NEW.updated_at,
     'event_type', 'task_completed',
     'task_id', NEW.id,
     'workflow_id', NEW.workflow_id,
     'status_before', OLD.status,
     'status_after', NEW.status,
     'details', json_object(
       'result', coalesce(json_extract(NEW.payload,'$.result'),json('{}'))
     )
   ),
   NEW.updated_at
 );
END
"""


@pytest.fixture
def db(tmp_path):
    repo = SQLiteRepository(str(tmp_path / "f07.sqlite"))
    try:
        yield repo
    finally:
        repo.close()


def install(repo):
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(TRIGGER_SQL)


def start(repo, name="task"):
    task = Task(
        id=name, workflow_id="plan", type="test", owner="owner",
        action="read:test", idempotency_key=name,
    )
    repo.create_task(task)
    token = repo.try_claim_execution(task.id)
    assert token is not None
    task = repo.get_task(task.id)
    assert task.status is TaskStatus.RUNNING
    return task, token


def complete(repo, task, token, output):
    task.mark_completed(result=output)
    return repo.update_claimed_task(task, token)


def events(repo, task_id):
    return [e for e in AuditLogger(repo).get_events(task_id=task_id)
            if e.event_type == "task_completed"]


@pytest.mark.parametrize("output", [
    {"nested": {"values": [1, 2, "✓"]}},
    {"nested": {"null": None}, "active": False},
    {},
])
def test_trigger_writes_compatible_envelope_with_no_python_audit(db, output):
    install(db)
    task, token = start(db)
    assert complete(db, task, token, output) is True
    saved = db.get_task(task.id)
    assert saved.status is TaskStatus.COMPLETED
    assert saved.lease_lock is None
    # Task's public model does not expose the private claim token.
    # Assert the persisted SQLite boundary directly.
    token_row = db._get_connection().execute(
        "SELECT execution_claim_token FROM tasks WHERE id=?", (task.id,)
    ).fetchone()
    assert token_row["execution_claim_token"] is None
    records = events(db, task.id)
    assert len(records) == 1
    record = records[0]
    assert record.task_id == task.id
    assert record.workflow_id == task.workflow_id
    assert record.status_before == "running"
    assert record.status_after == "completed"
    assert record.details == {"result": output}
    assert record.timestamp == db.get_audit_log(task_id=task.id)[0]["timestamp"]
    raw = json.loads(db.get_audit_log(task_id=task.id)[0]["details"])
    assert raw["__workflow_scheduler_audit_envelope_version__"] == 1
    assert raw["status_before"] == "running"
    assert raw["status_after"] == "completed"


def test_trigger_does_not_forge_event_after_wrong_token(db):
    install(db)
    task, token = start(db)
    task.mark_completed(result={"ok": True})
    assert db.update_claimed_task(task, "wrong-token") is False
    assert events(db, task.id) == []
    assert db.get_task(task.id).status is TaskStatus.RUNNING
    # A correct claim is permitted once, and a replay is refused.
    assert db.update_claimed_task(task, token) is True
    assert len(events(db, task.id)) == 1
    assert db.update_claimed_task(task, token) is False
    assert len(events(db, task.id)) == 1


def test_sqlite_statement_rolls_back_when_trigger_insert_aborts(db):
    install(db)
    task, token = start(db)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER deny_trial_audit BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='task_completed' "
            "BEGIN SELECT RAISE(ABORT,'audit rejected'); END"
        )
    task.mark_completed(result={"ok": True})
    with pytest.raises(sqlite3.IntegrityError, match="audit rejected"):
        db.update_claimed_task(task, token)
    # The failed UPDATE statement has not committed task completion. The
    # current repository does, however, leave an open transaction (below).
    assert db.get_task(task.id).status is TaskStatus.RUNNING
    assert events(db, task.id) == []
    db._get_connection().rollback()
    assert db.get_task(task.id).lease_lock is not None


@pytest.mark.xfail(strict=True, reason="Trigger fires inside UPDATE, before existing F07 try/rollback block; must redesign exception handling before deployment")
def test_drop_in_trigger_closes_transaction_on_audit_failure(db):
    install(db)
    task, token = start(db)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER deny_trial_audit BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='task_completed' "
            "BEGIN SELECT RAISE(ABORT,'audit rejected'); END"
        )
    task.mark_completed(result={"ok": True})
    with pytest.raises(sqlite3.IntegrityError, match="audit rejected"):
        db.update_claimed_task(task, token)
    assert db._get_connection().in_transaction is False


@pytest.mark.xfail(strict=True, reason="Executor currently passes completion_audit; a trigger would insert the same event twice")
def test_drop_in_trigger_emits_exactly_one_event_with_existing_python_audit(db):
    install(db)
    task, token = start(db)
    task.mark_completed(result={"ok": True})
    from workflow_scheduler.audit import AuditEvent
    from workflow_scheduler.time_utils import utc_now, utc_storage_string
    ev = AuditEvent(
        timestamp=utc_storage_string(utc_now()), event_type="task_completed",
        task_id=task.id, workflow_id=task.workflow_id,
        status_before="running", status_after="completed",
        details={"result": {"ok": True}},
    )
    assert db.update_claimed_task(task, token, completion_audit=ev) is True
    assert len(events(db, task.id)) == 1


def test_trigger_only_covers_claim_release_and_not_every_state_writer(db):
    install(db)
    task, token = start(db)
    with sqlite3.connect(db.db_path) as conn:
        # Unclaimed/direct DB update is not an authenticated Scheduler
        # completion. This conditional trigger cannot protect it.
        conn.execute("UPDATE tasks SET execution_claim_token=NULL,lease_lock=NULL WHERE id=?", (task.id,))
        conn.execute("UPDATE tasks SET status='completed' WHERE id=?", (task.id,))
    assert db.get_task(task.id).status is TaskStatus.COMPLETED
    assert events(db, task.id) == []


def test_experiment_never_installs_trigger_by_default(db):
    rows = db._get_connection().execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name=?",
        ("f07_completion_trial",)
    ).fetchall()
    assert rows == []
