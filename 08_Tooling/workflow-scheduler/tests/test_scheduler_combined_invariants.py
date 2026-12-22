"""Combined synthetic Scheduler QA; no authority from tests."""
import sqlite3
from workflow_scheduler.models import Task, TaskStatus, TaskMode
from workflow_scheduler.repository import SQLiteRepository

def test_prelaunch_release_never_rearms_rejected_reservation(tmp_path):
    repo = SQLiteRepository(str(tmp_path / "combined.sqlite"))
    try:
        task = Task(id="combined", workflow_id="workflow", type="test",
                    owner="owner", action="coding-worker:fix",
                    idempotency_key="combined", mode=TaskMode.PRODUCTION,
                    production_ready=True,
                    payload={"coding_worker_request_id": "combined"})
        repo.create_task(task)
        token = repo.try_claim_execution(task.id, prearm_external_reconciliation=True)
        assert token
        assert repo.reserve_coding_worker_launch(task.id, "wrong-request", token) is False
        assert repo.abort_unlaunched_coding_worker_claim(task.id, task.id, claim_token=token) is True
        assert repo.reserve_coding_worker_launch(task.id, task.id, token) is False
        assert repo.try_claim_execution(task.id) is None
        assert repo.get_task(task.id).status is TaskStatus.GOVERNANCE_BLOCKED
    finally:
        repo.close()

def test_busy_claim_cannot_be_committed_by_unrelated_write(tmp_path):
    repo = SQLiteRepository(str(tmp_path / "combined.sqlite"))
    try:
        first = Task(id="first", workflow_id="workflow", type="test",
                     owner="owner", action="read:test", idempotency_key="first")
        repo.create_task(first)
        blocker = sqlite3.connect(repo.db_path)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            repo._get_connection().execute("PRAGMA busy_timeout = 30")
            try:
                repo.try_claim_execution(first.id)
                assert False, "expected lock failure"
            except sqlite3.OperationalError:
                pass
            assert repo._get_connection().in_transaction is False
        finally:
            blocker.rollback()
            blocker.close()
        other = Task(id="other", workflow_id="workflow", type="test",
                     owner="owner", action="read:test", idempotency_key="other")
        repo.create_task(other)
        assert repo.get_task(first.id).status is TaskStatus.DRAFT
    finally:
        repo.close()
