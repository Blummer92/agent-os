"""Bounded Scheduler -> coding worker bridge for an already-admitted host task.

The host is the sole owner of admission, real provider launch, exact-head
readback and verified worker evidence. This TaskAdapter has no executable
selection, token, shell or repository write interface and is not installed
into the default CLI/registry. In particular, a worker's self-report cannot
establish execution, validation or parent acceptance.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.models import Task, TaskMode, TaskStatus

from .coding_worker_contract import (
    CodingWorkerOperation,
    CodingWorkerRequest,
    CodingWorkerResult,
    CodingWorkerStatus,
)


class GovernedCodingWorkerTaskAdapter(TaskAdapter):
    """One host-bound request, dispatched through the existing Scheduler claim.

    The protected host must supply an already-admitted request, actual worker
    invocation port and independent verification port. It cannot delegate
    authority to task payload or to the result object returned by the worker.
    """

    simulation_only = False
    # The executor and SQLite repository durably reserve recovery before invoke.
    prearm_external_reconciliation = True
    requires_claim_bound_dispatch = True

    def __init__(
        self,
        *,
        request: CodingWorkerRequest,
        workflow_id: str,
        expected_owner: str,
        invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
        verify: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
        delivery_binding: Mapping[str, str] | None = None,
    ) -> None:
        if type(request) is not CodingWorkerRequest:
            raise TypeError("request must be exact CodingWorkerRequest")
        if type(workflow_id) is not str or not workflow_id.strip():
            raise ValueError("trusted workflow identity is required")
        if type(expected_owner) is not str or not expected_owner.strip():
            raise ValueError("trusted task owner is required")
        if not callable(invoke) or not callable(verify):
            raise TypeError("governed worker invocation and verification ports are required")
        if request.operation not in (
            CodingWorkerOperation.IMPLEMENT,
            CodingWorkerOperation.REPAIR,
            CodingWorkerOperation.REFACTOR,
            CodingWorkerOperation.GENERATE_REGRESSION_TEST,
        ):
            raise ValueError("worker operation must be an implementation-stage capability")
        self._request = request
        self._workflow_id = workflow_id
        self._expected_owner = expected_owner
        self._invoke = invoke
        self._verify = verify
        # Text-free identity of guidance verified into the launch; recorded in the existing task output only.
        if delivery_binding is not None and (
                not isinstance(delivery_binding, Mapping)
                or set(delivery_binding) != {"classification", "guidance_identity_sha256", "launch_context_sha256"}
                or not all(type(v) is str and v for v in delivery_binding.values())):
            raise ValueError("delivery binding is invalid")
        self._delivery_binding = dict(delivery_binding) if delivery_binding is not None else None

    @staticmethod
    def _within(path: str, root: str) -> bool:
        return path == root or path.startswith(root + "/")

    def _binding_matches(self, task: Task, *, uncertain: bool = False) -> bool:
        request = self._request
        return (
            type(task) is Task
            and task.id == request.task_id
            and task.workflow_id == self._workflow_id
            and task.owner == self._expected_owner
            and task.idempotency_key == request.request_id
            and task.status is TaskStatus.RUNNING
            and task.lease_lock is not None
            and task.mode is TaskMode.PRODUCTION
            and task.production_ready is True
            and task.action == "coding-worker:" + request.operation.value
            and type(task.payload) is dict
            and task.payload.get("coding_worker_request_id") == request.request_id
            and set(task.payload) in (
                (
                    {"coding_worker_request_id", "external_execution_state"},
                    {"coding_worker_request_id", "external_execution_state", "guidance_delivery"},
                ) if uncertain else ({"coding_worker_request_id"},)
            )
            and (
                not uncertain
                or task.payload.get("external_execution_state") in ("unconfirmed", "dispatch_reserved")
            )
        )

    @staticmethod
    def _result_matches_request(request: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        """One exact-head identity rule shared by dispatch and read-only recovery."""
        return (
            result.request_id == request.request_id
            and result.task_id == request.task_id
            and result.repository == request.repository
            and result.base_sha == request.base_sha
            and result.workspace_identity == request.workspace_identity
        )

    @classmethod
    def _scope_matches(cls, request: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        """Both result paths enforce exactly the same allow/deny path relation."""
        return all(
            any(cls._within(path, root) for root in request.allowed_paths)
            and not any(
                cls._within(path, root) or cls._within(root, path)
                for root in request.forbidden_paths
            )
            for path in result.files_changed + result.files_inspected
        )

    @staticmethod
    def _result_is_success(request: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        """A success claim must match the change it reports.

        ``completed`` changed at least one file; ``no-change-needed`` changed
        none and is never a repair outcome, because the failed head is red
        exactly as it stands. Both settlement paths enforce this one rule.
        """
        if result.status is CodingWorkerStatus.COMPLETED:
            return bool(result.files_changed)
        if result.status is CodingWorkerStatus.NO_CHANGE_NEEDED:
            return not result.files_changed and request.operation is not CodingWorkerOperation.REPAIR
        return False

    @staticmethod
    def _stage_output(request: CodingWorkerRequest, result: CodingWorkerResult) -> dict:
        """A verified coding stage never implies validation or parent acceptance."""
        return {
            "coding_worker_request_id": request.request_id,
            "coding_worker_result_id": result.result_id,
            "coding_worker_status": result.status.value,
            # Verified result identity, persisted so a later stage can attribute
            # the published PR commit to this exact output (never authority).
            "coding_worker_base_sha": result.base_sha,
            "coding_worker_files_changed": sorted(result.files_changed),
            "coding_worker_result_sha": result.result_sha_or_none,
            "validation_verified": False,
            "independent_qa_verified": False,
            "parent_acceptance_verified": False,
            "external_write_authorized": False,
        }

    def _staged(self, request: CodingWorkerRequest, result: CodingWorkerResult) -> dict:
        output = self._stage_output(request, result)
        if self._delivery_binding is not None:
            output["guidance_delivery"] = dict(self._delivery_binding)
        return output

    def execute(self, task: Task) -> dict:
        """Direct/replayed TaskAdapter invocation is not dispatch authority."""
        return {
            "status": "blocked", "message": "Claim-bound dispatch required",
            "blocked_reason": "coding-worker-direct-dispatch-forbidden",
        }

    def execute_claimed(self, task: Task, *, repository, claim_token: str) -> dict:
        """Run only after consuming the original durable single-use claim."""
        from workflow_scheduler.repository import SQLiteRepository

        if (type(repository) is not SQLiteRepository
                or type(claim_token) is not str or not claim_token
                or not self._binding_matches(task, uncertain=True)
                or task.payload.get("external_execution_state") != "unconfirmed"):
            return self.execute(task)
        try:
            reserved = repository.reserve_coding_worker_launch(
                task.id, self._request.request_id, claim_token,
            )
        except Exception:
            # An uncertain commit acknowledgment must never permit relaunch.
            raise ExternalExecutionOutcomeUncertain("coding-worker-reservation-unconfirmed") from None
        if reserved is not True:
            raise ExternalExecutionOutcomeUncertain("coding-worker-launch-already-reserved")
        task.payload["external_execution_state"] = "dispatch_reserved"
        return self._execute_worker_stage(task)

    def _execute_worker_stage(self, task: Task) -> dict:
        """Classify a claim-authorized stage; pure unit-test seam."""
        if not (self._binding_matches(task) or self._binding_matches(task, uncertain=True)):
            return {
                "status": "blocked", "message": "Worker task binding not admitted",
                "blocked_reason": "coding-worker-task-binding-invalid",
            }
        request = self._request
        # A raised exception from an external worker may conceal a live process
        # or partial file effects. Never turn that ambiguity into a settled
        # failure. The Scheduler owns the durable claim pending reconciliation.
        try:
            result = self._invoke(request)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            raise ExternalExecutionOutcomeUncertain("coding-worker-invocation-unconfirmed") from None
        if type(result) is not CodingWorkerResult:
            raise ExternalExecutionOutcomeUncertain("coding-worker-result-unconfirmed")
        if not self._result_matches_request(request, result):
            raise ExternalExecutionOutcomeUncertain("coding-worker-result-misbinding")

        try:
            independently_verified = self._verify(request, result)
        except Exception:
            raise ExternalExecutionOutcomeUncertain("coding-worker-readback-unavailable") from None
        if independently_verified is not True:
            raise ExternalExecutionOutcomeUncertain("coding-worker-readback-unconfirmed")

        if not self._scope_matches(request, result) or result.status is CodingWorkerStatus.SCOPE_VIOLATION:
            return {"status": "failure", "message": "coding-worker-scope-violation"}

        if result.status in (CodingWorkerStatus.COMPLETED, CodingWorkerStatus.NO_CHANGE_NEEDED):
            if not self._result_is_success(request, result):
                # A completed stage with no changed file, a no-change claim
                # that changed files, and a repair that changed nothing are
                # failures, not successes: settled as success they strand the
                # assignment unpublished with no route to confirm a retry.
                return {"status": "failure", "message": "coding-worker-empty-result"}
            return {
                "status": "success", "message": "Coding worker stage independently verified",
                "output": self._staged(request, result),
            }
        if result.status in (CodingWorkerStatus.BLOCKED, CodingWorkerStatus.NEEDS_DECISION):
            return {
                "status": "blocked", "message": "Coding worker requires a governed decision",
                "blocked_reason": result.blocked_reason_or_none or "coding-worker-blocked",
            }
        if result.status is CodingWorkerStatus.NEEDS_REPAIR:
            return {"status": "failure", "message": "coding-worker-repair-required"}
        return {"status": "failure", "message": "coding-worker-execution-failure"}

    def reconcile(
        self,
        repository,
        *,
        claim_token: str,
        read_result: Callable[[CodingWorkerRequest], CodingWorkerResult],
    ) -> bool:
        """Settle one durable unconfirmed attempt from independent readback.

        Read-only against the external worker: does NOT call invoke(), retry,
        launch a provider, or infer acceptance. The repository alone performs
        conditional settlement on the original held execution claim.
        """
        from workflow_scheduler.repository import SQLiteRepository

        if type(repository) is not SQLiteRepository or not callable(read_result):
            raise TypeError("governed persistent repository and result reader required")
        if type(claim_token) is not str or not claim_token:
            raise ValueError("original execution claim token required")
        request = self._request
        task = repository.get_task(request.task_id)
        if (
            not self._binding_matches(task, uncertain=True)
            or not repository.has_unconfirmed_execution_claim(
                request.task_id, request.request_id, claim_token,
            )
        ):
            return False
        try:
            result = read_result(request)
        except Exception:
            raise ExternalExecutionOutcomeUncertain("coding-worker-reconciliation-read-unavailable") from None
        if type(result) is not CodingWorkerResult or not self._result_matches_request(request, result):
            raise ExternalExecutionOutcomeUncertain("coding-worker-reconciliation-misbinding")
        try:
            verified = self._verify(request, result)
        except Exception:
            raise ExternalExecutionOutcomeUncertain("coding-worker-reconciliation-verification-unavailable") from None
        if verified is not True:
            raise ExternalExecutionOutcomeUncertain("coding-worker-reconciliation-unverified")
        # Recover the ORIGINAL persisted, text-free launch identity; never
        # invent it from a newly constructed adapter after a host restart.
        persisted_delivery = task.payload.get("guidance_delivery")
        if persisted_delivery is not None:
            if (self._delivery_binding is not None
                    and self._delivery_binding != persisted_delivery):
                raise ExternalExecutionOutcomeUncertain("coding-worker-guidance-binding-changed")
            if (type(persisted_delivery) is not dict
                    or set(persisted_delivery) != {
                        "classification", "guidance_identity_sha256", "launch_context_sha256",
                    }):
                raise ExternalExecutionOutcomeUncertain("coding-worker-guidance-binding-unconfirmed")
        elif self._delivery_binding is not None:
            raise ExternalExecutionOutcomeUncertain("coding-worker-guidance-binding-missing")
        if not self._scope_matches(request, result):
            # A verified scope violation is a failed stage, not a pass.
            success = False
        elif result.status in (CodingWorkerStatus.COMPLETED, CodingWorkerStatus.NO_CHANGE_NEEDED):
            success = self._result_is_success(request, result)
        elif result.status in (CodingWorkerStatus.EXECUTION_FAILURE, CodingWorkerStatus.SCOPE_VIOLATION,
                               CodingWorkerStatus.NEEDS_REPAIR):
            success = False
        else:
            # An independently verified "blocked"/"needs decision" result
            # is not automatic permission to release or retry the claim.
            return False
        output = self._staged(request, result) if success else None
        if success and persisted_delivery is not None:
            output["guidance_delivery"] = dict(persisted_delivery)
        return repository.settle_unconfirmed_execution(
            request.task_id, request.request_id, claim_token=claim_token,
            success=success, output=output,
        )
