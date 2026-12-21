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
    assert result.state == "scored"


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


def test_full_pool_library_coverage_survives_bm25_and_five_id_cut():
    req = CodingKnowledgeRequest(
        task_reference="Compare both libraries",
        library_hints=("sqlite", "duckdb"),
        capability_keywords=("sqlite validation",),
        specialized_knowledge_required=True,
    )
    rows = tuple(replace(_row(i, f"sqlite validation example {i}"), library_name="sqlite") for i in range(1, 8))
    rows += (replace(_row(99, "Engine guide"), library_name="duckdb"),)
    result = shadow.compare_fts5_shadow(req, rows, snapshot_complete=True)
    assert result.state == "scored"
    assert result.baseline_status == "sufficient"
    assert "LL-99" in result.baseline_ids and "LL-99" in result.shadow_ids[:3]
    assert len(result.baseline_ids) == 3 and len(result.baseline_shortlist_ids) == 5
    assert result.matched_candidate_count == 8


def test_stale_relevant_refusal_does_not_become_a_shadow_recommendation(monkeypatch):
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("refusal must skip FTS"))
    rows = (replace(_input()[0], currentness=KnowledgeCurrentness.STALE), *_input()[1:])
    result = shadow.compare_fts5_shadow(_request(), rows, snapshot_complete=True)
    assert (result.state, result.reason, result.baseline_status) == (
        "unscorable", "canonical-manual-review", "manual-review",
    )
    assert not result.shadow_ids


def test_private_guidance_fields_do_not_enter_the_index():
    row = replace(_row(1, "General title", guidance="privateguidance"),
                  guardrail="privateguardrail")
    req = CodingKnowledgeRequest(
        task_reference="Opaque", capability_keywords=("privateguidance", "privateguardrail"),
        specialized_knowledge_required=True,
    )
    result = shadow.compare_fts5_shadow(req, (row,), snapshot_complete=True)
    assert result.state == "scored"
    assert not result.lexical_hit_ids and not result.unqualified_lexical_leads


def test_non_fts_sqlite_error_is_distinct_and_bounded(monkeypatch):
    def broken(*_):
        raise sqlite3.OperationalError("provider detail must not leave this function")
    monkeypatch.setattr(shadow.sqlite3, "connect", broken)
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    assert (result.state, result.reason) == ("unavailable", "sqlite-operation-failed")


def _notion_row(number, title, *, area="Automation", applicability=None):
    def rich(text):
        return {"type": "rich_text", "rich_text": [
            {"type": "text", "plain_text": text, "text": {"content": text}},
        ]}
    def select(name):
        return {"type": "select", "select": {"name": name}}
    properties = {
        "Lesson ID": rich(f"LL-{number}"),
        "Lesson Learned": {"type": "title", "title": [{"plain_text": title, "type": "text", "text": {"content": title}}]},
        "Status": select("New"),
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
        "Area": select(area),
        "Applies To": {"type": "multi_select", "multi_select": []},
        "Learning Type": select("Mistake"),
        "Source Link": {"type": "url", "url": f"https://github.com/Blummer92/agent-os/issues/{number}"},
        "Guardrail": rich("Private guardrail must not reach the report."),
        "What To Do Next Time": rich("Private recommendation must not reach the report."),
    }
    if applicability is not None:
        properties["Supporting Cases"] = rich(applicability)
    return {"object": "page", "last_edited_time": "2026-12-12T00:00:00Z", "properties": properties}


def _capture(directory, request, pages):
    # Synthetic capture in the existing receipt shape. No provider reads.
    import json
    from hashlib import sha256
    from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
    from agent_memory_context_manager.lesson_retrieval_orchestrator import build_escalation_query
    entries = []
    for i, page in enumerate(pages):
        name = f"page_{i:03d}.json"
        raw = json.dumps(page).encode()
        (directory / name).write_bytes(raw)
        entries.append({"file": name, "sha256": sha256(raw).hexdigest(), "rows": len(page["results"]),
                        "has_more": page["has_more"], "next_cursor_present": bool(page.get("next_cursor"))})
    receipt = {
        "schema": "ckr500-canonical-snapshot/v1", "complete": True, "pages": entries,
        "total_rows": sum(entry["rows"] for entry in entries),
        "query": build_escalation_query(request, RetrievalEscalation.WORKSPACE_SEARCH),
    }
    raw = json.dumps(receipt).encode()
    (directory / "receipt.json").write_bytes(raw)
    return sha256(raw).hexdigest()


