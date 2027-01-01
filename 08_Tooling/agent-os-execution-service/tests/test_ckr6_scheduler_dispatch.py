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


@pytest.fixture(autouse=True)
def _nonmaterial_authenticated_result(monkeypatch):
    """These tests exercise claim/launch mechanics under a ``not-needed`` result; material delivery has its own suite."""
    monkeypatch.setattr(dispatch, "_authenticated_result", lambda *_a, **_k: {
        "status": "not-needed", "selected_lessons": [], "selected_lesson_ids": []})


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
        "assignment_id": task.id,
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
        with pytest.raises(dispatch.CodingDispatchBlocked, match="reconciliation-required"):
            run(reopened, request, claim, launches)
        assert reopened.get_task(request.task_id).status is TaskStatus.RUNNING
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


@pytest.mark.parametrize("mutation", ["provider", "verifier"])
def test_manual_stage_rejects_admission_revoked_after_external_work(
    tmp_path, monkeypatch, mutation,
):
    """A late grant or head change cannot turn worker output into a PASS."""
    from workflow_scheduler.models import TaskStatus

    repo, request, claim = setup(tmp_path)
    current = {"valid": True}
    seen = []

    def current_receipt(*_args, **_kwargs):
        return admitting_receipt() if current["valid"] else {"admitted": False}

    monkeypatch.setattr(dispatch, "prewrite_decision", current_receipt)

    def provider(bound):
        seen.append(bound.request_id)
        if mutation == "provider":
            current["valid"] = False
        return verified_result(bound)

    def verify(bound, result):
        seen.append("verified")
        if mutation == "verifier":
            current["valid"] = False
        return True

    try:
        outcome = dispatch.run_admitted_coding_stage(
            admitting_receipt(), event(), scheduler_claim=claim,
            worker_request=request, repository=repo,
            transport=object(), reader=object(),
            provider_invoke=provider, verify_result=verify,
        )
        assert outcome.status == "blocked"
        assert seen[0] == request.request_id
        if mutation == "provider":
            assert seen == [request.request_id]
        assert repo.get_task(request.task_id).status is TaskStatus.RUNNING
        assert repo.get_task(request.task_id).payload["external_execution_state"] == "dispatch_reserved"
        assert repo.try_claim_execution(request.task_id) is None
    finally:
        repo.close()


def test_manual_stage_reconciles_original_claim_without_provider_relaunch(
    tmp_path, monkeypatch,
):
    """Host restart retains a durable token and accepts only verified readback."""
    from workflow_scheduler.models import TaskStatus

    repo, request, claim = setup(tmp_path)
    state = {"valid": True}
    monkeypatch.setattr(
        dispatch, "prewrite_decision",
        lambda *_a, **_k: admitting_receipt() if state["valid"] else {"admitted": False},
    )
    launched = []
    try:
        blocked = dispatch.run_admitted_coding_stage(
            admitting_receipt(), event(), scheduler_claim=claim,
            worker_request=request, repository=repo,
            transport=object(), reader=object(),
            provider_invoke=lambda bound: launched.append(bound.request_id) or
                (_ for _ in ()).throw(RuntimeError("worker returned after lost response")),
            verify_result=lambda *_: True,
        )
        assert blocked.status == "blocked"
        assert repo.get_task(request.task_id).status is TaskStatus.RUNNING
        assert launched == [request.request_id]
    finally:
        repo.close()

    reopened = SQLiteRepository(str(tmp_path / "worker.sqlite"))
    try:
        def refuse_relaunch(_bound):
            pytest.fail("reconciliation must not invoke the provider")

        options = dict(
            receipt=admitting_receipt(), event=event(), scheduler_claim=claim,
            worker_request=request, repository=reopened,
            transport=object(), reader=object(),
            provider_invoke=refuse_relaunch, verify_result=lambda *_: True,
        )
        with pytest.raises(dispatch.CodingDispatchBlocked, match="reconciliation-required"):
            dispatch.run_admitted_coding_stage(**options)
        assert reopened.get_task(request.task_id).status is TaskStatus.RUNNING

        state["valid"] = False
        with pytest.raises(dispatch.CodingDispatchBlocked, match="admission-stale"):
            dispatch.run_admitted_coding_stage(
                **options, read_result=lambda bound: verified_result(bound),
            )
        assert reopened.get_task(request.task_id).status is TaskStatus.RUNNING

        state["valid"] = True
        observed = []
        assert dispatch.run_admitted_coding_stage(
            **options, read_result=lambda bound: observed.append(bound.request_id)
            or verified_result(bound),
        ) is True
        assert observed == [request.request_id]
        assert launched == [request.request_id]
        assert reopened.get_task(request.task_id).status is TaskStatus.COMPLETED
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            dispatch.run_admitted_coding_stage(
                **options, read_result=lambda bound: verified_result(bound),
            )
    finally:
        reopened.close()


