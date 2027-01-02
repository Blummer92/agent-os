"""One owner-approved assignment on the protected host: provision, compose, recover.

``prepare_assignment`` projects a current owner decision into the existing
Scheduler and one private ``assignment.json``. ``load_autonomous_continuation``
and ``load_result_publication`` turn that file into the existing connection, so
the owner-installed bindings module only has to import them. ``recover_claim``
ends a claim whose process is gone.

Nothing here creates authority, starts a worker by itself, or switches anything
on. There is one store, one assignment at a time, and no retry of a launch.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from typing import Any

from scripts.agent_os_execution_checkpoint.identity import parse_canonical_utc
from workflow_scheduler.execution.posix_process_adapter import MAX_STDIN_BYTES

from ..ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR
from ..ckr6_scheduler_dispatch import (
    _require_bound_task, require_completed_coding_task,
    require_protected_scheduler_store,
)
from ..coding_worker_claude_scheduler_host import ProtectedClaudeCodingWorkerHost
from ..coding_worker_contract import CodingWorkerOperation, CodingWorkerRequest
from ..ckr_guidance_delivery import MAX_GUIDANCE_BLOCK_BYTES
from ..coding_worker_handoff_budget import measure_native_argv
from ..coding_worker_sandbox import _PASSED_ON
from ..coding_worker_workspace import GitWorkspace, WorkerOutputReceipts
from .continuation import AssignmentConnection, ResultPublication, git_objects
from .factory import build_production_ckr6_service
from .host import TrustedTaskMetadata
from .journal import FileTaskRequestJournal
from .lesson_review import load_reviewer
from .observability import AuditLog
from .owner_authorization import ResultPublicationScope, publication_authorization_comment
from .protected_state import ProtectedStateBlocked
from .task_approval import (
    ScopedTaskApproval, TaskApprovalBlocked, task_approval_identity, verify_task_head,
)

ROOT = Path("/var/lib/agent-os")
WORKER_LAUNCHER = "/opt/agent-os/worker/claude"
# The host's own maximum. The reconcile unit allows more than twice this.
WORKER_TIMEOUT_SECONDS = 300
TASK_OWNER = "system"
RECONCILE_UNIT = "agent-os-ckr6-reconcile"
CGROUP_ROOT = "/sys/fs/cgroup"
PUBLICATION_WINDOW = timedelta(hours=24)

MAX_PACKET_PROMPT_BYTES = MAX_STDIN_BYTES - MAX_GUIDANCE_BLOCK_BYTES

_SCHEMA = "agent-os-ckr6-assignment/v1"
_MAX_FILE = 256 * 1024
_CLAIM_TEXT = ("workflow_id", "task_id", "owner", "request_id", "repository", "head_sha", "assignment_id")
_CLAIM_NUMBERS = ("pr_number", "issue_number")
_PACKET_TEXT = ("task_reference", "packet_source_fingerprint", "source_identity_fingerprint",
                "worker_version")


class AssignmentRefused(ValueError):
    """A finite reason. Nothing after the refused step was written."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise AssignmentRefused(reason)


# ------------------------------------------------------------------ the record
@dataclass(frozen=True, slots=True)
class InstalledAssignment:
    """What ``assignment.json`` holds. It names no credential and grants nothing."""

    scheduler_claim: dict[str, Any]
    worker_request: CodingWorkerRequest
    implementation_packet: dict[str, Any]
    task_reference: str
    packet_source_fingerprint: str
    source_identity_fingerprint: str
    worker_version: str
    task_approval_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": _SCHEMA, "scheduler_claim": self.scheduler_claim,
            "worker_request": self.worker_request.to_dict(),
            "implementation_packet": self.implementation_packet,
            "task_approval_id": self.task_approval_id,
            **{name: getattr(self, name) for name in _PACKET_TEXT},
        }

    @classmethod
    def from_dict(cls, value: object) -> InstalledAssignment:
        try:
            if type(value) is not dict or value["schema"] != _SCHEMA:
                raise ValueError
            claim = value["scheduler_claim"]
            request = CodingWorkerRequest.from_dict(value["worker_request"])
            result = cls(
                scheduler_claim=claim, worker_request=request,
                implementation_packet=value["implementation_packet"],
                task_approval_id=value["task_approval_id"],
                **{name: value[name] for name in _PACKET_TEXT})
            if (type(claim) is not dict or set(claim) != {*_CLAIM_TEXT, *_CLAIM_NUMBERS}
                    or any(type(claim[name]) is not str or not claim[name] for name in _CLAIM_TEXT)
                    or any(type(claim[name]) is not int or claim[name] < 1 for name in _CLAIM_NUMBERS)
                    or (claim["request_id"], claim["task_id"], claim["repository"])
                    != (request.request_id, request.task_id, request.repository)
                    or type(result.implementation_packet) is not dict
                    or any(type(getattr(result, name)) is not str or not getattr(result, name)
                           for name in (*_PACKET_TEXT, "task_approval_id"))
                    or result.to_dict() != value):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise AssignmentRefused("ckr6-assignment-invalid") from None
        return result

    def metadata(self) -> TrustedTaskMetadata:
        return TrustedTaskMetadata(
            task_id=self.worker_request.task_id, repository=self.worker_request.repository,
            linked_issue_numbers=(self.scheduler_claim["issue_number"],),
            task_reference=self.task_reference)

    def workspace(self) -> GitWorkspace:
        return GitWorkspace(
            work_tree=str(ROOT / "workspaces" / "current"),
            git_dir=str(ROOT / "workspace-git" / "current"),
            repository=self.worker_request.repository,
            workspace_identity=self.worker_request.workspace_identity,
            base_sha=self.worker_request.base_sha, head_sha=self.scheduler_claim["head_sha"])

    def worker_settings(self) -> dict[str, Any]:
        return dict(
            implementation_packet=self.implementation_packet,
            packet_source_fingerprint=self.packet_source_fingerprint,
            source_identity_fingerprint=self.source_identity_fingerprint,
            executable_path=WORKER_LAUNCHER, observed_version=self.worker_version,
            authenticated=True, timeout_seconds=WORKER_TIMEOUT_SECONDS)