def test_offline_replay_reuses_canonical_normalization_and_keeps_lexical_leads_separate(tmp_path):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = CodingKnowledgeRequest(task_reference="Opaque", library_hints=("sqlite",),
                                 capability_keywords=("duplicate validators",),
                                 specialized_knowledge_required=True)
    pages = [
        {"results": [_notion_row(1, "sqlite")], "has_more": True, "next_cursor": "opaque"},
        {"results": [_notion_row(2, "Duplicate validators", area="Governance")],
         "has_more": False, "next_cursor": None},
    ]
    digest = _capture(tmp_path, req, pages)
    result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert result.state == "scored"  # Mandatory proof of FTS5 execution on this lane.
    assert result.baseline_status == "sufficient"
    assert result.baseline_ids == ("LL-1",)
    assert result.shadow_ids == ("LL-1",)
    assert result.unqualified_lexical_leads == ("LL-2",)
    assert "Private" not in str(result)


def test_frozen_replay_rejects_unapproved_and_incomplete_input_before_sqlite(tmp_path, monkeypatch):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = _request()
    pages = [{"results": [_notion_row(1, "sqlite")], "has_more": True, "next_cursor": "opaque"}]
    digest = _capture(tmp_path, req, pages)
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("must not index incomplete input"))
    for pin in ("0" * 64, digest):
        result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=pin)
        assert result.state == "unscorable" and result.baseline_status is None
        assert not result.shadow_ids


def test_frozen_replay_hard_negative_never_becomes_a_selected_lesson(tmp_path):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = CodingKnowledgeRequest(
        task_reference="Opaque", capability_keywords=("duplicate validators",),
        specialized_knowledge_required=True,
    )
    pages = [{"results": [_notion_row(2, "Duplicate validators", area="Governance")],
              "has_more": False, "next_cursor": None}]
    digest = _capture(tmp_path, req, pages)
    result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert result.state == "scored" and result.baseline_status in {"not-needed", "insufficient"}
    assert result.baseline_ids == result.shadow_ids == ()
    assert result.unqualified_lexical_leads == ("LL-2",)


def test_frozen_replay_checks_page_bytes_against_approved_receipt(tmp_path):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = _request()
    digest = _capture(tmp_path, req, [
        {"results": [_notion_row(1, "sqlite")], "has_more": False, "next_cursor": None},
    ])
    with (tmp_path / "page_000.json").open("ab") as handle:
        handle.write(b" ")
    result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert result.reason == "snapshot-evidence-invalid-or-incomplete"


def test_exclusion_is_not_ranked_or_returned_as_a_lexical_lead():
    req = CodingKnowledgeRequest(
        task_reference="Opaque", capability_keywords=("duplicate validators", "generated files"),
        specialized_knowledge_required=True,
    )
    row = _row(7, "Duplicate validators", cases=(
        "Apply when reducing duplicate validators", "Do not apply to generated files",
    ))
    result = shadow.compare_fts5_shadow(req, (row,), snapshot_complete=True)
    assert result.state == "scored"
    assert result.shadow_ids == result.unqualified_lexical_leads == ()


def test_bounds_do_not_truncate_the_pool(monkeypatch):
    from agent_memory_context_manager.lesson_retrieval_orchestrator import SNAPSHOT_MAX_ROWS
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("over-bound input must skip FTS"))
    result = shadow.compare_fts5_shadow(_request(), (_row(1, "x"),) * (SNAPSHOT_MAX_ROWS + 1), snapshot_complete=True)
    assert result.reason == "record-bound-or-type-invalid"


def test_in_memory_connections_close_and_parallel_requests_agree(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    real_connect = sqlite3.connect
    closed = []

    class Connection(sqlite3.Connection):
        def close(self):
            super().close()
            closed.append(True)

    def connect(name):
        assert name == ":memory:"
        return real_connect(name, factory=Connection)

    monkeypatch.setattr(shadow.sqlite3, "connect", connect)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: shadow.compare_fts5_shadow(
            _request(), _input(), snapshot_complete=True), range(8)))
    assert results[0].state == "scored"
    assert len(closed) == 8 and all(result == results[0] for result in results)


def test_bm25_order_uses_smaller_scores_before_canonical_tie_order():
    # Same canonical relevance bucket (ecosystem + capability), different
    # lexical title strength; request supplied no authority to change a bucket.
    req = _request()
    weak = _row(1, "A duplicate in a broad migration strategy")
    strong = _row(2, "Duplicate validators")
    result = shadow.compare_fts5_shadow(req, (weak, strong), snapshot_complete=True)
    assert result.state == "scored"
    assert result.shadow_ids[:2] == ("LL-2", "LL-1")
    assert result.lexical_hit_ids == result.shadow_ids


