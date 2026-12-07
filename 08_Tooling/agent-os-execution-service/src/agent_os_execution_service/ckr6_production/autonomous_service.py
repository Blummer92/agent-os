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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from .autonomous_dispatch import DispatchBlocked, DurableHeadDispatcher
from .autonomous_run_evidence import verify_producer_run_artifact
from .autonomous_runner import CycleOutcome, run_once
from .autonomous_wake import WakeBlocked, receive_pr_webhook, reconcile_known_assignments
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


class Ckr6AutonomyService:
    def __init__(
        self, *, transport: Any, status_transport: Any,
        store: ProtectedApprovalState, dispatcher: DurableHeadDispatcher,
        intake: OwnerAuthorizedIntake, approval_key: bytes, receipt_key: bytes,
        clock: Callable[[], datetime], status_writer_login: str,
        produce_lease_seconds: int = 1800, publish_lease_seconds: int = 300,
        max_attempts: int = 10,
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
        self._writer = status_writer_login
        self._produce_lease = produce_lease_seconds
        self._publish_lease = publish_lease_seconds
        self._max_attempts = max_attempts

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
            self.advance(pr, now=now)
        return outcome

    def reconcile(self) -> tuple[ReconcileOutcome, ...]:
        """Provider-polled recovery: enqueue live heads and advance every assignment.

        Safe to run repeatedly (timer/after restart). Each PR is isolated: one
        revoked or broken assignment does not block another.
        """
        now = self._now()
        results = []
        for repository, pr in self._store.active_targets():
            try:
                metadata = self.assignment(repository, pr)
                reconcile_known_assignments(
                    original_assignments=lambda m=metadata: [m],
                    dispatcher=self._dispatcher, transport=self._transport, now=now)
            except (WakeBlocked, ProtectedStateBlocked, TaskApprovalBlocked,
                    DispatchBlocked, ValueError) as exc:
                results.append(ReconcileOutcome(pr, "blocked", None, _reason(exc)))
                continue
            results.append(self.advance(pr, now=now))
        return tuple(results)

    def advance(self, pr_number: int, *, now: int) -> ReconcileOutcome:
        """Route the due stage: produce -> producer workflow, publish -> here."""
        try:
            due = self._dispatcher.due_stage(
                repository=GITHUB_REPOSITORY, pr_number=pr_number, now=now)
            if due is None:
                return ReconcileOutcome(pr_number, "idle")
            head, stage = due
            if stage == "produce":
                self._transport.dispatch_workflow(
                    PRODUCER_WORKFLOW_FILE, ref="main", inputs={"pr_number": str(pr_number)})
                self._dispatcher.mark_dispatched(
                    repository=GITHUB_REPOSITORY, pr_number=pr_number, head_sha=head,
                    until=now + self._produce_lease)
                return ReconcileOutcome(pr_number, "producer-dispatched", head)
            outcome = run_once(
                **self._cycle_args(pr_number, now), stage="publish",
                trusted_run_id="0", lease_seconds=self._publish_lease)
            return ReconcileOutcome(pr_number, outcome.state, outcome.head_sha, outcome.reason)
        except DispatchBlocked as exc:
            return ReconcileOutcome(pr_number, "blocked", None, str(exc))
        except Exception:
            return ReconcileOutcome(pr_number, "retry-pending", None, "ckr6-autonomy-advance-unavailable")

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
    def read_trusted_run(self, run_id: str) -> Mapping[str, object]:
        return verify_producer_run_artifact(
            run_id=run_id, receipt_key=self._receipt_key,
            fetch_provider_run=self._transport.read_workflow_run,
            fetch_run_artifact=lambda rid: self._transport.download_run_artifact(
                rid, name=RECEIPT_ARTIFACT_NAME, member=RECEIPT_ARTIFACT_MEMBER,
                max_bytes=_MAX_RECEIPT),
        )

    def publish_status(self, head: str, context: str, state: str, digest: str) -> None:
        self._status.create_commit_status(
            head, state=state, context=context, description=_STATUS_PREFIX + digest)

    def read_status(self, head: str, context: str, state: str, digest: str) -> bool:
        """Fresh read (read credential) of the newest status for head/context."""
        rows = self._transport.list_commit_statuses(head)
        latest = next((r for r in rows if r.get("context") == context), None)
        creator = latest.get("creator") if latest else None
        return bool(
            latest is not None and latest.get("state") == state
            and latest.get("description") == _STATUS_PREFIX + digest
            and isinstance(creator, Mapping) and creator.get("login") == self._writer
        )


def _event_pr(body: bytes) -> int:
    return int(json.loads(body)["pull_request"]["number"])


def _reason(exc: Exception) -> str:
    text = str(exc)
    return text if text.startswith("ckr6-") else "ckr6-autonomy-blocked"


__all__ = [
    "AssignmentMetadata", "Ckr6AutonomyService", "ReconcileOutcome",
    "PRODUCER_WORKFLOW_FILE", "RECEIPT_ARTIFACT_NAME", "RECEIPT_ARTIFACT_MEMBER",
]
