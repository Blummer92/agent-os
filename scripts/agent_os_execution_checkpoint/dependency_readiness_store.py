"""Append-only recovery store for canonical #1197 dependency-readiness evidence.

The store persists only the bounded, non-authorizing
``DependencyReadinessEvidence`` object.  It never persists a complete
``SingleIssuePilotInput`` or grants execution authority.  Records are keyed by
the existing content-addressed ``dependency-readiness:<sha256>`` identity and
reuse the checkpoint store's atomic/path-safety primitives.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from scripts.agent_os_execution_capabilities.dependencies import (
    DependencyReadinessEvidence,
    dependency_readiness_evidence_payload,
    reconstruct_dependency_readiness_evidence,
)

from .identity import canonical_content_id, canonical_json_bytes
from .store import (
    CheckpointStoreCapacityExceeded,
    CheckpointStoreIntegrityConflict,
    CheckpointStoreUnavailable,
    _atomic_write,
    _ensure_dir,
    _existing_records_footprint,
    _reject_symlink,
)

MAX_DEPENDENCY_READINESS_BYTES = 32 * 1024
MAX_DEPENDENCY_READINESS_RECORDS = 4096
MAX_DEPENDENCY_READINESS_STORE_BYTES = 64 * 1024 * 1024


class DependencyReadinessNotFound(LookupError):
    """No exact persisted readiness record exists for the requested identity."""


class DependencyReadinessIntegrityError(ValueError):
    """Persisted readiness bytes failed canonical reconstruction."""


@dataclass(frozen=True, slots=True)
class AppendDependencyReadinessOutcome:
    evidence_id: str
    path: Path
    already_present: bool


def serialize_dependency_readiness(evidence: DependencyReadinessEvidence) -> bytes:
    if type(evidence) is not DependencyReadinessEvidence:
        raise TypeError("evidence must be an exact DependencyReadinessEvidence")
    payload = canonical_json_bytes(dependency_readiness_evidence_payload(evidence))
    if len(payload) > MAX_DEPENDENCY_READINESS_BYTES:
        raise ValueError("dependency-readiness evidence exceeds serialized bound")
    return payload


def deserialize_dependency_readiness(payload: bytes | bytearray | memoryview | str) -> DependencyReadinessEvidence:
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    if len(raw) > MAX_DEPENDENCY_READINESS_BYTES:
        raise ValueError("dependency-readiness evidence exceeds serialized bound")
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("dependency-readiness evidence is not canonical JSON") from exc
    evidence = reconstruct_dependency_readiness_evidence(decoded)
    if serialize_dependency_readiness(evidence) != raw:
        raise ValueError("dependency-readiness evidence is not canonical byte form")
    return evidence


def _directory(store_root: Path | str) -> Path:
    return Path(store_root) / "dependency-readiness"


def _filename(evidence_id: str) -> str:
    canonical = canonical_content_id(evidence_id, "dependency-readiness", "evidence_id")
    return f"{canonical.partition(':')[2]}.json"


def append_dependency_readiness(store_root: Path | str, evidence: DependencyReadinessEvidence) -> AppendDependencyReadinessOutcome:
    if type(evidence) is not DependencyReadinessEvidence:
        raise TypeError("evidence must be an exact DependencyReadinessEvidence")
    directory = _directory(store_root)
    _reject_symlink(directory)
    _ensure_dir(directory)
    payload = serialize_dependency_readiness(evidence)
    filename = _filename(evidence.dependency_readiness_evidence_id)
    destination = directory / filename
    if not destination.exists():
        count, total_bytes = _existing_records_footprint(directory)
        if count + 1 > MAX_DEPENDENCY_READINESS_RECORDS or total_bytes + len(payload) > MAX_DEPENDENCY_READINESS_STORE_BYTES:
            raise CheckpointStoreCapacityExceeded("dependency-readiness store is at capacity")
    path, already_present = _atomic_write(directory, filename, payload)
    return AppendDependencyReadinessOutcome(
        evidence_id=evidence.dependency_readiness_evidence_id,
        path=path,
        already_present=already_present,
    )


def load_dependency_readiness(store_root: Path | str, evidence_id: str) -> DependencyReadinessEvidence:
    directory = _directory(store_root)
    _reject_symlink(directory)
    path = directory / _filename(evidence_id)
    _reject_symlink(path)
    try:
        payload = path.read_bytes()
    except FileNotFoundError as exc:
        raise DependencyReadinessNotFound(evidence_id) from exc
    except OSError as exc:
        raise CheckpointStoreUnavailable(f"unable to read {path}") from exc
    try:
        evidence = deserialize_dependency_readiness(payload)
    except (TypeError, ValueError) as exc:
        raise DependencyReadinessIntegrityError(str(exc)) from exc
    if evidence.dependency_readiness_evidence_id != evidence_id:
        raise CheckpointStoreIntegrityConflict("readiness filename/content identity mismatch")
    return evidence
