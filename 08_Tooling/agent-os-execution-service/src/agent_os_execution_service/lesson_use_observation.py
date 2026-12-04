"""Offline, read-only projection of independently witnessed CKR lesson use.

Only a trusted host can bind the readers. They must fetch and authenticate
source records before returning typed evidence. Neither an owner-reported
receipt nor delivery alone is an independently witnessed action. This module
is not registered to a CLI, MCP facade, gateway, or any runtime.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

_DIGEST = re.compile(r"[0-9a-f]{64}")
_SHA = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_ISSUER = re.compile(r"[a-z][a-z0-9-]{0,63}")
_LESSON = re.compile(r"LL-[1-9][0-9]{0,11}")
_REVISION = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")

Status = Literal["observed-use", "delivery-only", "unavailable", "invalid-evidence"]


@dataclass(frozen=True, slots=True)
class LessonUseKey:
    repository: str
    pull_request: int
    head_sha: str
    run_id: int
    run_attempt: int
    invocation_sha256: str
    ckr6_result_comment_id: int
    lesson_id: str
    source_revision: str
    guidance_sha256: str
    # Approved action fingerprint, fixed independently before observing the run.
    action_sha256: str


@dataclass(frozen=True, slots=True)
class DeliveryEvidence:
    key: LessonUseKey
    issuer: str
    artifact_sha256: str
    # In the trusted invocation's shared order, not producer wall-clock time.
    sequence: int


@dataclass(frozen=True, slots=True)
class PredicateSnapshot:
    artifact_sha256: str
    sequence: int
    action_present: bool


@dataclass(frozen=True, slots=True)
class ActionEvidence:
    key: LessonUseKey
    issuer: str
    artifact_sha256: str
    delivery_artifact_sha256: str
    before: PredicateSnapshot
    after: PredicateSnapshot


@dataclass(frozen=True, slots=True)
class LessonUseObservation:
    status: Status
    delivery_artifact_sha256: str | None = None
    action_artifact_sha256: str | None = None


def _matches(rule: re.Pattern[str], value: object, cap: int) -> bool:
    return type(value) is str and len(value) <= cap and rule.fullmatch(value) is not None


def _positive_id(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def _valid_snapshot(value: object) -> bool:
    return (
        type(value) is PredicateSnapshot
        and _matches(_DIGEST, value.artifact_sha256, 64)
        and _positive_id(value.sequence)
        and type(value.action_present) is bool
    )


def _valid_key(key: object) -> bool:
    if type(key) is not LessonUseKey:
        return False
    if not all(
        _positive_id(value)
        for value in (key.pull_request, key.run_id, key.run_attempt, key.ckr6_result_comment_id)
    ):
        return False
    if not (
        _matches(_REPO, key.repository, 201)
        and all(part not in {".", ".."} for part in key.repository.split("/"))
        and _matches(_SHA, key.head_sha, 40)
        and _matches(_LESSON, key.lesson_id, 15)
        and _matches(_REVISION, key.source_revision, 27)
        and all(_matches(_DIGEST, value, 64) for value in (
            key.invocation_sha256, key.guidance_sha256, key.action_sha256,
        ))
    ):
        return False
    try:
        datetime.fromisoformat(key.source_revision)
    except ValueError:
        return False
    return True


def observe_lesson_use(
    key: LessonUseKey,
    *,
    delivery_issuer: str,
    action_issuer: str,
    read_verified_delivery: Callable[[LessonUseKey], DeliveryEvidence | None] | None = None,
    read_verified_action: Callable[[LessonUseKey], ActionEvidence | None] | None = None,
) -> LessonUseObservation:
    """Correlate already-authenticated receipts; never infer reasoning or benefit.

    Reader and issuer configuration is trusted host policy, not caller input.
    The delivery reader verifies actual provider receipt (not merely selected
    guidance). The independent action reader verifies the actual named action,
    its use of the exact guidance delivery, and custody of both snapshots.
    The host must verify the shared per-invocation order independently. An owner
    report, a passing aggregate, or the same artifact twice cannot qualify.
    """
    if (
        not _valid_key(key)
        or not _matches(_ISSUER, delivery_issuer, 64)
        or not _matches(_ISSUER, action_issuer, 64)
        or delivery_issuer == action_issuer
    ):
        return LessonUseObservation("invalid-evidence")
    if read_verified_delivery is None:
        return LessonUseObservation("unavailable")
    try:
        delivery = read_verified_delivery(key)
    except Exception:  # noqa: BLE001 - reader failures never expose raw values or attest use
        return LessonUseObservation("unavailable")
    if delivery is None:
        return LessonUseObservation("unavailable")
    if (
        type(delivery) is not DeliveryEvidence
        or not _valid_key(delivery.key)
        or delivery.key != key
        or not _matches(_ISSUER, delivery.issuer, 64)
        or delivery.issuer != delivery_issuer
        or not _matches(_DIGEST, delivery.artifact_sha256, 64)
        or not _positive_id(delivery.sequence)
    ):
        return LessonUseObservation("invalid-evidence")

    try:
        action = read_verified_action(key) if read_verified_action is not None else None
    except Exception:  # noqa: BLE001 - reader failures never expose raw values or attest use
        action = None
    if action is None:
        return LessonUseObservation("delivery-only", delivery.artifact_sha256)
    if (
        type(action) is not ActionEvidence
        or not _valid_key(action.key)
        or action.key != key
        or not _matches(_ISSUER, action.issuer, 64)
        or action.issuer != action_issuer
        or not _matches(_DIGEST, action.artifact_sha256, 64)
        or not _matches(_DIGEST, action.delivery_artifact_sha256, 64)
        or action.delivery_artifact_sha256 != delivery.artifact_sha256
        or not _valid_snapshot(action.before)
        or not _valid_snapshot(action.after)
        or not action.before.sequence < delivery.sequence < action.after.sequence
        or len({delivery.artifact_sha256, action.artifact_sha256,
                action.before.artifact_sha256, action.after.artifact_sha256}) != 4
    ):
        return LessonUseObservation("invalid-evidence")
    if action.before.action_present or not action.after.action_present:
        # A pre-existing implementation or a green-but-unchanged run is not use.
        return LessonUseObservation("delivery-only", delivery.artifact_sha256)
    return LessonUseObservation("observed-use", delivery.artifact_sha256, action.artifact_sha256)
