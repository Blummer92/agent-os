"""Phase 3 adapter negatives without network, scheduler or worker launch."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = "workflow_scheduler.adapters.github_readonly_adapter"


def _load_canonical_adapter():
    spec = importlib.util.find_spec(MODULE)
    assert spec is not None and spec.loader is not None
    return importlib.import_module(MODULE)


def _task(payload):
    from workflow_scheduler.models import Task
    return Task(
        id="pr-history-mutmut", workflow_id="synthetic-history",
        type="read", owner="system", action="read:github",
        idempotency_key="pr-history-mutmut", payload=payload,
    )


def test_phase3_adapter_default_disabled_does_not_read(monkeypatch):
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(
        http_get=lambda *args: pytest.fail("default-off contacted GitHub"))
    result = adapter.execute(_task({
        "action": "collect_pr_history", "repository_full_name": "demo/repo",
    }))
    assert result["status"] == "success"
    assert result["output"] == {
        "state": "unscorable", "reason": "history-discovery-disabled",
        "authoritative": False, "leads": [],
    }


def test_phase3_adapter_explicit_enable_returns_non_authoritative_leads(monkeypatch):
    from agent_memory_context_manager import pr_history_phase3 as p
    from agent_memory_context_manager.pr_history_index import HistoryLead, HistoryProbe

    calls = []
    stage = p.HistoricalStage(
        repository="demo/repo", task_head_sha="a" * 40, records=(),
        corpus_sha256="f" * 64,
    )
    lead = HistoryLead(
        pr_number=10, canonical_url="https://github.com/demo/repo/pull/10",
        outcome="merged", finding_disposition="none",
        matched_paths=("src/a.py",), matched_symbols=(),
        source_digest="f" * 64,
    )
    def fake_collect(get_json, **kwargs):
        calls.append(kwargs)
        assert callable(get_json)
        return stage, HistoryProbe("scored", "unqualified-pr-history-only",
                                   (lead,), "f" * 64)
    monkeypatch.setattr(p, "collect_and_discover", fake_collect)
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(
        http_get=lambda *args: pytest.fail("fake collector should not read"))
    result = adapter.execute(_task({
        "action": "collect_pr_history",
        "repository_full_name": "demo/repo",
        "history_discovery_enabled": True,
        "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ("src/a.py",),
    }))
    assert result["status"] == "success"
    output = result["output"]
    assert output["state"] == "scored"
    assert output["reason"] == "unqualified-pr-history-only"
    assert output["stage_digest"] == "f" * 64
    assert output["authoritative"] is False
    assert output["leads"] == [{
        "pr_number": 10, "canonical_url": lead.canonical_url,
        "outcome": "merged", "finding_disposition": "none",
        "matched_paths": ["src/a.py"], "matched_symbols": [],
        "authoritative": False,
    }]
    assert calls == [{
        "repository": "demo/repo", "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ("src/a.py",), "changed_symbols": (),
        "enabled": True,
    }]


def test_phase3_adapter_explicit_symbols_are_forwarded_not_defaulted(monkeypatch):
    from agent_memory_context_manager import pr_history_phase3 as p
    from agent_memory_context_manager.pr_history_index import HistoryProbe
    observed = []
    def fake_collect(get_json, **kwargs):
        observed.append(kwargs)
        stage = p.HistoricalStage(
            repository="demo/repo", task_head_sha="a" * 40,
            records=(), corpus_sha256="f" * 64)
        return stage, HistoryProbe("unscorable", "history-empty-complete")
    monkeypatch.setattr(p, "collect_and_discover", fake_collect)
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(
        http_get=lambda *args: pytest.fail("unexpected HTTP GET"))
    result = adapter.execute(_task({
        "action": "collect_pr_history",
        "repository_full_name": "demo/repo",
        "history_discovery_enabled": True,
        "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ("src/a.py",),
        "changed_symbols": ("important_symbol",),
    }))
    assert result["status"] == "success"
    assert observed == [{
        "repository": "demo/repo",
        "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ("src/a.py",),
        "changed_symbols": ("important_symbol",),
        "enabled": True,
    }]


def test_phase3_adapter_none_stage_does_not_dereference_digest(monkeypatch):
    from agent_memory_context_manager import pr_history_phase3 as p
    from agent_memory_context_manager.pr_history_index import HistoryProbe
    def fake_collect(get_json, **kwargs):
        return None, HistoryProbe("unscorable", "history-empty-complete")
    monkeypatch.setattr(p, "collect_and_discover", fake_collect)
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(
        http_get=lambda *args: pytest.fail("unexpected HTTP GET"))
    result = adapter.execute(_task({
        "action": "collect_pr_history",
        "repository_full_name": "demo/repo",
        "history_discovery_enabled": True,
        "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ("src/a.py",),
    }))
    assert result["status"] == "success"
    assert result["output"]["stage_digest"] is None
    assert result["output"]["authoritative"] is False
    assert result["output"]["leads"] == []


def test_phase3_json_list_context_scores_with_real_collector():
    """No mocked collector: JSON arrays must reach the actual FTS5 path."""
    stamp = "2026-12-21T00:00:00Z"
    path = "src/processor.py"  # A real searchable token, unlike 'src/a.py'.
    requests = []
    def get(url, headers, timeout):
        requests.append(url)
        if "/files?" in url:
            return [{"filename": path}]
        return [{"number": 10, "merged_at": stamp, "updated_at": stamp,
                 "merge_commit_sha": "c" * 40}]
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(http_get=get)
    result = adapter.execute(_task({
        "action": "collect_pr_history", "repository_full_name": "demo/repo",
        "history_discovery_enabled": True, "task_head_sha": "a" * 40,
        "updated_since": stamp, "changed_paths": [path],
        "changed_symbols": [],
    }))
    assert result["status"] == "success"
    assert result["output"]["state"] == "scored"
    assert [lead["pr_number"] for lead in result["output"]["leads"]] == [10]
    assert result["output"]["leads"][0]["matched_paths"] == [path]
    assert result["output"]["reason"] == "unqualified-pr-history-only"
    assert result["output"]["authoritative"] is False
    assert len(requests) == 2


@pytest.mark.parametrize("field,value", [
    ("task_head_sha", "bad"),
    ("updated_since", "not-a-time"),
    ("changed_paths", ["../invalid"]),
    ("changed_paths", ["src/a.py"] * 9),
    ("changed_symbols", ["bad name"]),
])
def test_phase3_bad_payload_fails_before_any_get(field, value):
    def forbidden(*args):
        pytest.fail("invalid payload contacted GitHub")
    payload = {
        "action": "collect_pr_history", "repository_full_name": "demo/repo",
        "history_discovery_enabled": True, "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ["src/a.py"],
    }
    payload[field] = value
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(http_get=forbidden)
    result = adapter.execute(_task(payload))
    assert result["status"] == "failure"


def test_phase3_invalid_github_window_is_failure_status_not_exception():
    def get(url, headers, timeout):
        if "/files?" in url:
            pytest.fail("unmerged PR should not read files")
        return [{"updated_at": "2026-12-21T00:00:00Z",
                 "merged_at": None}] * 50
    adapter = _load_canonical_adapter().GitHubReadOnlyAdapter(http_get=get)
    result = adapter.execute(_task({
        "action": "collect_pr_history", "repository_full_name": "demo/repo",
        "history_discovery_enabled": True, "task_head_sha": "a" * 40,
        "updated_since": "2026-12-21T00:00:00Z",
        "changed_paths": ["src/a.py"],
    }))
    assert result["status"] == "failure"
    assert "history-github-window-incomplete" in result["message"]
