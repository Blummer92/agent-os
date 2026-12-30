"""In-process two-step host adapter for CKR2 agent-native lesson assessment.

A host must inject an independently authenticated session/receive binding and
the existing canonical read executor. This module does NOT invent a provider
credential, authenticate any ChatGPT/Claude/Muse/Instinct host by name, or authorize execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from threading import RLock
from time import monotonic
from typing import Callable, Mapping, Any

from .coding_knowledge_selection import CodingKnowledgeRequest
from .lesson_preflight import LessonPreflightResult
from .agent_native_lesson_relevance import (
    AgentLessonCandidatePacket,
    AgentLessonPreparation,
    AgentLessonProtocolError,
    SUPPORTED_RECEIVING_AGENTS, agent_lesson_challenge_proposals,
    prepare_agent_lesson_candidates,
    verify_prepared_agent_lesson_assessment,
)

_SESSION_TTL_SECONDS = 300


@dataclass(frozen=True, slots=True)
class VerifiedReceivingHost:
    """Facts returned by the host's own authenticated execution/session port.

    A model-authored JSON response can never instantiate authority from this
    type. The injecting host is responsible for proving these facts.
    """

    repository: str
    issue_number: int
    source_head_sha: str
    agent_id: str
    attempt_binding: str
    authenticated: bool
    received_packet_id: str | None = None
    request: CodingKnowledgeRequest | None = None
    required_lesson_ids: tuple[str, ...] = ()


class AgentNativeLessonSession:
    """One prepared packet, one assessment, fail-closed one-use consumption.

    Do not register this on an unqualified MCP/publication surface. The
    receiving host provides its own verified session binding and read path.
    """

    def __init__(
        self, *,
        bind_host: Callable[[], VerifiedReceivingHost],
        execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        validate_issue: Callable[[str, int], None],
    ) -> None:
        self._host = bind_host
        self._read = execute_read
        self._validate_issue = validate_issue
        self._lock = RLock()
        self._used = False
        self._pending: tuple[AgentLessonPreparation, CodingKnowledgeRequest, float] | None = None
        self._challenge_proposals: tuple[dict[str, Any], ...] = ()

    @property
    def challenge_proposals(self) -> tuple[dict[str, Any], ...]:
        """Reviewable feedback from the verified one-use assessment, never approval."""
        return tuple(deepcopy(item) for item in self._challenge_proposals)

    def _verified_host(self) -> VerifiedReceivingHost:
        bound = self._host()
        if type(bound) is not VerifiedReceivingHost or bound.authenticated is not True:
            raise AgentLessonProtocolError("receiving-agent-host-unverified")
        # The host owns all these identity fields. The model never supplies
        # one as part of its assessment.
        if type(bound.agent_id) is not str or bound.agent_id not in SUPPORTED_RECEIVING_AGENTS:
            raise AgentLessonProtocolError("unqualified-agent-host")
        return bound

    def prepare_bound_task(self) -> AgentLessonCandidatePacket:
        """Prepare the host's own task; the caller supplies no task facts."""
        bound = self._verified_host()
        return self.prepare(bound.request, required_lesson_ids=bound.required_lesson_ids)

    def prepare(
        self, request: CodingKnowledgeRequest,
        *, required_lesson_ids: tuple[str, ...] = (),
    ) -> AgentLessonCandidatePacket:
        bound = self._verified_host()
        if (type(request) is not CodingKnowledgeRequest or request != bound.request
                or required_lesson_ids != bound.required_lesson_ids):
            raise AgentLessonProtocolError("native-task-binding-mismatch")
        self._validate_issue(bound.repository, bound.issue_number)
        with self._lock:
            if self._used or self._pending is not None:
                raise AgentLessonProtocolError("native-session-pending-packet")
            prepared = prepare_agent_lesson_candidates(
                request,
                execute_read=self._read,
                repository=bound.repository, issue_number=bound.issue_number,
                source_head_sha=bound.source_head_sha,
                attempt_binding=bound.attempt_binding,
                agent_id=bound.agent_id,
                required_lesson_ids=required_lesson_ids,
            )
            self._pending = (prepared, request, monotonic())
            return prepared.packet

    def submit(self, assessment: Mapping[str, Any]) -> LessonPreflightResult:
        with self._lock:
            # Burn the one-use slot BEFORE validation/re-read. A failed or
            # ambiguous assessment cannot be replayed into a second verdict.
            pending, self._pending = self._pending, None
            self._used = True
        if pending is None:
            raise AgentLessonProtocolError("native-assessment-not-prepared")
        prepared, original_request, created_at = pending
        packet = prepared.packet
        self._require_unchanged_host(packet, original_request, created_at)
        # Confirm the canonical source still produces the same packet under
        # the same task and attempt. Incomplete pages, revised rows, or stale
        # metadata fail closed rather than reusing the pre-read snapshot.
        fresh = prepare_agent_lesson_candidates(
            original_request, execute_read=self._read,
            repository=packet.repository, issue_number=packet.issue_number,
            source_head_sha=packet.source_head_sha,
            attempt_binding=packet.attempt_binding,
            agent_id=packet.agent_id,
            required_lesson_ids=packet.required_lesson_ids,
        )
        if fresh.packet != packet:
            raise AgentLessonProtocolError("native-assessment-source-changed")
        # The reread takes time. Host, head, attempt, issue and expiry must
        # still hold when the result is returned, not only when it started.
        self._require_unchanged_host(packet, original_request, created_at)
        result = verify_prepared_agent_lesson_assessment(
            fresh, assessment,
            repository=packet.repository, issue_number=packet.issue_number,
            source_head_sha=packet.source_head_sha,
            attempt_binding=packet.attempt_binding, agent_id=packet.agent_id,
        )
        # Publish nothing: retain a revision-bound advisory proposal so the
        # owner can later offer a human review/approval workflow.
        self._challenge_proposals = agent_lesson_challenge_proposals(packet, assessment)
        return result

    def _require_unchanged_host(
        self, packet: AgentLessonCandidatePacket,
        original_request: CodingKnowledgeRequest, created_at: float,
    ) -> None:
        """Refuse unless the live host still matches the issued packet."""
        bound = self._verified_host()
        if monotonic() - created_at > _SESSION_TTL_SECONDS:
            raise AgentLessonProtocolError("native-assessment-expired")
        if (
            bound.request != original_request
            or bound.required_lesson_ids != packet.required_lesson_ids
            or bound.repository != packet.repository
            or bound.issue_number != packet.issue_number
            or bound.agent_id != packet.agent_id
            or bound.source_head_sha != packet.source_head_sha
            or bound.attempt_binding != packet.attempt_binding
            or bound.received_packet_id != packet.packet_id
        ):
            raise AgentLessonProtocolError("receiving-session-binding-mismatch")
        self._validate_issue(bound.repository, bound.issue_number)


__all__ = ["VerifiedReceivingHost", "AgentNativeLessonSession"]