def read_assignment() -> InstalledAssignment | None:
    """The installed assignment, or None when there is none yet."""
    try:
        fd = os.open(ROOT / "assignment.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise AssignmentRefused("ckr6-assignment-unreadable") from None
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and not stat.S_IMODE(info.st_mode) & 0o077, "ckr6-assignment-untrusted")
        data = file.read(_MAX_FILE + 1)
    _require(len(data) <= _MAX_FILE, "ckr6-assignment-invalid")
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise AssignmentRefused("ckr6-assignment-invalid") from None
    return InstalledAssignment.from_dict(value)


def _required_assignment(request_id: str | None = None) -> InstalledAssignment:
    assignment = read_assignment()
    _require(assignment is not None, "ckr6-assignment-missing")
    _require(request_id in (None, assignment.worker_request.request_id), "ckr6-assignment-request-mismatch")
    return assignment


def _encoded(assignment: InstalledAssignment) -> bytes:
    data = json.dumps(assignment.to_dict(), sort_keys=True, ensure_ascii=False).encode("utf-8")
    _require(len(data) <= _MAX_FILE, f"ckr6-assignment-too-large: {len(data)} bytes, limit {_MAX_FILE}")
    return data


def _write_assignment(assignment: InstalledAssignment) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".assignment-", dir=ROOT)  # created 0600
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(_encoded(assignment))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, ROOT / "assignment.json")
    except BaseException:
        os.unlink(temporary)
        raise
    directory = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


# ------------------------------------------------------------------ the stores
def _scheduler_file() -> Path:
    return ROOT / "scheduler" / "tasks.sqlite"


def bootstrap_scheduler_store() -> None:
    """Create the Scheduler store once. A lost store is never replaced by an empty one."""
    from workflow_scheduler.repository import SQLiteRepository

    path = _scheduler_file()
    _require(not os.path.lexists(ROOT / "assignment.json"), "ckr6-scheduler-store-lost")
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    except FileExistsError:
        raise AssignmentRefused("ckr6-scheduler-store-exists") from None
    except OSError:
        raise AssignmentRefused("ckr6-scheduler-store-unavailable") from None
    repository = SQLiteRepository(str(path))
    try:
        require_protected_scheduler_store(repository)
    finally:
        repository.close()


def scheduler_store() -> Any:
    """The existing Scheduler store. Opening a missing one would create it, so refuse first."""
    from workflow_scheduler.repository import SQLiteRepository

    _require(os.path.lexists(_scheduler_file()), "ckr6-scheduler-store-missing")
    repository = SQLiteRepository(str(_scheduler_file()))
    try:
        require_protected_scheduler_store(repository)
    except BaseException:
        repository.close()
        raise
    return repository


@contextmanager
def _scheduler():
    """The protected Scheduler store for one provisioning step."""
    repository = scheduler_store()
    try:
        yield repository
    finally:
        repository.close()


def _output_journal() -> FileTaskRequestJournal:
    # The journal creates a missing directory, which would hide a lost store.
    _require(os.path.isdir(ROOT / "worker-output"), "ckr6-worker-output-missing")
    return FileTaskRequestJournal(str(ROOT / "worker-output"), task_id="coding-worker-output")


