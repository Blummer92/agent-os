"""Scheduler coding-worker binding and durable settlement tests."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agent_os_execution_service.coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION,
    CodingWorkerOperation,
    CodingWorkerRequest,
    CodingWorkerResult,
    CodingWorkerStatus,
)
from agent_os_execution_service.scheduler_coding_worker_adapter import (
    GovernedCodingWorkerTaskAdapter,
)
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.models import Task, TaskMode, TaskStatus


def worker_request():
    return CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id="task:4267",
        repository="Blummer92/agent-os",
        issue_or_handoff_identity="issue:4267",
        base_sha="a" * 40,
        workspace_identity="workspace:4267",
        operation=CodingWorkerOperation.IMPLEMENT,
        implementation_packet_source_identity="packet:4267",
        executor_handoff_id="handoff:4267",
        allowed_paths=("08_Tooling/workflow-scheduler",),
        forbidden_paths=(".github",),
    )


def verified_result(request, **overrides):
    data = dict(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id,
        task_id=request.task_id,
        repository=request.repository,
        base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=CodingWorkerStatus.COMPLETED,
        summary="Stage completed; QA still required",
        files_inspected=("08_Tooling/workflow-scheduler/src/workflow_scheduler/cli.py",),
        files_changed=("08_Tooling/workflow-scheduler/tests/test_cli.py",),
        commands_run=(),
        tests_run=(),
        test_result_ids=(),
        diagnostic_ids=(),
        assumption_ids=(),
        unresolved_question_ids=(),
        scope_violation_paths=(),
        blocked_reason_or_none=None,
        patch_identity_or_none="patch:4267",
        result_sha_or_none="b" * 40,
    )
    data.update(overrides)
    return CodingWorkerResult(**data)


def task_for(request, **overrides):
    values = dict(
        id=request.task_id, workflow_id="workflow-4267",
        type="coding-worker", owner="system",
        action="coding-worker:implement",
        idempotency_key=request.request_id,
        mode=TaskMode.PRODUCTION, production_ready=True,
        status=TaskStatus.RUNNING,
        lease_lock=datetime.now(timezone.utc),
        payload={"coding_worker_request_id": request.request_id},
    )
    values.update(overrides)
    return Task(**values)


def test_real_verified_worker_stage_only_not_parent_acceptance():
    request = worker_request()
    observations = []
    result = verified_result(request)
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda bound: observations.append(("invoke", bound)) or result,
        verify=lambda bound, actual: observations.append(("verify", actual)) or True,
    )
    outcome = adapter._execute_worker_stage(task_for(request))
    assert outcome["status"] == "success"
    assert observations == [("invoke", request), ("verify", result)]
    output = outcome["output"]
    assert output["coding_worker_result_id"] == result.result_id
    assert output["validation_verified"] is False
    assert output["independent_qa_verified"] is False
    assert output["parent_acceptance_verified"] is False
    assert output["external_write_authorized"] is False


@pytest.mark.parametrize("overrides", [
    {"mode": TaskMode.DRAFT},
    {"production_ready": False},
    {"action": "read:unrelated"},
    {"payload": {}},
    {"payload": {"coding_worker_request_id": "forged"}},
    {"status": TaskStatus.DRAFT},
])
def test_invalid_task_never_invokes_worker(overrides):
    request = worker_request()
    called = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: called.append("invoke"),
        verify=lambda *_: called.append("verify"),
    )
    assert adapter._execute_worker_stage(task_for(request, **overrides))["status"] == "blocked"
    assert called == []


def test_worker_invocation_error_keeps_outcome_uncertain():
    request = worker_request()
    def broken(_):
        raise RuntimeError("private diagnostics")
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=broken, verify=lambda *_: True,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter._execute_worker_stage(task_for(request))


def test_missing_readback_does_not_accept_worker_self_report():
    request = worker_request()
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(request),
        verify=lambda *_: False,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter._execute_worker_stage(task_for(request))


def test_cross_head_worker_result_refused_even_if_verify_would_pass():
    request = worker_request()
    checked = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(request, base_sha="c" * 40),
        verify=lambda *_: checked.append("unexpected") or True,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter._execute_worker_stage(task_for(request))
    assert checked == []


def test_confirmed_worker_error_settles_as_failure():
    request = worker_request()
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(
            request, status=CodingWorkerStatus.EXECUTION_FAILURE,
        ),
        verify=lambda *_: True,
    )
    assert adapter._execute_worker_stage(task_for(request))["status"] == "failure"


def test_reported_out_of_scope_path_is_not_success():
    request = worker_request()
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(
            request, files_changed=(".github/workflows/bypass.yml",),
        ),
        verify=lambda *_: True,
    )
    assert adapter._execute_worker_stage(task_for(request))["status"] == "failure"


def test_unsupported_test_capability_fails_before_invocation():
    request = worker_request()
    with pytest.raises(ValueError, match="implementation-stage"):
        GovernedCodingWorkerTaskAdapter(
            request=replace(request, operation=CodingWorkerOperation.TEST, request_id=""),
            workflow_id="workflow-4267", expected_owner="system",
            invoke=lambda _: None,
            verify=lambda *_: True,
        )


@pytest.mark.parametrize("worker_is_uncertain", [False, True])
def test_real_sqlite_executor_claims_and_reconciles_worker(
    tmp_path, worker_is_uncertain,
):
    """The production adapter is exercised through the real persistent executor."""
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.models import ApprovalDecision, ApprovalRequest

    request = worker_request()
    repository = SQLiteRepository(str(tmp_path / "worker.sqlite"))
    try:
        task = task_for(
            request,
            status=TaskStatus.DRAFT,
            lease_lock=None,
        )
        repository.create_task(task)
        repository.create_approval_request(ApprovalRequest(
            id="approved-4267",
            task_id=request.task_id,
            requested_by="system",
            decision=ApprovalDecision.APPROVED,
        ))

        calls = []

        def invoke(actual):
            calls.append(actual.request_id)
            if worker_is_uncertain:
                raise RuntimeError("external provider unreachable")
            return verified_result(actual)

        adapter = GovernedCodingWorkerTaskAdapter(
            request=request, workflow_id="workflow-4267", expected_owner="system",
            invoke=invoke,
            verify=lambda *_: True,
        )
        outcome = Executor(
            adapter, repository, AuditLogger(repository),
        ).execute(repository.get_task(request.task_id))
        persisted = repository.get_task(request.task_id)
        assert calls == [request.request_id]
        if worker_is_uncertain:
            assert outcome.status == "blocked"
            assert outcome.blockers == ["external_execution_outcome_uncertain"]
            assert persisted.status is TaskStatus.RUNNING
            assert persisted.lease_lock is not None
            assert repository.try_claim_execution(request.task_id) is None
        else:
            assert outcome.status == "pass"
            assert persisted.status is TaskStatus.COMPLETED
            assert persisted.lease_lock is None
            assert persisted.payload["result"]["parent_acceptance_verified"] is False
            assert persisted.payload["result"]["independent_qa_verified"] is False
    finally:
        repository.close()


@pytest.mark.parametrize("overrides", [
    {"workflow_id": "another-workflow"},
    {"owner": "untrusted-worker"},
    {"idempotency_key": "other-request"},
    {"lease_lock": None},
])
def test_worker_binding_rejects_wrong_owner_workflow_or_claim(overrides):
    request = worker_request()
    called = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: called.append("invoke"),
        verify=lambda *_: called.append("verify"),
    )
    result = adapter._execute_worker_stage(task_for(request, **overrides))
    assert result["status"] == "blocked"
    assert called == []


def test_reconcile_uncertain_worker_after_repository_restart_without_reinvoke(tmp_path):
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor

    request = worker_request()
    db = str(tmp_path / "recover.sqlite")
    launches = []
    first = SQLiteRepository(db)
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    first.create_task(task)
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision
    first.create_approval_request(ApprovalRequest(
        id="recovery-approved", task_id=task.id, requested_by="system",
        decision=ApprovalDecision.APPROVED,
    ))

    def launched(_):
        launches.append(request.request_id)
        raise RuntimeError("lost receipt")

    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=launched, verify=lambda *_: True,
    )
    initial = Executor(adapter, first, AuditLogger(first)).execute(first.get_task(task.id))
    assert initial.status == "blocked"
    assert len(launches) == 1
    first.close()

    second = SQLiteRepository(db)
    assert second.get_task(task.id).payload["external_execution_state"] == "dispatch_reserved"
    # The protected host reacquires the original token from durable local
    # authority, not from the untrusted worker result.
    import sqlite3
    with sqlite3.connect(db) as connection:
        token = connection.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (task.id,),
        ).fetchone()[0]
    assert token
    reads = []
    def read_only(bound):
        reads.append(bound.request_id)
        return verified_result(bound)

    assert adapter.reconcile(second, claim_token=token, read_result=read_only) is True
    assert reads == [request.request_id]
    assert launches == [request.request_id]
    persisted = second.get_task(task.id)
    assert persisted.status is TaskStatus.COMPLETED
    assert persisted.lease_lock is None
    assert persisted.payload["result"]["independent_qa_verified"] is False
    assert adapter.reconcile(second, claim_token=token, read_result=read_only) is False
    assert len(reads) == 1
    second.close()


def test_reconcile_refuses_unverified_or_unrelated_receipt(tmp_path):
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor

    request = worker_request()
    repo = SQLiteRepository(str(tmp_path / "unverified.sqlite"))
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    repo.create_task(task)
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision
    repo.create_approval_request(ApprovalRequest(
        id="verification-approved", task_id=task.id, requested_by="system",
        decision=ApprovalDecision.APPROVED,
    ))
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: (_ for _ in ()).throw(RuntimeError("lost result")),
        verify=lambda *_: False,
    )
    assert Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(task.id)).status == "blocked"
    import sqlite3
    with sqlite3.connect(repo.db_path) as connection:
        token = connection.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (task.id,),
        ).fetchone()[0]
    assert token
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter.reconcile(repo, claim_token=token, read_result=lambda bound: verified_result(bound))
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter.reconcile(repo, claim_token=token, read_result=lambda bound: verified_result(bound, base_sha="c" * 40))
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert repo.get_task(task.id).lease_lock is not None
    repo.close()


def test_reconciler_rejects_wrong_claim_token_without_settlement(tmp_path):
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor

    request = worker_request()
    repo = SQLiteRepository(str(tmp_path / "claimed.sqlite"))
    repo.create_task(task_for(request, status=TaskStatus.DRAFT, lease_lock=None))
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision
    repo.create_approval_request(ApprovalRequest(
        id="wrong-token-approved", task_id=request.task_id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: (_ for _ in ()).throw(RuntimeError("unconfirmed")),
        verify=lambda *_: True,
    )
    outcome = Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(request.task_id))
    assert outcome.blockers == ["external_execution_outcome_uncertain"]
    assert adapter.reconcile(
        repo, claim_token="wrong-claim", read_result=lambda bound: verified_result(bound),
    ) is False
    assert repo.get_task(request.task_id).status is TaskStatus.RUNNING
    assert repo.get_task(request.task_id).lease_lock is not None
    repo.close()


def test_worker_crash_before_marker_handler_remains_recoverable(tmp_path):
    """A non-Python worker termination cannot strand the original claim."""
    import sqlite3
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import ApprovalDecision, ApprovalRequest

    request = worker_request()
    db = str(tmp_path / "prearmed-crash.sqlite")
    repo = SQLiteRepository(db)
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    repo.create_task(task)
    repo.create_approval_request(ApprovalRequest(
        id="crash-approved", task_id=task.id, requested_by="system",
        decision=ApprovalDecision.APPROVED,
    ))
    launches = []

    def abrupt_exit(_request):
        launches.append(_request.request_id)
        claimed = repo.get_task(task.id)
        assert claimed.payload["external_execution_state"] == "dispatch_reserved"
        raise SystemExit(42)

    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=abrupt_exit, verify=lambda *_: True,
    )
    with pytest.raises(SystemExit):
        Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(task.id))
    repo.close()

    with sqlite3.connect(db) as conn:
        token = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (task.id,),
        ).fetchone()[0]
    reopened = SQLiteRepository(db)
    try:
        claimed = reopened.get_task(task.id)
        assert claimed.status is TaskStatus.RUNNING
        assert claimed.payload["external_execution_state"] == "dispatch_reserved"
        assert reopened.try_claim_execution(task.id) is None
        assert adapter.reconcile(
            reopened, claim_token=token,
            read_result=lambda bound: verified_result(bound),
        ) is True
        finished = reopened.get_task(task.id)
        assert finished.status is TaskStatus.COMPLETED
        assert "external_execution_state" not in finished.payload
        assert launches == [request.request_id]
    finally:
        reopened.close()


def test_failed_atomic_prearm_never_launches_external_worker(tmp_path):
    """A storage outage at claim creation is safely before any effects."""
    import sqlite3
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import ApprovalDecision, ApprovalRequest

    request = worker_request()
    db = str(tmp_path / "prearm-failure.sqlite")
    repo = SQLiteRepository(db)
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    repo.create_task(task)
    repo.create_approval_request(ApprovalRequest(
        id="prearm-approved", task_id=task.id, requested_by="system",
        decision=ApprovalDecision.APPROVED,
    ))
    with sqlite3.connect(db) as conn:
        conn.execute("""
            CREATE TRIGGER deny_atomic_prearm BEFORE UPDATE ON tasks
            WHEN NEW.status = 'running'
              AND json_extract(NEW.payload, '$.external_execution_state') = 'unconfirmed'
            BEGIN SELECT RAISE(ABORT, 'simulated claim outage'); END
        """)
    called = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda r: called.append(r) or verified_result(r),
        verify=lambda *_: True,
    )
    result = Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(task.id))
    assert result.success is False
    assert called == []
    persisted = repo.get_task(task.id)
    assert persisted.status is TaskStatus.DRAFT
    assert persisted.lease_lock is None
    repo.close()


def test_public_worker_adapter_cannot_relaunch_from_any_recovery_snapshot():
    request = worker_request()
    calls = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda bound: calls.append(bound) or verified_result(bound),
        verify=lambda *_: True,
    )
    for state in (None, "unconfirmed", "dispatch_reserved"):
        payload = {"coding_worker_request_id": request.request_id}
        if state is not None:
            payload["external_execution_state"] = state
        outcome = adapter.execute(task_for(request, payload=payload))
        assert outcome["blocked_reason"] == "coding-worker-direct-dispatch-forbidden"
    assert calls == []


@pytest.mark.parametrize("stale_snapshot", [False, True], ids=["reopened", "stale-unconfirmed"])
def test_restarted_worker_adapter_cannot_reconsume_original_launch_claim(tmp_path, monkeypatch, stale_snapshot):
    from copy import deepcopy
    import sqlite3
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision

    request = worker_request()
    db = str(tmp_path / "single-launch.sqlite")
    repo = SQLiteRepository(db)
    current = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    repo.create_task(current)
    repo.create_approval_request(ApprovalRequest(
        id="single-launch-approved", task_id=current.id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    launches = []
    def lost_receipt(bound):
        launches.append(bound.request_id)
        raise RuntimeError("unavailable worker result")
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lost_receipt, verify=lambda *_: True,
    )
    snapshots = []
    execute_claimed = adapter.execute_claimed

    def capture_claim(task, **authority):
        snapshots.append(deepcopy(task))
        return execute_claimed(task, **authority)

    monkeypatch.setattr(adapter, "execute_claimed", capture_claim)
    initial = Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(current.id))
    assert initial.blockers == ["external_execution_outcome_uncertain"]
    repo.close()
    with sqlite3.connect(db) as conn:
        token = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (current.id,),
        ).fetchone()[0]
    reopened = SQLiteRepository(db)
    try:
        task = reopened.get_task(current.id)
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        second = GovernedCodingWorkerTaskAdapter(
            request=request, workflow_id="workflow-4267", expected_owner="system",
            invoke=lambda bound: launches.append("duplicate") or verified_result(bound),
            verify=lambda *_: True,
        )
        assert len(snapshots) == 1
        assert snapshots[0].payload["external_execution_state"] == "unconfirmed"
        if stale_snapshot:
            with pytest.raises(ExternalExecutionOutcomeUncertain, match="coding-worker-launch-already-reserved"):
                second.execute_claimed(snapshots[0], repository=reopened, claim_token=token)
        else:
            result = second.execute_claimed(task, repository=reopened, claim_token=token)
            assert result["status"] == "blocked"
            assert result["blocked_reason"] == "coding-worker-direct-dispatch-forbidden"
        assert reopened.reserve_coding_worker_launch(current.id, request.request_id, token) is False
        assert launches == [request.request_id]
        assert reopened.try_claim_execution(current.id) is None
        held = reopened.get_task(current.id)
        assert held.status is TaskStatus.RUNNING
        assert held.payload["external_execution_state"] == "dispatch_reserved"
        assert second.reconcile(reopened, claim_token=token, read_result=verified_result) is True
        settled = reopened.get_task(current.id)
        assert settled.status is TaskStatus.COMPLETED
        assert settled.payload["result"]["parent_acceptance_verified"] is False
        assert settled.payload["result"]["independent_qa_verified"] is False
        assert launches == [request.request_id]
    finally:
        reopened.close()
