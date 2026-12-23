"""Finite CKR11 Lessons Learned retrieval orchestration (#2141).

This module makes CKR2's existing retrieval ledger executable without creating a
second selector, Notion client, credential path, or authority model.  It reuses
the existing CKR11 query/normalization helpers and the injected read-only
executor.  For Lessons Learned, the final provider-side broadening remains
strictly inside the canonical Lessons Learned data source; it never performs an
unbounded raw Notion workspace scan.
"""

from __future__ import annotations

from dataclasses import replace
from collections import Counter
import os
import re
from typing import Any, Callable, Mapping

from .coding_knowledge_selection import (
    CodingKnowledgeRequest,
    RetrievalEscalation,
    select_coding_knowledge,
    _match_candidate,
    _request_applicability_signals,
)
from .lesson_activation_bridge import (
    MAX_RETRIEVAL_PAGES,
    MAX_RETRIEVAL_ROWS,
    _IDENTITY_MISMATCH_MESSAGE,
    _ROW_BOUND_MESSAGE,
    LessonActivationError,
    NOT_EVALUATED,
    SelectionBasis,
    _applicability_refused_identity,
    _continuation_cursor,
    _bound_relevant_lessons_with_order,
    _extract_bounded_rows,
    _require_known_identity,
    _without_refused_applicability,
    build_filtered_query,
    build_known_reference_query,
    describe_selection_basis,
    known_lesson_numbers,
    normalize_lesson_row,
)
from .lesson_preflight import (
    MAX_LESSON_RECORDS,
    LessonPreflightResult,
    LessonRecordEvidence,
    LessonRetrievalStatus,
    consume_lesson_preflight,
    plan_lesson_preflight,
    _fallback,
    _as_selection_candidate,
)
from .semantic_lesson_vectors import (
    LoopbackOllamaEmbeddings,
    find_real_lesson_vectors,
)

ReadExecutor = Callable[[Mapping[str, Any]], Mapping[str, Any]]

# The only reason code a complete, independent CKR6 relevance assessment emits
# when a complete canonical snapshot contains no applicable lesson (#4254).
# Trusted consumers (bridge, model gateway) admit an assessment-required
# ``not-needed`` only when it carries exactly this code, no selection, and no
# explicit lesson requirement. A zero-read ``not-needed`` never carries it.
COMPLETE_ASSESSMENT_NOT_NEEDED_REASON = "no-applicable-lesson-after-complete-snapshot"


def lessons_explicitly_required(request: CodingKnowledgeRequest) -> bool:
    """Whether the request names lessons/libraries a negative result cannot dismiss.

    A known lesson reference or an explicitly required library is a concrete
    requirement. An empty or non-matching snapshot leaves it unsatisfied, so
    such a request can never resolve to an evidence-backed ``not-needed``.
    """
    return bool(request.known_knowledge_refs or request.library_hints)


def is_complete_assessment_not_needed(
    status: object, reason_codes: object, selected_lesson_ids: object,
) -> bool:
    """Exact shape of a completed independent assessment with no applicable lesson."""
    return (
        status in (LessonRetrievalStatus.NOT_NEEDED, LessonRetrievalStatus.NOT_NEEDED.value)
        and isinstance(reason_codes, (list, tuple))
        and tuple(reason_codes) == (COMPLETE_ASSESSMENT_NOT_NEEDED_REASON,)
        and isinstance(selected_lesson_ids, (list, tuple))
        and len(selected_lesson_ids) == 0
    )


# A large generic-only tie is not evidence that any of the finalists are
# genuinely applicable to the task. Preserve the existing tie diagnostics but
# require manual adjudication instead of admitting a lexical-cut result.
# This does not change the CKR2 candidate/selection budgets or direct callers.
_GENERIC_TIE_UNVERIFIED = "generic-relevance-unverified"


