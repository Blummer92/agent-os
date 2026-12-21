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
    with pytest.raises(ValueError, match="history-record-repository-mismatch"):
        p.stage_history_pages([page(1, [replace(record(1), repository="else/repo")])],
                              repository=REPO, task_head_sha=HEAD)


def test_no_source_text_or_runtime_authority():
    stage = p.stage_history_pages([page(1, [record(1)])],
                                  repository=REPO, task_head_sha=HEAD)
    assert set(vars(p.HistoricalPage))  # the staging surface exists
    assert not hasattr(stage, "selected_lesson_ids")
    assert not hasattr(stage, "execution_authorized")
    assert not hasattr(stage, "review_body")
