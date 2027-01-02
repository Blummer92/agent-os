"""Reference trusted Coder host: registers CKR6 task start before any edit or worker.

This is the trusted task-init seam. It runs in the trusted host process only.
Ordering is enforced in code, not documentation:

* ``start_task`` reuses its recorded session, except after a proven pre-POST
  failure or when resuming a known pending request without reposting;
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
``enforce`` mode the same observation runs and is a real startup gate: edits,
``run`` work and workers stay blocked (``preflight_verdict`` is ``pending`` or ``blocked``) until
the consumer-verified, correlated task result admits the first substantial
hypothesis (``green``); model access additionally goes through the admitted
gateway. ``require_verified_task_preflight`` also refuses work in every
non-enforcing mode. This gates only this protected runtime: a ChatGPT
connector's own direct GitHub writes are outside it.
"""
from __future__ import annotations

import hashlib
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from ..ckr6_github_bridge import (
    GITHUB_REPOSITORY,
    ckr6_result_admits_boundary,
    is_posted_request,
)
from ..ckr6_model_gateway.contract import HINT_FIELDS, InvocationOutcome, InvocationRequest, canonical_json, sha256_text
from ..ckr6_model_gateway.rpc import GatewayRpcServer
from ..ckr6_model_gateway.supervisor import spawn_isolated_worker
from ..ckr6_github_reader import GitHubIssueCommentReadUnavailable
from ..ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, ISSUE_LINK_AMBIGUOUS, ISSUE_LINK_MISSING, _HEAD_REFERENCE_RE, _HEAD_SHA_RE,
    _linked_issue_from_pr_body, _parse_github_ts, _target_pr_numbers, _trusted_boundary_requests,
    recheck_mutation_boundary, run_gate,
)
from ..ckr6_producer_verification import ProducerUnproven, verify_producer
from ..ckr6_request_composer import ComposeBlocked, compose_request_comment
from ..ckr_guidance_delivery import selection_from_verified_result
from ..ckr6_task_start import TaskStartObservation, observe_task_start
from .debugging import VerifiedDebuggingFailure, invocation_for_failure
from .config import Ckr6Mode
from .github_transport import GitHubTransportError, PullRequestBinding, bind_live_pull_request
from .http import HttpTransportError
from .journal import FileTaskRequestJournal, JournalUnavailable
from .learning import EngineeringLearningIntake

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
    pr_number: int | None = None
    head_sha: str | None = None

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

    def request_body(self) -> str:
        if self.pr_number is None and (_target_pr_numbers(self.task_reference)
                                       or _HEAD_REFERENCE_RE.search(self.task_reference)):
            raise ComposeBlocked("task-pr-binding-required")
        return compose_request_comment(self.issue_start_request(), pr_number=self.pr_number,
                                       head_sha=self.head_sha,
                                       linked_issue_number=_task_issue(self) if self.pr_number is not None else None)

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


