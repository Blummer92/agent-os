"""Real SQLite claim/worker integration at the CKR6 boundary.

The producer is a test port; this suite does not prove a deployed provider,
cross-run hosted storage, or an independently authorized GitHub publisher.
"""
from __future__ import annotations

import os

import pytest

from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, TaskStatus, WorkflowMode, WorkflowPlan,
)
from workflow_scheduler.repository import SQLiteRepository

from _scheduler_coding_worker_fixtures import worker_request, verified_result, task_for
from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt


def setup(tmp_path, *, approved=True):
    os.chmod(tmp_path, 0o700)
    path = tmp_path / "worker.sqlite"
    repository = SQLiteRepository(str(path))
    os.chmod(path, 0o600)
    request = worker_request()
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    plan = WorkflowPlan(
        workflow_id=task.workflow_id, title="CKR6 guarded coding task",
        created_by=task.owner, mode=WorkflowMode.PRODUCTION,
    )
    plan.add_task(task.id)
    plan.mark_running()
    assert repository.create_workflow_with_tasks(plan, [task]) is True
    if approved:
        repository.create_approval_request(ApprovalRequest(
            id="approved-task", task_id=request.task_id,
            requested_by="system", decision=ApprovalDecision.APPROVED,
        ))
    claim = {
        "workflow_id": task.workflow_id, "task_id": task.id,
        "owner": task.owner, "request_id": request.request_id,
        "repository": request.repository, "pr_number": 4281,
        "head_sha": request.base_sha, "issue_number": 2425,
    }
    return repository, request, claim


def run(repository, request, claim, called):
    def provider(bound):
        called.append(bound.request_id)
        return verified_result(bound)
    return dispatch.run_admitted_coding_stage(
        admitting_receipt(), event(), scheduler_claim=claim,
        worker_request=request, repository=repository,
        transport=object(), reader=object(),
        provider_invoke=provider, verify_result=lambda *_: True,
    )


def test_admitted_task_dispatches_once_through_durable_sqlite_executor(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_args, **_kwargs: admitting_receipt())
    repo, request, claim = setup(tmp_path)
    calls = []
    try:
        outcome = run(repo, request, claim, calls)
        assert outcome.status == "pass"
        assert calls == [request.request_id]
        persisted = repo.get_task(request.task_id)
        assert persisted.status is TaskStatus.COMPLETED
        assert persisted.payload["result"]["external_write_authorized"] is False
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            run(repo, request, claim, calls)
    finally:
        repo.close()

    reopened = SQLiteRepository(str(tmp_path / "worker.sqlite"))
    try:
        assert reopened.get_task(request.task_id).status is TaskStatus.COMPLETED
        assert reopened.try_claim_execution(request.task_id) is None
        assert calls == [request.request_id]
    finally:
        reopened.close()


def test_denied_admission_never_claims_or_launches(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: {"admitted": False})
    repo, request, claim = setup(tmp_path)
    calls = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="admission-stale"):
            run(repo, request, claim, calls)
        assert repo.get_task(request.task_id).status is TaskStatus.DRAFT
        assert calls == []
    finally:
        repo.close()


def test_no_owner_approval_never_claims_or_launches(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    repo, request, claim = setup(tmp_path, approved=False)
    calls = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="owner-approval-missing"):
            run(repo, request, claim, calls)
        assert repo.get_task(request.task_id).status is TaskStatus.DRAFT
        assert calls == []
    finally:
        repo.close()


def test_wrong_claim_cannot_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    repo, request, claim = setup(tmp_path)
    calls = []
    try:
        with pytest.raises(ValueError, match="ckr6-worker-claim-mismatch"):
            run(repo, request, {**claim, "head_sha": "f" * 40}, calls)
        assert calls == []
    finally:
        repo.close()


def test_in_memory_and_public_store_refused(tmp_path, monkeypatch):
    memory = SQLiteRepository()
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="not-persistent"):
            dispatch.require_protected_scheduler_store(memory)
    finally:
        memory.close()
    repo, _, _ = setup(tmp_path)
    try:
        os.chmod(tmp_path / "worker.sqlite", 0o644)
        with pytest.raises(dispatch.CodingDispatchBlocked, match="untrusted"):
            dispatch.require_protected_scheduler_store(repo)
    finally:
        repo.close()


def test_uncertain_launch_remains_claimed_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    repo, request, claim = setup(tmp_path)
    launches = []
    try:
        result = dispatch.run_admitted_coding_stage(
            admitting_receipt(), event(), scheduler_claim=claim,
            worker_request=request, repository=repo,
            transport=object(), reader=object(),
            provider_invoke=lambda bound: launches.append(bound.request_id) or
                (_ for _ in ()).throw(RuntimeError("lost provider receipt")),
            verify_result=lambda *_: True,
        )
        assert result.status == "blocked"
        assert launches == [request.request_id]
        assert repo.get_task(request.task_id).status is TaskStatus.RUNNING
    finally:
        repo.close()
    reopened = SQLiteRepository(str(tmp_path / "worker.sqlite"))
    try:
        assert reopened.try_claim_execution(request.task_id) is None
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            run(reopened, request, claim, launches)
        assert launches == [request.request_id]
    finally:
        reopened.close()


def test_revocation_between_scheduler_claim_and_worker_launch(tmp_path, monkeypatch):
    answers = iter([admitting_receipt(), {"admitted": False}])
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_a, **_k: next(answers))
    repo, request, claim = setup(tmp_path)
    launches = []
    try:
        result = run(repo, request, claim, launches)
        assert result.status == "blocked"
        assert launches == []
        persisted = repo.get_task(request.task_id)
        assert persisted.status is TaskStatus.RUNNING
        assert persisted.payload["external_execution_state"] == "dispatch_reserved"
        assert repo.try_claim_execution(request.task_id) is None
    finally:
        repo.close()


def test_workflow_not_running_never_claims_or_launches(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_a, **_k: admitting_receipt())
    repo, request, claim = setup(tmp_path)
    calls = []
    try:
        workflow = repo.get_workflow(claim["workflow_id"])
        workflow.mark_paused()
        assert repo.update_workflow(workflow) is True
        with pytest.raises(dispatch.CodingDispatchBlocked, match="workflow-not-running"):
            run(repo, request, claim, calls)
        assert calls == []
        assert repo.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repo.close()


def test_post_provider_revocation_keeps_original_claim_unconfirmed(tmp_path, monkeypatch):
    observations = iter([admitting_receipt(), admitting_receipt(), {"admitted": False}])
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_a, **_kw: next(observations))
    repo, request, claim = setup(tmp_path)
    launches = []
    try:
        outcome = dispatch.run_admitted_coding_stage(
            admitting_receipt(), event(), scheduler_claim=claim,
            worker_request=request, repository=repo,
            transport=object(), reader=object(),
            provider_invoke=lambda bound: launches.append(bound.request_id) or verified_result(bound),
            verify_result=lambda *_: True,
        )
        assert outcome.status == "blocked"
        assert launches == [request.request_id]
        task = repo.get_task(request.task_id)
        assert task.status is TaskStatus.RUNNING
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        assert repo.try_claim_execution(request.task_id) is None
    finally:
        repo.close()
