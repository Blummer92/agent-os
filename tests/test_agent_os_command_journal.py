"""Offline crash/restart, duplicate, and contradictory ingress journal controls."""
import hashlib
import os
import sqlite3

import pytest

from scripts.agent_os_command_journal import record_observations, read_journal

REPO = "Blummer92/agent-os"


def row(*, issue=42, comment=123, operation="resume",
        reason="accepted-execution-unverified", terminal=False):
    identity = hashlib.sha256(
        f"{REPO}\0{issue}\0{comment}\0{operation}".encode()
    ).hexdigest()
    return {
        "repository": REPO, "issue_number": issue, "comment_id": comment,
        "operation": operation, "command_identity": identity,
        "reconciliation_status": reason,
        "terminal_command_disposition": terminal, "retry_authorized": False,
    }


def test_restart_is_durable_and_never_authorizes_retry(tmp_path):
    db = tmp_path / "protected-journal.db"
    assert record_observations(db, [row()]) == 1
    assert db.exists()
    # Fresh connection and object, modeling a process restart.
    records = read_journal(db)
    assert len(records) == 1
    assert records[0]["latest_reason"] == "accepted-execution-unverified"
    assert records[0]["retry_authorized"] == 0
    assert records[0]["terminal_command_disposition"] == 0


def test_duplicate_delivery_is_idempotent(tmp_path):
    db = tmp_path / "journal.db"
    assert record_observations(db, [row(), row()]) == 2
    assert record_observations(db, [row()]) == 1
    assert len(read_journal(db)) == 1
    with sqlite3.connect(db) as cx:
        assert cx.execute("SELECT count(*) FROM command_observations").fetchone()[0] == 1


def test_contradictory_provider_observation_is_explicit(tmp_path):
    db = tmp_path / "journal.db"
    record_observations(db, [row()])
    record_observations(db, [
        row(reason="transport-rejected", terminal=True)
    ])
    current = read_journal(db)
    assert len(current) == 1
    assert current[0]["conflict"] == 1
    assert current[0]["terminal_command_disposition"] == 0
    assert current[0]["retry_authorized"] == 0
    with sqlite3.connect(db) as cx:
        assert cx.execute("SELECT count(*) FROM command_observations").fetchone()[0] == 2


def test_different_comment_ids_remain_separate(tmp_path):
    db = tmp_path / "journal.db"
    record_observations(db, [
        row(comment=123), row(comment=124), row(operation="notion-read"),
    ])
    assert len(read_journal(db)) == 3


@pytest.mark.parametrize("mutation", [
    {"repository": "other/agent-os"},
    {"issue_number": 0},
    {"comment_id": True},
    {"operation": "../escape"},
    {"command_identity": "0" * 64},
    {"retry_authorized": True},
    {"terminal_command_disposition": True},
    {"reconciliation_status": "success"},
])
def test_invalid_or_privilege_escalating_observation_fails_closed(tmp_path, mutation):
    candidate = row()
    candidate.update(mutation)
    with pytest.raises(ValueError):
        record_observations(tmp_path / "journal.db", [candidate])


def test_invalid_batch_fails_atomically_without_partial_write(tmp_path):
    db = tmp_path / "journal.db"
    with pytest.raises(ValueError):
        record_observations(db, [row(), {**row(comment=125), "retry_authorized": True}])
    assert not db.exists()


def test_reconciler_into_journal_persists_unstarted_and_observed(tmp_path):
    from scripts.agent_os_command_reconciliation import reconcile_into_journal
    commands = [
        {"repository": REPO, "issue_number": 42, "comment_id": 123,
         "actor": "Blummer92", "operation": "resume"},
        {"repository": REPO, "issue_number": 42, "comment_id": 124,
         "actor": "Blummer92", "operation": "resume"},
    ]
    receipt = {
        "schema_version": 1, "repository": REPO,
        "issue_number": 42, "comment_id": 123, "operation": "resume",
        "run_id": 987, "run_attempt": 1,
        "logical_command_key": row()["command_identity"],
        "transport_disposition": "transport-accepted",
        "terminal_command_disposition": False,
        "external_effect_disposition": "unverified",
        "retry_authorized": False,
    }
    attempts = [{
        "repository": REPO, "event": "issue_comment", "run_id": 987,
        "run_attempt": 1, "operation": "resume", "receipt": receipt,
    }]
    db = tmp_path / "durable" / "commands.db"
    first = reconcile_into_journal(db, commands, attempts)
    assert len(first) == 2
    by_comment = {r["comment_id"]: r for r in first}
    assert by_comment[123]["latest_reason"] == "accepted-execution-unverified"
    assert by_comment[124]["latest_reason"] == "no-started-run-receipt"
    assert not any(r["retry_authorized"] for r in first)
    second = reconcile_into_journal(db, commands, attempts)
    assert second == first
    # Later contradictory evidence never upgrades the missing event to a success.
    receipt2 = {
        **receipt, "comment_id": 124,
        "logical_command_key": row(comment=124)["command_identity"],
    }
    attempts.append({**attempts[0], "run_id": 988,
                     "receipt": {**receipt2, "run_id": 988}})
    changed = reconcile_into_journal(db, commands, attempts)
    updated = {r["comment_id"]: r for r in changed}
    assert updated[124]["conflict"] == 1
    assert updated[124]["terminal_command_disposition"] == 0
    assert updated[124]["retry_authorized"] == 0


def test_private_journal_modes_are_enforced(tmp_path):
    db = tmp_path / "private" / "commands.db"
    record_observations(db, [row()])
    assert db.parent.stat().st_mode & 0o077 == 0
    assert db.stat().st_mode & 0o077 == 0
    assert read_journal(db)[0]["retry_authorized"] == 0


def test_world_readable_database_is_refused(tmp_path):
    db = tmp_path / "commands.db"
    record_observations(db, [row()])
    os.chmod(db, 0o644)
    with pytest.raises(ValueError, match="file-not-private"):
        read_journal(db)


def test_shared_parent_directory_is_refused(tmp_path):
    parent = tmp_path / "shared"
    parent.mkdir(mode=0o755)
    os.chmod(parent, 0o755)
    with pytest.raises(ValueError, match="directory-not-private"):
        record_observations(parent / "commands.db", [row()])


def test_symlinked_database_is_refused(tmp_path):
    db = tmp_path / "commands.db"
    record_observations(db, [row()])
    link = tmp_path / "alias.db"
    link.symlink_to(db)
    with pytest.raises(ValueError, match="symlink-refused"):
        read_journal(link)
