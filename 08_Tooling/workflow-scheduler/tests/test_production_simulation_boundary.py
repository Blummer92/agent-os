"""P0 regression: simulations cannot complete production-marked tasks."""

import pytest

from workflow_scheduler.adapters import NoopAdapter
from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.cli import WorkflowSchedulerCLI
from workflow_scheduler.execution import Executor
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, ExecutionContext, ExecutionRequest,
    Task, TaskMode, TaskStatus, WorkflowMode, WorkflowPlan, WorkflowStatus,
)
from workflow_scheduler.repository import SQLiteRepository
from workflow_scheduler.time_utils import utc_now


def task_for(workflow_id="wf", **overrides):
    fields = dict(id="task", workflow_id=workflow_id, type="test", owner="system",
                  action="test:run", idempotency_key="unique")
    fields.update(overrides)
    return Task(**fields)


@pytest.mark.parametrize("parent_mode", [WorkflowMode.DRAFT, WorkflowMode.GATE, WorkflowMode.PRODUCTION])
@pytest.mark.parametrize("task_marker", ["mode", "production_ready", "none"])
def test_executor_never_completes_production_under_simulation(parent_mode, task_marker):
    repo = SQLiteRepository(":memory:")
    task = task_for(**({"mode": TaskMode.PRODUCTION} if task_marker == "mode"
                       else {"production_ready": True} if task_marker == "production_ready" else {}))
    plan = WorkflowPlan(workflow_id="wf", title="test", created_by="test",
                        mode=parent_mode, tasks=[task.id], dependencies={task.id: []})
    assert repo.create_workflow_with_tasks(plan, [task])
    # A real approval must not override the simulation boundary.
    if task_marker != "none":
        repo.create_approval_request(ApprovalRequest(
            id="approval", task_id=task.id, requested_by="test",
            decision=ApprovalDecision.APPROVED))
    adapter = NoopAdapter()
    runner = Executor(adapter=adapter, repository=repo, audit_logger=AuditLogger(repository=repo))
    result = runner.execute(repo.get_task(task.id))
    unsafe = parent_mode is WorkflowMode.PRODUCTION or task_marker != "none"
    if unsafe:
        assert result.status == "blocked"
        assert "production_adapter_required" in result.blockers
        assert repo.get_task(task.id).status is TaskStatus.DRAFT
        assert repo.get_task(task.id).lease_lock is None
        assert adapter.get_execution_log() == []
        assert not any(e.event_type == "task_completed" for e in AuditLogger(repository=repo).get_events())
    else:
        assert result.success is True
        assert repo.get_task(task.id).status is TaskStatus.COMPLETED
    repo.close()


@pytest.mark.parametrize("marker", ["mode", "production_ready"])
def test_noop_direct_call_refuses_production_task_and_request(marker):
    adapter = NoopAdapter()
    task = task_for(**({"mode": TaskMode.PRODUCTION} if marker == "mode"
                       else {"production_ready": True}))
    request = ExecutionRequest(
        task_id=task.id, workflow_id=task.workflow_id, owner=task.owner,
        payload={}, idempotency_key=task.idempotency_key,
        mode=task.mode.value, approval_required=False,
        production_ready=task.production_ready, execution_id="execution",
        run_id="run", attempt_number=1, created_at=utc_now(),
        execution_context=ExecutionContext(),
    )
    for value in (task, request):
        result = adapter.execute(value)
        assert result["success"] is False
        assert result["error"] == "production_adapter_required"
    assert adapter.get_execution_log() == []


@pytest.mark.parametrize("parent_mode", ["Draft", "Gate"])
@pytest.mark.parametrize("marker", ["mode", "production_ready"])
def test_cli_mixed_mode_blocks_before_any_state_change(tmp_path, parent_mode, marker):
    import yaml
    cli = WorkflowSchedulerCLI(db_path=str(tmp_path / "state.db"))
    plan = {
        "workflow_id": "wf", "title": "mixed", "mode": parent_mode,
        "tasks": [
            {"id": "safe", "action": "test:safe"},
            {"id": "prod", "action": "test:prod",
             **({"mode": "Production"} if marker == "mode" else {"production_ready": True})},
        ],
    }
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan), encoding="utf-8")
    assert cli.create_workflow(str(path))["status"] == "pass"
    before = cli.show_audit_log()["event_count"]
    result = cli.run_workflow("wf")
    assert result["status"] == "blocked"
    assert result["blockers"] == ["production_adapter_required"]
    assert cli.repository.get_workflow("wf").status is WorkflowStatus.DRAFT
    assert all(t.status is TaskStatus.DRAFT and t.lease_lock is None
               for t in cli.repository.list_workflow_tasks("wf"))
    assert cli.adapter.get_execution_log() == []
    assert cli.show_audit_log()["event_count"] == before
    cli.repository.close()


