"""One coding worker's lesson assessment, and the edit lock it opens.

A signed ``sufficient`` CKR6 admission names the lessons this work needs. The
worker that will do the work assesses them through the two CKR2 tools, in its own
session. Until that assessment is verified and its result has reached the same
session, the host denies every edit. Nothing the worker writes opens the lock:

* CKR2 verifies the assessment, and source-owned exclusions still win.
* Every lesson the signed admission selected must be selected again.
* Claude Code must report back exactly the answer the host gave. It shortens
  long tool results, so a returned call is not proof of delivery.
* That report arrives when a whole turn has ended, so an edit requested in the
  same turn as the assessment is already denied.

There is no session for a signed ``not-needed``: the complete-catalogue proof
behind it comes from the independent producer, and coding starts normally. A
refusal here ends this attempt only. It is never turned into ``not-needed``.

``verify_stream`` checks the same order again from Claude Code's own output.
The provider request IDs in that output are what Claude Code reported, not an
independent receipt from the provider.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import io
import json
import os
import re
import socketserver
import threading
from typing import Any
from uuid import uuid4

from agent_memory_context_manager.agent_native_lesson_relevance import (
    AgentLessonCandidatePacket, AgentLessonProtocolError,
)
from agent_memory_context_manager.agent_native_session_adapter import VerifiedReceivingHost
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_preflight import LessonPreflightResult, LessonRetrievalStatus
from workflow_scheduler.execution.claude_code_executor_adapter import (
    ALLOWED_TOOLS, LESSON_SERVER, LESSON_TOOLS,
)

from .ckr2_agent_native_mcp import register_agent_native_lesson_tools
from .ckr_guidance_delivery import ResolvedGuidance, advisory_context, guidance_identity_sha256
from .issue_start_lesson_preflight import guidance_digest

EVIDENCE_SCHEMA = "agent-os/lesson-session/v1"
_PREPARE, _SUBMIT = LESSON_TOOLS
_EDITING = frozenset({"Edit", "Write"})
_READING = frozenset(ALLOWED_TOOLS) - _EDITING
_REASON = re.compile(r"[a-z0-9][a-z0-9-]{0,95}")
_LOCKED = "Editing is locked until the lesson assessment is admitted and its result has been received."


class LessonSessionRefused(ValueError):
    """One finite, text-free reason."""


@dataclass(frozen=True, slots=True)
class LessonTask:
    """The admitted task, from the host's own records. ``require_current`` raises once it is not."""

    request: CodingKnowledgeRequest
    repository: str
    issue_number: int
    head_sha: str
    require_current: Callable[[], object]


def _json(value: object) -> Any:
    return json.loads(json.dumps(value))


