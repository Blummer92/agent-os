"""Thin Claude Code adapter for the provider-neutral coding-worker contract (#2319).

This module composes the canonical #2318 ``CodingWorkerRequest`` / ``CodingWorkerResult``
with the already-governed #722 Claude Code CLI adapter. It does not launch Claude Code,
inspect credentials, select a runtime, authorize execution, run validation, retry work,
or mutate GitHub. Provider execution remains an external runtime concern.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, fields as dataclass_fields, replace
from typing import Mapping

from workflow_scheduler.execution.claude_code_executor_adapter import (
    ClaudeCodeAdapterError,
    ClaudeCodeInvocation,
    ClaudeCodeTerminalStatus,
    ClaudeLessonLaunch,
    build_claude_code_invocation,
    normalize_claude_code_result,
)

from .ckr6_refused import Ckr6Refused
from .coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION,
    CodingWorkerOperation,
    CodingWorkerRequest,
    CodingWorkerResult,
    CodingWorkerStatus,
)

CLAUDE_CODING_WORKER_ADAPTER_SCHEMA_VERSION = "1.0"
_PROVIDER_NAME = "claude-code"
_UNSUPPORTED_OPERATIONS = {CodingWorkerOperation.TEST}

# The required result field set is derived from the contract dataclass itself so
# the provider-facing contract below cannot silently drift from what
# ``CodingWorkerResult.from_dict`` accepts. Every field must carry exactly one
# type description and exactly one JSON type category; a contract change that
# adds/removes a field without updating this adapter fails at import time
# (and in the parity test) instead of refusing real coder output at runtime.
_RESULT_FIELD_NAMES: tuple[str, ...] = tuple(
    item.name for item in dataclass_fields(CodingWorkerResult)
)
_RESULT_FIELD_SET = frozenset(_RESULT_FIELD_NAMES)

_RESULT_STRING_FIELDS = frozenset(
    {
        "schema_version",
        "request_id",
        "task_id",
        "repository",
        "base_sha",
        "workspace_identity",
        "status",
        "summary",
        "result_id",
    }
)
_RESULT_LIST_FIELDS = frozenset(
    {
        "files_inspected",
        "files_changed",
        "commands_run",
        "tests_run",
        "test_result_ids",
        "diagnostic_ids",
        "assumption_ids",
        "unresolved_question_ids",
        "scope_violation_paths",
    }
)
_RESULT_NULLABLE_STRING_FIELDS = frozenset(
    {"blocked_reason_or_none", "patch_identity_or_none", "result_sha_or_none"}
)
_RESULT_BOOLEAN_FIELDS = frozenset(
    {
        "execution_authorized",
        "validation_authorized",
        "ready_for_review_authorized",
        "merge_authorized",
        "closure_authorized",
        "external_writes_authorized",
    }
)

_STATUS_VALUES = "|".join(status.value for status in CodingWorkerStatus)
_COPY_EXACTLY = "string, copy exactly"
_ID_LIST_TYPE = "array of identifier strings, [] if none"
_AUTHORITY_TYPE = "boolean, exactly false"

# Type strings stay terse: this fixed contract accompanies every launch, so its
# bytes are taken from the packet and the advisory lessons.
_RESULT_FIELD_TYPES: dict[str, str] = {
    "schema_version": f'string, exactly "{CODING_WORKER_SCHEMA_VERSION}"',
    "request_id": _COPY_EXACTLY,
    "task_id": _COPY_EXACTLY,
    "repository": _COPY_EXACTLY,
    "base_sha": _COPY_EXACTLY,
    "workspace_identity": _COPY_EXACTLY,
    "status": f"string, one of {_STATUS_VALUES}",
    "summary": "non-empty string",
    "files_inspected": "array of relative path strings",
    "files_changed": "array of relative path strings",
    "commands_run": "array of strings, must be []",
    "tests_run": "array of strings, must be []",
    "test_result_ids": _ID_LIST_TYPE,
    "diagnostic_ids": _ID_LIST_TYPE,
    "assumption_ids": _ID_LIST_TYPE,
    "unresolved_question_ids": _ID_LIST_TYPE,
    "scope_violation_paths": "array of path strings; [] unless status=scope-violation",
    "blocked_reason_or_none": "identifier slug or null; required iff blocked/needs-decision",
    "patch_identity_or_none": "identifier string or null",
    "result_sha_or_none": "40-hex string or null; null if no commit",
    "result_id": 'string, exactly "" (server-computed, do not invent)',
    "execution_authorized": _AUTHORITY_TYPE,
    "validation_authorized": _AUTHORITY_TYPE,
    "ready_for_review_authorized": _AUTHORITY_TYPE,
    "merge_authorized": _AUTHORITY_TYPE,
    "closure_authorized": _AUTHORITY_TYPE,
    "external_writes_authorized": _AUTHORITY_TYPE,
}


def _validate_result_field_spec() -> None:
    categories = (
        _RESULT_STRING_FIELDS,
        _RESULT_LIST_FIELDS,
        _RESULT_NULLABLE_STRING_FIELDS,
        _RESULT_BOOLEAN_FIELDS,
    )
    categorized = frozenset().union(*categories)
    if (
        categorized != _RESULT_FIELD_SET
        or sum(len(category) for category in categories) != len(_RESULT_FIELD_SET)
        or set(_RESULT_FIELD_TYPES) != _RESULT_FIELD_SET
    ):
        raise RuntimeError(
            "coding-worker result field descriptions drifted from CodingWorkerResult: "
            f"missing descriptions={sorted(_RESULT_FIELD_SET - set(_RESULT_FIELD_TYPES))}, "
            f"unknown descriptions={sorted(set(_RESULT_FIELD_TYPES) - _RESULT_FIELD_SET)}, "
            f"uncategorized={sorted(_RESULT_FIELD_SET - categorized)}, "
            f"unknown categories={sorted(categorized - _RESULT_FIELD_SET)}"
        )


_validate_result_field_spec()


class ClaudeCodingWorkerAdapterError(Ckr6Refused):
    """Raised when request/provider evidence cannot be translated safely."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaudeCodingWorkerInvocation:
    """Binding between one canonical worker request and one native Claude invocation."""

    schema_version: str
    request_id: str
    provider: str
    native_invocation: ClaudeCodeInvocation


