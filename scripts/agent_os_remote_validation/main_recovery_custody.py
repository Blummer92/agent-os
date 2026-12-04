"""Default-off single-flight custody on a trusted durable local SQLite store."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .main_health_check_selector import (
    EvidenceState, MainEvidenceSelection, MainEvidenceSnapshot, MainEvidenceTarget,
    select_main_evidence, valid_main_identity,
)

_ATTEMPT = re.compile(r"[A-Za-z0-9_.:-]{1,128}", re.ASCII)


@dataclass(frozen=True, slots=True)
class RecoveryKey:
    repository: str
    main_sha: str

    def __post_init__(self) -> None:
        if not valid_main_identity(self.repository, self.main_sha):
            raise ValueError("invalid repository or exact main SHA")
        object.__setattr__(self, "repository", self.repository.lower())


def _valid_attempt(value: object) -> bool:
    return type(value) is str and _ATTEMPT.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class MainCheckObservation:
    key: RecoveryKey
    selection: MainEvidenceSelection

    def __post_init__(self) -> None:
        if (type(self.key) is not RecoveryKey or type(self.selection) is not MainEvidenceSelection
                or type(self.selection.state) is not EvidenceState):
            raise ValueError("expected bound canonical main evidence")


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
    EVIDENCE_OBSERVED = "evidence-observed"
    RESERVATION_ACQUIRED = "reservation-acquired"
    RESERVATION_HELD = "reservation-held"
    SUBMISSION_RECORDED = "submission-recorded"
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
    evidence: MainEvidenceSelection | None = None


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
        return CustodyDecision(DecisionCode.SUBMISSION_RECORDED, key, attempt_id, receipt)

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
        if observation.selection.state is not EvidenceState.NO_RUN:
            return CustodyDecision(DecisionCode.EVIDENCE_OBSERVED, key, evidence=observation.selection)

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
                DecisionCode.SUBMISSION_RECORDED, key, receipt.attempt_id, receipt
            )
        except (sqlite3.Error, ValueError):
            return CustodyDecision(DecisionCode.CUSTODY_UNAVAILABLE, key)


def reserve_observed_main_recovery(
    target: MainEvidenceTarget, snapshot: MainEvidenceSnapshot, *, attempt_id: str,
    custody: SQLiteRecoveryCustody,
) -> CustodyDecision:
    """Reuse the exact-main selector; only complete absence can acquire custody."""
    selected = select_main_evidence(target, snapshot)
    if selected.state is EvidenceState.UNKNOWN:
        return CustodyDecision(DecisionCode.EVIDENCE_OBSERVED, evidence=selected)
    key = RecoveryKey(target.repository, target.main_sha)
    return custody.reserve(key, MainCheckObservation(key, selected), attempt_id)
