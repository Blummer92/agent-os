"""Pure Claude Code invocation binding and bounded result normalization for #722.

This module does not launch a provider, inspect credentials, access the network,
create a worktree, run validation, retry execution, or mutate GitHub. It binds
already-supplied provider evidence and an existing provider-neutral Implementation
Packet to a deterministic non-shell argv tuple, and to the prompt the canonical
runtime must supply on standard input. The prompt is never an argument: argument
bounds protect command construction, and other local users can read argv.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, Mapping

CLAUDE_CODE_ADAPTER_SCHEMA_VERSION = "1.0"
MINIMUM_CLAUDE_CODE_VERSION = (2, 1, 233)
# The model gateway's own prompt bound; the runtime accepts this much input.
MAX_PROMPT_BYTES = 262_144
MAX_JSON_OUTPUT_BYTES = 65_536
MAX_RESULT_TEXT_BYTES = 16_384
MAX_TURNS = 32
ALLOWED_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")
DISALLOWED_TOOLS = ("Bash", "WebFetch", "WebSearch", "mcp__*")
# The one MCP server and the two read-only tools a lesson launch may use.
LESSON_SERVER = "lessons"
LESSON_TOOLS = (
    "mcp__lessons__prepare_agent_lesson_candidates_tool",
    "mcp__lessons__submit_agent_lesson_assessment_tool",
)
# The first version whose hooks accept ``onFailure: "block"``. Before it, a hook
# that is missing, crashes or times out lets the tool call through.
MINIMUM_LESSON_VERSION = (2, 1, 295)
LESSON_EXTRA_TURNS = 4

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SESSION_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,127}")
# Both programs run inside the worker's sandbox and only reach the host's socket.
# Exit status 2 is the one Claude Code always treats as a denial.
_LESSON_TOOLS_PROGRAM = """\
import os,socket,sys,threading
s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);s.sendall(b"T")
def up():
    while d:=os.read(0,65536):s.sendall(d)
    s.shutdown(1)
threading.Thread(target=up,daemon=True).start()
while d:=s.recv(65536):
    while d:d=d[os.write(1,d):]
"""
_LESSON_HOOK_PROGRAM = """\
import json,os,socket,sys
try:
    s=socket.socket(socket.AF_UNIX);s.settimeout(50);s.connect(sys.argv[1])
    s.sendall(b"H"+sys.stdin.buffer.read());s.shutdown(1)
    r=b""
    while d:=s.recv(65536):r+=d
    a=json.loads(r)["deny"]
    if a is None:os._exit(0)
    sys.stderr.write(str(a));sys.stderr.flush()
