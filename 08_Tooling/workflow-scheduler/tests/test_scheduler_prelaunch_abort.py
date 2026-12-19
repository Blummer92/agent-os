"""F03/F04: release only provably unreserved claims and refuse cancelled workflow launch."""
from __future__ import annotations

import sqlite3

import pytest

from workflow_scheduler.models import Task, TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


@pytest.fixture
def repo(tmp_path):
    db = SQLiteRepository(str(tmp_path / "store.sqlite"))
    yield db
    db.close()


def claimed(repo, name="job"):
    task = Task(
        id=name, workflow_id="workflow", type="test",
        owner="owner", action="coding-worker:fix",
        idempotency_key=name, mode=TaskMode.PRODUCTION,
        production_ready=True,
        payload={"coding_worker_request_id": name},
    )
    repo.create_task(task)
    token = repo.try_claim_execution(task.id, prearm_external_reconciliation=True)
    assert token
    return task, token


def test_only_unreserved_original_claim_can_be_aborted_and_is_terminal(repo):
    task, token = claimed(repo)
    assert repo.abort_unlaunched_coding_worker_claim(task.id, "wrong", claim_token=token) is False
    assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token="other") is False
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token) is True
    finished = repo.get_task(task.id)
    assert finished.status is TaskStatus.GOVERNANCE_BLOCKED
    assert finished.lease_lock is None
    assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token) is False
    assert repo.reserve_coding_worker_launch(task.id, task.id, token) is False
    assert repo.try_claim_execution(task.id) is None
    audit = [x["event_type"] for x in repo.get_audit_log(task_id=task.id)]
    assert audit.count("task_governance_blocked") == 1


def test_abort_uses_persisted_request_not_task_idempotency_key(repo):
    task = Task(
        id="distinct-identity", workflow_id="workflow", type="test",
        owner="owner", action="coding-worker:fix",
        idempotency_key="request-identity",
        mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": "request-identity"},
    )
    repo.create_task(task)
    # A row registered before the one-identity rule (QA 4424 N-1) can still
    # leave its stranded prelaunch claim through the persisted request ID.
    with sqlite3.connect(repo.db_path) as db:
        db.execute("UPDATE tasks SET idempotency_key='independent-idempotency-key' "
                   "WHERE id='distinct-identity'")
    token = repo.try_claim_execution(task.id, prearm_external_reconciliation=True)
    assert token
    assert repo.abort_unlaunched_coding_worker_claim(
        task.id, "incorrect-request", claim_token=token,
    ) is False
    assert repo.abort_unlaunched_coding_worker_claim(
        task.id, "request-identity", claim_token="incorrect-token",
    ) is False
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert repo.abort_unlaunched_coding_worker_claim(
        task.id, "request-identity", claim_token=token,
    ) is True
    assert repo.get_task(task.id).status is TaskStatus.GOVERNANCE_BLOCKED


def test_reserved_claim_is_never_released_by_prelaunch_abort(repo):
    task, token = claimed(repo)
    with sqlite3.connect(repo.db_path) as db:
        db.execute(
            "INSERT INTO workflows (workflow_id, title, created_by, mode, status, "
            "tasks, dependencies, metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("workflow", "test", "owner", "production", "running",
             '["job"]', "{}", "{}", "2026-12-18T00:00:00Z",
             "2026-12-18T00:00:00Z"),
        )
    assert repo.reserve_coding_worker_launch(task.id, task.id, token) is True
    assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token) is False
    state = repo.get_task(task.id)
    assert state.status is TaskStatus.RUNNING
    assert state.payload["external_execution_state"] == "dispatch_reserved"


@pytest.mark.parametrize("stopped", ["cancelled", "paused", "completed", "failed", "governance_blocked"])
def test_parent_stops_after_claim_before_reservation_fences_launch(repo, stopped):
    task, token = claimed(repo)
    with sqlite3.connect(repo.db_path) as db:
        db.execute(
            "INSERT INTO workflows (workflow_id, title, created_by, mode, status, "
            "tasks, dependencies, metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("workflow", "test", "owner", "production", stopped,
             '["job"]', "{}", "{}", "2026-12-18T00:00:00Z",
             "2026-12-18T00:00:00Z"),
        )
    assert repo.reserve_coding_worker_launch(task.id, task.id, token) is False
    assert repo.get_task(task.id).payload["external_execution_state"] == "unconfirmed"
    assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token)
    assert repo.get_task(task.id).status is TaskStatus.GOVERNANCE_BLOCKED


def test_prelaunch_abort_audit_failure_retains_original_claim(repo):
    task, token = claimed(repo)
    with sqlite3.connect(repo.db_path) as db:
        db.execute(
            "CREATE TRIGGER deny_abort_audit BEFORE INSERT ON audit_log "
            "WHEN NEW.task_id = 'job' "
            "BEGIN SELECT RAISE(ABORT, 'audit blocked'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token)
    current = repo.get_task(task.id)
    assert current.status is TaskStatus.RUNNING
    assert current.lease_lock is not None
    assert current.payload["external_execution_state"] == "unconfirmed"
    assert repo.try_claim_execution(task.id) is None
