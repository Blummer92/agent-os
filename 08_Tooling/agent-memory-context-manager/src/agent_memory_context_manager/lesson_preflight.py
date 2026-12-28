"""Bounded advisory Lessons Learned consumption for coding preflight.

This module consumes already-read normalized lesson evidence. It performs no
Notion reads or writes and delegates relevance/sufficiency to CKR2's canonical
``select_coding_knowledge`` contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from .coding_knowledge_selection import (
    MAX_GUIDANCE_TEXT_CHARS,
    ApplicabilityMode,
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    CodingKnowledgeSelectionResult,
    KnowledgeCurrentness,
    RetrievalEscalation,
    SufficiencyStatus,
    select_coding_knowledge,
    _select_coding_knowledge,
    _validate_applicability_mode,
)

MAX_LESSON_RECORDS = 5
_ALLOWED_STATUSES = frozenset({"New", "Applied", "Needs follow-up"})


class LessonRetrievalStatus(str, Enum):
    NOT_NEEDED = "not-needed"
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"
    MANUAL_REVIEW = "manual-review"
    UNAVAILABLE_SAFE_FALLBACK = "unavailable-safe-fallback"


class RepairContext(str, Enum):
    """Finite repair/diagnostic contexts where CKR6 material-use is forced."""

    NONE = "none"
    FAILED_PR_REPAIR = "failed-pr-repair"
    CI_DIAGNOSIS = "ci-diagnosis"


class RetryReentryOutcome(str, Enum):
    """Finite disposition of a retry-boundary CKR6 re-entry for one failed attempt."""

    CONSUMED = "consumed"
    NOT_MATERIAL = "not-material"
    UNAVAILABLE_OR_FAILED = "unavailable-or-failed"


@dataclass(frozen=True, slots=True)
class FailedRepairAttempt:
    """One preserved failed-hypothesis/result record in a repair lineage.

    ``retry_reentry_outcome`` is ``None`` until this specific attempt's CKR6
    material-use re-entry has been recorded; an outcome recorded against an
    earlier attempt never satisfies a later attempt's boundary.
    """

    attempt_id: str
    failed_hypothesis: str
    result_summary: str
    retry_reentry_outcome: RetryReentryOutcome | None = None

    def __post_init__(self) -> None:
        for name in ("attempt_id", "failed_hypothesis", "result_summary"):
            _text(getattr(self, name), name)
        if self.retry_reentry_outcome is not None and type(
            self.retry_reentry_outcome
        ) is not RetryReentryOutcome:
            raise TypeError("retry_reentry_outcome must be a RetryReentryOutcome value or None")


@dataclass(frozen=True, slots=True)
class RepairRetryBoundaryPlan:
    """Whether the next repository mutation is admissible for this repair lineage."""

    mutation_admissible: bool
    blocking_attempt_id: str | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LessonRecordEvidence:
    """Provider-neutral bounded evidence for one Lessons Learned row."""

    lesson_id: str
    source_revision: str
    title: str
    ecosystem: str
    capability_kind: str
    status: str
    surface_before_work: bool
    currentness: KnowledgeCurrentness
    what_to_do_next_time: str
    guardrail: str
    canonical_github_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    keywords: tuple[str, ...] = ()
    # #3973: supporting refs that were parsed from `Supporting Source Links`
    # but NOT admitted into canonical_github_refs (malformed, foreign,
    # duplicate, oversized, over the five-ref cap, or unusable without a
    # primary Source Link). Bounded, reported, never voids the lesson.
    dropped_supporting_refs: tuple[str, ...] = ()
    library_name: str | None = None
    archived: bool = False
    authority_conflict: bool = False
    # Parsed source-owned applicability cases from the lesson's
    # "Supporting Cases" record. Empty for lessons without that record;
    # the matcher then decides exactly as before.
    applicability_cases: tuple[str, ...] = ()
    applicability_mode: ApplicabilityMode | None = None

    def __post_init__(self) -> None:
        for name in (
            "lesson_id", "source_revision", "title", "ecosystem", "capability_kind",
            "status",
        ):
            _text(getattr(self, name), name)
        for name in ("what_to_do_next_time", "guardrail"):
            _text(getattr(self, name), name, max_chars=MAX_GUIDANCE_TEXT_CHARS)
        if self.library_name is not None:
            _text(self.library_name, "library_name")
        for name in ("canonical_github_refs", "evidence_refs", "keywords", "dropped_supporting_refs"):
            _items(getattr(self, name), name)
        _items(self.applicability_cases, "applicability_cases")
        _validate_applicability_mode(self.applicability_mode, self.applicability_cases)
        if type(self.surface_before_work) is not bool:
            raise TypeError("surface_before_work must be bool")
        if type(self.archived) is not bool or type(self.authority_conflict) is not bool:
            raise TypeError("archived and authority_conflict must be bool")
        if type(self.currentness) is not KnowledgeCurrentness:
            raise TypeError("currentness must be a KnowledgeCurrentness value")


@dataclass(frozen=True, slots=True)
class LessonPreflightPlan:
    retrieval_required: bool
    reason_codes: tuple[str, ...]
    recommended_escalation: RetrievalEscalation
    notion_read_performed: bool = field(default=False, init=False)
    authority_created: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class LessonPreflightResult:
    lesson_retrieval_status: LessonRetrievalStatus
    candidate_count: int
    selected_count: int
    selected_lesson_ids: tuple[str, ...]
    selection_reason_codes: tuple[str, ...]
    canonical_github_refs: tuple[str, ...]
    knowledge_refs: tuple[str, ...]
    stale_or_conflicting_count: int
    retrieval_escalation: RetrievalEscalation
    source_authority: str
    handoff_projection: dict[str, list[str]]
    rejected_candidate_provenance: tuple[dict[str, str], ...] = ()
    selection: CodingKnowledgeSelectionResult | None = None
    # Read-only, bounded per-request counters. Never retain provider rows or secrets.
    retrieval_diagnostics: dict[str, int] = field(default_factory=dict)
    notion_write_performed: bool = field(default=False, init=False)
    github_write_performed: bool = field(default=False, init=False)
    authority_created: bool = field(default=False, init=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lesson_retrieval_status": self.lesson_retrieval_status.value,
            "candidate_count": self.candidate_count,
            "selected_count": self.selected_count,
            "selected_lesson_ids": list(self.selected_lesson_ids),
            "selection_reason_codes": list(self.selection_reason_codes),
            "canonical_github_refs": list(self.canonical_github_refs),
            "knowledge_refs": list(self.knowledge_refs),
            "stale_or_conflicting_count": self.stale_or_conflicting_count,
            "retrieval_escalation": self.retrieval_escalation.value,
            "source_authority": self.source_authority,
            "handoff_projection": self.handoff_projection,
            "rejected_candidate_provenance": [dict(item) for item in self.rejected_candidate_provenance],
            "notion_write_performed": self.notion_write_performed,
            "github_write_performed": self.github_write_performed,
            "authority_created": self.authority_created,
        }


def _forced_material_request(
    request: CodingKnowledgeRequest, repair_context: RepairContext
) -> CodingKnowledgeRequest:
    """Return a request that forces CKR2 material-use evaluation when a
    failed-PR-repair/CI-diagnosis request would otherwise be sparse enough to
    report ``not-needed`` on its bare signals (#1350).

    A caller-provided ``specialized_knowledge_required=False`` is advisory;
    it cannot suppress independent assessment at a failed-repair boundary.
    """
    if repair_context not in (RepairContext.FAILED_PR_REPAIR, RepairContext.CI_DIAGNOSIS):
        return request
    if request.specialized_knowledge_required is True:
        return request
    if select_coding_knowledge(request, ()).sufficiency_status is not SufficiencyStatus.NOT_NEEDED:
        return request
    return replace(request, specialized_knowledge_required=True)


def plan_lesson_preflight(
    request: CodingKnowledgeRequest,
    *,
    repair_context: RepairContext = RepairContext.NONE,
) -> LessonPreflightPlan:
    """Use CKR2 to decide whether and how a caller should retrieve lesson evidence.

    ``repair_context`` forces material-use evaluation for failed-PR-repair and
    CI-diagnosis requests even when the bare request signals would otherwise be
    sparse enough for CKR2 to report ``not-needed`` (#1350).
    """
    if type(repair_context) is not RepairContext:
        raise TypeError("repair_context must be a RepairContext value")

    effective_request = _forced_material_request(request, repair_context)
    forced = effective_request is not request
    selection = select_coding_knowledge(effective_request, ())

    if selection.sufficiency_status is SufficiencyStatus.NOT_NEEDED:
        return LessonPreflightPlan(False, selection.reason_codes, RetrievalEscalation.NONE)
    if selection.recommended_escalation is RetrievalEscalation.KNOWN_REFERENCE:
        reason = (
            f"{repair_context.value}-known-reference-retrieval-required"
            if forced
            else "lesson-known-reference-retrieval-required"
        )
        return LessonPreflightPlan(True, (reason,), RetrievalEscalation.KNOWN_REFERENCE)
    reason = (
        f"{repair_context.value}-material-use-evaluation-required"
        if forced
        else "lesson-retrieval-required"
    )
    return LessonPreflightPlan(True, (reason,), RetrievalEscalation.FILTERED_DATA_SOURCE_QUERY)


def _lesson_is_eligible(lesson: LessonRecordEvidence) -> bool:
    return (
        not lesson.archived
        and lesson.status in _ALLOWED_STATUSES
        and lesson.surface_before_work
    )


def consume_lesson_preflight(
    request: CodingKnowledgeRequest,
    lessons: tuple[LessonRecordEvidence, ...] = (),
    *,
    retrieval_available: bool = True,
    repair_context: RepairContext = RepairContext.NONE,
    _ranked_order: tuple[str, ...] | None = None,
) -> LessonPreflightResult:
    return _consume_lesson_preflight(
        request, lessons, retrieval_available=retrieval_available,
        repair_context=repair_context, _ranked_order=_ranked_order,
    )


def _consume_lesson_preflight(
    request: CodingKnowledgeRequest,
    lessons: tuple[LessonRecordEvidence, ...],
    *,
    retrieval_available: bool = True,
    repair_context: RepairContext = RepairContext.NONE,
    _ranked_order: tuple[str, ...] | None = None,
    _agent_match_buckets: dict[str, tuple[int, tuple[str, ...]]] | None = None,
) -> LessonPreflightResult:
    """Normalize eligible lesson evidence and delegate selection to CKR2."""
    if type(request) is not CodingKnowledgeRequest:
        raise TypeError("request must be a CodingKnowledgeRequest")
    if type(lessons) is not tuple or any(type(item) is not LessonRecordEvidence for item in lessons):
        raise TypeError("lessons must be a tuple of LessonRecordEvidence values")
    if type(retrieval_available) is not bool:
        raise TypeError("retrieval_available must be bool")

    # A ranking plan may only describe the <=5 bounded lessons already read.
    # This check prevents missing, repeated or extra identity priority entries.
    if _ranked_order is not None and (
        type(_ranked_order) is not tuple
        or any(type(identity) is not str for identity in _ranked_order)
        or len(_ranked_order) != len({lesson.lesson_id for lesson in lessons})
        or set(_ranked_order) != {lesson.lesson_id for lesson in lessons}
    ):
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW,
            "upstream-ranking-order-mismatch",
            RetrievalEscalation.MANUAL_REVIEW,
            candidate_count=len(lessons),
        )

    plan = plan_lesson_preflight(request, repair_context=repair_context)
    effective_request = _forced_material_request(request, repair_context)
    if not plan.retrieval_required:
        selection = select_coding_knowledge(effective_request, ())
        return _from_selection(selection, (), 0)

    if not retrieval_available:
        if effective_request.specialized_knowledge_required is True:
            return _fallback(
                LessonRetrievalStatus.INSUFFICIENT,
                "lesson-retrieval-unavailable-specialized-knowledge-required",
                RetrievalEscalation.MANUAL_REVIEW,
            )
        return _fallback(
            LessonRetrievalStatus.UNAVAILABLE_SAFE_FALLBACK,
            "lesson-retrieval-unavailable-github-only-fallback",
            RetrievalEscalation.NONE,
        )

    # R1 (#2425): the budget counts DISTINCT lesson identities, matching the
    # bound and the selector. Identical or conflicting records of one identity
    # must reach the selector — which collapses identicals and fails closed
    # on conflicts — instead of being swallowed here as a budget failure.
    if len({lesson.lesson_id for lesson in lessons}) > MAX_LESSON_RECORDS:
        return _fallback(
            LessonRetrievalStatus.MANUAL_REVIEW,
            "lesson-candidate-budget-exceeded",
            RetrievalEscalation.MANUAL_REVIEW,
            candidate_count=len(lessons),
        )

    eligible: list[LessonRecordEvidence] = []
    ineligible_ids: set[str] = set()
    stale_or_conflicting = 0
    for lesson in lessons:
        if not _lesson_is_eligible(lesson):
            ineligible_ids.add(lesson.lesson_id)
            continue
        if lesson.currentness is not KnowledgeCurrentness.CURRENT or lesson.authority_conflict:
            stale_or_conflicting += 1
        eligible.append(lesson)

    candidates = tuple(_as_selection_candidate(item) for item in eligible)
    if _agent_match_buckets is not None:
        # This path is internal: only the source/packet verifier may construct
        # a match map. Dedup, currentness and provenance remain CKR2-owned.
        if _ranked_order is not None:
            raise ValueError("agent matches cannot override ranked order")
        selection = _select_coding_knowledge(
            effective_request, candidates, _ranked_order=None,
            _agent_match_buckets=_agent_match_buckets,
        )
    elif _ranked_order is None:
        selection = select_coding_knowledge(effective_request, candidates)
    else:
        # Eligibility may exclude some bounded lessons. Do not recompute
        # context scores when filtering their IDs from the original plan.
        eligible_ids = {item.lesson_id for item in eligible}
        if eligible_ids & ineligible_ids:
            # The order was chosen from the full pool. An eligible record
            # cannot inherit the rank of a conflicting ineligible record of
            # the same identity. Preserve the conflict before filtering.
            return _fallback(
                LessonRetrievalStatus.MANUAL_REVIEW,
                "duplicate-identity-conflict",
                RetrievalEscalation.MANUAL_REVIEW,
                candidate_count=len(lessons),
            )
        eligible_order = tuple(
            identity for identity in _ranked_order if identity in eligible_ids
        )
        selection = _select_coding_knowledge(
            effective_request, candidates, _ranked_order=eligible_order
        )
    return _from_selection(selection, tuple(eligible), stale_or_conflicting)


def plan_repair_retry_boundary(
    repair_context: RepairContext,
    prior_attempts: tuple[FailedRepairAttempt, ...] = (),
) -> RepairRetryBoundaryPlan:
    """Gate the next repository mutation on retry-specific CKR6 re-entry (#1510).

    Only the most recent failed attempt's own recorded re-entry outcome can
    admit the next mutation. A re-entry outcome recorded earlier in the same
    lineage, or omitted for the most recent attempt, never satisfies a later
    failed-attempt boundary -- each new failure re-opens the gate.
    """
    if type(repair_context) is not RepairContext:
        raise TypeError("repair_context must be a RepairContext value")
    if type(prior_attempts) is not tuple or any(
        type(item) is not FailedRepairAttempt for item in prior_attempts
    ):
        raise TypeError("prior_attempts must be a tuple of FailedRepairAttempt values")

    if repair_context is RepairContext.NONE or not prior_attempts:
        return RepairRetryBoundaryPlan(True, None, ("no-retry-boundary-applicable",))

    latest = prior_attempts[-1]
    if latest.retry_reentry_outcome is None:
        return RepairRetryBoundaryPlan(
            False,
            latest.attempt_id,
            ("retry-ckr6-reentry-required",),
        )
    return RepairRetryBoundaryPlan(
        True,
        None,
        (f"retry-ckr6-reentry-{latest.retry_reentry_outcome.value}",),
    )


def _as_selection_candidate(lesson: LessonRecordEvidence) -> CodingKnowledgeCandidate:
    """Project normalized evidence into the canonical advisory CKR2 candidate."""
    return CodingKnowledgeCandidate(
        knowledge_id=lesson.lesson_id,
        source_system="notion-lessons-learned",
        source_revision=lesson.source_revision,
        currentness=lesson.currentness,
        name=lesson.title,
        ecosystem=lesson.ecosystem,
        library_name=lesson.library_name,
        capability_kind=lesson.capability_kind,
        keywords=lesson.keywords,
        use_when=(lesson.what_to_do_next_time, lesson.guardrail),
        avoid_when=(),
        canonical_github_refs=lesson.canonical_github_refs,
        evidence_refs=lesson.evidence_refs,
        authority_conflict=lesson.authority_conflict,
        applicability_cases=lesson.applicability_cases,
        applicability_mode=lesson.applicability_mode,
    )


def _from_selection(
    selection: CodingKnowledgeSelectionResult,
    eligible: tuple[LessonRecordEvidence, ...],
    stale_or_conflicting_count: int,
) -> LessonPreflightResult:
    status = {
        SufficiencyStatus.NOT_NEEDED: LessonRetrievalStatus.NOT_NEEDED,
        SufficiencyStatus.SUFFICIENT: LessonRetrievalStatus.SUFFICIENT,
        SufficiencyStatus.INSUFFICIENT: LessonRetrievalStatus.INSUFFICIENT,
        SufficiencyStatus.MANUAL_REVIEW: LessonRetrievalStatus.MANUAL_REVIEW,
    }[selection.sufficiency_status]
    return LessonPreflightResult(
        lesson_retrieval_status=status,
        candidate_count=selection.candidate_count,
        selected_count=selection.selected_count,
        selected_lesson_ids=selection.knowledge_refs,
        selection_reason_codes=selection.reason_codes,
        canonical_github_refs=selection.canonical_github_refs,
        knowledge_refs=selection.knowledge_refs,
        stale_or_conflicting_count=stale_or_conflicting_count,
        retrieval_escalation=selection.recommended_escalation,
        source_authority="advisory-only",
        handoff_projection=selection.to_handoff_projection(),
        rejected_candidate_provenance=_rejected_candidate_provenance(selection, eligible),
        selection=selection,
    )



def _rejected_candidate_provenance(
    selection: CodingKnowledgeSelectionResult,
    eligible: tuple[LessonRecordEvidence, ...],
) -> tuple[dict[str, str], ...]:
    """Project finite sanitized identity/currentness for candidates CKR2 rejected."""
    if selection.sufficiency_status not in (
        SufficiencyStatus.INSUFFICIENT,
        SufficiencyStatus.MANUAL_REVIEW,
    ):
        return ()
    return tuple(
        {
            "lesson_id": lesson.lesson_id,
            "source_revision": lesson.source_revision,
            "currentness": lesson.currentness.value,
            "provenance": "canonical-github-ref-present"
            if lesson.canonical_github_refs
            else "canonical-github-ref-missing-or-rejected",
        }
        for lesson in eligible[:MAX_LESSON_RECORDS]
    )


def _fallback(
    status: LessonRetrievalStatus,
    reason: str,
    escalation: RetrievalEscalation,
    *,
    candidate_count: int = 0,
) -> LessonPreflightResult:
    stop_conditions = []
    if status in {LessonRetrievalStatus.INSUFFICIENT, LessonRetrievalStatus.MANUAL_REVIEW}:
        stop_conditions = [f"coding-knowledge:{reason}"]
    return LessonPreflightResult(
        lesson_retrieval_status=status,
        candidate_count=candidate_count,
        selected_count=0,
        selected_lesson_ids=(),
        selection_reason_codes=(reason,),
        canonical_github_refs=(),
        knowledge_refs=(),
        stale_or_conflicting_count=0,
        retrieval_escalation=escalation,
        source_authority="advisory-only",
        handoff_projection={
            "known_facts": [f"coding-knowledge-sufficiency:{status.value}"],
            "prior_decisions": [],
            "allowed_inspect_first": [],
            "stop_conditions": stop_conditions,
        },
    )


def _text(value: object, name: str, *, max_chars: int = 512) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be non-empty")
    if len(value) > max_chars:
        raise ValueError(f"{name} is oversized")


def _items(value: object, name: str) -> None:
    if type(value) is not tuple:
        raise TypeError(f"{name} must be a tuple")
    if len(value) > 20:
        raise ValueError(f"{name} is oversized")
    for item in value:
        _text(item, name)
