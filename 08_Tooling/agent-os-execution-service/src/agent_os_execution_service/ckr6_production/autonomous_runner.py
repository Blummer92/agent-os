"""Bounded trusted host pump for direct CKR6; safe to run after restart.

This is NOT a deployed Actions webhook. Caller must be an authenticated,
preconfigured Agent OS host with original metadata registry, private keys,
protected store, durable queue and independently privileged status writer.
Neither PR payload nor default Actions token may supply these adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from typing import Any, Callable, Mapping

from .autonomous_dispatch import DispatchBlocked, DurableHeadDispatcher
from .autonomous_producer import (
    DirectCkr6Blocked, DirectCkr6Receipt, produce_direct_head,
    _canonical, verify_direct_receipt,
)
from .autonomous_aggregate import (
    AggregateBlocked, verify_aggregate_receipt, reconcile_aggregate_status,
)

_RETRYABLE = frozenset({
    "ckr6-direct-evaluation-unavailable",
    "ckr6-aggregate-run-unavailable",
    "ckr6-aggregate-publication-unconfirmed",
    "ckr6-aggregate-pending-unconfirmed",
    "ckr6-aggregate-success-unconfirmed",
    "ckr6-dispatch-store-unavailable",
})
_MAX_RECEIPT_BYTES = 70000


@dataclass(frozen=True, slots=True)
class CycleOutcome:
    state: str
    head_sha: str | None
    attempt: int = 0
    reason: str | None = None


def _decode_receipt(source: bytes) -> DirectCkr6Receipt:
    if type(source) is not bytes or not 0 < len(source) <= _MAX_RECEIPT_BYTES:
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")

    def no_duplicate(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("duplicate")
            obj[k] = v
        return obj

    try:
        parsed = json.loads(source, object_pairs_hook=no_duplicate,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(parsed) is not dict or set(parsed) != {"payload", "mac"}
                or _canonical(parsed) != source):
            raise ValueError
    except (ValueError, TypeError, UnicodeError):
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid") from None
    return DirectCkr6Receipt(parsed["payload"], parsed["mac"])


def enqueue_live_pr(
    dispatcher: DurableHeadDispatcher, *, transport: Any,
    repository: str, pr_number: int, issue_number: int, now: int,
) -> CycleOutcome:
    """An event is only a wake-up; ignore its claimed PR head SHA."""
    head = dispatcher.enqueue_current(
        transport=transport, repository=repository, pr_number=pr_number,
        issue_number=issue_number, now=now)
    return CycleOutcome("queued", head)


def run_once(
    *, dispatcher: DurableHeadDispatcher, store: Any, transport: Any,
    repository: str, pr_number: int, now: int,
    original_metadata: Callable[[str, int], Any],
    approval_key: bytes, receipt_key: bytes,
    trusted_run_id: str, clock: Callable[[], datetime],
    read_trusted_run: Callable[[str], Mapping[str, object]],
    publish_status: Callable[[str, str, str, str], None],
    read_status: Callable[[str, str, str, str], bool],
) -> CycleOutcome:
    """One durable step; call again on a new event or scheduled recovery.

    Production and publication are separate invocations: the independent
    consumer must observe a *completed* provider-owned producer run and
    authenticated artifact. An in-flight run can never certify itself.
    """
    claim = dispatcher.claim(repository=repository, pr_number=pr_number, now=now)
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
            publish_status=publish_status, read_status=read_status)

        def confirm():
            try:
                from .autonomous_aggregate import _CONTEXT
                snapshot = store.snapshot(repository, pr_number)
                if snapshot is None or snapshot.latest_accepted_head != claim.head_sha:
                    return False
                return read_status(
                    claim.head_sha, _CONTEXT, "success", verified.receipt_digest) is True
            except Exception:
                return False

        dispatcher.completed(claim, verify_published=confirm)
        return CycleOutcome("verified-current-head", claim.head_sha, claim.attempt)
    except (DirectCkr6Blocked, AggregateBlocked, DispatchBlocked) as exc:
        reason = str(exc)
        retry = reason in _RETRYABLE
        dispatcher.failed(claim, now=now, retryable=retry)
        return CycleOutcome("retry-pending" if retry else "blocked",
                            claim.head_sha, claim.attempt, reason)
    except Exception:
        dispatcher.failed(claim, now=now, retryable=False)
        return CycleOutcome("blocked", claim.head_sha, claim.attempt,
                            "ckr6-autonomous-unexpected-error")