def test_manual_reconciliation_refuses_revocation_during_readback(tmp_path, monkeypatch):
    from workflow_scheduler.models import TaskStatus

    repo, request, claim = setup(tmp_path)
    fresh = {"yes": True}
    monkeypatch.setattr(
        dispatch, "prewrite_decision",
        lambda *_a, **_k: admitting_receipt() if fresh["yes"] else {"admitted": False},
    )
    try:
        dispatch.run_admitted_coding_stage(
            admitting_receipt(), event(), scheduler_claim=claim,
            worker_request=request, repository=repo,
            transport=object(), reader=object(),
            provider_invoke=lambda *_: (_ for _ in ()).throw(RuntimeError("unknown")),
            verify_result=lambda *_: True,
        )
        def read_and_revoke(bound):
            fresh["yes"] = False
            return verified_result(bound)
        with pytest.raises(Exception):
            dispatch.run_admitted_coding_stage(
                admitting_receipt(), event(), scheduler_claim=claim,
                worker_request=request, repository=repo,
                transport=object(), reader=object(),
                provider_invoke=lambda _: pytest.fail("unexpected relaunch"),
                verify_result=lambda *_: pytest.fail("revoked readback reached the verifier"),
                read_result=read_and_revoke,
            )
        assert repo.get_task(request.task_id).status is TaskStatus.RUNNING
    finally:
        repo.close()


def test_ci_repair_recovers_original_running_claim_without_relaunch(monkeypatch):
    """The existing Claude receipt reconciler, not a second worker, owns recovery."""
    from dataclasses import replace
    from types import SimpleNamespace

    from agent_os_execution_service import coding_worker_claude_scheduler_host as claude_module
    from agent_os_execution_service.ckr6_model_gateway.contract import AdmissionProof
    from agent_os_execution_service.ckr6_production.debugging import VerifiedDebuggingFailure
    from agent_os_execution_service.ckr_guidance_delivery import ResolvedGuidance

    attempt = "ci-9001-attempt-1"
    request = replace(
        worker_request(), operation=CodingWorkerOperation.REPAIR,
        normalized_failure_evidence_id_or_none=attempt, request_id="",
    )
    claim = {
        "workflow_id": "workflow-4267", "task_id": request.task_id,
        "owner": "system", "request_id": request.request_id,
        "repository": request.repository, "pr_number": 4281,
        "head_sha": request.base_sha, "issue_number": 2425,
    }
    failure = VerifiedDebuggingFailure(
        task_id=request.task_id, repository=request.repository,
        issue_number=2425, task_reference="Current authorized CI repair",
        pr_number=4281, head_sha=request.base_sha, attempt_id=attempt,
        failed_hypothesis="Validation passed", result_summary="CI test failed",
    )
    admission = AdmissionProof(
        identity_hash="a" * 64, operation="failed-repair",
        repository=request.repository, issue_number=2425,
        attempt_id=attempt, request_comment_id=1,
        request_created_at="2026-12-15T00:00:00+00:00",
        result_status="sufficient", result_sha256="b" * 64,
        selected_lesson_ids=("LL-1",), expected_material=True,
        verified_at="2026-12-15T00:00:00+00:00",
        expires_at="2026-12-16T00:00:00+00:00",
    )
    guidance = (ResolvedGuidance(
        "LL-1", "2026-12-15T00:00:00.000Z",
        "Inspect the original failure", "Do not retry an uncertain launch",
        "c" * 64,
    ),)
    events = []

    class OriginalClaimRepository:
        status = TaskStatus.RUNNING

        def get_task(self, task_id):
            assert task_id == request.task_id
            return SimpleNamespace(status=self.status)

        def read_unconfirmed_coding_worker_claim(self, task_id, request_id, **kwargs):
            events.append("read-original-claim")
            assert task_id == request.task_id and request_id == request.request_id
            assert kwargs["operation"] == "repair"
            return "existing-claim-token"

    repository = OriginalClaimRepository()

    class ExistingClaudeHost:
        def __init__(self):
            self.request = request

        def reconcile(self, stored, *, claim_token):
            assert stored is repository and claim_token == "existing-claim-token"
            events.append("reconcile-read-only")
            repository.status = TaskStatus.COMPLETED
            return True

    monkeypatch.setattr(claude_module, "ProtectedClaudeCodingWorkerHost", ExistingClaudeHost)
    monkeypatch.setattr(dispatch, "require_protected_scheduler_store", lambda _: None)
    monkeypatch.setattr(dispatch, "_guided_invoke",
                        lambda *_: pytest.fail("never launch Claude on recovery"))
    monkeypatch.setattr(dispatch, "_execute_bound_task",
                        lambda *_: pytest.fail("never take a new Scheduler claim"))

    output = dispatch.run_verified_ci_repair_stage(
        failure, "Already verified advisory", guidance, admission,
        scheduler_claim=claim, worker_request=request,
        repository=repository, protected_claude_host=ExistingClaudeHost(),
        verify_current_failure=lambda _: failure,
        guidance_reader=lambda _: pytest.fail("no mutable Notion read on recovery"),
        lesson_task=lambda _: pytest.fail("no lesson session on recovery"),
        execute_lesson_read=lambda _: pytest.fail("no lesson read on recovery"),
    )
    assert output == "pass"
    assert events == ["read-original-claim", "reconcile-read-only"]