def test_full_pool_bucket_priority_beats_stronger_lexical_hit():
    request = CodingKnowledgeRequest(
        task_reference="Opaque", ecosystem_hints=("python",),
        library_hints=("sqlite",), capability_keywords=("failure-avoidance", "duplicate validators"),
        specialized_knowledge_required=True,
    )
    rows = tuple(_row(i, f"Duplicate validators in fixture {i}") for i in range(1, 8))
    rows += (replace(_row(9, "Engine reference"), library_name="sqlite"),)
    one = shadow.compare_fts5_shadow(request, rows, snapshot_complete=True)
    two = shadow.compare_fts5_shadow(request, tuple(reversed(rows)), snapshot_complete=True)
    assert one == two and one.state == "scored"
    assert one.shadow_ids[0] == "LL-9" and len(one.shadow_ids) == 5
    assert one.baseline_ids == ("LL-9",)
    assert one.matched_candidate_count == 8


def test_untrusted_lower_bucket_rows_cannot_enter_shadow_shortlist():
    request = _request(library_hints=("sqlite",))
    good = replace(_row(1, "sqlite"), library_name="sqlite")
    stale = replace(_row(2, "Duplicate validators"), currentness=KnowledgeCurrentness.STALE)
    conflict = replace(_row(3, "Duplicate validators"), authority_conflict=True)
    result = shadow.compare_fts5_shadow(request, (good, stale, conflict), snapshot_complete=True)
    assert result.state == "scored"
    assert result.baseline_ids == result.shadow_ids == ("LL-1",)


def test_in_snapshot_refusal_precedes_all_shadow_scoring(tmp_path, monkeypatch):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = _request(library_hints=("sqlite",))
    row = _notion_row(1, "sqlite")
    row["properties"]["Source Link"]["url"] = None
    digest = _capture(tmp_path, req, [{"results": [row], "has_more": False, "next_cursor": None}])
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("refusal cannot score"))
    result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert (result.state, result.reason, result.baseline_status) == (
        "unscorable", "canonical-manual-review", "manual-review",
    )
    assert result.shadow_ids == () and result.baseline_ids == ()


def test_pinned_manifest_rejects_semantic_mismatch_and_duplicate_json(tmp_path):
    import json
    from hashlib import sha256
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot

    req = _request()
    pages = [
        {"results": [], "has_more": True, "next_cursor": "page2"},
        {"results": [], "has_more": False, "next_cursor": None},
    ]
    _capture(tmp_path, req, pages)
    receipt = tmp_path / "receipt.json"
    original = json.loads(receipt.read_text())

    malformed = (
        {**original, "complete": False},
        {**original, "total_rows": True},
        {**original, "total_rows": 1},
        {**original, "query": {}},
        {**original, "pages": list(reversed(original["pages"]))},
        {**original, "pages": [{**original["pages"][0], "rows": True}, original["pages"][1]]},
        {**original, "pages": [{**original["pages"][0], "has_more": False}, original["pages"][1]]},
        {**original, "pages": [{**original["pages"][0], "next_cursor_present": False}, original["pages"][1]]},
        {**original, "pages": [{**original["pages"][0], "file": "../page_000.json"}, original["pages"][1]]},
    )
    duplicate = b'{"complete":false,' + json.dumps(original).encode()[1:]
    for raw in (*map(lambda x: json.dumps(x).encode(), malformed), duplicate):
        receipt.write_bytes(raw)
        result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=sha256(raw).hexdigest())
        assert result.reason == "snapshot-evidence-invalid-or-incomplete"
        assert result.baseline_status is None
        assert not result.shadow_ids


def test_cursor_reuse_and_symlink_page_abstain_even_if_bytes_are_approved(tmp_path):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot

    req = _request()
    pages = [
        {"results": [], "has_more": True, "next_cursor": "same"},
        {"results": [], "has_more": True, "next_cursor": "same"},
        {"results": [], "has_more": False, "next_cursor": None},
    ]
    digest = _capture(tmp_path, req, pages)
    assert compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest).state == "unscorable"
    digest = _capture(tmp_path, req, pages[-1:])
    page = tmp_path / "page_000.json"
    target = tmp_path / "identical.json"
    page.rename(target)
    page.symlink_to(target)
    assert compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest).state == "unscorable"


def test_sqlite_unavailability_preserves_the_independent_baseline(monkeypatch):
    def unsupported(*_args, **_kwargs):
        raise sqlite3.OperationalError("no such module: fts5")
    monkeypatch.setattr(shadow.sqlite3, "connect", unsupported)
    request = _request(library_hints=("sqlite",))
    row = replace(_row(1, "sqlite"), library_name="sqlite")
    result = shadow.compare_fts5_shadow(request, (row,), snapshot_complete=True)
    assert result.state == "unavailable" and not result.shadow_ids
    assert result.baseline_status == "sufficient"
    assert result.baseline_ids == result.baseline_shortlist_ids == ("LL-1",)


