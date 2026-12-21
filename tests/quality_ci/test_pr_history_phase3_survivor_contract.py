"""Extra Phase 3 survivor-directed assertions over public advisory contracts.

No network, no private review data, no CKR2/CKR6 authority. Tests execute in
the canonical checkout and the isolated mutmut workspace without changing
the production target set.
"""
from dataclasses import replace
import hashlib

import pytest

from agent_memory_context_manager import pr_history_phase3 as p
from agent_memory_context_manager.pr_history_index import (
    HistoricalPrEvidence, HistoryProbe, evidence_digest,
)

REPO = "demo/repo"
HEAD = "a" * 40
STAMP = "2026-12-21T00:00:00Z"
PATH = "src/review/processor.py"


def evidence(n, path=PATH):
    row = HistoricalPrEvidence(
        repository=REPO, pr_number=n, merge_commit_sha="c" * 40,
        outcome="merged", matched_paths=(path,), matched_symbols=(),
        finding_disposition="none",
        canonical_url=f"https://github.com/{REPO}/pull/{n}",
        observed_at=STAMP, source_digest="0" * 64,
    )
    return replace(row, source_digest=evidence_digest(row))


def page(i, rows, more=False):
    return p.HistoricalPage(
        repository=REPO, task_head_sha=HEAD, number=i,
        records=tuple(rows), has_more=more,
    )


def stage(rows=(1,)):
    return p.stage_history_pages(
        [page(1, [evidence(n) for n in rows])],
        repository=REPO, task_head_sha=HEAD,
    )


def test_stage_exact_four_page_limit_and_fifth_page_refusal():
    complete = [page(i, [], more=(i < 4)) for i in range(1, 5)]
    result = p.stage_history_pages(
        complete, repository=REPO, task_head_sha=HEAD,
    )
    assert result.records == ()
    assert result.complete is True
    assert result.authoritative is False
    assert len(result.corpus_sha256) == 64
    oversize = [page(i, [], more=(i < 5)) for i in range(1, 6)]
    with pytest.raises(ValueError) as error:
        p.stage_history_pages(oversize, repository=REPO, task_head_sha=HEAD)
    assert str(error.value) == "history-page-count-invalid"


def test_stage_exact_record_limits_and_no_partial_acceptance():
    def pages(size):
        records = [evidence(n) for n in range(1, size + 1)]
        blocks = [records[i:i + 50] for i in range(0, size, 50)]
        return [page(i + 1, block, more=(i + 1 < len(blocks)))
                for i, block in enumerate(blocks)]
    result = p.stage_history_pages(
        pages(128), repository=REPO, task_head_sha=HEAD)
    assert len(result.records) == 128
    assert result.records[0].pr_number == 1
    assert result.records[-1].pr_number == 128
    with pytest.raises(ValueError) as error:
        p.stage_history_pages(
            pages(129), repository=REPO, task_head_sha=HEAD)
    assert str(error.value) == "history-record-limit"


def test_stage_exact_non_boolean_page_token_and_terminal_refusal():
    good = page(1, [evidence(1)])
    for bad in (
        replace(good, has_more=1),
        replace(good, has_more="no"),
        replace(good, number=True),
        replace(good, number=0),
        replace(good, records=[evidence(1)]),
        replace(good, records=tuple(evidence(i) for i in range(1, 52))),
    ):
        with pytest.raises(ValueError) as error:
            p.stage_history_pages([bad], repository=REPO, task_head_sha=HEAD)
        assert str(error.value) == "history-page-invalid-or-stale"
    with pytest.raises(ValueError) as error:
        p.stage_history_pages(
            [replace(good, has_more=True)],
            repository=REPO, task_head_sha=HEAD)
    assert str(error.value) == "history-pages-incomplete"


def test_stage_conflict_and_record_repository_failure_are_distinct():
    row = evidence(1)
    conflict = evidence(1, path="src/other/file.py")
    with pytest.raises(ValueError) as error:
        p.stage_history_pages(
            [page(1, [row, conflict])],
            repository=REPO, task_head_sha=HEAD)
    assert str(error.value) == "history-pr-conflict"
    foreign = replace(evidence(2), repository="else/repo")
    foreign = replace(
        foreign, canonical_url="https://github.com/else/repo/pull/2")
    foreign = replace(foreign, source_digest=evidence_digest(foreign))
    with pytest.raises(ValueError) as error:
        p.stage_history_pages(
            [page(1, [foreign])],
            repository=REPO, task_head_sha=HEAD)
    assert str(error.value) == "history-record-repository-mismatch"


