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
