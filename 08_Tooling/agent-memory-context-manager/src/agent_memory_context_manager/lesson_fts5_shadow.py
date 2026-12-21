"""Offline, non-authoritative SQLite FTS5 comparison for CKR PR-4 (#4319).

This never reads Notion, posts GitHub comments, changes the canonical CKR2
selector, or proves applicability. A caller must independently establish a
complete, trusted snapshot. Input records are the existing normalized bounded
LessonRecordEvidence, not provider JSON or private unbounded page content.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Sequence

from .coding_knowledge_selection import (
    CodingKnowledgeRequest, KnowledgeCurrentness,
    _applicability_case_kind,
    _match_candidate,
    _rank_tied_candidates, _request_applicability_signals,
    required_library_coverage_order,
)
from .lesson_activation_bridge import _bound_relevant_lessons_with_order
from .lesson_preflight import (
    LessonRecordEvidence,
    _as_selection_candidate,
    _lesson_is_eligible, consume_lesson_preflight, LessonRetrievalStatus,
)
from .lesson_retrieval_orchestrator import SNAPSHOT_MAX_ROWS

# Search is strictly limited to bounded, caller-owned structured hints.
# task_reference, verified observations, source references and lesson IDs
# cannot expand this query. Each signal is already validated by CKR2.
_WORDS = re.compile(r"[^\W_][\w]*", re.UNICODE)
_MAX_QUERY_TERMS = 64
_MAX_RANKED_IDS = 5


@dataclass(frozen=True, slots=True)
class FTS5ShadowComparison:
    """Observation only: never use these IDs for admission or guidance."""

    state: str  # scored | unscorable | unavailable
    reason: str  # closed diagnostic vocabulary, no provider text
    baseline_ids: tuple[str, ...] = ()  # canonical selected IDs, not the five-ID shortlist
    baseline_status: str | None = None
    baseline_shortlist_ids: tuple[str, ...] = ()
    shadow_ids: tuple[str, ...] = ()
    lexical_hit_ids: tuple[str, ...] = ()
    matched_candidate_count: int = 0
    # Exploratory leads from canonical bucket zero are NOT recommendations.
    unqualified_lexical_leads: tuple[str, ...] = ()


def _query(request: CodingKnowledgeRequest) -> str | None:
    signals = (
        *request.capability_keywords,
        *request.library_hints,
        *request.ecosystem_hints,
        *request.language_hints,
        *request.target_path_hints,
    )
    terms = {
        term for value in signals for term in _WORDS.findall(value.casefold())
        if len(term) >= 2
    }
    if not terms or len(terms) > _MAX_QUERY_TERMS:
        return None
    # _WORDS excludes quotation marks; escaping them again is unreachable.
    # Every term is a quoted FTS literal and MATCH uses a bound parameter.
    return " OR ".join(f'"{term}"' for term in sorted(terms))


def _indexable(row: LessonRecordEvidence) -> bool:
    return (_lesson_is_eligible(row) and row.currentness is KnowledgeCurrentness.CURRENT
            and not row.authority_conflict)


def compare_fts5_shadow(
    request: CodingKnowledgeRequest,
    records: Sequence[LessonRecordEvidence],
    *,
    snapshot_complete: bool,
) -> FTS5ShadowComparison:
    """Compare *only* in-bucket candidate order on an already-complete snapshot.

    snapshot_complete is a caller assertion, NOT independent proof. The
    evaluation coordinator must verify canonical pagination and revision
    receipts before passing True; this module cannot authenticate a provider.
    Even when scored, only the original selector may determine applicability.
    """
    if type(request) is not CodingKnowledgeRequest:
        raise TypeError("request must be CodingKnowledgeRequest")
    if type(snapshot_complete) is not bool:
        raise TypeError("snapshot_complete must be bool")
    if not snapshot_complete:
        return FTS5ShadowComparison("unscorable", "snapshot-incomplete")
    if len(records) > SNAPSHOT_MAX_ROWS or any(type(row) is not LessonRecordEvidence for row in records):
        return FTS5ShadowComparison("unscorable", "record-bound-or-type-invalid")

    # A conflicting duplicate revision is not a rankable document. Keep the
    # original CKR2 identity-refusal behavior rather than picking a winner.
    rows_by_id: dict[str, LessonRecordEvidence] = {}
    for row in records:
        prior = rows_by_id.setdefault(row.lesson_id, row)
        if prior != row:
            return FTS5ShadowComparison("unscorable", "conflicting-lesson-identity")
    unique_rows = tuple(rows_by_id.values())

    try:
        bounded, baseline_order = _bound_relevant_lessons_with_order(request, unique_rows)
        baseline = consume_lesson_preflight(request, bounded, _ranked_order=baseline_order)
        baseline_fields = {
            "baseline_ids": baseline.selected_lesson_ids,
            "baseline_status": baseline.lesson_retrieval_status.value,
            "baseline_shortlist_ids": baseline_order,
        }
        if baseline.lesson_retrieval_status is LessonRetrievalStatus.MANUAL_REVIEW:
            return FTS5ShadowComparison("unscorable", "canonical-manual-review", **baseline_fields)
        query = _query(request)
        if query is None:
            return FTS5ShadowComparison("unscorable", "search-hints-absent-or-oversized", **baseline_fields)

        buckets: dict[int, list[LessonRecordEvidence]] = {}
        bucket_by_id: dict[str, int] = {}
        excluded: set[str] = set()
        signals = _request_applicability_signals(request)
        for row in unique_rows:
            bucket, reasons = _match_candidate(
                request, _as_selection_candidate(row), _request_signals=signals
            )
            bucket_by_id[row.lesson_id] = bucket
            if "applicability-exclusion-fired" in reasons:
                excluded.add(row.lesson_id)
            if bucket and _indexable(row):
                buckets.setdefault(bucket, []).append(row)

        # Existing canonical full-bucket order is the deterministic fallback
        # when BM25 does not match, and the tiebreaker for equal BM25 scores.
        canonical_index: dict[str, int] = {}
        pos = 0
        for bucket in sorted(buckets, reverse=True):
            group = sorted(buckets[bucket], key=lambda r: (r.lesson_id.casefold(), r.lesson_id))
            candidates = tuple(_as_selection_candidate(r) for r in group)
            _, coverage = _rank_tied_candidates(request, candidates)
            for index in coverage:
                canonical_index[group[index].lesson_id] = pos
                pos += 1

        # Include only eligible rows, including bucket-zero rows, in the
        # lexical corpus. Bucket-zero cannot enter the proposed shortlist.
        indexable = tuple(sorted(
            (row for row in unique_rows if _indexable(row) and row.lesson_id not in excluded),
            key=lambda r: (r.lesson_id.casefold(), r.lesson_id),
        ))
        with closing(sqlite3.connect(":memory:")) as con:
            con.execute(
                "CREATE VIRTUAL TABLE lesson_search USING fts5("
                "title, cases, keywords, tokenize='unicode61')"
            )
            for index, row in enumerate(indexable, 1):
                positive_cases = (
                    case for case in row.applicability_cases
                    if _applicability_case_kind(case) != "exclusion"
                )
                con.execute(
                    "INSERT INTO lesson_search(rowid, title, cases, keywords) "
                    "VALUES (?, ?, ?, ?)",
                    (index, row.title, " ".join(positive_cases),
                     " ".join(row.keywords)),
                )
            matched = con.execute(
                "SELECT rowid, bm25(lesson_search, 4.0, 2.0, 1.0) "
                "FROM lesson_search WHERE lesson_search MATCH ?",
                (query,),
            ).fetchall()
        # FTS5 BM25 is smaller-is-better, often negative. A true hit is
        # always above a non-hit within its *existing* canonical bucket.
        score_by_id = {indexable[rowid - 1].lesson_id: float(score) for rowid, score in matched}
        ranked: list[str] = []
        for bucket in sorted(buckets, reverse=True):
            group = sorted(
                buckets[bucket],
                key=lambda row: (
                    row.lesson_id not in score_by_id,
                    score_by_id.get(row.lesson_id, 0.0),
                    canonical_index[row.lesson_id],
                ),
            )
            order = required_library_coverage_order(
                request, (_as_selection_candidate(row) for row in group),
            )
            ranked.extend(group[index].lesson_id for index in order)
        ranked_tuple = tuple(ranked[:_MAX_RANKED_IDS])
        hits = tuple(item for item in ranked_tuple if item in score_by_id)
        # D-prime diagnostic: lexical matches rejected by the current
        # matcher. They MUST NOT be treated as selected or applicable.
        leads = tuple(sorted(
            (identity for identity in score_by_id if not bucket_by_id[identity]),
            key=lambda identity: (score_by_id[identity], identity.casefold(), identity),
        )[:_MAX_RANKED_IDS])
        return FTS5ShadowComparison(
            "scored", "lexical-comparison-only" if buckets else "no-canonical-matches",
            shadow_ids=ranked_tuple, lexical_hit_ids=hits,
            matched_candidate_count=sum(map(len, buckets.values())),
            unqualified_lexical_leads=leads, **baseline_fields,
        )
    except sqlite3.Error as exc:
        reason = ("sqlite-fts5-unavailable" if str(exc) == "no such module: fts5"
                  else "sqlite-operation-failed")
        return FTS5ShadowComparison("unavailable", reason, **baseline_fields)
    except (ValueError, TypeError, KeyError, IndexError):
        return FTS5ShadowComparison("unscorable", "canonical-data-invalid")

