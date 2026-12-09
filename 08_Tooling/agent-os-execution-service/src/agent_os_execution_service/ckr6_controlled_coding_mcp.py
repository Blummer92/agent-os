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
    ScopedTaskApproval, TaskApprovalBlocked, VerifiedTaskHead,
)

_TASK_ID = re.compile(r"[A-Za-z0-9_.:\\-]{1,128}")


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
        self._seen: set[str] = set()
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
                or head.pr_number != a.pr_number or head.head_sha == a.base_sha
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
            # In-process duplicate refusal is supplementary only. The protected
            # Scheduler claim in run_claimed owns restart-safe at-most-once effects.
            with self._lock:
                if task_id in self._seen:
                    raise SubmissionBlocked("controlled-task-already-submitted")
                self._seen.add(task_id)

            def after_preflight(host: TrustedCoderHost, session: TaskSession) -> None:
                self._require_enforce()
                head = self._current(task)  # fresh original grant and head read
                if session.metadata != task.metadata:
                    raise SubmissionBlocked("controlled-task-binding-changed")
                task.run_claimed(host, session, head)

            self._host.run(task.metadata, after_preflight)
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
