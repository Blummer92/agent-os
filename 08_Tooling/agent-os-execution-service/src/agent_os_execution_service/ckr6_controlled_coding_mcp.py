"""Opt-in ChatGPT MCP submission to an already protected CKR6 coding host.

The MCP caller supplies ONLY a task ID. The trusted process must install the
entrypoint, authenticate its caller out of band, read the original authorized
task/PR scope from protected state, and provide a single-use Scheduler-claimed
dispatch callback. No executable text, paths, scopes or credentials come from MCP.

This is not a native ChatGPT tool-selection hook or a production deployment.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Callable

from mcp.server import MCPServer

from .ckr6_production.config import Ckr6Mode
from .ckr6_production.host import (
    TaskNotStarted, TaskSession, TrustedCoderHost, TrustedTaskMetadata,
)
from .ckr6_production.task_approval import (
    ScopedTaskApproval, TaskApprovalBlocked, VerifiedTaskHead, task_approval_identity,
)
from .ckr6_production.protected_state import ProtectedApprovalState
from .ckr6_production.owner_authorization import OwnerAuthorizedIntake
from .ckr6_production.task_approval import _open_record, bind_current_task_head

_TASK_ID = re.compile(r"[A-Za-z0-9_.:\\-]{1,128}")


_SHA = re.compile(r"[0-9a-f]{40}")


class SubmissionBlocked(RuntimeError):
    """Finite refusal; no caller-controlled exception details are returned."""


@dataclass(frozen=True, slots=True)
class ProtectedCodingTask:
    """Bound in the protected host, NEVER decoded from MCP arguments.

    verify_current must authenticate the original grant and independently
    recheck live PR/head, issue criteria and approved exact-file scope.
    run_claimed must be a single-use, durable Scheduler-claim-bound callback
    whose checkout and mutation capabilities stay outside the MCP process.
    """

    approval: ScopedTaskApproval
    metadata: TrustedTaskMetadata
    verify_current: Callable[[], VerifiedTaskHead]
    run_claimed: Callable[[TrustedCoderHost, TaskSession, VerifiedTaskHead], None]


class ControlledCodingEntrypoint:
    def __init__(
        self, *,
        host: TrustedCoderHost,
        authenticate_caller: Callable[[], bool],
        lookup_protected_task: Callable[[str], ProtectedCodingTask | None],
    ) -> None:
        if type(host) is not TrustedCoderHost or not callable(authenticate_caller) or not callable(lookup_protected_task):
            raise SubmissionBlocked("controlled-host-composition-invalid")
        self._host = host
        self._authenticate = authenticate_caller
        self._lookup = lookup_protected_task
        self._lock = threading.Lock()
        self._inflight: set[str] = set()
        self._dispatched: set[str] = set()
        self._require_enforce()

    def _require_enforce(self) -> None:
        service = self._host._service
        if (not service.config.enabled or not service.config.require_verified_task_preflight
                or service.config.ceiling is not Ckr6Mode.ENFORCE
                or service.mode.current() is not Ckr6Mode.ENFORCE):
            raise SubmissionBlocked("controlled-ckr6-not-enforcing")

    @staticmethod
    def _check_task(task_id: str, task: ProtectedCodingTask) -> None:
        if type(task) is not ProtectedCodingTask or type(task.approval) is not ScopedTaskApproval:
            raise SubmissionBlocked("controlled-task-unavailable")
        task.metadata.validate()
        a, m = task.approval, task.metadata
        if (m.task_id != task_id or a.task_id != task_id or a.repository != m.repository
                or (a.issue_number,) != m.linked_issue_numbers
                or not callable(task.verify_current) or not callable(task.run_claimed)):
            raise SubmissionBlocked("controlled-task-binding-invalid")

    @staticmethod
    def _current(task: ProtectedCodingTask) -> VerifiedTaskHead:
        head = task.verify_current()
        a = task.approval
        if (type(head) is not VerifiedTaskHead or head.approval != a
                or head.repository != a.repository or head.issue_number != a.issue_number
                or head.pr_number != a.pr_number
                or head.task_approval_id != task_approval_identity(a)
                or head.base_sha != a.base_sha or head.issue_digest != a.issue_digest
                or type(head.head_sha) is not str or _SHA.fullmatch(head.head_sha) is None
                or head.head_sha == a.base_sha
                or type(head.changed_paths) is not tuple or not head.changed_paths
                or not set(head.changed_paths) <= set(a.allowed_paths)):
            raise SubmissionBlocked("controlled-task-currentness-unverified")
        return head

    def submit(self, task_id: str) -> dict[str, object]:
        """Do not report success as independent validation or engineering completion."""
        blocked = {"state": "blocked", "execution_authorized": False,
                   "merge_authorized": False, "side_effects_verified": False}
        if type(task_id) is not str or _TASK_ID.fullmatch(task_id) is None:
            return {**blocked, "reason": "controlled-task-id-invalid"}
        try:
            self._require_enforce()
            if self._authenticate() is not True:
                raise SubmissionBlocked("controlled-caller-not-authenticated")
            task = self._lookup(task_id)
            self._check_task(task_id, task)
            self._current(task)  # no CKR6 post for an invalid or revoked assignment
            # Reservation is in-process concurrency protection only. The
            # Scheduler's durable claim owns restart-safe at-most-once effects.
            # Failed preflight may re-observe its existing journaled request.
            with self._lock:
                if task_id in self._inflight or task_id in self._dispatched:
                    raise SubmissionBlocked("controlled-task-already-submitted")
                self._inflight.add(task_id)
            dispatch_entered = False
            try:
                def after_preflight(host: TrustedCoderHost, session: TaskSession) -> None:
                    nonlocal dispatch_entered
                    self._require_enforce()
                    head = self._current(task)
                    if session.metadata != task.metadata:
                        raise SubmissionBlocked("controlled-task-binding-changed")
                    # Mark uncertain BEFORE handing control to the Scheduler.
                    with self._lock:
                        self._dispatched.add(task_id)
                    dispatch_entered = True
                    task.run_claimed(host, session, head)

                self._host.run(task.metadata, after_preflight, retry_incomplete=True)
            finally:
                with self._lock:
                    self._inflight.discard(task_id)
                    # Pre-dispatch refusal is retryable; possible worker
                    # effects are never retried without durable reconciliation.
                    if dispatch_entered:
                        self._dispatched.add(task_id)
            return {"state": "claimed-callback-returned", "execution_authorized": False,
                    "merge_authorized": False, "side_effects_verified": False}
        except (SubmissionBlocked, TaskNotStarted, TaskApprovalBlocked, ValueError):
            return {**blocked, "reason": "controlled-admission-refused"}
        except Exception:  # noqa: BLE001
            # An uncertain launch may already have changed the checkout.
            # Never automatically redispatch a task after this outcome.
            return {**blocked, "reason": "controlled-outcome-uncertain"}


_INSTALLED: ControlledCodingEntrypoint | None = None


def install_controlled_coding_entrypoint(entrypoint: ControlledCodingEntrypoint) -> None:
    """Called by a privileged, independently authenticated host before MCP startup."""
    global _INSTALLED
    if type(entrypoint) is not ControlledCodingEntrypoint or _INSTALLED is not None:
        raise SubmissionBlocked("controlled-host-installation-invalid")
    _INSTALLED = entrypoint


def scheduler_claimed_dispatch(
    *, repository: object, audit_logger: object, adapter: object,
    expected_task_id: str,
) -> Callable[[TrustedCoderHost, TaskSession, VerifiedTaskHead], None]:
    """Use the Scheduler's existing durable claim/settlement, never Noop.

    A protected host supplies the preconfigured adapter. This factory does
    not accept a task, action, path or adapter name from the MCP caller.
    Unknown or uncertain outcomes are NOT considered successful coding.
    """
    from workflow_scheduler.adapters import TaskAdapter
    from workflow_scheduler.execution.executor import Executor
    from workflow_scheduler.models import TaskMode, TaskStatus
    from workflow_scheduler.repository import SQLiteRepository

    if (not isinstance(repository, SQLiteRepository)
            or not isinstance(adapter, TaskAdapter)
            or type(expected_task_id) is not str
            or not _TASK_ID.fullmatch(expected_task_id)):
        raise SubmissionBlocked("controlled-scheduler-composition-invalid")
    from workflow_scheduler.adapters.noop_adapter import NoopAdapter
    from workflow_scheduler.adapters import fake_adapters
    if isinstance(adapter, NoopAdapter) or any(
        cls.__module__ == fake_adapters.__name__ for cls in type(adapter).__mro__
    ):
        raise SubmissionBlocked("controlled-scheduler-simulation-refused")
    executor = Executor(adapter=adapter, repository=repository, audit_logger=audit_logger)

    def dispatch(host: TrustedCoderHost, session: TaskSession, head: VerifiedTaskHead) -> None:
        task = repository.get_task(expected_task_id)
        if (task is None or task.id != expected_task_id
                or session.metadata.task_id != expected_task_id
                or task.mode is not TaskMode.PRODUCTION
                or task.production_ready is not True
                or task.status is not TaskStatus.APPROVED
                or task.lease_lock is not None
                or task.payload.get("repository") != head.repository
                or task.payload.get("issue_number") != head.issue_number
                or task.payload.get("pr_number") != head.pr_number
                or task.payload.get("head_sha") != head.head_sha):
            raise SubmissionBlocked("controlled-scheduler-task-not-ready")
        # Existing Executor.execute performs the stop-condition checks and
        # atomic claim before calling the protected host-provided adapter.
        result = executor.execute(task)
        if result.success is not True or result.status != "pass":
            raise SubmissionBlocked("controlled-scheduler-outcome-unverified")
    return dispatch


def compose_protected_scheduler_entrypoint(
    *, authenticate_caller: Callable[[], bool],
    store: ProtectedApprovalState, intake: OwnerAuthorizedIntake,
    approval_key: bytes, pr_for_task: Callable[[str], int | None],
    scheduler_repository: object, scheduler_audit_logger: object,
    scheduler_adapter: object, expected_task_id: str,
) -> ControlledCodingEntrypoint:
    """Trusted deployment composition: existing CKR6 host + Scheduler claim.

    The adapter must already be host-approved and write-restricted. No
    executable input or worker credential is accepted from MCP. This is
    intentionally a host-only function, not a tool.
    """
    from .ckr6_production.factory import build_production_ckr6_service
    service = build_production_ckr6_service()
    if not service.config.enabled or not service.config.require_verified_task_preflight:
        raise SubmissionBlocked("controlled-ckr6-not-enforcing")
    dispatch = scheduler_claimed_dispatch(
        repository=scheduler_repository, audit_logger=scheduler_audit_logger,
        adapter=scheduler_adapter, expected_task_id=expected_task_id,
    )
    lookup = protected_task_lookup(
        store=store, intake=intake, approval_key=approval_key,
        transport=service.transport, clock=service.clock,
        pr_for_task=pr_for_task, run_claimed=dispatch,
    )
    return ControlledCodingEntrypoint(
        host=service.host(), authenticate_caller=authenticate_caller,
        lookup_protected_task=lookup,
    )


def protected_task_lookup(
    *, store: ProtectedApprovalState, intake: OwnerAuthorizedIntake,
    approval_key: bytes, transport: object, clock: Callable,
    pr_for_task: Callable[[str], int | None],
    run_claimed: Callable[[TrustedCoderHost, TaskSession, VerifiedTaskHead], None],
) -> Callable[[str], ProtectedCodingTask | None]:
    """Bind the existing owner-grant store and live-head verifier.

    The task-to-PR index is trusted host state; neither PR nor scope comes
    from the MCP argument. A missing index/approval fails closed. The callback
    MUST be backed by the existing Scheduler's durable claimed executor.
    """
    if (type(store) is not ProtectedApprovalState
            or type(intake) is not OwnerAuthorizedIntake
            or type(approval_key) is not bytes or len(approval_key) != 32
            or not callable(pr_for_task) or not callable(run_claimed)):
        raise SubmissionBlocked("controlled-task-provider-invalid")
    def lookup(task_id: str) -> ProtectedCodingTask | None:
        pr = pr_for_task(task_id)
        if type(pr) is not int or pr < 1:
            return None
        snapshot = store.snapshot("Blummer92/agent-os", pr)
        if snapshot is None:
            return None
        approval = _open_record(snapshot.record, approval_key)
        if approval.task_id != task_id or approval.pr_number != pr:
            return None
        intake.require_current(approval)
        metadata = TrustedTaskMetadata(
            task_id=approval.task_id, repository=approval.repository,
            linked_issue_numbers=(approval.issue_number,),
            task_reference=f"Owner-authorized task {approval.task_id} for issue {approval.issue_number}",
        )
        def current() -> VerifiedTaskHead:
            intake.require_current(approval)
            live = transport.read_pull(pr)
            head = live.get("head") if isinstance(live, dict) else None
            sha = head.get("sha") if isinstance(head, dict) else None
            if type(sha) is not str or _SHA.fullmatch(sha) is None:
                raise SubmissionBlocked("controlled-task-currentness-unverified")
            return bind_current_task_head(
                transport, read_active=store.read_active,
                key=approval_key, repository=approval.repository,
                pr_number=pr, event_head=sha, clock=clock,
            )
        return ProtectedCodingTask(approval, metadata, current, run_claimed)
    return lookup


def compose_protected_coding_entrypoint(
    *, authenticate_caller: Callable[[], bool],
    lookup_protected_task: Callable[[str], ProtectedCodingTask | None],
) -> ControlledCodingEntrypoint:
    """Compose the existing production CKR6 host in a privileged process.

    Host credentials and adapters must be provisioned outside the MCP client.
    A missing strict preflight setting or effective enforcement refuses startup.
    This composition deliberately does not invent a Scheduler coding adapter.
    """
    from .ckr6_production.factory import build_production_ckr6_service

    service = build_production_ckr6_service()
    if not service.config.enabled or not service.config.require_verified_task_preflight:
        raise SubmissionBlocked("controlled-ckr6-not-enforcing")
    return ControlledCodingEntrypoint(
        host=service.host(),
        authenticate_caller=authenticate_caller,
        lookup_protected_task=lookup_protected_task,
    )


def run_protected_coding_mcp(
    *, authenticate_caller: Callable[[], bool],
    lookup_protected_task: Callable[[str], ProtectedCodingTask | None],
) -> None:
    """Trusted host entrypoint, not callable through MCP tools.

    The deployment must independently restrict the stdio peer, protect
    credentials and ensure all writes go through the claimed callback.
    """
    install_controlled_coding_entrypoint(
        compose_protected_coding_entrypoint(
            authenticate_caller=authenticate_caller,
            lookup_protected_task=lookup_protected_task,
        )
    )
    build_controlled_coding_mcp().run(transport="stdio")


def build_controlled_coding_mcp() -> MCPServer:
    """Refuse startup when no trusted host has installed the entrypoint."""
    if _INSTALLED is None:
        raise SubmissionBlocked("controlled-host-not-installed")
    server = MCPServer("Agent OS Controlled CKR6 Coding")

    @server.tool()
    def submit_agent_os_ckr6_controlled_task_tool(task_id: str) -> dict[str, object]:
        """Submit an existing protected task ID; no code, paths, or scope accepted."""
        return _INSTALLED.submit(task_id)

    return server
