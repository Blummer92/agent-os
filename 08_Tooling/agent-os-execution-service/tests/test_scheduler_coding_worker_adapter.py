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
from workflow_scheduler.execution.executor import ExternalExecutionOutcomeUncertain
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
    outcome = adapter.execute(task_for(request))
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
    assert adapter.execute(task_for(request, **overrides))["status"] == "blocked"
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
        adapter.execute(task_for(request))


def test_missing_readback_does_not_accept_worker_self_report():
    request = worker_request()
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(request),
        verify=lambda *_: False,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter.execute(task_for(request))


def test_cross_head_worker_result_refused_even_if_verify_would_pass():
    request = worker_request()
    checked = []
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(request, base_sha="c" * 40),
        verify=lambda *_: checked.append("unexpected") or True,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        adapter.execute(task_for(request))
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
    assert adapter.execute(task_for(request))["status"] == "failure"


def test_reported_out_of_scope_path_is_not_success():
    request = worker_request()
    adapter = GovernedCodingWorkerTaskAdapter(
        request=request, workflow_id="workflow-4267", expected_owner="system",
        invoke=lambda _: verified_result(
            request, files_changed=(".github/workflows/bypass.yml",),
        ),
        verify=lambda *_: True,
    )
    assert adapter.execute(task_for(request))["status"] == "failure"


def test_unsupported_test_capability_fails_before_invocation():
    request = worker_request()
    with pytest.raises(ValueError, match="implementation-stage"):
        GovernedCodingWorkerTaskAdapter(
            request=replace(request, operation=CodingWorkerOperation.TEST, request_id=""),
            workflow_id="workflow-4267", expected_owner="system",
            invoke=lambda _: None,
            verify=lambda *_: True,
        )
