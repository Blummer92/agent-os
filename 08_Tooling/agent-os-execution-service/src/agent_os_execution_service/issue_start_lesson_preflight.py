"""Machine-consumable issue-start CKR6 preflight for ChatGPT Agent OS missions (#2247).

This is an additive execution-interface seam over the existing CKR6/CKR11
retrieval path. It creates no lesson selector, Notion client, authority model,
or repository-write authority.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from scripts.agent_os_execution_interface.repository_identity import is_repository_name

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest,
    StructuralFinding,
)
from agent_memory_context_manager.lesson_activation_bridge import (
    SELECTION_BASIS_VALUES,
    LessonActivationSkip,
    LessonRecordEvidence,
    known_lesson_numbers,
    normalize_lesson_row,
)
from agent_memory_context_manager.lesson_preflight import MAX_LESSON_RECORDS, LessonRetrievalStatus
# Single source of truth for the canonical activatable-status rule; the
# diagnostic projection must never define its own copy of this vocabulary.
from agent_memory_context_manager.lesson_preflight import (
    _ALLOWED_STATUSES as _ALLOWED_LESSON_STATUSES,
)
from agent_memory_context_manager.lesson_retrieval_orchestrator import (
    SNAPSHOT_PAGE_SIZE,
    orchestrate_lesson_retrieval,
)

ReadExecutor = Callable[[Mapping[str, Any]], Mapping[str, Any]]

_ADMISSIBLE = frozenset(
    {
        LessonRetrievalStatus.NOT_NEEDED,
        LessonRetrievalStatus.SUFFICIENT,
    }
)


def guidance_digest(lesson_id: str, source_revision: str, what_to_do_next_time: str, guardrail: str) -> str:
    """SHA-256 of canonical UTF-8 JSON of the normalized selected guidance."""
    # Import here because gateway admission loads the bridge that imports this module.
    from .ckr6_model_gateway.contract import canonical_json, sha256_text

    payload = {
        "lesson_id": lesson_id,
        "source_revision": source_revision,
        "what_to_do_next_time": what_to_do_next_time,
        "guardrail": guardrail,
    }
    return sha256_text(canonical_json(payload))


def selected_lesson_provenance(
    result: Any, *, include_guidance_digest: bool = False,
    match_request: CodingKnowledgeRequest | None = None,
) -> list[dict[str, object]]:
    """Project the exact selected snapshot without a second lesson read.

    A match request opts into public-safe trace fields for presentation only.
    The caller moves these into the optional projection before writing the receipt.
    """
    selection = getattr(result, "selection", None)
    if selection is None:
        return []
    selected = []
    for item in selection.selected:
        candidate = item.candidate
        record: dict[str, object] = {
            "lesson_id": candidate.knowledge_id,
            "source_revision": candidate.source_revision,
            "selection_reason_codes": list(item.reason_codes),
        }
        # The canonical Notion projection supplies recommendation and guardrail,
        # in that order. Do not attest unknown sources or projection shapes.
        if (
            include_guidance_digest
            and candidate.source_system == "notion-lessons-learned"
            and len(candidate.use_when) == 2
        ):
            record["guidance_sha256"] = guidance_digest(
                candidate.knowledge_id, candidate.source_revision, *candidate.use_when
            )
        if match_request is not None and getattr(item, "applicability_trace", ()):
            from .ckr6_card_evidence import selection_match_provenance

            record.update(selection_match_provenance(match_request, item))
        selected.append(record)
    return selected


def _eligibility_skip_reason(evidence: LessonRecordEvidence) -> str | None:
    """Explain why an otherwise valid requested row is not activatable.

    Mirrors the canonical eligibility rule in lesson_preflight (archived,
    disallowed status, surface checkbox) in the same order. Returns None
    for eligible rows: eligibility is admission logic, and this projection
    only describes rows the canonical rule already excludes.
    """
    if evidence.archived:
        return "eligibility-skip:archived-note-status"
    if evidence.status not in _ALLOWED_LESSON_STATUSES:
        return "eligibility-skip:status-not-activatable"
    if not evidence.surface_before_work:
        return "eligibility-skip:surface-before-work-unchecked"
    return None


def _requested_lesson_skips(
    raw: Mapping[str, Any], wanted: frozenset[str],
    skips: list[dict[str, str]], seen_ids: set[str],
) -> None:
    """Observe only bounded, explicitly requested skips.

    Both normalization skips and eligibility exclusions of explicitly
    requested IDs are diagnosed. No raw Notion row is retained. The
    canonical executor still makes all retrieval and admission decisions.
    This path is diagnostic only.
    """
    rows = raw.get("results")
    if not isinstance(rows, list) or not wanted or len(skips) >= MAX_LESSON_RECORDS:
        return
    # Cap raw entries inspected, not just valid mapping entries. A response
    # containing unlimited malformed values must not expand diagnostic work.
    # The cap is the snapshot page bound (#4016 R-4): a requested lesson
    # anywhere on one complete snapshot page is diagnosed, while inspection
    # of any single returned page stays bounded.
    for row in rows[:SNAPSHOT_PAGE_SIZE]:
        if not isinstance(row, Mapping):
            continue
        normalized = normalize_lesson_row(row)
        if isinstance(normalized, LessonActivationSkip):
            reason = "normalization-skip:" + normalized.reason
        elif isinstance(normalized, LessonRecordEvidence):
            eligibility_reason = _eligibility_skip_reason(normalized)
            if eligibility_reason is None:
                continue
            reason = eligibility_reason
        else:
            continue
        lesson_id = normalized.lesson_id
        if lesson_id not in wanted or lesson_id in seen_ids:
            continue
        revision = row.get("last_edited_time")
        # A diagnostic revision is never an identity/authority token.
        if (not isinstance(revision, str) or not 1 <= len(revision) <= 40
                or any(char not in "0123456789-:.+TZ" for char in revision)):
            revision = "unknown"
        seen_ids.add(lesson_id)
        skips.append({
            "lesson_id": lesson_id,
            "source_revision": revision,
            "currentness": "not-activatable",
            "provenance": reason,
        })
        if len(skips) >= MAX_LESSON_RECORDS:
            break


def resolve_issue_start_materiality(
    specialized_knowledge_required: bool | None,
) -> tuple[bool, str]:
    """Require independent assessment; missing hints are not negative proof.

    Caller-supplied False is advisory. A complete canonical read may still
    establish an evidence-backed ``not-needed`` result.
    """
    if specialized_knowledge_required is True:
        return True, "caller-asserted-material"
    return True, "independent-assessment-required"


def activate_issue_start_lesson_preflight(
    *,
    repository: str,
    issue_number: int,
    task_reference: str,
    ecosystem_hints: tuple[str, ...] = (),
    language_hints: tuple[str, ...] = (),
    library_hints: tuple[str, ...] = (),
    capability_keywords: tuple[str, ...] = (),
    target_path_hints: tuple[str, ...] = (),
    canonical_rule_refs: tuple[str, ...] = (),
    known_knowledge_refs: tuple[str, ...] = (),
    specialized_knowledge_required: bool | None = None,
    structural_findings: tuple[StructuralFinding, ...] = (),
    approved_criterion_groups: tuple[tuple[str, ...], ...] = (),
    execute_read: ReadExecutor | None = None,
    include_guidance_digest: bool = False,
    match_evidence_sink: dict[str, dict] | None = None,
    card_match_sink: dict[str, tuple[tuple[str, ...], ...]] | None = None,
) -> dict[str, object]:
    """Resolve CKR6 before the first substantial Agent OS hypothesis.

    ``substantial_hypothesis_admissible`` is an execution-order gate only. It
    never authorizes repository mutation, merge, issue closure, or any external
    effect. Current GitHub governance and authorization remain authoritative.
    """
    if not is_repository_name(repository):
        raise ValueError("repository must use bounded owner/name syntax")
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive built-in integer")
    if type(task_reference) is not str or not task_reference.strip():
        raise ValueError("task_reference must be non-empty exact text")

    issue_start_materiality, materiality_source = resolve_issue_start_materiality(
        specialized_knowledge_required,
    )

    request = CodingKnowledgeRequest(
        task_reference=task_reference,
        ecosystem_hints=ecosystem_hints,
        language_hints=language_hints,
        library_hints=library_hints,
        capability_keywords=capability_keywords,
        target_path_hints=target_path_hints,
        canonical_rule_refs=canonical_rule_refs,
        known_knowledge_refs=known_knowledge_refs,
        specialized_knowledge_required=issue_start_materiality,
        structural_findings=structural_findings,
        approved_criterion_groups=approved_criterion_groups,
    )
    wanted = frozenset(f"LL-{n}" for n in known_lesson_numbers(known_knowledge_refs))
    skipped: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    bounded_read = execute_read
    if execute_read is not None and wanted:
        def bounded_read(query: Mapping[str, Any]) -> Mapping[str, Any]:
            raw = execute_read(query)
            if isinstance(raw, Mapping):
                _requested_lesson_skips(raw, wanted, skipped, seen_ids)
            return raw

    result = orchestrate_lesson_retrieval(
        request, execute_read=bounded_read,
        # A complete search that finds nothing applicable is not a blocker,
        # whatever the caller declared (#4539). Partial or failed reads and
        # explicitly required lessons stay blocked inside the orchestrator.
        independent_assessment=True,
    )
    # Rejected eligible candidates take precedence. Never duplicate a selected
    # ID in the rejection list or expand the existing five-record output cap.
    rejected = [dict(item) for item in result.rejected_candidate_provenance][:MAX_LESSON_RECORDS]
    excluded_ids = set(result.selected_lesson_ids)
    excluded_ids.update(item["lesson_id"] for item in rejected)
    # #4016 R-4: skips observed while pages were arriving are provisional.
    # When the retrieval later fails closed, the rows they describe were never
    # part of a complete retrieval: drop them instead of presenting them as
    # though they came from an accepted complete retrieval. The pinned
    # precedence (eligible rejections before requested skips, within the
    # five-record cap) is unchanged.
    if result.retrieval_diagnostics.get("incomplete_reason_code") is None:
        rejected.extend(item for item in skipped if item["lesson_id"] not in excluded_ids)
    rejected = rejected[:MAX_LESSON_RECORDS]
    # Stage both presentation side channels; failures later in the
    # projection must never leave half-written provenance in caller state.
    card_updates: dict[str, tuple[tuple[str, ...], ...]] = {}
    if (card_match_sink is not None and result.selection is not None
            and result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT):
        selected_ids = set(result.selected_lesson_ids)
        card_updates = {
            item.candidate.knowledge_id: item.matched_task_cases
            for item in result.selection.selected
            if item.candidate.knowledge_id in selected_ids and item.matched_task_cases
        }
    admissible = result.lesson_retrieval_status in _ADMISSIBLE
    # PR-1 (observational): HOW the lessons were chosen, never whether they are
    # relevant or verified. Only a value from the closed vocabulary is ever
    # forwarded. A completed evaluation always records its basis, so an absent
    # or unknown value means selection was skipped, unavailable or incomplete:
    # not-evaluated. no-relevant-signal is reserved for a completed evaluation.
    basis = result.retrieval_diagnostics.get("selection_basis")
    if type(basis) is not str or basis not in SELECTION_BASIS_VALUES:
        basis = "not-evaluated"
    handoff = dict(result.handoff_projection)
    handoff["known_facts"] = [
        *handoff.get("known_facts", []),
        "coding-knowledge-materiality:" + materiality_source,
        "coding-knowledge-selection-basis:" + basis,
    ]
    selected = selected_lesson_provenance(
        result, include_guidance_digest=include_guidance_digest,
        match_request=request if match_evidence_sink is not None else None,
    )
    match_updates: dict[str, dict] = {}
    if match_evidence_sink is not None:
        for record in selected:
            cases_present = "matched_cases" in record
            terms_present = "matched_terms" in record
            if cases_present != terms_present:
                raise ValueError("CKR6 matched cases and terms must be paired")
            if cases_present:
                cases, terms = record["matched_cases"], record["matched_terms"]
                if (type(record.get("lesson_id")) is not str
                        or type(cases) is not list or type(terms) is not list
                        or not cases or not terms
                        or any(type(case) is not dict for case in cases)
                        or any(type(term) is not str for term in terms)):
                    raise ValueError("CKR6 matched cases and terms are malformed")
                match_updates[record["lesson_id"]] = {
                    "matched_cases": cases, "matched_terms": terms,
                }
        for record in selected:
            if "matched_cases" in record:
                del record["matched_cases"]
                del record["matched_terms"]
    response = {
        "repository": repository,
        "issue_number": issue_number,
        "lesson_retrieval_status": result.lesson_retrieval_status.value,
        "selected_lesson_ids": list(result.selected_lesson_ids),
        "selected_lessons": selected,
        "rejected_candidate_provenance": rejected,
        "materiality_source": materiality_source,
        "selection_reason_codes": list(result.selection_reason_codes),
        "retrieval_diagnostics": dict(result.retrieval_diagnostics),
        "canonical_github_refs": list(result.canonical_github_refs),
        "knowledge_refs": list(result.knowledge_refs),
        "handoff_projection": handoff,
        "substantial_hypothesis_admissible": admissible,
        "preflight_resolved": True,
        "source_authority": "advisory-only",
        "github_writes_authorized": False,
        "execution_authorized": False,
        "side_effects_performed": False,
    }
    # Both result and all source traces are now fully constructed.
    if match_evidence_sink is not None:
        match_evidence_sink.update(match_updates)
    if card_match_sink is not None:
        card_match_sink.update(card_updates)
    return response


__all__ = ["activate_issue_start_lesson_preflight", "guidance_digest", "resolve_issue_start_materiality", "selected_lesson_provenance"]
