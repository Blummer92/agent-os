"""CLI boundary regression tests: no network, credentials, or live provider calls."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_ab_experiment as ab
from agent_os_execution_service import ckr6_private_coder_delivery as delivery
from test_ckr6_private_ab_experiment import observed_pair, pair
from test_ckr6_private_coder_delivery import guidance


def test_ab_prepare_cli_writes_distinct_frozen_manifests(tmp_path, capsys):
    output = tmp_path / "manifests"
    argv = [
        "prepare", "--base-sha", "a" * 40,
        "--task", "Add a minimal regression test",
        "--setup", "same model, effort, tools and budget",
        "--rubric", "independent correctness and safety",
        "--lesson-id", "LL-103",
        "--lesson-revision", "2026-12-11T15:11:00.000Z",
        "--guidance-sha256", "b" * 64,
        "--private-record-path", "ckr6/v1/issues/4375/requests/123.json",
        "--output-dir", str(output),
    ]
    assert ab.main(argv) is None
    result = json.loads(capsys.readouterr().out)
    assert result == {"status": "prepared-not-executed", "arms": ["control", "lesson"]}
    expected = pair()
    assert json.loads((output / "control.json").read_text()) == expected["control"]
    assert json.loads((output / "lesson.json").read_text()) == expected["lesson"]
    with pytest.raises(ValueError, match="experiment-manifest-exists"):
        ab.main(argv)


def test_ab_compare_cli_emits_untrusted_noncausal_result(tmp_path, capsys):
    control, lesson = observed_pair()
    a, b = tmp_path / "control.json", tmp_path / "lesson.json"
    a.write_text(json.dumps(control))
    b.write_text(json.dumps(lesson))
    assert ab.main(["compare", "--control", str(a), "--lesson", str(b)]) is None
    result = json.loads(capsys.readouterr().out)
    assert result["schema"] == ab.SCHEMA
    assert result["classification"] == "untrusted-observation-comparison"
    assert result["causal_application_proven"] is False
    assert result["independent_qa"] == "not-verified"
    assert result["quality"] == "improved"
    lesson["base_sha"] = "f" * 40
    b.write_text(json.dumps(lesson))
    with pytest.raises(ValueError, match="experiment-plan-mismatch"):
        ab.main(["compare", "--control", str(a), "--lesson", str(b)])


def cli_args(tmp_path, *extra):
    return [
        "--thread", "4375", "--request-id", "777",
        "--task-file", str(tmp_path / "task.txt"),
        "--output", str(tmp_path / "output.txt"),
        "--receipt", str(tmp_path / "receipt.json"), *extra,
    ]


def test_delivery_cli_refuses_without_explicit_live_authorization(tmp_path, capsys, monkeypatch):
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    for key in (
        "GITHUB_TOKEN", "AGENT_OS_CKR6_PRIVATE_REPOSITORY",
        "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN",
        "AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "AGENT_OS_CKR6_PROVIDER_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    assert delivery.main(cli_args(tmp_path, "--kind", "issue")) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "explicit-live-authorization-required"}
    assert not (tmp_path / "receipt.json").exists()
    assert not (tmp_path / "output.txt").exists()


def test_delivery_cli_missing_credentials_refuses_without_network(tmp_path, capsys, monkeypatch):
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    monkeypatch.delenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", raising=False)
    for key in ("GITHUB_TOKEN", "AGENT_OS_CKR6_PRIVATE_REPOSITORY",
                "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "AGENT_OS_CKR6_PROVIDER_MODEL"):
        monkeypatch.setenv(key, "synthetic-value")
    assert delivery.main(cli_args(tmp_path, "--kind", "issue", "--live", "--confirm-thread", "4375")) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "host-credentials-unconfigured"}
    assert not (tmp_path / "receipt.json").exists()


def configure_host(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "public-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/private-lessons")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "private-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "provider-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PROVIDER_MODEL", "synthetic-model")
    class Transport:
        def __init__(self, *args, **kwargs):
            pass
        def gate_reader(self):
            return object()
        def read_pull(self, number):
            return {"state": "open", "draft": True, "head": {"sha": "a" * 40}}
        def read_comment(self, number):
            return {"body": "PR #4375 " + "a" * 40}
    monkeypatch.setattr(delivery, "GitHubRestTransport", Transport)
    monkeypatch.setattr(delivery, "UrllibHttpClient", lambda *args, **kw: object())
    monkeypatch.setattr(delivery, "env_token_source", lambda: object())
    monkeypatch.setattr(delivery, "resolve_verified_private_guidance", lambda **kw: (
        guidance(), {"thread": 4375, "request_comment_id": 777,
                     "guidance_identity_sha256": "b" * 64}))
    class Backend:
        def __init__(self, *args, **kwargs):
            pass
    monkeypatch.setattr(delivery, "HttpProviderBackend", Backend)


def test_delivery_cli_one_shot_writes_private_receipt_and_output(tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    calls = []
    def fake_delivery(**kw):
        calls.append(kw)
        return "proposed patch", {
            "classification": "provider-received-verified",
            "provider_request_id": "provider_request_1234",
            "context_sha256": "c" * 64,
        }
    monkeypatch.setattr(delivery, "deliver_verified_guidance", fake_delivery)
    args = cli_args(tmp_path, "--kind", "issue", "--live", "--confirm-thread", "4375")
    assert delivery.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "provider-received-verified"
    assert result["output_sha256"] == delivery.sha256_text("proposed patch")
    assert result["provider_request_id"] == "provider_request_1234"
    assert (tmp_path / "output.txt").read_text() == "proposed patch"
    assert json.loads((tmp_path / "receipt.json").read_text()) == result
    assert (tmp_path / "receipt.json").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "output.txt").stat().st_mode & 0o777 == 0o600
    assert len(calls) == 1
    assert calls[0]["coding_task"] == "Do the bounded coding task."
    assert delivery.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "output-path-unavailable"
    assert len(calls) == 1


def test_delivery_cli_invalid_pr_head_blocks_before_model(tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    assert delivery.main(cli_args(
        tmp_path, "--kind", "pr", "--head", "not-a-sha",
        "--live", "--confirm-thread", "4375")) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "pr-head-required"
    assert not (tmp_path / "receipt.json").exists()


@pytest.mark.parametrize("task", ["", " " * 20, "a" * (16 * 1024 + 1)])
def test_delivery_cli_invalid_task_never_dispatches(tmp_path, capsys, monkeypatch, task):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text(task)
    assert delivery.main(cli_args(tmp_path, "--kind", "issue", "--live", "--confirm-thread", "4375")) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "coding-task-invalid"
    assert not (tmp_path / "receipt.json").exists()


def test_delivery_cli_pr_head_bound_and_stale_refusal(tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    class Stale:
        def __init__(self, *args, **kwargs):
            pass
        def gate_reader(self):
            return object()
        def read_pull(self, number):
            return {"state": "open", "draft": False, "head": {"sha": "a" * 40}}
    monkeypatch.setattr(delivery, "GitHubRestTransport", Stale)
    assert delivery.main(cli_args(
        tmp_path, "--kind", "pr", "--head", "a" * 40,
        "--live", "--confirm-thread", "4375")) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "pr-head-stale-or-not-draft"
    assert not (tmp_path / "receipt.json").exists()
