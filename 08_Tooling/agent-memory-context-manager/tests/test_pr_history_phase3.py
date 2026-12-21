"""Phase 3 read-only history: no authority and fail-closed boundary tests."""
from dataclasses import replace

import pytest

from agent_memory_context_manager import pr_history_phase3 as p
from agent_memory_context_manager.pr_history_index import (
    HistoricalPrEvidence, evidence_digest,
)

HEAD = "a" * 40
REPO = "demo/repo"
PATH = "src/agent.py"
STAMP = "2026-12-21T00:00:00Z"


def record(n, *, path=PATH):
    item = HistoricalPrEvidence(
        repository=REPO, pr_number=n, merge_commit_sha="c" * 40,
        outcome="merged", matched_paths=(path,), matched_symbols=(),
        finding_disposition="none",
        canonical_url=f"https://github.com/{REPO}/pull/{n}",
        observed_at=STAMP, source_digest="0" * 64,
    )
    return replace(item, source_digest=evidence_digest(item))


def page(n, rows, more=False):
    return p.HistoricalPage(repository=REPO, task_head_sha=HEAD,
                            number=n, records=tuple(rows), has_more=more)


def test_stage_idempotent_delta_sorted_and_digest_bound():
    first = p.stage_history_pages([page(1, [record(2)])],
                                  repository=REPO, task_head_sha=HEAD)
    second = p.stage_history_pages(
        [page(1, [record(1), record(2)])],
        repository=REPO, task_head_sha=HEAD, previous=first)
    assert tuple(x.pr_number for x in second.records) == (1, 2)
    assert second.authoritative is False
    assert second.complete is True
    assert p.stage_history_pages([page(1, [record(2), record(1)])],
        repository=REPO, task_head_sha=HEAD) == second
    assert p.stage_history_pages([page(1, [record(2)])],
        repository=REPO, task_head_sha=HEAD, previous=second) == second
    assert len(second.corpus_sha256) == 64


@pytest.mark.parametrize("pages,reason", [
    ([], "history-page-count-invalid"),
    ([page(2, [record(1)])], "history-page-invalid-or-stale"),
    ([page(1, [record(1)], True)], "history-pages-incomplete"),
    ([page(1, [record(1)]), page(2, [record(2)])],
     "history-pages-incomplete"),
    ([page(1, [record(1)]), page(2, [record(2)])],
     "history-pages-incomplete"),
    ([page(1, [record(1), record(1)])], None),
    ([page(1, [record(1), record(1, path="src/other.py")])],
     "history-pr-conflict"),
])
def test_page_guards(pages, reason):
    if reason is None:
        assert len(p.stage_history_pages(
            pages, repository=REPO, task_head_sha=HEAD).records) == 1
    else:
        with pytest.raises(ValueError, match=reason):
            p.stage_history_pages(pages, repository=REPO, task_head_sha=HEAD)


def test_previous_tamper_and_changed_head_refused():
    old = p.stage_history_pages([page(1, [record(1)])],
                                repository=REPO, task_head_sha=HEAD)
    with pytest.raises(ValueError, match="history-stage-digest-mismatch"):
        p.stage_history_pages([page(1, [])], repository=REPO,
            task_head_sha=HEAD,
            previous=replace(old, corpus_sha256="0" * 64))
    with pytest.raises(ValueError, match="history-stage-invalid-or-stale"):
        p.stage_history_pages([page(1, [])], repository=REPO,
            task_head_sha=HEAD, previous=replace(old, task_head_sha="b" * 40))


def test_disabled_never_reads_or_indexes():
    def forbidden(_):
        raise AssertionError("disabled discovery must not read GitHub")
    stage, probe = p.collect_and_discover(
        forbidden, repository=REPO, task_head_sha=HEAD,
        updated_since=STAMP, changed_paths=(PATH,))
    assert stage is None
    assert probe.reason == "history-discovery-disabled"
    assert probe.leads == ()


def test_synthetic_get_and_discover_exact_path_only():
    urls = []
    def get(path):
        urls.append(path)
        if "/files?" in path:
            return [{"filename": PATH}]
        return [{
            "number": 10, "merged_at": STAMP,
            "updated_at": STAMP, "merge_commit_sha": "c" * 40,
        }]
    stage, probe = p.collect_and_discover(
        get, repository=REPO, task_head_sha=HEAD, updated_since=STAMP,
        changed_paths=(PATH,), enabled=True)
    assert stage is not None
    assert stage.authoritative is False
    assert probe.state == "scored"
    assert [x.pr_number for x in probe.leads] == [10]
    assert all(x.authoritative is False for x in probe.leads)
    assert len(urls) == 2
    assert "selected_lesson_ids" not in str(stage)


def test_empty_complete_is_not_unavailable_or_a_selected_lesson():
    stage = p.stage_history_pages([page(1, [])],
                                  repository=REPO, task_head_sha=HEAD)
    probe = p.discover_history(stage, repository=REPO, task_head_sha=HEAD,
                               changed_paths=(PATH,), enabled=True)
    assert (probe.state, probe.reason, probe.leads) == (
        "unscorable", "history-empty-complete", ())


