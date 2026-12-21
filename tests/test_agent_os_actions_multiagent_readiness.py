"""Option B: GitHub-hosted qualification must never become execution authority."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.agent_os_actions_multiagent_readiness import evaluate

SHA = "a" * 40
SOURCES = {
    "claude": "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/coding_worker_claude_scheduler_host.py",
    "muse": "scripts/agent_os_issue_acceptance/session_closure_adapter.py",
    "chatgpt": "02_Agent_Overlays/chatgpt-orchestrator.md",
}


def source_tree(tmp_path):
    for path in SOURCES.values():
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("reviewed-source\n")
    return tmp_path


def test_all_four_agents_reported_without_execution_authorization(tmp_path):
    report = evaluate(root=source_tree(tmp_path), expected_sha=SHA, actual_sha=SHA)
    assert set(report["agents"]) == {"claude", "muse", "chatgpt", "instinct"}
    assert all(report["agents"][key]["source_contract_present"] for key in SOURCES)
    assert report["agents"]["instinct"]["source_contract_present"] is False
    for agent in report["agents"].values():
        assert agent["runtime_connection_verified"] is False
        assert agent["authorization_verified"] is False
        assert agent["provider_receipt_verified"] is False
    for key in ("execution_authorized", "provider_invoked", "durable_claim_verified",
                "independent_qa_verified", "production_activated"):
        assert report[key] is False
    assert report["disposition"].startswith("blocked-")
    checksum = report.pop("evidence_sha256")
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    assert checksum == hashlib.sha256(canonical).hexdigest()


@pytest.mark.parametrize("expected,actual", [
    ("b" * 40, SHA),
    ("not-a-sha", SHA),
    (SHA, "not-a-sha"),
    ("A" * 40, "A" * 40),
])
def test_stale_or_invalid_source_refuses(tmp_path, expected, actual):
    with pytest.raises(ValueError):
        evaluate(root=source_tree(tmp_path), expected_sha=expected, actual_sha=actual)


def test_missing_adapters_do_not_become_available_by_name(tmp_path):
    report = evaluate(root=tmp_path, expected_sha=SHA, actual_sha=SHA)
    assert not any(a["source_contract_present"] for a in report["agents"].values())
    assert report["execution_authorized"] is False


def test_missing_checkout_refuses(tmp_path):
    with pytest.raises(ValueError, match="checkout-missing"):
        evaluate(root=tmp_path / "missing", expected_sha=SHA, actual_sha=SHA)


def test_report_is_deterministic_and_excludes_runtime_secrets(tmp_path):
    root = source_tree(tmp_path)
    first = evaluate(root=root, expected_sha=SHA, actual_sha=SHA)
    second = evaluate(root=root, expected_sha=SHA, actual_sha=SHA)
    assert first == second
    assert "GITHUB_TOKEN" not in json.dumps(first)
    assert "ANTHROPIC_API_KEY" not in json.dumps(first)
