"""Regression tests from Muse's exact-head F04/F07 adversarial evidence."""
import sqlite3
import pytest
from workflow_scheduler.models import Task, TaskMode, TaskStatus, WorkflowPlan, WorkflowMode, WorkflowStatus
from workflow_scheduler.repository import SQLiteRepository
from workflow_scheduler.audit import AuditLogger, AuditEvent
from workflow_scheduler.execution import Executor
from workflow_scheduler.adapters.base_adapter import TaskAdapter

BIND = {
    "classification": "launch-bound-provider-receipt-unverified",
    "guidance_identity_sha256": "a"*64,
    "launch_context_sha256": "b"*64,
}

class FailAdapter(TaskAdapter):
    def __init__(self):
        self.calls=0
    def execute(self, task):
        self.calls+=1
        return {"success":False,"error":"simulated"}

@pytest.fixture
def repo(tmp_path):
    store=SQLiteRepository(str(tmp_path/"muse4435.sqlite"))
    yield store
    store.close()

def reserved(repo):
    repo.create_workflow(WorkflowPlan(
        workflow_id="flow",title="t",created_by="owner",
        mode=WorkflowMode.PRODUCTION,status=WorkflowStatus.RUNNING,tasks=["task"],
    ))
    task=Task(id="task",workflow_id="flow",type="test",owner="owner",
              action="coding-worker:fix",idempotency_key="req",
              mode=TaskMode.PRODUCTION,production_ready=True,
              payload={"coding_worker_request_id":"req"})
    repo.create_task(task)
    tok=repo.try_claim_execution(task.id,prearm_external_reconciliation=True)
    assert tok and repo.reserve_coding_worker_launch(task.id,"req",tok)
    return task,tok

def test_guidance_requires_existing_workflow(repo):
    task,tok=reserved(repo)
    with sqlite3.connect(repo.db_path) as con:
        con.execute("DELETE FROM workflows WHERE workflow_id=?",("flow",))
    before=repo.get_task(task.id)
    assert repo.record_coding_worker_guidance_launch(task.id,"req",tok,BIND) is False
    after=repo.get_task(task.id)
    assert after.status is TaskStatus.RUNNING
    assert after.payload==before.payload
    assert after.lease_lock is not None

def test_valid_guidance_remains_allowed(repo):
    task,tok=reserved(repo)
    assert repo.record_coding_worker_guidance_launch(task.id,"req",tok,BIND) is True
    assert repo.get_task(task.id).payload["guidance_delivery"]==BIND

@pytest.mark.parametrize("state",["paused","cancelled","failed","governance_blocked","completed"])
def test_stopped_workflow_refuses_guidance(repo,state):
    task,tok=reserved(repo)
    with sqlite3.connect(repo.db_path) as con:
        con.execute("UPDATE workflows SET status=? WHERE workflow_id=?",(state,"flow"))
    assert repo.record_coding_worker_guidance_launch(task.id,"req",tok,BIND) is False

def test_duplicate_atomic_events_refused_before_settlement(repo):
    task=Task(id="audit",workflow_id="flow",type="test",owner="owner",
              action="read:test",idempotency_key="audit")
    repo.create_task(task)
    tok=repo.try_claim_execution(task.id)
    claimed=repo.get_task(task.id)
    claimed.mark_failed(error="expected",is_transient=False)
    event=AuditEvent(timestamp="2026-12-18T00:00:00Z",event_type="task_failed",
                     task_id=task.id,workflow_id="flow",
                     status_before="running",status_after="failed",details={})
    with pytest.raises(ValueError,match="Duplicate or invalid transition audit"):
        repo.update_claimed_task(claimed,tok,audit_events=(event,event))
    assert repo.get_task(task.id).status is TaskStatus.RUNNING
    assert repo.get_task(task.id).lease_lock is not None
    assert not any(r["event_type"]=="task_failed" for r in repo.get_audit_log(task_id=task.id))

def test_subclass_repository_is_rejected_before_provider(repo):
    class SubRepo(SQLiteRepository): pass
    sub=SubRepo(repo.db_path)
    try:
        adapter=FailAdapter()
        with pytest.raises(ValueError,match="Unqualified SQLiteRepository subclass"):
            Executor(adapter,sub,AuditLogger(sub))
        assert adapter.calls==0
    finally:
        sub.close()

def test_canonical_constructor_still_accepts_exact_types(repo):
    assert Executor(FailAdapter(),repo,AuditLogger(repo)).repository is repo
