"""Muse F05: canonical identity on every original-claim reader.

Tests use real sqlite3.Row objects rather than fabricating dictionaries.
Case collision is defense-in-depth: ordinary SQLite tables cannot have both
STATUS and status columns, but malformed SELECTs and views can produce them.
"""
import sqlite3
import pytest
from workflow_scheduler.models import TaskStatus
from workflow_scheduler.repository.sqlite_repository import (
    _exact_sqlite_fields, _holds_original_execution_claim,
)


def row_from(query):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    try:
        return con.execute(query).fetchone()
    finally:
        con.close()


@pytest.mark.parametrize("field", [
    "status", "execution_claim_token", "lease_lock", "payload", "workflow_id", "owner",
])
def test_sibling_reader_requires_exact_column_spelling(field):
    keys = ("status", "execution_claim_token", "lease_lock", "payload", "workflow_id", "owner")
    selects = [f"'value' AS {k.upper() if field == k else k}" for k in keys]
    assert _exact_sqlite_fields(row_from("SELECT " + ", ".join(selects)), keys) is None


@pytest.mark.parametrize("uppercase,canonical", [
    ("STATUS","status"),
    ("EXECUTION_CLAIM_TOKEN","execution_claim_token"),
    ("LEASE_LOCK","lease_lock"),
    ("PAYLOAD","payload"),
    ("WORKFLOW_ID","workflow_id"),
    ("OWNER","owner"),
])
def test_sibling_reader_rejects_conflicting_aliases(uppercase, canonical):
    row = row_from(f"SELECT 'running' AS {uppercase}, 'failed' AS {canonical}")
    assert _exact_sqlite_fields(row, (canonical,)) is None


@pytest.mark.parametrize("bad_token", [None, "", 0, False])
def test_original_guard_requires_nonempty_canonical_token(bad_token):
    value = "NULL" if bad_token is None else "''"
    row = row_from(f"SELECT 'running' AS status, {value} AS execution_claim_token, 'held' AS lease_lock")
    assert _holds_original_execution_claim(row, bad_token) is False


def test_legitimate_canonical_fields_preserve_positional_values():
    row = row_from("SELECT 'running' AS status, 'token' AS execution_claim_token, "
                   "'held' AS lease_lock, '{\"ok\":true}' AS payload")
    values = _exact_sqlite_fields(row, ("status", "execution_claim_token", "lease_lock", "payload"))
    assert values["status"] == TaskStatus.RUNNING.value
    assert values["execution_claim_token"] == "token"
    assert values["payload"] == '{"ok":true}'
    assert _holds_original_execution_claim(row, "token") is True


def test_unrelated_alias_collision_is_fail_closed():
    row = row_from("SELECT 'running' AS status, 'token' AS execution_claim_token, "
                   "'held' AS lease_lock, 'x' AS FOO, 'y' AS foo")
    assert _holds_original_execution_claim(row, "token") is False