def _abstain_on_generic_tie(
    result: LessonPreflightResult, basis: SelectionBasis,
    canonical_rule_refs: tuple[str, ...],
) -> LessonPreflightResult:
    if (
        basis.basis != "generic-tie-lexical-cut"
        or result.lesson_retrieval_status is not LessonRetrievalStatus.SUFFICIENT
    ):
        return result
    # Drop lesson-owned references with the unreviewed selection. Keep the
    # caller's independent canonical rules available for the manual review.
    canonical_rule_refs = tuple(sorted(set(canonical_rule_refs)))
    return replace(
        result,
        lesson_retrieval_status=LessonRetrievalStatus.MANUAL_REVIEW,
        selected_count=0,
        selected_lesson_ids=(),
        selection_reason_codes=(_GENERIC_TIE_UNVERIFIED,),
        canonical_github_refs=canonical_rule_refs,
        knowledge_refs=(),
        retrieval_escalation=RetrievalEscalation.MANUAL_REVIEW,
        handoff_projection={
            "known_facts": ["coding-knowledge-sufficiency:manual-review"],
            "prior_decisions": [],
            "allowed_inspect_first": list(canonical_rule_refs),
            "stop_conditions": ["coding-knowledge:" + _GENERIC_TIE_UNVERIFIED],
        },
        selection=None,
    )


_EXECUTABLE_STEPS = (
    RetrievalEscalation.KNOWN_REFERENCE,
    RetrievalEscalation.FILTERED_DATA_SOURCE_QUERY,
    RetrievalEscalation.EXACT_NARROW_LOOKUP,
    RetrievalEscalation.WORKSPACE_SEARCH,
)
MAX_ESCALATION_STEPS = len(_EXECUTABLE_STEPS)
# Shared ceiling across the optional known-reference read and complete snapshot.
# Retained as part of the public bound contract.
MAX_PREFLIGHT_READS = 32
# Complete bounded snapshot bounds (CKR11 retrieval completeness replacement).
# The canonical read-only Notion adapter already bounds page_size at 100
# (_MAX_PAGE_SIZE), so one snapshot page asks for 100 rows. A snapshot is
# complete only when the provider reports has_more false within
# SNAPSHOT_MAX_PAGES pages and SNAPSHOT_MAX_ROWS rows; anything oversized,
# incomplete, or malformed fails closed with the existing reason codes and
# admits nothing.
SNAPSHOT_PAGE_SIZE = 100
SNAPSHOT_MAX_PAGES = MAX_PREFLIGHT_READS  # One budget; no separate five-page ceiling.
SNAPSHOT_MAX_ROWS = SNAPSHOT_PAGE_SIZE * SNAPSHOT_MAX_PAGES
_READ_BUDGET_MESSAGE = "preflight read budget exceeded"
_SANITIZED_PROVIDER_REASON_RE = re.compile(r"^notion-[a-z0-9-]{1,72}$")


# This is intentionally a closed vocabulary. Raw exception text (including
# provider-controlled payloads) is never a diagnostic value.
_INCOMPLETE_REASON_CODES = {
    _ROW_BOUND_MESSAGE: "row-bound-exceeded",
    _IDENTITY_MISMATCH_MESSAGE: "known-reference-identity-mismatch",
    "paginated retrieval exceeded page bound": "page-bound-exceeded",
    "paginated retrieval missing next cursor": "missing-cursor",
    "repeated pagination cursor": "repeated-cursor",
    "read executor must return a mapping": "malformed-page",
    "read executor result is missing 'results'": "malformed-page",
    "read executor result contains non-mapping items": "malformed-page",
    "read executor result is missing 'has_more'": "malformed-pagination",
    "read executor returned a non-boolean has_more": "malformed-pagination",
    "read executor returned a malformed next_cursor": "malformed-pagination",
    _READ_BUDGET_MESSAGE: "read-budget-exceeded",
}


# Adapter-projected provider pagination failures carry the same incomplete
# classification as a direct-executor pagination failure (#4016 R-1): the
# composition projects a missing/malformed ``has_more`` into a finite
# provider code, and the retrieval result records the existing CKR11 reason
# instead of leaving the failure without an incomplete classification.
_NOTION_INCOMPLETE_REASON_CODES = {
    "notion-malformed-pagination": "malformed-pagination",
}


def _sanitized_read_failure_reason(exc: BaseException) -> str:
    """Keep only finite provider reason codes; never expose raw exception text."""

    if isinstance(exc, LessonActivationError):
        # Incomplete provider pagination is STOP evidence, not a candidate set.
        return "lesson-read-incomplete"
    if isinstance(exc, TimeoutError):
        return "lesson-read-timeout"
    if isinstance(exc, ConnectionError):
        return "lesson-read-connection-error"
    message = str(exc)
    if _SANITIZED_PROVIDER_REASON_RE.fullmatch(message):
        return message
    return "lesson-read-runtime-error"