def _receipt_exists(request_id: str) -> bool:
    try:
        return _output_journal().read_worker_output(request_id) is not None
    except (RuntimeError, OSError):
        raise AssignmentRefused("ckr6-worker-output-unavailable") from None


def _receipt_may_exist(request_id: str) -> bool:
    """False only when the store is readable and holds no receipt: a damaged one cannot settle either."""
    journal = _output_journal()
    try:
        return journal.read_worker_output(request_id) is not None
    except (RuntimeError, OSError):
        return True


# ------------------------------------------------------------------ provisioning
def _planned(service: Any, proposal: ScopedTaskApproval, worker_request: object,
             packet: object) -> InstalledAssignment:
    """The one assignment these inputs describe, checked against the owner's approval."""
    try:
        request = CodingWorkerRequest.from_dict(worker_request)
    except (KeyError, TypeError, ValueError):
        raise AssignmentRefused("ckr6-assignment-request-invalid") from None
    # The verified-head launch never runs a repair; that route needs a failed CI attempt.
    _require(request.operation is not CodingWorkerOperation.REPAIR,
             "ckr6-assignment-operation-unsupported")
    _require(request.repository == proposal.repository
             and request.issue_or_handoff_identity in (
                 str(proposal.issue_number), f"issue:{proposal.issue_number}")
             and request.base_sha == proposal.base_sha
             and set(request.allowed_paths) <= set(proposal.allowed_paths),
             "ckr6-assignment-request-mismatch")
    _require(type(packet) is dict and set(packet) == {"implementation_packet", *_PACKET_TEXT},
             "ckr6-assignment-packet-invalid")
    digest = request.request_id.rsplit(":", 1)[-1]
    planned = InstalledAssignment.from_dict({
        "schema": _SCHEMA, "worker_request": request.to_dict(),
        "scheduler_claim": {
            "workflow_id": "ckr6-assignment-" + digest, "task_id": request.task_id,
            "owner": TASK_OWNER, "request_id": request.request_id,
            "repository": proposal.repository, "pr_number": proposal.pr_number,
            "head_sha": proposal.first_head_sha, "issue_number": proposal.issue_number,
            "assignment_id": proposal.task_id},
        "task_approval_id": task_approval_identity(proposal), **packet})
    # Everything the launch would refuse later is refused now, before any write.
    try:
        planned.metadata().validate()
        _encoded(planned)
        from .challenge_wiring import host_challenge_settings

        host = ProtectedClaudeCodingWorkerHost(
            request=request, workflow_id=planned.scheduler_claim["workflow_id"],
            expected_owner=TASK_OWNER, working_directory=str(ROOT / "workspaces" / "current"),
            receipt_writer=lambda *_: None, receipt_reader=lambda _: None,
            workspace_reader=lambda _: None, environment={},
            **{**host_challenge_settings(os.environ), **planned.worker_settings()})
    except AssignmentRefused:
        raise
    except (TypeError, ValueError):
        raise AssignmentRefused("ckr6-assignment-packet-invalid") from None
    # The lessons are chosen later, so room for the largest valid selection is kept now.
    prompt = _prompt_bytes(host)
    _require(prompt <= MAX_PACKET_PROMPT_BYTES,
             f"ckr6-assignment-prompt-too-large: {prompt} bytes, limit {MAX_PACKET_PROMPT_BYTES}")
    return planned


def _prompt_bytes(host: ProtectedClaudeCodingWorkerHost) -> int:
    native = host.invocation.native_invocation
    return measure_native_argv(native.argv, native.prompt).prompt_utf8_bytes


def _require_current(service: Any, proposal: ScopedTaskApproval, planned: InstalledAssignment) -> None:
    """The owner's record, the live PR at the approved head, and an untouched checkout."""
    service._intake.require_current(proposal)
    # ``reconcile`` acts on the registered approval, so any other one could never launch.
    try:
        registered = service._approval(proposal.repository, proposal.pr_number)
    except (ProtectedStateBlocked, TaskApprovalBlocked):
        registered = None
    _require(registered == proposal, "ckr6-assignment-approval-not-registered")
    verify_task_head(service._transport, proposal, proposal.first_head_sha, clock=service._clock)
    try:
        changed = planned.workspace()(planned.worker_request).changed_paths
    except (OSError, ValueError, subprocess.SubprocessError):
        raise AssignmentRefused("ckr6-assignment-checkout-unverified") from None
    _require(changed == (), "ckr6-assignment-checkout-not-clean")


