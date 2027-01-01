"""Composition of the direct CKR6 lifecycle for ONE original owner authorization.

Every responsibility keeps its existing owner; this module only connects them:

==========================  =================================================
original authority          ``execution_authorization_source`` (owner record),
                            via ``OwnerAuthorizedIntake``
protected grant / cursor    ``ProtectedApprovalState`` (SQLite, host-private)
head detection              ``autonomous_wake`` (webhook) and ``reconcile``
                            (provider poll); event SHAs are never trusted
durable head work           ``DurableHeadDispatcher``
CKR6 evaluation             ``autonomous_producer`` -> canonical bridge engine
producer evidence           GitHub Actions run of the default-branch producer
                            workflow + its signed receipt artifact
independent aggregate       ``autonomous_aggregate`` + ``autonomous_run_evidence``
exact-head status           ``GitHubRestTransport`` commit status (writer
                            credential separate from the read credential)
==========================  =================================================

Two processes use it. The trusted host runs ``register``, ``receive_webhook``
and ``reconcile``; the default-branch producer workflow (on the trusted runner)
runs ``produce``. Neither path posts an owner command or CKR6 request comment.
Nothing here creates merge, closure, workflow, or branch-protection authority.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from .autonomous_aggregate import _CONTEXT, AggregateReceipt
from .autonomous_dispatch import DispatchBlocked, DurableHeadDispatcher
from .autonomous_run_evidence import require_run_on_main, verify_producer_run_artifact
from .autonomous_runner import CycleOutcome, run_once, verify_completed_head
from .autonomous_wake import WakeBlocked, receive_pr_webhook, reconcile_known_assignments
from .ci_failure_source import REQUIRED_VALIDATION_JOBS as _REQUIRED_VALIDATION_JOBS
from .owner_authorization import OwnerAuthorizedIntake
from .protected_state import ProtectedApprovalState, ProtectedStateBlocked
from .task_approval import (
    ScopedTaskApproval, TaskApprovalBlocked, VerifiedTaskHead, _open_record,
    bind_current_task_head, seal_intake_approval,
)

PRODUCER_WORKFLOW_FILE = "agent-os-ckr6-autonomous-producer.yml"
RECEIPT_ARTIFACT_NAME = "ckr6-direct-receipt"
RECEIPT_ARTIFACT_MEMBER = "receipt.json"
_MAX_RECEIPT = 70000
_STATUS_PREFIX = "ckr6 receipt sha256:"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
VALIDATION_WORKFLOW_FILE = "agent-os-validation.yml"
# This file now contains independent technical QA; it is NOT the retired gate.
TECHNICAL_QA_WORKFLOW_FILE = "agent-os-ckr6-mutation-gate.yml"
_TECHNICAL_QA_JOBS = frozenset({
    "CKR6 exact-ID full-suite baseline comparison",
    "CKR6 focused independent QA (exact head)",
})
# _REQUIRED_VALIDATION_JOBS is shared with repair registration
# (ci_failure_source): a failure named here must be one prepare-repair can
# register.
# Completion states that report on a published head, which validation must not contradict.
_PUBLISHED_HEAD_STATES = frozenset({"qa-pending", "learning-pending", "awaiting-governed-merge"})
# Only the owner's own decision withdraws a published result. An unreadable or
# incomplete source blocks new work without rewriting what was already verified.
_WITHDRAWN = frozenset({
    "ckr6-owner-authorization-authorization-revoked",
    "ckr6-owner-authorization-authorization-superseded",
    # A newer owner record for the same task with different content.
    "ckr6-owner-authorization-binding-mismatch",
})


def _continuation_reason(error: Exception) -> str:
    """Name a refused launch or a blocked worker; everything else stays unconfirmed."""
    text = str(error)
    if isinstance(error, ValueError) and text.startswith(
            ("ckr6-guidance-launch-refused: ", "ckr6-coding-worker-blocked: ")):
        return text
    return "ckr6-autonomy-coding-continuation-unconfirmed"


def producer_run_title(pr_number: int) -> str:
    """Must equal the producer workflow's ``run-name``."""
    return f"ckr6-direct pr-{pr_number}"


@dataclass(frozen=True, slots=True)
class AssignmentMetadata:
    """Projection of the protected owner-authorized approval; never event data."""

    task_id: str
    repository: str
    pr_number: int
    linked_issue_numbers: tuple[int, ...]
    task_reference: str
    hints: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def validate(self) -> None:
        if (self.repository != GITHUB_REPOSITORY or type(self.pr_number) is not int
                or self.pr_number < 1 or type(self.linked_issue_numbers) is not tuple
                or len(self.linked_issue_numbers) != 1
                or type(self.linked_issue_numbers[0]) is not int
                or self.linked_issue_numbers[0] < 1
                or type(self.task_reference) is not str or not self.task_reference):
            raise ValueError("ckr6-assignment-invalid")


@dataclass(frozen=True, slots=True)
class ReconcileOutcome:
    pr_number: int
    state: str
    head_sha: str | None = None
    reason: str | None = None


