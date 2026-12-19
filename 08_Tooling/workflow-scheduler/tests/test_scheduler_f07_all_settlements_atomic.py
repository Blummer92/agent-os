"""F07: canonical failure, retry, governance and approval audit atomicity."""
import sqlite3
import pytest

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.audit import AuditLogger, AuditEvent
from workflow_scheduler.execution import Executor
from workflow_scheduler.models import Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


class FailureAdapter(TaskAdapter):
    def execute(self, task):
        return {"success": False, "error": "test-failure"}


@pytest.fixture
def repo(tmp_path):
    store = SQLiteRepository(str(tmp_path / "all-settlements.sqlite"))
    yield store
    store.close()


def make_task(repo, name="item"):
    task = Task(id=name, workflow_id="workflow", type="test", owner="owner",
                action="read:test", idempotency_key=name)
    repo.create_task(task)
    return task


def get_event_types(repo, task):
    return [item["event_type"] for item in repo.get_audit_log(task_id=task.id)]


def claimed(repo, name="item"):
    task = make_task(repo, name)
    token = repo.try_claim_execution(task.id)
    assert token
    return repo.get_task(task.id), token


def test_normal_failure_and_audit_share_commit(repo):
    task = make_task(repo)
    logger = AuditLogger(repo)
    result = Executor(FailureAdapter(), repo, logger).execute(task)
    assert not result.success
    assert repo.get_task(task.id).status is TaskStatus.FAILED
    assert get_event_types(repo, task).count("task_failed") == 1
    assert sum(item.event_type == "task_failed" for item in logger.events) == 1


def test_failure_audit_insert_failure_preserves_original_claim(repo):
    task, token = claimed(repo)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER reject_failure BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='task_failed' "
            "BEGIN SELECT RAISE(ABORT,'injected task-failed audit error'); END"
        )
    logger = AuditLogger(repo)
    result = Executor(FailureAdapter(), repo, logger)._fail(task, token, "reason")
    assert not result.success
    assert result.blockers == ["audit_persistence_failed"]
    state = repo.get_task(task.id)
    assert state.status is TaskStatus.RUNNING
    assert state.lease_lock is not None
    assert "task_failed" not in get_event_types(repo, task)
    assert logger.events == []
    assert not repo._get_connection().in_transaction


def test_multiple_failure_audits_are_all_or_nothing(repo):
    task, token = claimed(repo)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER reject_second_event BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='task_failed' "
            "BEGIN SELECT RAISE(ABORT,'injected second event failure'); END"
        )
    logger = AuditLogger(repo)
    result = Executor(FailureAdapter(), repo, logger)._fail(
        task, token, "failed", exhausted=True,
    )
    assert not result.success
    assert result.blockers == ["audit_persistence_failed"]
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert repo.get_task(task.id).lease_lock is not None
    assert not ({"retry_exhausted", "task_failed"} & set(get_event_types(repo, task)))
    assert logger.events == []


def test_governance_block_has_single_matching_atomic_audit(repo):
    task, token = claimed(repo)
    result = Executor(FailureAdapter(), repo, AuditLogger(repo))._governance_block(
        task, token, ["invalid-scope"], "unauthorized",
    )
    assert not result.success
    assert repo.get_task(task.id).status is TaskStatus.GOVERNANCE_BLOCKED
    assert "governance_blocked" in get_event_types(repo, task)


def test_invalid_audit_identity_rejects_before_any_claimed_update(repo):
    task, token = claimed(repo)
    task.mark_failed(error="error", is_transient=False)
    forged = AuditEvent(
        timestamp="2026-12-18T00:00:00Z", event_type="task_failed",
        task_id=task.id, workflow_id="different-workflow",
        status_before="running", status_after="failed",
        details={"error": "error", "is_transient": False},
    )
    with pytest.raises(ValueError, match="Task and transition audit mismatch"):
        repo.update_claimed_task(task, token, audit_events=(forged,))
    assert repo.get_task(task.id).status is TaskStatus.RUNNING