def _unavailable_result(
    request: CodingKnowledgeRequest,
    exc: BaseException,
) -> LessonPreflightResult:
    result = consume_lesson_preflight(request, (), retrieval_available=False)
    reason = _sanitized_read_failure_reason(exc)
    if reason in result.selection_reason_codes:
        return result
    return replace(
        result,
        selection_reason_codes=result.selection_reason_codes + (reason,),
    )


def record_retrieval_attempt(
    request: CodingKnowledgeRequest,
    step: RetrievalEscalation,
) -> CodingKnowledgeRequest:
    """Return an immutable request copy recording one retrieval actually run."""
    if type(request) is not CodingKnowledgeRequest:
        raise TypeError("request must be a CodingKnowledgeRequest")
    if type(step) is not RetrievalEscalation:
        raise TypeError("step must be a RetrievalEscalation")
    if step not in _EXECUTABLE_STEPS:
        raise ValueError("only executable retrieval steps may be recorded")
    if step in request.attempted_retrieval:
        raise ValueError("retrieval step was already attempted")
    return replace(
        request,
        attempted_retrieval=request.attempted_retrieval + (step,),
    )


def build_escalation_query(
    request: CodingKnowledgeRequest,
    step: RetrievalEscalation,
) -> dict[str, Any]:
    """Build one distinct bounded provider query for the CKR2 escalation step."""
    if type(request) is not CodingKnowledgeRequest:
        raise TypeError("request must be a CodingKnowledgeRequest")
    if type(step) is not RetrievalEscalation:
        raise TypeError("step must be a RetrievalEscalation")

    if step is RetrievalEscalation.KNOWN_REFERENCE:
        return build_known_reference_query(request.known_knowledge_refs)

    if step is RetrievalEscalation.FILTERED_DATA_SOURCE_QUERY:
        query = build_filtered_query(request)
        # CKR2 explicitly recognizes the "ckr6 mutation boundary" capability
        # and requires BOTH "ckr6" and "mutation" in lesson-owned guidance.
        # Its existing provider vocabulary maps that exact hint to Area=Testing.
        # Do not widen this first lookup with generic Python -> Automation /
        # Dashboard OR branches: that 25-row union was incomplete in the
        # 2026-11-15 live request (#3989). Query the controlled Testing area
        # first; if no qualifying lesson is found CKR2's existing escalation
        # ledger still handles subsequent lookups. All pagination and row caps
        # remain unchanged, including STOP when Testing itself overflows.
        hints = {item.strip().casefold() for item in request.capability_keywords}
        if "ckr6 mutation boundary" in hints:
            filters = query.get("filter")
            clauses = filters.get("and") if isinstance(filters, dict) else None
            if isinstance(clauses, list) and clauses:
                relevance = clauses[-1]
                testing = {"property": "Area", "select": {"equals": "Testing"}}
                if (
                    isinstance(relevance, dict)
                    and isinstance(relevance.get("or"), list)
                    and testing in relevance["or"]
                ):
                    query["filter"] = {"and": [*clauses[:-1], testing]}
        return query

    if step is RetrievalEscalation.EXACT_NARROW_LOOKUP:
        query = build_filtered_query(request)
        filter_value = query.get("filter")
        if isinstance(filter_value, dict):
            clauses = filter_value.get("and")
            if isinstance(clauses, list) and clauses:
                last = clauses[-1]
                if isinstance(last, dict):
                    alternatives = last.get("or")
                    if isinstance(alternatives, list) and alternatives:
                        # #2140 already orders clauses deterministically.  Use
                        # the first exact controlled-property clause rather than
                        # repeating the broader OR query.
                        narrowed = list(clauses)
                        narrowed[-1] = alternatives[0]
                        # The CKR6-specific first query already searched Testing.
                        # The second finite lookup must cover remaining controlled
                        # relevance clauses, not repeat the same Testing area.
                        # Preserve the existing 5-row and complete-cursor bounds.
                        hints = {
                            item.strip().casefold()
                            for item in request.capability_keywords
                        }
                        testing = {"property": "Area", "select": {"equals": "Testing"}}
                        remaining = [
                            clause for clause in alternatives if clause != testing
                        ]
                        if (
                            "ckr6 mutation boundary" in hints
                            and testing in alternatives
                            and remaining
                        ):
                            narrowed[-1] = (
                                remaining[0]
                                if len(remaining) == 1
                                else {"or": remaining}
                            )
                        query["filter"] = {"and": narrowed}
                        query["page_size"] = MAX_LESSON_RECORDS
                        return query

        # Sparse forced-material requests can legitimately have no mapped
        # relevance clause.  The exact fallback searches the controlled title
        # for the exact task reference rather than reissuing the filtered read.
        broad_request = replace(
            request,
            ecosystem_hints=(),
            language_hints=(),
            library_hints=(),
            capability_keywords=(),
            target_path_hints=(),
            known_knowledge_refs=(),
        )
        query = build_filtered_query(broad_request)
        query["filter"]["and"].append(
            {
                "property": "Lesson Learned",
                "title": {"contains": request.task_reference},
            }
        )
        query["page_size"] = MAX_LESSON_RECORDS
        return query

    if step is RetrievalEscalation.WORKSPACE_SEARCH:
        # CKR2's last bounded search slot is realized conservatively for the
        # Lessons Learned provider by broadening only inside the canonical data
        # source.  A raw workspace-wide Notion search would create the second
        # retrieval mechanism explicitly excluded by #2141.
        broad_request = replace(
            request,
            ecosystem_hints=(),
            language_hints=(),
            library_hints=(),
            capability_keywords=(),
            target_path_hints=(),
            known_knowledge_refs=(),
        )
        query = build_filtered_query(broad_request)
        # The canonical snapshot query reads at the adapter's maximum page
        # size; completeness is enforced by the cursor chain, not the window.
        query["page_size"] = SNAPSHOT_PAGE_SIZE
        return query

    raise ValueError("manual-review and none do not execute provider queries")


