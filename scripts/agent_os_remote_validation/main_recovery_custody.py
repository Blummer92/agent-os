"""Offline custody for a single exact-main recovery request; no execution authority.

Only a trusted caller may supply main identity, classified evidence and
receipts. This module does not resolve refs, admit dispatch, authenticate a
receipt, or qualify aggregate validation. Its default-unwired SQLite adapter
assumes one protected, persistent local database shared by the trusted
coordinator's processes. It is not a multi-runner/distributed lock.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", re.ASCII)
_SHA = re.compile(r"[0-9a-f]{40}", re.ASCII)
_ATTEMPT = re.compile(r"[A-Za-z0-9_.:-]{1,128}", re.ASCII)


@dataclass(frozen=True, slots=True)
class RecoveryKey:
    repository: str
    main_sha: str

    def __post_init__(self) -> None:
        if (
            type(self.repository) is not str
            or _REPOSITORY.fullmatch(self.repository) is None
            or any(part in {".", ".."} for part in self.repository.split("/"))
            or type(self.main_sha) is not str
            or _SHA.fullmatch(self.main_sha) is None
        ):
            raise ValueError("invalid repository or exact main SHA")
        object.__setattr__(self, "repository", self.repository.lower())


def _valid_attempt(value: object) -> bool:
    return type(value) is str and _ATTEMPT.fullmatch(value) is not None


class EvidenceState(Enum):
    ABSENT = "absent"
    RUN_PENDING = "run-pending-before-check"
    TERMINAL_NO_CHECK = "terminal-run-without-check"
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED_PROVENANCE = "rejected-provenance"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class MainCheckObservation:
    """Result of a classified canonical read, not raw GitHub check data.

    ABSENT is a complete, trusted absence finding, not a missing check row
    alone. A known scheduled or in-progress run without a check is RUN_PENDING.
    An ambiguous read must stay UNAVAILABLE, never ABSENT.
    """

    key: RecoveryKey
    state: EvidenceState

    def __post_init__(self) -> None:
        if type(self.key) is not RecoveryKey or type(self.state) is not EvidenceState:
            raise ValueError("observation requires a validated key and evidence state")


class SubmissionOutcome(Enum):
    ACKNOWLEDGED = "acknowledged"
    PERMISSION_DENIED = "permission-denied"
    REJECTED = "rejected"
    INDETERMINATE = "indeterminate"


@dataclass(frozen=True, slots=True)
class SubmissionReceipt:
    """Bound report of a submission attempt; never proof of check execution."""

    key: RecoveryKey
    attempt_id: str
    outcome: SubmissionOutcome
    run_id: int | None = None

    def __post_init__(self) -> None:
        if (
            type(self.key) is not RecoveryKey
            or not _valid_attempt(self.attempt_id)
            or type(self.outcome) is not SubmissionOutcome
        ):
            raise ValueError("invalid submission receipt identity or outcome")
        if self.run_id is not None and (
            self.outcome is not SubmissionOutcome.ACKNOWLEDGED
            or type(self.run_id) is not int
            or not 0 < self.run_id < 2**63
        ):
            raise ValueError("invalid run ID for submission outcome")


class DecisionCode(Enum):
    INVALID_INPUT = "invalid-input"
    EVIDENCE_KEY_MISMATCH = "evidence-key-mismatch"
    MAIN_RUN_PENDING = "main-run-pending-before-check"
    MAIN_RUN_TERMINAL_NO_CHECK = "main-run-terminal-without-check"
    CHECK_PENDING = "check-pending"
    CHECK_SUCCESS_OBSERVED = "check-success-observed"
    CHECK_FAILED = "check-failed"
    CHECK_CANCELLED = "check-cancelled"
    CHECK_PROVENANCE_UNPROVEN = "check-provenance-unproven"
    CHECK_EVIDENCE_UNAVAILABLE = "check-evidence-unavailable"
    RESERVATION_ACQUIRED = "reservation-acquired"
    RESERVATION_HELD = "reservation-held"
    SUBMISSION_ACKNOWLEDGED = "submission-acknowledged-awaiting-evidence"
    SUBMISSION_PERMISSION_DENIED = "submission-permission-denied"
    SUBMISSION_REJECTED = "submission-rejected"
    SUBMISSION_INDETERMINATE = "submission-indeterminate"
    RECEIPT_NO_RESERVATION = "receipt-no-reservation"
    RECEIPT_ATTEMPT_MISMATCH = "receipt-attempt-mismatch"
    RECEIPT_CONFLICT = "receipt-conflict"
    CUSTODY_UNAVAILABLE = "custody-unavailable"


@dataclass(frozen=True, slots=True)
class CustodyDecision:
    code: DecisionCode
    key: RecoveryKey | None = None
    attempt_id: str | None = None
    receipt: SubmissionReceipt | None = None


_EVIDENCE_RESULTS = {
    EvidenceState.RUN_PENDING: DecisionCode.MAIN_RUN_PENDING,
    EvidenceState.TERMINAL_NO_CHECK: DecisionCode.MAIN_RUN_TERMINAL_NO_CHECK,
    EvidenceState.PENDING: DecisionCode.CHECK_PENDING,
    EvidenceState.SUCCESS: DecisionCode.CHECK_SUCCESS_OBSERVED,
    EvidenceState.FAILED: DecisionCode.CHECK_FAILED,
    EvidenceState.CANCELLED: DecisionCode.CHECK_CANCELLED,
    EvidenceState.REJECTED_PROVENANCE: DecisionCode.CHECK_PROVENANCE_UNPROVEN,
    EvidenceState.UNAVAILABLE: DecisionCode.CHECK_EVIDENCE_UNAVAILABLE,
}
_RECEIPT_RESULTS = {
    SubmissionOutcome.ACKNOWLEDGED: DecisionCode.SUBMISSION_ACKNOWLEDGED,
    SubmissionOutcome.PERMISSION_DENIED: DecisionCode.SUBMISSION_PERMISSION_DENIED,
    SubmissionOutcome.REJECTED: DecisionCode.SUBMISSION_REJECTED,
    SubmissionOutcome.INDETERMINATE: DecisionCode.SUBMISSION_INDETERMINATE,
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS main_recovery_custody_v1 (
    repository TEXT NOT NULL,
    main_sha TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    outcome TEXT,
    run_id INTEGER,
    PRIMARY KEY (repository, main_sha)
)
"""


