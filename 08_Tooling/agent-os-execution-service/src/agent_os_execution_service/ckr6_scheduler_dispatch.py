"""Canonical CKR6 -> existing durable Scheduler Executor dispatch seam.

The checkout cannot authorize a launch: the protected host supplies current
GitHub reads, protected SQLite state, an actual provider and independent
result verifier. No tokens, shell commands, providers or publisher are
created here. A non-admitted task never enters the Scheduler.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, Callable

from .ckr6_actions_prewrite import prewrite_decision
from .ckr6_actions_receipt_guard import (
    receipt_is_admitted, require_claim_bound_worker,
)
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult


class CodingDispatchBlocked(ValueError):
    """A bounded refusal, never a substitute for a coding result."""


def require_protected_scheduler_store(repository: object) -> None:
    """Use an existing private on-disk SQLite store, never a runner default.

    File ownership/mode establishes local separation only. The deployment
    must independently attest that this path is on durable, protected storage
    shared with the recovery controller; a temporary Actions runner fails
    that *deployment* requirement even if this filesystem check succeeds.
    """
    from workflow_scheduler.repository import SQLiteRepository

    if type(repository) is not SQLiteRepository:
        raise CodingDispatchBlocked("ckr6-scheduler-store-invalid")
    raw = repository.db_path
    if type(raw) is not str or not raw.startswith("/"):
        raise CodingDispatchBlocked("ckr6-scheduler-store-not-persistent")
    path = Path(raw)
    try:
        file_info = os.lstat(path)
        parent_info = os.lstat(path.parent)
        if (str(path) != os.path.realpath(path)
                or not stat.S_ISREG(file_info.st_mode)
                or not stat.S_ISDIR(parent_info.st_mode)
                or file_info.st_uid != os.geteuid()
                or parent_info.st_uid != os.geteuid()
                or stat.S_IMODE(file_info.st_mode) & 0o077
                or stat.S_IMODE(parent_info.st_mode) & 0o077):
            raise CodingDispatchBlocked("ckr6-scheduler-store-untrusted")
    except (OSError, RuntimeError):
        raise CodingDispatchBlocked("ckr6-scheduler-store-unavailable") from None


def run_admitted_coding_stage(
    receipt: object,
    event: object,
    *,
    scheduler_claim: object,
    worker_request: object,
    repository: Any,
    transport: Any,
    reader: Any,
    provider_invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
    verify_result: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
) -> Any:
    """Execute ONE pre-existing approved Scheduler task under its durable claim.

    The provider has no GitHub write credentials. Remote publication requires
    a separate independently authorized publisher and is not performed here.
    """
    if not receipt_is_admitted(receipt, event):
        raise CodingDispatchBlocked("ckr6-scheduler-prewrite-refused")
    require_protected_scheduler_store(repository)
    def guarded_invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        # Executor has already reserved the durable launch when this runs.
        # A revoked CKR6 result may strand that claim for reconciliation,
        # but it can never start the provider or authorize a repository write.
        latest = prewrite_decision(event, transport=transport, reader=reader)
        if latest != receipt:
            raise CodingDispatchBlocked("ckr6-scheduler-admission-revoked")
        return provider_invoke(bound)

    def guarded_verify(bound: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        # A model result cannot inherit authorization observed before invocation.
        # Independently verify the result and then require a fresh CKR6 gate.
        if verify_result(bound, result) is not True:
            return False
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            # Executor retains the original unconfirmed claim for reconciliation.
            raise CodingDispatchBlocked("ckr6-scheduler-postwork-admission-revoked")
        return True

    adapter = require_claim_bound_worker(
        receipt, event,
        scheduler_claim=scheduler_claim,
        worker_request=worker_request,
        provider_invoke=guarded_invoke,
        verify_result=guarded_verify,
    )
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import (
        ApprovalDecision, TaskMode, TaskStatus, WorkflowMode, WorkflowStatus,
    )

    task = repository.get_task(worker_request.task_id)
    if (task is None or task.id != worker_request.task_id
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != worker_request.request_id
            or task.action != "coding-worker:" + worker_request.operation.value
            or task.mode is not TaskMode.PRODUCTION
            or task.production_ready is not True
            or task.status is not TaskStatus.DRAFT
            or task.lease_lock is not None
            or task.payload != {"coding_worker_request_id": worker_request.request_id}):
        raise CodingDispatchBlocked("ckr6-scheduler-task-unbound")
    workflow = repository.get_workflow(task.workflow_id)
    if (workflow is None
            or workflow.mode is not WorkflowMode.PRODUCTION
            or workflow.status is not WorkflowStatus.RUNNING
            or workflow.created_by != task.owner
            or task.id not in workflow.tasks):
        raise CodingDispatchBlocked("ckr6-scheduler-workflow-not-running")
    approval = repository.get_approval_request(task.id)
    if approval is None or approval.decision is not ApprovalDecision.APPROVED:
        raise CodingDispatchBlocked("ckr6-scheduler-owner-approval-missing")
    # Enforce the Executor's original workflow-currentness check at claim time.
    task._require_running_workflow = True

    # The receipt is an earlier observation, not a reusable capability.
    fresh = prewrite_decision(event, transport=transport, reader=reader)
    if fresh != receipt:
        raise CodingDispatchBlocked("ckr6-scheduler-admission-stale")

    # Preserve the original Executor -> SQLite claim, atomic launch
    # reservation, crash reconciliation and independent result verification.
    # Do not call execute_claimed(), execute(), or the worker directly.
    return Executor(adapter, repository, AuditLogger(repository)).execute(task)
