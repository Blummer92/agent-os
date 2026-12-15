"""Offline, authority-free writer relevance qualification using canonical CKR2.

A proposed catalog lesson is not evidence of live Notion eligibility. This
pre-publication check projects ONLY reviewed writer fields through the existing
CKR11 normalizer, then measures expected positives and hard negatives with
the existing CKR2 selector. Do not use its output for write or gate authority.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Mapping

from .catalog import entry_for


@dataclass(frozen=True)
class RelevanceReview:
    qualified: bool
    reason_codes: tuple[str, ...]
    positive_hits: int
    positive_total: int
    hard_negative_false_positives: int
    hard_negative_total: int
    publication_authorized: bool = False
    activation_authorized: bool = False


def _simulated_readback(values: Mapping[str, object]) -> dict[str, object]:
    """Project reviewed writer properties into Notion read shapes, offline only."""
    from .catalog import WRITABLE_TYPES
    props: dict[str, object] = {
        "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": "LL", "number": 999999999}},
        # Synthetic eligibility inputs are NEVER evidence of actual owner activation.
        "Status": {"type": "select", "select": {"name": "New"}},
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
        # Notion returns an empty multi_select property even when no option is set.
        "Applies To": {"type": "multi_select", "multi_select": []},
    }
    from .writer import _lesson_properties

    for name, value in _lesson_properties(values).items():
        kind = WRITABLE_TYPES[name]
        if kind in ("title", "rich_text"):
            value[kind] = [
                {**item, "plain_text": item["text"]["content"]} for item in value[kind]
            ]
        props[name] = {"type": kind, **value}
    return {"object": "page", "last_edited_time": "2026-11-23T00:00:00.000Z", "properties": props}


def reader_contract_accepts(page: Mapping[str, object]) -> bool:
    """Structural CKR contract only, not proof of selection or activation."""
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )

    normalized = normalize_lesson_row(page)
    return (
        not isinstance(normalized, LessonActivationSkip)
        and bool(normalized.canonical_github_refs)
        and not normalized.dropped_supporting_refs
        and bool(normalized.applicability_cases)
    )


def reviewed_reader_contract(values: Mapping[str, object]) -> bool:
    """Auto-enrolled lessons carry explicit applicability and reviewed metadata."""
    return reader_contract_accepts(_simulated_readback(values))


def qualify_reviewed_create(
    request_id: str,
    *,
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
) -> RelevanceReview:
    """Evaluate an exact reviewed create entry; never inspect or write Notion.

    Every reviewed test case must be a genuine typed CodingKnowledgeRequest.
    A positive must select this lesson. A negative must select no lesson.
    Refuse missing metadata, missing tests, or oversized tests. This check is
    advisory review evidence: the synthetic Status/Surface inputs are not
    assertions about the real Notion page or its activation.
    """
    entry = entry_for(request_id)
    values = entry["properties"]
    if entry["target_lesson_id"] is not None:
        return RelevanceReview(False, ("create-entry-required",), 0, 0, 0, 0)
    return _qualify_readback(
        lambda: _simulated_readback(values), positive_requests, hard_negative_requests,
        reviewed_metadata_complete={"Area", "Learning Type", "Source Link"} <= set(values),
    )


def qualify_unenrolled_create(
    entry: object,
    *,
    expected_entry_digest: str,
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
) -> RelevanceReview:
    """Qualify a novel staged create against independently obtained test cases.

    The protected caller obtains the digest and cases from verified evidence,
    not the proposal. The result has no write, activation or enrollment
    authority. Nothing is looked up by a catalog request ID.
    """
    from .auto_publish import reviewed_entry_digest
    from .catalog import SUPPORTING_SOURCE_LINKS, WRITABLE_TYPES, validate_entry

    try:
        if type(entry) is not dict or type(entry.get("properties")) is not dict:
            raise ValueError
        # Journal JSON encodes validated tuples as arrays. Decode only the
        # known collection-valued fields; the shared catalog validator
        # rejects malformed elements and all protected properties.
        values = {
            k: tuple(v) if type(v) is list and (
                k == SUPPORTING_SOURCE_LINKS or WRITABLE_TYPES.get(k) == "multi_select"
            ) else v
            for k, v in entry["properties"].items()
        }
        create = validate_entry({**entry, "properties": values})
        if create["target_lesson_id"] is not None:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return RelevanceReview(False, ("novel-create-content-invalid",), 0, 0, 0, 0)
    if type(expected_entry_digest) is not str or reviewed_entry_digest(create) != expected_entry_digest:
        return RelevanceReview(False, ("novel-create-digest-mismatch",), 0, 0, 0, 0)
    return _qualify_readback(
        lambda: _simulated_readback(values), positive_requests, hard_negative_requests,
        reviewed_metadata_complete={"Area", "Learning Type", "Source Link"} <= set(values),
        require_explicit_applicability=True, require_no_known_ids=True,
    )


def _qualify_readback(
    read_page: Callable[[], Mapping[str, object]],
    positive_requests: tuple[Any, ...],
    hard_negative_requests: tuple[Any, ...],
    *,
    reviewed_metadata_complete: bool,
    require_explicit_applicability: bool = False,
    require_no_known_ids: bool = False,
) -> RelevanceReview:
    from agent_memory_context_manager.coding_knowledge_selection import (
        CodingKnowledgeRequest, SufficiencyStatus, _LESSON_TEST_REASON, select_coding_knowledge,
    )
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, _as_selection_candidate, normalize_lesson_row,
    )

    if (
        # Reject wrong containers before evaluating len() or concatenating.
        type(positive_requests) is not tuple or type(hard_negative_requests) is not tuple
        or not positive_requests or not hard_negative_requests
        or len(positive_requests) > 8 or len(hard_negative_requests) > 8
        or any(type(req) is not CodingKnowledgeRequest for req in positive_requests + hard_negative_requests)
    ):
        return RelevanceReview(False, ("bounded-review-scenarios-required",), 0, 0, 0, 0)

    if require_no_known_ids and any(
        req.known_knowledge_refs for req in positive_requests + hard_negative_requests
    ):
        return RelevanceReview(False, ("novel-create-known-id-refused",), 0, 0, 0, 0)
    if not reviewed_metadata_complete:
        return RelevanceReview(False, ("writer-relevance-metadata-incomplete",), 0, 0, 0, 0)
    normalized = normalize_lesson_row(read_page())
    if isinstance(normalized, LessonActivationSkip):
        return RelevanceReview(False, ("writer-ckr11-normalization-ineligible",), 0, 0, 0, 0)
    if require_explicit_applicability and (
        normalized.dropped_supporting_refs or not normalized.applicability_cases
    ):
        return RelevanceReview(False, ("lesson-applicability-incomplete",), 0, 0, 0, 0)
    candidate = _as_selection_candidate(normalized)
    # A canonical source may not be borrowed from the task's rule references.
    if not candidate.canonical_github_refs:
        return RelevanceReview(False, ("lesson-owned-provenance-required",), 0, 0, 0, 0)

    # These canonical CKR2 reasons carry more context than a generic
    # classification/keyword overlap. Do not turn a generic match into
    # semantic verification merely because an isolated selector says SUFFICIENT.
    context_reasons = frozenset({
        "verified-ckr6-mutation-context-match",
        "pr-refresh-reconciliation-text-match",
        _LESSON_TEST_REASON,
        "verified-notion-executor-outcome-match",
        "applicability-evidence-text-match",
        # A writer lesson has no independent library_name. CKR2's
        # "exact-library-match" here can be obtained by repeating the
        # lesson title as a library hint; it is a title echo, not evidence
        # that a real library-specific task requires the lesson.
    })

    def selection(req: CodingKnowledgeRequest) -> tuple[bool, bool]:
        result = select_coding_knowledge(req, (candidate,))
        matched = (
            result.sufficiency_status is SufficiencyStatus.SUFFICIENT
            and result.knowledge_refs == (candidate.knowledge_id,)
        )
        # Distinguish a successful algorithmic selection from a defensible
        # contextual selection. Neither proves semantic truth or authorizes a write.
        contextual = (
            matched
            and len(result.selected) == 1
            and bool(context_reasons.intersection(result.selected[0].reason_codes))
        )
        return matched, contextual

    positives = tuple(selection(req) for req in positive_requests)
    negatives = tuple(selection(req) for req in hard_negative_requests)
    positive_hits = sum(hit for hit, _ in positives)
    false_positives = sum(hit for hit, _ in negatives)
    reasons = []
    if positive_hits != len(positive_requests):
        reasons.append("expected-task-not-selected")
    if positive_hits and not all(contextual for _, contextual in positives):
        reasons.append("positive-relevance-basis-unverified")
    if false_positives:
        reasons.append("unrelated-task-false-positive")
    return RelevanceReview(
        not reasons, tuple(reasons), positive_hits, len(positive_requests),
        false_positives, len(hard_negative_requests),
    )


# Each automatic entry carries a bounded, reviewable no-ID applicability pair.
# Add new entries here alongside their catalog and manifest review.
_AUTOMATIC_CASES = {
    "ckr-4202-copy-versus-rename-scope": (
        "https://github.com/Blummer92/agent-os/pull/4202",
        "python",
        (
            ("Review changed-file projection in Git",
             ("qa feedback", "compare the Git changed paths to provider copy and rename rows")),
            # The independent task wording is not itself match evidence. The
            # second hint names the observed path-projection mechanism.
            ("A status C diff has an unchanged origin and a new destination. "
             "Validation counted both paths and refused the refresh as out of scope.",
             ("qa feedback", "git changed paths for a copied file with an unchanged source")),
        ),
        (
            ("Review read-only file history", ("qa feedback", "display-only file history")),
            ("Review unconditional style checks", ("qa feedback", "unconditional lint and formatting checks")),
        ),
    ),
}


def _automatic_requests(request_id: str):
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest

    cases = _AUTOMATIC_CASES.get(request_id)
    if cases is None:
        return None
    ref, ecosystem, positives, negatives = cases

    def request(case):
        description, hints = case
        return CodingKnowledgeRequest(
            task_reference=description,
            ecosystem_hints=(ecosystem,),
            capability_keywords=hints,
            canonical_rule_refs=(ref,),
            specialized_knowledge_required=True,
        )

    return tuple(map(request, positives)), tuple(map(request, negatives))


def qualify_automatic_enrollment(request_id: str) -> bool:
    """Missing independently authored scenarios fail closed before mutation."""
    requests = _automatic_requests(request_id)
    if requests is None:
        return False
    return qualify_reviewed_create(
        request_id, positive_requests=requests[0], hard_negative_requests=requests[1],
    ).qualified


def qualify_active_readback(request_id: str, page: Mapping[str, object]) -> bool:
    """Use actual page properties, never synthetic activation. Not live discovery."""
    requests = _automatic_requests(request_id)
    if requests is None:
        return False
    return _qualify_readback(
        lambda: page, *requests, reviewed_metadata_complete=True, require_explicit_applicability=True,
    ).qualified
