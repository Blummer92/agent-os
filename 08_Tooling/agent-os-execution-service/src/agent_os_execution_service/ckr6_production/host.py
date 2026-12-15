"""Reference trusted Coder host: registers CKR6 task start before any edit or worker.

This is the trusted task-init seam. It runs in the trusted host process only.
Ordering is enforced in code, not documentation:

* ``start_task`` reuses its recorded session, except after a proven pre-POST
  failure with the journal claim safely released;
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
through the admitted gateway. An explicitly configured strict preflight
also blocks work in enforce mode until the task result is verified.
"""
from __future__ import annotations

import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from ..ckr6_github_bridge import GITHUB_REPOSITORY, ckr6_result_admits_boundary
from ..ckr6_model_gateway.contract import HINT_FIELDS, InvocationRequest
from ..ckr6_model_gateway.rpc import GatewayRpcServer
from ..ckr6_model_gateway.supervisor import spawn_isolated_worker
from ..ckr6_github_reader import GitHubIssueCommentReadUnavailable
from ..ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, ISSUE_LINK_AMBIGUOUS, ISSUE_LINK_MISSING, _HEAD_REFERENCE_RE, _HEAD_SHA_RE,
    _linked_issue_from_pr_body, _parse_github_ts, _target_pr_numbers, _trusted_boundary_requests,
)
from ..ckr6_task_start import TaskStartObservation, observe_task_start
from .debugging import VerifiedDebuggingFailure, invocation_for_failure
from .config import Ckr6Mode
from .github_transport import GitHubTransportError, PullRequestBinding, bind_live_pull_request
from .http import HttpTransportError
from .journal import FileTaskRequestJournal, JournalUnavailable
from .learning import EngineeringLearningIntake
from .task_approval import (
    ScopedTaskApproval,
    TaskApprovalBlocked,
    VerifiedTaskHead,
    bind_current_task_head,
    seal_intake_approval,
)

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
        if type(self.linked_issue_numbers) is not tuple or any(
            type(number) is not int or number < 1 for number in self.linked_issue_numbers
        ):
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


_PR_BINDING_FAILURES = frozenset({
    ISSUE_LINK_MISSING, ISSUE_LINK_AMBIGUOUS, "pr-head-not-current", "pr-identity-invalid", "pr-issue-mismatch",
})


def _task_issue(metadata: TrustedTaskMetadata) -> int:
    if len(metadata.linked_issue_numbers) != 1:
        raise ValueError("task-issue-link-not-unique")
    issue = metadata.linked_issue_numbers[0]
    if type(issue) is not int or issue < 1:
        raise ValueError("task-issue-link-invalid")
    return issue