@pytest.mark.parametrize("bad,expected", [
    ({"number": False}, "history-github-pr-invalid"),
    ({"number": 0}, "history-github-pr-invalid"),
    ({"number": 10000001}, "history-github-pr-invalid"),
    ({"merge_commit_sha": False}, "history-github-pr-invalid"),
    ({"merge_commit_sha": None}, "history-github-pr-invalid"),
    ({"updated_at": 123}, "history-github-pr-invalid"),
    ({"updated_at": "not-a-date"}, "history-github-pr-invalid"),
])
def test_merged_record_invalid_field_reason_is_exact(bad, expected):
    raw = dict(number=31, merge_commit_sha="c" * 40, updated_at=STAMP)
    raw.update(bad)
    with pytest.raises(ValueError) as error:
        p._merged_record(REPO, raw, (PATH,))
    assert str(error.value) == expected


def test_merged_record_full_public_metadata_and_no_fix_inference():
    raw = dict(number=31, merge_commit_sha="d" * 40,
               updated_at="2026-12-21T13:55:59Z")
    result = p._merged_record(REPO, raw, (PATH,))
    assert result.repository == REPO
    assert result.pr_number == 31
    assert result.merge_commit_sha == "d" * 40
    assert result.outcome == "merged"
    assert result.matched_paths == (PATH,)
    assert result.matched_symbols == ()
    assert result.finding_disposition == "none"
    assert result.canonical_url == "https://github.com/demo/repo/pull/31"
    assert result.observed_at == "2026-12-21T13:55:59Z"
    assert result.source_digest == evidence_digest(result)
    assert result.authoritative is False