def _diagnostic_id(invocation_id: str, terminal_status: ClaudeCodeTerminalStatus) -> str:
    # str.encode() defaults to strict UTF-8; no encoding literal, so the
    # equivalent "utf-8" -> "UTF-8" case mutation is not generated.
    material = f"{invocation_id}\0{terminal_status.value}".encode()
    return f"claude-code-diagnostic:{hashlib.sha256(material).hexdigest()}"


def _provider_response_contract(*, repair: bool = False) -> dict[str, object]:
    # One canonical field set for both routes. The REPAIR mode keeps all 27
    # exact keys and type constraints but removes repeated prose.
    if repair:
        fields = {}
        for name in _RESULT_FIELD_NAMES:
            if name in _RESULT_BOOLEAN_FIELDS:
                kind = "false"
            elif name in _RESULT_NULLABLE_STRING_FIELDS:
                kind = "string|null"
            elif name in {"commands_run", "tests_run"}:
                kind = "[]"
            elif name in _RESULT_LIST_FIELDS:
                kind = "string[]; [] if none"
            elif name in {"request_id", "task_id", "repository", "base_sha",
                          "workspace_identity"}:
                kind = "string; copy exactly from coding_worker_request"
            elif name in {"schema_version", "status", "result_id"}:
                kind = _RESULT_FIELD_TYPES[name]
            else:
                kind = "string"
            fields[name] = kind
        return {
            "output_rule": (
                "Exactly one bare JSON object; no prose, fences, extra or missing keys. "
                "Copy bound IDs from coding_worker_request."
            ),
            "required_field_count": len(_RESULT_FIELD_NAMES),
            "required_fields": fields,
            "scope_rule": (
                "Use only allowed_paths, never forbidden_paths. "
                "Outside scope: status=scope-violation; list paths."
            ),
        }
    # Normal implementation retains the full existing instructional contract.
    return {
        "output_rule": (
            "Final message: exactly one bare JSON object and nothing else - no prose, "
            "no markdown code fence, no commentary, no missing fields, no extra keys. "
            "Copy bound identity fields exactly from coding_worker_request."
        ),
        "required_field_count": len(_RESULT_FIELD_NAMES),
        "required_fields": {
            name: _RESULT_FIELD_TYPES[name] for name in _RESULT_FIELD_NAMES
        },
        "scope_rule": (
            "files_inspected/files_changed inside allowed_paths and outside "
            "forbidden_paths, else status=scope-violation with the paths listed"
        ),
    }


