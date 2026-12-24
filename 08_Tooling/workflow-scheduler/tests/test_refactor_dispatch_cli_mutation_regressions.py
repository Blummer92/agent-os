"""Contract tests for the Scheduler CLI's refactored command dispatch."""
from __future__ import annotations
import json
import sys
from types import SimpleNamespace
import pytest
from workflow_scheduler import cli as module


@pytest.mark.parametrize("argv,expected_method,expected_args,expected_kwargs", [
    (["create", "flow.yaml"], "create_workflow", ("flow.yaml",), {}),
    (["list"], "list_workflows", (), {}),
    (["status", "wf"], "get_workflow_status", ("wf",), {}),
    (["run", "wf", "--max-workers", "3"], "run_workflow", ("wf",), {}),
    (["approve", "task", "--approver", "owner"], "approve", ("task", "owner"), {}),
    (["reject", "task", "--approver", "owner", "--reason", "invalid"],
        "reject", ("task", "owner", "invalid"), {}),
    (["pause-task", "task"], "pause_task", ("task",), {}),
    (["resume-task", "task"], "resume_task", ("task",), {}),
    (["cancel-task", "task", "--reason", "stop"], "cancel_task", ("task", "stop"), {}),
    (["pause-workflow", "wf"], "pause_workflow", ("wf",), {}),
    (["resume-workflow", "wf"], "resume_workflow", ("wf",), {}),
    (["cancel-workflow", "wf", "--reason", "stop"], "cancel_workflow", ("wf", "stop"), {}),
    (["recover-continuations", "wf"], "recover_pending_continuations", ("wf",), {}),
    (["audit", "--workflow-id", "wf", "--task-id", "task"],
        "show_audit_log", (), {"workflow_id": "wf", "task_id": "task"}),
])
def test_exact_cli_command_dispatch(monkeypatch, capsys, argv, expected_method, expected_args, expected_kwargs):
    called, closed, initialized = [], [], []

    class DummyCLI:
        def __init__(self, db_path, max_workers):
            initialized.append((db_path, max_workers))
            self.repository = SimpleNamespace(close=lambda: closed.append(True))

        def __getattr__(self, name):
            def invoke(*args, **kwargs):
                called.append((name, args, kwargs))
                return {"status": "pass", "method": name}
            return invoke

    monkeypatch.setattr(module, "WorkflowSchedulerCLI", DummyCLI)
    monkeypatch.setattr(sys, "argv", ["workflow-scheduler", *argv, "--db", ":memory:"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 0
    assert called == [(expected_method, expected_args, expected_kwargs)]
    assert initialized == [(":memory:", 3 if "--max-workers" in argv else 1)]
    assert closed == [True]
    assert json.loads(capsys.readouterr().out) == {"status": "pass", "method": expected_method}


def test_cli_failure_is_reported_and_repository_is_closed(monkeypatch, capsys):
    closed = []

    class BrokenCLI:
        def __init__(self, **kwargs):
            self.repository = SimpleNamespace(close=lambda: closed.append(True))
        def list_workflows(self):
            raise RuntimeError("synthetic lookup failed")
        @staticmethod
        def _format_response(**kwargs):
            return kwargs

    monkeypatch.setattr(module, "WorkflowSchedulerCLI", BrokenCLI)
    monkeypatch.setattr(sys, "argv", ["workflow-scheduler", "list", "--db", ":memory:"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 1
    assert closed == [True]
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "fail"
    assert result["checks_failed"] == ["command_failed"]
    assert result["error"] == "synthetic lookup failed"



def test_unknown_command_has_specific_refusal_without_invoking_cli():
    class NoCalls:
        def __getattr__(self, name):
            raise AssertionError("unexpected CLI method access: " + name)

    assert module._dispatch_cli_command(
        NoCalls(), SimpleNamespace(command="invalid-test-command")
    ) == {
        "status": "fail",
        "error": "Unknown command: invalid-test-command",
    }


@pytest.mark.parametrize(
    ("workflow_id", "task_id"), [
        ("wf-specific", "task-specific"),
        ("wf-specific", None),
        (None, "task-specific"),
        (None, None),
    ],
)
def test_audit_dispatch_preserves_optional_filter_identity(workflow_id, task_id):
    seen = []

    class FakeCLI:
        def show_audit_log(self, *, workflow_id, task_id):
            seen.append((workflow_id, task_id))
            return {"status": "pass", "records": []}

    args = SimpleNamespace(command="audit")
    if workflow_id is not None:
        args.workflow_id = workflow_id
    if task_id is not None:
        args.task_id = task_id
    assert module._dispatch_cli_command(FakeCLI(), args) == {"status": "pass", "records": []}
    assert seen == [(workflow_id, task_id)]


def test_dispatch_returns_original_handler_result_without_interpreting_it():
    output = {"status": "fail", "reason": "synthetic-authorization-rejected", "details": [1, 2]}
    seen = []

    class FakeCLI:
        def cancel_task(self, task_id, reason):
            seen.append((task_id, reason))
            return output

    returned = module._dispatch_cli_command(
        FakeCLI(), SimpleNamespace(command="cancel-task", task_id="task-test", reason="no")
    )
    assert returned is output
    assert seen == [("task-test", "no")]
