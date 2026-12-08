"""Read-only GitHub-backed reacquisition of current execution authorization.

GitHub transport is injected. Only exact repository-owner-authored machine
records can produce execution-authorization evidence. This module performs no
GitHub/network/runtime/write operation itself.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Literal, Protocol, runtime_checkable

from .authorization import ExecutionAuthorizationEvidence

EXECUTION_AUTHORIZATION_SOURCE_SCHEMA_VERSION = "1.0"
EXECUTION_AUTHORIZATION_COMMENT_MARKER = "agent-os-execution-authorization/v1"
MAX_COMMENTS = 512
MAX_COMMENT_BYTES = 32 * 1024
MAX_TOTAL_COMMENT_BYTES = 256 * 1024
MAX_TEXT_BYTES = 512

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", re.ASCII)
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$", re.ASCII)
_AUTHORIZATION_ID_RE = re.compile(
    r"^execution-authorization:[0-9a-f]{64}$", re.ASCII
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,511}$", re.ASCII)
_GITHUB_APP_BOT_SUFFIX = "[bot]"
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", re.ASCII
)
_RECORD_KEYS = frozenset(
    {
        "schema_version",
        "issue_number",
        "authorizer_id",
        "authorized_candidate_packet_id",
        "authorized_invocation_id",
        "authorized_operation",
        "request_fingerprint",
        "command_plan_id",
        "repository",
        "expected_sha",
        "authorized_at",
        "expires_at",
        "execution_authorized",
        "authorization_id",
    }
)


class ExecutionAuthorizationSourceStatus(str, Enum):
    CURRENT = "current"
    BLOCKED = "blocked"
    STALE = "stale"
    NEEDS_DECISION = "needs-decision"


class ExecutionAuthorizationSourceReason(str, Enum):
    CURRENT = "current"
    AUTHORIZATION_MISSING = "authorization-missing"
    AUTHORIZATION_REVOKED = "authorization-revoked"
    AUTHORIZATION_EXPIRED = "authorization-expired"
    AUTHORIZATION_NOT_YET_ACTIVE = "authorization-not-yet-active"
    AUTHORIZATION_SUPERSEDED = "authorization-superseded"
    BINDING_MISMATCH = "binding-mismatch"
    SOURCE_INCOMPLETE = "source-incomplete"
    SOURCE_AMBIGUOUS = "source-ambiguous"
    OWNER_UNSUPPORTED = "owner-unsupported"
    TRUSTED_RECORD_MALFORMED = "trusted-record-malformed"
    SOURCE_UNAVAILABLE = "source-unavailable"


def _canonical_json(payload: object) -> str:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _text(value: object, name: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty canonical text")
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in value
    ):
        raise ValueError(f"{name} is outside bounds")
    return value


def _identifier(value: object, name: str) -> str:
    text = _text(value, name)
    if not _IDENTIFIER_RE.fullmatch(text):
        raise ValueError(f"{name} is malformed")
    return text


def _comment_author_login(value: object) -> str:
    """Validate a comment author, admitting GitHub App logins ``<slug>[bot]``.

    A bot login only ever names an untrusted non-owner comment: ``owner_login``
    keeps strict identifier validation and ``owner_type`` must be ``User``, so
    a ``[bot]`` author can never equal the trusted owner or authorize (#3618).
    """
    text = _text(value, "author_login")
    base = text.removesuffix(_GITHUB_APP_BOT_SUFFIX)
    if not _IDENTIFIER_RE.fullmatch(base):
        raise ValueError("author_login is malformed")
    return text


def _repository(value: object) -> str:
    text = _text(value, "repository")
    if not _REPOSITORY_RE.fullmatch(text):
        raise ValueError("repository is malformed")
    return text


def _timestamp(value: object, name: str) -> datetime:
    text = _text(value, name)
    if not _TIMESTAMP_RE.fullmatch(text):
        raise ValueError(f"{name} must use canonical UTC seconds")
    parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != text:
        raise ValueError(f"{name} is not canonical")
    return parsed


def _positive_int(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise TypeError(f"{name} must be a positive exact integer")
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionAuthorizationCommentSnapshot:
    comment_id: int
    author_login: str
    created_at: str
    body: str
    author_account_id: int | None = None
    updated_at: str | None = None

    def __post_init__(self) -> None:
        _positive_int(self.comment_id, "comment_id")
        _comment_author_login(self.author_login)
        _timestamp(self.created_at, "created_at")
        if self.updated_at is not None:
            _timestamp(self.updated_at, "updated_at")
        if self.author_account_id is not None:
            _positive_int(self.author_account_id, "author_account_id")
        if type(self.body) is not str or len(self.body.encode("utf-8")) > MAX_COMMENT_BYTES:
            raise ValueError("comment body is outside bounds")


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionAuthorizationSourceSnapshot:
    repository: str
    issue_number: int
    owner_login: str
    owner_type: str
    comments_complete: bool
    comments: tuple[ExecutionAuthorizationCommentSnapshot, ...]
    owner_account_id: int | None = None

    def __post_init__(self) -> None:
        _repository(self.repository)
        _positive_int(self.issue_number, "issue_number")
        _identifier(self.owner_login, "owner_login")
        _text(self.owner_type, "owner_type")
        if self.owner_account_id is not None:
            _positive_int(self.owner_account_id, "owner_account_id")
        if type(self.comments_complete) is not bool:
            raise TypeError("comments_complete must be an exact boolean")
        if type(self.comments) is not tuple or len(self.comments) > MAX_COMMENTS:
            raise ValueError("comments must be a bounded exact tuple")
        if any(type(item) is not ExecutionAuthorizationCommentSnapshot for item in self.comments):
            raise TypeError("comments must contain exact comment snapshots")
        total = sum(len(item.body.encode("utf-8")) for item in self.comments)
        if total > MAX_TOTAL_COMMENT_BYTES:
            raise ValueError("comment snapshot exceeds total byte bound")


@runtime_checkable
class ExecutionAuthorizationSourceTransport(Protocol):
    def read_authorization_source(
        self, repository: str, issue_number: int
    ) -> ExecutionAuthorizationSourceSnapshot: ...


def _read_authorization_snapshot(
    transport: ExecutionAuthorizationSourceTransport,
    repository: str,
    issue_number: int,
) -> tuple[
    ExecutionAuthorizationSourceSnapshot | None,
    ExecutionAuthorizationSourceReason | None,
]:
    """One bounded owner/source preflight for both versioned read-only contracts.

    Return a reason rather than manufacturing either version's result. Both
    callers retain their own evidence types, selectors and binding checks.
    """
    if not isinstance(transport, ExecutionAuthorizationSourceTransport):
        raise TypeError("transport must satisfy ExecutionAuthorizationSourceTransport")
    try:
        snapshot = transport.read_authorization_source(repository, issue_number)
    except (TypeError, ValueError, RuntimeError, OSError):
        return None, ExecutionAuthorizationSourceReason.SOURCE_UNAVAILABLE
    if type(snapshot) is not ExecutionAuthorizationSourceSnapshot:
        return None, ExecutionAuthorizationSourceReason.SOURCE_UNAVAILABLE
    if (
        snapshot.repository.casefold() != repository.casefold()
        or snapshot.issue_number != issue_number
    ):
        return None, ExecutionAuthorizationSourceReason.SOURCE_AMBIGUOUS
    if snapshot.owner_type != "User":
        return None, ExecutionAuthorizationSourceReason.OWNER_UNSUPPORTED
    if snapshot.owner_account_id is None:
        return None, ExecutionAuthorizationSourceReason.SOURCE_UNAVAILABLE
    if not snapshot.comments_complete:
        return None, ExecutionAuthorizationSourceReason.SOURCE_INCOMPLETE
    comment_ids = [item.comment_id for item in snapshot.comments]
    if len(comment_ids) != len(set(comment_ids)):
        return None, ExecutionAuthorizationSourceReason.SOURCE_AMBIGUOUS
    return snapshot, None


@dataclass(frozen=True, slots=True, kw_only=True)
class _ParsedAuthorizationRecord:
    issue_number: int
    authorizer_id: str
    authorized_candidate_packet_id: str
    authorized_invocation_id: str
    authorized_operation: str
    evidence: ExecutionAuthorizationEvidence
    source_comment_id: int
    source_created_at: str


def _is_unedited_owner_authorization(
    comment: ExecutionAuthorizationCommentSnapshot,
    snapshot: ExecutionAuthorizationSourceSnapshot,
) -> bool:
    """Require immutable numeric owner identity, not a matching login alone."""
    return (
        comment.author_account_id == snapshot.owner_account_id
        and comment.updated_at is not None
        and comment.updated_at == comment.created_at
    )


def _validate_read_result_header(
    status: ExecutionAuthorizationSourceStatus,
    reason_codes: tuple[ExecutionAuthorizationSourceReason, ...],
) -> None:
    """Shared wire-shape invariant; the two evidence types stay domain-specific."""
    if type(status) is not ExecutionAuthorizationSourceStatus:
        raise TypeError("status must be exact ExecutionAuthorizationSourceStatus")
    if type(reason_codes) is not tuple or not reason_codes:
        raise ValueError("reason_codes must be a non-empty exact tuple")
    if any(type(item) is not ExecutionAuthorizationSourceReason for item in reason_codes):
        raise TypeError("reason_codes contain unsupported values")
    expected = tuple(sorted(set(reason_codes), key=lambda item: item.value))
    if reason_codes != expected:
        raise ValueError("reason_codes must be sorted and unique")


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionAuthorizationReadResult:
    status: ExecutionAuthorizationSourceStatus
    reason_codes: tuple[ExecutionAuthorizationSourceReason, ...]
    evidence: ExecutionAuthorizationEvidence | None
    authorizer_id: str | None
    authorized_candidate_packet_id: str | None
    authorized_invocation_id: str | None
    authorized_operation: str | None
    source_comment_id: int | None
    current_authorization_id: str | None
    expected_authorization_id: str | None
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        _validate_read_result_header(self.status, self.reason_codes)
        if self.evidence is not None and type(self.evidence) is not ExecutionAuthorizationEvidence:
            raise TypeError("evidence must be exact ExecutionAuthorizationEvidence or None")
        if self.status is ExecutionAuthorizationSourceStatus.CURRENT and (
            self.reason_codes != (ExecutionAuthorizationSourceReason.CURRENT,)
            or self.evidence is None
            or not self.evidence.execution_authorized
        ):
            raise ValueError("current result requires current authorized evidence")


def _validated_semantic_values(**values: object) -> dict[str, object]:
    expected = set(_RECORD_KEYS) - {"authorization_id", "schema_version"}
    if set(values) != expected:
        raise ValueError(
            "authorization semantic fields are incomplete or contain unknown fields"
        )
    issue_number = _positive_int(values["issue_number"], "issue_number")
    authorizer_id = _identifier(values["authorizer_id"], "authorizer_id")
    candidate = _identifier(
        values["authorized_candidate_packet_id"], "authorized_candidate_packet_id"
    )
    invocation = _identifier(
        values["authorized_invocation_id"], "authorized_invocation_id"
    )
    operation = _identifier(values["authorized_operation"], "authorized_operation")
    request = _identifier(values["request_fingerprint"], "request_fingerprint")
    plan = _identifier(values["command_plan_id"], "command_plan_id")
    repository = _repository(values["repository"])
    sha = _text(values["expected_sha"], "expected_sha")
    if not _SHA40_RE.fullmatch(sha):
        raise ValueError("expected_sha is malformed")
    authorized_at = _text(values["authorized_at"], "authorized_at")
    expires_at = _text(values["expires_at"], "expires_at")
    if _timestamp(authorized_at, "authorized_at") >= _timestamp(expires_at, "expires_at"):
        raise ValueError("authorization window is empty")
    execution_authorized = values["execution_authorized"]
    if type(execution_authorized) is not bool:
        raise TypeError("execution_authorized must be an exact boolean")
    return {
        "schema_version": EXECUTION_AUTHORIZATION_SOURCE_SCHEMA_VERSION,
        "issue_number": issue_number,
        "authorizer_id": authorizer_id,
        "authorized_candidate_packet_id": candidate,
        "authorized_invocation_id": invocation,
        "authorized_operation": operation,
        "request_fingerprint": request,
        "command_plan_id": plan,
        "repository": repository,
        "expected_sha": sha,
        "authorized_at": authorized_at,
        "expires_at": expires_at,
        "execution_authorized": execution_authorized,
    }


def execution_authorization_id(**values: object) -> str:
    payload = _validated_semantic_values(**values)
    digest = hashlib.sha256(
        b"agent-os-execution-authorization:v1\0"
        + _canonical_json(payload).encode("utf-8")
    ).hexdigest()
    return f"execution-authorization:{digest}"


def serialize_execution_authorization_comment(**values: object) -> str:
    payload = _validated_semantic_values(**values)
    semantic = {key: value for key, value in payload.items() if key != "schema_version"}
    full = {**payload, "authorization_id": execution_authorization_id(**semantic)}
    return EXECUTION_AUTHORIZATION_COMMENT_MARKER + "\n" + _canonical_json(full)


def _parse_trusted_authorization_payload(
    comment: ExecutionAuthorizationCommentSnapshot,
    marker: str,
    keys: frozenset[str],
    version: str,
    validator: Callable[..., dict[str, object]],
    calculate_id: Callable[..., str],
    label: str,
) -> tuple[dict[str, object], str] | None:
    """Version-specific record validation via one unchanged canonical envelope."""
    prefix = marker + "\n"
    if not comment.body.startswith(prefix):
        return None
    if comment.body.count("\n") != 1:
        raise ValueError(f"trusted {label} marker must contain exactly two lines")
    serialized = comment.body[len(prefix):]
    payload = json.loads(serialized)
    if type(payload) is not dict or set(payload) != keys:
        raise ValueError(f"trusted {label} payload fields are invalid")
    if _canonical_json(payload) != serialized:
        raise ValueError(f"trusted {label} payload is not canonical compact JSON")
    if payload["schema_version"] != version:
        raise ValueError(f"unsupported {label} source schema")
    semantic = {key: val for key, val in payload.items()
                if key not in {"authorization_id", "schema_version"}}
    validated = validator(**semantic)
    expected_id = calculate_id(**{
        key: val for key, val in validated.items() if key != "schema_version"
    })
    supplied_id = payload["authorization_id"]
    if (type(supplied_id) is not str or
        not _AUTHORIZATION_ID_RE.fullmatch(supplied_id) or
        supplied_id != expected_id):
        raise ValueError(f"authorization_id does not match {label} content")
    return validated, expected_id


def _parse_trusted_comment(
    comment: ExecutionAuthorizationCommentSnapshot,
) -> _ParsedAuthorizationRecord | None:
    parsed = _parse_trusted_authorization_payload(
        comment, EXECUTION_AUTHORIZATION_COMMENT_MARKER, _RECORD_KEYS,
        EXECUTION_AUTHORIZATION_SOURCE_SCHEMA_VERSION,
        _validated_semantic_values, execution_authorization_id, "authorization",
    )
    if parsed is None:
        return None
    validated, expected_id = parsed
    evidence = ExecutionAuthorizationEvidence(
        authorization_id=expected_id,
        request_fingerprint=validated["request_fingerprint"],
        command_plan_id=validated["command_plan_id"],
        repository=validated["repository"],
        expected_sha=validated["expected_sha"],
        authorized_at=validated["authorized_at"],
        expires_at=validated["expires_at"],
        execution_authorized=validated["execution_authorized"],
    )
    return _ParsedAuthorizationRecord(
        issue_number=validated["issue_number"],
        authorizer_id=validated["authorizer_id"],
        authorized_candidate_packet_id=validated["authorized_candidate_packet_id"],
        authorized_invocation_id=validated["authorized_invocation_id"],
        authorized_operation=validated["authorized_operation"],
        evidence=evidence,
        source_comment_id=comment.comment_id,
        source_created_at=comment.created_at,
    )


def _result(
    status: ExecutionAuthorizationSourceStatus,
    reasons: tuple[ExecutionAuthorizationSourceReason, ...],
    *,
    record: _ParsedAuthorizationRecord | None = None,
    expected_authorization_id: str | None = None,
) -> ExecutionAuthorizationReadResult:
    return ExecutionAuthorizationReadResult(
        status=status,
        reason_codes=tuple(sorted(set(reasons), key=lambda item: item.value)),
        evidence=None if record is None else record.evidence,
        authorizer_id=None if record is None else record.authorizer_id,
        authorized_candidate_packet_id=(
            None if record is None else record.authorized_candidate_packet_id
        ),
        authorized_invocation_id=(
            None if record is None else record.authorized_invocation_id
        ),
        authorized_operation=None if record is None else record.authorized_operation,
        source_comment_id=None if record is None else record.source_comment_id,
        current_authorization_id=(
            None if record is None else record.evidence.authorization_id
        ),
        expected_authorization_id=expected_authorization_id,
    )


def _decide_authorization_status(
    *,
    execution_authorized: bool,
    authorized_at: str,
    expires_at: str,
    evaluated: datetime,
    binding_matches: Callable[[], bool],
    authorization_id: str,
    expected_authorization_id: str | None,
) -> tuple[ExecutionAuthorizationSourceStatus, ExecutionAuthorizationSourceReason]:
    """Preserve common revocation, time-window, binding and supersession order."""
    if not execution_authorized:
        return ExecutionAuthorizationSourceStatus.BLOCKED, ExecutionAuthorizationSourceReason.AUTHORIZATION_REVOKED
    start = _timestamp(authorized_at, "authorized_at")
    expires = _timestamp(expires_at, "expires_at")
    if evaluated < start:
        return ExecutionAuthorizationSourceStatus.STALE, ExecutionAuthorizationSourceReason.AUTHORIZATION_NOT_YET_ACTIVE
    if evaluated >= expires:
        return ExecutionAuthorizationSourceStatus.STALE, ExecutionAuthorizationSourceReason.AUTHORIZATION_EXPIRED
    if not binding_matches():
        return ExecutionAuthorizationSourceStatus.STALE, ExecutionAuthorizationSourceReason.BINDING_MISMATCH
    if expected_authorization_id is not None and authorization_id != expected_authorization_id:
        return ExecutionAuthorizationSourceStatus.STALE, ExecutionAuthorizationSourceReason.AUTHORIZATION_SUPERSEDED
    return ExecutionAuthorizationSourceStatus.CURRENT, ExecutionAuthorizationSourceReason.CURRENT


def reacquire_execution_authorization(
    *,
    transport: ExecutionAuthorizationSourceTransport,
    repository: str,
    issue_number: int,
    expected_candidate_packet_id: str,
    expected_invocation_id: str,
    expected_operation: str,
    expected_request_fingerprint: str,
    expected_command_plan_id: str,
    expected_sha: str,
    evaluated_at: str,
    expected_authorization_id: str | None = None,
) -> ExecutionAuthorizationReadResult:
    repository = _repository(repository)
    issue_number = _positive_int(issue_number, "issue_number")
    for value, name in (
        (expected_candidate_packet_id, "expected_candidate_packet_id"),
        (expected_invocation_id, "expected_invocation_id"),
        (expected_operation, "expected_operation"),
        (expected_request_fingerprint, "expected_request_fingerprint"),
        (expected_command_plan_id, "expected_command_plan_id"),
    ):
        _identifier(value, name)
    expected_sha = _text(expected_sha, "expected_sha")
    if not _SHA40_RE.fullmatch(expected_sha):
        raise ValueError("expected_sha is malformed")
    evaluated = _timestamp(evaluated_at, "evaluated_at")
    if expected_authorization_id is not None and (
        type(expected_authorization_id) is not str
        or not _AUTHORIZATION_ID_RE.fullmatch(expected_authorization_id)
    ):
        raise ValueError("expected_authorization_id is malformed")
    snapshot, source_problem = _read_authorization_snapshot(
        transport, repository, issue_number
    )
    if source_problem is not None or snapshot is None:
        return _result(
            ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
            (source_problem or ExecutionAuthorizationSourceReason.SOURCE_UNAVAILABLE,),
            expected_authorization_id=expected_authorization_id,
        )

    records: list[_ParsedAuthorizationRecord] = []
    for comment in sorted(snapshot.comments, key=lambda item: (item.created_at, item.comment_id)):
        if comment.author_login.casefold() != snapshot.owner_login.casefold():
            continue
        if not comment.body.startswith(EXECUTION_AUTHORIZATION_COMMENT_MARKER + "\n"):
            continue
        if not _is_unedited_owner_authorization(comment, snapshot):
            return _result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        try:
            record = _parse_trusted_comment(comment)
        except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
            return _result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        if record is None:
            continue
        if record.authorizer_id.casefold() != snapshot.owner_login.casefold():
            return _result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        if record.authorized_invocation_id == expected_invocation_id:
            records.append(record)

    if not records:
        return _result(
            ExecutionAuthorizationSourceStatus.BLOCKED,
            (ExecutionAuthorizationSourceReason.AUTHORIZATION_MISSING,),
            expected_authorization_id=expected_authorization_id,
        )
    current = records[-1]
    status, reason = _decide_authorization_status(
        execution_authorized=current.evidence.execution_authorized,
        authorized_at=current.evidence.authorized_at,
        expires_at=current.evidence.expires_at,
        evaluated=evaluated,
        binding_matches=lambda: all(
            (
                current.evidence.repository.casefold() == repository.casefold(),
                current.issue_number == issue_number,
                current.authorized_candidate_packet_id == expected_candidate_packet_id,
                current.authorized_invocation_id == expected_invocation_id,
                current.authorized_operation == expected_operation,
                current.evidence.request_fingerprint == expected_request_fingerprint,
                current.evidence.command_plan_id == expected_command_plan_id,
                current.evidence.expected_sha == expected_sha,
                current.authorizer_id.casefold() == snapshot.owner_login.casefold(),
            )
        ),
        authorization_id=current.evidence.authorization_id,
        expected_authorization_id=expected_authorization_id,
    )
    return _result(
        status, (reason,), record=current, expected_authorization_id=expected_authorization_id
    )


# Additive live-operation successor for #1986. Historical v1 remains untouched.
LIVE_OPERATION_EXECUTION_AUTHORIZATION_SCHEMA_VERSION = "2.0"
LIVE_OPERATION_EXECUTION_AUTHORIZATION_COMMENT_MARKER = (
    "agent-os-execution-authorization/v2"
)
INSTRUCTIONAL_MATERIALS_LIVE_OPERATION = "instructional-materials-live-operation"
_LIVE_RECORD_KEYS = frozenset(
    {
        "schema_version",
        "issue_number",
        "authorizer_id",
        "repository",
        "authorized_subject_id",
        "authorized_approval_id",
        "authorized_approval_revision",
        "authorized_projection_id",
        "authorized_run_id",
        "authorized_task_id",
        "authorized_attempt_number",
        "authorized_operation",
        "authorized_at",
        "expires_at",
        "execution_authorized",
        "authorization_id",
    }
)


def _nonnegative_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise TypeError(f"{name} must be a non-negative exact integer")
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveOperationExecutionAuthorizationEvidence:
    authorization_id: str
    issue_number: int
    authorizer_id: str
    repository: str
    authorized_subject_id: str
    authorized_approval_id: str
    authorized_approval_revision: str
    authorized_projection_id: str
    authorized_run_id: str
    authorized_task_id: str
    authorized_attempt_number: int
    authorized_operation: str
    authorized_at: str
    expires_at: str
    execution_authorized: bool
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        semantic = {
            "issue_number": self.issue_number,
            "authorizer_id": self.authorizer_id,
            "repository": self.repository,
            "authorized_subject_id": self.authorized_subject_id,
            "authorized_approval_id": self.authorized_approval_id,
            "authorized_approval_revision": self.authorized_approval_revision,
            "authorized_projection_id": self.authorized_projection_id,
            "authorized_run_id": self.authorized_run_id,
            "authorized_task_id": self.authorized_task_id,
            "authorized_attempt_number": self.authorized_attempt_number,
            "authorized_operation": self.authorized_operation,
            "authorized_at": self.authorized_at,
            "expires_at": self.expires_at,
            "execution_authorized": self.execution_authorized,
        }
        expected_id = live_operation_execution_authorization_id(**semantic)
        if (
            type(self.authorization_id) is not str
            or not _AUTHORIZATION_ID_RE.fullmatch(self.authorization_id)
            or self.authorization_id != expected_id
        ):
            raise ValueError("authorization_id does not match live authorization content")


@dataclass(frozen=True, slots=True, kw_only=True)
class _ParsedLiveAuthorizationRecord:
    evidence: LiveOperationExecutionAuthorizationEvidence
    source_comment_id: int
    source_created_at: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveOperationExecutionAuthorizationReadResult:
    status: ExecutionAuthorizationSourceStatus
    reason_codes: tuple[ExecutionAuthorizationSourceReason, ...]
    evidence: LiveOperationExecutionAuthorizationEvidence | None
    source_comment_id: int | None
    current_authorization_id: str | None
    expected_authorization_id: str | None
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        _validate_read_result_header(self.status, self.reason_codes)
        if self.evidence is not None and type(self.evidence) is not LiveOperationExecutionAuthorizationEvidence:
            raise TypeError("evidence must be exact live-operation authorization evidence or None")
        if self.status is ExecutionAuthorizationSourceStatus.CURRENT and (
            self.reason_codes != (ExecutionAuthorizationSourceReason.CURRENT,)
            or self.evidence is None
            or not self.evidence.execution_authorized
        ):
            raise ValueError("current result requires current authorized evidence")


def _validated_live_semantic_values(**values: object) -> dict[str, object]:
    expected = set(_LIVE_RECORD_KEYS) - {"authorization_id", "schema_version"}
    if set(values) != expected:
        raise ValueError(
            "live authorization semantic fields are incomplete or contain unknown fields"
        )
    issue_number = _positive_int(values["issue_number"], "issue_number")
    authorizer_id = _identifier(values["authorizer_id"], "authorizer_id")
    repository = _repository(values["repository"])
    subject_id = _identifier(values["authorized_subject_id"], "authorized_subject_id")
    approval_id = _identifier(values["authorized_approval_id"], "authorized_approval_id")
    approval_revision = _identifier(
        values["authorized_approval_revision"], "authorized_approval_revision"
    )
    projection_id = _identifier(
        values["authorized_projection_id"], "authorized_projection_id"
    )
    run_id = _identifier(values["authorized_run_id"], "authorized_run_id")
    task_id = _identifier(values["authorized_task_id"], "authorized_task_id")
    attempt_number = _nonnegative_int(
        values["authorized_attempt_number"], "authorized_attempt_number"
    )
    operation = _identifier(values["authorized_operation"], "authorized_operation")
    if operation != INSTRUCTIONAL_MATERIALS_LIVE_OPERATION:
        raise ValueError("unsupported live authorization operation")
    authorized_at = _text(values["authorized_at"], "authorized_at")
    expires_at = _text(values["expires_at"], "expires_at")
    if _timestamp(authorized_at, "authorized_at") >= _timestamp(expires_at, "expires_at"):
        raise ValueError("authorization window is empty")
    execution_authorized = values["execution_authorized"]
    if type(execution_authorized) is not bool:
        raise TypeError("execution_authorized must be an exact boolean")
    return {
        "schema_version": LIVE_OPERATION_EXECUTION_AUTHORIZATION_SCHEMA_VERSION,
        "issue_number": issue_number,
        "authorizer_id": authorizer_id,
        "repository": repository,
        "authorized_subject_id": subject_id,
        "authorized_approval_id": approval_id,
        "authorized_approval_revision": approval_revision,
        "authorized_projection_id": projection_id,
        "authorized_run_id": run_id,
        "authorized_task_id": task_id,
        "authorized_attempt_number": attempt_number,
        "authorized_operation": operation,
        "authorized_at": authorized_at,
        "expires_at": expires_at,
        "execution_authorized": execution_authorized,
    }


def live_operation_execution_authorization_id(**values: object) -> str:
    payload = _validated_live_semantic_values(**values)
    digest = hashlib.sha256(
        b"agent-os-execution-authorization:v2\0"
        + _canonical_json(payload).encode("utf-8")
    ).hexdigest()
    return f"execution-authorization:{digest}"


def serialize_live_operation_execution_authorization_comment(**values: object) -> str:
    payload = _validated_live_semantic_values(**values)
    semantic = {key: value for key, value in payload.items() if key != "schema_version"}
    full = {
        **payload,
        "authorization_id": live_operation_execution_authorization_id(**semantic),
    }
    return LIVE_OPERATION_EXECUTION_AUTHORIZATION_COMMENT_MARKER + "\n" + _canonical_json(full)


def _parse_trusted_live_comment(
    comment: ExecutionAuthorizationCommentSnapshot,
) -> _ParsedLiveAuthorizationRecord | None:
    parsed = _parse_trusted_authorization_payload(
        comment, LIVE_OPERATION_EXECUTION_AUTHORIZATION_COMMENT_MARKER, _LIVE_RECORD_KEYS,
        LIVE_OPERATION_EXECUTION_AUTHORIZATION_SCHEMA_VERSION,
        _validated_live_semantic_values, live_operation_execution_authorization_id,
        "live authorization",
    )
    if parsed is None:
        return None
    validated, expected_id = parsed
    evidence = LiveOperationExecutionAuthorizationEvidence(
        authorization_id=expected_id,
        issue_number=validated["issue_number"],
        authorizer_id=validated["authorizer_id"],
        repository=validated["repository"],
        authorized_subject_id=validated["authorized_subject_id"],
        authorized_approval_id=validated["authorized_approval_id"],
        authorized_approval_revision=validated["authorized_approval_revision"],
        authorized_projection_id=validated["authorized_projection_id"],
        authorized_run_id=validated["authorized_run_id"],
        authorized_task_id=validated["authorized_task_id"],
        authorized_attempt_number=validated["authorized_attempt_number"],
        authorized_operation=validated["authorized_operation"],
        authorized_at=validated["authorized_at"],
        expires_at=validated["expires_at"],
        execution_authorized=validated["execution_authorized"],
    )
    return _ParsedLiveAuthorizationRecord(
        evidence=evidence,
        source_comment_id=comment.comment_id,
        source_created_at=comment.created_at,
    )


def _live_result(
    status: ExecutionAuthorizationSourceStatus,
    reasons: tuple[ExecutionAuthorizationSourceReason, ...],
    *,
    record: _ParsedLiveAuthorizationRecord | None = None,
    expected_authorization_id: str | None = None,
) -> LiveOperationExecutionAuthorizationReadResult:
    return LiveOperationExecutionAuthorizationReadResult(
        status=status,
        reason_codes=tuple(sorted(set(reasons), key=lambda item: item.value)),
        evidence=None if record is None else record.evidence,
        source_comment_id=None if record is None else record.source_comment_id,
        current_authorization_id=(
            None if record is None else record.evidence.authorization_id
        ),
        expected_authorization_id=expected_authorization_id,
    )


def reacquire_live_operation_execution_authorization(
    *,
    transport: ExecutionAuthorizationSourceTransport,
    repository: str,
    issue_number: int,
    expected_subject_id: str,
    expected_approval_id: str,
    expected_approval_revision: str,
    expected_projection_id: str,
    expected_run_id: str,
    expected_task_id: str,
    expected_attempt_number: int,
    expected_operation: str,
    evaluated_at: str,
    expected_authorization_id: str | None = None,
) -> LiveOperationExecutionAuthorizationReadResult:
    repository = _repository(repository)
    issue_number = _positive_int(issue_number, "issue_number")
    for value, name in (
        (expected_subject_id, "expected_subject_id"),
        (expected_approval_id, "expected_approval_id"),
        (expected_approval_revision, "expected_approval_revision"),
        (expected_projection_id, "expected_projection_id"),
        (expected_run_id, "expected_run_id"),
        (expected_task_id, "expected_task_id"),
        (expected_operation, "expected_operation"),
    ):
        _identifier(value, name)
    expected_attempt_number = _nonnegative_int(
        expected_attempt_number, "expected_attempt_number"
    )
    if expected_operation != INSTRUCTIONAL_MATERIALS_LIVE_OPERATION:
        raise ValueError("unsupported live authorization operation")
    evaluated = _timestamp(evaluated_at, "evaluated_at")
    if expected_authorization_id is not None and (
        type(expected_authorization_id) is not str
        or not _AUTHORIZATION_ID_RE.fullmatch(expected_authorization_id)
    ):
        raise ValueError("expected_authorization_id is malformed")
    snapshot, source_problem = _read_authorization_snapshot(
        transport, repository, issue_number
    )
    if source_problem is not None or snapshot is None:
        return _live_result(
            ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
            (source_problem or ExecutionAuthorizationSourceReason.SOURCE_UNAVAILABLE,),
            expected_authorization_id=expected_authorization_id,
        )

    records: list[_ParsedLiveAuthorizationRecord] = []
    for comment in sorted(snapshot.comments, key=lambda item: (item.created_at, item.comment_id)):
        if comment.author_login.casefold() != snapshot.owner_login.casefold():
            continue
        if not comment.body.startswith(LIVE_OPERATION_EXECUTION_AUTHORIZATION_COMMENT_MARKER + "\n"):
            continue
        if not _is_unedited_owner_authorization(comment, snapshot):
            return _live_result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        try:
            record = _parse_trusted_live_comment(comment)
        except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
            return _live_result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        if record is None:
            continue
        evidence = record.evidence
        if evidence.authorizer_id.casefold() != snapshot.owner_login.casefold():
            return _live_result(
                ExecutionAuthorizationSourceStatus.NEEDS_DECISION,
                (ExecutionAuthorizationSourceReason.TRUSTED_RECORD_MALFORMED,),
                expected_authorization_id=expected_authorization_id,
            )
        if (
            evidence.repository.casefold() == repository.casefold()
            and evidence.issue_number == issue_number
            and evidence.authorized_run_id == expected_run_id
            and evidence.authorized_task_id == expected_task_id
            and evidence.authorized_attempt_number == expected_attempt_number
            and evidence.authorized_operation == expected_operation
        ):
            records.append(record)

    if not records:
        return _live_result(
            ExecutionAuthorizationSourceStatus.BLOCKED,
            (ExecutionAuthorizationSourceReason.AUTHORIZATION_MISSING,),
            expected_authorization_id=expected_authorization_id,
        )
    current = records[-1]
    evidence = current.evidence
    status, reason = _decide_authorization_status(
        execution_authorized=evidence.execution_authorized,
        authorized_at=evidence.authorized_at,
        expires_at=evidence.expires_at,
        evaluated=evaluated,
        binding_matches=lambda: all(
            (
                evidence.authorized_subject_id == expected_subject_id,
                evidence.authorized_approval_id == expected_approval_id,
                evidence.authorized_approval_revision == expected_approval_revision,
                evidence.authorized_projection_id == expected_projection_id,
                evidence.authorizer_id.casefold() == snapshot.owner_login.casefold(),
            )
        ),
        authorization_id=evidence.authorization_id,
        expected_authorization_id=expected_authorization_id,
    )
    return _live_result(
        status, (reason,), record=current, expected_authorization_id=expected_authorization_id
    )