def _require_no_other(service: Any, repository: Any, planned: InstalledAssignment,
                      installed: InstalledAssignment | None) -> None:
    from workflow_scheduler.models import TaskStatus

    settled = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.GOVERNANCE_BLOCKED, TaskStatus.CANCELLED)
    for row in repository.list_workflows():
        _require(row["workflow_id"] == planned.scheduler_claim["workflow_id"] or all(
            task.status in settled for task in repository.list_workflow_tasks(row["workflow_id"])),
            "ckr6-assignment-other-active")
    if installed is None or installed == planned:
        return
    previous = repository.get_task(installed.worker_request.task_id)
    _require(previous is not None, "ckr6-assignment-previous-unknown")
    # The confirmation names the approval, not the packet, so a packet is never swapped silently.
    _require(installed.worker_request.request_id != planned.worker_request.request_id,
             "ckr6-assignment-packet-changed")
    # Settled coding still has to be published, reviewed, merged and closed.
    _require(previous.status is not TaskStatus.COMPLETED
             or installed.scheduler_claim["pr_number"] not in service.active_pull_requests(),
             "ckr6-assignment-other-active")


def _require_same_approval(approval: Any, planned: InstalledAssignment,
                           reason: str | None = None) -> None:
    from workflow_scheduler.models import ApprovalDecision

    _require(approval is not None and approval.decision is ApprovalDecision.APPROVED
             and (approval.requested_by, approval.approver, approval.reason)
             == (TASK_OWNER, DEFAULT_ALLOWED_ACTOR, reason or planned.task_approval_id),
             "ckr6-assignment-approval-conflict")


def _register(repository: Any, planned: InstalledAssignment, now: Any,
              reason: str | None = None) -> None:
    """Write 1 and 2. Each is skipped when an earlier run already did exactly it."""
    from workflow_scheduler.models import (
        ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus, WorkflowMode, WorkflowPlan,
    )

    claim, request = planned.scheduler_claim, planned.worker_request
    if repository.get_task(request.task_id) is None:
        _require(not _receipt_exists(request.request_id), "ckr6-assignment-request-already-used")
        plan = WorkflowPlan(
            workflow_id=claim["workflow_id"], title=f"CKR6 assignment for PR {claim['pr_number']}",
            created_by=TASK_OWNER, mode=WorkflowMode.PRODUCTION)
        plan.add_task(request.task_id)
        plan.mark_running()
        # False means the IDs exist or the store is busy. The check below decides.
        repository.create_workflow_with_tasks(plan, [Task(
            id=request.task_id, workflow_id=claim["workflow_id"], type="coding-worker",
            owner=TASK_OWNER, action="coding-worker:" + request.operation.value,
            idempotency_key=request.request_id, mode=TaskMode.PRODUCTION, production_ready=True,
            status=TaskStatus.DRAFT, payload={"coding_worker_request_id": request.request_id})])
    task = repository.get_task(request.task_id)
    _require(task is not None and (task.workflow_id, task.idempotency_key)
             == (claim["workflow_id"], request.request_id), "ckr6-assignment-task-conflict")
    if repository.get_approval_request(request.task_id) is None:
        repository.create_approval_request(ApprovalRequest(
            id="ckr6-approval-" + request.request_id.rsplit(":", 1)[-1], task_id=request.task_id,
            requested_by=TASK_OWNER, approver=DEFAULT_ALLOWED_ACTOR,
            decision=ApprovalDecision.APPROVED, reason=reason or planned.task_approval_id,
            decided_at=now))
    _require_same_approval(repository.get_approval_request(request.task_id), planned, reason)
    # The launch's own unmodified check: anything it would refuse is not installed.
    _require_bound_task(repository, claim, request)


