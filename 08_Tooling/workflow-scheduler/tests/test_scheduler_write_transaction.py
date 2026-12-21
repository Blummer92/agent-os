"""F01/F02: a locked SQLite write must not poison the shared connection."""
import ast
import inspect
import sqlite3

import pytest

from workflow_scheduler.models import ApprovalDecision, Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository


@pytest.fixture
def repo(tmp_path):
    r = SQLiteRepository(str(tmp_path / "claims.sqlite"))
    yield r
    r.close()


def task_for(repo, ident):
    task = Task(id=ident, workflow_id="workflow", type="test", owner="owner",
                action="read:test", idempotency_key=ident)
    repo.create_task(task)
    return task


@pytest.mark.parametrize("operation", [
    "create_task", "update_task", "try_claim_execution",
    "update_claimed_task", "release_execution_claim", "update_approval_decision",
])
def test_busy_writer_rolls_back_and_does_not_poison_store(repo, operation):
    original = task_for(repo, "existing")
    token = None
    if operation in ("update_claimed_task", "release_execution_claim"):
        token = repo.try_claim_execution(original.id)
        assert token
    current = repo.get_task(original.id)
    blocker = sqlite3.connect(repo.db_path, timeout=0.03)
    blocker.execute("BEGIN IMMEDIATE")
    repo._get_connection().execute("PRAGMA busy_timeout = 30")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            if operation == "create_task":
                task_for(repo, "second")
            elif operation == "update_task":
                current.status = TaskStatus.QUEUED
                repo.update_task(current)
            elif operation == "try_claim_execution":
                repo.try_claim_execution(original.id)
            elif operation == "update_claimed_task":
                repo.update_claimed_task(current, token)
            elif operation == "release_execution_claim":
                repo.release_execution_claim(original.id, token)
            else:
                repo.update_approval_decision(original.id, ApprovalDecision.APPROVED, "owner")
        assert repo._get_connection().in_transaction is False
    finally:
        blocker.rollback()
        blocker.close()
    task_for(repo, "after-failure")
    assert repo.get_task("after-failure") is not None
    if operation == "try_claim_execution":
        assert repo.get_task(original.id).status is TaskStatus.DRAFT
        assert repo.try_claim_execution(original.id)


def test_claim_failure_cannot_commit_on_unrelated_write(repo):
    original = task_for(repo, "never-dispatched")
    blocker = sqlite3.connect(repo.db_path, timeout=0.03)
    blocker.execute("BEGIN IMMEDIATE")
    repo._get_connection().execute("PRAGMA busy_timeout = 30")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            repo.try_claim_execution(original.id, prearm_external_reconciliation=True)
        assert repo._get_connection().in_transaction is False
    finally:
        blocker.rollback()
        blocker.close()
    task_for(repo, "unrelated")
    outcome = repo.get_task(original.id)
    assert outcome.status is TaskStatus.DRAFT
    assert outcome.lease_lock is None


def test_legacy_write_entrypoints_share_transaction_helper():
    tree = ast.parse(inspect.getsource(SQLiteRepository))
    methods = {node.name: node for node in tree.body[0].body
               if isinstance(node, ast.FunctionDef)}
    for name in (
        "create_workflow", "create_task", "update_task", "try_claim_execution",
        "update_claimed_task", "release_execution_claim",
        "create_approval_request", "update_approval_decision",
    ):
        assert any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_write_transaction"
            for node in ast.walk(methods[name])
        ), name
    assert any(
        isinstance(node, ast.Constant) and node.value == "BEGIN IMMEDIATE"
        for node in ast.walk(methods["_write_transaction"])
    )