def _finite_terminal_page_signature(
    raw: object, *, page_size: int
) -> dict[str, object] | None:
    """Classify finite, provider-response-only page metadata (#4011).

    Buckets are relative to the regime's page size: the legacy 25-row
    vocabulary for read_sequence, the 100-row snapshot bound for
    read_snapshot. A normal 100-row snapshot page is '100', not 'over-25',
    so it can no longer be confused with an oversized page.
    """
    if not isinstance(raw, Mapping):
        return None
    results = raw.get("results")
    if isinstance(results, list):
        bucket = (
            f"0-{page_size - 1}" if len(results) < page_size
            else str(page_size) if len(results) == page_size
            else f"over-{page_size}"
        )
    else:
        bucket = "unobserved"
    # Missing metadata is invalid, just like a non-boolean completion flag.
    has_more = raw.get("has_more")
    cursor = raw.get("next_cursor")
    return {
        "terminal_page_row_count_bucket": bucket,
        "terminal_page_has_more": (
            "true" if has_more is True
            else "false" if has_more is False
            else "invalid"
        ),
        "terminal_page_cursor_present": (
            isinstance(cursor, str) and bool(cursor.strip())
        ),
    }


def _relevance_miss_counters(
    request: CodingKnowledgeRequest,
    lessons: list[LessonRecordEvidence],
) -> dict[str, int]:
    """Count unmatched controlled signals without exposing any lesson text.

    These observational counters never affect relevance, sufficiency,
    admission, retrieval budgets, or trusted result comments.
    """
    normalize = lambda value: value.strip().casefold()
    ecosystems = {normalize(value) for value in request.ecosystem_hints + request.language_hints}
    capabilities = {normalize(value) for value in request.capability_keywords}
    libraries = {normalize(value) for value in request.library_hints}
    paths = tuple(normalize(value) for value in request.target_path_hints)
    ecosystem_rows = capability_rows = library_rows = path_rows = 0
    available_library_names = set()
    for lesson in lessons:
        title = normalize(lesson.title)
        library = normalize(lesson.library_name) if lesson.library_name else ""
        available_library_names.add(title)
        if library:
            available_library_names.add(library)
        ecosystem_rows += int(normalize(lesson.ecosystem) in ecosystems)
        candidate_capabilities = {normalize(lesson.capability_kind)} | {
            normalize(value) for value in lesson.keywords
        }
        capability_rows += int(bool(capabilities & candidate_capabilities))
        library_rows += int(title in libraries or library in libraries)
        path_rows += int(bool(library and any(library in path for path in paths)))
    return {
        "miss_ecosystem_rows": ecosystem_rows,
        "miss_capability_rows": capability_rows,
        "miss_exact_library_rows": library_rows,
        "miss_target_path_rows": path_rows,
        "miss_library_hints_not_named": len(libraries - available_library_names),
    }


