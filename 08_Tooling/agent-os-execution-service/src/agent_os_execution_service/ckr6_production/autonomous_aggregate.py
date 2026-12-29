"""Independent exact-head CKR6 aggregate adapter (no implicit hosting).

A receipt MAC proves possession of a dedicated trusted producer key. The
aggregate ALSO requires independently fetched trusted-run evidence and live
grant/head verification. Merely constructing a result object is not proof.
Publishing uses a non-passing pending check before local CAS.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any, Callable, ContextManager, Mapping

from .autonomous_producer import (
    DirectCkr6Blocked, DirectCkr6Receipt, verify_direct_receipt, _canonical,
)
from .github_transport import bind_live_pull_request

_SOURCE = ".github/workflows/agent-os-ckr6-autonomous-producer.yml"
_CONTEXT = "agent-os/ckr6-direct-aggregate"


class AggregateBlocked(ValueError):
    """Finite STOP; does not expose provider errors or secrets."""


class RunEvidenceRejected(ValueError):
    """Provider run/artifact evidence was read and does not match (terminal)."""


class ProducerRunFailed(RuntimeError):
    """The provider reports the producer run COMPLETED without success.

    Distinct from an unavailable/in-progress run so the dispatcher can discard
    the receipt and request a NEW trusted run instead of retrying a dead one.
    """


@dataclass(frozen=True, slots=True)
class AggregateReceipt:
    repository: str
    pr_number: int
    head_sha: str
    producer_run_id: str
    receipt_digest: str
    status: str
    task_approval_id: str
    issue_number: int
    # The selection comes only from the signed producer payload's own result (digest-validated by the receipt
    # verifier). Empty when the result selects nothing or its provenance is not derivable; dispatch then fails
    # closed for a ``sufficient`` result rather than guessing.
    result_digest: str = ""
    selection: tuple[tuple[str, str, str], ...] = ()
    selected_lesson_ids: tuple[str, ...] = ()


def _selection_of(p: Mapping[str, object]) -> tuple[tuple[tuple[str, str, str], ...], tuple[str, ...]]:
    result = p.get("result")
    if not isinstance(result, Mapping) or result.get("status") != "sufficient":
        return (), ()
    items, ids = result.get("selected_lessons"), result.get("selected_lesson_ids")
    if not isinstance(items, list) or not isinstance(ids, list):
        return (), ()
    try:
        selection = tuple((i["lesson_id"], i["source_revision"], i["guidance_sha256"]) for i in items)
    except (KeyError, TypeError):
        return (), ()
    if not all(type(v) is str for t in selection for v in t) or not all(type(v) is str for v in ids):
        return (), ()
    return selection, tuple(ids)


def _verified_run(read_trusted_run: Callable[[str], Mapping[str, object]],
                  receipt: Mapping[str, object]) -> None:
    """Require a provider-owned run on trusted default-branch code.

    read_trusted_run must independently read a provider-owned completed run
    AND verify its attached immutable result artifact digest and candidate SHA.
    It must never trust a producer-supplied JSON assertion or event body.
    No trusted read adapter is deployed by this module.
    """
    try:
        run = read_trusted_run(receipt["producer_run_id"])
    except ProducerRunFailed:
        raise AggregateBlocked("ckr6-aggregate-producer-run-failed") from None
    except RunEvidenceRejected:
        raise AggregateBlocked("ckr6-aggregate-run-untrusted") from None
    except Exception:
        raise AggregateBlocked("ckr6-aggregate-run-unavailable") from None
    if (not isinstance(run, Mapping)
            or run.get("id") != receipt["producer_run_id"]
            or run.get("repository") != receipt["repository"]
            or run.get("workflow_path") != _SOURCE
            or run.get("source_ref") != "refs/heads/main"
            or run.get("conclusion") != "success"
            or run.get("candidate_sha") != receipt["head_sha"]
            or run.get("result_digest") != receipt["result_digest"]
            or run.get("receipt_digest") != hashlib.sha256(_canonical(receipt)).hexdigest()):
        raise AggregateBlocked("ckr6-aggregate-run-untrusted")


def verify_aggregate_receipt(
    *, receipt: DirectCkr6Receipt, receipt_key: bytes,
    approval_key: bytes, store: Any, transport: Any,
    read_trusted_run: Callable[[str], Mapping[str, object]],
    pr_number: int, head_sha: str, clock: Callable[[], datetime],
) -> AggregateReceipt:
    """Independently verify exact-head receipt, run, active grant, PR identity."""
    try:
        p = verify_direct_receipt(receipt, receipt_key=receipt_key)
    except DirectCkr6Blocked:
        raise AggregateBlocked("ckr6-aggregate-receipt-untrusted") from None
    if p["pr_number"] != pr_number or p["head_sha"] != head_sha:
        raise AggregateBlocked("ckr6-aggregate-head-mismatch")
    try:
        now = clock()
        issued_at = datetime.fromisoformat(p["issued_at"])
        if (not isinstance(now, datetime) or now.tzinfo is None
                or issued_at > now + timedelta(minutes=2)
                or now - issued_at > timedelta(days=1)):
            raise ValueError
    except (ValueError, TypeError):
        raise AggregateBlocked("ckr6-aggregate-receipt-stale") from None
    _verified_run(read_trusted_run, p)
    return _verify_current_binding(p, approval_key=approval_key, store=store,
                                  transport=transport, clock=clock)


def _verify_current_binding(p: Mapping[str, object], *, approval_key: bytes,
                           store: Any, transport: Any,
                           clock: Callable[[], datetime]) -> AggregateReceipt:
    """Recheck live binding after the caller authenticates receipt and origin."""
    pr_number, head_sha = p["pr_number"], p["head_sha"]
    try:
        initial = bind_live_pull_request(
            transport.read_pull(pr_number), repository=p["repository"],
            pr_number=pr_number, head_sha=head_sha,
            issue_number=p["issue_number"])
        verified = store.bind_current_head(
            transport, repository=p["repository"], pr_number=pr_number,
            event_head=head_sha, key=approval_key, clock=clock)
        if (verified.task_approval_id != p["task_approval_id"]
                or verified.issue_digest != p["issue_digest"]
                or verified.issue_number != p["issue_number"]
                or verified.head_sha != head_sha
                or verified.pr_number != pr_number):
            raise ValueError
        if bind_live_pull_request(
                transport.read_pull(pr_number), repository=p["repository"],
                pr_number=pr_number, head_sha=head_sha,
                issue_number=p["issue_number"]) != initial:
            raise ValueError
    except Exception:
        raise AggregateBlocked("ckr6-aggregate-approval-or-head-changed") from None
    return AggregateReceipt(
        repository=p["repository"], pr_number=pr_number,
        head_sha=head_sha, producer_run_id=p["producer_run_id"],
        receipt_digest=hashlib.sha256(_canonical(p)).hexdigest(),
        status=p["status"], task_approval_id=p["task_approval_id"], issue_number=p["issue_number"],
        result_digest=p["result_digest"] if type(p.get("result_digest")) is str else "",
        selection=_selection_of(p)[0], selected_lesson_ids=_selection_of(p)[1],
    )


def reconcile_aggregate_status(
    *, verified: AggregateReceipt, receipt: DirectCkr6Receipt,
    receipt_key: bytes, approval_key: bytes, store: Any, transport: Any,
    read_trusted_run: Callable[[str], Mapping[str, object]],
    clock: Callable[[], datetime],
    publish_status: Callable[[str, str, str, str], None],
    read_status: Callable[[str, str, str, str], bool],
    cursor_fence: Callable[[], ContextManager[None]],
) -> None:
    """Two-stage, fail-closed publisher with cursor compare-and-swap.

    publish_status(head, context, state, receipt_digest) must be a trusted
    independently authorized status writer; read_status must perform a fresh
    provider readback of that exact head/context/digest/state. On any error,
    STOP. The retry dispatcher must reconcile uncertain writes on restart.
    No merge/closure authority is created.
    """
    def require_current() -> None:
        fresh = verify_aggregate_receipt(
            receipt=receipt, receipt_key=receipt_key,
            approval_key=approval_key, store=store, transport=transport,
            read_trusted_run=read_trusted_run, pr_number=verified.pr_number,
            head_sha=verified.head_sha, clock=clock,
        )
        if fresh != verified:
            raise AggregateBlocked("ckr6-aggregate-proof-changed")

    def verify_current() -> bool:
        # Protected cursor accepts a boolean verifier. Preserve the
        # specific finite block reason at direct call sites.
        try:
            require_current()
        except AggregateBlocked:
            return False
        return True

    require_current()

    try:
        # Status is advisory; consumers must not treat it as admission.
        # Resume only from the signed receipt that passed the independent
        # verification above, never from the status by itself.
        if read_status(verified.head_sha, _CONTEXT, "success", verified.receipt_digest) is not True:
            if read_status(verified.head_sha, _CONTEXT, "pending", verified.receipt_digest) is not True:
                require_current()
                publish_status(verified.head_sha, _CONTEXT, "pending", verified.receipt_digest)
                if read_status(verified.head_sha, _CONTEXT, "pending", verified.receipt_digest) is not True:
                    raise AggregateBlocked("ckr6-aggregate-pending-unconfirmed")
            require_current()
            publish_status(verified.head_sha, _CONTEXT, "success", verified.receipt_digest)
        if read_status(verified.head_sha, _CONTEXT, "success", verified.receipt_digest) is not True:
            raise AggregateBlocked("ckr6-aggregate-success-unconfirmed")
        snapshot = store.snapshot(verified.repository, verified.pr_number)
        if snapshot is None:
            raise AggregateBlocked("ckr6-aggregate-approval-missing")
        if snapshot.latest_accepted_head != verified.head_sha:
            store.record_published_head(
                verified.repository, verified.pr_number, verified.head_sha,
                expected_record=snapshot.record,
                compare=transport.read_base_comparison,
                verify_published=lambda: read_status(
                    verified.head_sha, _CONTEXT, "success", verified.receipt_digest) is True,
                reverify_current=verify_current,
                commit_fence=cursor_fence,
            )
        require_current()
    except AggregateBlocked:
        raise
    except Exception:
        raise AggregateBlocked("ckr6-aggregate-publication-unconfirmed") from None