def test_ckr11_generic_tie_refusal_is_not_replaced_by_fts5(tmp_path, monkeypatch):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot
    req = _request()
    rows = [_notion_row(i, f"Duplicate validators in fixture {i}") for i in range(1, 5)]
    digest = _capture(tmp_path, req, [{"results": rows, "has_more": False, "next_cursor": None}])
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("generic refusal cannot score"))
    result = compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert (result.state, result.reason, result.baseline_status) == (
        "unscorable", "canonical-manual-review", "manual-review",
    )
    assert result.baseline_ids == result.shadow_ids == ()


def test_approved_oversized_receipt_is_not_read_as_valid(tmp_path):
    from hashlib import sha256
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request()
    _capture(tmp_path, req, [{"results": [], "has_more": False, "next_cursor": None}])
    receipt = tmp_path / "receipt.json"
    # A well-formed receipt that differs only by harmless whitespace still
    # cannot exceed the bounded byte budget, even with a matching digest.
    padded = receipt.read_bytes().ljust(replay._MAX_RECEIPT_BYTES + 1, b" ")
    receipt.write_bytes(padded)
    result = replay.compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=sha256(padded).hexdigest())
    assert result.state == "unscorable" and result.baseline_status is None


def test_canonical_retrieval_does_not_depend_on_sqlite_even_after_offline_import(monkeypatch):
    from agent_memory_context_manager import lesson_fts5_replay  # noqa: F401
    from agent_memory_context_manager.lesson_retrieval_orchestrator import orchestrate_lesson_retrieval
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("canonical retrieval must not use FTS5"))
    result = orchestrate_lesson_retrieval(
        _request(library_hints=("sqlite",)),
        execute_read=lambda _: {"results": [_notion_row(1, "sqlite")], "has_more": False, "next_cursor": None},
        independent_assessment=True,
    )
    assert result.lesson_retrieval_status.value == "sufficient"
    assert result.selected_lesson_ids == ("LL-1",)
    assert not result.authority_created


def test_snapshot_rejects_canonical_reader_that_did_not_consume_all_pages(tmp_path, monkeypatch):
    from agent_memory_context_manager import lesson_fts5_replay as replay
    req = _request(library_hints=("sqlite",))
    pages = [
        {"results": [_notion_row(1, "sqlite")], "has_more": True, "next_cursor": "later"},
        {"results": [], "has_more": False, "next_cursor": None},
    ]
    digest = _capture(tmp_path, req, pages)
    canonical = replay.orchestrate_lesson_retrieval

    def stops_early(request, *, execute_read, independent_assessment):
        def truncated_read(query):
            # Simulate a replay consumer that mistakes page one for the end.
            return {**execute_read(query), "has_more": False, "next_cursor": None}
        return canonical(request, execute_read=truncated_read, independent_assessment=independent_assessment)

    monkeypatch.setattr(replay, "orchestrate_lesson_retrieval", stops_early)
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("partial canonical replay must not score"))
    result = replay.compare_frozen_snapshot(req, tmp_path, approved_receipt_sha256=digest)
    assert result.state == "unscorable" and result.reason == "canonical-replay-incomplete"


def test_short_lexical_tokens_and_exact_query_budget_are_preserved():
    # The lower bound and inclusive 64-token limit are part of the offline
    # query contract; both boundary shifts survived the first hosted campaign.
    two = CodingKnowledgeRequest(task_reference="Opaque", capability_keywords=("db",))
    assert shadow._query(two) == '"db"'
    exact = CodingKnowledgeRequest(
        task_reference="Opaque",
        capability_keywords=(" ".join(f"term{i:02d}" for i in range(64)),),
    )
    query = shadow._query(exact)
    assert query is not None
    assert len(query.split(" OR ")) == 64
    beyond = CodingKnowledgeRequest(
        task_reference="Opaque",
        capability_keywords=(" ".join(f"term{i:02d}" for i in range(65)),),
    )
    assert shadow._query(beyond) is None


def test_offline_replay_rejects_each_non_full_snapshot_route_independently(tmp_path, monkeypatch):
    # Neither a known-reference request nor a previously attempted retrieval
    # can be mislabeled as a complete workspace snapshot. An OR->AND mutmut
    # survivor in compare_frozen_snapshot used to escape these cases.
    from agent_memory_context_manager.coding_knowledge_selection import RetrievalEscalation
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request(library_hints=("sqlite",))
    pin = _capture(tmp_path, req, [{
        "results": [_notion_row(1, "sqlite")], "has_more": False, "next_cursor": None,
    }])
    monkeypatch.setattr(
        replay, "_read_pinned",
        lambda *_args, **_kwargs: pytest.fail("route must refuse before reading any snapshot"),
    )
    for changed in (
        replace(req, known_knowledge_refs=("LL-1",)),
        replace(req, attempted_retrieval=(RetrievalEscalation.FILTERED_DATA_SOURCE_QUERY,)),
        CodingKnowledgeRequest(task_reference="Opaque", specialized_knowledge_required=False),
    ):
        result = replay.compare_frozen_snapshot(
            changed, tmp_path, approved_receipt_sha256=pin,
        )
        assert (result.state, result.reason, result.baseline_ids, result.shadow_ids) == (
            "unscorable", "request-not-full-snapshot-route", (), (),
        )