@pytest.mark.parametrize("held,authorized", [(None, True), ("held-token", False), ("held-token", 1)])
def test_shared_dispatch_authorization_refuses_without_exact_held_claim(held, authorized):
    """The one F04 guard both the claimed and repair routes dispatch through."""
    request = worker_request()
    calls = []

    class Repository:
        def read_unconfirmed_coding_worker_claim(self, task_id, request_id, **kwargs):
            calls.append(("read", task_id, request_id, kwargs))
            return held

        def authorize_coding_worker_provider_dispatch(self, task_id, request_id, token):
            calls.append(("authorize", task_id, request_id, token))
            return authorized

    claim = {"workflow_id": "workflow-1", "owner": "owner-1"}
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        dispatch._authorize_dispatch(Repository(), claim, request)
    assert str(refused.value) == "ckr6-scheduler-dispatch-authorization-refused"
    assert calls[0] == ("read", request.task_id, request.request_id, {
        "workflow_id": "workflow-1", "owner": "owner-1",
        "operation": request.operation.value})
    # No held token never reaches the authorization transaction.
    assert calls[1:] == ([] if held is None else
                         [("authorize", request.task_id, request.request_id, held)])


def test_scheduler_claim_guard_refuses_claim_without_assignment_id():
    claim = {"workflow_id": "w", "task_id": "t", "owner": "o", "request_id": "r",
             "repository": "repo", "pr_number": 1, "head_sha": "a" * 40, "issue_number": 2}
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        dispatch.scheduler_claim_guard(
            repository=object(), scheduler_claim=claim, worker_request=worker_request())
    assert str(refused.value) == "ckr6-scheduler-claim-guard-invalid"


