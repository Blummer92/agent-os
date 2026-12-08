"""Protected, durable CKR6 approval and accepted-head state (trusted host only).

This is a storage adapter, NOT an authorization issuer, CKR6 evaluator, or
GitHub status publisher. The host must provide an independent current-intake
checker; its original-grant revocation source remains authoritative. Neither
PR checkout code nor worker processes may access the state directory.
"""
from __future__ import annotations

import hashlib
from contextlib import AbstractContextManager, contextmanager, nullcontext
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from .owner_authorization import OwnerAuthorizationSourceBlocked

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_RECORD = 65536


class ProtectedStateBlocked(ValueError):
    """Finite reason without secret, pathname, or database error details."""


class ApprovalSnapshot(NamedTuple):
    record: bytes
    latest_accepted_head: str | None


def _target(repository: str, pr_number: int) -> None:
    if (type(repository) is not str or repository != GITHUB_REPOSITORY
            or type(pr_number) is not int or pr_number < 1):
        raise ProtectedStateBlocked("ckr6-protected-target-invalid")


def _head(sha: str) -> None:
    if type(sha) is not str or _SHA.fullmatch(sha) is None:
        raise ProtectedStateBlocked("ckr6-protected-head-invalid")


def _record(record: bytes) -> None:
    if type(record) is not bytes or not 0 < len(record) <= _MAX_RECORD:
        raise ProtectedStateBlocked("ckr6-protected-record-invalid")


