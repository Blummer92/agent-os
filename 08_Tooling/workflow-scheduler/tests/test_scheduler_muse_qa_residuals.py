"""Muse F02/F03/F04 residuals — independent database boundary regressions.

These tests exercise same-host SQLite only, not production authorization,
provider I/O or distributed GitHub Actions claims.
"""
from __future__ import annotations

import sqlite3

import pytest
from workflow_scheduler.models import Task, TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


@pytest.fixture
def store(tmp_path):
    repo = SQLiteRepository(str(tmp_path / "muse-scheduler.sqlite"))
    yield repo
    repo.close()


def claimed_worker(store, task_id="muse-claim", *, protected=True):
    task = Task(
        id=task_id, workflow_id="parent", type="test", owner="owner",
        action="coding-worker:fix", idempotency_key="request-protected",
        mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": "request-protected"},
    )
    store.create_task(task)
    # Reservation requires an active parent (QA 4424 E4), so the protected
    # claim is registered under a running plan before it is claimed.
    register_parent(store, "running")
    token = store.try_claim_execution(
        task.id, prearm_external_reconciliation=protected,
    )
    assert token
    return task, token


def register_parent(store, state):
    with sqlite3.connect(store.db_path) as external:
        external.execute(
            "INSERT OR REPLACE INTO workflows "
            "(workflow_id,title,created_by,mode,status,tasks,dependencies,metadata,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("parent","plan","owner","production",state,"[]","{}","{}",
             "2026-12-18T00:00:00Z","2026-12-18T00:00:00Z"),
        )


@pytest.mark.parametrize("parent_state", [
    "paused", "cancelled", "completed", "failed", "governance_blocked",
])
def test_stop_after_reservation_refuses_guidance_before_provider_launch(store, parent_state):
    task, token = claimed_worker(store)
    assert store.reserve_coding_worker_launch(task.id, "request-protected", token) is True
    register_parent(store, parent_state)
    previous = store.get_task(task.id).payload
    assert previous["external_execution_state"] == "dispatch_reserved"
    assert store.record_coding_worker_guidance_launch(
        task.id, "request-protected", token, {
            "classification":"launch-bound-provider-receipt-unverified",
            "guidance_identity_sha256":"a"*64,
            "launch_context_sha256":"b"*64,
        },
    ) is False
    after = store.get_task(task.id)
    assert after.status is TaskStatus.RUNNING
    assert after.payload == previous
    assert after.lease_lock is not None


@pytest.mark.parametrize("parent_state", ["draft","pending","running"])
def test_active_parent_guidance_launch_remains_permitted(store, parent_state):
    task, token = claimed_worker(store)
    assert store.reserve_coding_worker_launch(task.id, "request-protected", token) is True
    register_parent(store, parent_state)
    binding = {
        "classification":"launch-bound-provider-receipt-unverified",
        "guidance_identity_sha256":"a"*64,
        "launch_context_sha256":"b"*64,
    }
    assert store.record_coding_worker_guidance_launch(
        task.id, "request-protected", token, binding,
    ) is True
    assert store.get_task(task.id).payload["guidance_delivery"] == binding


def test_claim_with_unconfirmed_external_state_cannot_be_released_generically(store):
    task, token = claimed_worker(store)
    assert store.release_execution_claim(task.id, token) is False
    assert store.get_task(task.id).status is TaskStatus.RUNNING
    assert store.get_task(task.id).lease_lock is not None
    assert store.reserve_coding_worker_launch(task.id, "request-protected", token)
    assert store.release_execution_claim(task.id, token) is False
    assert store.get_task(task.id).payload["external_execution_state"] == "dispatch_reserved"
    assert store.abort_unlaunched_coding_worker_claim(
        task.id, "request-protected", claim_token=token,
    ) is False


def test_non_external_claim_can_be_released_as_before(store):
    task = Task(
        id="ordinary", workflow_id="parent", type="test", owner="owner",
        action="read:test", idempotency_key="ordinary",
    )
    store.create_task(task)
    token = store.try_claim_execution(task.id)
    assert token
    assert store.release_execution_claim(task.id, "wrong") is False
    assert store.release_execution_claim(task.id, token) is True
    assert store.get_task(task.id).lease_lock is None


def test_concurrent_schema_initialization_rolls_back_and_releases_lock(tmp_path, monkeypatch):
    path = str(tmp_path / "init-lock.sqlite")
    db = SQLiteRepository(path)
    db.close()
    holder = sqlite3.connect(path)
    holder.execute("BEGIN IMMEDIATE")
    original_connect = sqlite3.connect

    def fast_connect(database, *args, **kwargs):
        if str(database) == path:
            kwargs["timeout"] = 0.025
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fast_connect)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            SQLiteRepository(path)
    finally:
        holder.rollback()
        holder.close()
    resumed = SQLiteRepository(path)
    try:
        assert resumed._get_connection().in_transaction is False
        assert resumed._get_connection().execute(
            "SELECT name FROM sqlite_master WHERE name='tasks'"
        ).fetchone()
    finally:
        resumed.close()


def test_readback_preserves_distinct_idempotency_and_request_refusal(store):
    """Owner policy (QA 4424 N-1): the IDs must match; readback stays strict.

    A mismatched task is refused at registration. A row registered before the
    rule can neither be read back nor reserve a launch, but can still leave
    its prelaunch claim through the token-bound abort.
    """
    with pytest.raises(ValueError, match="request ID must equal"):
        store.create_task(Task(
            id="mismatched", workflow_id="parent", type="test", owner="owner",
            action="coding-worker:fix", idempotency_key="idempotency-not-request",
            mode=TaskMode.PRODUCTION, production_ready=True,
            payload={"coding_worker_request_id": "request-protected"},
        ))
    assert store.get_task("mismatched") is None
    task, token = claimed_worker(store, task_id="readback-id")
    with sqlite3.connect(store.db_path) as external:
        external.execute("UPDATE tasks SET idempotency_key='idempotency-not-request' "
                         "WHERE id='readback-id'")
    assert store.read_unconfirmed_coding_worker_claim(
        task.id, "request-protected", workflow_id="parent",
        owner="owner", operation="fix",
    ) is None
    assert store.get_task(task.id).status is TaskStatus.RUNNING
    assert store.reserve_coding_worker_launch(
        task.id, "request-protected", token,
    ) is False
    assert store.get_task(task.id).payload["external_execution_state"] == "unconfirmed"
    assert store.abort_unlaunched_coding_worker_claim(
        task.id, "request-protected", claim_token=token,
    ) is True
    assert store.get_task(task.id).status is TaskStatus.GOVERNANCE_BLOCKED

def test_authorized_binding_readback_requires_matching_idempotency(store):
    """Verify the original identity predicate remains separately restrictive."""
    task = Task(
        id="bound", workflow_id="parent", type="test", owner="owner",
        action="coding-worker:fix", idempotency_key="bound-request",
        mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": "bound-request"},
    )
    store.create_task(task)
    token = store.try_claim_execution(
        task.id, prearm_external_reconciliation=True,
    )
    assert token
    assert store.read_unconfirmed_coding_worker_claim(
        task.id, "bound-request", workflow_id="parent",
        owner="owner", operation="fix",
    ) == token
    assert store.read_unconfirmed_coding_worker_claim(
        task.id, "bound-request", workflow_id="parent",
        owner="other-owner", operation="fix",
    ) is None