def test_direct_standalone_draft_task_keeps_legacy_execution_contract():
    """Task-only callers do not need a parent workflow row."""
    repo = SQLiteRepository(":memory:")
    task = task_for()
    repo.create_task(task)
    adapter = NoopAdapter()
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(repo.get_task(task.id))
    assert result.success is True
    assert repo.get_task(task.id).status is TaskStatus.COMPLETED
    assert len(adapter.get_execution_log()) == 1
    repo.close()


def test_direct_standalone_production_marker_refuses_simulation():
    """A missing parent cannot hide a persisted production marker."""
    repo = SQLiteRepository(":memory:")
    task = task_for(production_ready=True)
    repo.create_task(task)
    adapter = NoopAdapter()
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(repo.get_task(task.id))
    assert result.status == "blocked"
    assert "production_adapter_required" in result.blockers
    assert repo.get_task(task.id).status is TaskStatus.DRAFT
    assert repo.get_task(task.id).lease_lock is None
    assert adapter.get_execution_log() == []
    repo.close()


@pytest.mark.parametrize("marker", ["parent", "mode", "ready"])
def test_reopened_executor_refuses_persisted_production_scope(tmp_path, marker):
    path = str(tmp_path / "restart.db")
    repo = SQLiteRepository(path)
    task = task_for(**(
        {"mode": TaskMode.PRODUCTION} if marker == "mode"
        else {"production_ready": True} if marker == "ready" else {}
    ))
    plan = WorkflowPlan(workflow_id="wf", title="restart", created_by="test",
                        mode=WorkflowMode.PRODUCTION if marker == "parent" else WorkflowMode.DRAFT,
                        tasks=[task.id], dependencies={task.id: []})
    assert repo.create_workflow_with_tasks(plan, [task])
    stale = repo.get_task(task.id)
    repo.close()

    reopened = SQLiteRepository(path)
    adapter = NoopAdapter()
    result = Executor(adapter, reopened, AuditLogger(repository=reopened)).execute(stale)
    assert result.status == "blocked"
    assert "production_adapter_required" in result.blockers
    assert reopened.get_task(task.id).status is TaskStatus.DRAFT
    assert reopened.get_task(task.id).lease_lock is None
    assert adapter.get_execution_log() == []
    reopened.close()


def test_reopened_real_adapter_completes_explicitly_approved_production_task(tmp_path):
    """A real adapter remains eligible; the simulation fence is not universal."""
    path = str(tmp_path / "real.db")
    repo = SQLiteRepository(path)
    task = task_for(mode=TaskMode.PRODUCTION, production_ready=True)
    plan = WorkflowPlan(workflow_id="wf", title="real", created_by="test",
                        mode=WorkflowMode.PRODUCTION,
                        tasks=[task.id], dependencies={task.id: []})
    assert repo.create_workflow_with_tasks(plan, [task])
    repo.create_approval_request(ApprovalRequest(
        id="approved", task_id=task.id, requested_by="test",
        decision=ApprovalDecision.APPROVED))
    repo.close()

    class RealAdapter:
        simulation_only = False
        accepts_execution_request = False

        def __init__(self):
            self.calls = []

        def execute(self, value):
            self.calls.append(value.id)
            return {"success": True, "error": None, "output": {"real_execution": True}}

    reopened = SQLiteRepository(path)
    adapter = RealAdapter()
    result = Executor(adapter, reopened, AuditLogger(repository=reopened)).execute(reopened.get_task(task.id))
    assert result.success is True
    assert adapter.calls == ["task"]
    assert reopened.get_task(task.id).status is TaskStatus.COMPLETED
    assert reopened.get_task(task.id).lease_lock is None
    reopened.close()


@pytest.mark.parametrize("parent_mode,marker,expect_claim", [
    (WorkflowMode.PRODUCTION, None, False),
    (WorkflowMode.DRAFT, "mode", False),
    (WorkflowMode.GATE, "ready", False),
    (WorkflowMode.DRAFT, None, True),
])
def test_claim_sql_atomically_rejects_simulated_production(parent_mode, marker, expect_claim):
    """The SQL predicate protects the admission transaction, not just preflight."""
    repo = SQLiteRepository(":memory:")
    task = task_for(**(
        {"mode": TaskMode.PRODUCTION} if marker == "mode"
        else {"production_ready": True} if marker == "ready" else {}
    ))
    plan = WorkflowPlan(workflow_id="wf", title="claim", created_by="test",
                        mode=parent_mode, tasks=[task.id], dependencies={task.id: []})
    assert repo.create_workflow_with_tasks(plan, [task])
    persisted = repo.get_task(task.id)
    token = repo.try_claim_execution(
        task.id, snapshot=persisted._repository_snapshot,
        forbid_simulated_production=True,
    )
    assert (token is not None) is expect_claim
    if token is not None:
        assert repo.release_execution_claim(task.id, token) is True
    else:
        assert repo.get_task(task.id).status is TaskStatus.DRAFT
        assert repo.get_task(task.id).lease_lock is None
    repo.close()