@dataclass(frozen=True)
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
        # Session-only producer-provenance receipts, exact-keyed; a restart
        # (new host) re-proves from GitHub. Freshness is never cached.
        self._proven_producer: dict[tuple[object, ...], int] = {}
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
                if (existing.observation.reason not in ("request-post-not-attempted", "result-pending")
                        and self._service.mode.current().rank <= existing.mode.rank):
                    return existing
                # A raised switch (off->observe/enforce, observe->enforce)
                # re-runs task start under the new mode, re-proving the
                # journaled request; a lowered switch never downgrades or
                # replaces the recorded session.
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
            if existing is not None and existing.observation.reason == "result-pending":
                session = self._run_task_start(metadata, resume_id=existing.observation.request_comment_id)
            else:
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
        bound = replace(metadata, task_id=f"pr:{pr_number}:{sha}", task_reference=task_reference,
                        pr_number=pr_number, head_sha=sha)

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

    def _run_task_start(
        self, metadata: TrustedTaskMetadata, *, post_comment: Callable[[int, str], int] | None = None,
        key_by_task: bool = False, resume_id: int | None = None,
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
        if not key_by_task and len(metadata.linked_issue_numbers) == 1:
            try:
                metadata.request_body()
            except (ValueError, TypeError):
                return TaskSession(metadata, mode, TaskStartObservation("request-invalid"), 0, "absent")

        def producer_ready(comment_id: int, created_at: str, body: str, result: Mapping[str, object]) -> bool:
            if (service.clock() - _parse_github_ts(created_at)).total_seconds() >= service.config.deadline_seconds:
                raise ValueError("task-start-deadline-expired")
            issue = _task_issue(metadata)
            try:
                proven = self._verify_producer(issue, comment_id, created_at, body, result)
            except ProducerUnproven as exc:
                if str(exc) == "ckr6-producer-unproven":
                    return False
                raise
            # Seed the exact-keyed receipt _verify_current would otherwise
            # re-prove cold on the first edit. Only the immutable
            # completed-run provenance is cached; every fresh population,
            # freshness, request, PR and mode check still runs per edit,
            # and any key mismatch simply misses and re-proves.
            try:
                cache_key = self._producer_cache_key(
                    metadata.task_id, issue, comment_id, created_at, body, result)
            except (TypeError, ValueError):
                return True  # seeding is an optimization, never a gate
            with self._lock:
                self._proven_producer[cache_key] = proven
            return True

        def observe() -> TaskStartObservation:
            return observe_task_start(
                enabled=True, verified_linked_issues=metadata.linked_issue_numbers, request=request,
                read_issue=transport.read_issue, post_comment=post_comment or transport.post_comment,
                read_comment=transport.read_comment, read_comment_page=transport.read_comment_page,
                request_journal=journal if resume_id is None else None, resume_request_comment_id=resume_id,
                release_unposted=journal.release_unposted,
                producer_ready=producer_ready if mode is Ckr6Mode.ENFORCE and not key_by_task else None,
                now=service.monotonic, wait=service.wait,
                max_polls=service.config.max_polls, poll_spacing_seconds=service.config.poll_spacing_seconds,
                deadline_seconds=service.config.deadline_seconds)

        observation = observe()
        if observation.reason == "request-state-unconfirmed":
            observation = self._recover(metadata, journal, observation, observe)
        body_state = self._journal_state(journal, metadata)
        polls = transport.calls["list_page"] - before
        service.observer.task_start(
            task_id=metadata.task_id, reason=observation.reason, request_comment_id=observation.request_comment_id,
            polls=polls, journal_state=body_state, latency_ms=(time.monotonic() - started) * 1000, mode=mode.value)
        return TaskSession(metadata, mode, observation, polls, body_state)

    def _recover(self, metadata: TrustedTaskMetadata, journal: FileTaskRequestJournal,
                 pending: TaskStartObservation, observe: Callable[[], TaskStartObservation]) -> TaskStartObservation:
        """Crash recovery for a pending claim: adopt an existing request, never post."""

        issue = metadata.linked_issue_numbers[0] if len(metadata.linked_issue_numbers) == 1 else None
        if issue is None:
            return pending
        try:
            body = metadata.request_body()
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
    def _journal_state(journal: FileTaskRequestJournal, metadata: TrustedTaskMetadata) -> str:
        if len(metadata.linked_issue_numbers) != 1:
            return "absent"
        try:
            return journal.state(metadata.linked_issue_numbers[0], metadata.request_body())
        except (ComposeBlocked, ValueError):
            return "absent"

    # ---------------------------------------------------------- edit ordering
    def _session(self, task_id: str) -> TaskSession:
        with self._lock:
            session = self._sessions.get(task_id)
        if session is None:
            raise TaskNotStarted("task-start-required-before-edit")
        return session

    def preflight_verdict(self, task_id: str) -> str:
        """Report CKR6 admission only. No verdict supplies write authority."""
        with self._lock:
            if task_id in self._starting:
                return "pending"
            session = self._sessions.get(task_id)
        if session is None:
            return "blocked"
        if (session.observation.reason == "result-pending" and session.mode is Ckr6Mode.ENFORCE
                and self._service.mode.current() is Ckr6Mode.ENFORCE):
            return "pending"
        try:
            if self._require_preflight(session):
                return "green"
        except TaskNotStarted:
            return "blocked"
        return "disabled" if session.mode is Ckr6Mode.OFF else "observe-only"

    def _require_preflight(self, session: TaskSession) -> bool:
        """Never turn a protected task into advisory work by lowering the switch."""
        service = self._service
        mode = service.mode.current()
        if mode is not Ckr6Mode.ENFORCE:
            if service.config.require_verified_task_preflight or service.config.ceiling is Ckr6Mode.ENFORCE:
                raise TaskNotStarted("task-preflight-not-enforcing")
            return False
        obs = session.observation
        result = obs.result
        if (
            session.mode is not Ckr6Mode.ENFORCE or obs.reason != "result-consumed"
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
        try:
            self._verify_current(session)
        except Exception:
            raise TaskNotStarted("task-preflight-not-admitted") from None
        return True

    def _readmit_session(self, session: TaskSession) -> TaskSession:
        """Re-admit per wake when startup admission is no longer current.

        A failed-repair request supersedes the issue-start request on the
        thread, and a timed-out/insufficient startup result never admitted
        the session at all. Either way the wake does not proceed on stale
        startup currency and is not exempted from it: post a fresh identical
        issue-start request, consume its producer-verified result, and
        require the full preflight on the new session. When startup
        admission is still current this posts nothing.
        """
        try:
            self._require_preflight(session)
            return session
        except TaskNotStarted:
            if self._service.mode.current() is not Ckr6Mode.ENFORCE:
                raise
        meta = session.metadata
        try:
            issue = _task_issue(meta)
            body = meta.request_body()
        except Exception:
            raise TaskNotStarted("task-preflight-not-admitted") from None
        journal = FileTaskRequestJournal(
            self._service.config.journal_dir, task_id=meta.task_id,
            clock=self._service.clock)
        request_id = session.observation.request_comment_id
        if type(request_id) is int and request_id >= 1:
            journal.supersede_recorded(issue, body, request_id)
        fresh = replace(self._run_task_start(meta), workers=session.workers)
        with self._lock:
            self._sessions[meta.task_id] = fresh
            self.events.append(("task-readmitted", meta.task_id))
        self._require_preflight(fresh)
        return fresh

    @staticmethod
    def _producer_cache_key(task_id: str, issue: int, comment_id: int, created_at: str,
                            body: str, result: Mapping[str, object]) -> tuple[object, ...]:
        """The one exact receipt identity, shared by task-start seeding and
        per-edit verification so the two constructions cannot drift."""
        return (
            task_id, issue, "issue", comment_id, created_at,
            sha256_text(body),
            sha256_text(canonical_json(dict(result))),
        )

    def _verify_producer(self, issue: int, comment_id: int, created_at: str, body: str,
                         result: Mapping[str, object],
                         proven_result_comment_id: int | None = None) -> int:
        transport = self._service.transport
        now = self._service.clock()
        return verify_producer(
            transport, transport.gate_reader(), thread=issue, kind="issue", request_id=comment_id,
            request_created=created_at, request_body=body, selector_created=now.isoformat(),
            expected_result=result, now=now,
            proven_result_comment_id=proven_result_comment_id)

    def _verify_current(self, session: TaskSession) -> None:
        """Recheck the exact task, producer and latest owner request at each controlled boundary."""
        service = self._service
        transport = service.transport
        meta, obs = session.metadata, session.observation
        issue = _task_issue(meta)
        pr, sha = meta.pr_number, meta.head_sha
        body = meta.request_body()
        journal = FileTaskRequestJournal(service.config.journal_dir, task_id=meta.task_id)
        if not journal.owns_request(issue, body, obs.request_comment_id):
            raise ValueError("ckr6-verify-journal-not-owned")
        if obs.result["status"] == "sufficient":
            selection_from_verified_result(obs.result)
        request = transport.read_comment(obs.request_comment_id)
        # The producer attests the stored comment, host trailer included.
        posted = request["body"] if is_posted_request(request["body"], body) else body
        # Cache only immutable producer provenance, exact-keyed to this task,
        # request and result; every freshness check below still runs per op.
        cache_key = self._producer_cache_key(
            meta.task_id, issue, obs.request_comment_id, request["created_at"],
            posted, obs.result)
        with self._lock:
            proven = self._proven_producer.get(cache_key)
        try:
            proven = self._verify_producer(
                issue, obs.request_comment_id, request["created_at"], posted, obs.result,
                proven_result_comment_id=proven)
        except BaseException:
            with self._lock:
                self._proven_producer.pop(cache_key, None)
            raise
        with self._lock:
            self._proven_producer[cache_key] = proven
        # Proof downloads can outlive the request or its PR. Recheck both afterwards.
        issue_record = transport.read_issue(issue)
        if (not is_posted_request(request["body"], body) or request["user"].get("id") != DEFAULT_ALLOWED_ACTOR_ID
                or request["user"].get("login") != DEFAULT_ALLOWED_ACTOR or request["updated_at"] != request["created_at"]
                or issue_record.get("number") != issue or "pull_request" in issue_record
                or issue_record.get("state") != "open"):
            raise ValueError("ckr6-verify-request-changed")

        def current_pr() -> PullRequestBinding:
            return bind_live_pull_request(transport.read_pull(pr), repository=meta.repository,
                                          pr_number=pr, head_sha=sha, issue_number=issue)

        binding = current_pr() if pr is not None else None
        fresh = run_gate(reader=transport.gate_reader(), repository=meta.repository, issue_number=issue, pr_number=pr,
                         head_repository=meta.repository, head_branch=binding.head_ref if binding else None,
                         head_sha=sha)
        if (fresh.admitted is not True or fresh.operation != "issue-start"
                or fresh.request_comment_id != obs.request_comment_id or fresh.status != obs.result["status"]
                or transport.read_comment(obs.request_comment_id) != request
                or (binding is not None and current_pr() != binding)):
            raise ValueError("ckr6-verify-gate-changed")
        # Last read before work proceeds: a newer applicable owner request
        # posted after the gate snapshot supersedes this admission.
        if not recheck_mutation_boundary(
                transport.gate_reader(), repository=meta.repository,
                issue_number=issue, pr_number=pr, head_sha=sha, expected=fresh):
            raise ValueError("ckr6-verify-superseded")
        if not service.mode.enforcing():
            raise ValueError("ckr6-verify-not-enforcing")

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
            return work(self, session)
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
            and session.observation.verified_no_match
            else None
        )
        # The Scheduler route has no ``start_task`` session. Its protected launcher may supply the host-consumed
        # task-start observation instead; the intake rebinds it to repository, issue and a complete no-match.
        if trusted_no_match is not None:
            no_match = trusted_no_match
        # OFF may change during the independently authenticated evidence read.
        # Recheck before staging.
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
        _readmitted: bool = False,
    ):
        """Trusted QA/CI failure -> CKR6 retry retrieval -> verified model guidance.

        Only the protected reader supplies failed-attempt facts. The gateway
        independently rereads that record and the live PR/head before posting
        the CKR6 request and again before model dispatch. The returned model
        output is advisory, never a repository mutation or retry permission.
        """
        session = self._session(task_id)
        if not _readmitted:
            try:
                session = self._readmit_session(session)
            except TaskNotStarted:
                return InvocationOutcome(
                    admitted=False, reason="task-preflight-not-admitted",
                    output="", trace=())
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
            # The gateway's replay cache lives in memory. A restarted host
            # must not post a second failed-repair CKR6 request (and spend a
            # second admission) for an attempt whose Scheduler REPAIR stage
            # already ran, so that fact is kept in the durable task journal.
            record = {
                "attempt_id": attempt_id,
                "prompt_sha256": hashlib.sha256(prompt_binding.encode("utf-8")).hexdigest(),
                "reason": "repair-stage-executed",
                "output": "pass",
            }
            try:
                journal = FileTaskRequestJournal(
                    service.config.journal_dir, task_id=task_id, clock=service.clock)
                saved = journal.read_ci_repair(attempt_id)
            except JournalUnavailable:
                raise WorkerRefused("failed-attempt-journal-unavailable") from None
            if saved is not None:
                if saved != record:
                    raise WorkerRefused("failed-attempt-replay-mismatch")
                with self._lock:
                    self.events.append(("debug-guidance-replayed", task_id))
                return InvocationOutcome(
                    admitted=True, reason="repair-stage-executed", output="pass",
                    trace=(), replayed=True)

            def run_verified_repair(prompt, guidance, admission):
                if admission.attempt_id != attempt_id or reader(attempt_id) != failure:
                    raise WorkerRefused("repair-attempt-superseded-before-launch")
                return runner(failure, prompt, guidance, admission)
            outcome = service.gateway.invoke(
                request, require_guidance=True,
                trusted_repair_runner=run_verified_repair,
            )
            if (outcome.admitted is True and outcome.reason == "repair-stage-executed"
                    and outcome.output == "pass"):
                try:
                    journal.record_ci_repair_once(attempt_id, record)
                except JournalUnavailable:
                    # The repair already ran; only a restart replay is lost.
                    with self._lock:
                        self.events.append(("debug-replay-record-failed", task_id))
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
        service = self._service
        # Local installation checks first: a missing runner/source refuses
        # before any network read; preflight still gates CI evidence below.
        if service.mode.current() is not Ckr6Mode.ENFORCE or service.gateway is None:
            raise WorkerRefused("ckr6-not-enforcing")
        if service.ci_failure_source is None:
            raise WorkerRefused("ci-evidence-source-not-installed")
        if self._trusted_repair_runner is None:
            raise WorkerRefused("trusted-repair-runner-not-installed")
        session = self._readmit_session(session)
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
            # Must describe the same limits as the protected Claude launch
            # (coding_worker_claude_scheduler_host.guided_launcher): the
            # worker has no Git, shell or test runner. The next CI run on
            # the published head is the retest.
            _readmitted=True,
            prompt_binding=(
                "Investigate this current CI failure. First apply the "
                "verified lesson guidance supplied above, then diagnose the "
                "failing job from the verified failure facts and repair only "
                "the approved scoped files. Do not use Git, a shell or tests, "
                "retry CI or write outside the workspace; the protected "
                "publisher and the next CI run check the fix. Report evidence."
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
        meta = session.metadata
        if len(meta.linked_issue_numbers) != 1:
            raise WorkerRefused("issue-link-not-unique")
        self._require_preflight(session)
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
            try:
                journal = FileTaskRequestJournal(service.config.journal_dir, task_id=task_id, clock=service.clock)
                reserved = journal.reserve_startup_worker(request_id)
            except (JournalUnavailable, OSError):
                raise WorkerRefused("task-start-receipt-unavailable") from None
            if not reserved:
                raise WorkerRefused("startup-worker-already-claimed")
            if not service.mode.enforcing():
                # Proven pre-spawn refusal by the reserving caller: release
                # only this call's reservation so a restored enforce mode
                # can still launch once. Release failure stays burned.
                try:
                    journal.release_startup_worker(request_id)
                except (JournalUnavailable, OSError):
                    pass
                raise WorkerRefused("ckr6-not-enforcing")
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
