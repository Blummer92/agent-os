"""Agent-native advisory relevance, without a second selector or model client.

This module accepts evidence from an already-authenticated host. It cannot
authenticate a ChatGPT, Claude, Muse or Instinct session; that is a separate host boundary.
All outputs are advisory. No provider calls or external writes occur here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from typing import Any, Mapping, Sequence

from .coding_knowledge_selection import (
    CodingKnowledgeRequest, KnowledgeCurrentness, RetrievalEscalation,
    evaluate_applicability,
)
from .lesson_preflight import (
    MAX_LESSON_RECORDS, LessonPreflightResult, LessonRecordEvidence,
    LessonRetrievalStatus, _as_selection_candidate, _fallback,
    _lesson_is_eligible, consume_lesson_preflight,
)

_SCHEMA_PACKET = "agent-os/lesson-candidates/v1"
_SCHEMA_ASSESSMENT = "agent-os/lesson-assessment/v1"
SUPPORTED_RECEIVING_AGENTS = frozenset({"chatgpt", "claude", "muse", "instinct"})
_AGENT_IDS = SUPPORTED_RECEIVING_AGENTS
_DECISIONS = frozenset({"relevant", "not_relevant", "uncertain"})
_REASONS = frozenset({
    "task-condition-matches", "task-scope-does-not-match",
    "insufficient-evidence",
})
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_LESSON_ID = re.compile(r"LL-[1-9][0-9]*\Z")
_MAX_PREVIEW_TEXT = 2048


class AgentLessonProtocolError(ValueError):
    """A stable refusal; do not echo source or model content in logs."""


def _refuse(reason: str) -> None:
    raise AgentLessonProtocolError(reason)


def _digest(value: Any) -> str:
    return sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()


def _bound_text(value: str) -> str:
    if type(value) is not str or not value.strip() or len(value) > _MAX_PREVIEW_TEXT:
        _refuse("invalid-preview-text")
    return value


@dataclass(frozen=True, slots=True)
class AgentLessonPreview:
    lesson_id: str
    source_revision: str
    preview_digest: str
    title: str
    ecosystem: str
    capability_kind: str
    use_when: tuple[str, ...]
    avoid_when: tuple[str, ...]
    applicability_cases: tuple[str, ...]
    canonical_github_refs: tuple[str, ...]
    currentness: str


@dataclass(frozen=True, slots=True)
class AgentLessonCandidatePacket:
    schema: str
    packet_id: str
    repository: str
    issue_number: int
    task_digest: str
    source_head_sha: str
    attempt_binding: str
    agent_id: str
    retrieval_complete: bool
    required_lesson_ids: tuple[str, ...]
    candidates: tuple[AgentLessonPreview, ...]
    coverage_truncated: bool
    source_authority: str = "advisory-only"
    execution_authorized: bool = False
    github_writes_authorized: bool = False

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["candidates"] = [asdict(item) for item in self.candidates]
        return result


def _preview(record: LessonRecordEvidence) -> AgentLessonPreview:
    if record.currentness is not KnowledgeCurrentness.CURRENT:
        _refuse("candidate-currentness-unverified")
    if record.authority_conflict:
        _refuse("candidate-authority-conflict")
    if not record.canonical_github_refs:
        _refuse("candidate-canonical-provenance-missing")
    use_when = (_bound_text(record.what_to_do_next_time),)
    avoid_when = (_bound_text(record.guardrail),)
    data = {
        "lesson_id": record.lesson_id,
        "source_revision": record.source_revision,
        "title": _bound_text(record.title),
        "ecosystem": _bound_text(record.ecosystem),
        "capability_kind": _bound_text(record.capability_kind),
        "use_when": use_when,
        "avoid_when": avoid_when,
        "applicability_cases": tuple(record.applicability_cases),
        "canonical_github_refs": tuple(record.canonical_github_refs),
        "currentness": record.currentness.value,
    }
    return AgentLessonPreview(preview_digest=_digest(data), **data)


def _ranking(request: CodingKnowledgeRequest, lesson: LessonRecordEvidence) -> tuple:
    # Metadata recall only. NEVER use _match_candidate to choose previews.
    # A lexical negative cannot erase a semantically related candidate here.
    hints = {value.casefold().strip() for value in request.known_knowledge_refs}
    libraries = {value.casefold().strip() for value in request.library_hints}
    ecosystems = {value.casefold().strip() for value in request.ecosystem_hints}
    kinds = {value.casefold().strip() for value in request.capability_keywords}
    return (
        0 if lesson.lesson_id.casefold() in hints else 1,
        0 if lesson.library_name and lesson.library_name.casefold().strip() in libraries else 1,
        0 if lesson.ecosystem.casefold().strip() in ecosystems else 1,
        0 if lesson.capability_kind.casefold().strip() in kinds else 1,
        lesson.lesson_id.casefold(), lesson.lesson_id,
    )


def prepare_agent_lesson_packet(
    request: CodingKnowledgeRequest,
    records: Sequence[LessonRecordEvidence],
    *,
    repository: str, issue_number: int, source_head_sha: str,
    attempt_binding: str, agent_id: str, retrieval_complete: bool,
    required_lesson_ids: tuple[str, ...] = (),
) -> AgentLessonCandidatePacket:
    """Freeze at most five neutral previews from a COMPLETE normalized read.

    Host identity, head and attempt MUST originate in authenticated host
    metadata, not in a model-authored tool response.
    """
    if type(request) is not CodingKnowledgeRequest:
        _refuse("invalid-task-envelope")
    if type(retrieval_complete) is not bool or not retrieval_complete:
        _refuse("incomplete-canonical-retrieval")
    if type(repository) is not str or re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository,
    ) is None:
        _refuse("invalid-repository")
    if type(issue_number) is not int or issue_number < 1:
        _refuse("invalid-issue-number")
    if type(source_head_sha) is not str or _SHA.fullmatch(source_head_sha) is None:
        _refuse("invalid-source-head")
    if type(attempt_binding) is not str or not (1 <= len(attempt_binding) <= 128):
        _refuse("invalid-attempt-binding")
    if type(agent_id) is not str or agent_id not in _AGENT_IDS:
        _refuse("unverified-agent-id")
    if type(required_lesson_ids) is not tuple or len(required_lesson_ids) > MAX_LESSON_RECORDS:
        _refuse("invalid-required-identities")
    if len(set(required_lesson_ids)) != len(required_lesson_ids) or any(
        type(identity) is not str or _LESSON_ID.fullmatch(identity) is None
        for identity in required_lesson_ids
    ):
        _refuse("invalid-required-identities")
    if not isinstance(records, (tuple, list)) or len(records) > 500:
        _refuse("invalid-source-record-bound")
    by_identity: dict[str, LessonRecordEvidence] = {}
    for record in records:
        if type(record) is not LessonRecordEvidence:
            _refuse("non-normalized-source-record")
        prior = by_identity.get(record.lesson_id)
        if prior is not None and prior != record:
            _refuse("duplicate-identity-conflict")
        by_identity[record.lesson_id] = record
    eligible = [r for r in by_identity.values() if _lesson_is_eligible(r)]
    # Explicit trusted mandatory IDs outrank ordinary metadata recall.
    # A merely mentioned known_knowledge_ref is not a mandatory identity.
    if not set(required_lesson_ids).issubset(by_identity):
        _refuse("required-agent-lesson-source-missing")
    if not set(required_lesson_ids).issubset({r.lesson_id for r in eligible}):
        # Never send a "complete" assessment packet that omitted a required
        # lesson merely because the provider row was archived or disallowed.
        _refuse("required-agent-lesson-ineligible")
    ranked = sorted(
        eligible,
        key=lambda r: (
            0 if r.lesson_id in required_lesson_ids else 1,
            *_ranking(request, r),
        ),
    )
    # Invalid source metadata cannot be laundered into an apparently healthy
    # packet merely by leaving that candidate out of the preview.
    for record in ranked:
        if record.authority_conflict or record.currentness is not KnowledgeCurrentness.CURRENT:
            _refuse("candidate-source-not-current")
        if not record.canonical_github_refs:
            _refuse("candidate-canonical-provenance-missing")
    previews = tuple(_preview(record) for record in ranked[:MAX_LESSON_RECORDS])
    task_digest = _digest(repr(request))
    payload = {
        "schema": _SCHEMA_PACKET, "repository": repository,
        "issue_number": issue_number, "task_digest": task_digest,
        "source_head_sha": source_head_sha, "attempt_binding": attempt_binding,
        "agent_id": agent_id, "retrieval_complete": True,
        "required_lesson_ids": required_lesson_ids,
        "candidates": [asdict(p) for p in previews],
        "coverage_truncated": len(ranked) > MAX_LESSON_RECORDS,
        "source_authority": "advisory-only",
    }
    return AgentLessonCandidatePacket(
        packet_id=_digest(payload), candidates=previews,
        coverage_truncated=len(ranked) > MAX_LESSON_RECORDS,
        schema=_SCHEMA_PACKET, repository=repository, issue_number=issue_number,
        task_digest=task_digest, source_head_sha=source_head_sha,
        attempt_binding=attempt_binding, agent_id=agent_id,
        retrieval_complete=True, required_lesson_ids=required_lesson_ids,
    )


def _evidence_allowed(ref: str, *, request: CodingKnowledgeRequest,
                      preview: AgentLessonPreview, task: bool) -> bool:
    if type(ref) is not str or len(ref) > 90:
        return False
    if task:
        if ref == "task_reference":
            return True
        match = re.fullmatch(
            r"(ecosystem_hints|language_hints|library_hints|capability_keywords|target_path_hints)\[([0-9]+)\]",
            ref,
        )
        return bool(match) and int(match[2]) < len(getattr(request, match[1]))
    if ref in {"title", "ecosystem", "capability_kind"}:
        return True
    match = re.fullmatch(r"(use_when|avoid_when|applicability_cases)\[([0-9]+)\]", ref)
    return bool(match) and int(match[2]) < len(getattr(preview, match[1]))


def verify_agent_lesson_assessment(
    request: CodingKnowledgeRequest,
    records: Sequence[LessonRecordEvidence],
    packet: AgentLessonCandidatePacket,
    assessment: Mapping[str, Any],
    *,
    repository: str, issue_number: int, source_head_sha: str,
    attempt_binding: str, agent_id: str,
) -> LessonPreflightResult:
    """Check an agent's data-only judgments and reuse CKR2's selector.

    Session/attempt authentication and packet replay control MUST be enforced
    by the caller. This pure function never issues execution authorization.
    """
    if type(packet) is not AgentLessonCandidatePacket:
        _refuse("invalid-candidate-packet")
    expected = prepare_agent_lesson_packet(
        request, records, repository=repository, issue_number=issue_number,
        source_head_sha=source_head_sha, attempt_binding=attempt_binding,
        agent_id=agent_id, retrieval_complete=True,
        required_lesson_ids=packet.required_lesson_ids,
    )
    if expected != packet:
        _refuse("candidate-packet-binding-mismatch")
    if type(assessment) is not dict or set(assessment) != {
        "schema", "packet_id", "task_digest", "assessments",
    } or assessment["schema"] != _SCHEMA_ASSESSMENT or (
        assessment["packet_id"] != packet.packet_id
        or assessment["task_digest"] != packet.task_digest
    ):
        _refuse("invalid-agent-assessment-envelope")
    entries = assessment["assessments"]
    if type(entries) is not list or len(entries) != len(packet.candidates):
        _refuse("assessment-cardinality-mismatch")
    candidate_map = {p.lesson_id: p for p in packet.candidates}
    record_map = {r.lesson_id: r for r in records}
    observed: set[str] = set()
    approved: dict[str, tuple[int, tuple[str, ...]]] = {}
    uncertain: set[str] = set()
    for item in entries:
        if type(item) is not dict or set(item) != {
            "lesson_id", "source_revision", "decision",
            "task_evidence_refs", "lesson_evidence_refs", "reason_code",
        }:
            _refuse("invalid-agent-assessment-item")
        identity = item["lesson_id"]
        if type(identity) is not str or identity not in candidate_map or identity in observed:
            _refuse("unrecognized-or-duplicate-lesson-id")
        observed.add(identity)
        preview = candidate_map[identity]
        if type(item["source_revision"]) is not str or item["source_revision"] != preview.source_revision:
            _refuse("lesson-revision-mismatch")
        decision = item["decision"]
        if type(decision) is not str or decision not in _DECISIONS:
            _refuse("invalid-agent-judgment")
        if type(item["reason_code"]) is not str or item["reason_code"] not in _REASONS:
            _refuse("invalid-assessment-reason")
        task_refs, lesson_refs = item["task_evidence_refs"], item["lesson_evidence_refs"]
        if any(type(refs) is not list or len(refs) > 8 or
               len(refs) != len(set(map(str, refs))) for refs in (task_refs, lesson_refs)):
            _refuse("invalid-assessment-evidence-list")
        if any(not _evidence_allowed(ref, request=request, preview=preview, task=True)
               for ref in task_refs) or any(
            not _evidence_allowed(ref, request=request, preview=preview, task=False)
            for ref in lesson_refs
        ):
            _refuse("untrusted-evidence-reference")
        if decision == "uncertain":
            uncertain.add(identity)
        elif decision == "relevant":
            if not task_refs or not lesson_refs or item["reason_code"] != "task-condition-matches":
                _refuse("unsupported-positive-relevance")
            source_candidate = _as_selection_candidate(record_map[identity])
            if source_candidate.applicability_cases:
                checked = evaluate_applicability(request, source_candidate)
                if not checked.matched:
                    # Neither an excluded lesson nor a missing authoritative
                    # criterion may be promoted by semantic agreement.
                    _refuse("source-applicability-blocked")
            approved[identity] = (1, ("agent-native-relevance",))
    if len(approved) > 3:
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "agent-relevance-tie",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
    if set(packet.required_lesson_ids) & uncertain:
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-uncertain",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
    if not set(packet.required_lesson_ids).issubset(approved):
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-not-relevant",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
     # Only selected identities enter the canonical safety pipeline; the
    # shared CKR2 implementation still owns ranking, provenance, currentness,
    # canonical-reference and required-library checks.
    chosen = tuple(record_map[p.lesson_id] for p in packet.candidates)
    result = consume_lesson_preflight(
        request, chosen, _agent_match_buckets=approved,
    )
    if not set(packet.required_lesson_ids).issubset(result.selected_lesson_ids):
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-not-selected",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
    return result


@dataclass(frozen=True, slots=True)
class AgentLessonPreparation:
    """Internal-only state retained by a trusted session for one assessment."""

    packet: AgentLessonCandidatePacket
    effective_request: CodingKnowledgeRequest
    source_records: tuple[LessonRecordEvidence, ...]


def prepare_agent_lesson_candidates(
    request: CodingKnowledgeRequest,
    *,
    execute_read: Any,
    repository: str,
    issue_number: int,
    source_head_sha: str,
    attempt_binding: str,
    agent_id: str,
    required_lesson_ids: tuple[str, ...] = (),
) -> AgentLessonPreparation:
    """Reuse CKR11's complete canonical reader, before lexical pre-selection.

    This is an internal host-facing operation, not an independently
    authenticated session. A real MCP adapter must bind attempt and agent
    identity from its verified host context before calling this function.
    """
    from .lesson_retrieval_orchestrator import orchestrate_lesson_retrieval

    captured: list[tuple[CodingKnowledgeRequest, tuple[LessonRecordEvidence, ...]]] = []

    def on_complete(
        effective_request: CodingKnowledgeRequest,
        normalized: tuple[LessonRecordEvidence, ...],
    ) -> None:
        captured.append((effective_request, normalized))

    legacy_result = orchestrate_lesson_retrieval(
        request, execute_read=execute_read,
        _complete_candidate_sink=on_complete,
    )
    # Not-needed has no read and therefore no semantic candidate packet;
    # partial/missing provider results can never be passed to the model.
    if (
        not captured
        or legacy_result.retrieval_diagnostics.get("incomplete_reason_code")
        or legacy_result.retrieval_diagnostics.get("selection_basis") == "not-evaluated"
    ):
        _refuse("canonical-candidate-read-unavailable")
    effective_request, normalized = captured[-1]
    return AgentLessonPreparation(
        packet=prepare_agent_lesson_packet(
            effective_request, normalized,
            repository=repository, issue_number=issue_number,
            source_head_sha=source_head_sha, attempt_binding=attempt_binding,
            agent_id=agent_id, retrieval_complete=True,
            required_lesson_ids=required_lesson_ids,
        ),
        effective_request=effective_request,
        source_records=normalized,
    )


def verify_prepared_agent_lesson_assessment(
    prepared: AgentLessonPreparation, assessment: Mapping[str, Any],
    *, repository: str, issue_number: int, source_head_sha: str,
    attempt_binding: str, agent_id: str,
) -> LessonPreflightResult:
    """Verify an in-session prepared packet; authorization stays with CKR6."""
    if type(prepared) is not AgentLessonPreparation:
        _refuse("invalid-prepared-source")
    return verify_agent_lesson_assessment(
        prepared.effective_request, prepared.source_records,
        prepared.packet, assessment, repository=repository,
        issue_number=issue_number, source_head_sha=source_head_sha,
        attempt_binding=attempt_binding, agent_id=agent_id,
    )


__all__ = [
    "AgentLessonProtocolError", "AgentLessonPreview", "SUPPORTED_RECEIVING_AGENTS",
    "AgentLessonCandidatePacket", "AgentLessonPreparation",
    "prepare_agent_lesson_packet", "prepare_agent_lesson_candidates",
    "verify_agent_lesson_assessment", "verify_prepared_agent_lesson_assessment",
]
