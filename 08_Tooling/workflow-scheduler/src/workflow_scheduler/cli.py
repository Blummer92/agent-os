"""Command-line interface for Workflow Scheduler."""

import argparse
import json
import sqlite3
import sys
import uuid
import yaml
from pathlib import Path
from typing import Any, Dict, List, Optional

from workflow_scheduler.adapters import NoopAdapter
from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.audit.audit_logger import AuditHistoryError
from workflow_scheduler.dependencies import DependencyResolver
from workflow_scheduler.execution import Executor, RetryManager
from workflow_scheduler.governance import StopConditionChecker
from workflow_scheduler.models import (
    ApprovalDecision,
    ApprovalRequest,
    Task,
    TaskMode,
    TaskStatus,
    WorkflowPlan,
    WorkflowMode,
    WorkflowStatus,
)
from workflow_scheduler.queue import JobQueue
from workflow_scheduler.repository import SQLiteRepository

_TERMINAL_TASK_STATUSES = (
    TaskStatus.COMPLETED,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
    TaskStatus.GOVERNANCE_BLOCKED,
)

_BATCH_BAD_STATUSES = (TaskStatus.FAILED, TaskStatus.GOVERNANCE_BLOCKED, TaskStatus.CANCELLED)
_BATCH_NOT_ATTEMPTED_STATUSES = (TaskStatus.DRAFT, TaskStatus.PENDING, TaskStatus.APPROVED, TaskStatus.QUEUED, TaskStatus.RUNNING)


def _compute_batch_rollup(member_statuses: List[TaskStatus]) -> str:
    """Compute a batch's rollup status from its current member statuses.

    Rules (checked in order):
      - "failed": any member is FAILED, GOVERNANCE_BLOCKED, or CANCELLED
      - "completed": at least one member exists and every member is COMPLETED
      - "not_started": empty or every member is still un-attempted (DRAFT/PENDING/
        APPROVED/QUEUED/RUNNING) — nothing has happened to this batch yet
      - "partial": anything else (a mix of completed, resumable-blocked,
        and/or not-yet-attempted members, with nothing failed)

    This is a pure, stateless computation over current task statuses — it
    is not read from any persisted "batch status" field. There is no
    stored source of truth for "current" batch status other than the
    member tasks themselves.
    """
    if any(s in _BATCH_BAD_STATUSES for s in member_statuses):
        return "failed"
    if member_statuses and all(s == TaskStatus.COMPLETED for s in member_statuses):
        return "completed"
    if all(s in _BATCH_NOT_ATTEMPTED_STATUSES for s in member_statuses):
        return "not_started"
    return "partial"