def _provider_payload(
    request: CodingWorkerRequest,
    implementation_packet: Mapping[str, object],
    advisory_context: str | None = None,
) -> dict[str, object]:
    if type(request) is not CodingWorkerRequest:
        raise ClaudeCodingWorkerAdapterError("request must be an exact CodingWorkerRequest")
    if request.operation in _UNSUPPORTED_OPERATIONS:
        raise ClaudeCodingWorkerAdapterError(
            "Claude Code adapter cannot satisfy the test operation because #722 disables Bash; "
            "capability routing must select another surface"
        )
    if not isinstance(implementation_packet, Mapping) or not implementation_packet:
        raise ClaudeCodingWorkerAdapterError("implementation_packet must be a non-empty mapping")

    if advisory_context is not None and (type(advisory_context) is not str or not advisory_context.strip()):
        raise ClaudeCodingWorkerAdapterError("advisory_context must be a non-empty string when supplied")

    payload: dict[str, object] = {
        "implementation_packet": dict(implementation_packet),
        "coding_worker_request": request.to_dict(),
        "provider_response_contract": _provider_response_contract(
            repair=request.operation is CodingWorkerOperation.REPAIR),
    }
    if advisory_context is not None:
        # Untrusted advisory lessons ride in the single launch prompt, so the recorded launch context digest covers them.
        payload["advisory_context"] = advisory_context
    return payload


def build_claude_coding_worker_invocation(
    *,
    request: CodingWorkerRequest,
    implementation_packet: Mapping[str, object],
    packet_source_fingerprint: str,
    source_identity_fingerprint: str,
    executable_path: str,
    observed_version: str,
    authenticated: bool,
    working_directory: str,
    max_turns: int = 16,
    advisory_context: str | None = None,
    lesson: ClaudeLessonLaunch | None = None,
) -> ClaudeCodingWorkerInvocation:
    """Translate one canonical coding-worker request to the existing Claude CLI adapter."""

    payload = _provider_payload(request, implementation_packet, advisory_context)
    try:
        native = build_claude_code_invocation(
            implementation_packet=payload,
            packet_source_fingerprint=packet_source_fingerprint,
            source_identity_fingerprint=source_identity_fingerprint,
            executable_path=executable_path,
            observed_version=observed_version,
            authenticated=authenticated,
            working_directory=working_directory,
            max_turns=max_turns,
            lesson=lesson,
        )
    except ClaudeCodeAdapterError as exc:
        raise ClaudeCodingWorkerAdapterError(str(exc)) from exc

    return ClaudeCodingWorkerInvocation(
        schema_version=CLAUDE_CODING_WORKER_ADAPTER_SCHEMA_VERSION,
        request_id=request.request_id,
        provider=_PROVIDER_NAME,
        native_invocation=native,
    )


def _path_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _scope_violations(request: CodingWorkerRequest, paths: tuple[str, ...]) -> tuple[str, ...]:
    violations: list[str] = []
    for path in paths:
        allowed = any(_path_within(path, root) for root in request.allowed_paths)
        forbidden = any(_path_within(path, root) or _path_within(root, path) for root in request.forbidden_paths)
        if not allowed or forbidden:
            violations.append(path)
    return tuple(dict.fromkeys(violations))


def _failure_result(
    *,
    request: CodingWorkerRequest,
    invocation_id: str,
    terminal_status: ClaudeCodeTerminalStatus,
) -> CodingWorkerResult:
    return CodingWorkerResult(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id,
        task_id=request.task_id,
        repository=request.repository,
        base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=CodingWorkerStatus.EXECUTION_FAILURE,
        summary=f"Claude Code execution did not produce canonical worker evidence: {terminal_status.value}",
        files_inspected=(),
        files_changed=(),
        commands_run=(),
        tests_run=(),
        test_result_ids=(),
        diagnostic_ids=(_diagnostic_id(invocation_id, terminal_status),),
        assumption_ids=(),
        unresolved_question_ids=(),
        scope_violation_paths=(),
        blocked_reason_or_none=None,
        patch_identity_or_none=None,
        result_sha_or_none=None,
    )