class ProtectedApprovalState:
    """Single private SQLite store for permanent revocation and progression.

    The same protected connection serializes record installation, tombstones,
    and latest-accepted-head CAS. It cannot protect against compromise of its
    owner or rollback of the *whole* storage volume: production needs an
    independent durable anti-rollback witness before claiming that property.
    """

    def __init__(self, file: str | Path, *,
                 original_is_active: Callable[[bytes], bool]) -> None:
        self._file = Path(file)
        if not callable(original_is_active):
            raise ProtectedStateBlocked("ckr6-protected-intake-check-unavailable")
        self._original_is_active = original_is_active
        if not self._file.is_absolute() or self._file.name in ("", ".", ".."):
            raise ProtectedStateBlocked("ckr6-protected-path-invalid")

    def _check_file(self) -> None:
        try:
            directory = os.lstat(self._file.parent)
            if (not stat.S_ISDIR(directory.st_mode)
                    or directory.st_uid != os.geteuid()
                    or stat.S_IMODE(directory.st_mode) & 0o077
                    or self._file.parent.resolve() != self._file.parent):
                raise ProtectedStateBlocked("ckr6-protected-directory-untrusted")
            info = os.lstat(self._file)
            if (not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o177):
                raise ProtectedStateBlocked("ckr6-protected-file-untrusted")
        except ProtectedStateBlocked:
            raise
        except (OSError, RuntimeError):
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def bootstrap(self) -> None:
        """Explicit trusted one-time initialization, not an implicit read repair."""
        try:
            directory = os.lstat(self._file.parent)
            if (not stat.S_ISDIR(directory.st_mode)
                    or directory.st_uid != os.geteuid()
                    or stat.S_IMODE(directory.st_mode) & 0o077
                    or self._file.parent.resolve() != self._file.parent):
                raise ProtectedStateBlocked("ckr6-protected-directory-untrusted")
            fd = os.open(self._file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            self._check_file()
            with self._connect(initializing=True) as con:
                con.execute("""CREATE TABLE approvals (
                    repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
                    record BLOB, digest TEXT, revoked INTEGER NOT NULL DEFAULT 0,
                    latest_head TEXT, PRIMARY KEY (repository, pr_number),
                    CHECK(revoked IN (0, 1)))""")
        except ProtectedStateBlocked:
            raise
        except (OSError, sqlite3.Error):
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    @contextmanager
    def _connect(self, *, initializing: bool = False):
        self._check_file()
        con = None
        try:
            con = sqlite3.connect(self._file.as_posix(), timeout=5, isolation_level=None)
            con.execute("PRAGMA busy_timeout=5000")
            # Full durability requires SQLite WAL and a private trusted volume.
            if con.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise ProtectedStateBlocked("ckr6-protected-journal-unavailable")
            con.execute("PRAGMA synchronous=FULL")
            if not initializing:
                con.execute("SELECT repository, pr_number, record, digest, revoked, latest_head FROM approvals LIMIT 0")
            yield con
        except ProtectedStateBlocked:
            raise
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None
        finally:
            if con is not None:
                con.close()

    def _active(self, record: bytes) -> None:
        try:
            active = self._original_is_active(record)
        except OwnerAuthorizationSourceBlocked as exc:
            raise ProtectedStateBlocked(
                "ckr6-owner-authorization-" + exc.source_reason.value
            ) from None
        except ProtectedStateBlocked:
            raise
        except Exception:
            raise ProtectedStateBlocked("ckr6-protected-intake-unavailable") from None
        if active is False:
            raise ProtectedStateBlocked("ckr6-protected-intake-revoked")
        if active is not True:
            raise ProtectedStateBlocked("ckr6-protected-intake-unavailable")

    @staticmethod
    def _get(con: sqlite3.Connection, repository: str, pr_number: int):
        return con.execute("SELECT record, digest, revoked, latest_head FROM approvals WHERE repository=? AND pr_number=?", (repository, pr_number)).fetchone()

    def publish_active(self, repository: str, pr_number: int, record: bytes) -> None:
        """Publisher port for trusted host; no new grant can be minted here."""
        _target(repository, pr_number)
        _record(record)
        self._active(record)
        digest = hashlib.sha256(record).hexdigest()
        try:
            with self._connect() as con:
                con.execute("BEGIN IMMEDIATE")
                row = self._get(con, repository, pr_number)
                if row is not None:
                    old, old_digest, revoked, _ = row
                    if revoked:
                        raise ProtectedStateBlocked("ckr6-protected-revoked")
                    if old != record or old_digest != digest:
                        raise ProtectedStateBlocked("ckr6-protected-record-conflict")
                self._active(record)
                if row is None:
                    con.execute("INSERT INTO approvals(repository,pr_number,record,digest,revoked,latest_head) VALUES (?,?,?,?,0,NULL)", (repository,pr_number,record,digest))
                con.execute("COMMIT")
        except ProtectedStateBlocked:
            raise
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def revoke(self, repository: str, pr_number: int) -> None:
        """Durable tombstone, including when a record has not yet been installed."""
        _target(repository, pr_number)
        try:
            with self._connect() as con:
                con.execute("BEGIN IMMEDIATE")
                con.execute("""INSERT INTO approvals(repository,pr_number,record,digest,revoked,latest_head)
                    VALUES (?,?,NULL,NULL,1,NULL)
                    ON CONFLICT(repository,pr_number) DO UPDATE SET revoked=1""", (repository,pr_number))
                con.execute("COMMIT")
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def installed(self, repository: str, pr_number: int) -> ApprovalSnapshot | None:
        """The stored record WITHOUT the owner check, for withdrawal only.

        Never use this to admit anything: ``snapshot`` is the authorizing read.
        """
        _target(repository, pr_number)
        with self._connect() as con:
            row = self._get(con, repository, pr_number)
        if row is None or row[2]:
            return None
        record, digest, _, latest = row
        _record(record)
        if hashlib.sha256(record).hexdigest() != digest:
            raise ProtectedStateBlocked("ckr6-protected-record-corrupt")
        return ApprovalSnapshot(record, latest)

    def snapshot(self, repository: str, pr_number: int) -> ApprovalSnapshot | None:
        _target(repository, pr_number)
        try:
            with self._connect() as con:
                row = self._get(con, repository, pr_number)
            if row is None or row[2]:
                return None
            record, digest, _, latest = row
            _record(record)
            if hashlib.sha256(record).hexdigest() != digest:
                raise ProtectedStateBlocked("ckr6-protected-record-corrupt")
            if latest is not None:
                _head(latest)
            self._active(record)
            return ApprovalSnapshot(record, latest)
        except ProtectedStateBlocked:
            raise
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def active_targets(self, *, limit: int = 100) -> tuple[tuple[str, int], ...]:
        """Enumerate installed, non-revoked approvals for the recovery sweep.

        Enumeration is not authorization: every consumer still goes through
        ``snapshot``, which re-checks the original owner grant.
        """
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ProtectedStateBlocked("ckr6-protected-limit-invalid")
        try:
            with self._connect() as con:
                rows = con.execute(
                    """SELECT repository, pr_number FROM approvals WHERE revoked=0
                       AND record IS NOT NULL ORDER BY pr_number LIMIT ?""",
                    (limit + 1,)).fetchall()
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None
        if len(rows) > limit:
            raise ProtectedStateBlocked("ckr6-protected-targets-oversized")
        return tuple((r, n) for r, n in rows)

    def read_active(self, repository: str, pr_number: int) -> bytes | None:
        snapshot = self.snapshot(repository, pr_number)
        return None if snapshot is None else snapshot.record

    def require_progression(self, repository: str, pr_number: int, head: str,
                            *, compare: Callable[[str, str], Mapping[str, object]]) -> ApprovalSnapshot:
        """Read-only gate. Validating ancestry from first head alone is insufficient."""
        _head(head)
        snapshot = self.snapshot(repository, pr_number)
        if snapshot is None:
            raise ProtectedStateBlocked("ckr6-protected-approval-missing")
        latest = snapshot.latest_accepted_head
        if latest is not None and latest != head:
            try:
                result = compare(latest, head)
            except Exception:
                raise ProtectedStateBlocked("ckr6-protected-progression-unavailable") from None
            if (not isinstance(result, Mapping) or result.get("status") != "ahead"
                    or not isinstance(result.get("base_commit"), Mapping)
                    or result["base_commit"].get("sha") != latest
                    or not isinstance(result.get("merge_base_commit"), Mapping)
                    or result["merge_base_commit"].get("sha") != latest):
                raise ProtectedStateBlocked("ckr6-protected-head-not-forward")
        return snapshot

    def record_published_head(self, repository: str, pr_number: int, head: str, *,
                              expected_record: bytes,
                              compare: Callable[[str, str], Mapping[str, object]],
                              reverify_current: Callable[[], bool],
                              verify_published: Callable[[], bool],
                              commit_fence: Callable[[], AbstractContextManager[None]] = nullcontext) -> None:
        """Trusted consumer port ONLY after independently verified publication.

        Reverify PR, criteria, scope and active record using bind_current_task_head,
        then independently authenticate the status for this exact head.
        Atomic CAS ensures a stale concurrent writer or revocation cannot win.
        """
        self._record_verified_head(
            repository, pr_number, head, expected_record=expected_record,
            compare=compare, reverify_current=reverify_current,
            verify_evidence=verify_published, commit_fence=commit_fence)

    def _record_verified_head(self, repository: str, pr_number: int, head: str, *,
                             expected_record: bytes,
                             compare: Callable[[str, str], Mapping[str, object]],
                             reverify_current: Callable[[], bool],
                             verify_evidence: Callable[[], bool],
                             commit_fence: Callable[[], AbstractContextManager[None]]) -> None:
        """Persist a verified head with caller-specific trusted evidence and a fence."""
        _head(head)
        _record(expected_record)
        old = self.require_progression(repository, pr_number, head, compare=compare)
        if old.record != expected_record:
            raise ProtectedStateBlocked("ckr6-protected-record-changed")
        try:
            # Status readback can take time while the PR advances to a new head.
            # Check currentness AFTER the readback so a superseded head cannot
            # advance the protected cursor merely because it was current before
            # the remote status proof was fetched.
            if verify_evidence() is not True or reverify_current() is not True:
                raise ProtectedStateBlocked("ckr6-protected-publication-unverified")
        except ProtectedStateBlocked:
            raise
        except Exception:
            raise ProtectedStateBlocked("ckr6-protected-publication-unavailable") from None
        try:
            with self._connect() as con:
                con.execute("BEGIN IMMEDIATE")
                row = self._get(con, repository, pr_number)
                if (row is None or row[2] or row[0] != old.record
                        or row[1] != hashlib.sha256(old.record).hexdigest()
                        or row[3] != old.latest_accepted_head):
                    raise ProtectedStateBlocked("ckr6-protected-state-changed")
                self._active(old.record)
                con.execute("UPDATE approvals SET latest_head=? WHERE repository=? AND pr_number=? AND revoked=0", (head,repository,pr_number))
                # Roll back if a lifecycle change was observed while waiting
                # for the SQLite writer or staging the cursor. This narrows
                # the gap; it cannot transact with an independent GitHub ref.
                try:
                    current = reverify_current()
                except Exception:
                    raise ProtectedStateBlocked("ckr6-protected-publication-unavailable") from None
                if current is not True:
                    raise ProtectedStateBlocked("ckr6-protected-publication-unverified")
                # The caller can fence its dispatch generation just for the
                # local commit, without holding the queue during provider I/O.
                with commit_fence():
                    con.execute("COMMIT")
        except ProtectedStateBlocked:
            raise
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def bind_current_head(self, transport, *, repository: str, pr_number: int,
                          event_head: str, key: bytes, clock):
        """Adapt existing CKR6 verifier to the protected store and progression.

        This is an input to a trusted producer only, *never* a verdict or a
        permission to write. The authoritative aggregate must still recheck
        everything immediately before publication, then call the CAS consumer
        port after a verified exact-head result has been published.
        """
        from .task_approval import bind_current_task_head

        snapshot = self.require_progression(
            repository, pr_number, event_head,
            compare=transport.read_base_comparison,
        )
        verified = bind_current_task_head(
            transport, read_active=self.read_active, key=key,
            repository=repository, pr_number=pr_number,
            event_head=event_head, clock=clock,
        )
        latest = self.snapshot(repository, pr_number)
        if latest != snapshot:
            raise ProtectedStateBlocked("ckr6-protected-state-changed")
        return verified