class WorkflowSchedulerCLI:
    """Command-line interface for Workflow Scheduler."""

    def __init__(
        self,
        db_path: str = "workflow_scheduler.db",
        max_workers: int = 1,
        *,
        adapter: TaskAdapter | None = None,
    ):
        """Initialize CLI with database backend.

        Args:
            db_path: Path to SQLite database file
            max_workers: Max tasks the executor runs concurrently per
                dependency-ready pass in run_workflow (default 1 = fully
                sequential; only the "run" command's --max-workers flag
                sets this above 1). Must be >= 1.
            adapter: An already-constructed, host-bound TaskAdapter. Only a
                trusted in-process caller may supply this dependency. The
                ordinary command-line entrypoint intentionally keeps NoopAdapter
                and remains unable to execute Production workflows by default.
                Supplying an adapter does not grant admission or accept its
                worker/QA evidence; the Scheduler retains all normal guards.
        """
        if adapter is not None and not isinstance(adapter, TaskAdapter):
            raise TypeError("host-bound adapter must implement TaskAdapter")
        self.repository = SQLiteRepository(db_path)
        self.audit_logger = AuditLogger(repository=self.repository)
        self.adapter = adapter if adapter is not None else NoopAdapter()
        self.executor = Executor(
            adapter=self.adapter,
            repository=self.repository,
            audit_logger=self.audit_logger,
            max_workers=max_workers,
        )
        self.queue = JobQueue()

    @staticmethod
    def _format_response(
        status: str,
        blockers: Optional[list[str]] = None,
        checks_passed: Optional[list[str]] = None,
        checks_failed: Optional[list[str]] = None,
        next_owner: str = "system",
        handoff_artifacts: Optional[list[str]] = None,
        files_changed: Optional[list[str]] = None,
        tests_run: str = "N/A",
        **extra_fields,
    ) -> Dict[str, Any]:
        """Format CLI response using Part A output schema.

        Args:
            status: "pass" | "fail" | "blocked"
            blockers: List of blockers
            checks_passed: Passed checks
            checks_failed: Failed checks
            next_owner: Next responsible party
            handoff_artifacts: Artifacts to pass forward
            files_changed: Changed files
            tests_run: Test summary
            **extra_fields: Additional fields to include

        Returns:
            Dict with schema-compliant response
        """
        response = {
            "status": status,
            "blockers": blockers or [],
            "checks_passed": checks_passed or [],
            "checks_failed": checks_failed or [],
            "next_owner": next_owner,
            "handoff_artifacts": handoff_artifacts or [],
            "files_changed": files_changed or [],
            "tests_run": tests_run,
        }
        response.update(extra_fields)
        return response

    def _invalid_workflow_input(self, error: str) -> Dict[str, Any]:
        return self._format_response(
            status="fail", checks_failed=["invalid_workflow_plan"], next_owner="user", error=error,
        )

    def create_workflow(self, yaml_path: str) -> Dict[str, Any]:
        """Create workflow from YAML file.

        Args:
            yaml_path: Path to workflow YAML file. An omitted workflow ID is generated.

        Returns:
            Dict with workflow creation result
        """
        try:
            with open(yaml_path) as f:
                workflow_data = yaml.safe_load(f)
        except FileNotFoundError:
            return self._format_response(
                status="fail",
                checks_failed=["file_not_found"],
                next_owner="user",
                error=f"File not found: {yaml_path}",
            )
        except yaml.YAMLError:
            return self._format_response(
                status="fail", checks_failed=["yaml_parse"], next_owner="user", error="Invalid YAML",
            )
        except (OSError, UnicodeError):
            return self._invalid_workflow_input("Workflow YAML could not be read")

        if type(workflow_data) is not dict:
            return self._invalid_workflow_input("Workflow YAML must be a mapping")
        tasks_data = workflow_data.get("tasks")
        if type(tasks_data) is not list or not tasks_data:
            return self._invalid_workflow_input("Workflow requires a nonempty list of tasks")
        if any(type(task) is not dict for task in tasks_data):
            return self._invalid_workflow_input("Each workflow task must be a mapping")

        workflow_id = workflow_data.get("workflow_id", f"workflow-{uuid.uuid4().hex[:8]}")
        title = workflow_data.get("title", "Untitled Workflow")
        created_by = workflow_data.get("created_by", "cli")
        mode_str = workflow_data.get("mode", "Draft")

        try:
            mode = WorkflowMode[mode_str.upper()]
        except (AttributeError, KeyError):
            return self._format_response(
                status="fail",
                checks_failed=["invalid_mode"],
                next_owner="user",
                error=f"Invalid mode: {mode_str}",
            )

        # Build all Task objects and the dependency map in memory first.
        # No repository writes happen until batch validation has passed —
        # a workflow must never end up with partially-written tasks, a
        # workflow row, or a batch left behind by a validation failure.
        built_tasks: List[Task] = []
        dependencies: Dict[str, List[str]] = {}
        idempotency_keys: set[str] = set()
        for task_data in tasks_data:
            task_id = task_data.get("id", f"task-{uuid.uuid4().hex[:8]}")
            if type(task_id) is not str or not task_id.strip() or task_id in dependencies:
                return self._invalid_workflow_input("Task IDs must be nonempty and unique")
            parents = task_data.get("depends_on", [])
            payload = task_data.get("payload", {})
            priority = task_data.get("priority", 0)
            mode_text = task_data.get("mode", "Draft")
            if type(parents) is not list or any(type(parent) is not str or not parent.strip() for parent in parents):
                return self._invalid_workflow_input("Task dependencies must be a list of nonempty IDs")
            if type(payload) is not dict or type(priority) is not int or not -(2**63) <= priority < 2**63:
                return self._invalid_workflow_input("Task payload must be a mapping and priority a SQLite integer")
            batch_id = task_data.get("batch_id")
            if batch_id is not None and type(batch_id) is not str:
                return self._invalid_workflow_input("Task batch ID must be text")
            if any(
                type(task_data.get(key, default)) is not str
                for key, default in (("type", "generic"), ("owner", "system"), ("action", ""), ("idempotency_key", task_id))
            ):
                return self._invalid_workflow_input("Task type, owner, action and idempotency key must be text")
            if any(type(task_data.get(key, False)) is not bool for key in ("approval_required", "production_ready")):
                return self._invalid_workflow_input("Task approval and readiness flags must be booleans")
            if type(mode_text) is not str or mode_text.upper() not in TaskMode.__members__:
                return self._invalid_workflow_input("Task mode is invalid")
            try:
                json.dumps(payload, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                return self._invalid_workflow_input("Task payload must be serializable JSON")
            idempotency_key = task_data.get("idempotency_key", task_id)
            if not idempotency_key.strip() or idempotency_key in idempotency_keys:
                return self._invalid_workflow_input("Task idempotency keys must be nonempty and unique per workflow")
            idempotency_keys.add(idempotency_key)
            task = Task(
                id=task_id,
                workflow_id=workflow_id,
                type=task_data.get("type", "generic"),
                owner=task_data.get("owner", "system"),
                action=task_data.get("action", ""),
                idempotency_key=idempotency_key,
                status=TaskStatus.DRAFT,
                mode=TaskMode[mode_text.upper()],
                priority=priority,
                approval_required=task_data.get("approval_required", False),
                depends_on=parents,
                payload=payload,
                production_ready=task_data.get("production_ready", False),
                batch_id=batch_id,
            )
            built_tasks.append(task)
            dependencies[task_id] = task.depends_on

        try:
            workflow = WorkflowPlan(
                workflow_id=workflow_id,
                title=title,
                created_by=created_by,
                mode=mode,
                tasks=[task.id for task in built_tasks],
                dependencies=dependencies,
            )
        except (TypeError, ValueError) as exc:
            return self._format_response(
                status="fail", checks_failed=["invalid_workflow_plan"],
                next_owner="user", error=str(exc),
            )

        batch_error = self._validate_batches(built_tasks, dependencies)
        if batch_error is not None:
            return batch_error

        try:
            created = self.repository.create_workflow_with_tasks(workflow, built_tasks)
        except (ValueError, TypeError):
            return self._invalid_workflow_input("Workflow task set does not match the plan")
        if not created:
            return self._format_response(
                status="blocked", blockers=["workflow_creation_unconfirmed"],
                checks_failed=["workflow_creation_unconfirmed"], workflow_id=workflow_id,
                error="Workflow creation was rolled back; no success audit was recorded",
            )

        return self._format_response(
            status="pass",
            checks_passed=["workflow_created", "tasks_created"],
            next_owner="user",
            workflow_id=workflow_id,
            title=title,
            task_count=len(tasks_data),
        )

    def _validate_batches(self, tasks: List[Task], dependencies: Dict[str, List[str]]) -> Optional[Dict[str, Any]]:
        """Validate that no batch spans a direct or transitive dependency edge.

        A batch is invalid if any two of its members have a dependency
        relationship between them — they could never be simultaneously
        ready, so grouping them is a contradiction. Uses
        DependencyResolver.get_all_dependencies() (transitive) so indirect
        chains are caught, not just direct depends_on edges.

        Args:
            tasks: Task objects built in memory (not yet persisted)
            dependencies: Map of task_id -> depends_on, matching `tasks`

        Returns:
            An error response dict if validation fails, else None.
        """
        batches: Dict[str, List[str]] = {}
        for task in tasks:
            if task.batch_id:
                batches.setdefault(task.batch_id, []).append(task.id)

        if not batches:
            return None

        resolver = DependencyResolver(tasks, dependencies)

        for batch_id, member_ids in batches.items():
            member_set = set(member_ids)
            for task_id in member_ids:
                transitive_deps = resolver.get_all_dependencies(task_id)
                conflict = transitive_deps & (member_set - {task_id})
                if conflict:
                    return self._format_response(
                        status="fail",
                        checks_failed=["batch_spans_dependency"],
                        next_owner="user",
                        error=(
                            f"Batch '{batch_id}' is invalid: task '{task_id}' has a "
                            f"dependency relationship with batch member(s) {sorted(conflict)}"
                        ),
                    )

        return None

    def list_workflows(self) -> Dict[str, Any]:
        """List persisted workflow summaries ordered by workflow ID."""
        return self._format_response(
            status="pass",
            checks_passed=["workflows_listed"],
            next_owner="user",
            workflows=self.repository.list_workflows(),
        )

    def get_workflow_status(self, workflow_id: str) -> Dict[str, Any]:
        """Get workflow status.

        Args:
            workflow_id: Workflow ID

        Returns:
            Dict with workflow status and tasks
        """
        workflow = self.repository.get_workflow(workflow_id)
        if not workflow:
            return self._format_response(
                status="fail",
                checks_failed=["workflow_not_found"],
                next_owner="user",
                error=f"Workflow not found: {workflow_id}",
            )

        tasks = self.repository.list_workflow_tasks(workflow_id)
        task_statuses = {t.id: t.status.value for t in tasks}
        task_retry_info = {
            t.id: {
                "retry_count": t.retry_count,
                "next_retry_at": t.next_retry_at.isoformat() if t.next_retry_at else None,
                "max_retries": t.max_retries,
            }
            for t in tasks
            if t.status == TaskStatus.RETRY_SCHEDULED
        }

        # Batch rollup is always computed live from current member task
        # statuses — there is no persisted "batch status" to read.
        batch_members: Dict[str, List[Task]] = {}
        for t in tasks:
            if t.batch_id:
                batch_members.setdefault(t.batch_id, []).append(t)
        batch_statuses = {
            batch_id: {
                "status": _compute_batch_rollup([m.status for m in members]),
                "task_ids": [m.id for m in members],
            }
            for batch_id, members in batch_members.items()
        }

        mode_value = workflow.mode.value if hasattr(workflow.mode, "value") else workflow.mode

        return self._format_response(
            status="pass",
            checks_passed=["workflow_status_retrieved"],
            next_owner="user",
            workflow_id=workflow_id,
            title=workflow.title,
            workflow_status=workflow.status.value,
            mode=mode_value,
            task_count=len(tasks),
            task_statuses=task_statuses,
            task_retry_info=task_retry_info,
            batch_statuses=batch_statuses,
            created_at=workflow.created_at.isoformat(),
            updated_at=workflow.updated_at.isoformat(),
        )

    def run_workflow(
        self, workflow_id: str, *, _approval_continuation: bool = False,
    ) -> Dict[str, Any]:
        """Execute workflow.

        Args:
            workflow_id: Workflow ID

        Returns:
            Dict with execution result
        """
        workflow = self.repository.get_workflow(workflow_id)
        if not workflow:
            return self._format_response(
                status="fail",
                checks_failed=["workflow_not_found"],
                next_owner="user",
                error=f"Workflow not found: {workflow_id}",
            )

        if workflow.is_terminal():
            return self._format_response(
                status="blocked",
                blockers=["workflow_terminal"],
                checks_failed=["workflow_not_in_runnable_state"],
                next_owner="user",
                error=f"Workflow is in terminal state: {workflow.status.value}",
            )

        if workflow.status == WorkflowStatus.PAUSED:
            return self._format_response(
                status="blocked",
                blockers=["workflow_paused"],
                checks_failed=["workflow_not_in_runnable_state"],
                next_owner="user",
                error="Workflow is paused; resume it with resume-workflow before running.",
            )

        # A Draft/Gate parent can still contain production-marked tasks.
        # Refuse simulation before marking a plan running or claiming work.
        if getattr(self.executor.adapter, "simulation_only", False) is True and (
            workflow.mode is WorkflowMode.PRODUCTION
            or any(
                task.mode is TaskMode.PRODUCTION or task.production_ready
                for task in self.repository.list_workflow_tasks(workflow_id)
            )
        ):
            return self._format_response(
                status="blocked",
                blockers=["production_adapter_required"],
                checks_failed=["workflow_not_in_runnable_state"],
                next_owner="user",
                error="Production workflows or tasks require a real execution adapter.",
            )

        if workflow.status != WorkflowStatus.RUNNING:
            workflow.mark_running()
            if self.repository.update_workflow(workflow):
                self.audit_logger.log_workflow_started(workflow)
            else:
                # A competing start may legitimately win. Reuse its fresh
                # RUNNING snapshot; do not dispatch after pause/cancel won.
                workflow = self.repository.get_workflow(workflow_id)
                if workflow is None or workflow.status != WorkflowStatus.RUNNING:
                    return self._workflow_write_refused(workflow_id)

        tasks = self.repository.list_workflow_tasks(workflow_id)
        tasks_by_id = {t.id: t for t in tasks}
        resolver = DependencyResolver(tasks, workflow.dependencies)

        # Check for cycles
        has_cycle, cycle_path = resolver.has_cycle()
        if has_cycle:
            workflow.mark_failed(reason=f"Circular dependency detected: {' -> '.join(cycle_path)}")
            if not self.repository.update_workflow(workflow):
                return self._workflow_write_refused(workflow_id)
            return self._format_response(
                status="fail",
                checks_failed=["cycle_detected"],
                next_owner="user",
                error=f"Circular dependency detected: {' -> '.join(cycle_path)}",
            )

        # Execute in dependency order. Seed `completed` from tasks already
        # COMPLETED in a prior run so a rerun (e.g. after approval or a
        # retry) does not re-execute work that already finished. Likewise
        # seed `cancelled` and `paused` from tasks already in those statuses
        # so a rerun never force-queues and re-invokes the adapter for a
        # task a human explicitly cancelled or paused.
        completed: set[str] = {t.id for t in tasks if t.status == TaskStatus.COMPLETED}
        cancelled: set[str] = {t.id for t in tasks if t.status == TaskStatus.CANCELLED}
        paused: set[str] = {t.id for t in tasks if t.status == TaskStatus.PAUSED}
        failed: set[str] = set()
        blocked: set[str] = set()
        terminal_adapter_blockers: set[str] = set()
        approval_pending: set[str] = set()
        retry_pending: set[str] = set()
        in_flight_elsewhere: set[str] = set()
        state_conflicts: set[str] = set()

        def reconcile_task(task_id: str) -> None:
            current = self.repository.get_task(task_id)
            if current is None:
                state_conflicts.add(task_id)
                return
            settled = {
                TaskStatus.COMPLETED: completed,
                TaskStatus.CANCELLED: cancelled,
                TaskStatus.PAUSED: paused,
                TaskStatus.FAILED: failed,
                TaskStatus.GOVERNANCE_BLOCKED: blocked,
                TaskStatus.APPROVAL_PENDING: approval_pending,
                TaskStatus.RETRY_SCHEDULED: retry_pending,
            }
            bucket = settled.get(current.status)
            if current.status == TaskStatus.RUNNING or current.lease_lock is not None:
                in_flight_elsewhere.add(task_id)
            elif bucket is not None:
                bucket.add(task_id)
            else:
                state_conflicts.add(task_id)

        def settle_in_flight() -> bool:
            # Another runner may have settled work this runner observed in
            # flight. Re-read it once more before giving up, so concurrent
            # runners cannot all exit "executing elsewhere" and strand the
            # workflow RUNNING after every task has settled.
            settled_any = False
            for task_id in sorted(in_flight_elsewhere):
                current = self.repository.get_task(task_id)
                if current is not None and current.status != TaskStatus.RUNNING and current.lease_lock is None:
                    in_flight_elsewhere.discard(task_id)
                    reconcile_task(task_id)
                    settled_any = True
            return settled_any

        while (
            len(completed) + len(cancelled) + len(paused) + len(failed)
            + len(blocked) + len(approval_pending) + len(retry_pending)
            + len(in_flight_elsewhere)
            + len(state_conflicts)
        ) < len(tasks) or settle_in_flight():
            raw_ready = [
                task_id
                for task_id in resolver.get_ready_tasks(completed)
                if task_id not in cancelled
                and task_id not in paused
                and task_id not in failed
                and task_id not in blocked
                and task_id not in approval_pending
                and task_id not in retry_pending
                and task_id not in in_flight_elsewhere
                and task_id not in state_conflicts
            ]
            if not raw_ready:
                if settle_in_flight():
                    continue
                break

            # Group batch members contiguously (first-seen order preserved
            # for both batch groups and ungrouped tasks); this only
            # affects bookkeeping/rollup order, not dependency ordering --
            # every task in `ready` is, by construction, independent of
            # every other task in `ready` for this pass.
            ready = self._group_ready_by_batch(raw_ready, tasks_by_id)
            touched_batch_ids: set[str] = set()

            # Phase 1 (sequential, cheap): resolve which of this pass's
            # ready tasks are actually dispatchable now, mark them QUEUED,
            # and skip any still inside a retry backoff window. This stays
            # sequential regardless of max_workers -- it's bookkeeping, not
            # task execution, and preserves `ready`'s deterministic order
            # for the classification pass below.
            dispatchable: list[Task] = []
            waiting = (
                self._workflow_approval_waits(workflow)[0] if _approval_continuation else set()
            )
            for task_id in ready:
                task = self.repository.get_task(task_id)
                if not task:
                    state_conflicts.add(task_id)
                    continue

                if task.batch_id:
                    touched_batch_ids.add(task.batch_id)

                if task.status == TaskStatus.RETRY_SCHEDULED and not RetryManager.is_due(task):
                    # Backoff window hasn't elapsed yet — do not re-attempt
                    # this task in this run; it stays resumable.
                    retry_pending.add(task_id)
                    continue

                if task.status not in {
                    TaskStatus.DRAFT, TaskStatus.PENDING, TaskStatus.APPROVED,
                    TaskStatus.QUEUED, TaskStatus.RETRY_SCHEDULED,
                } or task.lease_lock is not None:
                    reconcile_task(task.id)
                    continue
                if _approval_continuation and task.id not in waiting:
                    approval = self.repository.get_approval_request(task.id)
                    if task.status == TaskStatus.APPROVED or (
                        approval is not None and approval.decision == ApprovalDecision.APPROVED
                    ):
                        # Automatic continuation consumes only approval
                        # decisions that belong to this workflow run.
                        state_conflicts.add(task.id)
                        continue

                task._require_running_workflow = True
                if task.status != TaskStatus.QUEUED:
                    task.status = TaskStatus.QUEUED
                    if not self.repository.update_task(task):
                        # Two runners may race to move the same task to
                        # QUEUED. Only reuse that newly persisted snapshot.
                        task = self.repository.get_task(task_id)
                        if task is None or task.status != TaskStatus.QUEUED or task.lease_lock is not None:
                            reconcile_task(task_id)
                            continue
                        task._require_running_workflow = True
                dispatchable.append(task)

            # Phase 2: run every dispatchable task in this pass, one
            # execute() call per task. Sequential when max_workers == 1
            # (identical behavior to before execute_many existed);
            # concurrent, bounded by max_workers, otherwise. Every task in
            # `dispatchable` is independent by construction (see above),
            # so dispatch order/interleaving cannot change the outcome.
            results = self.executor.execute_many(dispatchable)

            # Phase 3 (sequential, cheap): classify each result in
            # `dispatchable`'s deterministic order, same rules as before.
            for task in dispatchable:
                result = results[task.id]

                if result.success:
                    completed.add(task.id)
                elif result.status == "retry_scheduled":
                    retry_pending.add(task.id)
                elif (
                    "external_execution_outcome_uncertain" in result.blockers
                    or {"lease_acquisition", "task_state_conflict"}.intersection(result.checks_failed)
                    # F07: a rolled-back atomic settlement keeps the RUNNING
                    # claim after the adapter ran; it is not a terminal block.
                    or ("audit_persistence_failed" in result.blockers
                        and task.status is TaskStatus.RUNNING)
                ):
                    # An unconfirmed external outcome retains the running claim;
                    # never classify it as a terminal blocked task.
                    reconcile_task(task.id)
                elif result.status == "blocked" and result.blockers in (
                    [StopConditionChecker.APPROVAL_ENGINE_DEFERRED], ["adapter_approval_required"],
                ):
                    approval_pending.add(task.id)
                elif result.status == "blocked":
                    blocked.add(task.id)
                    # A second deferral is a terminal behavior, not a new
                    # request. Keep its safe, fixed reason in the CLI result.
                    if "adapter_approval_repeated" in result.blockers:
                        terminal_adapter_blockers.add("adapter_approval_repeated")
                else:
                    failed.add(task.id)

            if touched_batch_ids:
                current_tasks = self.repository.list_workflow_tasks(workflow_id)
                for batch_id in touched_batch_ids:
                    members = [t for t in current_tasks if t.batch_id == batch_id]
                    rollup = _compute_batch_rollup([m.status for m in members])
                    self.audit_logger.log_batch_result(
                        workflow, batch_id=batch_id, status=rollup, task_ids=[m.id for m in members]
                    )

        if in_flight_elsewhere or state_conflicts:
            current_workflow = self.repository.get_workflow(workflow_id)
            if current_workflow is None or current_workflow.status in {WorkflowStatus.PAUSED, WorkflowStatus.CANCELLED}:
                return self._workflow_write_refused(workflow_id)
            live_tasks = self.repository.list_workflow_tasks(workflow_id)
            if (
                current_workflow is not None
                and current_workflow.status == WorkflowStatus.COMPLETED
                and live_tasks
                and all(t.status == TaskStatus.COMPLETED for t in live_tasks)
            ):
                return self._format_response(
                    status="pass",
                    checks_passed=["workflow_completed_elsewhere"],
                    next_owner="system",
                    workflow_id=workflow_id,
                    completed=len(live_tasks),
                    final_status=current_workflow.status.value,
                )
            # No failure or completion is inferred from a lost claim.
            # The winning runner remains responsible for reconciliation.
            # An unknown worker outcome is different from an ordinary peer
            # still executing. Both retain the claim and forbid redispatch.
            unconfirmed = sorted(
                t.id for t in live_tasks
                if t.id in in_flight_elsewhere
                and t.payload.get("external_execution_state") in ("unconfirmed", "dispatch_reserved")
            )
            reason = (
                "external_execution_outcome_uncertain" if unconfirmed
                else "tasks_executing_elsewhere" if in_flight_elsewhere
                else "task_state_conflict"
            )
            return self._format_response(
                status="blocked",
                blockers=[reason],
                checks_failed=[reason],
                next_owner="system",
                workflow_id=workflow_id,
                in_flight_task_ids=sorted(in_flight_elsewhere),
                unreconciled_task_ids=unconfirmed,
                conflict_task_ids=sorted(state_conflicts),
                final_status=current_workflow.status.value,
            )

        if (approval_pending or retry_pending or paused) and not failed and not blocked and not cancelled:
            # Waiting on an explicit human decision, a retry backoff window,
            # and/or an explicit pause — all resumable states, not terminal
            # failures. Leave the workflow RUNNING so a later `run` can pick
            # back up.
            workflow.metadata["tasks_awaiting_approval"] = sorted(approval_pending)
            workflow.metadata["tasks_awaiting_retry"] = sorted(retry_pending)
            workflow.metadata["tasks_paused"] = sorted(paused)
            if not self.repository.update_workflow(workflow):
                return self._workflow_write_refused(workflow_id)

            blockers = []
            checks_failed = []
            if approval_pending:
                blockers.append("tasks_awaiting_approval")
                checks_failed.append("tasks_awaiting_approval")
            if retry_pending:
                blockers.append("tasks_awaiting_retry")
                checks_failed.append("tasks_awaiting_retry")
            if paused:
                blockers.append("tasks_paused")
                checks_failed.append("tasks_paused")

            return self._format_response(
                status="blocked",
                blockers=blockers,
                checks_passed=["workflow_executed"],
                checks_failed=checks_failed,
                next_owner="user" if (approval_pending or paused) else "system",
                workflow_id=workflow_id,
                completed=len(completed),
                failed=len(failed),
                blocked=len(blocked),
                cancelled=len(cancelled),
                approval_pending=len(approval_pending),
                approval_pending_task_ids=sorted(approval_pending),
                retry_pending=len(retry_pending),
                retry_pending_task_ids=sorted(retry_pending),
                paused=len(paused),
                paused_task_ids=sorted(paused),
                final_status=workflow.status.value,
            )

        if failed or blocked or cancelled:
            reason = f"Tasks failed: {len(failed)}, blocked: {len(blocked)}, cancelled: {len(cancelled)}"
            settle = lambda plan: plan.mark_failed(reason=reason)  # noqa: E731
            status = "fail"
            checks_failed = [
                c
                for c in (
                    "tasks_failed" if failed else None,
                    "tasks_blocked" if blocked else None,
                    "tasks_cancelled" if cancelled else None,
                )
                if c
            ]
        else:
            settle = lambda plan: plan.mark_completed(completed_task_ids=completed)  # noqa: E731
            status = "pass"
            checks_failed = []

        # Retry a verdict only over a fresh RUNNING snapshot of the same
        # plan. Never place a prior verdict on a replaced task/dependency set,
        # nor reverse a concurrent pause/cancel/terminal transition.
        plan_shape = (workflow.mode, workflow.tasks, workflow.dependencies)
        for _attempt in range(3):
            try:
                settle(workflow)
            except ValueError:
                return self._workflow_write_refused(workflow_id)
            if self.repository.update_workflow(workflow):
                break
            current = self.repository.get_workflow(workflow_id)
            if current is None or current.status != WorkflowStatus.RUNNING:
                return self._workflow_write_refused(workflow_id)
            if (current.mode, current.tasks, current.dependencies) != plan_shape:
                return self._workflow_write_refused(workflow_id)
            workflow = current
        else:
            return self._workflow_write_refused(workflow_id)
        if status == "pass":
            self.audit_logger.log_workflow_completed(workflow)
        else:
            self.audit_logger.log_workflow_failed(workflow, reason=reason)

        return self._format_response(
            status=status,
            checks_passed=["workflow_executed"],
            checks_failed=checks_failed,
            blockers=sorted(terminal_adapter_blockers),
            next_owner="user",
            workflow_id=workflow_id,
            completed=len(completed),
            failed=len(failed),
            blocked=len(blocked),
            cancelled=len(cancelled),
            final_status=workflow.status.value,
        )

    def _workflow_write_refused(self, workflow_id: str) -> Dict[str, Any]:
        current = self.repository.get_workflow(workflow_id)
        return self._format_response(
            status="blocked", blockers=["workflow_update_refused"],
            checks_failed=["workflow_update_refused"], next_owner="system",
            workflow_id=workflow_id,
            final_status=current.status.value if current is not None else None,
        )

    def _group_ready_by_batch(self, ready: List[str], tasks_by_id: Dict[str, Task]) -> List[str]:
        """Reorder a ready-task list so batch members dispatch contiguously,
        preserving first-seen order for both batch groups and ungrouped
        tasks. Pure reordering only — every element of `ready` appears
        exactly once in the result; nothing is added, removed, or
        dispatched differently. Ungrouped (batch_id=None) workflows are
        unaffected: this returns `ready` unchanged in that case.

        Args:
            ready: Ready task IDs in their original (priority-ordered) order
            tasks_by_id: Task lookup for batch_id membership

        Returns:
            Reordered list of the same task IDs
        """
        grouped: List[str] = []
        seen_batches: set[str] = set()

        for task_id in ready:
            task = tasks_by_id.get(task_id)
            batch_id = task.batch_id if task else None

            if not batch_id:
                grouped.append(task_id)
                continue

            if batch_id in seen_batches:
                continue  # already appended as part of an earlier group

            seen_batches.add(batch_id)
            grouped.extend(tid for tid in ready if tasks_by_id.get(tid) and tasks_by_id[tid].batch_id == batch_id)

        return grouped

    def _staged(self, log):
        """Capture one audit intent for an atomic repository write (Q-07)."""
        with self.audit_logger.stage_events() as staged:
            log()
        return tuple(staged)

    def _decide_task(self, task_id, approver, decision, reason=None):
        task = self.repository.get_task(task_id)
        if task is None:
            return None, self._format_response(
                status="fail", checks_failed=["task_not_found"],
                next_owner="user", error=f"Task not found: {task_id}",
            )
        if task.status != TaskStatus.APPROVAL_PENDING:
            return None, self._format_response(
                status="blocked",
                blockers=["task_not_awaiting_approval"],
                checks_failed=["task_not_awaiting_approval"],
                next_owner="user",
                error=f"Task is not awaiting approval (status: {task.status.value})",
            )
        # The decision, the task transition and its audit commit in ONE
        # transaction (QA #4437 Q-07): an audit failure leaves it undecided.
        if decision == ApprovalDecision.APPROVED:
            staged = self._staged(lambda: self.audit_logger.log_task_approved(
                task, approved_by=approver))
        else:
            staged = self._staged(lambda: self.audit_logger.log_task_cancelled(
                task, previous_status=TaskStatus.APPROVAL_PENDING.value,
                reason=reason))
        if not self.repository.try_decide_pending_approval(
            task_id, approver, decision, reason, audit_events=staged,
        ):
            return None, self._format_response(
                status="blocked",
                blockers=["approval_already_decided"],
                checks_failed=["approval_already_decided"],
                next_owner="user",
                error="Approval already decided or task state changed",
            )
        self.audit_logger.events.extend(staged)
        return self.repository.get_task(task_id), None

    def approve(self, task_id: str, approver: str) -> Dict[str, Any]:
        task, error = self._decide_task(
            task_id, approver, ApprovalDecision.APPROVED
        )
        if error is not None:
            return error
        result = self._format_response(
            status="pass", checks_passed=["approval_granted"],
            next_owner="system", task_id=task_id,
            decision="approved", approver=approver,
        )

        # Resume only a workflow that was already running and waiting
        # specifically for this task. All existing executor guards remain.
        workflow = self.repository.get_workflow(task.workflow_id)
        if (
            workflow is not None
            and workflow.status == WorkflowStatus.RUNNING
            and task.id in self._workflow_approval_waits(workflow)[0]
            and not task.has_active_lease(
                timeout_seconds=self.executor.lease_timeout_seconds
            )
        ):
            result["continuation"] = self.run_workflow(task.workflow_id, _approval_continuation=True)
        return result

    def reject(self, task_id: str, approver: str, reason: str) -> Dict[str, Any]:
        task, error = self._decide_task(
            task_id, approver, ApprovalDecision.REJECTED, reason
        )
        if error is not None:
            return error
        return self._format_response(
            status="pass", checks_passed=["approval_rejected"],
            next_owner="user", task_id=task_id,
            decision="rejected", approver=approver, reason=reason,
        )

    def _workflow_approval_waits(self, workflow: WorkflowPlan) -> tuple[set[str], set[str]]:
        current, request_bound = self.repository.workflow_approval_waits(workflow.workflow_id)
        # Existing databases may only have the original workflow metadata.
        # Never let that fallback revive a superseded request-bound wait.
        legacy = workflow.metadata.get("tasks_awaiting_approval", ())
        eligible = set(current)
        if isinstance(legacy, (list, tuple)):
            for task_id in legacy:
                if not isinstance(task_id, str) or task_id in request_bound:
                    continue
                task = self.repository.get_task(task_id)
                if task is None or task.workflow_id != workflow.workflow_id:
                    continue
                approval = self.repository.get_approval_request(task_id)
                expected = {
                    TaskStatus.APPROVAL_PENDING: ApprovalDecision.PENDING,
                    TaskStatus.APPROVED: ApprovalDecision.APPROVED,
                    TaskStatus.RUNNING: ApprovalDecision.APPROVED,
                }.get(task.status)
                if approval is not None and approval.decision == expected:
                    eligible.add(task_id)
        return eligible, current

    def recover_pending_continuations(self, workflow_id: str) -> Dict[str, Any]:
        """Resume approved work whose continuation was interrupted (Repair A).

        Durability argument, using only existing persisted state: when a
        workflow first waits on approval, the guarded pending transition
        records the exact request as a workflow wait in the same transaction.
        The normal end-of-pass metadata is not required for recovery.
        When approval is granted, try_decide_pending_approval
        atomically commits the decision and the APPROVED task status in
        one transaction. A crash after that commit but before approve()
        dispatches run_workflow therefore leaves exactly this state:
        workflow RUNNING, task APPROVED, task still in
        the recorded workflow wait, no claim yet. That state — and only that
        state — is recoverable here, without a second human approval,
        by re-running the workflow once through the normal executor
        guards (single-winner claim, dependency order, separate
        downstream approvals, rejection never dispatching).

        Fail-closed limits, deliberately not recovered:
        - a workflow that is not RUNNING (paused, terminal, never
          started) is never dispatched by recovery;
        - only an approved wait or a request-bound first dispatch queued
          before any claim may resume, never a retry or an unindexed approval;
        - a task with an active lease is reported as an unresolved
          claim and is never stolen, even if a timeout has elapsed;
          if its claim later blocks the run, the run's own
          tasks_executing_elsewhere outcome is reported, not hidden;
        - an unresolved prior claim (adapter may or may not have run)
          is never retried by recovery, because a retry could duplicate
          an external side effect whose outcome is uncertain.
        """
        workflow = self.repository.get_workflow(workflow_id)
        if workflow is None:
            return self._format_response(
                status="fail", checks_failed=["workflow_not_found"],
                next_owner="user", error=f"Workflow not found: {workflow_id}",
                workflow_id=workflow_id,
            )
        if workflow.status != WorkflowStatus.RUNNING:
            return self._format_response(
                status="blocked",
                blockers=["workflow_not_running"],
                checks_failed=["workflow_not_running"],
                next_owner="user",
                error=f"Workflow is not running (status: {workflow.status.value}); recovery does not dispatch it",
                workflow_id=workflow_id,
            )
        waiting, current_waiting = self._workflow_approval_waits(workflow)
        recoverable: list[str] = []
        # A crash before the approval wait commits (or a competing unbound
        # request) leaves a real lease but no indexed wait. Report the held
        # claim without granting that request continuation eligibility.
        unresolved_claim = [
            task.id for task in self.repository.list_workflow_tasks(workflow_id)
            if task.id not in waiting
            and task.status is TaskStatus.RUNNING and task.lease_lock is not None
        ]
        still_pending: list[str] = []
        for task_id in waiting:
            task = self.repository.get_task(task_id)
            if task is None or task.workflow_id != workflow_id:
                continue
            if task.status == TaskStatus.RUNNING:
                unresolved_claim.append(task_id)
            elif task.status == TaskStatus.APPROVED or (
                task.status == TaskStatus.QUEUED and task.id in current_waiting
            ):
                if task.lease_lock is not None:
                    unresolved_claim.append(task_id)
                else:
                    recoverable.append(task_id)
            elif task.status == TaskStatus.APPROVAL_PENDING:
                still_pending.append(task_id)
            # COMPLETED / CANCELLED / FAILED / GOVERNANCE_BLOCKED and
            # anything else: already resolved; recovery leaves it alone.
        if unresolved_claim and not recoverable:
            return self._format_response(
                status="blocked",
                blockers=["unresolved_execution_claim"],
                checks_failed=["unresolved_execution_claim"],
                next_owner="system",
                error="Approved work is held by an active execution claim; recovery does not steal it",
                workflow_id=workflow_id,
                recovered_task_ids=[],
                unresolved_claim_task_ids=sorted(unresolved_claim),
                still_pending_task_ids=sorted(still_pending),
            )
        if not recoverable:
            return self._format_response(
                status="pass", checks_passed=["no_pending_continuation"],
                next_owner="system", workflow_id=workflow_id,
                recovered_task_ids=[],
                unresolved_claim_task_ids=sorted(unresolved_claim),
                still_pending_task_ids=sorted(still_pending),
            )
        continuation = self.run_workflow(workflow_id, _approval_continuation=True)
        in_flight = continuation.get("in_flight_task_ids", [])
        # recovered_task_ids = eligible tasks dispatched for recovery;
        # completed_task_ids = the subset actually COMPLETED after the
        # run (read back fresh, not assumed from the dispatch). QA
        # caveat (a) addressed: eligibility is never reported as
        # completion.
        completed = []
        for task_id in recoverable:
            task = self.repository.get_task(task_id)
            if task is not None and task.status == TaskStatus.COMPLETED:
                completed.append(task_id)
        return self._format_response(
            status=continuation.get("status", "blocked"),
            checks_passed=["continuation_recovered"]
            if continuation.get("status") == "pass" else [],
            checks_failed=continuation.get("checks_failed", []),
            blockers=continuation.get("blockers", []),
            next_owner="system", workflow_id=workflow_id,
            recovered_task_ids=sorted(recoverable),
            completed_task_ids=sorted(completed),
            unresolved_claim_task_ids=sorted(set(unresolved_claim) | set(in_flight)),
            still_pending_task_ids=sorted(still_pending),
            continuation=continuation,
        )

    def pause_task(self, task_id: str) -> Dict[str, Any]:
        """Pause a task, remembering its exact prior status for resume.

        Args:
            task_id: Task ID to pause

        Returns:
            Dict with pause result
        """
        task = self.repository.get_task(task_id)
        if not task:
            return self._format_response(
                status="fail",
                checks_failed=["task_not_found"],
                next_owner="user",
                error=f"Task not found: {task_id}",
            )

        if task.status in _TERMINAL_TASK_STATUSES or task.status == TaskStatus.PAUSED:
            return self._format_response(
                status="blocked",
                blockers=["task_not_pausable"],
                checks_failed=["task_not_pausable"],
                next_owner="user",
                error=f"Task cannot be paused from status: {task.status.value}",
            )

        if task.has_active_lease(timeout_seconds=self.executor.lease_timeout_seconds):
            return self._format_response(
                status="blocked",
                blockers=["task_lease_active"],
                checks_failed=["task_lease_active"],
                next_owner="user",
                error="Task has an active execution lease; cannot pause in-flight work. Wait for the lease to expire or complete.",
            )

        previous_status = task.status.value
        task.mark_paused()
        # Persist the pause and stale local lease cleanup under the same claim guard.
        task.release_lease()
        staged = self._staged(lambda: self.audit_logger.log_task_paused(
            task, previous_status=previous_status))
        if not self.repository.update_task(task, audit_events=staged):
            # D1 fix: a guarded write refusal (e.g. an execution claim
            # held by another runner, with an expired lease timestamp)
            # must not be reported — or audited — as a pause.
            return self._format_response(
                status="blocked",
                blockers=["task_update_refused"],
                checks_failed=["task_update_refused"],
                next_owner="system",
                error="Task pause was refused by the guarded update; the task was not paused",
                task_id=task_id,
            )
        self.audit_logger.events.extend(staged)

        return self._format_response(
            status="pass",
            checks_passed=["task_paused"],
            next_owner="user",
            task_id=task_id,
            paused_from_status=previous_status,
        )

    def resume_task(self, task_id: str) -> Dict[str, Any]:
        """Resume a paused task to its exact prior status.

        Args:
            task_id: Task ID to resume

        Returns:
            Dict with resume result
        """
        task = self.repository.get_task(task_id)
        if not task:
            return self._format_response(
                status="fail",
                checks_failed=["task_not_found"],
                next_owner="user",
                error=f"Task not found: {task_id}",
            )

        if task.status != TaskStatus.PAUSED:
            return self._format_response(
                status="blocked",
                blockers=["task_not_paused"],
                checks_failed=["task_not_paused"],
                next_owner="user",
                error=f"Task is not paused (status: {task.status.value})",
            )

        try:
            task.resume()
        except ValueError as e:
            return self._format_response(
                status="blocked",
                blockers=["task_resume_invalid"],
                checks_failed=["task_resume_invalid"],
                next_owner="user",
                error=str(e),
            )

        restored_status = task.status.value
        staged = self._staged(lambda: self.audit_logger.log_task_resumed(
            task, restored_status=restored_status))
        if not self.repository.update_task(task, audit_events=staged):
            return self._format_response(
                status="blocked",
                blockers=["task_update_refused"],
                checks_failed=["task_update_refused"],
                next_owner="system",
                error="Task resume was refused by the guarded update; the task was not resumed",
                task_id=task_id,
            )
        self.audit_logger.events.extend(staged)

        return self._format_response(
            status="pass",
            checks_passed=["task_resumed"],
            next_owner="system",
            task_id=task_id,
            restored_status=restored_status,
        )

    def cancel_task(self, task_id: str, reason: str) -> Dict[str, Any]:
        """Cancel a task.

        Args:
            task_id: Task ID to cancel
            reason: Cancellation reason

        Returns:
            Dict with cancellation result
        """
        task = self.repository.get_task(task_id)
        if not task:
            return self._format_response(
                status="fail",
                checks_failed=["task_not_found"],
                next_owner="user",
                error=f"Task not found: {task_id}",
            )

        if task.status in _TERMINAL_TASK_STATUSES:
            return self._format_response(
                status="blocked",
                blockers=["task_not_cancellable"],
                checks_failed=["task_not_cancellable"],
                next_owner="user",
                error=f"Task cannot be cancelled from terminal status: {task.status.value}",
            )

        if task.has_active_lease(timeout_seconds=self.executor.lease_timeout_seconds):
            return self._format_response(
                status="blocked",
                blockers=["task_lease_active"],
                checks_failed=["task_lease_active"],
                next_owner="user",
                error="Task has an active execution lease; cannot cancel in-flight work. Wait for the lease to expire or complete.",
            )

        previous_status = task.status.value
        task.mark_cancelled(reason=reason)
        staged = self._staged(lambda: self.audit_logger.log_task_cancelled(
            task, previous_status=previous_status, reason=reason))
        if not self.repository.update_task(task, audit_events=staged):
            # D1 fix: see pause_task — a refused write is not a cancel.
            return self._format_response(
                status="blocked",
                blockers=["task_update_refused"],
                checks_failed=["task_update_refused"],
                next_owner="system",
                error="Task cancel was refused by the guarded update; the task was not cancelled",
                task_id=task_id,
            )
        self.audit_logger.events.extend(staged)

        return self._format_response(
            status="pass",
            checks_passed=["task_cancelled"],
            next_owner="user",
            task_id=task_id,
            reason=reason,
        )

    def pause_workflow(self, workflow_id: str) -> Dict[str, Any]:
        """Pause a workflow so `run` refuses to proceed until resumed.

        Allowed from any non-terminal, non-PAUSED status (DRAFT, PENDING,
        or RUNNING) — not just RUNNING. A not-yet-started workflow can be
        paused up front so a later `run` refuses to start it at all;
        `run_workflow` itself calls mark_running() unconditionally as its
        first step regardless of whether it was DRAFT or already RUNNING,
        so there is no meaningful distinction between "pause before it
        started" and "pause while it's running" from run_workflow's
        perspective.

        Args:
            workflow_id: Workflow ID to pause

        Returns:
            Dict with pause result
        """
        workflow = self.repository.get_workflow(workflow_id)
        if not workflow:
            return self._format_response(
                status="fail",
                checks_failed=["workflow_not_found"],
                next_owner="user",
                error=f"Workflow not found: {workflow_id}",
            )

        if workflow.is_terminal():
            return self._format_response(
                status="blocked",
                blockers=["workflow_terminal"],
                checks_failed=["workflow_terminal"],
                next_owner="user",
                error=f"Workflow cannot be paused from terminal status: {workflow.status.value}",
            )

        if workflow.status == WorkflowStatus.PAUSED:
            return self._format_response(
                status="blocked",
                blockers=["workflow_already_paused"],
                checks_failed=["workflow_already_paused"],
                next_owner="user",
                error="Workflow is already paused",
            )

        previous_status = workflow.status.value
        if workflow.status is WorkflowStatus.RUNNING:
            workflow.mark_paused()
        else:
            workflow._pause_before_start()
        if not self.repository.update_workflow(workflow):
            return self._format_response(
                status="blocked",
                blockers=["workflow_update_refused"],
                checks_failed=["workflow_update_refused"],
                next_owner="system",
                error="Workflow pause was refused by the guarded update; the workflow was not paused",
                workflow_id=workflow_id,
            )
        self.audit_logger.log_workflow_paused(workflow, previous_status=previous_status)

        return self._format_response(
            status="pass",
            checks_passed=["workflow_paused"],
            next_owner="user",
            workflow_id=workflow_id,
        )

    def resume_workflow(self, workflow_id: str) -> Dict[str, Any]:
        """Resume a paused workflow back to RUNNING.

        Args:
            workflow_id: Workflow ID to resume

        Returns:
            Dict with resume result
        """
        workflow = self.repository.get_workflow(workflow_id)
        if not workflow:
            return self._format_response(
                status="fail",
                checks_failed=["workflow_not_found"],
                next_owner="user",
                error=f"Workflow not found: {workflow_id}",
            )

        if workflow.status != WorkflowStatus.PAUSED:
            return self._format_response(
                status="blocked",
                blockers=["workflow_not_paused"],
                checks_failed=["workflow_not_paused"],
                next_owner="user",
                error=f"Workflow is not paused (status: {workflow.status.value})",
            )

        workflow.resume()
        if not self.repository.update_workflow(workflow):
            return self._format_response(
                status="blocked",
                blockers=["workflow_update_refused"],
                checks_failed=["workflow_update_refused"],
                next_owner="system",
                error="Workflow resume was refused by the guarded update; the workflow was not resumed",
                workflow_id=workflow_id,
            )
        self.audit_logger.log_workflow_resumed(workflow)

        return self._format_response(
            status="pass",
            checks_passed=["workflow_resumed"],
            next_owner="system",
            workflow_id=workflow_id,
        )

    def cancel_workflow(self, workflow_id: str, reason: str) -> Dict[str, Any]:
        """Cancel a workflow and cascade-cancel every non-terminal task.

        Args:
            workflow_id: Workflow ID to cancel
            reason: Cancellation reason

        Returns:
            Dict with cancellation result
        """
        workflow = self.repository.get_workflow(workflow_id)
        if not workflow:
            return self._format_response(
                status="fail",
                checks_failed=["workflow_not_found"],
                next_owner="user",
                error=f"Workflow not found: {workflow_id}",
            )

        if workflow.is_terminal():
            return self._format_response(
                status="blocked",
                blockers=["workflow_terminal"],
                checks_failed=["workflow_terminal"],
                next_owner="user",
                error=f"Workflow is already in terminal state: {workflow.status.value}",
            )

        previous_status = workflow.status.value
        workflow.mark_cancelled(reason=reason)
        staged = self._staged(lambda: self.audit_logger.log_workflow_cancelled(
            workflow, previous_status=previous_status, reason=reason))
        if not self.repository.update_workflow(workflow, audit_events=staged):
            return self._format_response(
                status="blocked",
                blockers=["workflow_update_refused"],
                checks_failed=["workflow_update_refused"],
                next_owner="system",
                error="Workflow cancel was refused by the guarded update; the workflow was not cancelled",
                workflow_id=workflow_id,
            )
        self.audit_logger.events.extend(staged)

        # Cascade: cancel every non-terminal task, sequentially. Tasks
        # already COMPLETED, FAILED, CANCELLED, or GOVERNANCE_BLOCKED are
        # left untouched. D1 fix: a task whose guarded write is refused
        # (e.g. it holds an execution claim) is NOT logged or listed as
        # cancelled — it is reported separately as refused, and the
        # overall response is blocked, not a pass claiming full cancel.
        cancelled_task_ids = []
        refused_task_ids = []
        for task in self.repository.list_workflow_tasks(workflow_id):
            if task.status in _TERMINAL_TASK_STATUSES:
                continue

            task_previous_status = task.status.value
            cascade_reason = f"{reason} (cascaded from workflow cancellation)"
            task.mark_cancelled(reason=cascade_reason)
            # Each cascaded cancel commits with its own audit (Q-07).
            staged = self._staged(lambda: self.audit_logger.log_task_cancelled(
                task, previous_status=task_previous_status, reason=cascade_reason))
            if not self.repository.update_task(task, audit_events=staged):
                refused_task_ids.append(task.id)
                continue
            self.audit_logger.events.extend(staged)
            cancelled_task_ids.append(task.id)

        if refused_task_ids:
            return self._format_response(
                status="blocked",
                blockers=["tasks_not_cancelled"],
                checks_failed=["tasks_not_cancelled"],
                next_owner="system",
                workflow_id=workflow_id,
                reason=reason,
                cancelled_task_count=len(cancelled_task_ids),
                cancelled_task_ids=cancelled_task_ids,
                refused_task_ids=sorted(refused_task_ids),
                error="Workflow is cancelled, but the refused tasks were not cancelled (guarded write refused, e.g. execution claim held); they must not be treated as stopped",
            )

        return self._format_response(
            status="pass",
            checks_passed=["workflow_cancelled"],
            next_owner="user",
            workflow_id=workflow_id,
            reason=reason,
            cancelled_task_count=len(cancelled_task_ids),
            cancelled_task_ids=cancelled_task_ids,
        )

    def show_audit_log(self, workflow_id: Optional[str] = None, task_id: Optional[str] = None) -> Dict[str, Any]:
        """Show audit log.

        Args:
            workflow_id: Filter by workflow ID (optional)
            task_id: Filter by task ID (optional)

        Returns:
            Dict with audit events
        """
        try:
            events = self.audit_logger.get_events(task_id=task_id, workflow_id=workflow_id)
        except (AuditHistoryError, OSError, sqlite3.Error):
            return self._format_response(
                status="fail",
                checks_failed=["audit_log_read_failed"],
                next_owner="user",
                error="Audit history could not be read.",
            )

        return self._format_response(
            status="pass",
            checks_passed=["audit_log_retrieved"],
            next_owner="user",
            event_count=len(events),
            events=[e.to_dict() for e in events],
        )


def _dispatch_cli_command(cli: WorkflowSchedulerCLI, args: argparse.Namespace) -> dict[str, object]:
    """Exact CLI command-to-handler dispatch; no independent authorization.

    Kept separate from argparse and I/O so every command mapping can be
    mutation-tested without mutating unrelated legacy parser setup.
    """
    dispatch = {
        "create": lambda: cli.create_workflow(args.yaml_path),
        "list": lambda: cli.list_workflows(),
        "status": lambda: cli.get_workflow_status(args.workflow_id),
        "run": lambda: cli.run_workflow(args.workflow_id),
        "approve": lambda: cli.approve(args.task_id, args.approver),
        "reject": lambda: cli.reject(args.task_id, args.approver, args.reason),
        "pause-task": lambda: cli.pause_task(args.task_id),
        "resume-task": lambda: cli.resume_task(args.task_id),
        "cancel-task": lambda: cli.cancel_task(args.task_id, args.reason),
        "pause-workflow": lambda: cli.pause_workflow(args.workflow_id),
        "resume-workflow": lambda: cli.resume_workflow(args.workflow_id),
        "recover-continuations": lambda: cli.recover_pending_continuations(args.workflow_id),
        "cancel-workflow": lambda: cli.cancel_workflow(args.workflow_id, args.reason),
        "audit": lambda: cli.show_audit_log(
            workflow_id=getattr(args, "workflow_id", None),
            task_id=getattr(args, "task_id", None),
        ),
    }
    handler = dispatch.get(args.command)
    return handler() if handler is not None else {
        "status": "fail", "error": f"Unknown command: {args.command}",
    }



def main() -> None:
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(description="Workflow Scheduler CLI")
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # create command
    create_parser = subparsers.add_parser("create", help="Create workflow from YAML")
    create_parser.add_argument("yaml_path", help="Path to workflow YAML file")
    create_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # list command
    list_parser = subparsers.add_parser("list", help="List workflows")
    list_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # status command
    status_parser = subparsers.add_parser("status", help="Get workflow status")
    status_parser.add_argument("workflow_id", help="Workflow ID")
    status_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # run command
    run_parser = subparsers.add_parser("run", help="Execute workflow")
    run_parser.add_argument("workflow_id", help="Workflow ID")
    run_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")
    run_parser.add_argument(
        "--max-workers",
        type=int,
        default=1,
        help="Max tasks to run concurrently per dependency-ready pass (default: 1, sequential)",
    )

    # approve command
    approve_parser = subparsers.add_parser("approve", help="Approve a task pending explicit approval")
    approve_parser.add_argument("task_id", help="Task ID")
    approve_parser.add_argument("--approver", required=True, help="Name of the approving human")
    approve_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # reject command
    reject_parser = subparsers.add_parser("reject", help="Reject a task pending explicit approval")
    reject_parser.add_argument("task_id", help="Task ID")
    reject_parser.add_argument("--approver", required=True, help="Name of the rejecting human")
    reject_parser.add_argument("--reason", required=True, help="Reason for rejection")
    reject_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # pause-task command
    pause_task_parser = subparsers.add_parser("pause-task", help="Pause a task")
    pause_task_parser.add_argument("task_id", help="Task ID")
    pause_task_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # resume-task command
    resume_task_parser = subparsers.add_parser("resume-task", help="Resume a paused task")
    resume_task_parser.add_argument("task_id", help="Task ID")
    resume_task_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # cancel-task command
    cancel_task_parser = subparsers.add_parser("cancel-task", help="Cancel a task")
    cancel_task_parser.add_argument("task_id", help="Task ID")
    cancel_task_parser.add_argument("--reason", required=True, help="Reason for cancellation")
    cancel_task_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # pause-workflow command
    pause_workflow_parser = subparsers.add_parser("pause-workflow", help="Pause a running workflow")
    pause_workflow_parser.add_argument("workflow_id", help="Workflow ID")
    pause_workflow_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # resume-workflow command
    resume_workflow_parser = subparsers.add_parser("resume-workflow", help="Resume a paused workflow")
    resume_workflow_parser.add_argument("workflow_id", help="Workflow ID")
    resume_workflow_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # cancel-workflow command
    cancel_workflow_parser = subparsers.add_parser("cancel-workflow", help="Cancel a workflow and cascade-cancel its tasks")
    cancel_workflow_parser.add_argument("workflow_id", help="Workflow ID")
    cancel_workflow_parser.add_argument("--reason", required=True, help="Reason for cancellation")
    cancel_workflow_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # recover-continuations command (Repair A: crash recovery, no new approval)
    recover_parser = subparsers.add_parser(
        "recover-continuations",
        help="Resume approved work whose continuation was interrupted",
    )
    recover_parser.add_argument("workflow_id", help="Workflow ID")
    recover_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    # audit command
    audit_parser = subparsers.add_parser("audit", help="View audit log")
    audit_parser.add_argument("--workflow-id", help="Filter by workflow ID")
    audit_parser.add_argument("--task-id", help="Filter by task ID")
    audit_parser.add_argument("--db", default="workflow_scheduler.db", help="Database path")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    db_path = args.db
    if args.command in {"status", "list", "audit"} and db_path != ":memory:" and not Path(db_path).is_file():
        result = WorkflowSchedulerCLI._format_response(
            status="fail",
            checks_failed=["workflow_not_found" if args.command == "status" else "database_not_found"],
            next_owner="user",
            error=f"Workflow not found: {args.workflow_id}" if args.command == "status" else "Database not found",
        )
        print(json.dumps(result))
        sys.exit(1)

    cli = None
    try:
        cli = WorkflowSchedulerCLI(
            db_path=db_path,
            max_workers=getattr(args, "max_workers", 1),
        )

        result = _dispatch_cli_command(cli, args)

        print(json.dumps(result, indent=2, default=str))
        sys.exit(0 if result.get("status") == "pass" else 1)

    except Exception as e:
        result = WorkflowSchedulerCLI._format_response(
            status="fail", checks_failed=["command_failed"], next_owner="user", error=str(e),
        )
        print(json.dumps(result, indent=2))
        sys.exit(1)
    finally:
        if cli is not None:
            cli.repository.close()


if __name__ == "__main__":
    main()