@pytest.mark.parametrize("approved,lessons", [
    (True, "assessed"), (True, "never-assessed"), (True, "none-applicable"), (False, "assessed"),
], ids=["True", "never-assessed", "none-applicable", "False"])
def test_ci_repair_composes_existing_sqlite_scheduler_and_claude_guided_launch(
    tmp_path, monkeypatch, approved, lessons,
):
    """Exercise the real reusable Scheduler/Claude paths, with mocked provider I/O."""
    from dataclasses import replace
    import hashlib

    from agent_os_execution_service import coding_worker_claude_scheduler_host as claude
    from agent_os_execution_service.coding_worker_claude_scheduler_host import (
        CodingWorkerWorkspaceReadback, ProtectedClaudeCodingWorkerHost,
    )
    from agent_os_execution_service.ckr6_model_gateway.contract import AdmissionProof
    from agent_os_execution_service.ckr6_production.debugging import VerifiedDebuggingFailure
    from agent_os_execution_service.ckr_guidance_delivery import (
        ResolvedGuidance, advisory_context, compose_context, guidance_identity_sha256,
    )
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    from workflow_scheduler.models import TaskStatus
    from test_coding_worker_claude_scheduler_host import _process_result
    from agent_os_execution_service.coding_worker_lesson_session import LessonTask

    attempt = "ci-9001-attempt-1"
    request = replace(
        worker_request(), operation=CodingWorkerOperation.REPAIR,
        normalized_failure_evidence_id_or_none=attempt, request_id="",
    )
    os.chmod(tmp_path, 0o700)
    repository = SQLiteRepository(str(tmp_path / "ci-repair.sqlite"))
    os.chmod(tmp_path / "ci-repair.sqlite", 0o600)
    task = task_for(
        request, action="coding-worker:repair",
        status=TaskStatus.DRAFT, lease_lock=None,
    )
    plan = WorkflowPlan(
        workflow_id=task.workflow_id, title="Original approved CI repair",
        created_by=task.owner, mode=WorkflowMode.PRODUCTION,
    )
    plan.add_task(task.id)
    plan.mark_running()
    assert repository.create_workflow_with_tasks(plan, [task])
    if approved:
        repository.create_approval_request(ApprovalRequest(
            id="ci-repair-approved", task_id=request.task_id,
            requested_by="system", decision=ApprovalDecision.APPROVED,
        ))
    claim = {
        "workflow_id": task.workflow_id, "task_id": task.id,
        "owner": task.owner, "request_id": request.request_id,
        "repository": request.repository, "pr_number": 4281,
        "head_sha": request.base_sha, "issue_number": 2425,
    }
    failure = VerifiedDebuggingFailure(
        task_id=request.task_id, repository=request.repository,
        issue_number=2425, task_reference="Original approved CI repair",
        pr_number=4281, head_sha=request.base_sha,
        attempt_id=attempt, failed_hypothesis="Validation passed",
        result_summary="Validation run 9001 failed: regression test",
    )
    digest = guidance_digest(
        "LL-1", "2026-12-15T00:00:00.000Z",
        "Reproduce before editing", "Never retry a speculative repair",
    )
    guidance = (ResolvedGuidance(
        "LL-1", "2026-12-15T00:00:00.000Z",
        "Reproduce before editing", "Never retry a speculative repair", digest,
    ),)
    context = advisory_context(guidance)
    # The prompt the CKR6 receipt was consumed for (gateway composition).
    admitted_prompt = compose_context("Host rules.", "Repair the CI failure.", guidance)
    other_digest = guidance_digest(
        "LL-2", "2026-12-15T00:00:00.000Z", "Something else", "Another guardrail",
    )
    other_prompt = compose_context("Host rules.", "Repair the CI failure.", (ResolvedGuidance(
        "LL-2", "2026-12-15T00:00:00.000Z", "Something else", "Another guardrail",
        other_digest,
    ),))
    carriage = dispatch.GuidanceCarriage(
        "sufficient", guidance,
        guidance_identity_sha256([(g.lesson_id, g.source_revision, g.digest)
                                  for g in guidance]),
        hashlib.sha256(context.encode("utf-8")).hexdigest(), context,
    )
    reading = []
    def reread(status, selected, reader):
        reading.append("CKR11-readback")
        assert status == "sufficient"
        assert selected["selected_lesson_ids"] == ["LL-1"]
        return carriage
    # CKR11's exact revision/digest comparison has its own exhaustive tests.
    # Here we test the REAL Scheduler, launch-verification and Claude host.
    monkeypatch.setattr(dispatch, "_carriage", reread)
    launched = []
    received = {}
    workspace = {"paths": ()}
    expected = verified_result(request)

    def invoke_native(argv, **kwargs):
        launched.append(kwargs["stdin_bytes"].decode())
        # Lessons travel with the edit lock; without a lesson there is no lock.
        assert ("--settings" in argv) is (lessons != "none-applicable")
        assert all("Reproduce" not in argument for argument in argv)
        # A worker that never assessed had every edit denied.
        workspace["paths"] = () if lessons == "never-assessed" else expected.files_changed
        return _process_result()

    monkeypatch.setattr(claude, "run_bounded_posix_process", invoke_native)
    monkeypatch.setattr(claude, "normalize_claude_coding_worker_result",
                        lambda **kwargs: expected)
    if lessons == "assessed":
        # The real same-session check has its own tests against the real program.
        monkeypatch.setattr(claude.LessonSession, "verify_stream",
                            lambda self, stdout, **_: (stdout, {"outcome": "sufficient"}))
    host = ProtectedClaudeCodingWorkerHost(
        request=request, workflow_id=task.workflow_id,
        expected_owner=task.owner,
        implementation_packet={"objective": "repair failing scoped CI"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.358", authenticated=True,
        environment={"ANTHROPIC_MODEL": "claude-test-1"},
        working_directory="/workspace/agent-os",
        receipt_writer=lambda bound, result, *_: received.__setitem__(bound.request_id, result),
        receipt_reader=lambda bound: received.get(bound.request_id),
        workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
            repository=bound.repository, base_sha=bound.base_sha,
            workspace_identity=bound.workspace_identity,
            changed_paths=workspace["paths"],
        ),
    )
    proof = AdmissionProof(
        identity_hash="a" * 64, operation="failed-repair",
        repository=request.repository, issue_number=2425,
        attempt_id=attempt, request_comment_id=1,
        request_created_at="2026-12-15T00:00:00+00:00",
        result_status="not-needed" if lessons == "none-applicable" else "sufficient",
        result_sha256="b" * 64,
        selected_lesson_ids=() if lessons == "none-applicable" else ("LL-1",),
        expected_material=lessons != "none-applicable",
        verified_at="2026-12-15T00:00:00+00:00",
        expires_at="2026-12-16T00:00:00+00:00",
    )
    try:
        kwargs = dict(
            scheduler_claim=claim, worker_request=request,
            repository=repository, protected_claude_host=host,
            verify_current_failure=lambda _: failure,
            guidance_reader=lambda _: pytest.fail("CKR11 uses the canonical carriage"),
            lesson_task=lambda _: LessonTask(
                request=None, repository=request.repository, issue_number=2425,
                head_sha=request.base_sha, require_current=lambda: None),
            execute_lesson_read=lambda _: pytest.fail("the faked worker never reads lessons"),
        )
        if approved and lessons == "none-applicable":
            plain = "Host rules. Repair the CI failure."
            with pytest.raises(dispatch.CodingDispatchBlocked, match="runtime-unbound"):
                dispatch.run_verified_ci_repair_stage(failure, plain, guidance, proof, **kwargs)
            assert dispatch.run_verified_ci_repair_stage(failure, plain, (), proof, **kwargs) == "pass"
            assert len(launched) == 1 and "verified_ci_failure" in launched[0]
            assert "found no applicable lesson" in launched[0] and "Reproduce" not in launched[0]
            settled = repository.get_task(request.task_id)
            assert settled.status is TaskStatus.COMPLETED
            recorded = settled.payload["result"]["guidance_delivery"]
            assert recorded["classification"] == "no-applicable-lesson"
            assert recorded["guidance_identity_sha256"] == guidance_identity_sha256([])
        elif approved and lessons == "never-assessed":
            status = dispatch.run_verified_ci_repair_stage(
                failure, admitted_prompt, guidance, proof, **kwargs)
            assert status != "pass" and len(launched) == 1
            assert repository.get_task(request.task_id).status is TaskStatus.GOVERNANCE_BLOCKED
        elif approved:
            # A receipt consumed for other guidance text cannot launch.
            with pytest.raises(dispatch.CodingDispatchBlocked) as mismatch:
                dispatch.run_verified_ci_repair_stage(
                    failure, other_prompt, guidance, proof, **kwargs,
                )
            assert str(mismatch.value) == "ckr6-repair-admitted-guidance-mismatch"
            assert launched == []
            assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
            status = dispatch.run_verified_ci_repair_stage(
                failure, admitted_prompt, guidance, proof, **kwargs,
            )
            assert status == "pass"
            assert len(launched) == 1
            assert "Reproduce before editing" in launched[0]
            assert "verified_ci_failure" in launched[0]
            assert received[request.request_id] == expected
            assert repository.get_task(request.task_id).status is TaskStatus.COMPLETED
            assert len(reading) >= 2
            with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
                dispatch.run_verified_ci_repair_stage(
                    failure, admitted_prompt, guidance, proof, **kwargs,
                )
            assert len(launched) == 1
        else:
            with pytest.raises(dispatch.CodingDispatchBlocked, match="owner-approval-missing"):
                dispatch.run_verified_ci_repair_stage(
                    failure, admitted_prompt, guidance, proof, **kwargs,
                )
            assert launched == []
            assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