@contextmanager
def _provisioning_lock() -> Iterator[None]:
    try:
        fd = os.open(ROOT / ".assignment.lock",
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        raise AssignmentRefused("ckr6-assignment-root-unavailable") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def prepare_assignment(service: Any, *, proposal: ScopedTaskApproval, worker_request: object,
                       packet: object, confirm: str, dry_run: bool = False) -> dict[str, object]:
    """Project one current owner approval into the Scheduler and ``assignment.json``.

    The three writes are ordered so that stopping after any of them leaves
    something the launch refuses, and an exact rerun finishes the rest.
    """
    planned = _planned(service, proposal, worker_request, packet)
    _require(confirm == planned.task_approval_id, "ckr6-assignment-confirmation-mismatch")

    def outcome(state: str) -> dict[str, object]:
        claim = planned.scheduler_claim
        return {"state": state, "workflow_id": claim["workflow_id"], "task_id": claim["task_id"],
                "request_id": claim["request_id"], "task_approval_id": planned.task_approval_id,
                "execution_authorized": False}

    def provision() -> dict[str, object]:
        from workflow_scheduler.models import TaskStatus

        with _scheduler() as repository:
            installed = read_assignment()
            task = repository.get_task(planned.worker_request.task_id)
            if installed == planned and task is not None:
                _require_same_approval(
                    repository.get_approval_request(planned.worker_request.task_id), planned)
                if task.status is not TaskStatus.DRAFT:
                    return {**outcome("already-prepared"), "task_status": task.status.value}
                _require_current(service, proposal, planned)
                return outcome("already-prepared")
            _require(installed != planned, "ckr6-scheduler-store-lost")
            _require_no_other(service, repository, planned, installed)
            _require_current(service, proposal, planned)
            if dry_run:
                _require(not _receipt_exists(planned.worker_request.request_id),
                         "ckr6-assignment-request-already-used")
                return outcome("would-prepare")
            _register(repository, planned, service._clock())
            _write_assignment(planned)
            return outcome("prepared")

    if dry_run:
        return provision()
    with _provisioning_lock():
        return provision()


# ------------------------------------------------------------------ CI repair
def prepare_repair(service: Any, *, run_id: str, confirm: str | None,
                   automatic: bool = False) -> dict[str, object]:
    """Prepare one verified failed-CI repair under an existing owner approval.

    Manual confirmation stays the default. An enabled trusted reconcile unit
    may reuse the still-current original approval for at most three in-scope
    repairs, without minting a new owner decision or executing the worker here.
    """
    from .autonomous_service import VALIDATION_WORKFLOW_FILE
    from .ci_failure_source import TrustedCIFailureSource

    from workflow_scheduler.models import TaskStatus

    _require(type(run_id) is str and run_id.isdigit(), "ckr6-repair-run-invalid")
    _require(type(automatic) is bool and not (automatic and confirm is not None),
             "ckr6-auto-repair-mode-invalid")
    with _provisioning_lock(), _scheduler() as repository:
        installed = _required_assignment()
        claim = installed.scheduler_claim
        pr, assignment_id = claim["pr_number"], claim["assignment_id"]
        previous = repository.get_task(installed.worker_request.task_id)
        _require(previous is not None, "ckr6-assignment-previous-unknown")
        waiting = (installed.worker_request.operation is CodingWorkerOperation.REPAIR
                   and previous.status is TaskStatus.DRAFT)
        approval = service._approval(claim["repository"], pr)
        _require(task_approval_identity(approval) == installed.task_approval_id,
                 "ckr6-assignment-approval-conflict")
        service._intake.require_current(approval)
        head = service._transport.read_pull(pr)["head"]["sha"]
        # A settled output that never reached the branch would be dropped unnoticed.
        _require(waiting or previous.status is not TaskStatus.COMPLETED
                 or head != claim["head_sha"], "ckr6-repair-previous-unpublished")
        service.verify_coding_head(pr, head)
        latest = service._latest_run(service._transport.read_pull(pr), VALIDATION_WORKFLOW_FILE)
        _require(latest is not None and str(latest.get("id")) == run_id,
                 "ckr6-repair-run-not-current")
        connection_metadata = replace(installed.metadata(), task_id=assignment_id)
        failure = TrustedCIFailureSource(service._transport).register(
            connection_metadata, pr, run_id)
        _require(failure is not None and failure.head_sha == head,
                 "ckr6-repair-failure-not-verified")
        request = replace(
            installed.worker_request, request_id="", operation=CodingWorkerOperation.REPAIR,
            task_id="ckr6-repair-" + failure.attempt_id, base_sha=head,
            normalized_failure_evidence_id_or_none=failure.attempt_id,
            validation_command_plan_id_or_none=None, checkpoint_id_or_none=None)
        _require(set(request.allowed_paths) <= set(approval.allowed_paths),
                 "ckr6-assignment-request-mismatch")
        digest = request.request_id.rsplit(":", 1)[-1]
        planned = replace(installed, worker_request=request, scheduler_claim={
            **claim, "workflow_id": "ckr6-assignment-" + digest, "task_id": request.task_id,
            "request_id": request.request_id, "head_sha": head})
        identity = "ckr6-repair-approval:" + hashlib.sha256(json.dumps(
            [installed.task_approval_id, failure.attempt_id, head, request.request_id]
        ).encode("utf-8")).hexdigest()
        answer = {
            "pr_number": pr, "issue_number": claim["issue_number"],
            "failed_run_id": run_id, "failed_attempt": failure.attempt_id,
            "failed_head_sha": head, "failure": failure.result_summary,
            "allowed_paths": list(request.allowed_paths), "repair_approval_id": identity,
            "task_id": request.task_id, "request_id": request.request_id,
            "execution_authorized": False}
        try:
            changed = planned.workspace()(request).changed_paths
        except (OSError, ValueError, subprocess.SubprocessError):
            raise AssignmentRefused("ckr6-repair-checkout-not-at-failed-head") from None
        _require(changed == (), "ckr6-assignment-checkout-not-clean")
        if not waiting:
            settled = (TaskStatus.COMPLETED, TaskStatus.FAILED,
                       TaskStatus.GOVERNANCE_BLOCKED, TaskStatus.CANCELLED)
            for row in repository.list_workflows():
                _require(all(task.status in settled
                             or (task.action == "coding-worker:repair"
                                 and task.status is TaskStatus.DRAFT)
                             for task in repository.list_workflow_tasks(row["workflow_id"])),
                         "ckr6-assignment-other-active")
            # An exempted DRAFT repair task cannot launch on its own: the
            # wake binds the installed assignment's attempt. It is either
            # this repair's registration from a confirm that crashed before
            # the assignment was written (_register re-verifies its binding
            # and approval before reuse) or a superseded confirmation the
            # owner replaced by confirming a newer run.
        task = repository.get_task(request.task_id)
        _require(task is None or task.status is TaskStatus.DRAFT, "ckr6-repair-already-used")
        if automatic:
            # An original owner grant is necessary, but no new grant is minted.
            # A durable Scheduler record caps automatic repairs across retries.
            reason = "ckr6-auto-repair:" + installed.task_approval_id
            attempts = sum(
                1 for row in repository.list_workflows()
                for candidate in repository.list_workflow_tasks(row["workflow_id"])
                if candidate.action == "coding-worker:repair"
                and (registered := repository.get_approval_request(candidate.id)) is not None
                and registered.reason == reason
            )
            already_auto = (
                task is not None and task.status is TaskStatus.DRAFT
                and (recorded := repository.get_approval_request(task.id)) is not None
                and recorded.reason == reason
            )
            _require(already_auto or (task is None and attempts < 3),
                     "ckr6-auto-repair-attempt-limit")
            _register(repository, planned, service._clock(), reason)
            _write_assignment(planned)
            return {"state": "auto-repair-already-prepared" if already_auto
                    else "auto-repair-prepared", **answer}
        if confirm is None:
            return {"state": "repair-awaiting-confirmation", **answer}
        _require(confirm == identity, "ckr6-repair-confirmation-mismatch")
        _register(repository, planned, service._clock(), identity)
        _write_assignment(planned)
        return {"state": "already-prepared" if waiting else "repair-prepared", **answer}


# ------------------------------------------------------------------ composition
def _connection(assignment: InstalledAssignment, learning: Any,
                worker_environment: dict[str, str]) -> AssignmentConnection:
    # ``learning`` is off, or its canonical Notion reader is not configured. The
    # worker must not start without the lesson lookup, so there is no fallback.
    _require(learning.lesson_reader is not None, "ckr6-lesson-reader-unavailable")
    return AssignmentConnection(
        scheduler_repository=scheduler_store(), scheduler_claim=assignment.scheduler_claim,
        worker_request=assignment.worker_request, task_metadata=assignment.metadata(),
        lesson_reader=learning.lesson_reader, workspace=assignment.workspace(),
        output_journal=_output_journal(), worker_environment=worker_environment,
        **assignment.worker_settings())


def _require_reconcile_unit() -> None:
    """A claim is bound to this process's cgroup, and recovery only knows the unit's."""
    from workflow_scheduler.repository import current_holder_cgroup

    unit, own = RECONCILE_UNIT + ".service", current_holder_cgroup()
    _require(own is not None and own == _unit_cgroup(unit, read_unit(unit).slice),
             "ckr6-assignment-not-in-reconcile-unit")


def load_autonomous_continuation(service: Any) -> None:
    """Bind the installed assignment to ``reconcile``.

    Coding: the launch looks up lessons for this exact head through the canonical
    reader and records what the worker received. Completion: the signed QA
    outcome of the verified head goes to the governed learning intake. The owner's
    independent reviewer may state a rule for a test that QA proved; the intake
    compares it with the existing lessons and at most stages a proposal.
    """
    from .autonomous_cli import independent_qa_reader

    assignment = _required_assignment()
    _require_reconcile_unit()
    learning = build_production_ckr6_service()
    read_qa = independent_qa_reader(service)
    # Only what the sandbox passes on; every other variable stays in this process.
    credentials = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    connection = _connection(assignment, learning, credentials)
    connection.install(
        service,
        trusted_coder_host=learning.host(
            **connection.repair_ports(learning),
            read_verified_learning_outcome=read_qa,
            read_verified_learning_head=lambda pr, head: service.verify_coding_head(pr, head)[0],
            read_existing_lessons=learning.existing_lesson_catalogue,
            # Read for each review. No reviewer: recorded and finished. A failing one: the assignment waits.
            load_lesson_reviewer=lambda: load_reviewer(os.environ)),
        read_verified_qa=read_qa, read_transport=learning.transport,
        git_reader=git_objects(os.environ.get("GITHUB_TOKEN", "")),
        audit_log=AuditLog(str(ROOT / "audit" / "terminal.jsonl")))


# ------------------------------------------------------------------ publication
def _publication_scope(service: Any, assignment: InstalledAssignment) -> ResultPublicationScope:
    """What a grant would have to name now, read from the settled task and its receipt."""
    claim, request = assignment.scheduler_claim, assignment.worker_request
    repository = scheduler_store()
    try:
        _require(require_completed_coding_task(repository, claim) is not None,
                 "ckr6-publish-claim-not-settled")
    finally:
        repository.close()
    try:
        receipts = WorkerOutputReceipts(_output_journal(), assignment.workspace())
        result, files = receipts.read(request), receipts.files(request)
    except (RuntimeError, OSError):
        raise AssignmentRefused("ckr6-worker-output-unavailable") from None
    _require(result is not None and bool(files), "ckr6-publish-output-unsupported")
    # Rechecks the owner's coding approval; a revoked one leaves nothing to publish.
    approval = service._approval(claim["repository"], claim["pr_number"])
    _require(task_approval_identity(approval) == assignment.task_approval_id,
             "ckr6-assignment-approval-conflict")
    return ResultPublicationScope(
        repository=claim["repository"], issue_number=claim["issue_number"],
        workflow_id=claim["workflow_id"], task_id=claim["task_id"], request_id=request.request_id,
        worker_result_id=result.result_id, task_approval_id=assignment.task_approval_id,
        branch=approval.head_ref, expected_head_sha=claim["head_sha"],
        allowed_paths=tuple(sorted(files)),
        output_sha256=hashlib.sha256(json.dumps(sorted(
            (path, *identity) for path, identity in files.items())).encode("utf-8")).hexdigest(),
        failed_attempt_id=(request.normalized_failure_evidence_id_or_none
                           if request.operation is CodingWorkerOperation.REPAIR else None))


def publication_record(service: Any, request_id: str) -> tuple[str, dict[str, str]]:
    """(record the owner may post, grant ref the owner may create). Both are inert here."""
    scope = _publication_scope(service, _required_assignment(request_id))
    approval = service._approval(scope.repository, _required_assignment().scheduler_claim["pr_number"])
    now = service._clock().astimezone(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    expires = min(now + PUBLICATION_WINDOW, parse_canonical_utc(approval.expires_at))
    record = publication_authorization_comment(
        scope, owner_login=DEFAULT_ALLOWED_ACTOR, authorized_at=now.strftime(stamp),
        expires_at=expires.strftime(stamp))
    return record, {"grant_ref": "refs/heads/" + scope.grant_branch, "grant_sha": scope.expected_head_sha}


def publish_grant_reader(service: Any, assignment: InstalledAssignment) -> Callable[[], object]:
    """The owner's publication decision, read live on every call, or None.

    It takes both the owner's record and the ref at the claim head. The publish
    credential could create the ref itself, so the ref alone never counts.
    """
    def current_publish_grant() -> object:
        try:
            scope = _publication_scope(service, assignment)
            if service._intake.publication_is_current(scope) is not True:
                return None
            ref = service._transport.read_branch_head(scope.grant_branch)
            return scope.grant(ref) if ref == scope.expected_head_sha else None
        except Exception:  # noqa: BLE001 - an unreadable decision is no decision
            return None

    return current_publish_grant


def load_result_publication(service: Any) -> ResultPublication:
    """What ``publish-result`` needs. This process launches nothing, so it passes no credential."""
    assignment = _required_assignment()
    return ResultPublication(
        _connection(assignment, build_production_ckr6_service(), {}),
        current_publish_grant=publish_grant_reader(service, assignment))


# ------------------------------------------------------------------ recovery
@dataclass(frozen=True, slots=True)
class UnitState:
    load_state: str
    active_state: str
    main_pid: str
    slice: str

    @property
    def stopped(self) -> bool:
        return (self.load_state in ("loaded", "masked") and self.active_state in ("inactive", "failed")
                and self.main_pid in ("", "0"))  # a timer has no main process


def read_unit(name: str) -> UnitState:
    """What the system service manager reports about one installed unit."""
    try:
        done = subprocess.run(
            ["/usr/bin/systemctl", "show", name, "--property=LoadState,ActiveState,MainPID,Slice"],
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, capture_output=True, text=True,
            timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        raise AssignmentRefused("ckr6-recovery-unit-state-unavailable") from None
    found = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    return UnitState(found.get("LoadState", ""), found.get("ActiveState", ""),
                     found.get("MainPID", ""), found.get("Slice", ""))


def _unit_cgroup(unit: str, slice_name: str) -> str:
    """Where systemd runs a system unit: ``a-b.slice`` is nested inside ``a.slice``."""
    _require(slice_name.endswith(".slice") and "/" not in slice_name, "ckr6-recovery-unit-state-unavailable")
    parts = [part for part in slice_name.removesuffix(".slice").split("-") if part]
    nested = ["-".join(parts[:count]) + ".slice" for count in range(1, len(parts) + 1)]
    return "/".join((CGROUP_ROOT, *nested, unit))


def recover_claim(*, task_id: str, request_id: str, review_id: str, result_unsettled: bool = False,
                  read_unit: Callable[[str], UnitState] = read_unit) -> dict[str, object]:
    """End a claim whose ``reconcile`` process is gone. Never launches, retries or publishes.

    It reads the stopped units and the receipt store; the Scheduler decides,
    from the cgroup it bound to this exact claim. It only stops work, so it
    needs no current owner approval. ``result_unsettled`` is the operator's
    statement that ``reconcile`` cannot settle the stored receipt, for example
    because the head moved; the receipt is kept and never published.
    """
    from workflow_scheduler.execution.posix_process_adapter import ServiceInvocationTerminationEvidence
    from workflow_scheduler.repository import HolderTerminationAttestation, current_holder_cgroup

    service_unit = RECONCILE_UNIT + ".service"
    timer, service = read_unit(RECONCILE_UNIT + ".timer"), read_unit(service_unit)
    _require(timer.stopped and service.stopped, "ckr6-recovery-reconcile-not-stopped")
    holder = _unit_cgroup(service_unit, service.slice)
    own = current_holder_cgroup()
    _require(own is not None and own != holder and not own.startswith(holder + "/"),
             "ckr6-recovery-needs-its-own-unit")
    repository = scheduler_store()
    try:
        task = repository.get_task(task_id)
        _require(task is not None and task.idempotency_key == request_id
                 and task.action.startswith("coding-worker:"), "ckr6-recovery-task-mismatch")
        token = repository.read_unconfirmed_coding_worker_claim(
            task_id, request_id, workflow_id=task.workflow_id, owner=task.owner,
            operation=task.action.removeprefix("coding-worker:"))
        # Also refused while the bound cgroup still exists, whatever systemd says.
        _require(token is not None, "ckr6-recovery-claim-not-recoverable")
        # A receipt means the outcome is known: ordinary reconcile settles it.
        if result_unsettled:
            _require(_receipt_may_exist(request_id), "ckr6-recovery-receipt-missing")
        else:
            _require(not _receipt_exists(request_id), "ckr6-recovery-receipt-exists-run-reconcile")
        try:
            attestation = HolderTerminationAttestation(
                task_id=task_id, request_id=request_id,
                claim_token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                termination_evidence=ServiceInvocationTerminationEvidence(
                    invocation_cgroup_path=holder, unit_name=service_unit,
                    active_state=service.active_state, main_process_exited=True),
                review_evidence_identity=review_id)
        except ValueError:
            raise AssignmentRefused("ckr6-recovery-review-invalid") from None
        if task.payload.get("external_execution_state") == "unconfirmed":
            state = "claim-released-before-launch"
            done = repository.recover_stranded_coding_worker_claim(
                task_id, request_id, attestation=attestation)
        else:
            state = ("claim-quarantined-result-not-settled" if result_unsettled
                     else "claim-quarantined-provider-outcome-unknown")
            done = repository.quarantine_unreceipted_coding_worker_claim(
                task_id, request_id, attestation=attestation,
                receipt_absent=not result_unsettled, result_unsettled=result_unsettled)
        _require(done is True, "ckr6-recovery-claim-not-recoverable")
    finally:
        repository.close()
    return {"state": state, "task_id": task_id, "request_id": request_id,
            "execution_authorized": False}


__all__ = [
    "AssignmentRefused", "InstalledAssignment", "bootstrap_scheduler_store",
    "load_autonomous_continuation", "load_result_publication", "prepare_assignment",
    "publication_record", "publish_grant_reader", "read_assignment", "recover_claim", "scheduler_store",
]