@pytest.mark.parametrize("bad", [
    "invalid", None, {}, [1], [dict(number=10, merged_at=STAMP)],
])
def test_invalid_github_page_fails_closed(bad):
    with pytest.raises(ValueError):
        p.collect_merged_pr_pages(lambda _: bad, repository=REPO,
                                  task_head_sha=HEAD, updated_since=STAMP)


def test_full_page_without_proven_continuation_is_refused():
    calls = []
    def get(path):
        calls.append(path)
        if "/files?" in path:
            return [{"filename": PATH}]
        return [{
            "number": i + 1, "merged_at": STAMP, "updated_at": STAMP,
            "merge_commit_sha": "c" * 40,
        } for i in range(50)]
    with pytest.raises(ValueError, match="history-record-limit"):
        p.collect_merged_pr_pages(get, repository=REPO,
                                  task_head_sha=HEAD, updated_since=STAMP)
    assert calls


def test_stage_refuses_foreign_records():
    with pytest.raises(ValueError, match="record-invalid"):
        p.stage_history_pages([page(1, [replace(record(1), repository="else/repo")])],
                              repository=REPO, task_head_sha=HEAD)


def test_no_source_text_or_runtime_authority():
    stage = p.stage_history_pages([page(1, [record(1)])],
                                  repository=REPO, task_head_sha=HEAD)
    assert set(vars(p.HistoricalPage))  # the staging surface exists
    assert not hasattr(stage, "selected_lesson_ids")
    assert not hasattr(stage, "execution_authorized")
    assert not hasattr(stage, "review_body")


def test_two_page_complete_chain_is_advisory_and_sorted():
    stage = p.stage_history_pages(
        [page(1, [record(5)], True), page(2, [record(1)])],
        repository=REPO, task_head_sha=HEAD)
    assert tuple(r.pr_number for r in stage.records) == (1, 5)
    assert stage.complete is True and stage.authoritative is False


def test_stage_digest_changes_with_exact_head_and_records():
    initial = p.stage_history_pages([page(1, [record(1)])],
                                    repository=REPO, task_head_sha=HEAD)
    expanded = p.stage_history_pages([page(1, [record(1), record(2)])],
                                     repository=REPO, task_head_sha=HEAD)
    moved_head = "b" * 40
    moved = p.stage_history_pages(
        [replace(page(1, [record(1)]), task_head_sha=moved_head)],
        repository=REPO, task_head_sha=moved_head)
    assert len({initial.corpus_sha256, expanded.corpus_sha256,
                moved.corpus_sha256}) == 3


def test_stale_page_identity_and_nonboolean_pagination_fail_closed():
    altered = (
        replace(page(1, []), task_head_sha="b" * 40),
        replace(page(1, []), repository="other/repo"),
        replace(page(1, []), has_more=1),
        replace(page(1, []), number=True),
        replace(page(1, []), records=[]),
    )
    for bad in altered:
        with pytest.raises(ValueError, match="history-page-invalid-or-stale"):
            p.stage_history_pages([bad], repository=REPO, task_head_sha=HEAD)


def test_previous_stage_cannot_claim_authority_or_incompleteness():
    old = p.stage_history_pages([page(1, [record(1)])],
                                repository=REPO, task_head_sha=HEAD)
    for tampered in (replace(old, authoritative=True),
                     replace(old, complete=False),
                     replace(old, records=list(old.records)),
                     replace(old, corpus_sha256=None)):
        with pytest.raises(ValueError, match="history-stage-invalid-or-stale"):
            p.stage_history_pages([page(1, [])], repository=REPO,
                                  task_head_sha=HEAD, previous=tampered)


def test_previous_pr_conflict_and_duplicate_fail_closed():
    old = p.stage_history_pages([page(1, [record(1)])],
                                repository=REPO, task_head_sha=HEAD)
    with pytest.raises(ValueError, match="history-pr-conflict"):
        p.stage_history_pages([page(1, [record(1, path="src/changed.py")])],
                              repository=REPO, task_head_sha=HEAD,
                              previous=old)
    with pytest.raises(ValueError, match="history-stage-duplicate"):
        p.stage_history_pages([page(1, [])], repository=REPO,
                              task_head_sha=HEAD,
                              previous=replace(old, records=(record(1), record(1))))


def test_invalid_head_and_repository_identity_fail_closed():
    for bad_repo in (None, "bad", "bad/path?query=x"):
        with pytest.raises(ValueError):
            p.stage_history_pages([page(1, [])],
                                  repository=bad_repo, task_head_sha=HEAD)
    for bad_head in ("bad", "g" * 40, None):
        with pytest.raises(ValueError):
            p.stage_history_pages([page(1, [])],
                                  repository=REPO, task_head_sha=bad_head)


def test_merged_record_digest_is_content_bound_and_never_claims_fix():
    raw = {"number": 27, "merge_commit_sha": "c" * 40,
           "updated_at": STAMP}
    result = p._merged_record(REPO, raw, (PATH,))
    assert result.pr_number == 27
    assert result.outcome == "merged"
    assert result.finding_disposition == "none"
    assert result.matched_symbols == ()
    assert result.source_digest == evidence_digest(result)
    assert result.canonical_url == "https://github.com/demo/repo/pull/27"