def test_ci_repair_runner_passes_only_owner_installed_existing_ports(monkeypatch):
    """Exercise the public repair binding, using the already-tested stage."""
    verified_failure, repository, claim = object(), object(), {"task_id": "approved"}
    request, claude_host = object(), object()
    binding = dispatch.ProtectedCIRepairBindings(
        repository=repository, scheduler_claim=claim,
        worker_request=request, protected_claude_host=claude_host,
    )
    current_reader = lambda _: verified_failure
    guidance_reader = lambda _: ("verified-lesson",)
    selected = []
    state = {"binding": binding}
    calls = []

    def stage(failure, prompt, guidance, admission, **kwargs):
        calls.append((failure, prompt, guidance, admission, kwargs))
        return "pass"

    monkeypatch.setattr(dispatch, "run_verified_ci_repair_stage", stage)
    def approved_owner(failure):
        selected.append(failure)
        return state["binding"] if failure is verified_failure else None

    run_ci_repair = dispatch.bind_ci_repair_runner(
        read_existing_repair=approved_owner,
        verify_current_failure=current_reader,
        guidance_reader=guidance_reader,
        lesson_task=current_reader,
        execute_lesson_read=guidance_reader,
    )
    proof, guidance = object(), (object(),)
    assert run_ci_repair(verified_failure, "verified prompt", guidance, proof) == "pass"
    assert selected == [verified_failure]
    assert calls == [(verified_failure, "verified prompt", guidance, proof, {
        "scheduler_claim": claim,
        "worker_request": request,
        "repository": repository,
        "protected_claude_host": claude_host,
        "verify_current_failure": current_reader,
        "guidance_reader": guidance_reader,
        "lesson_task": current_reader,
        "execute_lesson_read": guidance_reader,
    })]
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        run_ci_repair(object(), "untrusted prompt", guidance, proof)
    assert str(refused.value) == "ckr6-repair-task-not-approved"
    assert len(calls) == 1
    state["binding"] = None
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        run_ci_repair(verified_failure, "unapproved", guidance, proof)
    assert str(refused.value) == "ckr6-repair-task-not-approved"
    assert len(calls) == 1