def test_pinned_reader_accepts_exact_budget_and_rejects_one_extra_byte(tmp_path):
    # Exact byte budgets catch off-by-one readers and prevent unbounded
    # allocation even if the approved digest matches the supplied file.
    from hashlib import sha256
    from agent_memory_context_manager.lesson_fts5_replay import _read_pinned
    import json

    payload = b'{"safe":true}'
    target = tmp_path / "bounded.json"
    target.write_bytes(payload)
    digest = sha256(payload).hexdigest()
    assert _read_pinned(target, digest, len(payload)) == {"safe": True}
    with pytest.raises(ValueError):
        _read_pinned(target, digest, len(payload) - 1)
    # A substituted digest must not be mistaken for approved bytes.
    with pytest.raises(ValueError):
        _read_pinned(target, "0" * 64, len(payload))
    assert json.loads(payload) == {"safe": True}


def test_canonical_unavailable_never_promotes_fts5_even_with_no_incomplete_code(tmp_path, monkeypatch):
    # Canonical fallback can be caused by conditions other than an explicit
    # pagination-incomplete diagnostic. Neither permits shadow scoring.
    from agent_memory_context_manager import lesson_fts5_replay as replay
    from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus

    req = _request(library_hints=("sqlite",))
    digest = _capture(tmp_path, req, [{
        "results": [_notion_row(1, "sqlite")], "has_more": False,
        "next_cursor": None,
    }])
    original = replay.orchestrate_lesson_retrieval

    def unavailable(request, *, execute_read, independent_assessment):
        value = original(
            request, execute_read=execute_read,
            independent_assessment=independent_assessment,
        )
        return replace(
            value,
            lesson_retrieval_status=LessonRetrievalStatus.UNAVAILABLE_SAFE_FALLBACK,
        )

    monkeypatch.setattr(replay, "orchestrate_lesson_retrieval", unavailable)
    monkeypatch.setattr(
        shadow.sqlite3, "connect",
        lambda *_args, **_kwargs: pytest.fail("canonical unavailable must not score"),
    )
    result = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=digest,
    )
    assert (result.state, result.reason, result.baseline_status) == (
        "unscorable", "canonical-unavailable", "unavailable-safe-fallback",
    )
    assert not result.shadow_ids and not result.unqualified_lexical_leads


def test_read_pinned_rejects_symlink_and_missing_files_even_if_digest_matches(tmp_path):
    from hashlib import sha256
    from agent_memory_context_manager.lesson_fts5_replay import _read_pinned

    target = tmp_path / "trusted.json"
    payload = b'{"results":[]}'
    target.write_bytes(payload)
    pin = sha256(payload).hexdigest()
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        _read_pinned(link, pin, len(payload))
    with pytest.raises(ValueError):
        _read_pinned(tmp_path / "missing.json", pin, len(payload))


@pytest.mark.parametrize("args", [
    [],
    ["--snapshot", "/tmp/none", "--approved-receipt-sha256", "0" * 64],
    ["--request", "/tmp/none", "--approved-receipt-sha256", "0" * 64],
    ["--request", "/tmp/none", "--snapshot", "/tmp/none"],
])
def test_offline_cli_requires_every_input_before_read(args, monkeypatch):
    # A removed required=True flag must not turn an omitted identity or pin
    # into a normal scored or 'unscorable' invocation.
    from agent_memory_context_manager import lesson_fts5_replay as replay
    monkeypatch.setattr(
        replay, "_read_pinned",
        lambda *_a, **_kw: pytest.fail("missing command-line input must not read a file"),
    )
    with pytest.raises(SystemExit) as exc:
        replay.main(args)
    assert exc.value.code == 2


def test_pinned_reader_never_uses_unbounded_or_overread_call(tmp_path, monkeypatch):
    """The one-byte lookahead must bound actual IO, not only reject after reading."""
    import io
    from hashlib import sha256
    from agent_memory_context_manager.lesson_fts5_replay import _read_pinned

    payload = b'{"checked":true}'
    target = tmp_path / "page.json"
    target.write_bytes(payload)
    real_open = type(target).open
    calls = []

    class AuditedRead(io.BytesIO):
        def read(self, count=-1):
            calls.append(count)
            assert count == len(payload) + 1, (
                "Snapshot reader must use exactly one-byte bounded lookahead"
            )
            return super().read(count)

    def audited_open(self, *args, **kwargs):
        if self == target:
            return AuditedRead(payload)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(type(target), "open", audited_open)
    assert _read_pinned(target, sha256(payload).hexdigest(), len(payload)) == {
        "checked": True,
    }
    assert calls == [len(payload) + 1]


