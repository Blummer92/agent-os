"""Controlled ChatGPT coding ingress: negative controls and admission ordering.

No network, credentials, workspace writes or live dispatch are used.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_controlled_coding_mcp as ingress
from agent_os_execution_service.ckr6_production.config import Ckr6Mode
from agent_os_execution_service.ckr6_production.host import (
    TaskNotStarted, TrustedCoderHost, TrustedTaskMetadata,
)
from agent_os_execution_service.ckr6_production.task_approval import (
    ScopedTaskApproval, VerifiedTaskHead,
)

REPO = "Blummer92/agent-os"
TASK = "task-4026"
ISSUE, PR = 4026, 4300
BASE = "a" * 40
HEAD = "b" * 40


def approved():
    return ScopedTaskApproval(
        decision_id="owner-approval", task_id=TASK, repository=REPO,
        issue_number=ISSUE, issue_digest="c" * 64, pr_number=PR,
        head_ref="agent/approved", base_ref="main", base_sha=BASE,
        first_head_sha=HEAD, allowed_paths=("src/fix.py",),
        approved_at="2026-12-09T12:00:00Z", expires_at="2026-12-10T12:00:00Z",
    )


def protected_task(*, verified=True, changed_paths=("src/fix.py",), callback=None):
    approval = approved()
    metadata = TrustedTaskMetadata(TASK, REPO, (ISSUE,), "Fix scoped source")
    def current():
        if not verified:
            raise ValueError("revoked")
        return VerifiedTaskHead(
            "trusted-approval-id", REPO, ISSUE, PR, HEAD, BASE, approval.issue_digest,
            (), changed_paths, approval,
        )
    return ingress.ProtectedCodingTask(
        approval, metadata, current, callback or (lambda *_: None),
    )


def controller(*, task=None, authenticated=True, mode=Ckr6Mode.ENFORCE,
               strict=True, result="admitted"):
    calls = []
    host = object.__new__(TrustedCoderHost)
    host._service = SimpleNamespace(
        config=SimpleNamespace(enabled=True, require_verified_task_preflight=strict,
                               ceiling=Ckr6Mode.ENFORCE),
        mode=SimpleNamespace(current=lambda: mode),
    )
    def run(metadata, callback):
        calls.append("ckr6-start")
        if result != "admitted":
            raise TaskNotStarted("task-preflight-not-admitted")
        calls.append("ckr6-admitted")
        callback(host, SimpleNamespace(metadata=metadata))
    host.run = run
    entry = ingress.ControlledCodingEntrypoint(
        host=host, authenticate_caller=lambda: authenticated,
        lookup_protected_task=lambda _id: task if task is not None else protected_task(
            callback=lambda *_: calls.append("coding-dispatch")),
    )
    return entry, calls


@pytest.mark.parametrize("task_id", ["", "../etc/passwd", "task with spaces", True, 123, "x" * 129])
def test_untrusted_identifier_cannot_reach_lookup(task_id):
    entry, calls = controller()
    result = entry.submit(task_id)
    assert result["state"] == "blocked" and not calls


def test_missing_or_untrusted_original_assignment_never_reaches_preflight():
    for task, authenticated in ((None, False), (protected_task(verified=False), True),
                                (protected_task(changed_paths=("outside.py",)), True)):
        entry, calls = controller(task=task, authenticated=authenticated)
        assert entry.submit(TASK)["state"] == "blocked"
        assert calls == []


@pytest.mark.parametrize("outcome", ["missing", "failed", "forged", "stale", "insufficient"])
def test_no_coding_callback_before_verified_ckr6(outcome):
    entry, calls = controller(result=outcome)
    assert entry.submit(TASK)["state"] == "blocked"
    assert calls == ["ckr6-start"]


def test_admitted_preflight_precedes_coding_and_duplicate_refuses():
    entry, calls = controller()
    result = entry.submit(TASK)
    assert result["state"] == "claimed-callback-returned"
    assert result["execution_authorized"] is False
    assert calls == ["ckr6-start", "ckr6-admitted", "coding-dispatch"]
    assert entry.submit(TASK)["state"] == "blocked"
    assert calls == ["ckr6-start", "ckr6-admitted", "coding-dispatch"]


def test_revocation_between_preflight_and_callback_blocks_dispatch():
    task = protected_task()
    reads = []
    original_current = task.verify_current
    def current():
        reads.append("read")
        if len(reads) > 1:
            raise ValueError("revoked")
        return original_current()
    task = ingress.ProtectedCodingTask(task.approval, task.metadata, current, task.run_claimed)
    entry, calls = controller(task=task)
    assert entry.submit(TASK)["state"] == "blocked"
    assert calls == ["ckr6-start", "ckr6-admitted"]


def test_fail_closed_without_enforcement():
    host = object.__new__(TrustedCoderHost)
    host._service = SimpleNamespace(
        config=SimpleNamespace(enabled=True, require_verified_task_preflight=False,
                               ceiling=Ckr6Mode.ENFORCE),
        mode=SimpleNamespace(current=lambda: Ckr6Mode.ENFORCE),
    )
    with pytest.raises(ingress.SubmissionBlocked, match="controlled-ckr6-not-enforcing"):
        ingress.ControlledCodingEntrypoint(
            host=host, authenticate_caller=lambda: True,
            lookup_protected_task=lambda _: protected_task(),
        )


def test_profile_requires_installed_trusted_host(monkeypatch):
    monkeypatch.setattr(ingress, "_INSTALLED", None)
    with pytest.raises(ingress.SubmissionBlocked, match="controlled-host-not-installed"):
        ingress.build_controlled_coding_mcp()


def test_profile_contains_only_task_submission(monkeypatch):
    import asyncio
    monkeypatch.setattr(ingress, "_INSTALLED", controller()[0])
    server = ingress.build_controlled_coding_mcp()
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == {"submit_agent_os_ckr6_controlled_task_tool"}
    schema = tools[0].inputSchema
    assert set(schema["properties"]) == {"task_id"}
    assert "required" in schema and schema["required"] == ["task_id"]