@pytest.mark.parametrize("missing", [
    "read_existing_repair", "verify_current_failure", "guidance_reader",
    "lesson_task", "execute_lesson_read",
])
def test_ci_repair_runner_requires_all_protected_ports(missing):
    ports = {
        "read_existing_repair": lambda _: None,
        "verify_current_failure": lambda _: None,
        "guidance_reader": lambda _: None,
        "lesson_task": lambda _: None,
        "execute_lesson_read": lambda _: None,
    }
    ports[missing] = None
    with pytest.raises(dispatch.CodingDispatchBlocked) as refused:
        dispatch.bind_ci_repair_runner(**ports)
    assert str(refused.value) == "ckr6-repair-bindings-unavailable"



def test_repair_ships_switched_off_until_it_has_the_lesson_lock(monkeypatch):
    """It has the lock now, so it ships on. Without it, wiring and launch still refuse."""
    assert dispatch.REPAIR_HAS_LESSON_LOCK is True
    monkeypatch.setattr(dispatch, "REPAIR_HAS_LESSON_LOCK", False)
    launched = []
    ports = {name: lambda *_: launched.append(True) for name in (
        "read_existing_repair", "verify_current_failure", "guidance_reader",
        "lesson_task", "execute_lesson_read")}
    with pytest.raises(dispatch.CodingDispatchBlocked, match="^ckr6-repair-disabled-without-lesson-lock$"):
        dispatch.bind_ci_repair_runner(**ports)
    with pytest.raises(dispatch.CodingDispatchBlocked, match="^ckr6-repair-disabled-without-lesson-lock$"):
        dispatch.run_verified_ci_repair_stage(
            object(), "prompt", (object(),), object(), scheduler_claim={}, worker_request=object(),
            repository=object(), protected_claude_host=object(),
            **{name: ports[name] for name in ports if name != "read_existing_repair"})
    assert launched == []