def refused_admission_result(
    *, request: CodingWorkerRequest, invocation_id: str, reason: str,
) -> CodingWorkerResult:
    """This one attempt was not admitted and changed nothing. A fresh admission may still be."""
    return replace(
        _failure_result(request=request, invocation_id=invocation_id,
                        terminal_status=ClaudeCodeTerminalStatus.SUCCEEDED),
        status=CodingWorkerStatus.BLOCKED,
        summary="The worker's lesson assessment was not admitted, so it could not edit",
        blocked_reason_or_none="ckr6-lesson-" + reason,
        result_id="",
    )


_FENCED_BLOCK_RE = re.compile(
    r"```([A-Za-z0-9_-]*)[ \t]*(?:\r?\n)?(.*?)```", re.DOTALL
)
_BARE_JSON_RULE = (
    f"emit exactly one bare JSON object with the {len(_RESULT_FIELD_NAMES)} required "
    "CodingWorkerResult fields (no prose, no markdown fence, no extra keys)"
)


def _outside_fence_has_result_object(outside: str) -> bool:
    """True when prose around a fence carries a second result-shaped object."""

    decoder = json.JSONDecoder()
    for index, char in enumerate(outside):
        # Only a "{" can start a result object; try decoding there.
        # (Guard-if form, not continue: removing a continue guard is an
        # equivalent mutant, since a dict can only start at "{".)
        if char == "{":
            try:
                value, _end = decoder.raw_decode(outside[index:])
            except json.JSONDecodeError:
                continue
            if type(value) is dict and {"schema_version", "request_id", "status"} & set(value):
                return True
    return False


def _parse_result_payload(text: str) -> object:
    """Parse bare JSON, tolerating exactly one fenced block as a fallback.

    The contract requires bare JSON only; the fence tolerance exists because
    real coders wrap results in prose plus a ```json fence. Ambiguity (more
    than one fence, a second result object outside the fence, a non-JSON
    fence, an unterminated fence) is refused by name rather than guessed at.
    """

    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass

    fences = list(_FENCED_BLOCK_RE.finditer(text))
    if not fences:
        detail = (
            "unterminated markdown fence in provider result"
            if "```" in text
            else "Claude Code result string is not canonical CodingWorkerResult JSON"
        )
        raise ClaudeCodingWorkerAdapterError(f"{detail}: {_BARE_JSON_RULE}")
    if len(fences) > 1:
        raise ClaudeCodingWorkerAdapterError(
            f"ambiguous provider result: {len(fences)} fenced blocks found; {_BARE_JSON_RULE}"
        )
    fence = fences[0]
    language = fence.group(1).lower()
    if language not in {"", "json"}:
        raise ClaudeCodingWorkerAdapterError(
            f"ambiguous provider result: fenced block language {language!r} is not json; "
            f"{_BARE_JSON_RULE}"
        )
    if _outside_fence_has_result_object(text[: fence.start()] + text[fence.end() :]):
        raise ClaudeCodingWorkerAdapterError(
            "ambiguous provider result: a second result object appears outside the "
            f"fenced block; {_BARE_JSON_RULE}"
        )
    try:
        return json.loads(fence.group(2).strip())
    except json.JSONDecodeError as exc:
        raise ClaudeCodingWorkerAdapterError(
            f"fenced json block is not valid JSON ({exc.msg} at line {exc.lineno} "
            f"column {exc.colno}); {_BARE_JSON_RULE}"
        ) from exc


def _validate_result_payload_shape(payload: object) -> dict[str, object]:
    """Exact-field and JSON-type gate with named refusals, before from_dict."""

    if type(payload) is not dict:
        raise ClaudeCodingWorkerAdapterError(
            "Claude Code result must be a JSON object with the "
            f"{len(_RESULT_FIELD_NAMES)} required CodingWorkerResult fields, "
            f"got {type(payload).__name__}"
        )
    missing = sorted(_RESULT_FIELD_SET - set(payload))
    extra = sorted(set(payload) - _RESULT_FIELD_SET)
    if missing or extra:
        problems = []
        if missing:
            problems.append(f"missing required fields: {', '.join(missing)}")
        if extra:
            problems.append(f"unknown fields: {', '.join(extra)}")
        raise ClaudeCodingWorkerAdapterError(
            "Claude Code result does not satisfy CodingWorkerResult: " + "; ".join(problems)
        )

    type_problems: list[str] = []
    for name in _RESULT_FIELD_NAMES:
        value = payload[name]
        if name in _RESULT_STRING_FIELDS and type(value) is not str:
            type_problems.append(f"{name} must be a string")
        elif name in _RESULT_LIST_FIELDS and (
            type(value) is not list or any(type(item) is not str for item in value)
        ):
            type_problems.append(f"{name} must be an array of strings")
        elif name in _RESULT_NULLABLE_STRING_FIELDS and value is not None and type(value) is not str:
            type_problems.append(f"{name} must be a string or null")
        elif name in _RESULT_BOOLEAN_FIELDS and value is not False:
            type_problems.append(f"{name} must be boolean false")
    if type_problems:
        raise ClaudeCodingWorkerAdapterError(
            "Claude Code result does not satisfy CodingWorkerResult: "
            + "; ".join(type_problems)
        )
    return payload