def test_merged_record_rejects_invalid_pr_fields_and_empty_paths():
    valid = {"number": 1, "merge_commit_sha": "c" * 40,
             "updated_at": STAMP}
    for bad, paths in (
        (dict(valid, number=True), (PATH,)),
        (dict(valid, number=0), (PATH,)),
        (dict(valid, merge_commit_sha="bad"), (PATH,)),
        (dict(valid, updated_at="bad"), (PATH,)),
        (valid, ()),
    ):
        with pytest.raises(ValueError):
            p._merged_record(REPO, bad, paths)


def test_collection_filters_unmerged_and_stops_at_fixed_cutoff():
    urls = []
    def get(url):
        urls.append(url)
        if "/files?" in url:
            assert "/pulls/3/files?" in url
            return [{"filename": PATH}]
        return [
            {"number": 3, "merged_at": STAMP, "updated_at": STAMP,
             "merge_commit_sha": "c" * 40},
            {"number": 2, "merged_at": None, "updated_at": STAMP},
            {"updated_at": "2026-12-20T00:00:00Z"},
        ]
    pages = p.collect_merged_pr_pages(get, repository=REPO,
                                      task_head_sha=HEAD, updated_since=STAMP)
    assert len(pages) == 1
    assert pages[0].has_more is False
    assert [r.pr_number for r in pages[0].records] == [3]
    assert len(urls) == 2
    assert urls[0].endswith("per_page=50&page=1")


def test_collection_rejects_out_of_order_cutoff_window():
    def get(url):
        assert "/files?" not in url
        return [{"updated_at": "2026-12-20T00:00:00Z"},
                {"updated_at": STAMP}]
    with pytest.raises(ValueError, match="history-github-order-invalid"):
        p.collect_merged_pr_pages(get, repository=REPO,
                                  task_head_sha=HEAD, updated_since=STAMP)


def test_collection_fails_closed_on_more_than_eight_paths():
    def get(url):
        if "/files?" in url:
            return [{"filename": f"src/file{i}.py"} for i in range(9)]
        return [{"number": 3, "merged_at": STAMP, "updated_at": STAMP,
                 "merge_commit_sha": "c" * 40}]
    with pytest.raises(ValueError, match="history-pr-paths-exceed-bound"):
        p.collect_merged_pr_pages(get, repository=REPO,
                                  task_head_sha=HEAD, updated_since=STAMP)


def test_collection_rejects_unproven_file_pagination():
    def get(url):
        if "/files?" in url:
            return [{"filename": PATH}] * 100
        return [{"number": 3, "merged_at": STAMP, "updated_at": STAMP,
                 "merge_commit_sha": "c" * 40}]
    with pytest.raises(ValueError, match="history-github-files-incomplete"):
        p.collect_merged_pr_pages(get, repository=REPO,
                                  task_head_sha=HEAD, updated_since=STAMP)


def test_collection_rejects_empty_or_malformed_files_and_cutoff():
    row = [{"number": 3, "merged_at": STAMP, "updated_at": STAMP,
            "merge_commit_sha": "c" * 40}]
    for files in ([], [{"filename": 10}], [None], {}):
        with pytest.raises(ValueError):
            p.collect_merged_pr_pages(
                lambda url: files if "/files?" in url else row,
                repository=REPO, task_head_sha=HEAD, updated_since=STAMP)
    with pytest.raises(ValueError, match="history-cutoff-invalid"):
        p.collect_merged_pr_pages(
            lambda _: [], repository=REPO,
            task_head_sha=HEAD, updated_since="yesterday")


def test_overbound_discovery_context_cannot_touch_snapshot(monkeypatch):
    stage = p.stage_history_pages([page(1, [record(1)])],
                                  repository=REPO, task_head_sha=HEAD)
    def forbidden(*args, **kwargs):
        raise AssertionError("overbound context indexed")
    monkeypatch.setattr(p, "build_synthetic_snapshot", forbidden)
    for paths, symbols in ((tuple([PATH] * 9), ()),
                           ((PATH,), tuple(["symbol"] * 9)),
                           ([PATH], ())):
        response = p.discover_history(
            stage, repository=REPO, task_head_sha=HEAD,
            changed_paths=paths, changed_symbols=symbols, enabled=True)
        assert response.reason == "history-context-over-bound"
        assert response.leads == ()


def test_truthy_nonboolean_enable_does_not_collect(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("nonboolean opt-in performed GET")
    monkeypatch.setattr(p, "collect_merged_pr_pages", forbidden)
    for enabled in (None, 1, 0, "true", [], {}):
        stage, result = p.collect_and_discover(
            forbidden, repository=REPO, task_head_sha=HEAD,
            updated_since=STAMP, changed_paths=(PATH,), enabled=enabled)
        assert stage is None
        assert result.reason == "history-discovery-disabled"
