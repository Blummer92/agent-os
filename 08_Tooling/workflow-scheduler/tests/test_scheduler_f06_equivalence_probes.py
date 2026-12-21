"""Behavioral probes for F06 equivalent-mutation classes, not mutation kills.

These probes do not replace three-writer mutmut, waive raw survivors, or prove
cross-GitHub-run authorization. They document SQLite/Python equivalence scope.
"""
import itertools
import json
import sqlite3

import pytest


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, workflow_id TEXT, status TEXT, payload TEXT,
            execution_claim_token TEXT, lease_lock TEXT, updated_at TEXT
        );
        CREATE TABLE workflows(workflow_id TEXT PRIMARY KEY, status TEXT);
    """)
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("t1", "wf1", "running", json.dumps({
            "coding_worker_request_id": "r1", "external_execution_state": "unconfirmed"
        }), "original", "held", "before"),
    )
    return conn


def test_select_identifier_case_preserves_sqlite_row_keys():
    conn = _db()
    try:
        original = conn.execute(
            "SELECT status, payload, workflow_id, execution_claim_token, lease_lock "
            "FROM tasks WHERE id=?", ("t1",),
        ).fetchone()
        cased = conn.execute(
            "select STATUS, PAYLOAD, WORKFLOW_ID, EXECUTION_CLAIM_TOKEN, LEASE_LOCK "
            "from TASKS where ID=?", ("t1",),
        ).fetchone()
        assert tuple(original) == tuple(cased)
        assert original.keys() == cased.keys()
        assert cased["PAYLOAD"] == original["payload"]
        assert cased["WORKFLOW_ID"] == original["workflow_id"]
    finally:
        conn.close()


@pytest.mark.parametrize("request_matches,state_matches", list(itertools.product([False, True], repeat=2)))
def test_wrong_claim_field_remains_fenced_by_sql_cas(request_matches, state_matches):
    conn = _db()
    try:
        stored_request = "r1" if request_matches else "other"
        stored_state = "unconfirmed" if state_matches else "dispatch_reserved"
        initial = {"coding_worker_request_id": stored_request, "external_execution_state": stored_state}
        conn.execute("UPDATE tasks SET payload=? WHERE id='t1'", (json.dumps(initial),))
        result = conn.execute(
            "UPDATE TASKS SET payload=?, updated_at=? WHERE ID=? AND STATUS=? "
            "AND EXECUTION_CLAIM_TOKEN=? AND LEASE_LOCK IS NOT NULL "
            "AND json_extract(payload, '$.coding_worker_request_id')=? "
            "AND json_extract(payload, '$.external_execution_state')='unconfirmed'",
            (json.dumps({**initial, "external_execution_state": "dispatch_reserved"}),
             "after", "t1", "running", "original", "r1"),
        )
        assert (result.rowcount == 1) == (request_matches and state_matches)
        if result.rowcount == 0:
            assert json.loads(conn.execute("SELECT payload FROM tasks").fetchone()[0]) == initial
    finally:
        conn.close()


def test_sqlite_keyword_case_and_transactions_are_equivalent():
    conn = _db()
    try:
        conn.commit()
        conn.execute("begin immediate")
        assert conn.in_transaction
        conn.rollback()
        conn.execute("BEGIN IMMEDIATE")
        assert conn.in_transaction
        conn.rollback()
    finally:
        conn.close()


def test_uppercase_guidance_json_path_is_not_general_equivalence():
    conn = _db()
    try:
        candidate = json.dumps({"guidance_delivery": {"digest": "x"}})
        assert conn.execute("SELECT json_type(?, '$.guidance_delivery')", (candidate,)).fetchone()[0] == "object"
        assert conn.execute("SELECT json_type(?, '$.GUIDANCE_DELIVERY')", (candidate,)).fetchone()[0] is None
        initial = json.loads(conn.execute("SELECT payload FROM tasks").fetchone()[0])
        assert set(initial) == {"coding_worker_request_id", "external_execution_state"}
        assert tuple(conn.execute(
            "SELECT json_type(payload,'$.guidance_delivery'), "
            "json_type(payload,'$.GUIDANCE_DELIVERY') FROM tasks"
        ).fetchone()) == (None, None)
        existing = {**initial, "guidance_delivery": {"digest": "x"}}
        assert set(existing) != {"coding_worker_request_id", "external_execution_state"}
    finally:
        conn.close()


def test_falsey_json_flag_and_required_pop_key_match_original():
    for value in ({}, {"a": 1}, {"nested": [1, None]}, {"n": float("nan")}):
        def outcome(flag):
            try:
                return ("ok", json.dumps(value, allow_nan=flag))
            except ValueError as exc:
                return ("error", type(exc).__name__)
        assert outcome(False) == outcome(None)
    before = {"external_execution_state": "dispatch_reserved"}
    left, right = before.copy(), before.copy()
    assert left.pop("external_execution_state", None) == right.pop("external_execution_state")
    assert left == right


def test_audit_workflow_id_can_be_inferred_from_same_locked_task():
    conn = _db()
    try:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT workflow_id FROM tasks WHERE id=?", ("t1",)).fetchone()
        inferred = conn.execute(
            "SELECT COALESCE(?, (SELECT workflow_id FROM tasks WHERE id=?))",
            (None, "t1"),
        ).fetchone()[0]
        assert inferred == row["workflow_id"] == "wf1"
        conn.rollback()
    finally:
        conn.close()
