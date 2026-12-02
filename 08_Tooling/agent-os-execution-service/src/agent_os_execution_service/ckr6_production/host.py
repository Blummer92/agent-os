"""Reference trusted Coder host: registers CKR6 task start before any edit or worker.

This is the trusted task-init seam. It runs in the trusted host process only.
Ordering is enforced in code, not documentation:

* ``start_task`` runs ``observe_task_start`` exactly once per task (a second call
  returns the recorded session and performs no I/O);
* ``edit`` and ``spawn_worker`` raise ``TaskNotStarted`` until ``start_task``
  has completed for that task, so neither the host nor a worker can change the
  workspace before CKR6 has run;
* the linked issue comes only from ``TrustedTaskMetadata`` built by the host
  from its own task record, never parsed from task prose;
* the GitHub request carries only host-approved public task signals (the
  request composer enforces its byte and hint bounds); lesson text is never sent;
* the GitHub connector is the host's single authorized ``GitHubRestTransport``;
* workers are started only through ``supervisor.spawn_isolated_worker`` with the
  gateway RPC fd as their sole capability.

In ``off`` mode task start records ``disabled`` and does no I/O. In ``observe``
mode it posts one request and observes the result without gating work. In
``enforce`` mode the same observation runs, and model access additionally goes
through the admitted gateway; neither mode blocks Coder from editing.
"""
from __future__ import annotations

import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..ckr6_model_gateway.contract import HINT_FIELDS, InvocationRequest
from ..ckr6_model_gateway.rpc import GatewayRpcServer
from ..ckr6_model_gateway.supervisor import spawn_isolated_worker
from ..ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, _trusted_boundary_requests
from ..ckr6_task_start import TaskStartObservation, observe_task_start
from .config import Ckr6Mode
from .journal import FileTaskRequestJournal, JournalUnavailable

_TASK_ID = re.compile(r"[A-Za-z0-9_.:\-]{1,128}")
_MAX_HINTS_PER_FIELD = 20


class TaskNotStarted(RuntimeError):
    """An edit or worker was requested before trusted task start completed."""


class WorkerRefused(RuntimeError):
    """A worker cannot be started for this task. ``args[0]`` is a finite code."""


@dataclass(frozen=True, slots=True)
class TrustedTaskMetadata:
    """Built by the host from its own task record. Never from task prose."""

    task_id: str
    repository: str
    linked_issue_numbers: tuple[int, ...]
    task_reference: str
    hints: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def validate(self) -> None:
        if type(self.task_id) is not str or not _TASK_ID.fullmatch(self.task_id):
            raise ValueError("task-id-invalid")
        if self.repository != GITHUB_REPOSITORY:
            raise ValueError("task-repository-not-allowed")
        if type(self.linked_issue_numbers) is not tuple:
            raise ValueError("task-linked-issues-invalid")
        if type(self.task_reference) is not str or not self.task_reference.strip():
            raise ValueError("task-reference-invalid")
        if not isinstance(self.hints, Mapping) or set(self.hints) - set(HINT_FIELDS):
            raise ValueError("task-hints-invalid")
        for values in self.hints.values():
            if (type(values) is not tuple or len(values) > _MAX_HINTS_PER_FIELD
                    or any(type(v) is not str for v in values)):
                raise ValueError("task-hints-invalid")

    def issue_start_request(self) -> dict[str, object]:
        issue = self.linked_issue_numbers[0] if len(self.linked_issue_numbers) == 1 else None
        request: dict[str, object] = {
            "operation": "issue-start", "repository": self.repository,
            "issue_number": issue, "task_reference": self.task_reference,
        }
        for name, values in self.hints.items():
            if values:
                request[name] = list(values)
        return request


@dataclass
class TaskSession:
    metadata: TrustedTaskMetadata
    mode: Ckr6Mode
    observation: TaskStartObservation
    polls: int
    journal_state: str
    workers: list[Any] = field(default_factory=list)