def test_receipt_pin_validation_refuses_bad_type_length_and_alphabet_before_io(
    tmp_path, monkeypatch,
):
    """A missing or malformed custodian pin cannot touch the snapshot files."""
    from agent_memory_context_manager import lesson_fts5_replay as replay

    request = _request(library_hints=("sqlite",))
    monkeypatch.setattr(
        replay, "_read_pinned",
        lambda *_args, **_kwargs: pytest.fail("invalid approval pin reached disk"),
    )
    for invalid in (None, 123, [], "a" * 63, "a" * 65, "g" * 64, "A" * 64,
                    "X" * 64, "f" * 63 + "X"):
        result = replay.compare_frozen_snapshot(
            request, tmp_path, approved_receipt_sha256=invalid,
        )
        assert (result.state, result.reason, result.baseline_ids, result.shadow_ids) == (
            "unscorable", "snapshot-evidence-invalid-or-incomplete", (), (),
        )


def test_exact_maximum_normalized_row_bound_is_inclusive(monkeypatch):
    """A valid full-sized corpus is accepted; one row beyond the limit refuses."""
    monkeypatch.setattr(shadow, "SNAPSHOT_MAX_ROWS", 2)
    rows = _input()[:3]
    accepted = shadow.compare_fts5_shadow(_request(), rows[:2], snapshot_complete=True)
    assert accepted.state == "scored"
    refused = shadow.compare_fts5_shadow(_request(), rows, snapshot_complete=True)
    assert (refused.state, refused.reason) == (
        "unscorable", "record-bound-or-type-invalid",
    )
    assert not refused.shadow_ids


def test_canonical_preflight_receives_the_actual_bounded_ranking(monkeypatch):
    """A shadow scorer must not silently recompute the canonical order.

    Mutmut removed _ranked_order from the preflight call without causing the
    prior fixtures' selected IDs to change. This regression checks the
    interface contract across the existing rank/preflight boundary.
    """
    real_consume = shadow.consume_lesson_preflight
    seen = []

    def audited(request, lessons, *, _ranked_order=None):
        identities = tuple(row.lesson_id for row in lessons)
        assert _ranked_order is not None, "canonical full-pool order was discarded"
        assert len(_ranked_order) == len(set(identities))
        assert set(_ranked_order) == set(identities)
        seen.append(_ranked_order)
        return real_consume(request, lessons, _ranked_order=_ranked_order)

    monkeypatch.setattr(shadow, "consume_lesson_preflight", audited)
    result = shadow.compare_fts5_shadow(
        _request(), _input(), snapshot_complete=True,
    )
    assert result.state == "scored"
    assert len(seen) == 1
    assert seen[0] == result.baseline_shortlist_ids


def test_offline_query_budget_does_not_erase_canonical_shortlist(tmp_path, monkeypatch):
    from agent_memory_context_manager.lesson_fts5_replay import compare_frozen_snapshot

    request = CodingKnowledgeRequest(
        task_reference="Opaque", library_hints=("sqlite",),
        capability_keywords=(" ".join(f"term{i}" for i in range(65)),),
        specialized_knowledge_required=True,
    )
    digest = _capture(tmp_path, request, [
        {"results": [_notion_row(1, "sqlite")], "has_more": False, "next_cursor": None},
    ])
    monkeypatch.setattr(shadow.sqlite3, "connect", lambda *_: pytest.fail("over-budget lexical query opened SQLite"))
    result = compare_frozen_snapshot(request, tmp_path, approved_receipt_sha256=digest)
    assert (result.state, result.reason) == ("unscorable", "search-hints-absent-or-oversized")
    assert result.baseline_status == "sufficient"
    assert result.baseline_ids == result.baseline_shortlist_ids == ("LL-1",)
    assert result.shadow_ids == result.lexical_hit_ids == result.unqualified_lexical_leads == ()


def test_only_positive_text_can_supply_a_lexical_hit():
    # LL-2's exclusion does not fire but its text still must not become
    # a lexical lead. LL-3 must beat a non-hit inside the same bucket.
    rows = (
        _row(1, "Routine configuration"),
        _row(2, "Routine configuration", cases=("Do not apply to duplicate-validator generated fixture artifacts",)),
        _row(3, "Duplicate validators"),
    )
    for ordered in (rows, rows[::-1]):
        result = shadow.compare_fts5_shadow(_request(), ordered, snapshot_complete=True)
        assert result.state == "scored"
        assert result.shadow_ids == ("LL-3", "LL-1")
        assert result.lexical_hit_ids == ("LL-3",)
        assert result.unqualified_lexical_leads == ()


