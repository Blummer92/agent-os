"""Publisher isolation: denied grants/revoked CKR6 cannot reach Git writes.

The qualified host must supply an independent live grant source and a
separate Git transport. A fake publisher here is a composition test only.
"""
import os
from unittest.mock import Mock
import pytest

from agent_os_execution_service import (
    ckr6_scheduler_dispatch as dispatch,
    ckr6_scoped_publisher as publisher,
)
from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
from scripts.agent_os_github_git_objects.models import (
    AtomicCommitConfirmation, AtomicCommitRequest, GitTreeEntry,
)
from _scheduler_coding_worker_fixtures import verified_result
from test_ckr6_scheduler_dispatch import setup, run
from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt


def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_a, **_k: admitting_receipt())
    repo, worker_request, claim = setup(tmp_path)
    assert run(repo, worker_request, claim, []).status == "pass"
    result = verified_result(worker_request)
    path = result.files_changed[0]
    atomic = AtomicCommitRequest(
        repository=worker_request.repository,
        branch="agent/2425-test",
        expected_head_sha=worker_request.base_sha,
        allowed_paths=(path,),
        entries=(GitTreeEntry(path, "100644", "blob", "b" * 40),),
        message="test publication",
        invocation_id=worker_request.request_id,
    )
    confirm = AtomicCommitConfirmation(
        invocation_id=worker_request.request_id,
        operation_fingerprint="c" * 64,
        repository=worker_request.repository,
        branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha,
        confirmed=True,
    )
    return repo, worker_request, claim, result, atomic, confirm


def grant(claim, result, atomic):
    return {
        "authorized": True,
        "workflow_id": claim["workflow_id"],
        "task_id": claim["task_id"],
        "request_id": claim["request_id"],
        "worker_result_id": result.result_id,
        "selector_comment_id": 701,
        "branch": atomic.branch,
        "expected_head_sha": atomic.expected_head_sha,
        "allowed_paths": tuple(atomic.allowed_paths),
    }


def do_publish(repo, request, claim, result, atomic, confirm,
               *, current_grant, github_transport=None):
    reader = type("Reader", (), {"read_pull": lambda *_: {"untested": True}})()
    return publisher.publish_scoped_result(
        admitting_receipt(), event(),
        scheduler_claim=claim, worker_request=request, worker_result=result,
        repository=repo, github_reader=reader, ckr6_reader=object(),
        verified_worker_readback=lambda *_: True,
        current_publish_grant=current_grant,
        atomic_request=atomic, confirmation=confirm,
        git_transport=github_transport or Mock(),
    )


def test_missing_publisher_grant_cannot_touch_git_objects(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: {"authorized": True}, github_transport=git)
        git.assert_not_called()
        assert git.mock_calls == []
    finally:
        repo.close()


def test_revoked_ckr6_prevents_git_transport_access(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision",
                        lambda *_a, **_k: {"admitted": False})
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        with pytest.raises(publisher.PublicationBlocked, match="admission-revoked"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: grant(claim, result, atomic),
                       github_transport=git)
        assert git.mock_calls == []
    finally:
        repo.close()


def test_publisher_grant_rechecked_after_readonly_planning(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    grants = iter([grant(claim, result, atomic), {"authorized": False}])
    calls = []
    def planner(*_args):
        calls.append("plan")
        return object(), object()
    monkeypatch.setattr(publisher, "prepare_atomic_commit_from_blobs", planner, raising=False)
    # The publisher uses canonical functions imported inside the call; replace
    # only this test's upstream module, never the repository implementation.
    import scripts.agent_os_github_git_objects.atomic_commit as commit
    monkeypatch.setattr(commit, "prepare_atomic_commit_from_blobs", planner)
    monkeypatch.setattr(commit, "execute_atomic_commit_from_blobs",
                        lambda *_: calls.append("publish"))
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: next(grants))
        assert calls == ["plan"]
    finally:
        repo.close()


def test_worker_scope_mismatch_prevents_git_writes(tmp_path, monkeypatch):
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        wrong = AtomicCommitRequest(
            repository=atomic.repository, branch=atomic.branch,
            expected_head_sha=atomic.expected_head_sha,
            allowed_paths=("README.md",),
            entries=(GitTreeEntry("README.md", "100644", "blob", "b" * 40),),
            message=atomic.message, invocation_id=atomic.invocation_id,
        )
        with pytest.raises(publisher.PublicationBlocked, match="scope-mismatch"):
            do_publish(repo, req, claim, result, wrong, confirm,
                       current_grant=lambda: grant(claim, result, wrong),
                       github_transport=git)
        assert git.mock_calls == []
    finally:
        repo.close()