class TrustedCoderHost:
    """Reference host adapter. Construct via ``ProductionCkr6Service.host()``."""

    def __init__(self, service: Any, *,
                 spawn_worker: Callable[..., Any] = spawn_isolated_worker,
                 write_file: Callable[[str, bytes], None] | None = None) -> None:
        self._service = service
        self._spawn = spawn_worker
        self._write_file = write_file or _write_file
        self._lock = threading.Lock()
        self._sessions: dict[str, TaskSession] = {}
        self._starting: dict[str, threading.Event] = {}
        self.events: list[tuple[str, str]] = []  # (event, task_id) ordering evidence

    # ------------------------------------------------------------- task start
    def start_task(self, metadata: TrustedTaskMetadata) -> TaskSession:
        metadata.validate()
        task_id = metadata.task_id
        with self._lock:
            existing = self._sessions.get(task_id)
            if existing is not None:
                return existing
            waiter = self._starting.get(task_id)
            owner = waiter is None
            if owner:
                waiter = self._starting[task_id] = threading.Event()
        if not owner:
            waiter.wait()
            with self._lock:
                session = self._sessions.get(task_id)
            if session is None:
                raise TaskNotStarted("task-start-failed")
            return session
        try:
            session = self._run_task_start(metadata)
            with self._lock:
                self._sessions[task_id] = session
                self.events.append(("task-start-completed", task_id))
            return session
        finally:
            with self._lock:
                self._starting.pop(task_id, None)
            waiter.set()

    def _run_task_start(self, metadata: TrustedTaskMetadata) -> TaskSession:
        service = self._service
        started = time.monotonic()
        mode = service.mode.current()
        if mode is Ckr6Mode.OFF:
            observation = TaskStartObservation("disabled")
            service.observer.task_start(task_id=metadata.task_id, reason=observation.reason, request_comment_id=None,
                                        polls=0, journal_state="absent", latency_ms=0.0, mode=mode.value)
            return TaskSession(metadata, mode, observation, 0, "absent")
        transport = service.transport
        try:
            journal = FileTaskRequestJournal(service.config.journal_dir, task_id=metadata.task_id,
                                             clock=service.clock)
        except JournalUnavailable:
            observation = TaskStartObservation("request-state-unavailable")
            service.observer.task_start(task_id=metadata.task_id, reason=observation.reason, request_comment_id=None,
                                        polls=0, journal_state="corrupt", latency_ms=0.0, mode=mode.value)
            return TaskSession(metadata, mode, observation, 0, "corrupt")
        before = transport.calls["list_page"]
        request = metadata.issue_start_request()

        def observe() -> TaskStartObservation:
            return observe_task_start(
                enabled=True, verified_linked_issues=metadata.linked_issue_numbers, request=request,
                read_issue=transport.read_issue, post_comment=transport.post_comment,
                read_comment=transport.read_comment, read_comment_page=transport.read_comment_page,
                request_journal=journal, now=service.monotonic, wait=service.wait)

        observation = observe()
        if observation.reason == "request-state-unconfirmed":
            observation = self._recover(metadata, journal, observation, observe)
        body_state = self._journal_state(journal, request)
        polls = transport.calls["list_page"] - before
        service.observer.task_start(
            task_id=metadata.task_id, reason=observation.reason, request_comment_id=observation.request_comment_id,
            polls=polls, journal_state=body_state, latency_ms=(time.monotonic() - started) * 1000, mode=mode.value)
        return TaskSession(metadata, mode, observation, polls, body_state)

    def _recover(self, metadata: TrustedTaskMetadata, journal: FileTaskRequestJournal,
                 pending: TaskStartObservation, observe: Callable[[], TaskStartObservation]) -> TaskStartObservation:
        """Crash recovery for a pending claim: adopt an existing request, never post."""
        from ..ckr6_request_composer import ComposeBlocked, compose_request_comment

        issue = metadata.linked_issue_numbers[0] if len(metadata.linked_issue_numbers) == 1 else None
        if issue is None:
            return pending
        try:
            body = compose_request_comment(metadata.issue_start_request())
            comments = self._service.transport.list_issue_comments(metadata.repository, issue)
        except (ComposeBlocked, Exception):  # noqa: BLE001 - recovery failure leaves the claim pending
            return pending

        def trusted(comment: Mapping[str, Any]) -> bool:
            return bool(_trusted_boundary_requests(
                [comment], repository=metadata.repository, thread_number=issue, target_kind="issue",
                allowed_actor=DEFAULT_ALLOWED_ACTOR, allowed_actor_id=DEFAULT_ALLOWED_ACTOR_ID))

        try:
            adopted = journal.reconcile(issue, body, comments, is_trusted_request=trusted,
                                        max_clock_skew_seconds=self._service.config.max_clock_skew_seconds)
        except Exception:  # noqa: BLE001
            return pending
        if adopted is None:
            return pending
        return observe()  # the journal now returns the known ID: resume path, never a new post

    @staticmethod
    def _journal_state(journal: FileTaskRequestJournal, request: Mapping[str, object]) -> str:
        from ..ckr6_request_composer import ComposeBlocked, compose_request_comment
        issue = request.get("issue_number")
        if type(issue) is not int:
            return "absent"
        try:
            return journal.state(issue, compose_request_comment(dict(request)))
        except ComposeBlocked:
            return "absent"

    # ---------------------------------------------------------- edit ordering
    def _session(self, task_id: str) -> TaskSession:
        with self._lock:
            session = self._sessions.get(task_id)
        if session is None:
            raise TaskNotStarted("task-start-required-before-edit")
        return session

    def edit(self, task_id: str, path: str, data: bytes) -> None:
        self._session(task_id)
        with self._lock:
            self.events.append(("edit", task_id))
        self._write_file(path, data)

    def run(self, metadata: TrustedTaskMetadata, work: Callable[["TrustedCoderHost", TaskSession], Any]) -> Any:
        """Normal task initialization: CKR6 task start, then hand control to the work."""
        session = self.start_task(metadata)
        return work(self, session)

    # ------------------------------------------------------------------ worker
    def spawn_worker(self, task_id: str, argv: Sequence[str], *, prompt_binding: str = "") -> tuple[Any, GatewayRpcServer]:
        """Start an isolated worker whose only capability is the gateway RPC socket."""
        session = self._session(task_id)
        service = self._service
        if service.gateway is None or service.mode.current() is not Ckr6Mode.ENFORCE:
            raise WorkerRefused("ckr6-not-enforcing")
        meta = session.metadata
        if len(meta.linked_issue_numbers) != 1:
            raise WorkerRefused("issue-link-not-unique")
        binding = InvocationRequest(
            invocation_id=f"task:{task_id}", operation="issue-start", repository=meta.repository,
            issue_number=meta.linked_issue_numbers[0], task_reference=meta.task_reference, prompt=prompt_binding,
            **{name: tuple(meta.hints.get(name, ())) for name in HINT_FIELDS})
        binding.validate()
        server = GatewayRpcServer(service.gateway, binding)
        parent, child = socket.socketpair()
        try:
            child_fd = child.fileno()
            proc = self._spawn(list(argv), pass_fds=(child_fd,), env={"AOS_GATEWAY_FD": str(child_fd)})
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        thread = threading.Thread(target=self._serve, args=(server, parent), daemon=True)
        thread.start()
        with self._lock:
            session.workers.append(proc)
            self.events.append(("worker-spawned", task_id))
        return proc, server

    @staticmethod
    def _serve(server: GatewayRpcServer, sock: socket.socket) -> None:
        try:
            server.serve(sock)
        finally:
            sock.close()


def _write_file(path: str, data: bytes) -> None:
    tmp = f"{path}.ckr6-host-{os.getpid()}.tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