def test_frozen_snapshot_exact_page_budget_is_inclusive(tmp_path):
    """A 32-page complete receipt is valid; a 33-page receipt is never scored.

    The first hosted mutmut campaign (#4321) survived a mutation of the
    inclusive receipt-page bound to an exclusive bound.
    """
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request(library_hints=("sqlite",))

    def pages(count):
        return [
            {
                "results": [],
                "has_more": index < count - 1,
                "next_cursor": f"cursor-{index + 1}" if index < count - 1 else None,
            }
            for index in range(count)
        ]

    at_limit = tmp_path / "at-limit"
    at_limit.mkdir()
    pin = _capture(at_limit, req, pages(replay.SNAPSHOT_MAX_PAGES))
    accepted = replay.compare_frozen_snapshot(
        req, at_limit, approved_receipt_sha256=pin,
    )
    assert accepted.state == "scored"
    assert accepted.reason == "no-canonical-matches"
    assert accepted.shadow_ids == accepted.baseline_ids == ()

    beyond_limit = tmp_path / "beyond-limit"
    beyond_limit.mkdir()
    pin = _capture(beyond_limit, req, pages(replay.SNAPSHOT_MAX_PAGES + 1))
    rejected = replay.compare_frozen_snapshot(
        req, beyond_limit, approved_receipt_sha256=pin,
    )
    assert (rejected.state, rejected.reason) == (
        "unscorable", "snapshot-evidence-invalid-or-incomplete",
    )
    assert rejected.baseline_ids == rejected.shadow_ids == ()


@pytest.mark.parametrize("count,bad_count", [(0, False), (1, True)])
def test_frozen_snapshot_row_count_must_be_exact_int_not_equivalent_bool(
    tmp_path, count, bad_count,
):
    """Matching numeric values do not make JSON booleans valid row counts.

    In Python True == 1 and False == 0. The malformed receipt must be
    rejected even if its page bytes and newly approved digest are consistent.
    """
    import json
    from hashlib import sha256
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request(library_hints=("sqlite",))
    rows = [_notion_row(1, "sqlite")] if count else []
    pin = _capture(tmp_path, req, [{
        "results": rows, "has_more": False, "next_cursor": None,
    }])
    baseline = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=pin,
    )
    assert baseline.state == "scored"

    receipt_path = tmp_path / "receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["pages"][0]["rows"] == count
    receipt["pages"][0]["rows"] = bad_count
    altered_bytes = json.dumps(receipt).encode("utf-8")
    receipt_path.write_bytes(altered_bytes)
    rejected = replay.compare_frozen_snapshot(
        req, tmp_path,
        approved_receipt_sha256=sha256(altered_bytes).hexdigest(),
    )
    assert (rejected.state, rejected.reason) == (
        "unscorable", "snapshot-evidence-invalid-or-incomplete",
    )
    assert rejected.baseline_ids == rejected.shadow_ids == ()


def test_frozen_replay_accepts_exact_page_size_without_truncation(tmp_path):
    """The 100-row provider page boundary is inclusive in replay, not 99."""
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request(library_hints=("sqlite",))
    page = {
        "results": [_notion_row(1, "sqlite") for _ in range(replay.SNAPSHOT_PAGE_SIZE)],
        "has_more": False,
        "next_cursor": None,
    }
    pin = _capture(tmp_path, req, [page])
    accepted = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=pin,
    )
    assert accepted.state == "scored"
    assert accepted.baseline_status == "sufficient"
    assert accepted.baseline_ids == ("LL-1",)


def test_index_join_separators_cannot_inject_query_tokens():
    """Two approved cases/keywords must not add synthetic searchable words."""
    req = CodingKnowledgeRequest(
        task_reference="Opaque", capability_keywords=("xx",),
        specialized_knowledge_required=True,
    )
    row = replace(
        _row(1, "Routine configuration", cases=(
            "Apply when alpha", "Use for beta",
        )), keywords=("kappa", "lambda"),
    )
    result = shadow.compare_fts5_shadow(req, (row,), snapshot_complete=True)
    assert result.state == "scored"
    assert not result.lexical_hit_ids
    assert not result.unqualified_lexical_leads


def test_empty_corpus_uses_canonical_independent_assessment(tmp_path):
    """The replay must preserve the canonical completed-read not-needed result."""
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = CodingKnowledgeRequest(
        task_reference="Opaque", capability_keywords=("no-such-lesson",),
        specialized_knowledge_required=True,
    )
    pin = _capture(tmp_path, req, [{
        "results": [], "has_more": False, "next_cursor": None,
    }])
    report = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=pin,
    )
    assert report.state == "scored"
    assert report.baseline_status == "not-needed"
    assert report.baseline_ids == report.shadow_ids == ()


