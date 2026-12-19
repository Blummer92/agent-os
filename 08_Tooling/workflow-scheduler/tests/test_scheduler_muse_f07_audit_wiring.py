"""Muse F07: refuse mismatched canonical SQLite audit before provider I/O."""
import pytest
from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.execution import Executor
from workflow_scheduler.models import Task, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

class SuccessAdapter(TaskAdapter):
    def __init__(self):
        self.calls = 0
    def execute(self, task):
        self.calls += 1
        return {"success": True, "output": {"ok": True}}

class LoggerSubclass(AuditLogger):
    pass

@pytest.fixture
def repo(tmp_path):
    db = SQLiteRepository(str(tmp_path / "f07-muse.sqlite"))
    yield db
    db.close()

def task_for(repo):
    task = Task(id="task", workflow_id="workflow", type="test", owner="owner",
                action="read:test", idempotency_key="task")
    repo.create_task(task)
    return task

@pytest.mark.parametrize("kind", ["missing", "different", "subclass"])
def test_mismatched_canonical_audit_fails_before_adapter(repo, kind):
    adapter = SuccessAdapter()
    additional = None
    if kind == "missing":
        logger = AuditLogger(repository=None)
    elif kind == "subclass":
        logger = LoggerSubclass(repository=repo)
    else:
        additional = SQLiteRepository(repo.db_path)
        logger = AuditLogger(repository=additional)
    try:
        task = task_for(repo)
        result = Executor(adapter, repo, logger).execute(task)
        assert result.success is False
        assert result.blockers == ["audit_configuration_invalid"]
        assert adapter.calls == 0
        saved = repo.get_task(task.id)
        assert saved.status is TaskStatus.DRAFT
        assert saved.lease_lock is None
        assert repo.get_audit_log(task_id=task.id) == []
        token = repo.try_claim_execution(task.id)
        assert token
        direct = Executor(adapter, repo, logger)._complete(
            repo.get_task(task.id), token, {"ok": True},
        )
        assert not direct.success
        assert direct.blockers == ["audit_configuration_invalid"]
        assert repo.get_task(task.id).status is TaskStatus.RUNNING
    finally:
        if additional is not None:
            additional.close()

def test_workflow_mismatch_blocks_and_rolls_back_without_valueerror(repo):
    task = task_for(repo)
    token = repo.try_claim_execution(task.id)
    assert token
    claimed = repo.get_task(task.id)
    claimed.workflow_id = "wrong-workflow"
    outcome = Executor(SuccessAdapter(), repo, AuditLogger(repo))._complete(
        claimed, token, {"ok": True},
    )
    assert not outcome.success
    assert outcome.blockers == ["audit_persistence_failed"]
    current = repo.get_task(task.id)
    assert current.status is TaskStatus.RUNNING
    assert current.lease_lock is not None
    assert not any(r["event_type"] == "task_completed" for r in repo.get_audit_log(task_id=task.id))