def link_pr_description(metadata: TrustedTaskMetadata, body: str) -> str:
    """Compose a PR body using the already-verified, trusted task assignment."""
    metadata.validate()
    issue = _task_issue(metadata)
    if type(body) is not str:
        raise ValueError("pr-body-invalid")
    try:
        linked = _linked_issue_from_pr_body(body)
    except ValueError as exc:
        if str(exc) != ISSUE_LINK_MISSING:
            raise
        candidate = f"Part of #{issue}\n\n{body}" if body else f"Part of #{issue}"
        if _linked_issue_from_pr_body(candidate) == issue:
            return candidate
        raise ValueError("pr-issue-mismatch") from None
    if linked != issue:
        raise ValueError("pr-issue-mismatch")
    return body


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
                 write_file: Callable[[str, bytes], None] | None = None,
                 learning_intake: EngineeringLearningIntake | None = None,
                 trusted_repair_runner: Callable[..., str] | None = None) -> None:
        if trusted_repair_runner is not None and not callable(trusted_repair_runner):
            raise TypeError("trusted-repair-runner-invalid")
        self._trusted_repair_runner = trusted_repair_runner
        self._service = service
        self._spawn = spawn_worker
        self._write_file = write_file or _write_file
        self._learning_intake = learning_intake
        self._lock = threading.Lock()
        self._sessions: dict[str, TaskSession] = {}
        self._starting: dict[str, tuple[TrustedTaskMetadata, threading.Event]] = {}
        self.events: list[tuple[str, str]] = []  # (event, task_id) ordering evidence

    # ------------------------------------------------------------- task start
    def start_task(self, metadata: TrustedTaskMetadata) -> TaskSession:
        # Freeze caller-owned hints so a later mutation cannot change the binding.
        metadata.validate()
        metadata = replace(metadata, hints=MappingProxyType(dict(metadata.hints)))
        task_id = metadata.task_id
        with self._lock:
            existing = self._sessions.get(task_id)
            if existing is not None:
                if existing.metadata != metadata:
                    raise TaskNotStarted("task-id-binding-mismatch")
                if existing.observation.reason != "request-post-not-attempted":
                    return existing
            starting = self._starting.get(task_id)
            owner = starting is None
            if starting is None:
                waiter = threading.Event()
                self._starting[task_id] = (metadata, waiter)
            else:
                bound, waiter = starting
                if bound != metadata:
                    raise TaskNotStarted("task-id-binding-mismatch")
        if not owner:
            waiter.wait()
            with self._lock:
                session = self._sessions.get(task_id)
            if session is None:
                raise TaskNotStarted("task-start-failed")
            if session.metadata != metadata:
                raise TaskNotStarted("task-id-binding-mismatch")
            return session
        try:
            session = self._run_task_start(metadata)
            with self._lock:
                self._sessions[task_id] = session
                self.events.append(("task-start-completed", task_id))
            self._queue_metrics()
            return session
        finally:
            with self._lock:
                self._starting.pop(task_id, None)
            waiter.set()

    def register_pr_task_approval(
        self,
        task_id: str,
        *,
        pr_number: int,
        head_sha: str,
        read_intake_approval: Callable[[str], ScopedTaskApproval | None],
        publish_active: Callable[[str, int, bytes], None],
        key: bytes,
    ) -> VerifiedTaskHead:
        """Trusted PR-creation hook: project an existing intake decision, never mint one.

        The trusted host supplies both adapters, not the worker. The publisher
        must atomically check the intake's active decision, then store once
        or confirm identical bytes. It must not restore a revoked record.
        This hook never posts a GitHub comment or changes task authority.
        """
        session = self._session(task_id)
        if self._service.mode.current() is Ckr6Mode.OFF:
            raise TaskApprovalBlocked("ckr6-task-approval-host-disabled")
        try:
            a = read_intake_approval(task_id)
        except (OSError, RuntimeError, ValueError):
            raise TaskApprovalBlocked("ckr6-task-approval-source-unavailable") from None
        if type(a) is not ScopedTaskApproval:
            raise TaskApprovalBlocked("ckr6-task-approval-missing")
        metadata = session.metadata
        if (
            a.task_id != metadata.task_id or a.repository != metadata.repository
            or (a.issue_number,) != metadata.linked_issue_numbers or a.pr_number != pr_number
            or a.first_head_sha != head_sha
        ):
            raise TaskApprovalBlocked("ckr6-task-approval-intake-mismatch")
        record = seal_intake_approval(a, key=key)

        def read_still_active(_repository: str, _pr: int) -> bytes | None:
            return record if read_intake_approval(task_id) == a else None

        binding = bind_current_task_head(
            self._service.transport,
            read_active=read_still_active, key=key,
            repository=metadata.repository, pr_number=pr_number,
            event_head=head_sha, clock=self._service.clock,
        )
        if self._service.mode.current() is Ckr6Mode.OFF:
            raise TaskApprovalBlocked("ckr6-task-approval-host-disabled")
        try:
            publish_active(metadata.repository, pr_number, record)
        except (OSError, RuntimeError, ValueError):
            # Do not retry an uncertain write from here. The protected
            # publisher owns atomicity and authoritative readback.
            raise TaskApprovalBlocked("ckr6-task-approval-publish-unconfirmed") from None
        return binding

    def refresh_pr_request(
        self, metadata: TrustedTaskMetadata, *, pr_number: int, event_head_sha: str,
    ) -> TaskStartObservation:
        """Run from the trusted PR lifecycle after Actions sees the new head.

        The event is only a wake-up: independently read the live PR, require
        agreement with the trusted task's issue, and scope the durable journal
        to this PR and head without creating a worker session.
        """
        metadata.validate()
        if self._service.mode.current() is Ckr6Mode.OFF:
            return TaskStartObservation("disabled")
        issue = _task_issue(metadata)
        if type(pr_number) is not int or pr_number < 1 or (
            type(event_head_sha) is not str or not _HEAD_SHA_RE.fullmatch(event_head_sha)
        ):
            raise ValueError("pr-event-invalid")
        sha = event_head_sha.lower()
        transport = self._service.transport

        def current_binding() -> PullRequestBinding:
            return bind_live_pull_request(
                transport.read_pull(pr_number), repository=metadata.repository,
                pr_number=pr_number, head_sha=sha, issue_number=issue,
            )

        try:
            initial = current_binding()
            observed_at = transport.read_pr_head_observed_at(pr_number, initial.head_ref, sha)
            # GitHub timestamps have second precision and the gate is strict.
            if observed_at is None or int(self._service.clock().timestamp()) <= _parse_github_ts(observed_at).timestamp():
                return TaskStartObservation("pr-head-not-observed")
        except (GitHubTransportError, GitHubIssueCommentReadUnavailable, HttpTransportError, OverflowError, OSError):
            return TaskStartObservation("pr-read-unavailable")
        except ValueError as exc:
            # Only locally defined identity/link codes may cross this boundary.
            code = str(exc)
            return TaskStartObservation(code if code in _PR_BINDING_FAILURES else "pr-read-unavailable")

        task_reference = f"PR #{pr_number}, exact head {sha}. {metadata.task_reference}"
        if _target_pr_numbers(task_reference) != {pr_number} or {
            match.group(0).lower() for match in _HEAD_REFERENCE_RE.finditer(task_reference)
        } != {sha}:
            return TaskStartObservation("pr-request-context-conflict")
        bound = replace(metadata, task_id=f"pr:{pr_number}:{sha}", task_reference=task_reference)

        def verify_current() -> None:
            if self._service.mode.current() is Ckr6Mode.OFF or current_binding() != initial:
                raise ValueError("pr-write-no-longer-eligible")

        def guarded_post(issue_number: int, body: str) -> int:
            return transport.post_pr_request(issue_number, body, verify_current=verify_current)

        try:
            observation = self._run_task_start(bound, post_comment=guarded_post, key_by_task=True).observation
        finally:
            self._queue_metrics()
        try:
            if current_binding() != initial:
                return TaskStartObservation("pr-binding-changed")
        except (GitHubTransportError, ValueError):
            return TaskStartObservation("pr-binding-changed")
        return observation

    def evaluate_authorized_pr_head(
        self, metadata: TrustedTaskMetadata, *,
        protected_state: Any, pr_number: int, head_sha: str,
        approval_key: bytes,
    ):
        """Trusted host-only handoff to canonical CKR6 and independent gate.

        A PR event cannot call this without original authenticated task
        metadata, the protected active-record store and the host-owned key.
        The returned value is evidence, never approval to merge or publish.
        """
        if self._service.mode.current() is Ckr6Mode.OFF:
            raise TaskApprovalBlocked("ckr6-task-approval-host-disabled")
        from .authorized_head_lifecycle import evaluate_authorized_head
        return evaluate_authorized_head(
            host=self, metadata=metadata, store=protected_state,
            transport=self._service.transport, key=approval_key,
            clock=self._service.clock, pr_number=pr_number, head_sha=head_sha,
        )

    def enqueue_ckr6_direct_head(
        self, *, dispatcher: Any, repository: str, pr_number: int,
        issue_number: int, now: int,
    ):
        """Trusted wake only; event fields grant no evaluation authority."""
        if self._service.mode.current() is Ckr6Mode.OFF:
            raise TaskApprovalBlocked("ckr6-task-approval-host-disabled")
        from .autonomous_runner import enqueue_live_pr
        return enqueue_live_pr(
            dispatcher, transport=self._service.transport,
            repository=repository, pr_number=pr_number,
            issue_number=issue_number, now=now,
        )

    def run_ckr6_direct_head_once(
        self, *, dispatcher: Any, protected_state: Any,
        repository: str, pr_number: int, now: int,
        original_metadata: Callable[[str, int], TrustedTaskMetadata],
        approval_key: bytes, receipt_key: bytes, trusted_run_id: str,
        read_trusted_run: Callable[[str], Mapping[str, object]],
        publish_status: Callable[[str, str, str, str], None],
        read_status: Callable[[str, str, str, str], bool],
    ):
        """Explicit trusted-host pump; not a deployed Actions workflow.

        Caller owns host credential isolation, durable queue, independent run
        verification and exact-head status transport. Never accept any of
        those callbacks/keys from an event, PR code, worker or chat.
        """
        if self._service.mode.current() is Ckr6Mode.OFF:
            raise TaskApprovalBlocked("ckr6-task-approval-host-disabled")
        from .autonomous_runner import run_once
        return run_once(
            dispatcher=dispatcher, store=protected_state,
            transport=self._service.transport, repository=repository,
            pr_number=pr_number, now=now,
            original_metadata=original_metadata,
            approval_key=approval_key, receipt_key=receipt_key,
            trusted_run_id=trusted_run_id, clock=self._service.clock,
            read_trusted_run=read_trusted_run,
            publish_status=publish_status, read_status=read_status,
        )

    def _run_task_start(
        self, metadata: TrustedTaskMetadata, *, post_comment: Callable[[int, str], int] | None = None,
        key_by_task: bool = False,
    ) -> TaskSession:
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
                                             clock=service.clock, key_by_task=key_by_task)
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
                read_issue=transport.read_issue, post_comment=post_comment or transport.post_comment,
                read_comment=transport.read_comment, read_comment_page=transport.read_comment_page,
                request_journal=journal, release_unposted=journal.release_unposted,
                now=service.monotonic, wait=service.wait,
                max_polls=service.config.max_polls, poll_spacing_seconds=service.config.poll_spacing_seconds,
                deadline_seconds=service.config.deadline_seconds)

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

    def _require_preflight(self, session: TaskSession) -> None:
        service = self._service
        if not service.config.require_verified_task_preflight:
            return
        if service.mode.current() is not Ckr6Mode.ENFORCE:
            raise TaskNotStarted("task-preflight-not-enforcing")
        obs = session.observation
        result = obs.result
        if (
            obs.reason != "result-consumed"
            or type(obs.request_comment_id) is not int or obs.request_comment_id < 1
            or not isinstance(result, Mapping)
            or result.get("request_comment_id") != obs.request_comment_id
            or result.get("repository") != session.metadata.repository
            or (result.get("issue_number"),) != session.metadata.linked_issue_numbers
            or result.get("operation") != "issue-start"
            or result.get("status") not in ("sufficient", "not-needed")
            or not ckr6_result_admits_boundary(result)
        ):
            raise TaskNotStarted("task-preflight-not-admitted")

    def edit(self, task_id: str, path: str, data: bytes) -> None:
        self._require_preflight(self._session(task_id))
        with self._lock:
            self.events.append(("edit", task_id))
        self._write_file(path, data)

    def run(self, metadata: TrustedTaskMetadata, work: Callable[["TrustedCoderHost", TaskSession], Any]) -> Any:
        """Normal task lifecycle; schedule metrics export after work."""
        try:
            session = self.start_task(metadata)
            self._require_preflight(session)
            try:
                return work(self, session)
            finally:
                # Task failure is a wake, not evidence. Only the protected
                # outcome reader can supply a finding; never pass work output.
                self._record_learning(session.metadata)
        finally:
            self._queue_metrics()

    def _record_learning(self, metadata: TrustedTaskMetadata, *,
                         expected_outcome=None, trusted_no_match=None,
                         trusted_head_proof=None) -> str:
        """Record verified learning using the one intake installed on this host."""
        intake = self._learning_intake
        if intake is None:
            return "learning-intake-unavailable"
        if self._service.mode.current() is Ckr6Mode.OFF:
            return "learning-host-disabled"
        # Use only the host's own consumed task-start receipt to establish
        # a completed knowledge gap. Worker output or a guessed absence cannot
        # turn into evidence, and no-match never authorizes coding or Notion.
        with self._lock:
            session = self._sessions.get(metadata.task_id)
        no_match = (
            session.observation
            if session is not None and session.metadata == metadata
            and session.observation.completed_no_match
            else None
        )
        # The Scheduler route has no ``start_task`` session. Its protected launcher may supply the host-consumed
        # task-start observation instead; the intake rebinds it to repository, issue and a complete no-match.
        if trusted_no_match is not None:
            no_match = trusted_no_match
        # OFF may change during the independently authenticated evidence read.
        # Recheck before staging and before any protected publisher wake.
        status = intake.after_task(
            metadata, trusted_no_match=no_match, trusted_head_proof=trusted_head_proof,
            learning_enabled=lambda: self._service.mode.current() is not Ckr6Mode.OFF,
            expected_outcome=expected_outcome,
        )
        with self._lock:
            self.events.append((status, metadata.task_id))
        return status

    def after_verified_qa(self, metadata: TrustedTaskMetadata, *,
                          expected_outcome=None, trusted_no_match=None,
                          trusted_head_proof=None) -> str:
        """Trusted-launcher QA completion, never a coding or publication grant.

        The launcher supplies the authenticated QA reader when composing the
        host. This does not run coding preflight or start a task. It stages
        candidate evidence only; it cannot publish or activate lessons.
        Workers have no model-gateway RPC method for this entry.
        """
        if type(metadata) is not TrustedTaskMetadata:
            raise TypeError("learning-task-metadata-invalid")
        metadata.validate()
        return self._record_learning(
            metadata, expected_outcome=expected_outcome, trusted_no_match=trusted_no_match,
            trusted_head_proof=trusted_head_proof)

    def _debug_failed_repair(
        self, task_id: str, *, attempt_id: str, prompt_binding: str,
    ):
        """Trusted QA/CI failure -> CKR6 retry retrieval -> verified model guidance.

        Only the protected reader supplies failed-attempt facts. The gateway
        independently rereads that record and the live PR/head before posting
        the CKR6 request and again before model dispatch. The returned model
        output is advisory, never a repository mutation or retry permission.
        """
        session = self._session(task_id)
        self._require_preflight(session)
        service = self._service
        if service.gateway is None or service.mode.current() is not Ckr6Mode.ENFORCE:
            raise WorkerRefused("ckr6-not-enforcing")
        if type(attempt_id) is not str or not attempt_id.strip():
            raise WorkerRefused("failed-attempt-id-invalid")
        if type(prompt_binding) is not str or not prompt_binding.strip():
            raise WorkerRefused("debug-prompt-unbound")
        reader = service.read_verified_failed_attempt
        if reader is None:
            raise WorkerRefused("verified-failed-attempt-reader-missing")
        try:
            failure = reader(attempt_id)
            if type(failure) is not VerifiedDebuggingFailure:
                raise ValueError
            failure.validate()
            meta = session.metadata
            if (
                failure.task_id != task_id
                or failure.attempt_id != attempt_id
                or failure.repository != meta.repository
                or (failure.issue_number,) != meta.linked_issue_numbers
                or failure.task_reference != meta.task_reference
                or dict(failure.hints) != dict(meta.hints)
            ):
                raise ValueError
            request = invocation_for_failure(failure, prompt_binding)
        except Exception:
            raise WorkerRefused("failed-attempt-record-not-verified") from None
        # No direct model/backend call: the canonical gateway independently
        # admits, consumes, rereads and injects the selected lesson text.
        # The public CI entry must never degrade to a diagnosis-only provider
        # call. Only the owner-installed protected Scheduler REPAIR runner
        # receives verified guidance and can mutate a workspace.
        runner = self._trusted_repair_runner
        if runner is None:
            outcome = service.gateway.invoke(request, require_guidance=True)
        else:
            def run_verified_repair(prompt, guidance, admission):
                if admission.attempt_id != attempt_id or reader(attempt_id) != failure:
                    raise WorkerRefused("repair-attempt-superseded-before-launch")
                return runner(failure, prompt, guidance, admission)
            outcome = service.gateway.invoke(
                request, require_guidance=True,
                trusted_repair_runner=run_verified_repair,
            )
        with self._lock:
            self.events.append((
                "debug-guidance-admitted" if outcome.admitted else "debug-guidance-blocked",
                task_id,
            ))
        self._queue_metrics()
        return outcome

    def on_ci_run_completed(
        self, task_id: str, *, pr_number: int, run_id: str,
    ):
        """CI finished -> trusted minimal evidence -> CKR6 before log diagnosis.

        The host needs only the failing job names; it does NOT first inspect
        logs or let Claude form a repair hypothesis. Each run/attempt is bound
        to the current PR head. If a later repair also fails, the new run has
        a new attempt ID and crosses CKR6 again.
        """
        session = self._session(task_id)
        self._require_preflight(session)
        service = self._service
        if service.mode.current() is not Ckr6Mode.ENFORCE or service.gateway is None:
            raise WorkerRefused("ckr6-not-enforcing")
        if service.ci_failure_source is None:
            raise WorkerRefused("ci-evidence-source-not-installed")
        if self._trusted_repair_runner is None:
            raise WorkerRefused("trusted-repair-runner-not-installed")
        try:
            failure = service.ci_failure_source.register(
                session.metadata, pr_number=pr_number, run_id=run_id,
            )
        except Exception:
            raise WorkerRefused("ci-failure-evidence-not-verified") from None
        if failure is None:
            # Missing evidence and non-code failures are not fabricated repairs.
            return None
        return self._debug_failed_repair(
            task_id, attempt_id=failure.attempt_id,
            prompt_binding=(
                "Investigate this current CI failure. First apply the "
                "verified lesson guidance supplied above, then inspect the "
                "failing job logs, reproduce the red test and form a concrete "
                "repair hypothesis. Do not change files or retry CI unless "
                "the original Scheduler repair claim and repair admission "
                "permit it. Retest the scoped fix and report evidence."
            ),
        )

    def _queue_metrics(self) -> None:
        service = self._service
        if service.config.enabled and service.config.metrics_path is not None:
            service.observer.defer_output(service.flush_metrics)

    # ------------------------------------------------------------------ worker
    def spawn_worker(self, task_id: str, argv: Sequence[str], *, prompt_binding: str = "") -> tuple[Any, GatewayRpcServer]:
        """Start an isolated worker whose only capability is the gateway RPC socket."""
        session = self._session(task_id)
        service = self._service
        if service.gateway is None or service.mode.current() is not Ckr6Mode.ENFORCE:
            raise WorkerRefused("ckr6-not-enforcing")
        self._require_preflight(session)
        meta = session.metadata
        if len(meta.linked_issue_numbers) != 1:
            raise WorkerRefused("issue-link-not-unique")
        if type(prompt_binding) is not str or not prompt_binding.strip():
            raise WorkerRefused("one-shot-pilot-prompt-unbound")
        if not service.gateway.guidance_pilot_configured:
            raise WorkerRefused("one-shot-pilot-requires-guidance")
        binding = InvocationRequest(
            invocation_id=f"task:{task_id}", operation="issue-start", repository=meta.repository,
            issue_number=meta.linked_issue_numbers[0], task_reference=meta.task_reference, prompt=prompt_binding,
            **{name: tuple(meta.hints.get(name, ())) for name in HINT_FIELDS})
        binding.validate()
        # The worker cannot supply a request ID. The gateway independently
        # revalidates the owner, exact envelope, thread and fresh result.
        request_id = session.observation.request_comment_id
        if type(request_id) is not int or request_id < 1:
            raise WorkerRefused("task-start-receipt-unavailable")
        server = GatewayRpcServer(
            service.gateway, binding, one_shot_pilot=True, staged_issue_start_id=request_id,
            allow_staged_nonmaterial=(
                service.config.allow_verified_nonmaterial_issue_start
                and session.observation.reason == "result-consumed"
                and session.observation.result is not None
                and session.observation.result.get("status") == "not-needed"
            ),
        )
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

    def _serve(self, server: GatewayRpcServer, sock: socket.socket) -> None:
        try:
            server.serve(sock)
        finally:
            sock.close()
            self._queue_metrics()


def _write_file(path: str, data: bytes) -> None:
    tmp = f"{path}.ckr6-host-{os.getpid()}.tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
