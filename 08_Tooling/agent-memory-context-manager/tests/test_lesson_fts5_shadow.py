"""Offline PR-4 FTS5 tests; no provider access and no production selector writes."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
from agent_memory_context_manager import lesson_fts5_shadow as shadow


def _row(number: int, title: str, *, guidance: str = "Review existing functions.",
         cases: tuple[str, ...] = (), archived: bool = False) -> LessonRecordEvidence:
    return LessonRecordEvidence(
        lesson_id=f"LL-{number}", source_revision="2026-12-12T00:00:00Z",
        title=title, ecosystem="python", capability_kind="failure-avoidance",
        status="Archived note" if archived else "New", surface_before_work=not archived,
        currentness=KnowledgeCurrentness.CURRENT,
        what_to_do_next_time=guidance, guardrail="Never bypass verification.",
        canonical_github_refs=(f"https://github.com/Blummer92/agent-os/issues/{number}",),
        evidence_refs=(), applicability_cases=cases,
    )


def _request(**kwargs) -> CodingKnowledgeRequest:
    return CodingKnowledgeRequest(
        task_reference="PR #5000 at verified head (used by canonical path only)",
        ecosystem_hints=("python",),
        capability_keywords=("failure-avoidance", "duplicate validators"),
        specialized_knowledge_required=True, **kwargs,
    )


def _input():
    return (
        _row(1, "Avoid duplicate validators", guidance="Reuse duplicate validators."),
        _row(2, "Validate database connection", guidance="Reuse existing connection."),
        _row(3, "Avoid duplicate files", guidance="Review shared files."),
        _row(4, "Preserve build output", guidance="Compare old builds."),
        _row(5, "Limit retries", guidance="Bound retry count."),
        _row(6, "Detect duplicate validators", guidance="Do not repeat validators."),
        _row(7, "Use verified references", guidance="Only verified references."),
    )


def test_scores_bounded_candidates_with_existing_matcher():
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    if result.state == "unavailable":
        pytest.skip("SQLite build does not contain FTS5")
    assert result.state == "scored"
    assert result.reason == "lexical-comparison-only"
    assert len(result.baseline_ids) <= 5
    assert len(result.shadow_ids) <= 5
    assert result.matched_candidate_count >= len(result.shadow_ids)
    assert set(result.shadow_ids).issubset({r.lesson_id for r in _input()})
    assert result.lexical_hit_ids
    assert set(result.lexical_hit_ids).issubset(set(result.shadow_ids))
    assert "LL-1" in result.lexical_hit_ids or "LL-6" in result.lexical_hit_ids


def test_permutations_do_not_change_scored_ids():
    original = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    if original.state == "unavailable":
        pytest.skip("SQLite build does not contain FTS5")
    reverse = shadow.compare_fts5_shadow(_request(), tuple(reversed(_input())), snapshot_complete=True)
    assert (original.state, original.baseline_ids, original.shadow_ids,
            original.lexical_hit_ids, original.unqualified_lexical_leads) == (
        reverse.state, reverse.baseline_ids, reverse.shadow_ids,
        reverse.lexical_hit_ids, reverse.unqualified_lexical_leads)


def test_never_scores_incomplete_snapshot(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("incomplete snapshot must not initialize SQLite")
    monkeypatch.setattr(shadow.sqlite3, "connect", forbidden)
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=False)
    assert result.state == "unscorable"
    assert result.reason == "snapshot-incomplete"
    assert not result.shadow_ids


def test_conflicting_revisions_abstain():
    first = _row(1, "Original")
    conflicting = replace(first, title="Conflicting revision")
    result = shadow.compare_fts5_shadow(_request(), (first, conflicting), snapshot_complete=True)
    assert result.state == "unscorable"
    assert result.reason == "conflicting-lesson-identity"


def test_bad_inputs_fail_closed():
    with pytest.raises(TypeError):
        shadow.compare_fts5_shadow("bad", (), snapshot_complete=True)
    with pytest.raises(TypeError):
        shadow.compare_fts5_shadow(_request(), (), snapshot_complete=1)
    assert shadow.compare_fts5_shadow(_request(), ("not a normalized row",), snapshot_complete=True).state == "unscorable"


def test_task_reference_alone_cannot_create_search_query():
    req = CodingKnowledgeRequest(
        task_reference="This opaque prose claims a duplicate validator is needed.",
        specialized_knowledge_required=True,
    )
    assert shadow._query(req) is None
    result = shadow.compare_fts5_shadow(req, _input(), snapshot_complete=True)
    assert result.reason == "search-hints-absent-or-oversized"


def test_sql_operator_and_unicode_hints_are_quoted_literals():
    req = CodingKnowledgeRequest(task_reference="opaque", capability_keywords=(
        'validator" OR * -- "; DROP TABLE lesson_search; --',
    ))
    query = shadow._query(req)
    assert query and ";" not in query and "*" not in query
    # No SQL templating occurs, even when FTS operators are supplied.
    result = shadow.compare_fts5_shadow(req, _input(), snapshot_complete=True)
    assert result.state in {"scored", "unavailable"}


def test_oversized_queries_are_not_silently_truncated():
    text = " ".join(f"term{i}" for i in range(65))
    request = CodingKnowledgeRequest(task_reference="opaque", capability_keywords=(text,))
    result = shadow.compare_fts5_shadow(request, _input(), snapshot_complete=True)
    assert (result.state, result.reason) == ("unscorable", "search-hints-absent-or-oversized")


def test_fts5_unavailable_is_not_a_success(monkeypatch):
    def unsupported(*_args, **_kwargs):
        raise sqlite3.OperationalError("no such module: fts5")
    monkeypatch.setattr(shadow.sqlite3, "connect", unsupported)
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    assert (result.state, result.reason) == ("unavailable", "sqlite-fts5-unavailable")
    assert not result.shadow_ids


def test_uses_only_ephemeral_in_memory_sqlite(monkeypatch):
    real_connect = sqlite3.connect
    paths = []
    def capture(path, *args, **kwargs):
        paths.append(path)
        return real_connect(path, *args, **kwargs)
    monkeypatch.setattr(shadow.sqlite3, "connect", capture)
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    if result.state == "unavailable":
        pytest.skip("SQLite build does not contain FTS5")
    assert paths == [":memory:"]


def test_excluded_lesson_cannot_enter_ranking():
    rows = _input() + (_row(99, "Duplicate validators bypass safety", archived=True),)
    result = shadow.compare_fts5_shadow(_request(), rows, snapshot_complete=True)
    if result.state == "unavailable":
        pytest.skip("SQLite build does not contain FTS5")
    assert "LL-99" not in result.shadow_ids
    assert "LL-99" not in result.unqualified_lexical_leads


def test_duplicate_identical_rows_do_not_change_shadow_order():
    source = _input()
    one = shadow.compare_fts5_shadow(_request(), source, snapshot_complete=True)
    two = shadow.compare_fts5_shadow(_request(), source + (source[0],), snapshot_complete=True)
    assert (one.state, one.shadow_ids, one.unqualified_lexical_leads) == (
        two.state, two.shadow_ids, two.unqualified_lexical_leads)