def _rank_ckr2_finalists_by_semantics(
    request: CodingKnowledgeRequest,
    bounded: tuple[LessonRecordEvidence, ...],
    rank_order: tuple[str, ...],
    leads: tuple,
) -> tuple[str, ...]:
    """Reorder ONLY already-bounded CKR2 matches, within their own relevance bucket.

    Vector leads never create candidates, raise a lexical match's bucket,
    bypass a CKR2 veto, or change the five-identity budget. An unscored
    identity retains its original relative priority.
    """
    revisions = {lesson.lesson_id: lesson.source_revision for lesson in bounded}
    scores = {
        lead.lesson_id: lead.similarity
        for lead in leads
        if revisions.get(lead.lesson_id) == lead.source_revision
    }
    if not scores:
        return rank_order
    signals = _request_applicability_signals(request)
    buckets = {
        lesson.lesson_id: _match_candidate(
            request, _as_selection_candidate(lesson), _request_signals=signals,
        )[0]
        for lesson in bounded
    }
    original = {identity: index for index, identity in enumerate(rank_order)}
    return tuple(sorted(
        rank_order,
        key=lambda identity: (
            -buckets[identity], -scores.get(identity, -2.0), original[identity],
        ),
    ))


def _owner_configured_vector_runtime() -> LoopbackOllamaEmbeddings:
    """Configuration is untrusted; the embedder verifies root host approval."""
    return LoopbackOllamaEmbeddings(
        model=os.environ.get("AGENT_OS_CKR11_VECTOR_MODEL", ""),
        dimensions=int(os.environ.get("AGENT_OS_CKR11_VECTOR_DIMENSIONS", "")),
        port=int(os.environ.get("AGENT_OS_CKR11_VECTOR_PORT", "11434")),
        timeout_seconds=float(os.environ.get("AGENT_OS_CKR11_VECTOR_TIMEOUT", "20")),
    )


