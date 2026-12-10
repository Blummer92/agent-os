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
    read_result: Callable[[CodingWorkerRequest], CodingWorkerResult] | None = None,
) -> Any:
    """Execute ONE pre-existing approved Scheduler task under its durable claim.

    The provider has no GitHub write credentials. Remote publication requires
    a separate independently authorized publisher and is not performed here.
    """
    if not receipt_is_admitted(receipt, event):
        raise CodingDispatchBlocked("ckr6-scheduler-prewrite-refused")
    require_protected_scheduler_store(repository)

    def require_current() -> None:
        # Re-read the owner selector, exact PR head, scope and CKR6 proof.
        # Equality is against the original admitted receipt, not a new grant.
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            raise CodingDispatchBlocked("ckr6-scheduler-admission-revoked")

    def guarded_invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        # The Executor has already reserved the one-use launch. A refusal
        # after a provider call leaves its durable claim for reconciliation.
        require_current()
        result = provider_invoke(bound)
        require_current()
        return result

    def guarded_verify(bound: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        # Verification may outlive the original head/grant. Never accept an
        # independently read result without another currentness check.
        require_current()
        verified = verify_result(bound, result)
        require_current()
        return verified

    adapter = require_claim_bound_worker(
        receipt, event,
        scheduler_claim=scheduler_claim,
        worker_request=worker_request,
        provider_invoke=guarded_invoke,
        verify_result=guarded_verify,
    )
    # Refuse stale admission before a claim is taken. Recovery is intentionally
    # read-only against the external provider and consumes the SAME held token.
    if prewrite_decision(event, transport=transport, reader=reader) != receipt:
        raise CodingDispatchBlocked("ckr6-scheduler-admission-stale")
    from workflow_scheduler.models import TaskStatus

    persisted = repository.get_task(worker_request.task_id)
    if persisted is not None and persisted.status is TaskStatus.RUNNING:
        _require_bound_task(repository, scheduler_claim, worker_request, recovery=True)
        token = repository.read_unconfirmed_coding_worker_claim(
            worker_request.task_id, worker_request.request_id,
            workflow_id=scheduler_claim["workflow_id"],
            owner=scheduler_claim["owner"],
            operation=worker_request.operation.value,
        )
        if token is None:
            raise CodingDispatchBlocked("ckr6-scheduler-recovery-claim-unavailable")
        if read_result is None or not callable(read_result):
            raise CodingDispatchBlocked("ckr6-scheduler-reconciliation-required")
        require_current()
        return adapter.reconcile(
            repository, claim_token=token, read_result=read_result,
        )
    return _execute_bound_task(repository, scheduler_claim, worker_request, adapter)


def run_verified_head_coding_stage(
    *, service: Any, pr_number: int, head_sha: str,
    scheduler_claim: object, worker_request: object, repository: Any,
    provider_invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
    verify_result: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_result: Callable[[CodingWorkerRequest], CodingWorkerResult] | None = None,
) -> Any:
    """Use the original approved Scheduler claim after protected direct CKR6.

    This host-only route consumes no GitHub comment or user-authored receipt.
    The existing Ckr6AutonomyService independently verifies signed producer
    evidence, trusted-run origin, the current head, and the live owner grant.
    It cannot create a Scheduler task or approve an unapproved one.
    Failed-repair operations retain their separate exact-attempt preflight.
    """
    from .ckr6_production.autonomous_aggregate import AggregateReceipt
    from .ckr6_production.autonomous_service import Ckr6AutonomyService
    from .ckr6_production.task_approval import ScopedTaskApproval, task_approval_identity
    from .coding_worker_contract import CodingWorkerOperation
    from .scheduler_coding_worker_adapter import GovernedCodingWorkerTaskAdapter

    if (type(service) is not Ckr6AutonomyService
            or not callable(provider_invoke) or not callable(verify_result)
            or type(worker_request) is not CodingWorkerRequest
            or worker_request.operation is CodingWorkerOperation.REPAIR
            or type(scheduler_claim) is not dict
            or set(scheduler_claim) != {
                "workflow_id", "task_id", "owner", "request_id", "repository",
                "pr_number", "head_sha", "issue_number", "assignment_id",
            }):
        raise CodingDispatchBlocked("ckr6-autonomous-worker-unbound")

    # Snapshot the exact claim before any protected read. Scheduler and the
    # Executor still own every durable approval and single-use reservation.
    scheduler_claim = dict(scheduler_claim)
    if (any(type(scheduler_claim[k]) is not str or not scheduler_claim[k].strip()
            for k in ("workflow_id", "task_id", "owner", "request_id", "repository",
                      "head_sha", "assignment_id"))
            or any(type(scheduler_claim[k]) is not int or scheduler_claim[k] < 1
                   for k in ("pr_number", "issue_number"))):
        raise CodingDispatchBlocked("ckr6-autonomous-worker-unbound")

    def require_current() -> tuple[object, object]:
        try:
            proof, approval = service.verify_coding_head(pr_number, head_sha)
        except Exception:
            raise CodingDispatchBlocked("ckr6-autonomous-head-unverified") from None
        if (type(proof) is not AggregateReceipt
                or type(approval) is not ScopedTaskApproval
                or proof.repository != approval.repository
                or proof.pr_number != approval.pr_number
                or proof.head_sha != head_sha
                or proof.issue_number != approval.issue_number
                or proof.task_approval_id != task_approval_identity(approval)
                or proof.status not in {"sufficient", "not-needed"}
                or approval.task_id != scheduler_claim["assignment_id"]
                or scheduler_claim["repository"] != proof.repository
                or scheduler_claim["pr_number"] != pr_number
                or scheduler_claim["head_sha"] != head_sha
                or scheduler_claim["issue_number"] != proof.issue_number
                or scheduler_claim["task_id"] != worker_request.task_id
                or scheduler_claim["request_id"] != worker_request.request_id
                or not set(worker_request.allowed_paths) <= set(approval.allowed_paths)
                or worker_request.repository != proof.repository
                or worker_request.base_sha != approval.base_sha
                or worker_request.issue_or_handoff_identity not in {
                    str(proof.issue_number), f"issue:{proof.issue_number}",
                }):
            raise CodingDispatchBlocked("ckr6-autonomous-worker-binding-mismatch")
        return proof, approval

    require_protected_scheduler_store(repository)
    preclaim = require_current()

    def require_same_binding() -> None:
        if require_current() != preclaim:
            raise CodingDispatchBlocked("ckr6-autonomous-worker-binding-mismatch")

    def guarded_invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        # Both sides of the potentially long provider call must remain bound.
        # A post-call refusal leaves the original durable claim unconfirmed.
        require_same_binding()
        result = provider_invoke(bound)
        require_same_binding()
        return result

    def guarded_verify(bound: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        # This also protects the period spent independently reading evidence.
        require_same_binding()
        independently_verified = verify_result(bound, result)
        require_same_binding()
        return independently_verified

    adapter = GovernedCodingWorkerTaskAdapter(
        request=worker_request,
        workflow_id=scheduler_claim["workflow_id"],
        expected_owner=scheduler_claim["owner"],
        invoke=guarded_invoke,
        verify=guarded_verify,
    )
    from workflow_scheduler.models import TaskStatus

    persisted = repository.get_task(worker_request.task_id)
    if persisted is not None and persisted.status is TaskStatus.RUNNING:
        # Never call Executor.execute on an already claimed stage: it would
        # reject RUNNING and strand the one-use claim after a host restart.
        _require_bound_task(repository, scheduler_claim, worker_request, recovery=True)
        token = repository.read_unconfirmed_coding_worker_claim(
            worker_request.task_id, worker_request.request_id,
            workflow_id=scheduler_claim["workflow_id"],
            owner=scheduler_claim["owner"],
            operation=worker_request.operation.value,
        )
        if token is None:
            raise CodingDispatchBlocked("ckr6-scheduler-recovery-claim-unavailable")
        if read_result is None or not callable(read_result):
            raise CodingDispatchBlocked("ckr6-scheduler-reconciliation-required")
        require_same_binding()
        # Read-only against the provider; adapter/repository enforce CAS on
        # the original held token before settling any independently proven result.
        return adapter.reconcile(
            repository, claim_token=token, read_result=read_result,
        )
    return _execute_bound_task(repository, scheduler_claim, worker_request, adapter)



def scheduler_claim_guard(
    *, repository: Any, scheduler_claim: dict,
    worker_request: CodingWorkerRequest,
) -> Callable[[Any], bool]:
    """Build the protected callback guard for a pre-existing Scheduler child.

    This factory captures host-owned claim metadata, never PR/event payload.
    Missing, revoked, blocked or consumed Scheduler stages cannot wake coding.
    It authorizes no dispatch: the execution seam repeats its own checks.
    """
    if (type(scheduler_claim) is not dict
            or set(scheduler_claim) != {
                "workflow_id", "task_id", "owner", "request_id", "repository",
                "pr_number", "head_sha", "issue_number", "assignment_id",
            }
            or type(worker_request) is not CodingWorkerRequest):
        raise CodingDispatchBlocked("ckr6-scheduler-claim-guard-invalid")
    captured = dict(scheduler_claim)

    def ready(proof: Any) -> bool:
        from .ckr6_production.autonomous_aggregate import AggregateReceipt
        from workflow_scheduler.models import TaskStatus

        try:
            if (type(proof) is not AggregateReceipt
                    or proof.status not in {"sufficient", "not-needed"}
                    or proof.repository != captured["repository"]
                    or proof.pr_number != captured["pr_number"]
                    or proof.head_sha != captured["head_sha"]
                    or proof.issue_number != captured["issue_number"]
                    or worker_request.repository != proof.repository
                    or worker_request.task_id != captured["task_id"]
                    or worker_request.request_id != captured["request_id"]):
                return False
            require_protected_scheduler_store(repository)
            task = repository.get_task(worker_request.task_id)
            recovery = task is not None and task.status is TaskStatus.RUNNING
            _require_bound_task(
                repository, captured, worker_request, recovery=recovery,
            )
            if recovery and repository.read_unconfirmed_coding_worker_claim(
                worker_request.task_id, worker_request.request_id,
                workflow_id=captured["workflow_id"],
                owner=captured["owner"],
                operation=worker_request.operation.value,
            ) is None:
                return False
            return True
        except Exception:
            return False

    return ready


def _require_bound_task(repository: Any, scheduler_claim: dict,
                        worker_request: CodingWorkerRequest, *,
                        recovery: bool = False) -> Any:
    """Recheck one existing Scheduler child, workflow and original approval."""
    from workflow_scheduler.models import (
        ApprovalDecision, TaskMode, TaskStatus, WorkflowMode, WorkflowStatus,
    )

    task = repository.get_task(worker_request.task_id)
    expected_payload = {"coding_worker_request_id": worker_request.request_id}
    if recovery:
        valid_status = (
            task is not None and task.status is TaskStatus.RUNNING
            and task.lease_lock is not None
            and type(task.payload) is dict
            and set(task.payload) == {
                "coding_worker_request_id", "external_execution_state",
            }
            and task.payload.get("coding_worker_request_id") == worker_request.request_id
            and task.payload.get("external_execution_state") in (
                "unconfirmed", "dispatch_reserved",
            )
        )
    else:
        valid_status = (
            task is not None and task.status is TaskStatus.DRAFT
            and task.lease_lock is None and task.payload == expected_payload
        )
    if (not valid_status
            or task.id != worker_request.task_id
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != worker_request.request_id
            or task.action != "coding-worker:" + worker_request.operation.value
            or task.mode is not TaskMode.PRODUCTION
            or task.production_ready is not True):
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
    return task


def _execute_bound_task(repository: Any, scheduler_claim: dict,
                        worker_request: CodingWorkerRequest, adapter: Any) -> Any:
    """The one canonical production task/claim/approval/Executor check."""
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor

    task = _require_bound_task(repository, scheduler_claim, worker_request)
    # Enforce the Executor's original workflow-currentness check at claim time.
    task._require_running_workflow = True
    # Preserve the original Executor -> SQLite claim, atomic launch
    # reservation, crash reconciliation and independent result verification.
    # Do not call execute_claimed(), execute(), or the worker directly.
    return Executor(adapter, repository, AuditLogger(repository)).execute(task)