class SQLiteRecoveryCustody:
    """At most one reservation per key in a single protected database.

    The caller must keep the DB and its SQLite side files on a durable trusted
    local volume. Neither age, lock release, a timeout, a missing run ID, nor
    an HTTP rejection permits an automatic retry or takeover. A crash with no
    receipt leaves the reservation held for separately governed reconciliation.
    """

    def __init__(self, path: Path) -> None:
        if not path.is_absolute() or not path.name:
            raise ValueError("custody requires an explicit absolute database path")
        self._path = path

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, timeout=1.0)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            yield db

    @staticmethod
    def _current(db: sqlite3.Connection, key: RecoveryKey) -> tuple | None:
        return db.execute(
            """SELECT attempt_id, outcome, run_id FROM main_recovery_custody_v1
               WHERE repository = ? AND main_sha = ?""",
            (key.repository, key.main_sha),
        ).fetchone()

    @staticmethod
    def _stored_decision(
        key: RecoveryKey, attempt_id: str, outcome: str | None, run_id: int | None
    ) -> CustodyDecision:
        if not _valid_attempt(attempt_id):
            raise ValueError("invalid stored attempt")
        if outcome is None:
            if run_id is not None:
                raise ValueError("unbound stored run ID")
            return CustodyDecision(DecisionCode.RESERVATION_HELD, key, attempt_id)
        receipt = SubmissionReceipt(key, attempt_id, SubmissionOutcome(outcome), run_id)
        return CustodyDecision(_RECEIPT_RESULTS[receipt.outcome], key, attempt_id, receipt)

    def reserve(
        self, key: RecoveryKey, observation: MainCheckObservation, attempt_id: str
    ) -> CustodyDecision:
        if (
            type(key) is not RecoveryKey
            or type(observation) is not MainCheckObservation
            or not _valid_attempt(attempt_id)
        ):
            return CustodyDecision(DecisionCode.INVALID_INPUT)
        if observation.key != key:
            return CustodyDecision(DecisionCode.EVIDENCE_KEY_MISMATCH, key)
        if observation.state is not EvidenceState.ABSENT:
            return CustodyDecision(_EVIDENCE_RESULTS[observation.state], key)

        try:
            with self._transaction() as db:
                current = self._current(db, key)
                if current is not None:
                    return self._stored_decision(key, *current)
                inserted = db.execute(
                    """INSERT INTO main_recovery_custody_v1 (repository, main_sha, attempt_id)
                       VALUES (?, ?, ?)""",
                    (key.repository, key.main_sha, attempt_id),
                )
                if inserted.rowcount != 1:
                    raise sqlite3.IntegrityError("expected one persisted reservation")
            # The transaction has committed before the caller learns it won.
            return CustodyDecision(DecisionCode.RESERVATION_ACQUIRED, key, attempt_id)
        except (sqlite3.Error, ValueError):
            return CustodyDecision(DecisionCode.CUSTODY_UNAVAILABLE, key)

    def record_receipt(self, receipt: SubmissionReceipt) -> CustodyDecision:
        if type(receipt) is not SubmissionReceipt:
            return CustodyDecision(DecisionCode.INVALID_INPUT)
        key = receipt.key
        try:
            with self._transaction() as db:
                current = self._current(db, key)
                if current is None:
                    return CustodyDecision(DecisionCode.RECEIPT_NO_RESERVATION, key)
                bound = self._stored_decision(key, *current)
                if bound.attempt_id != receipt.attempt_id:
                    return CustodyDecision(DecisionCode.RECEIPT_ATTEMPT_MISMATCH, key)
                if bound.receipt is not None:
                    if bound.receipt == receipt:
                        return bound
                    return CustodyDecision(DecisionCode.RECEIPT_CONFLICT, key)
                updated = db.execute(
                    """UPDATE main_recovery_custody_v1 SET outcome = ?, run_id = ?
                       WHERE repository = ? AND main_sha = ? AND attempt_id = ?
                       AND outcome IS NULL""",
                    (receipt.outcome.value, receipt.run_id, key.repository, key.main_sha,
                     receipt.attempt_id),
                )
                if updated.rowcount != 1:
                    raise sqlite3.IntegrityError("expected one persisted receipt")
            return CustodyDecision(
                _RECEIPT_RESULTS[receipt.outcome], key, receipt.attempt_id, receipt
            )
        except (sqlite3.Error, ValueError):
            return CustodyDecision(DecisionCode.CUSTODY_UNAVAILABLE, key)
