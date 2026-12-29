"""Bounded trusted host pump for direct CKR6; safe to run after restart.

This is NOT a deployed Actions webhook. Caller must be an authenticated,
preconfigured Agent OS host with original metadata registry, private keys,
protected store, durable queue and independently privileged status writer.
Neither PR payload nor default Actions token may supply these adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

from .autonomous_dispatch import DispatchBlocked, DurableHeadDispatcher
from .github_transport import bind_live_pull_request
from .task_approval import _read_criteria, approval_from_payload
from .autonomous_producer import (
    DirectCkr6Blocked, produce_direct_head,
    decode_direct_receipt as _decode_receipt,
    _canonical, verify_direct_receipt,
)
from .autonomous_aggregate import (
    _CONTEXT, AggregateBlocked, AggregateReceipt, verify_aggregate_receipt, reconcile_aggregate_status,
)

_RETRYABLE = frozenset({
    "ckr6-direct-evaluation-unavailable",
    "ckr6-aggregate-run-unavailable",
    "ckr6-aggregate-publication-unconfirmed",
    "ckr6-aggregate-pending-unconfirmed",
    "ckr6-aggregate-success-unconfirmed",
    "ckr6-dispatch-store-unavailable",
    "ckr6-aggregate-producer-run-failed",
    "ckr6-aggregate-gate-rerun-pending",
    "ckr6-aggregate-gate-run-not-runnable",
})
_SAFE_LOCAL = frozenset({"ckr6-direct-evaluation-unavailable", "ckr6-direct-evaluation-incomplete"})
# The producer run completed unsuccessfully: request a NEW run, never reuse it.
_REPRODUCE = frozenset({"ckr6-aggregate-producer-run-failed"})


class GateRunNotRunnable(RuntimeError):
    """The exact-head gate did not execute a runnable workflow attempt."""


@dataclass(frozen=True, slots=True)
class CycleOutcome:
    state: str
    head_sha: str | None
    attempt: int = 0
    reason: str | None = None


def enqueue_live_pr(
    dispatcher: DurableHeadDispatcher, *, transport: Any,
    repository: str, pr_number: int, issue_number: int, now: int,
) -> CycleOutcome:
    """An event is only a wake-up; ignore its claimed PR head SHA."""
    head = dispatcher.enqueue_current(
        transport=transport, repository=repository, pr_number=pr_number,
        issue_number=issue_number, now=now)
    return CycleOutcome("queued", head)


def verify_completed_head(
    *, dispatcher: DurableHeadDispatcher, store: Any, transport: Any,
    repository: str, pr_number: int, head_sha: str, approval_key: bytes,
    receipt_key: bytes, clock: Callable[[], datetime],
    read_trusted_run: Callable[[str], Mapping[str, object]],
    read_status: Callable[[str, str, str, str], bool],
) -> AggregateReceipt:
    """Trusted read-side observation of the current completed head, never a grant."""
    before = dispatcher.read_latest_completed_receipt(
        repository=repository, pr_number=pr_number, head_sha=head_sha)
    snapshot = store.snapshot(repository, pr_number)
    if snapshot is None or snapshot.latest_accepted_head != head_sha:
        raise AggregateBlocked("ckr6-aggregate-protected-cursor-mismatch")
    receipt = _decode_receipt(before[2])
    proof = verify_aggregate_receipt(
        receipt=receipt, receipt_key=receipt_key,
        approval_key=approval_key, store=store, transport=transport,
        read_trusted_run=read_trusted_run, pr_number=pr_number, head_sha=head_sha, clock=clock)
    try:
        confirmed = read_status(head_sha, _CONTEXT, "success", proof.receipt_digest)
    except Exception:
        raise AggregateBlocked("ckr6-aggregate-publication-unconfirmed") from None
    if confirmed is not True:
        raise AggregateBlocked("ckr6-aggregate-success-unconfirmed")
    if (store.snapshot(repository, pr_number) != snapshot
            or dispatcher.read_latest_completed_receipt(
                repository=repository, pr_number=pr_number, head_sha=head_sha) != before):
        raise AggregateBlocked("ckr6-aggregate-protected-completion-changed")
    # The protected reads above can revalidate the owner over the network.
    # Do not return an earlier head observation as current after those reads.
    try:
        approval = approval_from_payload(receipt.payload["approval"])
        _read_criteria(transport, approval)
        current = bind_live_pull_request(
            transport.read_pull(pr_number), repository=repository,
            pr_number=pr_number, head_sha=head_sha,
            issue_number=approval.issue_number)
        if current != (approval.head_ref, approval.base_ref, approval.base_sha):
            raise ValueError
    except Exception:
        raise AggregateBlocked("ckr6-aggregate-approval-or-head-changed") from None
    # The provider reads above can overlap an independently queued successor.
    # Require the same durable completion after those reads, without another
    # network call or claiming atomicity with the provider's ref.
    if dispatcher.read_latest_completed_receipt(
            repository=repository, pr_number=pr_number, head_sha=head_sha) != before:
        raise AggregateBlocked("ckr6-aggregate-protected-completion-changed")
    return proof


def run_once(
    *, dispatcher: DurableHeadDispatcher, store: Any, transport: Any,
    repository: str, pr_number: int, now: int,
    original_metadata: Callable[[str, int], Any],
    approval_key: bytes, receipt_key: bytes,
    trusted_run_id: str, clock: Callable[[], datetime],
    read_trusted_run: Callable[[str], Mapping[str, object]],
    publish_status: Callable[[str, str, str, str], None],
    read_status: Callable[[str, str, str, str], bool],
    stage: str | None = None,
    on_produced: Callable[[bytes], None] | None = None,
    lease_seconds: int = 120,
    max_attempts: int = 6,
    after_publish: Callable[[str], None] | None = None,
) -> CycleOutcome:
    """One durable step; call again on a new event or scheduled recovery.

    Production and publication are separate invocations: the independent
    consumer must observe a *completed* provider-owned producer run and
    authenticated artifact. An in-flight run can never certify itself.
    ``stage`` pins the step to ``produce`` (producer workflow) or ``publish``
    (host aggregate). ``on_produced`` receives the durably stored receipt so the
    producer run can attach exactly those bytes as its artifact.
    ``after_publish`` asks the existing required checks to re-read the accepted
    head; until it succeeds the head stays queued for another attempt.
    """
    claim = dispatcher.claim(repository=repository, pr_number=pr_number, now=now,
                             lease_seconds=lease_seconds, max_attempts=max_attempts,
                             stage=stage)
    if claim is None:
        return CycleOutcome("idle", None)
    try:
        if claim.stage == "produce":
            metadata = original_metadata(repository, pr_number)
            receipt = produce_direct_head(
                store=store, transport=transport, approval_key=approval_key,
                receipt_key=receipt_key, original_metadata=metadata,
                pr_number=pr_number, event_head=claim.head_sha,
                run_id=trusted_run_id, issued_at=clock(), clock=clock)
            encoded = _canonical({"payload": dict(receipt.payload), "mac": receipt.mac})
            dispatcher.produced(claim, encoded)
            if on_produced is not None:
                on_produced(encoded)
            return CycleOutcome("awaiting-independent-aggregate", claim.head_sha, claim.attempt)
        receipt = _decode_receipt(claim.receipt)
        verify_direct_receipt(receipt, receipt_key=receipt_key)
        verified = verify_aggregate_receipt(
            receipt=receipt, receipt_key=receipt_key, approval_key=approval_key,
            store=store, transport=transport, read_trusted_run=read_trusted_run,
            pr_number=pr_number, head_sha=claim.head_sha, clock=clock)
        reconcile_aggregate_status(
            verified=verified, receipt=receipt, receipt_key=receipt_key,
            approval_key=approval_key, store=store, transport=transport,
            read_trusted_run=read_trusted_run, clock=clock,
            publish_status=publish_status, read_status=read_status,
            cursor_fence=lambda: dispatcher.cursor_fence(claim))

        def confirm():
            try:
                snapshot = store.snapshot(repository, pr_number)
                if snapshot is None or snapshot.latest_accepted_head != claim.head_sha:
                    return False
                return read_status(
                    claim.head_sha, _CONTEXT, "success", verified.receipt_digest) is True
            except Exception:
                return False

        def require_current_completion() -> None:
            # A provider status and local cursor are not a proof that the PR
            # still has this head. Reuse the protected verifier outside the
            # dispatcher's write lock at each external-effect boundary.
            if not confirm():
                raise AggregateBlocked("ckr6-aggregate-success-unconfirmed")
            current = verify_aggregate_receipt(
                receipt=receipt, receipt_key=receipt_key, approval_key=approval_key,
                store=store, transport=transport, read_trusted_run=read_trusted_run,
                pr_number=pr_number, head_sha=claim.head_sha, clock=clock)
            if current != verified:
                raise AggregateBlocked("ckr6-aggregate-proof-changed")

        if after_publish is not None:
            require_current_completion()
            try:
                after_publish(claim.head_sha)
            except GateRunNotRunnable:
                raise AggregateBlocked("ckr6-aggregate-gate-run-not-runnable") from None
            except Exception:
                raise AggregateBlocked("ckr6-aggregate-gate-rerun-pending") from None
        require_current_completion()
        dispatcher.completed(claim, verify_published=confirm)
        return CycleOutcome("verified-current-head", claim.head_sha, claim.attempt)
    except (DirectCkr6Blocked, AggregateBlocked, DispatchBlocked) as exc:
        reason = str(exc)
        # Only the recognized local read/evaluation failure may release the
        # produce-stage intent. Unknown outcomes, including crashes, cannot.
        # A refused or unread evaluation signed nothing: a new, bounded run may
        # ask again once the evidence is repaired. It never admits by itself.
        safe_local = (claim.stage == "produce" and reason in _SAFE_LOCAL)
        retry = (reason in _RETRYABLE and claim.stage == "publish") or safe_local
        return _fail(dispatcher, claim, now, reason, retry,
                     discard=retry and claim.stage == "publish" and reason in _REPRODUCE,
                     safe_local=safe_local)
    except Exception:
        return _fail(dispatcher, claim, now, "ckr6-autonomous-unexpected-error", False)


def _fail(dispatcher: DurableHeadDispatcher, claim: Any, now: int, reason: str,
          retry: bool, discard: bool = False,
          safe_local: bool = False) -> CycleOutcome:
    try:
        dispatcher.failed(claim, now=now, retryable=retry, discard_receipt=discard,
                          safe_local_producer_failure=safe_local)
    except DispatchBlocked as exc:
        # A newer generation or head owns this row (lease reclaimed or head
        # superseded). The stale worker stops; it must never overwrite it.
        return CycleOutcome("stale-claim", claim.head_sha, claim.attempt, str(exc))
    return CycleOutcome("retry-pending" if retry else "blocked",
                        claim.head_sha, claim.attempt, reason)
