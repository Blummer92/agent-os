"""Independent QA producer on the trusted host (Part of #4254, QA work of #4267).

This module is the single production caller of ``sign_independent_qa_result``
and the protected durable store that ``AuthenticatedQAOutcomeReader`` reads.
It grants nothing: it seals the verdict that a separately pinned QA workflow
run already reached for one exact head, and only after the signer re-reads
that run, its job, the live PR head, the owner-authorized task and the live
linked issue.

Trust boundaries
* The QA signing key lives only on the trusted host. It is never given to a
  coding worker, a candidate checkout or a PR-triggered job.
* The verdict comes from the pinned QA workflow's assessment artifact, never
  from a task payload or a command-line argument.
* The issue number comes from the owner-authorized approval, never from the
  assessment.
* One immutable record per assignment and exact head. Re-attesting the same
  run is idempotent; conflicting verdicts cannot replace that head's record.
  A separately authorized new head must have its own attestation.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Callable, Mapping

from .protected_state import ProtectedApprovalState, ProtectedStateBlocked, _private_directory
from .qa_attestation import AuthenticatedQAOutcomeReader, sign_independent_qa_result

ASSESSMENT_ARTIFACT_NAME = "agent-os-independent-qa-assessment"
ASSESSMENT_ARTIFACT_MEMBER = "assessment.json"
MAX_ASSESSMENT_BYTES = 32 * 1024
_MAX_RECORD_BYTES = 64 * 1024
_TASK = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_MAC = re.compile(r"[0-9a-f]{64}\Z")
_HEAD = re.compile(r"[a-f0-9]{40}")
_SCHEMA = """CREATE TABLE qa_records (
    assignment_id TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    record TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (assignment_id, head_sha))"""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _record_key(record: object) -> tuple[str, str, str]:
    """Validate the stored shape only; authenticity is the reader's job."""
    if (type(record) is not dict or set(record) != {"payload", "mac"}
            or type(record["payload"]) is not dict
            or type(record["mac"]) is not str or _MAC.fullmatch(record["mac"]) is None):
        raise ProtectedStateBlocked("independent-qa-record-invalid")
    task_id = record["payload"].get("assignment_id")
    head = record["payload"].get("head_sha")
    if (type(task_id) is not str or _TASK.fullmatch(task_id) is None
            or type(head) is not str or _HEAD.fullmatch(head) is None):
        raise ProtectedStateBlocked("independent-qa-record-invalid")
    try:
        encoded = _canonical(record)
    except (TypeError, ValueError):
        raise ProtectedStateBlocked("independent-qa-record-invalid") from None
    if len(encoded.encode("utf-8")) > _MAX_RECORD_BYTES:
        raise ProtectedStateBlocked("independent-qa-record-invalid")
    return task_id, head, encoded


class ProtectedQARecordStore:
    """Insert-once store of signed independent-QA records (trusted host only)."""

    def __init__(self, file: str | Path) -> None:
        self._file = Path(file)

    def bootstrap(self) -> None:
        """Create a new store; never adopt or replace an existing file."""
        try:
            _private_directory(self._file.parent)
            os.close(os.open(self._file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600))
        except OSError:
            raise ProtectedStateBlocked("independent-qa-store-unavailable") from None
        except ProtectedStateBlocked:
            raise ProtectedStateBlocked("independent-qa-store-untrusted") from None
        with self._connect(create=True) as con:
            con.execute(_SCHEMA)

    @contextmanager
    def _connect(self, *, create: bool = False):
        with ProtectedApprovalState._private_connection(self._file) as con:
            if not create:
                con.execute("SELECT assignment_id, head_sha, record, digest FROM qa_records LIMIT 0")
            yield con

    def put(self, record: Mapping[str, object]) -> bool:
        """Store ``record``. True if new, False if this exact record is already stored."""
        task_id, head, encoded = _record_key(record)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                con.execute(
                    "INSERT INTO qa_records (assignment_id, head_sha, record, digest) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(assignment_id, head_sha) DO NOTHING", (task_id, head, encoded, digest))
                inserted = con.execute("SELECT changes()").fetchone()[0] == 1
                row = con.execute(
                    "SELECT record, digest FROM qa_records WHERE assignment_id = ? AND head_sha = ?",
                    (task_id, head)).fetchone()
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        if row is None or row[0] != encoded or row[1] != digest:
            raise ProtectedStateBlocked("independent-qa-record-conflict")
        return inserted

    def get(self, task_id: str, head_sha: str) -> dict | None:
        if (type(task_id) is not str or _TASK.fullmatch(task_id) is None
                or type(head_sha) is not str or _HEAD.fullmatch(head_sha) is None):
            return None
        with self._connect() as con:
            row = con.execute(
                "SELECT record, digest FROM qa_records WHERE assignment_id = ? AND head_sha = ?",
                (task_id, head_sha)).fetchone()
        if row is None:
            return None
        if hashlib.sha256(row[0].encode("utf-8")).hexdigest() != row[1]:
            raise ProtectedStateBlocked("independent-qa-record-invalid")
        return json.loads(row[0])