def test_two_git_hub_pages_have_exact_paths_and_proven_terminal():
    visited = []
    def get(url):
        visited.append(url)
        if "/files?" in url:
            return [{"filename": PATH}]
        if url.endswith("page=1"):
            return [
                dict(number=n, merged_at=STAMP, updated_at=STAMP,
                     merge_commit_sha="c" * 40)
                for n in range(50, 0, -1)
            ]
        assert url.endswith("page=2")
        return [
            dict(number=51, merged_at=STAMP, updated_at=STAMP,
                 merge_commit_sha="d" * 40),
        ]
    pages = p.collect_merged_pr_pages(
        get, repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    assert [p.number for p in pages] == [1, 2]
    assert [p.has_more for p in pages] == [True, False]
    assert [len(p.records) for p in pages] == [50, 1]
    assert {row.pr_number for group in pages for row in group.records} == set(range(1, 52))
    assert pages[1].records[0].merge_commit_sha == "d" * 40
    assert visited[0] == (
        "/repos/demo/repo/pulls?state=closed&sort=updated"
        "&direction=desc&per_page=50&page=1")
    assert visited[-2] == (
        "/repos/demo/repo/pulls?state=closed&sort=updated"
        "&direction=desc&per_page=50&page=2")
    assert visited[-1] == "/repos/demo/repo/pulls/51/files?per_page=100&page=1"
    assert len(visited) == 53


def test_collection_emits_empty_complete_without_fabricated_rows():
    visited = []
    def get(url):
        visited.append(url)
        assert url.endswith("&page=1")
        return []
    pages = p.collect_merged_pr_pages(
        get, repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    assert len(pages) == 1
    assert pages[0].records == ()
    assert pages[0].has_more is False
    assert visited == [
        "/repos/demo/repo/pulls?state=closed&sort=updated"
        "&direction=desc&per_page=50&page=1"]


def test_probe_receipt_digest_mismatch_is_refused_exactly(monkeypatch):
    item = stage()
    raw = b"synthetic-snapshot-fixture"
    known_digest = hashlib.sha256(raw).hexdigest()
    calls = []
    monkeypatch.setattr(p, "build_synthetic_snapshot",
                        lambda records, *, task_head_sha: raw)

    def fake_probe(path, **kwargs):
        calls.append((path.name, path.read_bytes(), kwargs))
        return HistoryProbe("scored", "unqualified-pr-history-only",
                            (), "0" * 64)
    monkeypatch.setattr(p, "probe_synthetic_snapshot", fake_probe)
    result = p.discover_history(
        item, repository=REPO, task_head_sha=HEAD,
        changed_paths=(PATH,), enabled=True)
    assert result.state == "unavailable"
    assert result.reason == "history-snapshot-mismatch"
    assert result.leads == ()
    assert calls[0][0] == "history.sqlite"
    assert calls[0][1] == raw
    assert calls[0][2]["approved_sha256"] == known_digest
    assert calls[0][2]["task_head_sha"] == HEAD
    assert calls[0][2]["repository"] == REPO
    assert calls[0][2]["changed_paths"] == (PATH,)
    assert calls[0][2]["changed_symbols"] == ()


def test_discovery_preserves_scored_receipt_when_exact_digest_matches(monkeypatch):
    item = stage()
    raw = b"synthetic-snapshot-fixture"
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(p, "build_synthetic_snapshot",
                        lambda records, *, task_head_sha: raw)
    monkeypatch.setattr(
        p, "probe_synthetic_snapshot",
        lambda path, **kwargs: HistoryProbe(
            "scored", "unqualified-pr-history-only", (), digest))
    result = p.discover_history(
        item, repository=REPO, task_head_sha=HEAD,
        changed_paths=(PATH,), enabled=True)
    assert result.state == "scored"
    assert result.reason == "unqualified-pr-history-only"
    assert result.snapshot_sha256 == digest


def test_discovery_rejects_wrong_type_context_without_building_snapshot(monkeypatch):
    item = stage()
    def never(*args, **kwargs):
        pytest.fail("oversized or malformed context built a snapshot")
    monkeypatch.setattr(p, "build_synthetic_snapshot", never)
    for changed_paths, changed_symbols in (
        ([PATH], ()), ((PATH,), ["matching_symbol"]),
        (tuple(PATH for _ in range(9)), ()),
        ((), tuple("s" + str(i) for i in range(9))),
    ):
        result = p.discover_history(
            item, repository=REPO, task_head_sha=HEAD,
            changed_paths=changed_paths, changed_symbols=changed_symbols,
            enabled=True)
        assert result.state == "unscorable"
        assert result.reason == "history-context-over-bound"
        assert result.leads == ()



def test_exact_pr_identity_upper_bound_and_invalid_get_contract():
    good = dict(number=10_000_000, merge_commit_sha="c" * 40,
                updated_at=STAMP)
    assert p._merged_record(REPO, good, (PATH,)).pr_number == 10_000_000
    for bad in (0, False, 10_000_001):
        def get(url):
            if "/files?" in url:
                return [{"filename": PATH}]
            return [dict(good, number=bad, merged_at=STAMP)]
        with pytest.raises(ValueError) as error:
            p.collect_merged_pr_pages(
                get, repository=REPO, task_head_sha=HEAD,
                updated_since=STAMP)
        assert str(error.value) == "history-github-pr-invalid"
    with pytest.raises(TypeError) as error:
        p.collect_merged_pr_pages(
            None, repository=REPO, task_head_sha=HEAD,
            updated_since=STAMP)
    assert str(error.value) == "history-get-json-required"
    with pytest.raises(ValueError) as error:
        p.collect_merged_pr_pages(
            lambda _: [], repository=REPO, task_head_sha=HEAD,
            updated_since="invalid")
    assert str(error.value) == "history-cutoff-invalid"


def test_merged_collection_exact_eight_paths_and_ninth_refused():
    row = [dict(number=17, merged_at=STAMP, updated_at=STAMP,
                merge_commit_sha="c" * 40)]
    def get(url):
        if "/files?" in url:
            return [{"filename": f"src/file{i}.py"} for i in range(8)]
        return row
    pages = p.collect_merged_pr_pages(
        get, repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    assert pages[0].records[0].matched_paths == tuple(
        f"src/file{i}.py" for i in range(8))
    def over(url):
        if "/files?" in url:
            return [{"filename": f"src/file{i}.py"} for i in range(9)]
        return row
    with pytest.raises(ValueError) as error:
        p.collect_merged_pr_pages(
            over, repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    assert str(error.value) == "history-pr-paths-exceed-bound"


def test_collection_skips_unmerged_and_keeps_later_merged_pr():
    def get(url):
        if "/files?" in url:
            return [{"filename": PATH}]
        return [
            dict(number=5, merged_at=None, updated_at=STAMP),
            dict(number=4, merged_at=STAMP, updated_at=STAMP,
                 merge_commit_sha="c" * 40),
        ]
    pages = p.collect_merged_pr_pages(
        get, repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    assert [row.pr_number for row in pages[0].records] == [4]


def test_exact_discovery_context_maximum_is_accepted(monkeypatch):
    item = stage()
    raw = b"verified-fixture"
    digest = hashlib.sha256(raw).hexdigest()
    calls = []
    monkeypatch.setattr(
        p, "build_synthetic_snapshot",
        lambda records, *, task_head_sha: raw)
    def probe(path, **kwargs):
        calls.append(kwargs)
        return HistoryProbe("scored", "unqualified-pr-history-only", (), digest)
    monkeypatch.setattr(p, "probe_synthetic_snapshot", probe)
    paths = tuple(f"src/file{i}.py" for i in range(8))
    symbols = tuple(f"symbol_{i}" for i in range(8))
    result = p.discover_history(
        item, repository=REPO, task_head_sha=HEAD,
        changed_paths=paths, changed_symbols=symbols, enabled=True)
    assert result.state == "scored"
    assert calls[0]["changed_paths"] == paths
    assert calls[0]["changed_symbols"] == symbols


def test_discovery_default_is_disabled_without_accessing_stage():
    result = p.discover_history(
        object(), repository=REPO, task_head_sha=HEAD,
        changed_paths=(PATH,))
    assert (result.state, result.reason, result.leads) == (
        "unscorable", "history-discovery-disabled", ())