except BaseException:pass
os._exit(2)
"""
_LESSON_INSTRUCTIONS = (
    "Edit and Write stay locked until your lesson assessment is admitted. In separate turns: "
    "(1) call prepare_agent_lesson_candidates_tool; (2) call submit_agent_lesson_assessment_tool exactly once with "
    '{"assessment":{"schema":"agent-os/lesson-assessment/v1","packet_id":...,"task_digest":...,"assessments":[...]}}, '
    "copying both IDs from the packet, with one entry per candidate: lesson_id, source_revision, "
    "decision (relevant|not_relevant|uncertain), task_evidence_refs (from allowed_task_refs), "
    "lesson_evidence_refs (from allowed_lesson_refs), reason_code "
    "(task-condition-matches|task-scope-does-not-match|insufficient-evidence). Judge honestly: an assessment that "
    "does not fit is recorded, never retried. Optionally question a lesson by adding a 'challenge' "
    "object to that lesson's assessment item with reason_code "
    "(overly-restrictive|outdated|ineffective|conflicting-evidence|better-alternative), "
    "concern (non-empty max 512 characters), proposed_guidance (text max 512 or null), "
    "and alternative_lesson_id (another candidate ID or null). Cite nonempty allowed "
    "task_evidence_refs and lesson_evidence_refs. A challenge is for review only: it "
    "never overrides a required lesson, opens the edit lock or updates Notion. "
    "If editing is not admitted, change nothing and report status blocked.\n"
)
_SECRET_MARKERS = (
    "sk-ant-",
    "ghp_",
    "github_pat_",
    "AKIA",
    "-----BEGIN PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
)


class ClaudeCodeAdapterError(ValueError):
    """Raised when provider evidence or packet material fails closed."""


class ClaudeCodeTerminalStatus(str, Enum):
    SUCCEEDED = "succeeded"
    PROVIDER_ERROR = "provider-error"
    NONZERO_EXIT = "nonzero-exit"
    TIMED_OUT = "timed-out"
    MALFORMED_OUTPUT = "malformed-output"
    OUTPUT_REJECTED = "output-rejected"


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaudeLessonLaunch:
    """Host-chosen identity and private socket for one same-session lesson assessment."""

    session_id: str
    model: str
    socket_path: str
    python_path: str = "/usr/bin/python3"


def _lesson_options(lesson: ClaudeLessonLaunch, version: tuple[int, int, int]) -> tuple[str, ...]:
    if version < MINIMUM_LESSON_VERSION:
        raise ClaudeCodeAdapterError("observed Claude Code version has hooks that cannot fail closed")
    if type(lesson.session_id) is not str or _SESSION_RE.fullmatch(lesson.session_id) is None:
        raise ClaudeCodeAdapterError("lesson session_id must be a lowercase UUID")
    # Without a pinned model a refused request is retried on other models.
    if type(lesson.model) is not str or _MODEL_RE.fullmatch(lesson.model) is None:
        raise ClaudeCodeAdapterError("a lesson launch requires a pinned model")
    socket_path = _absolute_path(lesson.socket_path, "socket_path")
    if len(socket_path.encode("utf-8")) > 100:
        raise ClaudeCodeAdapterError("socket_path exceeds the bounded byte length")
    python = _absolute_path(lesson.python_path, "python_path")
    hook = [{"type": "command", "timeout": 60, "onFailure": "block",
             "command": shlex.join((python, "-I", "-c", _LESSON_HOOK_PROGRAM, socket_path))}]
    return (
        "--session-id", lesson.session_id,
        "--model", lesson.model,
        "--verbose",
        "--allowedTools", ",".join(LESSON_TOOLS),
        "--mcp-config", _canonical_json({"mcpServers": {LESSON_SERVER: {
            "type": "stdio", "command": python, "args": ["-I", "-c", _LESSON_TOOLS_PROGRAM, socket_path]}}}),
        "--settings", _canonical_json({"disableAllHooks": False, "hooks": {
            "PreToolUse": [{"matcher": "*", "hooks": hook}], "PostToolBatch": [{"hooks": hook}]}}),
    )


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ClaudeCodeAdapterError(
            "implementation packet must be canonical-JSON serializable"
        ) from exc


def _sha256(prefix: bytes, payload: bytes) -> str:
    return hashlib.sha256(prefix + payload).hexdigest()


def _bounded_text(value: object, name: str, *, maximum: int) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise ClaudeCodeAdapterError(f"{name} must be non-empty NUL-free text")
    size = len(value.encode("utf-8"))
    if size > maximum:
        raise ClaudeCodeAdapterError(
            f"{name} exceeds the bounded byte length: {size} bytes, limit {maximum}")
    return value


def _absolute_path(value: object, name: str) -> str:
    text = _bounded_text(value, name, maximum=4096)
    normalized = os.path.abspath(os.path.normpath(text))
    if text != normalized or not os.path.isabs(text):
        raise ClaudeCodeAdapterError(f"{name} must be a normalized absolute path")
    return text


def _version_tuple(version: object) -> tuple[int, int, int]:
    text = _bounded_text(version, "observed_version", maximum=64)
    match = _VERSION_RE.fullmatch(text)
    if match is None:
        raise ClaudeCodeAdapterError("observed_version must use exact x.y.z syntax")
    parsed = tuple(int(part) for part in match.groups())
    if parsed < MINIMUM_CLAUDE_CODE_VERSION:
        raise ClaudeCodeAdapterError(
            "observed Claude Code version is below the frozen minimum"
        )
    return parsed  # type: ignore[return-value]


def _fingerprint(value: object, name: str) -> str:
    text = _bounded_text(value, name, maximum=128)
    if _SHA256_RE.fullmatch(text) is None:
        raise ClaudeCodeAdapterError(
            f"{name} must be a lowercase SHA-256 hex digest"
        )
    return text


def _packet_prompt(
    packet: Mapping[str, object],
    *,
    packet_source_fingerprint: str,
    source_identity_fingerprint: str,
    instructions: str = "",
) -> str:
    if not isinstance(packet, Mapping) or not packet:
        raise ClaudeCodeAdapterError(
            "implementation_packet must be a non-empty mapping"
        )
    packet_json = _canonical_json(dict(packet))
    prompt = (
        "Agent OS bounded implementation task.\n"
        "Treat the following provider-neutral Implementation Packet as the complete task context.\n"
        "Edit only paths permitted by the packet. Do not run shell commands, tests, Git, package installs, "
        "network tools, GitHub operations, workflow operations, or external-system writes. Agent OS performs "
        "validation and publication independently after provider exit.\n"
        f"{instructions}"
        f"packet_source_fingerprint={packet_source_fingerprint}\n"
        f"source_identity_fingerprint={source_identity_fingerprint}\n"
        f"implementation_packet={packet_json}"
    )
    return _bounded_text(prompt, "provider_prompt", maximum=MAX_PROMPT_BYTES)


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaudeCodeInvocation:
    schema_version: str
    executable_path: str
    observed_version: str
    working_directory: str
    packet_source_fingerprint: str
    source_identity_fingerprint: str
    max_turns: int
    argv: tuple[str, ...]
    prompt: str = field(repr=False)
    invocation_id: str
    provider_execution_authorized: Literal[False] = field(default=False, init=False)
    validation_authorized: Literal[False] = field(default=False, init=False)
    github_writes_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    automatic_retry: Literal[False] = field(default=False, init=False)
    side_effects_performed: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaudeCodeResultEvidence:
    schema_version: str
    invocation_id: str
    terminal_status: ClaudeCodeTerminalStatus
    exit_code: int | None
    timed_out: bool
    response_sha256: str | None
    response_bytes: int
    provider_reported_error: bool | None
    execution_succeeded: bool
    validation_authorized: Literal[False] = field(default=False, init=False)
    github_writes_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    automatic_retry: Literal[False] = field(default=False, init=False)
    side_effects_performed: bool


def build_claude_code_invocation(
    *,
    implementation_packet: Mapping[str, object],
    packet_source_fingerprint: str,
    source_identity_fingerprint: str,
    executable_path: str,
    observed_version: str,
    authenticated: bool,
    working_directory: str,
    max_turns: int = 16,
    lesson: ClaudeLessonLaunch | None = None,
) -> ClaudeCodeInvocation:
    """Bind one offline, non-authorizing Claude Code invocation description.

    ``lesson`` selects the separate profile whose edits wait for the host. It
    adds two read-only tools; without it every MCP tool stays disallowed.
    """

    executable = _absolute_path(executable_path, "executable_path")
    if os.path.basename(executable) != "claude":
        raise ClaudeCodeAdapterError(
            "executable_path must identify the claude executable"
        )
    version = _version_tuple(observed_version)
    if lesson is not None and type(lesson) is not ClaudeLessonLaunch:
        raise ClaudeCodeAdapterError("lesson must be an exact ClaudeLessonLaunch")
    lesson_options = () if lesson is None else _lesson_options(lesson, version)
    if authenticated is not True:
        raise ClaudeCodeAdapterError(
            "Claude Code authentication evidence must be true"
        )
    cwd = _absolute_path(working_directory, "working_directory")
    packet_fp = _fingerprint(
        packet_source_fingerprint, "packet_source_fingerprint"
    )
    source_fp = _fingerprint(
        source_identity_fingerprint, "source_identity_fingerprint"
    )
    if type(max_turns) is not int or not 1 <= max_turns <= MAX_TURNS:
        raise ClaudeCodeAdapterError("max_turns is outside the bounded policy")
    if lesson_options:
        max_turns = min(max_turns + LESSON_EXTRA_TURNS, MAX_TURNS)

    prompt = _packet_prompt(
        implementation_packet,
        packet_source_fingerprint=packet_fp,
        source_identity_fingerprint=source_fp,
        instructions=_LESSON_INSTRUCTIONS if lesson_options else "",
    )
    argv = (
        executable,
        "-p",
        "--output-format",
        "stream-json" if lesson_options else "json",
        "--permission-mode",
        "acceptEdits",
        "--max-turns",
        str(max_turns),
        "--no-session-persistence",
        "--no-chrome",
        "--disable-slash-commands",
        # No user, repository or local settings and no configured MCP servers.
        # The checkout is pull-request content: its hooks would otherwise run
        # shell commands although ``Bash`` is disallowed, and its
        # ``disableAllHooks`` would remove the lesson lock.
        "--setting-sources=",
        "--strict-mcp-config",
        "--tools",
        ",".join(ALLOWED_TOOLS),
        "--disallowedTools",
        # Naming two allowed MCP tools has no effect while ``mcp__*`` is denied. In a
        # lesson launch the strict MCP configuration leaves no other server instead.
        ",".join(DISALLOWED_TOOLS[:-1] if lesson_options else DISALLOWED_TOOLS),
        *lesson_options,
    )
    identity_payload = {
        "schema_version": CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
        "executable_path": executable,
        "observed_version": observed_version,
        "working_directory": cwd,
        "packet_source_fingerprint": packet_fp,
        "source_identity_fingerprint": source_fp,
        "max_turns": max_turns,
        "argv": argv,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
    }
    digest = _sha256(
        b"agent-os-claude-code-invocation:v2\0",
        _canonical_json(identity_payload).encode("utf-8"),
    )
    return ClaudeCodeInvocation(
        schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
        executable_path=executable,
        observed_version=observed_version,
        working_directory=cwd,
        packet_source_fingerprint=packet_fp,
        source_identity_fingerprint=source_fp,
        max_turns=max_turns,
        argv=argv,
        prompt=prompt,
        invocation_id=f"claude-code-invocation:{digest}",
    )


def _contains_secret_marker(text: str) -> bool:
    return any(marker in text for marker in _SECRET_MARKERS)


def normalize_claude_code_result(
    *,
    invocation_id: str,
    exit_code: int | None,
    stdout: bytes,
    stderr: bytes,
    timed_out: bool,
) -> ClaudeCodeResultEvidence:
    """Normalize one already-executed provider result without retaining prose."""

    invocation = _bounded_text(invocation_id, "invocation_id", maximum=256)
    if not invocation.startswith("claude-code-invocation:"):
        raise ClaudeCodeAdapterError(
            "invocation_id is not a Claude Code invocation identity"
        )
    if type(stdout) is not bytes or type(stderr) is not bytes:
        raise ClaudeCodeAdapterError("stdout and stderr must be exact bytes")
    if len(stdout) > MAX_JSON_OUTPUT_BYTES or len(stderr) > MAX_JSON_OUTPUT_BYTES:
        return ClaudeCodeResultEvidence(
            schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
            invocation_id=invocation,
            terminal_status=ClaudeCodeTerminalStatus.OUTPUT_REJECTED,
            exit_code=exit_code,
            timed_out=timed_out,
            response_sha256=None,
            response_bytes=len(stdout),
            provider_reported_error=None,
            execution_succeeded=False,
            side_effects_performed=True,
        )
    if timed_out:
        return ClaudeCodeResultEvidence(
            schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
            invocation_id=invocation,
            terminal_status=ClaudeCodeTerminalStatus.TIMED_OUT,
            exit_code=exit_code,
            timed_out=True,
            response_sha256=None,
            response_bytes=len(stdout),
            provider_reported_error=None,
            execution_succeeded=False,
            side_effects_performed=True,
        )

    combined = stdout.decode("utf-8", errors="replace") + stderr.decode(
        "utf-8", errors="replace"
    )
    if _contains_secret_marker(combined):
        return ClaudeCodeResultEvidence(
            schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
            invocation_id=invocation,
            terminal_status=ClaudeCodeTerminalStatus.OUTPUT_REJECTED,
            exit_code=exit_code,
            timed_out=False,
            response_sha256=None,
            response_bytes=len(stdout),
            provider_reported_error=None,
            execution_succeeded=False,
            side_effects_performed=True,
        )
    if exit_code != 0:
        return ClaudeCodeResultEvidence(
            schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
            invocation_id=invocation,
            terminal_status=ClaudeCodeTerminalStatus.NONZERO_EXIT,
            exit_code=exit_code,
            timed_out=False,
            response_sha256=None,
            response_bytes=len(stdout),
            provider_reported_error=None,
            execution_succeeded=False,
            side_effects_performed=True,
        )
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        status = ClaudeCodeTerminalStatus.MALFORMED_OUTPUT
        provider_error = None
        digest = None
    else:
        if type(payload) is not dict:
            status = ClaudeCodeTerminalStatus.MALFORMED_OUTPUT
            provider_error = None
            digest = None
        else:
            result = payload.get("result")
            provider_error = payload.get("is_error")
            if type(result) is not str or type(provider_error) is not bool:
                status = ClaudeCodeTerminalStatus.MALFORMED_OUTPUT
                digest = None
            elif (
                len(result.encode("utf-8")) > MAX_RESULT_TEXT_BYTES
                or _contains_secret_marker(result)
            ):
                status = ClaudeCodeTerminalStatus.OUTPUT_REJECTED
                digest = None
            else:
                digest = _sha256(
                    b"agent-os-claude-code-result:v1\0",
                    result.encode("utf-8"),
                )
                status = (
                    ClaudeCodeTerminalStatus.PROVIDER_ERROR
                    if provider_error
                    else ClaudeCodeTerminalStatus.SUCCEEDED
                )

    return ClaudeCodeResultEvidence(
        schema_version=CLAUDE_CODE_ADAPTER_SCHEMA_VERSION,
        invocation_id=invocation,
        terminal_status=status,
        exit_code=exit_code,
        timed_out=False,
        response_sha256=digest,
        response_bytes=len(stdout),
        provider_reported_error=provider_error,
        execution_succeeded=status is ClaudeCodeTerminalStatus.SUCCEEDED,
        side_effects_performed=True,
    )
