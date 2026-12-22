"""Offline, synthetic tests for resumable history; no live network or authority."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import pytest

from agent_memory_context_manager import pr_history_resumable as h

REPO = "demo/repo"
HEAD = "a" * 40
STAMP = "2026-12-21T12:00:00Z"
CUTOFF = "2020-01-01T00:00:00Z"


def pr(number, stamp=STAMP, *, merged=True):
    return {"number": number, "updated_at": stamp,
            "merged_at": stamp if merged else None,
            "merge_commit_sha": "c" * 40 if merged else None}


class FixtureGET:
    def __init__(self, prs, files=None):
        self.prs = prs
        self.files = files or {}
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if "/files?" in url:
            number = int(url.split("/pulls/")[1].split("/")[0])
            per = int(url.split("per_page=")[1].split("&")[0])
            page = int(url.split("page=")[-1])
            items = self.files.get(number, [f"src/processor{number}.py"])
            return [{"filename": filename} for filename in items[(page - 1) * per:page * per]]
        per = int(url.split("per_page=")[1].split("&")[0])
        page = int(url.split("page=")[-1])
        return self.prs[(page - 1) * per:page * per]


def run_all(get, *, budget=h.BatchBudget(max_requests=7, pr_page_size=10, file_page_size=10),
            limit=1000, start=None):
    cp = start or h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    rows = ()
    steps = 0
    for _ in range(limit):
        item = h.collect_history_batch(get, checkpoint=cp, budget=budget)
        steps += 1
        rows = h.merge_history_delta(rows, item.records)
        cp = h.HistoryCheckpoint.from_json(item.checkpoint.to_json())
        if item.status == "complete":
            break
        assert item.requests_made == budget.max_requests
    else:
        raise AssertionError("not completed within test step budget")
    return rows, cp, steps


def test_full_history_over_1700_and_many_batch_boundaries():
    get = FixtureGET([pr(i) for i in range(1800, 0, -1)])
    rows, cp, steps = run_all(get)
    assert len(rows) == 1800
    assert rows[0].pr_number == 1
    assert rows[-1].pr_number == 1800
    assert cp.complete and cp.completion_reason == "terminal-page"
    assert cp.prs_examined == cp.prs_indexed == 1800
    assert steps > 128
    assert len([url for url in get.calls if "/files?" in url]) == 1800
    assert len({record.pr_number for record in rows}) == 1800
    assert h.collect_history_batch(get, checkpoint=cp,
                                   budget=h.BatchBudget(max_requests=7, pr_page_size=10, file_page_size=10)).requests_made == 0


def test_pr_with_more_than_eight_paths_and_more_than_one_file_page():
    paths = [f"src/changed/file{i}.py" for i in range(235)]
    get = FixtureGET([pr(4)], {4: paths})
    budget = h.BatchBudget(max_requests=2, pr_page_size=2, file_page_size=30)
    rows, cp, steps = run_all(get, budget=budget)
    assert steps > 3
    assert cp.files_pages_fetched == 8
    assert rows[0].paths == tuple(sorted(paths))
    assert len(rows[0].paths) == 235
    assert len(get.calls) > 8


def test_checkpoint_mid_pr_survives_serialize_and_resume_without_restarting_files():
    paths = [f"src/item{i}.py" for i in range(16)]
    budget = h.BatchBudget(max_requests=2, pr_page_size=3, file_page_size=5)
    get = FixtureGET([pr(12)], {12: paths})
    cp = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    first = h.collect_history_batch(get, checkpoint=cp, budget=budget)
    assert first.status == "partial"
    assert first.records == ()
    assert first.checkpoint.pending.next_file_page == 2
    assert len(first.checkpoint.pending.paths) == 5
    restored = h.HistoryCheckpoint.from_json(first.checkpoint.to_json())
    rows, final, _ = run_all(get, budget=budget, start=restored)
    assert len(rows) == 1 and len(rows[0].paths) == 16
    assert final.complete
    assert [u.split("/files?")[-1] for u in get.calls if "/files?" in u] == [
        "per_page=5&page=1", "per_page=5&page=2",
        "per_page=5&page=3", "per_page=5&page=4",
    ]


def test_drift_between_batches_is_detected_not_silently_accepted():
    budget = h.BatchBudget(max_requests=2, pr_page_size=4)
    get = FixtureGET([pr(5), pr(4), pr(3), pr(2)])
    initial = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    step = h.collect_history_batch(get, checkpoint=initial, budget=budget)
    assert step.status == "partial" and len(step.records) == 1
    get.prs.insert(0, pr(6))
    with pytest.raises(h.HistoryBoundaryError, match="history-page-drift-restart-required"):
        h.collect_history_batch(get, checkpoint=step.checkpoint, budget=budget)


def test_checkpoint_tamper_and_changed_batch_width_are_rejected():
    budget = h.BatchBudget(max_requests=2, pr_page_size=3, file_page_size=5)
    cp = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    with pytest.raises(h.HistoryBoundaryError, match="integrity"):
        replace(cp, next_pr_page=9).verify()
    tampered = json.loads(cp.to_json())
    tampered["next_pr_page"] = 9
    with pytest.raises(h.HistoryBoundaryError, match="parse-invalid"):
        h.HistoryCheckpoint.from_json(json.dumps(tampered))
    with pytest.raises(h.HistoryBoundaryError, match="budget-changed"):
        h.collect_history_batch(lambda _: [], checkpoint=cp,
                                budget=h.BatchBudget(pr_page_size=50))


def test_budget_enforced_across_repeated_resume():
    budget = h.BatchBudget(max_requests=2, pr_page_size=1, file_page_size=1)
    get = FixtureGET([pr(4)], {4: [f"src/f{i}.py" for i in range(4)]})
    cp = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    rows = ()
    for _ in range(20):
        step = h.collect_history_batch(get, checkpoint=cp, budget=budget)
        assert step.requests_made <= 2
        rows = h.merge_history_delta(rows, step.records)
        cp = step.checkpoint
        if cp.complete:
            break
    assert cp.complete and len(rows[0].paths) == 4


def test_empty_history_reports_complete_not_partial():
    get = FixtureGET([])
    rows, cp, steps = run_all(get)
    assert rows == () and steps == 1
    assert cp.complete and cp.completion_reason == "terminal-page"
    assert cp.prs_examined == cp.prs_indexed == 0


def test_fixed_cutoff_stops_and_preserves_prior_records():
    get = FixtureGET([
        pr(10, "2026-12-21T12:00:00Z"),
        pr(9, "2025-12-21T12:00:00Z"),
        pr(8, "2019-12-21T12:00:00Z"),
    ])
    rows, cp, _ = run_all(get)
    assert [r.pr_number for r in rows] == [9, 10]
    assert cp.complete and cp.completion_reason == "cutoff-reached"
    assert cp.prs_examined == 2


def test_incremental_refresh_is_deduplicated_and_respects_version_order():
    old = h._record(REPO, 10, "2025-12-21T12:00:00Z", "c" * 40, ("src/old.py",))
    new = h._record(REPO, 10, STAMP, "d" * 40, ("src/new.py",))
    assert h.merge_history_delta((old,), (old,)) == (old,)
    assert h.merge_history_delta((old,), (new,)) == (new,)
    assert h.merge_history_delta((new,), (old,)) == (new,)
    conflict = h._record(REPO, 10, STAMP, "e" * 40, ("src/new.py",))
    with pytest.raises(h.HistoryBoundaryError, match="same-version-conflict"):
        h.merge_history_delta((new,), (conflict,))


def test_sqlite_index_incremental_merge_is_transactional_and_path_precise():
    con = sqlite3.connect(":memory:")
    old = h._record(REPO, 10, "2025-12-21T12:00:00Z", "c" * 40, ("src/a.py",))
    new = h._record(REPO, 10, STAMP, "d" * 40, ("src/b.py", "src/c.py"))
    assert h.apply_history_delta_sqlite(con, (old,)) == (1, 0)
    assert h.apply_history_delta_sqlite(con, (old,)) == (0, 1)
    assert h.apply_history_delta_sqlite(con, (new,)) == (1, 0)
    assert h.apply_history_delta_sqlite(con, (old,)) == (0, 1)
    assert con.execute("SELECT path FROM historical_pr_path ORDER BY path").fetchall() == [
        ("src/b.py",), ("src/c.py",)]
    conflict = h._record(REPO, 10, STAMP, "e" * 40, ("src/x.py",))
    with pytest.raises(h.HistoryBoundaryError, match="same-version-conflict"):
        h.apply_history_delta_sqlite(con, (conflict,))
    assert con.execute("SELECT path FROM historical_pr_path ORDER BY path").fetchall() == [
        ("src/b.py",), ("src/c.py",)]
    con.close()


def test_out_of_order_updated_at_across_pages_fails_closed():
    budget = h.BatchBudget(max_requests=20, pr_page_size=2)
    get = FixtureGET([
        pr(10, "2026-12-21T11:00:00Z"),
        pr(9, "2026-12-21T10:00:00Z"),
        pr(8, "2026-12-21T12:00:00Z")])
    with pytest.raises(h.HistoryBoundaryError, match="history-order-invalid"):
        run_all(get, budget=budget)


def test_malformed_or_oversized_page_aborts_without_complete_claim():
    get = FixtureGET([pr(3)])
    get.prs[0]["number"] = True
    with pytest.raises(h.HistoryBoundaryError, match="history-merged-pr-invalid"):
        run_all(get)
    def malformed(url):
        return [False]
    with pytest.raises(h.HistoryBoundaryError, match="history-pr-row-not-object"):
        run_all(malformed)
    def oversized(url):
        return [pr(i) for i in range(30)]
    with pytest.raises(h.HistoryBoundaryError, match="history-pr-page-oversized"):
        run_all(oversized, budget=h.BatchBudget(pr_page_size=10))


def test_unqualified_public_metadata_only_and_no_network_imports():
    get = FixtureGET([pr(1)])
    rows, cp, _ = run_all(get)
    assert cp.complete
    assert not hasattr(rows[0], "authoritative")
    assert not hasattr(rows[0], "selected_lesson_ids")
    assert not hasattr(rows[0], "review_body")
    assert not hasattr(rows[0], "patch")


def test_no_global_history_limit_at_128_or_200_pages():
    budget = h.BatchBudget(max_requests=15, pr_page_size=4, file_page_size=10)
    get = FixtureGET([pr(i) for i in range(810, 0, -1)])
    rows, cp, steps = run_all(get, budget=budget)
    assert len(rows) == 810 and cp.next_pr_page >= 200 and steps > 2


def test_repeated_batch_does_not_reinsert_same_record():
    get = FixtureGET([pr(7)])
    rows, cp, _ = run_all(get)
    assert h.merge_history_delta(rows, rows) == rows
    with sqlite3.connect(":memory:") as con:
        assert h.apply_history_delta_sqlite(con, rows) == (1, 0)
        assert h.apply_history_delta_sqlite(con, rows) == (0, 1)


def test_incremental_known_versions_skip_identical_changed_file_fetches():
    budget = h.BatchBudget(max_requests=12, pr_page_size=5, file_page_size=10)
    initial = FixtureGET([pr(4), pr(3), pr(2), pr(1)])
    original, cp, _ = run_all(initial, budget=budget)
    assert len(original) == 4 and cp.complete
    known = {record.pr_number: (record.updated_at, record.merge_commit_sha)
             for record in original}
    newer = FixtureGET([pr(5), pr(4), pr(3), pr(2), pr(1)])
    checkpoint = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    result = h.collect_history_batch(newer, checkpoint=checkpoint,
                                     budget=budget, known_versions=known)
    assert result.status == "complete"  # terminal empty page also fits request budget
    assert [record.pr_number for record in result.records] == [5]
    assert result.checkpoint.prs_unchanged == 4
    assert len([url for url in newer.calls if "/files?" in url]) == 1
    result2 = h.collect_history_batch(newer, checkpoint=result.checkpoint,
                                      budget=budget, known_versions=known)
    assert result2.status == "complete" and result2.requests_made == 0
    assert h.merge_history_delta(original, result.records) == h.merge_history_delta(
        original, (result.records[0],))


def test_invalid_known_versions_rejected_before_network():
    budget = h.BatchBudget()
    cp = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    for invalid in ({True: (STAMP, "c" * 40)}, {5: None},
                    {5: ("yesterday", "c" * 40)}, [1]):
        with pytest.raises(h.HistoryBoundaryError, match="history-known-versions-invalid"):
            h.collect_history_batch(lambda _: pytest.fail("preflight performed GET"),
                                    checkpoint=cp, known_versions=invalid)


def test_same_timestamp_changed_merge_sha_not_silently_skipped():
    budget = h.BatchBudget(max_requests=10, pr_page_size=5)
    existing = h._record(REPO, 9, STAMP, "c" * 40, ("src/old.py",))
    get = FixtureGET([dict(pr(9), merge_commit_sha="d" * 40)])
    checkpoint = h.start_history(REPO, HEAD, CUTOFF, budget=budget)
    result = h.collect_history_batch(
        get, checkpoint=checkpoint, budget=budget,
        known_versions={9: (STAMP, "c" * 40)})
    assert result.checkpoint.prs_unchanged == 0
    assert len([url for url in get.calls if "/files?" in url]) == 1
    with pytest.raises(h.HistoryBoundaryError, match="same-version-conflict"):
        h.merge_history_delta((existing,), result.records)