def parse_assessment_artifact(data: object) -> dict:
    """Strict JSON object from the pinned QA run's artifact; no duplicate keys or NaN."""
    if type(data) is not bytes or not 0 < len(data) <= MAX_ASSESSMENT_BYTES:
        raise ValueError("independent-qa-assessment-invalid")

    def unique(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate key")
        return dict(pairs)

    def no_constant(_):
        raise ValueError("non-finite number")

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("independent-qa-assessment-invalid") from None
    if type(value) is not dict:
        raise ValueError("independent-qa-assessment-invalid")
    return value


@dataclass(frozen=True, slots=True)
class QAAttestation:
    state: str  # "qa-attested" or "qa-already-attested"
    assignment_id: str
    pr_number: int
    head_sha: str
    verdict: str
    qa_evidence_id: str


def qa_event_id(qa_run_id: int, qa_run_attempt: int, qa_job_id: int) -> str:
    """Deterministic, so re-attesting the same run yields the identical record."""
    return f"independent-qa:{qa_run_id}.{qa_run_attempt}:{qa_job_id}"


def attest_independent_qa(
    *,
    store: ProtectedQARecordStore,
    task_id: str,
    repository: str,
    pr_number: int,
    head_sha: str,
    qa_run_id: int,
    qa_run_attempt: int,
    qa_job_id: int,
    trusted_workflow_id: int,
    trusted_job_name: str,
    read_run: Callable[[int], object],
    read_job: Callable[[int], object],
    read_current_head: Callable[[int], str],
    read_assessment: Callable[[str], object],
    read_authorized_task: Callable[[str], object],
    read_live_linked_issue: Callable[[int], object],
    signing_key: bytes,
) -> QAAttestation:
    """Sign the pinned QA run's own verdict for one exact head and persist it once."""
    if type(store) is not ProtectedQARecordStore:
        raise ValueError("independent-qa-producer-input-invalid")
    authorized = read_authorized_task(task_id)
    first = read_assessment(task_id)
    if (type(authorized) is not dict or type(authorized.get("issue_number")) is not int
            or type(first) is not dict or type(first.get("finding_candidate")) is not dict):
        raise ValueError("independent-qa-producer-evidence-unverified")
    record = sign_independent_qa_result(
        task_id=task_id, repository=repository,
        # The owner-authorized approval, not the assessment, names the issue.
        issue_number=authorized["issue_number"],
        pr_number=pr_number, head_sha=head_sha,
        event_id=qa_event_id(qa_run_id, qa_run_attempt, qa_job_id),
        candidate=deepcopy(first["finding_candidate"]),
        qa_run_id=qa_run_id, qa_run_attempt=qa_run_attempt, qa_job_id=qa_job_id,
        trusted_workflow_id=trusted_workflow_id, trusted_job_name=trusted_job_name,
        read_run=read_run, read_job=read_job, read_current_head=read_current_head,
        read_independent_assessment=read_assessment,
        read_authorized_task=read_authorized_task,
        read_live_linked_issue=read_live_linked_issue,
        signing_key=signing_key,
    )
    inserted = store.put(record)
    payload = record["payload"]
    return QAAttestation(
        state="qa-attested" if inserted else "qa-already-attested",
        assignment_id=task_id, pr_number=pr_number, head_sha=head_sha,
        verdict=payload["verdict"],
        qa_evidence_id=f"qa-run:{qa_run_id}.{qa_run_attempt}:{qa_job_id}",
    )


def qa_outcome_reader(
    store: ProtectedQARecordStore,
    *,
    read_run: Callable[[int], object],
    read_job: Callable[[int], object],
    read_current_head: Callable[[int], str],
    read_authorized_task: Callable[[str], object],
    read_live_linked_issue: Callable[[int], object],
    read_qualified_dispatch_run: Callable[..., object],
    qa_key: bytes,
    trusted_workflow_id: int,
    trusted_job_name: str,
    expected_repository: str,
) -> AuthenticatedQAOutcomeReader:
    """The ``read_verified_qa`` port for assignment completion, backed by this store.

    ``read_qualified_dispatch_run`` is required: the exact-type reader must
    re-qualify workflow-dispatch provenance on every read, so no caller can
    construct it without that veto-only port installed.
    """
    def read_signed_record(task_id: str) -> object:
        # Select by the current protected assignment, not by insertion order.
        # The authenticated reader still checks the live head and grant again.
        authorized = read_authorized_task(task_id)
        if not isinstance(authorized, Mapping) or authorized.get("assignment_id") != task_id:
            return None
        head = authorized.get("head_sha")
        return store.get(task_id, head) if type(head) is str else None

    return AuthenticatedQAOutcomeReader(
        read_signed_record=read_signed_record, read_run=read_run, read_job=read_job,
        read_current_head=read_current_head, read_authorized_task=read_authorized_task,
        read_live_linked_issue=read_live_linked_issue,
        read_qualified_dispatch_run=read_qualified_dispatch_run, qa_key=qa_key,
        trusted_workflow_id=trusted_workflow_id, trusted_job_name=trusted_job_name,
        expected_repository=expected_repository,
    )


__all__ = [
    "ASSESSMENT_ARTIFACT_MEMBER", "ASSESSMENT_ARTIFACT_NAME", "MAX_ASSESSMENT_BYTES",
    "ProtectedQARecordStore", "QAAttestation", "attest_independent_qa",
    "parse_assessment_artifact", "qa_event_id", "qa_outcome_reader",
]