def _extract_provider_result(stdout: bytes) -> CodingWorkerResult:
    try:
        # bytes.decode() defaults to strict UTF-8; no encoding literal.
        envelope = json.loads(stdout.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClaudeCodingWorkerAdapterError("Claude Code stdout is not valid JSON") from exc
    if type(envelope) is not dict or type(envelope.get("result")) is not str:
        raise ClaudeCodingWorkerAdapterError("Claude Code output is missing the result string")
    payload = _validate_result_payload_shape(_parse_result_payload(envelope["result"]))
    try:
        return CodingWorkerResult.from_dict(payload)
    except (TypeError, ValueError) as exc:
        raise ClaudeCodingWorkerAdapterError(
            f"Claude Code result does not satisfy CodingWorkerResult: {str(exc)[:300]}"
        ) from exc


def normalize_claude_coding_worker_result(
    *,
    request: CodingWorkerRequest,
    invocation_id: str,
    exit_code: int | None,
    stdout: bytes,
    stderr: bytes,
    timed_out: bool,
) -> CodingWorkerResult:
    """Translate native Claude terminal evidence back into canonical worker evidence."""

    if type(request) is not CodingWorkerRequest:
        raise ClaudeCodingWorkerAdapterError("request must be an exact CodingWorkerRequest")

    try:
        native = normalize_claude_code_result(
            invocation_id=invocation_id,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
        )
    except ClaudeCodeAdapterError as exc:
        raise ClaudeCodingWorkerAdapterError(str(exc)) from exc

    if native.terminal_status is not ClaudeCodeTerminalStatus.SUCCEEDED:
        return _failure_result(
            request=request,
            invocation_id=invocation_id,
            terminal_status=native.terminal_status,
        )

    result = _extract_provider_result(stdout)
    bindings = (
        ("request_id", result.request_id, request.request_id),
        ("task_id", result.task_id, request.task_id),
        ("repository", result.repository, request.repository),
        ("base_sha", result.base_sha, request.base_sha),
        ("workspace_identity", result.workspace_identity, request.workspace_identity),
    )
    for name, actual, expected in bindings:
        if actual != expected:
            raise ClaudeCodingWorkerAdapterError(f"provider result {name} does not match request")

    if result.commands_run or result.tests_run:
        raise ClaudeCodingWorkerAdapterError(
            "provider claimed command/test execution although the bounded Claude adapter disables Bash"
        )

    violations = _scope_violations(
        request,
        tuple(dict.fromkeys(result.files_inspected + result.files_changed)),
    )
    if violations:
        return CodingWorkerResult(
            schema_version=CODING_WORKER_SCHEMA_VERSION,
            request_id=request.request_id,
            task_id=request.task_id,
            repository=request.repository,
            base_sha=request.base_sha,
            workspace_identity=request.workspace_identity,
            status=CodingWorkerStatus.SCOPE_VIOLATION,
            summary="Claude Code reported repository paths outside the authorized worker scope",
            files_inspected=result.files_inspected,
            files_changed=result.files_changed,
            commands_run=(),
            tests_run=(),
            test_result_ids=(),
            diagnostic_ids=result.diagnostic_ids,
            assumption_ids=result.assumption_ids,
            unresolved_question_ids=result.unresolved_question_ids,
            scope_violation_paths=violations,
            blocked_reason_or_none=None,
            patch_identity_or_none=result.patch_identity_or_none,
            result_sha_or_none=result.result_sha_or_none,
        )

    return result


__all__ = [
    "CLAUDE_CODING_WORKER_ADAPTER_SCHEMA_VERSION",
    "ClaudeCodingWorkerAdapterError",
    "ClaudeCodingWorkerInvocation",
    "build_claude_coding_worker_invocation",
    "normalize_claude_coding_worker_result",
    "refused_admission_result",
]