class ReconcileInventoryIncomplete(Exception):
    """A failed sweep with the outcomes already observed before the read failed."""

    def __init__(self, outcomes: tuple[ReconcileOutcome, ...], reason: str) -> None:
        super().__init__(reason)
        self.outcomes = outcomes
        self.reason = reason


class Ckr6AutonomyService:
    def __init__(
        self, *, transport: Any, status_transport: Any,
        store: ProtectedApprovalState, dispatcher: DurableHeadDispatcher,
        intake: OwnerAuthorizedIntake, approval_key: bytes, receipt_key: bytes,
        clock: Callable[[], datetime], status_writer_login: str,
        status_writer_id: int | None = None, produce_lease_seconds: int = 1800, publish_lease_seconds: int = 300,
        max_attempts: int = 10,
        on_verified_head: Callable[[AggregateReceipt], bool] | None = None,
        scheduler_claim_ready: Callable[[AggregateReceipt], bool] | None = None,
        on_verified_ci_failure: Callable[[AssignmentMetadata, int, str], bool] | None = None,
    ) -> None:
        if transport is status_transport:
            # The status writer credential must not be the read/verify path.
            raise ValueError("ckr6-autonomy-status-transport-not-separate")
        if type(status_writer_login) is not str or not status_writer_login:
            raise ValueError("ckr6-autonomy-status-writer-invalid")
        self._transport = transport
        self._status = status_transport
        self._store = store
        self._dispatcher = dispatcher
        self._intake = intake
        self._approval_key = approval_key
        self._receipt_key = receipt_key
        self._clock = clock
        if status_writer_id is not None and (
            type(status_writer_id) is not int or status_writer_id <= 0
            or status_writer_id == 41898282
            or not status_writer_login.endswith("[bot]")
            or status_writer_login.casefold() == "github-actions[bot]"
        ):
            raise ValueError("ckr6-autonomy-status-writer-identity-invalid")
        self._writer = status_writer_login
        self._writer_id = status_writer_id
        self._produce_lease = produce_lease_seconds
        self._publish_lease = publish_lease_seconds
        self._max_attempts = max_attempts
        # Host-installed, no PR/event-controlled callback. A recurring host
        # reconcile retries it against the SAME already-completed head; the
        # Scheduler's durable one-use claim prevents a second provider launch.
        if on_verified_head is not None and not callable(on_verified_head):
            raise TypeError("ckr6-autonomy-coding-continuation-invalid")
        if scheduler_claim_ready is not None and not callable(scheduler_claim_ready):
            raise TypeError("ckr6-autonomy-scheduler-claim-guard-invalid")
        # A verified CKR6 receipt is not itself a Scheduler child claim.
        # Without a protected host-supplied exact claim guard, no callback
        # may launch (or reconcile) coding on this head.
        self._scheduler_claim_ready = scheduler_claim_ready
        self._on_verified_head = on_verified_head
        if on_verified_ci_failure is not None and not callable(on_verified_ci_failure):
            raise TypeError("ckr6-ci-debugging-continuation-invalid")
        self._on_verified_ci_failure = on_verified_ci_failure
        self._completion: Any | None = None

    def install_continuation(self, *, on_verified_head: Callable[[AggregateReceipt], bool],
                             scheduler_claim_ready: Callable[[AggregateReceipt], bool],
                             completion: Any | None = None,
                             on_verified_ci_failure: Callable[[AssignmentMetadata, int, str], bool] | None = None) -> None:
        """Install the host's protected continuation ports exactly once.

        The callbacks need this service instance (``verify_coding_head``), so
        a trusted host binds them after construction. Installation confers no
        authority: every callback re-verifies the owner grant, exact head and
        the existing Scheduler claim before acting.
        """
        if (self._on_verified_head is not None or self._scheduler_claim_ready is not None
                or self._completion is not None):
            raise ValueError("ckr6-autonomy-continuation-already-installed")
        if not callable(on_verified_head):
            raise TypeError("ckr6-autonomy-coding-continuation-invalid")
        if not callable(scheduler_claim_ready):
            raise TypeError("ckr6-autonomy-scheduler-claim-guard-invalid")
        if completion is None or not all(
                callable(getattr(completion, name, None)) for name in ("after_coding", "terminal")):
            raise TypeError("ckr6-autonomy-completion-invalid")
        if on_verified_ci_failure is not None and not callable(on_verified_ci_failure):
            raise TypeError("ckr6-ci-debugging-continuation-invalid")
        if self._on_verified_ci_failure is not None:
            raise ValueError("ckr6-ci-debugging-already-installed")
        self._scheduler_claim_ready = scheduler_claim_ready
        self._on_verified_head = on_verified_head
        self._on_verified_ci_failure = on_verified_ci_failure
        self._completion = completion

    # ------------------------------------------------------- original grant
    def register(self, proposal: ScopedTaskApproval) -> VerifiedTaskHead:
        """Install the protected approval ONLY when the owner record authorizes it.

        Proposal content comes from the trusted host's task record; it confers
        nothing until ``OwnerAuthorizedIntake`` finds the owner's current record.
        """
        approval = self._intake.read_intake_approval(proposal)
        record = seal_intake_approval(approval, key=self._approval_key)
        binding = bind_current_task_head(
            self._transport, read_active=lambda _r, _p: record, key=self._approval_key,
            repository=approval.repository, pr_number=approval.pr_number,
            event_head=approval.first_head_sha, clock=self._clock,
        )
        self._store.publish_active(approval.repository, approval.pr_number, record)
        return binding

    def reconcile_owner_intake(self, proposal: ScopedTaskApproval) -> str:
        """Adopt a host-scoped task only after the existing owner source approves it.

        The proposal comes from the trusted host registry, never issue text.
        New tasks use register(), which re-verifies the owner before storing.
        Existing tasks use snapshot(), which independently rechecks owner
        currentness and must match the exact original sealed approval.
        No comment, worker or new authority is created. reconcile() owns
        the subsequent durable per-head progression.
        """
        if type(proposal) is not ScopedTaskApproval:
            raise TaskApprovalBlocked("ckr6-task-approval-invalid")
        existing = self._store.snapshot(proposal.repository, proposal.pr_number)
        if existing is None:
            self.register(proposal)
            return "registered"
        if _open_record(existing.record, self._approval_key) != proposal:
            raise TaskApprovalBlocked("ckr6-autonomy-intake-conflict")
        return "already-registered"

    def _approval(self, repository: str, pr_number: int) -> ScopedTaskApproval:
        snapshot = self._store.snapshot(repository, pr_number)
        if snapshot is None:
            raise ProtectedStateBlocked("ckr6-protected-approval-missing")
        return _open_record(snapshot.record, self._approval_key)

    def assignment(self, repository: str, pr_number: int) -> AssignmentMetadata:
        a = self._approval(repository, pr_number)
        return AssignmentMetadata(
            task_id=a.task_id, repository=a.repository, pr_number=a.pr_number,
            linked_issue_numbers=(a.issue_number,),
            task_reference=(f"Complete the original owner-authorized engineering "
                            f"assignment {a.task_id} for issue #{a.issue_number}"),
        )

    # ------------------------------------------------------ head detection
    def _now(self) -> int:
        return int(self._clock().timestamp())

    def receive_webhook(self, *, body: bytes, signature: str, webhook_secret: bytes) -> CycleOutcome:
        now = self._now()
        outcome = receive_pr_webhook(
            body=body, signature=signature, webhook_secret=webhook_secret,
            original_assignment=self.assignment, dispatcher=self._dispatcher,
            transport=self._transport, now=now,
        )
        if outcome.state == "queued":
            pr = _event_pr(body)
            advanced = self.advance(pr, now=now)
            if advanced.state not in ("idle", "producer-dispatched"):
                return CycleOutcome(advanced.state, advanced.head_sha or outcome.head_sha,
                                    reason=advanced.reason)
        return outcome

    def reconcile(self) -> tuple[ReconcileOutcome, ...]:
        """Provider-polled recovery: enqueue live heads and advance every assignment.

        Safe to run repeatedly (timer/after restart). Each PR is isolated: one
        revoked or broken assignment does not block another.
        """
        now = self._now()
        results = []
        seen: set[tuple[str, int]] = set()
        # Enumerate approvals first, then durable queue orphans. Inventory
        # never substitutes for the per-target approval and dispatch fences.
        inventories = (
            (self._store.active_targets_page, "ckr6-approval-inventory-unavailable"),
            (self._dispatcher.active_targets_page, "ckr6-dispatch-inventory-unavailable"),
        )
        for read_page, reason in inventories:
            cursor = None
            while True:
                try:
                    page, cursor = read_page(after=cursor)
                except (ProtectedStateBlocked, DispatchBlocked):
                    if not results:
                        raise
                    raise ReconcileInventoryIncomplete(tuple(results), reason) from None
                for repository, pr in page:
                    if (repository, pr) not in seen:
                        seen.add((repository, pr))
                        results.append(self._reconcile_target(repository, pr, now))
                if cursor is None:
                    break
        return tuple(results)

    def reconcile_registered_pr(self, pr_number: int) -> ReconcileOutcome:
        """Advance only this newly registered, owner-authorized PR head.

        Registration is a protected-store decision, not a webhook. The
        original scoped assignment is reread by _reconcile_target, and the
        existing durable dispatcher does all idempotency, supersession and
        uncertain-dispatch fencing. Other PRs are not touched here.
        """
        if type(pr_number) is not int or pr_number < 1:
            raise ValueError("ckr6-autonomy-pr-invalid")
        return self._reconcile_target(GITHUB_REPOSITORY, pr_number, self._now())

    def _reconcile_target(self, repository: str, pr: int, now: int) -> ReconcileOutcome:
        """Each PR is isolated: one broken assignment never blocks another."""
        try:
            metadata = self.assignment(repository, pr)
            # A verified red CI result must be offered to the *existing*
            # repair path before the completed-coding QA projection can
            # return repair-task-approval-required. The callback itself
            # independently verifies the exact failing attempt and current
            # approved Scheduler REPAIR claim.
            if self._on_verified_ci_failure is not None:
                diagnosed = self._maybe_debug_failed_ci(metadata, pr)
                if diagnosed is not None:
                    return diagnosed
            if self._completion is not None:
                terminal = self._terminal_step(metadata, pr)
                if terminal is not None:
                    return terminal
            reconcile_known_assignments(
                original_assignments=lambda m=metadata: [m],
                dispatcher=self._dispatcher, transport=self._transport, now=now)
        except (WakeBlocked, ProtectedStateBlocked, TaskApprovalBlocked,
                DispatchBlocked, ValueError) as exc:
            return (self._withdraw_if_revoked(repository, pr)
                    or ReconcileOutcome(pr, "blocked", None, _reason(exc)))
        except Exception:
            return ReconcileOutcome(pr, "retry-pending", None, "ckr6-autonomy-reconcile-unavailable")
        return self.advance(pr, now=now)

    def _maybe_debug_failed_ci(self, metadata: AssignmentMetadata, pr: int) -> ReconcileOutcome | None:
        """Reuse the protected reconciliation wake for real CI failures.

        Never inspect CI logs here. The separately installed protected Coder
        callback must independently validate run/jobs and obtain CKR6 guidance
        before it resumes the existing Scheduler repair claim.
        """
        try:
            pull = self._transport.read_pull(pr)
            head = pull["head"]["sha"]
            run = self._latest_run(pull, VALIDATION_WORKFLOW_FILE)
            if (run is None or run.get("status") != "completed"
                    or run.get("conclusion") != "failure"
                    or run.get("head_sha") != head
                    or type(run.get("id")) is not int):
                return None
            # An old CI result or webhook cannot independently launch coding.
            # On a NEW repair head, the canonical producer may not yet have
            # published its CKR6 evidence. Let the existing dispatcher
            # reconcile/produce that head before trying this callback again;
            # returning "pending" here would starve advance() forever.
            try:
                self.verify_coding_head(pr, head)
            except Exception:
                return None
            self._current_binding(pr, head)
            accepted = self._on_verified_ci_failure(metadata, pr, str(run["id"]))
            if accepted is True:
                # A settled Claude REPAIR task is not a published patch or
                # passing CI. The independent scoped publisher and the
                # existing current-head validation watcher own those stages.
                return ReconcileOutcome(pr, "ci-repair-output-awaiting-publication", head)
            return None  # e.g. only the governance gate failed, not code.
        except Exception as exc:
            text = str(exc)
            return ReconcileOutcome(
                pr, "ci-debugging-pending", None,
                text if text.startswith("ckr6-repair-") else "ckr6-ci-debugging-unverified")

    def _terminal_step(self, metadata: AssignmentMetadata, pr: int) -> ReconcileOutcome | None:
        """Closed PR: derive the terminal state; retire only a terminal record."""
        pull = self._transport.read_pull(pr)
        if pull.get("state") == "open":
            return None
        step = self._completion.terminal(metadata, pull)
        if step is None:
            return None
        if step.terminal is not None:
            # Audit first (at-least-once, same terminal_id), then exactly-once
            # retirement. A crash between them is re-derived next tick.
            self._store.retire(GITHUB_REPOSITORY, pr,
                               merge_commit=step.terminal["merge_commit"],
                               terminal_id=step.terminal["terminal_id"])
        return ReconcileOutcome(pr, step.state, step.head_sha, step.reason)

    def _completed_coding(self, pr_number: int, proof: AggregateReceipt) -> ReconcileOutcome | None:
        """A settled coding stage continues to QA, never back into coding."""
        if self._completion is None:
            return None
        step = self._completion.after_coding(self.assignment(GITHUB_REPOSITORY, pr_number), proof)
        if step is None:
            return None
        outcome = ReconcileOutcome(pr_number, step.state, step.head_sha, step.reason)
        if step.state not in _PUBLISHED_HEAD_STATES:
            return outcome
        validation = self._unvalidated_head(pr_number, outcome)
        if validation is not None:
            return validation
        if step.state == "awaiting-governed-merge":
            # Technical CI never substitutes for protected signed QA.
            return self._technical_qa_result(pr_number, outcome) or outcome
        return outcome

    def _unvalidated_head(self, pr_number: int, outcome: ReconcileOutcome) -> ReconcileOutcome | None:
        """Name failed or unfinished validation of the published head; None changes nothing.

        QA is a separate signed verdict: it does not report a red test run, and
        a QA pass must not present one as ready. No run is not a failure, because
        validation does not run on every head. Nothing is rerun or repaired
        here; a repair needs its own approval.
        """
        pull = self._transport.read_pull(pr_number)
        if pull["head"]["sha"] != outcome.head_sha:
            # Superseded: the published-head state must not stand for a head
            # that is no longer current, whatever its validation said.
            return ReconcileOutcome(pr_number, "validation-pending", outcome.head_sha,
                                    "ckr6-head-superseded")
        run = self._latest_run(pull, VALIDATION_WORKFLOW_FILE)
        if run is None or run.get("conclusion") == "success":
            return None
        if run.get("status") != "completed":
            return (ReconcileOutcome(pr_number, "validation-pending", outcome.head_sha)
                    if outcome.state == "awaiting-governed-merge" else None)
        jobs = self._transport.list_run_jobs(str(run["id"]))
        required = [job.get("conclusion") for job in jobs
                    if job.get("name") in _REQUIRED_VALIDATION_JOBS]
        # Only the gate or an advisory job failed: validation itself passed.
        # That needs a required job that actually succeeded; a run whose
        # required jobs are absent or all skipped checked nothing, exactly
        # like a run that failed without any job (a broken workflow file).
        # A cancelled or timed-out run is never that exemption: it did not
        # finish validating, whatever its finished jobs say.
        if run.get("conclusion") == "failure" and "success" in required and all(
                conclusion in ("success", "skipped") for conclusion in required):
            return None
        return ReconcileOutcome(pr_number, "validation-failed", outcome.head_sha,
                                f"ckr6-validation-run-failed: {run['id']}")

    def _technical_qa_result(self, pr_number: int, outcome: ReconcileOutcome) -> ReconcileOutcome | None:
        """Consume retained exact-head CI before reporting governed merge handoff.

        GitHub Actions checks are technical evidence only. They cannot sign a
        QA verdict, authorize learning, or replace the protected QA reader.
        """
        head = outcome.head_sha
        pull = self._transport.read_pull(pr_number)
        if pull["head"]["sha"] != head:
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, "ckr6-qa-head-superseded")
        run = self._latest_run(pull, TECHNICAL_QA_WORKFLOW_FILE)
        if run is None:
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, "ckr6-qa-run-missing")
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if (type(run_id) is not int or run_id < 1
                or type(attempt) is not int or attempt < 1):
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, "ckr6-qa-run-unverified")
        if run.get("status") != "completed":
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, f"ckr6-qa-run-pending: {run_id}")
        if run.get("conclusion") != "success":
            return ReconcileOutcome(pr_number, "technical-qa-failed", head, f"ckr6-qa-run-failed: {run_id}")
        jobs = self._transport.list_run_jobs(str(run_id), attempt=attempt)
        matched = {name: [job for job in jobs if job.get("name") == name]
                   for name in _TECHNICAL_QA_JOBS}
        if (any(len(rows) != 1 for rows in matched.values())
                or any(row.get("status") != "completed"
                       or row.get("conclusion") != "success"
                       or row.get("run_attempt") != attempt
                       for rows in matched.values() for row in rows)):
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, f"ckr6-qa-jobs-unverified: {run_id}")
        # A head move or run rerun during observation invalidates this read.
        if (self._transport.read_pull(pr_number)["head"]["sha"] != head
                or self._latest_run(pull, TECHNICAL_QA_WORKFLOW_FILE) != run):
            return ReconcileOutcome(pr_number, "technical-qa-pending", head, "ckr6-qa-evidence-changed")
        return None

    def _current_binding(self, pr_number: int, head: str) -> VerifiedTaskHead:
        """Recheck the protected approval and exact-current issue, PR and scope."""
        return self._store.bind_current_head(
            self._transport, repository=GITHUB_REPOSITORY, pr_number=pr_number,
            event_head=head, key=self._approval_key, clock=self._clock,
        )

    def _continue_coding(self, proof: AggregateReceipt) -> None:
        """Require a current protected Scheduler claim before any host callback."""
        if (self._scheduler_claim_ready is None
                or self._scheduler_claim_ready(proof) is not True):
            raise DispatchBlocked("ckr6-autonomy-scheduler-claim-unconfirmed")
        if self._on_verified_head is None or self._on_verified_head(proof) is not True:
            raise RuntimeError("coding-continuation-not-acknowledged")

    def _resume_verified_coding(
        self, pr_number: int, proof: AggregateReceipt, *, head: str,
    ) -> ReconcileOutcome | None:
        """Complete or continue an already-verified head, without new admission.

        Both restart reconciliation and post-publish reconciliation use this
        same post-proof path. Their distinct evidence reacquisition and
        successful return states remain in ``advance``. Returning None means
        that the existing host callback acknowledged continuation, not that
        a Scheduler claim or coding worker was created here.
        """
        try:
            completed = self._completed_coding(pr_number, proof)
        except Exception:
            return ReconcileOutcome(
                pr_number, "completion-pending", head,
                "ckr6-autonomy-completion-unconfirmed")
        if completed is not None:
            return completed
        try:
            self._continue_coding(proof)
        except Exception as exc:
            return ReconcileOutcome(
                pr_number, "coding-continuation-pending", head,
                _continuation_reason(exc))
        return None

    def advance(self, pr_number: int, *, now: int) -> ReconcileOutcome:
        """Route the due stage: produce -> producer workflow, publish -> here."""
        try:
            due = self._dispatcher.due_stage(
                repository=GITHUB_REPOSITORY, pr_number=pr_number, now=now)
            if due is None:
                # A host restart can occur after CKR6 completion but before
                # downstream coding starts. Re-verify the live current head and
                # wake the EXISTING owner-approved Scheduler claim. The
                # callback must be idempotent and must not create approvals.
                if self._on_verified_head is None:
                    return ReconcileOutcome(pr_number, "idle")
                try:
                    current = self._transport.read_pull(pr_number)["head"]["sha"]
                    proof = self.verify_coding_head(pr_number, current)[0]
                except Exception:
                    return (self._withdraw_if_revoked(GITHUB_REPOSITORY, pr_number)
                            or ReconcileOutcome(pr_number, "idle"))
                resumed = self._resume_verified_coding(pr_number, proof, head=current)
                if resumed is not None:
                    return resumed
                return ReconcileOutcome(pr_number, "coding-continuation-reconciled", current)
            head, stage = due
            self._require_status_identity()
            if stage == "produce":
                before = self._current_binding(pr_number, head)
                reservation = self._dispatcher.record_dispatch(
                    repository=GITHUB_REPOSITORY, pr_number=pr_number, head_sha=head,
                    now=now, until=now + self._produce_lease, max_dispatches=self._max_attempts)
                try:
                    self._status.create_commit_status(
                        head, state="pending", context=_CONTEXT,
                        description="ckr6 evaluation required")
                    if self._current_binding(pr_number, head) != before:
                        raise DispatchBlocked("ckr6-autonomy-dispatch-binding-changed")
                except Exception:
                    # We did not invoke dispatch. Release only this original
                    # still-current reservation, never an ambiguous invocation.
                    self._dispatcher._release_undispatched(reservation, now=now)
                    raise
                self._transport.dispatch_workflow(
                    PRODUCER_WORKFLOW_FILE, ref="main", inputs={"pr_number": str(pr_number)})
                return ReconcileOutcome(pr_number, "producer-dispatched", head)
            outcome = run_once(
                **self._cycle_args(pr_number, now), stage="publish",
                trusted_run_id="0", lease_seconds=self._publish_lease,
                after_publish=lambda accepted: self._current_binding(pr_number, accepted))
            if (outcome.state == "verified-current-head"
                    and self._on_verified_head is not None):
                try:
                    proof = self.verify_coding_head(pr_number, outcome.head_sha)[0]
                except Exception:
                    return ReconcileOutcome(
                        pr_number, "coding-continuation-pending", outcome.head_sha,
                        "ckr6-autonomy-coding-continuation-unconfirmed")
                resumed = self._resume_verified_coding(
                    pr_number, proof, head=outcome.head_sha)
                if resumed is not None:
                    return resumed
            result = ReconcileOutcome(pr_number, outcome.state, outcome.head_sha, outcome.reason)
            if outcome.state in ("blocked", "retry-pending"):
                return self._withdraw_if_revoked(GITHUB_REPOSITORY, pr_number) or result
            return result
        except (ProtectedStateBlocked, TaskApprovalBlocked) as exc:
            return (self._withdraw_if_revoked(GITHUB_REPOSITORY, pr_number)
                    or ReconcileOutcome(pr_number, "blocked", None, _reason(exc)))
        except DispatchBlocked as exc:
            if str(exc) == "ckr6-dispatch-already-dispatched":
                return ReconcileOutcome(pr_number, "idle")
            return (self._withdraw_if_revoked(GITHUB_REPOSITORY, pr_number)
                    or ReconcileOutcome(pr_number, "blocked", None, str(exc)))
        except Exception:
            return ReconcileOutcome(pr_number, "retry-pending", None, "ckr6-autonomy-advance-unavailable")

    # ------------------------------------------ existing checks and withdrawal
    def _latest_run(self, pull: Mapping[str, object], workflow: str) -> Mapping[str, object] | None:
        listing = self._transport.list_workflow_runs(workflow, {
            "event": "pull_request", "head_sha": pull["head"]["sha"], "per_page": "100"})
        # The listing query is a filter, not proof: a same-head run of
        # another branch or pull request must not mask this PR's result.
        # Verify the fields the query cannot bind before trusting a row.
        def this_pr(run: Mapping[str, object]) -> bool:
            prs = run.get("pull_requests")
            return (run.get("head_sha") == pull["head"]["sha"]
                    and run.get("path") == f".github/workflows/{workflow}"
                    and run.get("event") == "pull_request"
                    and run.get("head_branch") == pull["head"]["ref"]
                    # A missing/empty PR association is not authenticated
                    # evidence, even when the branch and SHA happen to match.
                    and type(pull.get("number")) is int
                    and isinstance(prs, list)
                    and any(isinstance(pr, Mapping)
                            and type(pr.get("number")) is int
                            and pr["number"] == pull["number"]
                            for pr in prs))

        run_id = max((r["id"] for r in listing["workflow_runs"] if this_pr(r)),
                     default=None)
        if run_id is None:
            return None
        # A list result does not authenticate a later live read. Both must
        # identify this PR, head, branch and workflow.
        run = self._transport.read_workflow_run(str(run_id))
        return run if run.get("id") == run_id and this_pr(run) else None

    def _withdraw_if_revoked(self, repository: str, pr_number: int) -> ReconcileOutcome | None:
        """Invalidate published results once the owner revokes the grant.

        The tombstone is written last, so any earlier failure is retried on the
        next pass and a later deletion of the revocation cannot revive the grant.
        """
        try:
            installed = self._store.installed(repository, pr_number)
            if installed is None:
                return None
            try:
                self._intake.require_current(_open_record(installed.record, self._approval_key))
                return None
            except TaskApprovalBlocked as exc:
                reason = str(exc)
            if reason not in _WITHDRAWN:
                return None
            self._require_status_identity()
            pull = self._transport.read_pull(pr_number)
            head = pull["head"]["sha"]
            for sha in {head, installed.latest_accepted_head} - {None}:
                self._status.create_commit_status(
                    sha, state="failure", context=_CONTEXT,
                    description="ckr6 owner authorization withdrawn")
            self._store.revoke(repository, pr_number)
            return ReconcileOutcome(pr_number, "withdrawn", head, reason)
        except Exception:
            return ReconcileOutcome(pr_number, "retry-pending", None, "ckr6-autonomy-withdrawal-incomplete")

    # ------------------------------------------------- producer workflow
    def produce(self, pr_number: int, *, run_id: str,
                write_artifact: Callable[[bytes], None]) -> CycleOutcome:
        """Run inside the default-branch producer workflow; ``run_id`` is GITHUB_RUN_ID."""
        return run_once(
            **self._cycle_args(pr_number, self._now()), stage="produce",
            trusted_run_id=run_id, on_produced=write_artifact,
            lease_seconds=self._produce_lease,
        )

    def _cycle_args(self, pr_number: int, now: int) -> dict[str, Any]:
        return dict(
            dispatcher=self._dispatcher, store=self._store, transport=self._transport,
            repository=GITHUB_REPOSITORY, pr_number=pr_number, now=now,
            original_metadata=self.assignment,
            approval_key=self._approval_key, receipt_key=self._receipt_key,
            clock=self._clock, read_trusted_run=self.read_trusted_run,
            publish_status=self.publish_status, read_status=self.read_status,
            max_attempts=self._max_attempts,
        )

    # ------------------------------------------- independent verification
    def verify_completed(self, pr_number: int, head_sha: str) -> AggregateReceipt:
        """Provide exact-head evidence to the protected host, without publishing."""
        return verify_completed_head(
            dispatcher=self._dispatcher, store=self._store, transport=self._transport,
            repository=GITHUB_REPOSITORY, pr_number=pr_number, head_sha=head_sha,
            approval_key=self._approval_key, receipt_key=self._receipt_key,
            clock=self._clock, read_trusted_run=self.read_trusted_run, read_status=self.read_status)

    def verify_coding_head(self, pr_number: int, head_sha: str
                           ) -> tuple[AggregateReceipt, ScopedTaskApproval]:
        """Protected current-head coding input, never an execution grant.

        A completed producer receipt alone is insufficient: the original owner
        authorization must still be current, and the live scoped PR/criteria
        binding must agree after that independent read. The coding host must
        call this both before acquiring a Scheduler claim and before provider
        invocation. It cannot mint a new task or owner approval.
        """
        from .task_approval import task_approval_identity

        proof = self.verify_completed(pr_number, head_sha)
        approval = self._approval(GITHUB_REPOSITORY, pr_number)
        try:
            self._intake.require_current(approval)
            binding = self._store.bind_current_head(
                self._transport, repository=GITHUB_REPOSITORY,
                pr_number=pr_number, event_head=head_sha,
                key=self._approval_key, clock=self._clock,
            )
            if (binding.approval != approval
                    or binding.task_approval_id != task_approval_identity(approval)
                    or binding.task_approval_id != proof.task_approval_id
                    or binding.issue_number != proof.issue_number
                    or binding.head_sha != proof.head_sha
                    or self.verify_completed(pr_number, head_sha) != proof):
                raise ValueError("current binding changed")
        except Exception:
            raise DispatchBlocked("ckr6-coding-authorization-not-current") from None
        return proof, approval

    def authorized_head(self, pr_number: int) -> dict[str, object] | None:
        """The owner-approved assignment bound to the PR's live head, for QA evidence.

        An open PR needs full coding-head verification. A merged one can no
        longer pass it (the PR and then the issue are closed), so its head must
        be the one this service already accepted, and the owner's grant must
        still be current. Closed without merging, or anything else: ``None``.
        """
        pull = self._transport.read_pull(pr_number)
        head = pull["head"]["sha"]
        if pull.get("state") == "open":
            approval = self.verify_coding_head(pr_number, head)[1]
        else:
            snapshot = self._store.snapshot(GITHUB_REPOSITORY, pr_number)
            if (pull.get("merged") is not True or snapshot is None
                    or snapshot.latest_accepted_head != head):
                return None
            approval = _open_record(snapshot.record, self._approval_key)
        return {"assignment_id": approval.task_id, "repository": approval.repository,
                "issue_number": approval.issue_number, "pr_number": approval.pr_number,
                "head_sha": head}

    def active_pull_requests(self) -> tuple[int, ...]:
        """Every assignment still in the sweep. Being listed authorizes nothing."""
        pulls, cursor = [], None
        while True:
            page, cursor = self._store.active_targets_page(after=cursor)
            pulls.extend(pr for _, pr in page)
            if cursor is None:
                return tuple(pulls)

    def read_trusted_run(self, run_id: str) -> Mapping[str, object]:
        return verify_producer_run_artifact(
            run_id=run_id, receipt_key=self._receipt_key,
            fetch_provider_run=self._transport.read_workflow_run,
            require_main_revision=lambda sha: require_run_on_main(self._transport, sha),
            fetch_run_artifact=lambda rid: self._transport.download_run_artifact(
                rid, name=RECEIPT_ARTIFACT_NAME, member=RECEIPT_ARTIFACT_MEMBER,
                max_bytes=_MAX_RECEIPT),
        )

    def _require_status_identity(self) -> None:
        if self._writer_id is None:
            raise DispatchBlocked("ckr6-autonomy-status-writer-identity-unavailable")

    @staticmethod
    def _valid_status_binding(head: str, context: str, state: str, digest: str) -> bool:
        return (type(head) is str and _SHA.fullmatch(head) is not None
                and type(context) is str and context == _CONTEXT
                and type(state) is str and state in ("pending", "success")
                and type(digest) is str and _DIGEST.fullmatch(digest) is not None)

    def publish_status(self, head: str, context: str, state: str, digest: str) -> None:
        self._require_status_identity()
        if not self._valid_status_binding(head, context, state, digest):
            raise DispatchBlocked("ckr6-autonomy-status-binding-invalid")
        self._status.create_commit_status(
            head, state=state, context=context, description=_STATUS_PREFIX + digest)

    def read_status(self, head: str, context: str, state: str, digest: str) -> bool:
        """Fresh read (read credential) of the newest status for head/context."""
        if self._writer_id is None or not self._valid_status_binding(head, context, state, digest):
            return False
        received = self._transport.list_commit_statuses(head)
        if type(received) not in (tuple, list) or any(not isinstance(r, Mapping) for r in received):
            return False
        rows = [r for r in received if r.get("context") == context]
        ids = [row.get("id") for row in rows]
        if (not rows or any(type(value) is not int or value <= 0 for value in ids)
                or len(set(ids)) != len(ids)):
            return False
        latest = max(rows, key=lambda row: row["id"])
        creator = latest.get("creator")
        return (
            latest.get("state") == state and latest.get("description") == _STATUS_PREFIX + digest
            and isinstance(creator, Mapping) and creator.get("login") == self._writer
            and creator.get("type") == "Bot" and type(creator.get("id")) is int
            and creator["id"] == self._writer_id
        )