def orchestrate_lesson_retrieval(
    request: CodingKnowledgeRequest,
    *,
    execute_read: ReadExecutor | None,
    independent_assessment: bool = False,
) -> LessonPreflightResult:
    """Walk CKR2's bounded retrieval ledger with optional independent assessment."""
    if type(independent_assessment) is not bool:
        raise TypeError("independent_assessment must be a bool")
    plan = plan_lesson_preflight(request)
    if not plan.retrieval_required:
        return consume_lesson_preflight(request, ())
    if execute_read is None:
        return consume_lesson_preflight(request, (), retrieval_available=False)

    current_request = request
    accumulated: dict[LessonRecordEvidence, None] = {}
    refused_applicability: set[str] = set()
    observed_rows = 0
    normalized_rows = 0
    skipped = Counter()
    read_count = 0
    incomplete_reason_code: str | None = None
    terminal_query_bucket = "unobserved"
    terminal_page_signature: dict[str, object] | None = None
    semantic_state = "disabled"
    semantic_lead_count = 0
    semantic_finalist_overlap = 0

    def with_diagnostics(
        value: LessonPreflightResult, basis: SelectionBasis
    ) -> LessonPreflightResult:
        # Only finite counts and static normalization reason names; no raw rows.
        diagnostics = {
            "read_count": read_count,
            "observed_rows": observed_rows,
            "normalized_rows": normalized_rows,
            "skipped_rows": sum(skipped.values()),
            "missing_identity_rows": skipped["missing-stable-identity"],
            "missing_revision_rows": skipped["missing-verified-revision"],
            "missing_source_guidance_rows": skipped["missing-activation-guidance"],
            "ambiguous_metadata_rows": sum(count for reason, count in skipped.items() if reason.startswith("ambiguous-")),
            # Complete skip accounting: every normalization skip reason, named.
            # Without this, reasons outside the four legacy buckets (e.g.
            # "oversized-or-malformed-field") vanish from diagnostics while
            # skipped_rows still counts them.
            "skip_reasons": {reason: skipped[reason] for reason in sorted(skipped)},
            "candidate_count": value.candidate_count,
            "semantic_state": semantic_state,
            "semantic_lead_count": semantic_lead_count,
            "semantic_finalist_overlap": semantic_finalist_overlap,
        }
        # Record how the lessons were evaluated; never echo provider text.
        diagnostics["selection_basis"] = basis.basis
        diagnostics["best_bucket_tied_identities"] = basis.tied_identities
        if basis.basis == "no-relevant-signal":
            diagnostics.update(_relevance_miss_counters(current_request, tuple(accumulated)))
        if incomplete_reason_code is not None:
            diagnostics["incomplete_reason_code"] = incomplete_reason_code
            diagnostics["terminal_query_bucket"] = terminal_query_bucket
            if terminal_page_signature is not None:
                diagnostics.update(terminal_page_signature)
        return replace(value, retrieval_diagnostics=diagnostics)

    def read_page(query, cursor, *, route: str, page_size: int):
        nonlocal read_count, terminal_query_bucket, terminal_page_signature
        if read_count >= MAX_PREFLIGHT_READS:
            raise LessonActivationError(_READ_BUDGET_MESSAGE)
        page_query = query if cursor is None else {**query, "start_cursor": cursor}
        # Count dispatch, including an adapter exception, and never reuse an
        # earlier page's signature if the current call fails.
        terminal_query_bucket = route
        terminal_page_signature = None
        read_count += 1
        raw = execute_read(page_query)
        terminal_page_signature = _finite_terminal_page_signature(raw, page_size=page_size)
        return raw

    def read_known_reference(query: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        # One bounded sequence: at most MAX_RETRIEVAL_PAGES pages and
        # MAX_RETRIEVAL_ROWS rows, following cursors as before (#3973).
        rows: list[Mapping[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str | None] = set()
        for _page_index in range(MAX_RETRIEVAL_PAGES):
            if cursor in seen_cursors:
                raise LessonActivationError("repeated pagination cursor")
            seen_cursors.add(cursor)
            raw = read_page(query, cursor, route="known-reference", page_size=MAX_RETRIEVAL_ROWS)
            page_rows = _extract_bounded_rows(raw)
            # Reject an oversized supplied page instead of truncating it.
            if len(raw["results"]) > MAX_RETRIEVAL_ROWS - len(rows):
                raise LessonActivationError(_ROW_BOUND_MESSAGE)
            rows.extend(page_rows)
            cursor = _continuation_cursor(raw, at_row_bound=len(rows) >= MAX_RETRIEVAL_ROWS)
            if cursor is None:
                return rows
        raise LessonActivationError("paginated retrieval exceeded page bound")

    def read_snapshot(query: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        # One complete bounded snapshot of the canonical data source. Only a
        # complete snapshot is returned; a partial one never reaches
        # normalization, the CKR2 bound, or selection. Cursor discipline and
        # the shared read budget are unchanged from read_known_reference. The
        # snapshot's page bound equals MAX_PREFLIGHT_READS, so reads already
        # spent on a known-reference lookup reduce the pages left here: a large
        # catalogue then stops as read-budget-exceeded, not page-bound-exceeded.
        # Both fail closed.
        rows: list[Mapping[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str | None] = set()
        for _page_index in range(SNAPSHOT_MAX_PAGES):
            if cursor in seen_cursors:
                raise LessonActivationError("repeated pagination cursor")
            seen_cursors.add(cursor)
            raw = read_page(query, cursor, route="workspace", page_size=SNAPSHOT_PAGE_SIZE)
            if not isinstance(raw, Mapping):
                raise LessonActivationError("read executor must return a mapping")
            results = raw.get("results")
            if not isinstance(results, list):
                raise LessonActivationError("read executor result is missing 'results'")
            # Reject an oversized supplied page instead of truncating it.
            if len(results) > SNAPSHOT_PAGE_SIZE:
                raise LessonActivationError(_ROW_BOUND_MESSAGE)
            # A page is admitted only whole: any non-mapping item makes the
            # page malformed, never silently filtered.
            if not all(isinstance(item, Mapping) for item in results):
                raise LessonActivationError(
                    "read executor result contains non-mapping items"
                )
            rows.extend(results)
            cursor = _continuation_cursor(raw, at_row_bound=len(rows) >= SNAPSHOT_MAX_ROWS)
            if cursor is None:
                return rows
        raise LessonActivationError("paginated retrieval exceeded page bound")

    def accumulate(
        rows: list[Mapping[str, Any]], *, expected_numbers: tuple[int, ...] = (),
    ) -> None:
        # R1 (#2425): accumulate keyed by full record equality, unchanged.
        nonlocal observed_rows, normalized_rows
        observed_rows += len(rows)
        for row in rows:
            # Invalid rows must not crash a fully retrieved corpus or leak
            # unchecked candidates into CKR2.
            try:
                normalized = normalize_lesson_row(row)
            except (TypeError, ValueError):
                skipped["oversized-or-malformed-field"] += 1
                continue
            if isinstance(normalized, LessonRecordEvidence):
                _require_known_identity(normalized.lesson_id, expected_numbers)
                normalized_rows += 1
                # Preserve first-observed order and distinct conflicting records.
                accumulated.setdefault(normalized, None)
            else:
                skipped[normalized.reason] += 1
                if (identity := _applicability_refused_identity(normalized)) is not None:
                    _require_known_identity(identity, expected_numbers)
                    refused_applicability.add(identity)

    try:
        known_numbers = known_lesson_numbers(request.known_knowledge_refs)
        if known_numbers and plan.recommended_escalation is RetrievalEscalation.KNOWN_REFERENCE:
            # Explicitly referenced lessons keep their exact identity lookup:
            # bounded by the number of referenced IDs, complete by identity.
            known_query = build_known_reference_query(request.known_knowledge_refs)
            accumulate(read_known_reference(known_query), expected_numbers=known_numbers)
            current_request = record_retrieval_attempt(
                current_request, RetrievalEscalation.KNOWN_REFERENCE
            )
            usable = _without_refused_applicability(tuple(accumulated), refused_applicability)
            bounded, rank_order = _bound_relevant_lessons_with_order(
                current_request, usable
            )
            result = consume_lesson_preflight(
                current_request, bounded, _ranked_order=rank_order
            )
            if result.lesson_retrieval_status is not LessonRetrievalStatus.INSUFFICIENT:
                return with_diagnostics(
                    result,
                    describe_selection_basis(
                        current_request, usable, identity_route=True
                    ),
                )
        if RetrievalEscalation.WORKSPACE_SEARCH in current_request.attempted_retrieval:
            # A prior attempt is not evidence we can reuse, and the bounded
            # caller ledger forbids a second dispatch of the same route.
            return with_diagnostics(
                consume_lesson_preflight(current_request, (), retrieval_available=False),
                NOT_EVALUATED,
            )
        # Relevance retrieval is one complete bounded snapshot of the
        # canonical data source, replacing the fragmented filtered/exact/
        # workspace cascade: normalization, dedup, the CKR2 bound and
        # selection all see the same complete corpus.
        snapshot_query = build_escalation_query(
            current_request, RetrievalEscalation.WORKSPACE_SEARCH
        )
        snapshot_rows = read_snapshot(snapshot_query)
        current_request = record_retrieval_attempt(
            current_request, RetrievalEscalation.WORKSPACE_SEARCH
        )
    except (ConnectionError, TimeoutError, RuntimeError, LessonActivationError) as exc:
        # No partial page population may reach CKR2 or admit a repair.
        if isinstance(exc, LessonActivationError):
            incomplete_reason_code = _INCOMPLETE_REASON_CODES.get(
                str(exc), "unknown-incomplete"
            )
        elif str(exc) in _NOTION_INCOMPLETE_REASON_CODES:
            incomplete_reason_code = _NOTION_INCOMPLETE_REASON_CODES[str(exc)]
        # Retrieval could not complete: selection was not evaluated. The
        # separate reason codes above/below are preserved unchanged.
        return with_diagnostics(_unavailable_result(current_request, exc), NOT_EVALUATED)

    accumulate(snapshot_rows)
    usable = _without_refused_applicability(tuple(accumulated), refused_applicability)
    bounded, rank_order = _bound_relevant_lessons_with_order(
        current_request, usable
    )
    result = consume_lesson_preflight(
        current_request, bounded, _ranked_order=rank_order
    )

    # A complete canonical snapshot is required, but the embedding request
    # contains ONLY already-bounded, CKR2-sufficient finalists. Semantic-only
    # lessons cannot be admitted by this tie-breaker. An environment switch
    # is not embedding-host approval: the engine verifies host ownership.
    if (
        os.environ.get("AGENT_OS_CKR11_VECTOR_MODE") == "on"
        and not current_request.known_knowledge_refs
        and result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    ):
        try:
            runtime = _owner_configured_vector_runtime()
            leads = find_real_lesson_vectors(
                current_request, bounded, complete_snapshot=True,
                embed_local=runtime, dimensions=runtime.dimensions,
            )
            semantic_lead_count = len(leads)
            finalist_revisions = {
                lesson.lesson_id: lesson.source_revision for lesson in bounded
            }
            semantic_finalist_overlap = sum(
                finalist_revisions.get(lead.lesson_id) == lead.source_revision
                for lead in leads
            )
            proposed = _rank_ckr2_finalists_by_semantics(
                current_request, bounded, rank_order, leads,
            )
            semantic_state = "scored"
            if proposed != rank_order:
                candidate_result = consume_lesson_preflight(
                    current_request, bounded, _ranked_order=proposed,
                )
                # No semantic downgrade, upgrade, bypass, or new authority.
                # CKR2 must independently return sufficient both ways.
                if (
                    result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
                    and candidate_result.lesson_retrieval_status
                    is LessonRetrievalStatus.SUFFICIENT
                ):
                    result = candidate_result
                    semantic_state = "reranked"
        except (ValueError, TypeError, OverflowError):
            # Malformed config, missing approval, unavailable model or an
            # untrusted embedding result cannot influence CKR2 selection.
            # Never copy private exception text into public diagnostics.
            semantic_state = "unavailable"
    if result.lesson_retrieval_status is LessonRetrievalStatus.INSUFFICIENT:
        # A complete snapshot leaves no further retrieval step: the honest
        # next recommendation is manual review, not a cascade re-read.
        result = replace(result, retrieval_escalation=RetrievalEscalation.MANUAL_REVIEW)
    basis = describe_selection_basis(
        current_request, usable, identity_route=False
    )
    trusted_signals = bool(
        current_request.ecosystem_hints or current_request.language_hints
        or current_request.library_hints or current_request.capability_keywords
        or current_request.target_path_hints or current_request.structural_findings
    )
    if (
        independent_assessment
        and result.lesson_retrieval_status is LessonRetrievalStatus.INSUFFICIENT
        and result.selection_reason_codes == ("no-relevant-candidate",)
        and basis.basis == "no-relevant-signal"
        and not skipped and not refused_applicability
        # A known lesson reference or explicitly required library cannot be
        # dismissed by an empty canonical snapshot; it stays unsatisfied.
        and not lessons_explicitly_required(current_request)
        and (not snapshot_rows or trusted_signals)
    ):
        result = _fallback(
            LessonRetrievalStatus.NOT_NEEDED,
            COMPLETE_ASSESSMENT_NOT_NEEDED_REASON,
            RetrievalEscalation.NONE,
            candidate_count=result.candidate_count,
        )
        refs = tuple(sorted(set(current_request.canonical_rule_refs)))
        result = replace(result, canonical_github_refs=refs,
                         handoff_projection={**result.handoff_projection,
                                             "allowed_inspect_first": list(refs)})
    return with_diagnostics(
        _abstain_on_generic_tie(result, basis, current_request.canonical_rule_refs),
        basis,
    )


__all__ = [
    "COMPLETE_ASSESSMENT_NOT_NEEDED_REASON",
    "MAX_ESCALATION_STEPS",
    "MAX_PREFLIGHT_READS",
    "build_escalation_query",
    "is_complete_assessment_not_needed",
    "lessons_explicitly_required",
    "orchestrate_lesson_retrieval",
    "record_retrieval_attempt",
]

