"""Contract and source-use tests for the shared held-claim row guard.

This is a row preflight only: each transaction must retain its own SQL
compare-and-set, request binding, rollback and audit behavior.
"""
import ast
import inspect
import sqlite3

import pytest

from workflow_scheduler.models import TaskStatus
from workflow_scheduler.repository.sqlite_repository import (
    SQLiteRepository,
    _holds_original_execution_claim,
)


@pytest.mark.parametrize(
    ("status", "token", "lease", "candidate", "expected"),
    [
        (TaskStatus.RUNNING.value, "original", "2026-12-18T00:00:00Z", "original", True),
        (TaskStatus.RUNNING.value, "original", "2026-12-18T00:00:00Z", "other", False),
        (TaskStatus.RUNNING.value, "original", None, "original", False),
        (TaskStatus.RUNNING.value, "original", "", "original", False),
        (TaskStatus.QUEUED.value, "original", "2026-12-18T00:00:00Z", "original", False),
        (TaskStatus.COMPLETED.value, "original", "2026-12-18T00:00:00Z", "original", False),
        (TaskStatus.FAILED.value, "original", "2026-12-18T00:00:00Z", "original", False),
        (TaskStatus.RUNNING.value, None, "2026-12-18T00:00:00Z", "original", False),
    ],
)
def test_shared_claim_row_preflight_matches_sqlite_rows(status, token, lease, candidate, expected):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT ? AS status, ? AS execution_claim_token, ? AS lease_lock",
            (status, token, lease),
        ).fetchone()
        assert _holds_original_execution_claim(row, candidate) is expected
    finally:
        connection.close()


def test_missing_row_fails_closed_and_does_not_infer_original_claim():
    assert _holds_original_execution_claim(None, "original") is False


def test_all_three_protected_writers_reuse_preflight_but_keep_own_cas():
    # AST prevents accidental removal of the shared check from any writer.
    tree = ast.parse(inspect.getsource(SQLiteRepository))
    methods = {m.name: m for m in tree.body[0].body if isinstance(m, ast.FunctionDef)}
    for name in (
        "reserve_coding_worker_launch",
        "record_coding_worker_guidance_launch",
        "settle_unconfirmed_execution",
    ):
        method = methods[name]
        checks = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_holds_original_execution_claim"
        ]
        assert len(checks) == 1, name
        # Preserve transaction ownership within each specific method.
        assert any(
            isinstance(node, ast.Constant) and node.value == "BEGIN IMMEDIATE"
            for node in ast.walk(method)
        ), name
        # Retain a *separate* conditional UPDATE in each writer.
        assert any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "UPDATE tasks SET" in node.value
            for node in ast.walk(method)
        ), name