class LessonSession:
    def __init__(self, *, task: LessonTask, guidance: tuple[ResolvedGuidance, ...], attempt: str,
                 execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> None:
        from mcp.server import MCPServer

        if type(task) is not LessonTask or type(guidance) is not tuple or not guidance:
            raise ValueError("lesson-session-guidance-required")
        self.session_id = str(uuid4())
        self._task = task
        self._guidance = guidance
        self._context = advisory_context(guidance)
        self._attempt = hashlib.sha256(f"{attempt}\0{self.session_id}".encode()).hexdigest()
        self._lock = threading.RLock()
        self._running = False
        self._packet_id: str | None = None
        self._received_packet_id: str | None = None
        self._answers: dict[str, object] = {}
        self._uses: dict[str, str] = {}
        self._selected: tuple[str, ...] = ()
        self._challenge_proposals: tuple[dict[str, Any], ...] = ()
        self._unlocked_by: str | None = None
        self.reason = "assessment-not-completed"
        self.server = MCPServer(LESSON_SERVER)
        register_agent_native_lesson_tools(
            self.server, verified_host=self._host, execute_read=execute_read,
            validate_issue=lambda _repository, _issue: self._require_current(), observer=self)

    # ------------------------------------------------------------ host-owned identity
    def open(self) -> None:
        """The host is starting its one worker process for this session."""
        self._running = True

    def close(self) -> None:
        self._running = False

    @property
    def unlocked(self) -> bool:
        return self._unlocked_by is not None

    @property
    def challenge_proposals(self) -> tuple[dict[str, Any], ...]:
        """Advisory model critiques for the owner, with no writing authority."""
        return tuple(deepcopy(item) for item in self._challenge_proposals)

    def _host(self) -> VerifiedReceivingHost:
        return VerifiedReceivingHost(
            self._task.repository, self._task.issue_number, self._task.head_sha, "claude", self._attempt,
            authenticated=self._running, received_packet_id=self._received_packet_id,
            request=self._task.request,
            required_lesson_ids=tuple(item.lesson_id for item in self._guidance))

    def _require_current(self) -> None:
        try:
            self._task.require_current()
        except Exception:
            raise AgentLessonProtocolError("admission-not-current") from None

    # ------------------------------------------------------------ the two tools
    def prepared(self, packet: AgentLessonCandidatePacket) -> dict[str, Any]:
        shown = {item.lesson_id: guidance_digest(
            item.lesson_id, item.source_revision, item.use_when[0], item.avoid_when[0])
            for item in packet.candidates}
        if any(shown.get(item.lesson_id) != item.digest for item in self._guidance):
            raise AgentLessonProtocolError("signed-guidance-stale")
        with self._lock:
            self._packet_id = packet.packet_id
            self._answers[_PREPARE] = _json(packet.to_dict())
            self.reason = "assessment-not-completed"
            return self._answers[_PREPARE]

    def assessed(
        self, result: LessonPreflightResult, *,
        challenge_proposals: tuple[dict[str, Any], ...] = (),
    ) -> dict[str, Any]:
        required = {item.lesson_id for item in self._guidance}
        admitted = (result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
                    and required <= set(result.selected_lesson_ids))
        answer: dict[str, Any] = {"result": result.to_dict(), "editing_admitted": admitted}
        if challenge_proposals:
            # The submitting agent may question a rule; never let that question
            # unlock editing or modify the read-only Notion source.
            answer["lesson_challenges"] = [dict(item) for item in challenge_proposals]
        with self._lock:
            self._challenge_proposals = tuple(deepcopy(item) for item in challenge_proposals)
            if admitted:
                answer["advisory_context"] = self._context
                self._selected = tuple(sorted(result.selected_lesson_ids))
                self._answers[_SUBMIT] = _json(answer)
                self.reason = "guidance-not-received"
            else:
                self._refuse(next(iter(result.selection_reason_codes), ""))
        return answer

    def refused(self, error: Exception) -> None:
        with self._lock:
            self._refuse(str(error) if type(error) is AgentLessonProtocolError else "")

    def _refuse(self, reason: str) -> None:
        self.reason = reason if _REASON.fullmatch(reason) else "lesson-tool-failed"

    # ------------------------------------------------------------ Claude Code's hooks
    def on_hook(self, event: object) -> str | None:
        """The reason to deny, or None to leave the decision to Claude Code's own rules."""
        if (type(event) is not dict or not self._running or event.get("session_id") != self.session_id
                or event.get("agent_id") is not None):
            return "This request is not from the admitted session."
        kind = event.get("hook_event_name")
        with self._lock:
            if kind == "PostToolBatch":
                self._received(event.get("tool_calls"))
                return None
            if kind != "PreToolUse":
                return "Unknown event."
            tool, use = event.get("tool_name"), event.get("tool_use_id")
            if type(tool) is not str or type(use) is not str:
                return "Unknown tool."
            if tool in LESSON_TOOLS:
                self._uses[use] = tool
                return None
            if tool in _READING:
                return None
            if tool in _EDITING:
                return None if self.unlocked else _LOCKED
            return "This tool is not available."

    def _received(self, calls: object) -> None:
        for call in calls if type(calls) is list else ():
            if type(call) is not dict:
                continue
            tool, use = call.get("tool_name"), call.get("tool_use_id")
            if type(use) is not str or type(tool) is not str or self._uses.get(use) != tool:
                continue
            if tool not in self._answers or self._answer(call.get("tool_response")) != self._answers[tool]:
                continue
            if tool == _PREPARE:
                self._received_packet_id = self._packet_id
            elif self._unlocked_by is None:
                self._unlocked_by = use
                self.reason = ""

    @staticmethod
    def _answer(response: object) -> object:
        """The one answer the session was shown, or something no answer can equal.

        Claude Code reports a structured result as one JSON string, and an
        unstructured one as a list of blocks.
        """
        if type(response) is list and len(response) == 1 and type(response[0]) is dict \
                and response[0].get("type") == "text":
            response = response[0].get("text")
        if type(response) is not str:
            return None
        try:
            return json.loads(response)
        except ValueError:
            return None

    # ------------------------------------------------------------ after the worker has exited
    def verify_stream(self, stdout: bytes, *, model: str, version: str) -> tuple[bytes, dict[str, Any]]:
        """(the final result line, text-free evidence), or refuse. Does not rely on the hook."""
        if self._unlocked_by is None:
            raise LessonSessionRefused(self.reason)
        try:
            events = [json.loads(line) for line in stdout.decode().splitlines() if line.strip()]
        except ValueError:
            raise LessonSessionRefused("session-output-unreadable") from None

        def need(condition: object, reason: str) -> None:
            if not condition:
                raise LessonSessionRefused(reason)

        need(events and all(type(event) is dict for event in events), "session-output-unreadable")
        need(all(event.get("session_id", self.session_id) == self.session_id for event in events),
             "session-identity-mismatch")
        starts = [event for event in events if event.get("subtype") == "init"]
        results = [event for event in events if event.get("type") == "result"]
        need(len(starts) == 1 and len(results) == 1, "session-output-incomplete")
        start = starts[0]
        try:
            need(start["session_id"] == self.session_id and start["model"] == model
                 and start["claude_code_version"] == version
                 and set(start["tools"]) == {*ALLOWED_TOOLS, *LESSON_TOOLS}
                 and [(item["name"], item["status"]) for item in start["mcp_servers"]]
                 == [(LESSON_SERVER, "connected")], "session-configuration-mismatch")
            assessment, receiving = self._delivery(events, model, need)
        except (KeyError, TypeError, AttributeError):
            raise LessonSessionRefused("session-output-unreadable") from None
        return json.dumps(results[0]).encode(), {
            "schema": EVIDENCE_SCHEMA, "outcome": "sufficient", "session_id": self.session_id,
            "model": model, "packet_id": self._packet_id, "selected_lesson_ids": list(self._selected),
            "guidance_identity_sha256": guidance_identity_sha256(
                [(item.lesson_id, item.source_revision, item.digest) for item in self._guidance]),
            "context_sha256": hashlib.sha256(self._context.encode()).hexdigest(),
            "assessment_request_id": assessment, "receiving_request_id": receiving,
            "request_id_source": "claude-code-reported",
        }

    def _delivery(self, events: list[dict], model: str, need: Callable[[object, str], None]) -> tuple[str, str]:
        """The provider requests that made the assessment and first carried its answer."""
        failed, answered = set(), None
        for position, event in enumerate(events):
            content = event["message"]["content"] if event.get("type") == "user" else ()
            for block in content if type(content) is list else ():
                if block.get("type") != "tool_result":
                    continue
                if block.get("is_error") is True:
                    failed.add(block["tool_use_id"])
                elif block["tool_use_id"] == self._unlocked_by:
                    answered = position
        assessment: tuple[str, object] | None = None
        receiving: tuple[object] | None = None
        for position, event in enumerate(events):
            if event.get("type") != "assistant":
                continue
            message = event["message"]
            need(event["parent_tool_use_id"] is None and message["model"] == model, "session-model-mismatch")
            uses = [block for block in message["content"] if block["type"] == "tool_use"]
            if any(use["id"] == self._unlocked_by for use in uses):
                assessment = (message["id"], event["request_id"])
            after = answered is not None and position > answered
            if after and receiving is None and assessment is not None and message["id"] != assessment[0]:
                receiving = (event["request_id"],)
            need(after or all(use["name"] not in _EDITING or use["id"] in failed for use in uses),
                 "edit-before-guidance")
        need(assessment is not None and receiving is not None, "provider-request-uncorrelated")
        requests = (assessment[1], receiving[0])
        need(all(type(item) is str and item for item in requests) and requests[0] != requests[1],
             "provider-request-uncorrelated")
        return requests


# -------------------------------------------------------------- the private socket
class _Connection(socketserver.StreamRequestHandler):
    """``T`` carries the SDK's own stdio transport, ``H`` one hook event and its answer."""

    def handle(self) -> None:
        session: LessonSession = self.server.session  # type: ignore[attr-defined]
        kind = self.rfile.read(1)
        if kind == b"T":
            import anyio

            anyio.run(self._tools, session.server._lowlevel_server)
        elif kind == b"H":
            try:
                event = json.loads(self.rfile.read())
            except ValueError:
                event = None
            self.wfile.write(json.dumps({"deny": session.on_hook(event)}).encode())

    async def _tools(self, server: Any) -> None:
        import anyio
        from mcp.server.stdio import stdio_server

        async with stdio_server(anyio.wrap_file(io.TextIOWrapper(self.rfile, "utf-8")),
                                anyio.wrap_file(io.TextIOWrapper(self.wfile, "utf-8"))) as (read, write):
            await server.run(read, write, server.create_initialization_options())


class _Listener(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A broken connection gets no answer, which the worker's side treats as a denial."""


@contextmanager
def lesson_endpoint(session: LessonSession, path: str) -> Iterator[None]:
    """Answer this one worker on a socket in a new directory only this user can enter."""
    directory = os.path.dirname(path)
    os.mkdir(directory, 0o700)
    try:
        with _Listener(path, _Connection) as listener:
            listener.session = session  # type: ignore[attr-defined]
            threading.Thread(target=listener.serve_forever, args=(0.05,), daemon=True).start()
            session.open()
            try:
                yield
            finally:
                session.close()
                listener.shutdown()
    finally:
        if os.path.lexists(path):
            os.unlink(path)
        os.rmdir(directory)


__all__ = ["EVIDENCE_SCHEMA", "LessonSession", "LessonSessionRefused", "LessonTask", "lesson_endpoint"]
