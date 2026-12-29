"""Durable, fail-closed PR-head attempt queue for a trusted CKR6 host.

A PR webhook merely wakes enqueue_current(). Workers independently rebind the
original grant and live SHA through the direct producer and aggregate. This
module has NO GitHub credentials and publishes NO statuses by itself.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any

from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPO
from .github_transport import bind_live_pull_request

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_STAGES = ("produce", "publish")
_SCHEMA_VERSION = 2
_LEGACY_COLUMNS = (
    "seq", "repository", "pr_number", "head_sha", "status", "generation",
    "attempts", "lease_until", "next_retry", "dispatched_until",
    "dispatches", "receipt",
)
_CURRENT_COLUMNS = _LEGACY_COLUMNS[:-1] + ("producer_claim_dispatch", "receipt")
_MIGRATED_COLUMNS = _LEGACY_COLUMNS + ("producer_claim_dispatch",)


class DispatchBlocked(ValueError):
    """Finite stop reason, no path/SQL/provider exception text."""


@dataclass(frozen=True, slots=True)
class HeadClaim:
    seq: int
    repository: str
    pr_number: int
    head_sha: str
    generation: int
    attempt: int
    stage: str
    receipt: bytes | None = None


@dataclass(frozen=True, slots=True)
class _DispatchReservation:
    seq: int
    repository: str
    pr_number: int
    head_sha: str
    generation: int
    count: int
    deadline: int


class DurableHeadDispatcher:
    """Single protected queue shared by all trusted workers, not runner-local."""

    def __init__(self, file: str | Path):
        self._file = Path(file)
        if not self._file.is_absolute():
            raise DispatchBlocked("ckr6-dispatch-path-invalid")

    def _verify_file(self):
        try:
            parent = os.lstat(self._file.parent)
            f = os.lstat(self._file)
            if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
                    or stat.S_IMODE(parent.st_mode) & 0o077
                    or self._file.parent.resolve() != self._file.parent
                    or not stat.S_ISREG(f.st_mode) or f.st_uid != os.geteuid()
                    or stat.S_IMODE(f.st_mode) & 0o177):
                raise DispatchBlocked("ckr6-dispatch-file-untrusted")
        except DispatchBlocked:
            raise
        except (OSError, RuntimeError):
            raise DispatchBlocked("ckr6-dispatch-store-unavailable") from None

    @staticmethod
    def _ensure_schema(con):
        """Upgrade only the known legacy table under SQLite's writer fence.

        A legacy dispatch may already have reached GitHub. Treat every old
        nonzero intent as claimed/uncertain; migration must never authorize
        replay of a provider call whose outcome was not durably recorded.
        """
        def columns():
            return tuple(row[1] for row in con.execute("PRAGMA table_info(head_attempts)"))

        version = con.execute("PRAGMA user_version").fetchone()[0]
        found = columns()
        if version == _SCHEMA_VERSION and found in (_CURRENT_COLUMNS, _MIGRATED_COLUMNS):
            return
        if version != 0 or found not in (_LEGACY_COLUMNS, _CURRENT_COLUMNS, _MIGRATED_COLUMNS):
            raise DispatchBlocked("ckr6-dispatch-schema-unsupported")
        con.execute("BEGIN IMMEDIATE")
        try:
            # A different host process may have completed the migration.
            version = con.execute("PRAGMA user_version").fetchone()[0]
            found = columns()
            if version == _SCHEMA_VERSION and found in (_CURRENT_COLUMNS, _MIGRATED_COLUMNS):
                con.execute("COMMIT")
                return
            if version != 0 or found not in (_LEGACY_COLUMNS, _CURRENT_COLUMNS, _MIGRATED_COLUMNS):
                raise DispatchBlocked("ckr6-dispatch-schema-unsupported")
            if found == _LEGACY_COLUMNS:
                con.execute(
                    "ALTER TABLE head_attempts ADD COLUMN "
                    "producer_claim_dispatch INTEGER NOT NULL DEFAULT 0"
                )
            con.execute(
                "UPDATE head_attempts SET producer_claim_dispatch=dispatches "
                "WHERE dispatches>0"
            )
            con.execute("PRAGMA user_version=2")
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise

    @contextmanager
    def _connect(self, *, timeout: int = 5, bootstrap: bool = False):
        self._verify_file()
        con = None
        try:
            con = sqlite3.connect(self._file, timeout=timeout, isolation_level=None)
            if con.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise DispatchBlocked("ckr6-dispatch-journal-unavailable")
            con.execute("PRAGMA synchronous=FULL")
            if not bootstrap:
                self._ensure_schema(con)
            yield con
        except DispatchBlocked:
            raise
        except sqlite3.Error:
            raise DispatchBlocked("ckr6-dispatch-store-unavailable") from None
        finally:
            if con is not None:
                con.close()

    def bootstrap(self):
        """Explicit trusted initialization only; missing store never auto-repairs."""
        if self._file.exists():
            raise DispatchBlocked("ckr6-dispatch-already-exists")
        try:
            parent = os.lstat(self._file.parent)
            if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
                    or stat.S_IMODE(parent.st_mode) & 0o077
                    or self._file.parent.resolve() != self._file.parent):
                raise DispatchBlocked("ckr6-dispatch-directory-untrusted")
            fd = os.open(self._file, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            with self._connect(bootstrap=True) as con:
                con.execute("BEGIN IMMEDIATE")
                con.execute("""CREATE TABLE head_attempts(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
                    head_sha TEXT NOT NULL, status TEXT NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_until INTEGER NOT NULL DEFAULT 0,
                    next_retry INTEGER NOT NULL DEFAULT 0,
                    dispatched_until INTEGER NOT NULL DEFAULT 0,
                    dispatches INTEGER NOT NULL DEFAULT 0,
                    producer_claim_dispatch INTEGER NOT NULL DEFAULT 0,
                    receipt BLOB,
                    UNIQUE(repository, pr_number, head_sha))""")
                con.execute("PRAGMA user_version=2")
                con.execute("COMMIT")
        except DispatchBlocked:
            raise
        except (OSError, sqlite3.Error):
            raise DispatchBlocked("ckr6-dispatch-store-unavailable") from None

    @staticmethod
    def _target(repository, pr_number, head=None):
        if repository != _REPO or type(pr_number) is not int or pr_number < 1:
            raise DispatchBlocked("ckr6-dispatch-target-invalid")
        if head is not None and (type(head) is not str or _SHA.fullmatch(head) is None):
            raise DispatchBlocked("ckr6-dispatch-head-invalid")

    @staticmethod
    def _now(now):
        if type(now) is not int or now < 0:
            raise DispatchBlocked("ckr6-dispatch-clock-invalid")

    def enqueue_current(self, *, transport: Any, repository: str, pr_number: int,
                        issue_number: int, now: int) -> str:
        """Ignore event SHA: resolve and enqueue ONLY provider's live head.

        Event order is not trusted. The independent producer still verifies the
        original approval and full changed-file scope before doing any work.
        """
        self._target(repository, pr_number)
        self._now(now)
        if type(issue_number) is not int or issue_number < 1:
            raise DispatchBlocked("ckr6-dispatch-issue-invalid")
        try:
            pull = transport.read_pull(pr_number)
            head = pull["head"]["sha"]
            self._target(repository, pr_number, head)
            bind_live_pull_request(
                pull, repository=repository, pr_number=pr_number,
                head_sha=head, issue_number=issue_number)
        except Exception:
            raise DispatchBlocked("ckr6-dispatch-head-unavailable") from None
        # Remote Git comparison must not hold the SQLite write lock: take
        # a read snapshot, compare outside the transaction, then fence any
        # concurrent queue movement under BEGIN IMMEDIATE before writing.
        with self._connect() as con:
            latest = con.execute(
                """SELECT head_sha FROM head_attempts WHERE repository=?
                   AND pr_number=? ORDER BY seq DESC LIMIT 1""",
                (repository, pr_number)).fetchone()
        if latest is not None and latest[0] != head:
            try:
                comparison = transport.read_base_comparison(latest[0], head)
                base = comparison.get("base_commit")
                merge = comparison.get("merge_base_commit")
            except Exception:
                raise DispatchBlocked("ckr6-dispatch-progression-unavailable") from None
            if (not isinstance(comparison, dict)
                    or comparison.get("status") != "ahead"
                    or not isinstance(base, dict) or base.get("sha") != latest[0]
                    or not isinstance(merge, dict) or merge.get("sha") != latest[0]):
                raise DispatchBlocked("ckr6-dispatch-head-not-forward")
        with self._connect() as con:
            try:
                con.execute("BEGIN IMMEDIATE")
                latest_now = con.execute(
                    """SELECT head_sha FROM head_attempts WHERE repository=?
                       AND pr_number=? ORDER BY seq DESC LIMIT 1""",
                    (repository, pr_number)).fetchone()
                if latest_now != latest:
                    raise DispatchBlocked("ckr6-dispatch-state-changed")
                row = con.execute(
                    "SELECT status FROM head_attempts WHERE repository=? AND pr_number=? AND head_sha=?",
                    (repository, pr_number, head)).fetchone()
                if row is None:
                    con.execute(
                        """INSERT INTO head_attempts(repository,pr_number,head_sha,status,next_retry)
                           VALUES (?,?,?,'pending',?)""",
                        (repository, pr_number, head, now))
                # Never revive a permanently blocked/revoked head from a new
                # event. A new grant requires a separately authorized task.
                con.execute(
                    """UPDATE head_attempts SET status='superseded'
                       WHERE repository=? AND pr_number=? AND head_sha<>?
                       AND status IN ('pending','working','produced','publishing')""",
                    (repository, pr_number, head))
                con.execute("COMMIT")
            except sqlite3.Error:
                raise DispatchBlocked("ckr6-dispatch-store-unavailable") from None
        # If a new head appeared during the DB write, the caller receives a
        # STOP. A newer wake/reconciliation pass will enqueue the new head.
        try:
            if transport.read_pull(pr_number)["head"]["sha"] != head:
                raise DispatchBlocked("ckr6-dispatch-head-superseded")
        except DispatchBlocked:
            raise
        except Exception:
            raise DispatchBlocked("ckr6-dispatch-head-unavailable") from None
        return head

    def read_latest_completed_receipt(
        self, *, repository: str, pr_number: int, head_sha: str,
    ) -> tuple[int, int, bytes]:
        """Read only the latest durable row, never search back for a success."""
        self._target(repository, pr_number, head_sha)
        self._verify_file()
        try:
            with closing(sqlite3.connect(self._file.as_uri() + "?mode=ro", uri=True, timeout=5)) as con:
                row = con.execute(
                    """SELECT seq,generation,head_sha,status,receipt
                       FROM head_attempts WHERE repository=? AND pr_number=?
                       ORDER BY seq DESC LIMIT 1""", (repository, pr_number)).fetchone()
        except sqlite3.Error:
            raise DispatchBlocked("ckr6-dispatch-store-unavailable") from None
        if row is None or row[2] != head_sha or row[3] != "done":
            raise DispatchBlocked("ckr6-dispatch-head-not-latest-completed")
        seq, generation, _, _, receipt = row
        if type(receipt) is not bytes or not 0 < len(receipt) <= 70000:
            raise DispatchBlocked("ckr6-dispatch-receipt-invalid")
        return seq, generation, receipt

    def active_targets(self, *, limit: int = 100) -> tuple[tuple[str, int], ...]:
        """Bounded diagnostic view; queued work never supplies authorization."""
        page, next_cursor = self.active_targets_page(limit=limit)
        if next_cursor is not None:
            raise DispatchBlocked("ckr6-dispatch-targets-oversized")
        return page

    def active_targets_page(
        self, *, after: tuple[str, int] | None = None, limit: int = 100,
    ) -> tuple[tuple[tuple[str, int], ...], tuple[str, int] | None]:
        """Keyset page of unsettled LATEST attempts, without claiming leases."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise DispatchBlocked("ckr6-dispatch-limit-invalid")
        if after is not None:
            if type(after) is not tuple or len(after) != 2:
                raise DispatchBlocked("ckr6-dispatch-cursor-invalid")
            self._target(after[0], after[1])
        cutoff = "" if after is None else (
            " AND (h.repository > ? OR (h.repository = ? AND h.pr_number > ?))"
        )
        params = (limit + 1,) if after is None else (
            after[0], after[0], after[1], limit + 1,
        )
        with self._connect() as con:
            rows = con.execute(
                """SELECT h.repository,h.pr_number
                   FROM head_attempts AS h
                   WHERE h.seq = (
                     SELECT MAX(previous.seq) FROM head_attempts AS previous
                     WHERE previous.repository=h.repository
                       AND previous.pr_number=h.pr_number
                   )
                   AND h.status IN ('pending','working','produced','publishing')"""
                + cutoff + " ORDER BY h.repository,h.pr_number LIMIT ?",
                params,
            ).fetchall()
        targets = tuple((repository, pr) for repository, pr in rows)
        for repository, pr in targets:
            self._target(repository, pr)
        page = targets[:limit]
        return page, (page[-1] if len(targets) > limit else None)

    def due_stage(self, *, repository: str, pr_number: int, now: int) -> tuple[str, str] | None:
        """Read-only: (head, stage) of the latest active head when a claim is due.

        Lets the host decide WHERE a stage runs (producer workflow vs host
        publisher) without taking a lease. Claim fencing still decides who wins.
        """
        self._target(repository, pr_number)
        self._now(now)
        with self._connect() as con:
            row = con.execute(
                """SELECT head_sha,status,lease_until,next_retry,receipt IS NOT NULL,
                   dispatched_until,producer_claim_dispatch
                   FROM head_attempts WHERE repository=? AND pr_number=?
                   ORDER BY seq DESC LIMIT 1""", (repository, pr_number)).fetchone()
        if row is None:
            return None
        head, status, lease, due, has_receipt, dispatched, producer_claim = row
        if status == "blocked":
            raise DispatchBlocked("ckr6-dispatch-head-blocked")
        if status not in ("pending", "working", "produced", "publishing"):
            return None
        if due > now or (status in ("working", "publishing") and lease > now):
            return None
        if not has_receipt and dispatched:
            # A dispatch may have been accepted even without a producer claim.
            # Never infer that a GitHub job did not start merely from lease
            # expiry. Surface an actionable recovery reason; the operator must
            # reconcile the run or advance an authorized in-scope NEW head.
            # Old-head producer workers are fenced on supersession.
            if dispatched <= now:
                if producer_claim == 0:
                    raise DispatchBlocked("ckr6-dispatch-unclaimed-reconcile-required")
                raise DispatchBlocked("ckr6-dispatch-producer-attempt-unconfirmed")
            return None
        return head, ("publish" if has_receipt else "produce")

    def record_dispatch(self, *, repository: str, pr_number: int, head_sha: str,
                        now: int, until: int, max_dispatches: int) -> _DispatchReservation:
        """Atomically reserve ONE producer dispatch before provider I/O.

        due_stage is advisory. All admission checks must be repeated under
        BEGIN IMMEDIATE so concurrent webhooks/recovery workers cannot both
        dispatch after observing the same pending head. A potentially accepted
        provider dispatch cannot be retried solely on timer expiry.
        """
        self._target(repository, pr_number, head_sha)
        self._now(now)
        self._now(until)
        if until <= now or type(max_dispatches) is not int or not 1 <= max_dispatches <= 20:
            raise DispatchBlocked("ckr6-dispatch-policy-invalid")
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                """SELECT seq,head_sha,status,dispatches,dispatched_until,
                          next_retry,lease_until,receipt,generation
                   FROM head_attempts WHERE repository=? AND pr_number=?
                   ORDER BY seq DESC LIMIT 1""",
                (repository, pr_number)).fetchone()
            if row is None or row[1] != head_sha or row[2] not in ("pending", "working") or row[7] is not None:
                raise DispatchBlocked("ckr6-dispatch-state-changed")
            seq, _, status, dispatches, reserved, retry, lease, _, generation = row
            if reserved > now:
                raise DispatchBlocked("ckr6-dispatch-already-dispatched")
            if reserved:
                raise DispatchBlocked("ckr6-dispatch-prior-dispatch-unconfirmed")
            if retry > now or (status == "working" and lease > now):
                raise DispatchBlocked("ckr6-dispatch-state-changed")
            if dispatches >= max_dispatches:
                con.execute("UPDATE head_attempts SET status='blocked' WHERE seq=?", (seq,))
                con.execute("COMMIT")
                raise DispatchBlocked("ckr6-dispatch-attempt-limit")
            con.execute(
                "UPDATE head_attempts SET dispatched_until=?,dispatches=? WHERE seq=?",
                (until, dispatches + 1, seq))
            con.execute("COMMIT")
        return _DispatchReservation(seq, repository, pr_number, head_sha,
                                    generation, dispatches + 1, until)

    def _release_undispatched(self, reservation: _DispatchReservation, *, now: int) -> None:
        """Release only this exact still-current intent before dispatch API I/O."""
        if type(reservation) is not _DispatchReservation:
            raise DispatchBlocked("ckr6-dispatch-reservation-invalid")
        self._now(now)
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                """UPDATE head_attempts SET dispatched_until=0,dispatches=dispatches-1,
                       next_retry=MAX(next_retry,?)
                   WHERE seq=? AND repository=? AND pr_number=? AND head_sha=?
                       AND generation=? AND dispatches=? AND dispatched_until=?
                       AND status IN ('pending','working') AND receipt IS NULL
                       AND seq=(SELECT MAX(seq) FROM head_attempts WHERE repository=? AND pr_number=?)""",
                (now + 30, reservation.seq, reservation.repository, reservation.pr_number,
                 reservation.head_sha, reservation.generation, reservation.count,
                 reservation.deadline, reservation.repository, reservation.pr_number),
            )
            con.execute("COMMIT")

    def claim(self, *, repository: str, pr_number: int, now: int,
              lease_seconds: int = 120, max_attempts: int = 6,
              stage: str | None = None) -> HeadClaim | None:
        """Recover expired leases after restart; generation fences old workers.

        ``stage`` restricts the claim to one stage: the producer workflow only
        produces and the host publisher only publishes. A mismatch takes no lease.
        """
        self._target(repository, pr_number)
        self._now(now)
        if (type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600
                or type(max_attempts) is not int or not 1 <= max_attempts <= 20
                or (stage is not None and stage not in _STAGES)):
            raise DispatchBlocked("ckr6-dispatch-policy-invalid")
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                """SELECT seq,head_sha,status,generation,attempts,receipt,lease_until
                   ,dispatched_until,dispatches,producer_claim_dispatch
                   FROM head_attempts
                   WHERE repository=? AND pr_number=? AND status IN
                   ('pending','working','produced','publishing')
                   ORDER BY seq DESC LIMIT 1""", (repository, pr_number)).fetchone()
            if row is None:
                con.execute("COMMIT")
                return None
            (seq, head, status, generation, attempts, receipt, lease,
             dispatched, dispatches, last_producer_claim) = row
            due = con.execute("SELECT next_retry FROM head_attempts WHERE seq=?", (seq,)).fetchone()[0]
            if due > now or (status in ("working", "publishing") and lease > now):
                con.execute("COMMIT")
                return None
            if attempts >= max_attempts:
                con.execute("UPDATE head_attempts SET status='blocked' WHERE seq=?", (seq,))
                con.execute("COMMIT")
                raise DispatchBlocked("ckr6-dispatch-attempt-limit")
            row_stage = "publish" if receipt is not None else "produce"
            if stage is not None and stage != row_stage:
                con.execute("COMMIT")
                return None
            stage = row_stage
            if stage == "produce":
                # A producer may run once per durable dispatch intent. Lease
                # expiry cannot prove the previous worker stopped executing.
                if dispatched == 0:
                    raise DispatchBlocked("ckr6-dispatch-producer-not-reserved")
                if last_producer_claim >= dispatches:
                    raise DispatchBlocked("ckr6-dispatch-producer-attempt-unconfirmed")
            generation += 1
            con.execute(
                """UPDATE head_attempts SET status=?,generation=?,attempts=?,
                   lease_until=?,producer_claim_dispatch=CASE WHEN ? THEN dispatches
                       ELSE producer_claim_dispatch END WHERE seq=?""",
                ("publishing" if stage == "publish" else "working",
                 generation, attempts + 1, now + lease_seconds,
                 int(stage == "produce"), seq))
            con.execute("COMMIT")
        return HeadClaim(seq, repository, pr_number, head, generation,
                         attempts + 1, stage, receipt)

    def _assert_claim(self, con, claim: HeadClaim, required: str):
        if not isinstance(claim, HeadClaim):
            raise DispatchBlocked("ckr6-dispatch-claim-invalid")
        row = con.execute(
            """SELECT status,generation,head_sha FROM head_attempts
               WHERE seq=? AND repository=? AND pr_number=?""",
            (claim.seq, claim.repository, claim.pr_number)).fetchone()
        if row != (required, claim.generation, claim.head_sha):
            raise DispatchBlocked("ckr6-dispatch-claim-stale")

    @contextmanager
    def cursor_fence(self, claim: HeadClaim):
        """Serialize a protected cursor write with local supersession/reclaim.

        The protected store calls this only for its local COMMIT. Do not wait
        for the queue writer while holding the protected store's writer lock.
        It cannot lock the remote GitHub ref.
        """
        with self._connect(timeout=0) as con:
            con.execute("BEGIN IMMEDIATE")
            self._assert_claim(con, claim, "publishing")
            yield  # read-only transaction; _connect closes and releases the lock

    def produced(self, claim: HeadClaim, receipt: bytes):
        """Store signed evidence before remote publish; never store secrets."""
        if type(receipt) is not bytes or not 0 < len(receipt) <= 70000:
            raise DispatchBlocked("ckr6-dispatch-receipt-invalid")
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            self._assert_claim(con, claim, "working")
            con.execute("UPDATE head_attempts SET status='produced',receipt=?,lease_until=0 WHERE seq=?",
                        (receipt, claim.seq))
            con.execute("COMMIT")

    def completed(self, claim: HeadClaim, *, verify_published):
        """Mark complete only after an independently verified exact-head status."""
        self._complete_verified(claim, verify_evidence=verify_published)

    def _complete_verified(self, claim: HeadClaim, *, verify_evidence):
        """Mark the current generation done only after the consumer verifies evidence."""
        def require_evidence():
            try:
                verified = verify_evidence()
            except DispatchBlocked:
                raise
            except Exception:
                raise DispatchBlocked("ckr6-dispatch-publication-unavailable") from None
            if verified is not True:
                raise DispatchBlocked("ckr6-dispatch-publication-unverified")
        require_evidence()
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            self._assert_claim(con, claim, "publishing")
            # Recheck while holding the store lock; a stale worker's lease
            # generation can never complete a newer attempt.
            require_evidence()
            con.execute("UPDATE head_attempts SET status='done',lease_until=0 WHERE seq=?", (claim.seq,))
            con.execute("COMMIT")

    def failed(self, claim: HeadClaim, *, now: int, retryable: bool,
               discard_receipt: bool = False,
               safe_local_producer_failure: bool = False):
        """Bounded backoff; revoked or ambiguous grants must never retry open.

        ``discard_receipt`` returns a publish-stage head to production when its
        producer run conclusively failed, so a NEW trusted run re-evaluates it.
        Only a specifically classified local read/evaluation failure may
        release a produce-stage reservation. Unknown outcomes stay blocked.
        """
        self._now(now)
        if (type(retryable) is not bool or type(discard_receipt) is not bool
                or type(safe_local_producer_failure) is not bool
                or (discard_receipt and (not retryable or claim.stage != "publish"))
                or (safe_local_producer_failure and
                    (not retryable or claim.stage != "produce" or discard_receipt))):
            raise DispatchBlocked("ckr6-dispatch-policy-invalid")
        if not retryable or (claim.stage == "produce" and not safe_local_producer_failure):
            # An unknown producer outcome must not release its dispatch intent.
            status = "blocked"
        elif claim.stage == "publish" and not discard_receipt:
            status = "produced"
        else:
            status = "pending"
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            self._assert_claim(con, claim, "publishing" if claim.stage == "publish" else "working")
            con.execute(
                """UPDATE head_attempts SET status=?,lease_until=0,next_retry=?,
                   dispatched_until=CASE WHEN ? THEN dispatched_until ELSE 0 END,
                   receipt=CASE WHEN ? THEN NULL ELSE receipt END WHERE seq=?""",
                (status,
                 now + min(3600, 30 * 2 ** min(claim.attempt, 7))
                     if retryable and (claim.stage == "publish" or safe_local_producer_failure) else now,
                 int(claim.stage == "produce" and not safe_local_producer_failure),
                 int(discard_receipt), claim.seq))
            con.execute("COMMIT")