def test_postmerge_bad_page_shapes_refuse_before_canonical_replay(tmp_path, monkeypatch):
    """Surviving mutmut 110/111: no malformed signed page may reach CKR11."""
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request()
    monkeypatch.setattr(
        replay, "orchestrate_lesson_retrieval",
        lambda *_args, **_kwargs: pytest.fail("invalid page reached canonical retrieval"),
    )
    malformed = (
        {"results": [_notion_row(1, "sqlite")] * (replay.SNAPSHOT_PAGE_SIZE + 1),
         "has_more": False, "next_cursor": None},
        {"results": ["not a Notion page"], "has_more": False, "next_cursor": None},
        {"results": {}, "has_more": False, "next_cursor": None},
    )
    for index, page in enumerate(malformed):
        directory = tmp_path / f"invalid-{index}"
        directory.mkdir()
        pin = _capture(directory, req, [page])
        result = replay.compare_frozen_snapshot(
            req, directory, approved_receipt_sha256=pin,
        )
        assert (result.state, result.reason) == (
            "unscorable", "snapshot-evidence-invalid-or-incomplete",
        )
        assert result.baseline_status is None
        assert result.shadow_ids == ()


def test_postmerge_canonical_incomplete_diagnostic_cannot_be_ignored(
    tmp_path, monkeypatch,
):
    """Surviving mutmut 204-206: verified pages do not override CKR11 refusal."""
    from dataclasses import replace as dataclass_replace
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request()
    pin = _capture(tmp_path, req, [{
        "results": [], "has_more": False, "next_cursor": None,
    }])
    canonical = replay.orchestrate_lesson_retrieval

    def incomplete_result(*args, **kwargs):
        original = canonical(*args, **kwargs)
        return dataclass_replace(
            original,
            retrieval_diagnostics={
                **original.retrieval_diagnostics,
                "incomplete_reason_code": "synthetic-provider-incomplete",
            },
        )

    monkeypatch.setattr(replay, "orchestrate_lesson_retrieval", incomplete_result)
    monkeypatch.setattr(
        shadow.sqlite3, "connect",
        lambda *_a, **_kw: pytest.fail("incomplete canonical result opened FTS5"),
    )
    result = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=pin,
    )
    assert (result.state, result.reason) == (
        "unscorable", "canonical-replay-incomplete",
    )
    assert result.shadow_ids == ()


def test_postmerge_normalization_count_mismatch_has_closed_machine_code(
    tmp_path, monkeypatch,
):
    """Surviving mutmut 253-261: normalized corpus mismatch is not scorable."""
    from agent_memory_context_manager import lesson_fts5_replay as replay

    req = _request(library_hints=("sqlite",))
    pin = _capture(tmp_path, req, [{
        "results": [_notion_row(1, "sqlite")],
        "has_more": False, "next_cursor": None,
    }])

    def refuse_normalization(_row):
        raise ValueError("synthetic private normalization detail")

    monkeypatch.setattr(replay, "normalize_lesson_row", refuse_normalization)
    monkeypatch.setattr(
        shadow.sqlite3, "connect",
        lambda *_a, **_kw: pytest.fail("mismatched normalized rows opened FTS5"),
    )
    result = replay.compare_frozen_snapshot(
        req, tmp_path, approved_receipt_sha256=pin,
    )
    assert (result.state, result.reason) == (
        "unscorable", "normalized-corpus-mismatch",
    )
    assert "synthetic private" not in str(result)
    assert result.shadow_ids == ()


def test_postmerge_invalid_canonical_data_has_closed_machine_code(monkeypatch):
    """Surviving mutmut 279-286: preserve finite failure state and reason."""
    def invalid_canonical(*_args, **_kwargs):
        raise ValueError("synthetic private canonical error")

    monkeypatch.setattr(shadow, "_bound_relevant_lessons_with_order", invalid_canonical)
    result = shadow.compare_fts5_shadow(_request(), _input(), snapshot_complete=True)
    assert (result.state, result.reason) == (
        "unscorable", "canonical-data-invalid",
    )
    assert "synthetic private" not in str(result)
    assert result.baseline_ids == result.shadow_ids == ()


def test_hint_parsing_does_not_grow_with_the_pool(monkeypatch):
    import agent_memory_context_manager.coding_knowledge_selection as selection

    original, calls = selection._hint_tokens, []

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(selection, "_hint_tokens", counted)
    counts = []
    for pool in (1, 30):
        calls.clear()
        rows = tuple(
            replace(_row(number, f"Lesson {number}"),
                    applicability_cases=("existing functions",))
            for number in range(pool)
        )
        result = shadow.compare_fts5_shadow(_request(), rows, snapshot_complete=True)
        assert result.state == "scored"
        counts.append(len(calls))
    assert counts[0] == counts[1] > 0
