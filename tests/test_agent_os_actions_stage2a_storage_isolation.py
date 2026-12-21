"""Host-level safety counterexamples for using SQLite on ephemeral Actions runners.

These are test-only, synthetic tasks. No GitHub, provider, permission or
production database is contacted. The two runner databases are intentionally
disconnected; their claims MUST NOT be interpreted as global exclusivity.
"""
from __future__ import annotations

from workflow_scheduler.models import Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


def _task():
    return Task(
        id="example-task",
        workflow_id="example-workflow",
        type="test",
        owner="test",
        action="read:fixture",
        idempotency_key="one-original-task",
        status=TaskStatus.APPROVED,
    )


def test_shared_sqlite_file_has_one_claim_winner_and_restart_keeps_fence(tmp_path):
    path = str(tmp_path / "shared.sqlite")
    first = SQLiteRepository(path)
    second = SQLiteRepository(path)
    first.create_task(_task())
    original = first.try_claim_execution("example-task", prearm_external_reconciliation=True)
    assert type(original) is str and original
    assert second.try_claim_execution("example-task", prearm_external_reconciliation=True) is None
    after_restart = SQLiteRepository(path)
    assert after_restart.try_claim_execution("example-task") is None
    assert after_restart.get_task("example-task").status is TaskStatus.RUNNING


def test_distinct_ephemeral_runner_stores_can_both_claim_same_task(tmp_path):
    """Counterexample: separate runner-local SQLite is NOT a global claim store."""
    first = SQLiteRepository(str(tmp_path / "runner-a.sqlite"))
    second = SQLiteRepository(str(tmp_path / "runner-b.sqlite"))
    first.create_task(_task())
    second.create_task(_task())
    claim_a = first.try_claim_execution("example-task", prearm_external_reconciliation=True)
    claim_b = second.try_claim_execution("example-task", prearm_external_reconciliation=True)
    assert type(claim_a) is str and claim_a
    assert type(claim_b) is str and claim_b
    assert claim_a != claim_b
    assert first.get_task("example-task").status is TaskStatus.RUNNING
    assert second.get_task("example-task").status is TaskStatus.RUNNING
    # Neither observer can confirm or revoke a claim in the other store.
    assert first.try_claim_execution("example-task") is None
    assert second.try_claim_execution("example-task") is None
