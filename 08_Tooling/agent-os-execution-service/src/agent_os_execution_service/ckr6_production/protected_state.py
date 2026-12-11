"""Protected, durable CKR6 approval and accepted-head state (trusted host only).

This is a storage adapter, NOT an authorization issuer, CKR6 evaluator, or
GitHub status publisher. The host must provide an independent current-intake
checker; its original-grant revocation source remains authoritative. Neither
PR checkout code nor worker processes may access the state directory.
"""
from __future__ import annotations

import hashlib
import json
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
_TERMINAL_ID = re.compile(r"[0-9a-f]{64}\Z")
# Terminal assignments leave the recovery sweep. Retirement is NOT revocation:
# it grants and withdraws nothing, never touches the witness, and deleting a
# row only re-adds a target whose terminal derivation is idempotent.
_RETIREMENTS_SCHEMA = """CREATE TABLE IF NOT EXISTS retirements (
    repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
    merge_commit TEXT NOT NULL, terminal_id TEXT NOT NULL,
    PRIMARY KEY (repository, pr_number))"""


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


def _private_directory(path: Path) -> os.stat_result:
    info = os.lstat(path)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077 or path.resolve() != path):
        raise ProtectedStateBlocked("ckr6-protected-directory-untrusted")
    return info


def _device(path: Path) -> int:
    return _private_directory(path).st_dev


def _validated_row(row: tuple) -> tuple[str | None, int, str | None]:
    record, digest, revoked, head = row
    if record is not None:
        _record(record)
    if head is not None:
        _head(head)
    if (type(revoked) is not int or revoked not in (0, 1)
            or digest != (hashlib.sha256(record).hexdigest() if record is not None else None)
            or (record is None and (revoked != 1 or head is not None))):
        raise ProtectedStateBlocked("ckr6-protected-record-corrupt")
    return digest, revoked, head


def _fingerprint(facts: tuple[str | None, int, str | None] | None) -> str | None:
    # Only a commitment leaves the protected approval database.
    return None if facts is None else hashlib.sha256(
        json.dumps(facts, separators=(",", ":")).encode()).hexdigest()


