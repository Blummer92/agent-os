"""Durable, non-executing journal for independently reconciled issue commands.

This embedded SQLite journal is an *observed transport/evidence* store, not
Scheduler admission, a dispatch queue, or proof of external effect. It may be
installed by a separate protected host only. Do not place it in a PR checkout
or enable automatic retry based on its contents.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import sqlite3
from pathlib import Path
from typing import Iterable, Mapping

REPOSITORY = "Blummer92/agent-os"
_REASON_CODES = frozenset({
    "no-started-run-receipt", "duplicate-or-replayed-attempt",
    "receipt-invalid-or-incomplete", "transport-rejected",
    "accepted-execution-unverified", "transport-unverified",
})
_SCHEMA = """
CREATE TABLE IF NOT EXISTS command_state (
 repository TEXT NOT NULL,
 issue_number INTEGER NOT NULL CHECK(issue_number > 0),
 comment_id INTEGER NOT NULL CHECK(comment_id > 0),
 operation TEXT NOT NULL,
 command_identity TEXT NOT NULL,
 first_reason TEXT NOT NULL,
 latest_reason TEXT NOT NULL,
 conflict INTEGER NOT NULL CHECK(conflict IN (0,1)),
 terminal_command_disposition INTEGER NOT NULL CHECK(terminal_command_disposition = 0),
 retry_authorized INTEGER NOT NULL CHECK(retry_authorized = 0),
 PRIMARY KEY (repository, issue_number, comment_id, operation)
);
CREATE TABLE IF NOT EXISTS command_observations (
 repository TEXT NOT NULL,
 issue_number INTEGER NOT NULL,
 comment_id INTEGER NOT NULL,
 operation TEXT NOT NULL,
 reconciliation_reason TEXT NOT NULL,
 PRIMARY KEY (repository, issue_number, comment_id, operation, reconciliation_reason),
 FOREIGN KEY(repository, issue_number, comment_id, operation)
 REFERENCES command_state(repository, issue_number, comment_id, operation)
);
"""


def _validate(row: object) -> tuple[str, int, int, str, str, str]:
    if not isinstance(row, Mapping):
        raise ValueError("command-journal-record-invalid")
    repo, issue, comment, operation = (
        row.get("repository"), row.get("issue_number"),
        row.get("comment_id"), row.get("operation"),
    )
    if (repo != REPOSITORY or type(issue) is not int or issue < 1
            or type(comment) is not int or comment < 1
            or type(operation) is not str
            or re.fullmatch(r"[a-z][a-z0-9-]{0,63}", operation) is None
            or row.get("reconciliation_status") not in _REASON_CODES
            or row.get("retry_authorized") is not False
            or row.get("terminal_command_disposition")
               is not (row.get("reconciliation_status") == "transport-rejected")):
        raise ValueError("command-journal-record-invalid")
    identity = hashlib.sha256(
        f"{repo}\0{issue}\0{comment}\0{operation}".encode("utf-8")
    ).hexdigest()
    if row.get("command_identity") != identity:
        raise ValueError("command-journal-identity-mismatch")
    return repo, issue, comment, operation, identity, row["reconciliation_status"]


def _private_database_path(db_path: Path) -> None:
    """Reject shared, symlinked, or foreign-owned protected journal storage."""
    if not db_path.is_absolute() or db_path == Path("/"):
        raise ValueError("command-journal-absolute-path-required")
    parent = db_path.parent
    if parent.is_symlink() or db_path.is_symlink():
        raise ValueError("command-journal-symlink-refused")
    if not parent.exists():
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = parent.stat(follow_symlinks=False)
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
            or directory.st_mode & 0o077):
        raise ValueError("command-journal-directory-not-private")
    if db_path.exists():
        file_info = db_path.stat(follow_symlinks=False)
        if (not stat.S_ISREG(file_info.st_mode) or file_info.st_uid != os.getuid()
                or file_info.st_mode & 0o077 or file_info.st_nlink != 1):
            raise ValueError("command-journal-file-not-private")


def record_observations(db_path: Path, rows: Iterable[Mapping]) -> int:
    """Persist a whole finite provider-observation batch atomically.

    Duplicate deliveries are idempotent. Divergent observations accumulate
    with explicit conflict, never silently replace old evidence or authorize
    a replay. A loss of this file on restart is not recoverable from Actions
    artifacts alone, so host backup and independently scoped access are
    deployment prerequisites.
    """
    if not isinstance(db_path, Path):
        raise ValueError("command-journal-path-required")
    entries = list(rows)
    if len(entries) > 500:
        raise ValueError("command-journal-batch-unbounded")
    prepared = [_validate(entry) for entry in entries]
    _private_database_path(db_path)
    # SQLite may create -journal, -wal or -shm sidecars. Enforce private
    # creation independently of the host's default umask.
    previous_umask = os.umask(0o077)
    try:
        connection = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    finally:
        os.umask(previous_umask)
    with connection:
        _private_database_path(db_path)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.executescript(_SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        try:
            for repo, issue, comment, operation, identity, reason in prepared:
                key = (repo, issue, comment, operation)
                existing = connection.execute(
                    "SELECT command_identity, first_reason, latest_reason, conflict "
                    "FROM command_state WHERE repository=? AND issue_number=? "
                    "AND comment_id=? AND operation=?", key,
                ).fetchone()
                if existing is None:
                    connection.execute(
                        "INSERT INTO command_state VALUES (?,?,?,?,?,?,?,0,0,0)",
                        (*key, identity, reason, reason),
                    )
                elif existing[0] != identity:
                    raise ValueError("command-journal-key-conflict")
                elif reason != existing[2]:
                    connection.execute(
                        "UPDATE command_state SET latest_reason=?, conflict=1 "
                        "WHERE repository=? AND issue_number=? AND comment_id=? "
                        "AND operation=?", (reason, *key),
                    )
                connection.execute(
                    "INSERT OR IGNORE INTO command_observations VALUES (?,?,?,?,?)",
                    (*key, reason),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return len(prepared)


def read_journal(db_path: Path) -> list[dict[str, object]]:
    """Bounded, deterministic readback. No command bodies or secrets stored."""
    _private_database_path(db_path)
    with sqlite3.connect(db_path, timeout=10) as connection:
        rows = connection.execute(
            "SELECT repository, issue_number, comment_id, operation, "
            "command_identity, latest_reason, conflict, "
            "terminal_command_disposition, retry_authorized "
            "FROM command_state ORDER BY issue_number, comment_id, operation "
            "LIMIT 501"
        ).fetchall()
    if len(rows) > 500:
        raise ValueError("command-journal-read-unbounded")
    return [dict(zip((
        "repository", "issue_number", "comment_id", "operation",
        "command_identity", "latest_reason", "conflict",
        "terminal_command_disposition", "retry_authorized",
    ), row)) for row in rows]