def bind_ci_debugging_callback(
    trusted_host: Any, *, refused: Callable[[str], None] | None = None,
) -> Callable[[AssignmentMetadata, int, str], bool]:
    """Connect the existing protected Coder host to autonomous CI reconciliation.

    Only the already-started exact task session can be resumed; this does not
    create an approval, host, worker, selector or Scheduler claim.
    """
    from .host import TrustedCoderHost
    if type(trusted_host) is not TrustedCoderHost:
        raise TypeError("ckr6-ci-debugging-host-untrusted")

    def wake(assignment: AssignmentMetadata, pr_number: int, run_id: str) -> bool:
        if type(assignment) is not AssignmentMetadata or pr_number != assignment.pr_number:
            return False
        try:
            assignment.validate()
            session = trusted_host._session(assignment.task_id)
            meta = session.metadata
            # The original owner-approved task ID, repository and issue are
            # authoritative. Autonomous assignment() generates a separate
            # descriptive task_reference, so comparing that freeform prose
            # against the Coder task's preflight-bound reference would always
            # reject a valid repair. Never use prose as an approval identity.
            meta.validate()
            if (meta.task_id != assignment.task_id
                    or meta.repository != assignment.repository
                    or meta.linked_issue_numbers != assignment.linked_issue_numbers):
                return False
            result = trusted_host.on_ci_run_completed(
                assignment.task_id, pr_number=pr_number, run_id=run_id)
            passed = (result is not None and result.admitted is True
                      and result.reason == "repair-stage-executed"
                      and result.output == "pass")
            if not passed and refused is not None and result is not None:
                refused(f"{result.reason}:{result.output}" if result.output else result.reason)
            return passed
        except Exception as exc:
            if refused is not None:
                refused(str(exc))
            return False

    return wake


def _event_pr(body: bytes) -> int:
    return int(json.loads(body)["pull_request"]["number"])


def _reason(exc: Exception) -> str:
    text = str(exc)
    return text if text.startswith("ckr6-") else "ckr6-autonomy-blocked"


__all__ = [
    "AssignmentMetadata", "Ckr6AutonomyService", "ReconcileOutcome", "ReconcileInventoryIncomplete",
    "PRODUCER_WORKFLOW_FILE", "RECEIPT_ARTIFACT_NAME", "RECEIPT_ARTIFACT_MEMBER",
    "producer_run_title",
]