class ProtectedApprovalState:
    """Private approval store with an optional independent monotonic commitment.

    The trusted autonomous CLI always requires the witness. The standalone
    local harness may still use an unwitnessed store; it is not a hosted lane.
    The witness filesystem must be excluded from state-volume restores.
    """

    def __init__(self, file: str | Path, *,
                 original_is_active: Callable[[bytes], bool],
                 witness_file: str | Path | None = None) -> None:
        self._file = Path(file)
        self._witness = Path(witness_file) if witness_file is not None else None
        if not callable(original_is_active):
            raise ProtectedStateBlocked("ckr6-protected-intake-check-unavailable")
        self._original_is_active = original_is_active
        if not self._file.is_absolute() or self._file.name in ("", ".", ".."):
            raise ProtectedStateBlocked("ckr6-protected-path-invalid")
        self._check_witness_domain()

    def _check_witness_domain(self) -> None:
        if self._witness is None:
            return
        if not self._witness.is_absolute() or not self._witness.name:
            raise ProtectedStateBlocked("ckr6-protected-witness-path-invalid")
        try:
            if _device(self._file.parent) == _device(self._witness.parent):
                raise ProtectedStateBlocked("ckr6-protected-witness-not-independent")
        except (OSError, RuntimeError):
            raise ProtectedStateBlocked("ckr6-protected-witness-unavailable") from None

    @staticmethod
    def _check_file(file: Path) -> None:
        try:
            _private_directory(file.parent)
            info = os.lstat(file)
            if (not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o177):
                raise ProtectedStateBlocked("ckr6-protected-file-untrusted")
        except (OSError, RuntimeError):
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    def bootstrap(self) -> None:
        """New pairs only; never recreate a missing witness for existing state."""
        self._check_witness_domain()
        schemas = [(self._file, """CREATE TABLE approvals (
            repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
            record BLOB, digest TEXT, revoked INTEGER NOT NULL DEFAULT 0,
            latest_head TEXT, PRIMARY KEY (repository, pr_number),
            CHECK(revoked IN (0, 1)))""")]
        if self._witness is not None:
            schemas.append((self._witness, """CREATE TABLE commitments (
                repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
                digest TEXT NOT NULL, PRIMARY KEY (repository, pr_number))"""))
        try:
            # Reserve both files before initializing either. Never adopt or
            # replace an existing authority or witness file after interruption.
            for file, _ in schemas:
                _private_directory(file.parent)
                os.close(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
            for file, schema in schemas:
                with self._private_connection(file) as con:
                    con.execute(schema)
            with self._private_connection(self._file) as con:
                con.execute(_RETIREMENTS_SCHEMA)
        except OSError:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None

    @classmethod
    @contextmanager
    def _private_connection(cls, file: Path):
        cls._check_file(file)
        con = None
        try:
            con = sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
            con.execute("PRAGMA busy_timeout=5000")
            if con.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise ProtectedStateBlocked("ckr6-protected-journal-unavailable")
            con.execute("PRAGMA synchronous=FULL")
            yield con
        except sqlite3.Error:
            raise ProtectedStateBlocked("ckr6-protected-source-unavailable") from None
        finally:
            if con is not None:
                con.close()

    @contextmanager
    def _connect(self):
        with self._private_connection(self._file) as con:
            con.execute("SELECT repository, pr_number, record, digest, revoked, latest_head FROM approvals LIMIT 0")
            yield con

    @contextmanager
    def _open_witness(self):
        assert self._witness is not None
        self._check_witness_domain()
        try:
            with self._private_connection(self._witness) as witness:
                witness.execute("SELECT repository, pr_number, digest FROM commitments LIMIT 0")
                yield witness
        except ProtectedStateBlocked as exc:
            if str(exc) == "ckr6-protected-witness-mismatch":
                raise
            raise ProtectedStateBlocked("ckr6-protected-witness-unavailable") from None

    def _check_commitment(self, repository: str, pr_number: int,
                          facts: tuple[str | None, int, str | None] | None, *,
                          staged: tuple | None = None) -> None:
        if self._witness is None:
            return
        expected = _fingerprint(facts)
        following = _fingerprint(_validated_row(staged)) if staged is not None else None
        with self._open_witness() as witness:
            if following is not None:
                witness.execute("BEGIN IMMEDIATE")
            entry = witness.execute(
                "SELECT digest FROM commitments WHERE repository=? AND pr_number=?",
                (repository, pr_number)).fetchone()
            if (None if entry is None else entry[0]) != expected:
                raise ProtectedStateBlocked("ckr6-protected-witness-mismatch")
            if following is not None:
                if following != expected:
                    witness.execute("""INSERT INTO commitments VALUES (?,?,?)
                        ON CONFLICT(repository,pr_number) DO UPDATE SET digest=excluded.digest""",
                        (repository, pr_number, following))
                witness.execute("COMMIT")

    def _commit_approval_change(self, con: sqlite3.Connection, repository: str, pr_number: int,
                                old: tuple | None) -> None:
        # Advance the independent witness first. A failure before the primary
        # commit leaves a detectable mismatch; never repair it from local state.
        staged = self._get(con, repository, pr_number)
        if staged is None:
            raise ProtectedStateBlocked("ckr6-protected-witness-transition-invalid")
        self._check_commitment(repository, pr_number, _validated_row(old) if old is not None else None,
                               staged=staged)
        con.execute("COMMIT")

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
            self._commit_approval_change(con, repository, pr_number, row)

    def revoke(self, repository: str, pr_number: int) -> None:
        """Durable tombstone, including when a record has not yet been installed."""
        _target(repository, pr_number)
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            old = self._get(con, repository, pr_number)
            con.execute("""INSERT INTO approvals(repository,pr_number,record,digest,revoked,latest_head)
                VALUES (?,?,NULL,NULL,1,NULL)
                ON CONFLICT(repository,pr_number) DO UPDATE SET revoked=1""", (repository,pr_number))
            self._commit_approval_change(con, repository, pr_number, old)

    def installed(self, repository: str, pr_number: int) -> ApprovalSnapshot | None:
        """Read without checking the owner, for withdrawal only."""
        return self._read_snapshot(repository, pr_number, verify_owner=False)

    def snapshot(self, repository: str, pr_number: int) -> ApprovalSnapshot | None:
        return self._read_snapshot(repository, pr_number, verify_owner=True)

    def _read_snapshot(self, repository: str, pr_number: int, *,
                       verify_owner: bool) -> ApprovalSnapshot | None:
        _target(repository, pr_number)
        with self._connect() as con:
            row = self._get(con, repository, pr_number)
        facts = None if row is None else _validated_row(row)
        snapshot = ApprovalSnapshot(row[0], facts[2]) if facts is not None and not facts[1] else None
        if verify_owner and snapshot is not None:
            self._active(snapshot.record)
        self._check_commitment(repository, pr_number, facts)
        return snapshot

    @staticmethod
    def _has_retirements(con: sqlite3.Connection) -> bool:
        return con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retirements'",
        ).fetchone() is not None

    def _target_rows(self, *, after: tuple[str, int] | None, limit: int) -> list:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ProtectedStateBlocked("ckr6-protected-limit-invalid")
        if after is not None:
            if type(after) is not tuple or len(after) != 2:
                raise ProtectedStateBlocked("ckr6-protected-cursor-invalid")
            _target(*after)
        if self._witness is not None:
            with self._open_witness():
                pass
        with self._connect() as con:
            retired = ("" if not self._has_retirements(con) else
                       """ AND NOT EXISTS (SELECT 1 FROM retirements r
                           WHERE r.repository=approvals.repository
                           AND r.pr_number=approvals.pr_number)""")
            cursor = "" if after is None else " AND (repository, pr_number) > (?, ?)"
            return con.execute(
                f"""SELECT repository, pr_number FROM approvals WHERE revoked=0
                    AND record IS NOT NULL{retired}{cursor}
                    ORDER BY repository, pr_number LIMIT ?""",
                (*(after or ()), limit + 1)).fetchall()

    def active_targets(self, *, limit: int = 100) -> tuple[tuple[str, int], ...]:
        """Enumerate installed, non-revoked, non-retired approvals.

        Enumeration is not authorization: every consumer still goes through
        ``snapshot``, which re-checks the original owner grant.
        """
        rows = self._target_rows(after=None, limit=limit)
        if len(rows) > limit:
            raise ProtectedStateBlocked("ckr6-protected-targets-oversized")
        return tuple((r, n) for r, n in rows)

    def active_targets_page(self, *, after: tuple[str, int] | None = None,
                            limit: int = 100) -> tuple[tuple[tuple[str, int], ...], tuple[str, int] | None]:
        """Keyset page of sweep targets and the cursor of the next page (or None)."""
        rows = self._target_rows(after=after, limit=limit)
        page = tuple((r, n) for r, n in rows[:limit])
        return page, (page[-1] if len(rows) > limit else None)

    def retire(self, repository: str, pr_number: int, *, merge_commit: str,
               terminal_id: str) -> bool:
        """Exactly-once retirement of a terminal, still-authorized assignment.

        Idempotent for the same terminal identity; a different identity for
        the same target is a conflict. Revoked targets stay revoked instead.
        """
        _target(repository, pr_number)
        _head(merge_commit)
        if type(terminal_id) is not str or _TERMINAL_ID.fullmatch(terminal_id) is None:
            raise ProtectedStateBlocked("ckr6-protected-retirement-invalid")
        with self._connect() as con:
            con.execute(_RETIREMENTS_SCHEMA)
            con.execute("BEGIN IMMEDIATE")
            row = self._get(con, repository, pr_number)
            facts = None if row is None else _validated_row(row)
            if facts is None or facts[1] != 0 or row[0] is None:
                raise ProtectedStateBlocked("ckr6-protected-retirement-not-active")
            self._check_commitment(repository, pr_number, facts)
            # The original grant can be withdrawn after assignment() and
            # before the terminal audit. A retired row would evade recovery.
            # Check the independent source again while the local write is held.
            self._active(row[0])
            con.execute(
                """INSERT INTO retirements(repository,pr_number,merge_commit,terminal_id)
                   VALUES (?,?,?,?) ON CONFLICT(repository,pr_number) DO NOTHING""",
                (repository, pr_number, merge_commit, terminal_id))
            stored = con.execute(
                "SELECT merge_commit, terminal_id FROM retirements WHERE repository=? AND pr_number=?",
                (repository, pr_number)).fetchone()
            if stored != (merge_commit, terminal_id):
                raise ProtectedStateBlocked("ckr6-protected-retirement-conflict")
            con.execute("COMMIT")
        return True

    def retired(self, repository: str, pr_number: int) -> tuple[str, str] | None:
        """Read-only (merge_commit, terminal_id) of a retired target."""
        _target(repository, pr_number)
        with self._connect() as con:
            if not self._has_retirements(con):
                return None
            row = con.execute(
                "SELECT merge_commit, terminal_id FROM retirements WHERE repository=? AND pr_number=?",
                (repository, pr_number)).fetchone()
        return None if row is None else (row[0], row[1])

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
                self._commit_approval_change(con, repository, pr_number, row)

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