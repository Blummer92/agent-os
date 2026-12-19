"""Pure test data builders shared by adapter and OS-process crash tests.

Do not import the adapter test module or execute collected tests in a child process.
"""
from datetime import datetime, timezone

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




def running_parent(repository, workflow_id="workflow-4267"):
    """Register the active parent plan a launch reservation requires.

    The Scheduler refuses a coding-worker launch reservation unless the
    task's parent workflow row exists and is active (QA 4424 E4).
    """
    import sqlite3

    with sqlite3.connect(repository.db_path) as db:
        db.execute(
            "INSERT OR IGNORE INTO workflows (workflow_id, title, created_by, mode, "
            "status, tasks, dependencies, metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (workflow_id, "coding worker", "system", "production", "running",
             '["task:4267"]', "{}", "{}", "2026-12-19T00:00:00Z",
             "2026-12-19T00:00:00Z"),
        )


def authorize_launch(repository, request, owner="system", workflow_id="workflow-4267"):
    """Commit the ONE provider dispatch decision exactly as protected dispatch does.

    Protected dispatch reads back the held claim and authorizes immediately
    before provider I/O. Settlement requires that committed decision
    (QA #4437 Q-01), so tests that model a real launch take this step first.
    """
    token = repository.read_unconfirmed_coding_worker_claim(
        request.task_id, request.request_id, workflow_id=workflow_id,
        owner=owner, operation=request.operation.value,
    )
    assert token is not None
    assert repository.authorize_coding_worker_provider_dispatch(
        request.task_id, request.request_id, token,
    ) is True
