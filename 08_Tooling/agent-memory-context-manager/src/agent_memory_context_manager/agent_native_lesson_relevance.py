"""Agent-native advisory relevance, without a second selector or model client.

This module accepts evidence from an already-authenticated host. It cannot
authenticate a ChatGPT, Claude, Muse or Instinct session; that is a separate host boundary.
All outputs are advisory. No provider calls or external writes occur here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import re
from typing import Any, Mapping, Sequence

from .coding_knowledge_selection import (
    MAX_SELECTED, CodingKnowledgeCandidate, CodingKnowledgeRequest,
    KnowledgeCurrentness, RetrievalEscalation,
    _match_candidate, _rank_tied_candidates, _request_applicability_signals,
    contextual_tie_scores, native_match_veto,
)
from .lesson_preflight import (
    MAX_LESSON_RECORDS, LessonPreflightResult, LessonRecordEvidence,
    LessonRetrievalStatus, _as_selection_candidate, _fallback,
    _lesson_is_eligible, _consume_lesson_preflight,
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
# A receiving model may dispute guidance, but cannot grant a lesson update.
_CHALLENGE_REASONS = frozenset({
    "overly-restrictive", "outdated", "ineffective",
    "conflicting-evidence", "better-alternative",
})
_CHALLENGE_FIELDS = frozenset({
    "reason_code", "concern", "proposed_guidance", "alternative_lesson_id",
})
_ASSESSMENT_ITEM_FIELDS = frozenset({
    "lesson_id", "source_revision", "decision",
    "task_evidence_refs", "lesson_evidence_refs", "reason_code",
})
_MAX_CHALLENGE_TEXT = 512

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

    @property
    def allowed_lesson_refs(self) -> tuple[str, ...]:
        """Derived from bound fields; never part of preview or packet identity."""
        return _allowed_lesson_refs(self)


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
    # Derived from the bound request; not part of packet identity.
    allowed_task_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["candidates"] = [
            {**asdict(item), "allowed_lesson_refs": item.allowed_lesson_refs}
            for item in self.candidates
        ]
        return result


# The exact evidence identifiers a receiving agent may cite (#4492). One
# generator feeds both the packet the agent reads and the verifier, so the
# agent can copy identifiers instead of guessing them, and the published
# list can never accept more than the verifier does. Identifiers only: no
# task or hint text is ever published.
_TASK_REF_FIELDS = (
    "ecosystem_hints", "language_hints", "library_hints",
    "capability_keywords", "target_path_hints",
)
_LESSON_SCALAR_REFS = ("title", "ecosystem", "capability_kind")
_LESSON_LIST_REFS = ("use_when", "avoid_when", "applicability_cases")
_INDEXED_REF = re.compile(r"([a-z_]+)\[([0-9]+)\]")


def _indexed_refs(fields: tuple[str, ...], source: Any) -> tuple[str, ...]:
    return tuple(
        f"{name}[{index}]" for name in fields for index in range(len(getattr(source, name)))
    )


def _allowed_task_refs(request: CodingKnowledgeRequest) -> tuple[str, ...]:
    return ("task_reference", *_indexed_refs(_TASK_REF_FIELDS, request))


def _allowed_lesson_refs(preview: AgentLessonPreview) -> tuple[str, ...]:
    return (*_LESSON_SCALAR_REFS, *_indexed_refs(_LESSON_LIST_REFS, preview))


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
    # Metadata order: the tie-break below CKR2 match strength and task words.
    hints = {value.casefold().strip() for value in request.known_knowledge_refs}
    libraries = {value.casefold().strip() for value in request.library_hints}
    ecosystems = {value.casefold().strip() for value in request.ecosystem_hints}
    kinds = {value.casefold().strip() for value in request.capability_keywords}
    return (
        0 if lesson.lesson_id.casefold() in hints else 1,
        0 if lesson.library_name and lesson.library_name.casefold().strip() in libraries else 1,
        0 if lesson.ecosystem.casefold().strip() in ecosystems else 1,
        0 if lesson.capability_kind.casefold().strip() in kinds else 1,
        # Shorter first makes the text order of these IDs numeric.
        len(lesson.lesson_id), lesson.lesson_id,
    )


def _recall_order(
    request: CodingKnowledgeRequest, lessons: Sequence[LessonRecordEvidence],
    required: tuple[str, ...],
) -> list[str]:
    """Order every eligible identity; CKR2 match strength ranks, never filters.

    Required and mentioned lessons lead. The strongest MAX_SELECTED matches
    follow, then lessons CKR2's matcher missed that share words with the task,
    so a full set of lexical matches cannot keep a paraphrase from the agent.
    """
    signals = _request_applicability_signals(request)
    pool = tuple(
        _as_selection_candidate(lesson)
        for lesson in sorted(lessons, key=lambda item: _ranking(request, item))
    )
    task_words = {
        candidate.knowledge_id: score
        for candidate, score in zip(pool, contextual_tie_scores(request, pool), strict=True)
    }
    groups: dict[int, list[CodingKnowledgeCandidate]] = {}
    for candidate in pool:
        strength, _ = _match_candidate(request, candidate, _request_signals=signals)
        groups.setdefault(strength, []).append(candidate)
    matched: list[str] = []
    related: list[str] = []
    rest: list[str] = []
    for strength in sorted(groups, reverse=True):
        _, order = _rank_tied_candidates(request, tuple(groups[strength]))
        for identity in (groups[strength][i].knowledge_id for i in order):
            (matched if strength else related if task_words[identity] else rest).append(identity)
    mentioned = {value.casefold().strip() for value in request.known_knowledge_refs}
    ranked = [
        *matched[:MAX_SELECTED], *related[:MAX_LESSON_RECORDS - MAX_SELECTED],
        *matched[MAX_SELECTED:], *related, *rest,
    ]
    return list(dict.fromkeys((
        *required, *(i for i in ranked if i.casefold() in mentioned), *ranked,
    )))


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
    from .lesson_retrieval_orchestrator import SNAPSHOT_MAX_ROWS

    if not isinstance(records, (tuple, list)) or len(records) > SNAPSHOT_MAX_ROWS:
        _refuse("invalid-source-record-bound")
    by_identity: dict[str, LessonRecordEvidence] = {}
    conflicting: set[str] = set()
    for record in records:
        if type(record) is not LessonRecordEvidence:
            _refuse("non-normalized-source-record")
        if by_identity.setdefault(record.lesson_id, record) != record:
            conflicting.add(record.lesson_id)
    # Every distinct revision competes, so row order cannot hide a conflict.
    eligible = [r for r in dict.fromkeys(records) if _lesson_is_eligible(r)]
    # Explicit trusted mandatory IDs outrank ordinary metadata recall.
    # A merely mentioned known_knowledge_ref is not a mandatory identity.
    if not set(required_lesson_ids).issubset(by_identity):
        _refuse("required-agent-lesson-source-missing")
    if not set(required_lesson_ids).issubset({r.lesson_id for r in eligible}):
        # Never send a "complete" assessment packet that omitted a required
        # lesson merely because the provider row was archived or disallowed.
        _refuse("required-agent-lesson-ineligible")
    ranked = _recall_order(request, eligible, required_lesson_ids)
    chosen = ranked[:MAX_LESSON_RECORDS]
    if conflicting.intersection(chosen):
        _refuse("duplicate-identity-conflict")
    previewed = [by_identity[identity] for identity in chosen]
    # A lesson that ranked into the packet must be sound: it is refused, not
    # skipped. Rows outside the packet are never shown, selected or required,
    # so their defects cannot block an unrelated task.
    for record in previewed:
        if record.authority_conflict or record.currentness is not KnowledgeCurrentness.CURRENT:
            _refuse("candidate-source-not-current")
        if not record.canonical_github_refs:
            _refuse("candidate-canonical-provenance-missing")
    previews = tuple(map(_preview, previewed))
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
        allowed_task_refs=_allowed_task_refs(request),
    )


def _evidence_allowed(ref: str, *, request: CodingKnowledgeRequest,
                      preview: AgentLessonPreview, task: bool) -> bool:
    # Membership in the same enumeration the packet publishes. A zero-padded
    # index names the same element and stays accepted, as it was before.
    if type(ref) is not str or len(ref) > 90:
        return False
    allowed = _allowed_task_refs(request) if task else _allowed_lesson_refs(preview)
    match = _INDEXED_REF.fullmatch(ref)
    return (f"{match[1]}[{int(match[2])}]" if match else ref) in allowed


def _validate_agent_lesson_challenge(
    challenge: object, *, identity: str,
    candidate_map: Mapping[str, AgentLessonPreview],
    task_refs: list[str], lesson_refs: list[str],
) -> None:
    """Validate an evidence-bound, *non-authorizing* model critique.

    A challenge is not an applicability override or a Notion update. Its
    original assessment still goes through the canonical CKR2 verifier.
    """
    if type(challenge) is not dict or set(challenge) != _CHALLENGE_FIELDS:
        _refuse("invalid-agent-lesson-challenge")
    if type(challenge["reason_code"]) is not str or challenge["reason_code"] not in _CHALLENGE_REASONS:
        _refuse("invalid-agent-lesson-challenge-reason")
    for key in ("concern", "proposed_guidance"):
        value = challenge[key]
        if key == "proposed_guidance" and value is None:
            continue
        if type(value) is not str or not value.strip() or len(value) > _MAX_CHALLENGE_TEXT:
            _refuse("invalid-agent-lesson-challenge-text")
    alternative = challenge["alternative_lesson_id"]
    if alternative is not None and (
        type(alternative) is not str
        or alternative not in candidate_map
        or alternative == identity
    ):
        _refuse("unverified-alternative-lesson")
    if challenge["reason_code"] == "better-alternative" and alternative is None:
        _refuse("unverified-alternative-lesson")
    if not task_refs or not lesson_refs:
        _refuse("unsupported-lesson-challenge-evidence")


def agent_lesson_challenge_proposals(
    packet: AgentLessonCandidatePacket, assessment: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    """Project *verified* per-item challenges into review-only proposals.

    Call only after verify_agent_lesson_assessment succeeds for this packet.
    This never creates a receipt, approval, Notion write or new authority.
    """
    # The receiving model can question a source, but its critique cannot
    # supply provenance or authority. Copy those only from the same bound,
    # source-reread packet that the assessment verifier accepted (LL-37).
    previews = {p.lesson_id: p for p in packet.candidates}

    def alternative_source(item: Mapping[str, Any]) -> dict[str, Any] | None:
        identity = item["challenge"]["alternative_lesson_id"]
        if identity is None:
            return None
        preview = previews[identity]
        return {
            "lesson_id": preview.lesson_id,
            "source_revision": preview.source_revision,
            "canonical_github_refs": list(preview.canonical_github_refs),
            "source_preview_digest": preview.preview_digest,
            "currentness": preview.currentness,
            "source_authority": packet.source_authority,
        }

    return tuple({
        **item["challenge"],
        "lesson_id": item["lesson_id"],
        "source_revision": item["source_revision"],
        "packet_id": packet.packet_id,
        "source_head_sha": packet.source_head_sha,
        "repository": packet.repository,
        "issue_number": packet.issue_number,
        "attempt_binding": packet.attempt_binding,
        "agent_id": packet.agent_id,
        "task_evidence_refs": list(item["task_evidence_refs"]),
        "lesson_evidence_refs": list(item["lesson_evidence_refs"]),
        "canonical_github_refs": list(previews[item["lesson_id"]].canonical_github_refs),
        "source_preview_digest": previews[item["lesson_id"]].preview_digest,
        "currentness": previews[item["lesson_id"]].currentness,
        "source_authority": packet.source_authority,
        "coverage_truncated": packet.coverage_truncated,
        "required_by_host": item["lesson_id"] in packet.required_lesson_ids,
        "alternative_source": alternative_source(item),
        "execution_authorized": packet.execution_authorized,
        "github_writes_authorized": packet.github_writes_authorized,
        "review_required": True,
        "notion_write_authorized": False,
        "activation_authorized": False,
    } for item in assessment["assessments"] if "challenge" in item)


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
        if type(item) is not dict or set(item) not in (
            _ASSESSMENT_ITEM_FIELDS,
            _ASSESSMENT_ITEM_FIELDS | {"challenge"},
        ):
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
        if "challenge" in item:
            _validate_agent_lesson_challenge(
                item["challenge"], identity=identity, candidate_map=candidate_map,
                task_refs=task_refs, lesson_refs=lesson_refs,
            )
        if decision == "uncertain":
            uncertain.add(identity)
        elif decision == "relevant":
            if not task_refs or not lesson_refs or item["reason_code"] != "task-condition-matches":
                _refuse("unsupported-positive-relevance")
            approved[identity] = (1, ("agent-native-relevance",))
    if set(packet.required_lesson_ids) & uncertain:
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-uncertain",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
    # One source veto rejects its own lesson, not the others. Sufficiency is
    # then decided by CKR2 from the identities that remain.
    vetoes: Counter[str] = Counter()
    for identity in tuple(approved):
        veto = native_match_veto(request, _as_selection_candidate(record_map[identity]))
        if veto is None:
            continue
        if identity in packet.required_lesson_ids:
            return _fallback(
                LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-blocked",
                RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
            )
        del approved[identity]
        vetoes[veto] += 1
    if not set(packet.required_lesson_ids).issubset(approved):
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-not-relevant",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
     # Only selected identities enter the canonical safety pipeline; the
    # shared CKR2 implementation still owns ranking, provenance, currentness,
    # canonical-reference and required-library checks.
    chosen = tuple(record_map[p.lesson_id] for p in packet.candidates)
    try:
        result = _consume_lesson_preflight(request, chosen, _agent_match_buckets=approved)
    except ValueError as exc:
        raise AgentLessonProtocolError(str(exc)) from None
    result = replace(result, retrieval_diagnostics=dict(vetoes))
    if result.selection_reason_codes == ("agent-relevance-tie",):
        return result
    if not set(packet.required_lesson_ids).issubset(result.selected_lesson_ids):
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW, "required-agent-lesson-not-selected",
            RetrievalEscalation.MANUAL_REVIEW, candidate_count=len(entries),
        )
    if (result.lesson_retrieval_status is LessonRetrievalStatus.INSUFFICIENT
            and RetrievalEscalation.WORKSPACE_SEARCH in request.attempted_retrieval):
        return replace(result, retrieval_escalation=RetrievalEscalation.MANUAL_REVIEW)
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
    "agent_lesson_challenge_proposals",
]