def test_staging_does_not_emit_uncommitted_audits(repo):
    task = make_task(repo)
    logger = AuditLogger(repo)
    with logger.stage_events() as staged:
        logger.log_task_failed(task, error="unconfirmed")
        assert len(staged) == 1
        assert logger.events == []
        assert "task_failed" not in get_event_types(repo, task)
    assert logger.events == []


def test_retry_schedule_atomic_event_success(repo):
    task, token = claimed(repo, "retry")
    outcome = Executor(FailureAdapter(), repo, AuditLogger(repo))._retry(task, token, "temporary", 12)
    assert not outcome.success
    saved = repo.get_task(task.id)
    assert saved.status is TaskStatus.RETRY_SCHEDULED
    assert saved.lease_lock is None
    assert get_event_types(repo, task).count("retry_scheduled") == 1


def test_retry_audit_failure_preserves_running_claim(repo):
    task, token = claimed(repo, "retry-rejected")
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER reject_retry BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='retry_scheduled' "
            "BEGIN SELECT RAISE(ABORT,'retry audit rejected'); END"
        )
    logger = AuditLogger(repo)
    outcome = Executor(FailureAdapter(), repo, logger)._retry(task, token, "temporary", 12)
    assert not outcome.success
    assert outcome.blockers == ["audit_persistence_failed"]
    saved = repo.get_task(task.id)
    assert saved.status is TaskStatus.RUNNING
    assert saved.lease_lock is not None
    assert "retry_scheduled" not in get_event_types(repo, task)
    assert logger.events == []


def test_approval_request_and_audit_commit_atomically(repo):
    task, token = claimed(repo, "approval")
    outcome = Executor(FailureAdapter(), repo, AuditLogger(repo))._defer(task, token, "owner-required")
    assert not outcome.success
    saved = repo.get_task(task.id)
    assert saved.status is TaskStatus.APPROVAL_PENDING
    assert saved.lease_lock is None
    assert repo.get_approval_request(task.id) is not None
    assert get_event_types(repo, task).count("approval_requested") == 1


def test_approval_audit_failure_rolls_back_approval_and_original_claim(repo):
    task, token = claimed(repo, "approval-rejected")
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER reject_approval BEFORE INSERT ON audit_log "
            "WHEN NEW.event_type='approval_requested' "
            "BEGIN SELECT RAISE(ABORT,'approval audit rejected'); END"
        )
    logger = AuditLogger(repo)
    outcome = Executor(FailureAdapter(), repo, logger)._defer(task, token, "owner-required")
    assert not outcome.success
    assert outcome.blockers == ["audit_persistence_failed"]
    saved = repo.get_task(task.id)
    assert saved.status is TaskStatus.RUNNING
    assert saved.lease_lock is not None
    assert repo.get_approval_request(task.id) is None
    assert "approval_requested" not in get_event_types(repo, task)
    assert logger.events == []


def test_forced_completed_event_during_failure_rejected(repo):
    task, token = claimed(repo, "forged-completed")
    task.mark_failed(error="bad", is_transient=False)
    false_event = AuditEvent(
        timestamp="2026-12-18T00:00:00Z",
        event_type="task_completed", task_id=task.id,
        workflow_id=task.workflow_id, status_before="running",
        status_after="failed", details={"result": {"fake": True}},
    )
    with pytest.raises(ValueError, match="Task and transition audit mismatch"):
        repo.update_claimed_task(task, token, audit_events=(false_event,))
    saved = repo.get_task(task.id)
    assert saved.status is TaskStatus.RUNNING
    assert saved.lease_lock is not None
    assert "task_completed" not in get_event_types(repo, task)


def test_atomic_audit_rejects_running_status_as_unqualified_transition(repo):
    task, token = claimed(repo, "running-event")
    false_event = AuditEvent(
        timestamp="2026-12-18T00:00:00Z",
        event_type="task_completed", task_id=task.id,
        workflow_id=task.workflow_id, status_before="running",
        status_after="running", details={},
    )
    with pytest.raises(ValueError, match="Unsupported atomic audit target status"):
        repo.update_claimed_task(task, token, audit_events=(false_event,))
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert not get_event_types(repo, task)
