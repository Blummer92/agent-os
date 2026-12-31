"""Direct CKR6 producer: no request comment, second engine, or new authority.

Only trusted runtime callers supply the protected approval store, original
metadata, dedicated receipt key and trusted run identity. A GitHub PR event
is merely a wake-up. The returned signed receipt cannot publish a status.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import textwrap
from typing import Any, Mapping

from agent_memory_context_manager.coding_knowledge_selection import _hint_tokens

from .. import ckr6_github_bridge as bridge
from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPO
from .github_transport import bind_live_pull_request
from .task_approval import approval_payload

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_RUN = re.compile(r"[1-9][0-9]{0,19}\Z")
_SCHEMA = "agent-os-ckr6-direct-receipt/v1"
_DOMAIN = b"agent-os.ckr6.direct-receipt.v1\0"
_MAX_RECEIPT_BYTES = 70_000


class DirectCkr6Blocked(ValueError):
    """Finite STOP reason, never a provider error or secret."""


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise DirectCkr6Blocked("ckr6-direct-serialization-invalid") from None


def _key(key: object) -> bytes:
    if type(key) is not bytes or len(key) != 32:
        raise DirectCkr6Blocked("ckr6-direct-receipt-key-invalid")
    return key


def _validate_result(result: object, repository: str, issue: int) -> dict:
    if not isinstance(result, Mapping):
        raise DirectCkr6Blocked("ckr6-direct-result-invalid")
    result = dict(result)
    if (result.get("operation") != "issue-start"
            or result.get("repository") != repository
            or result.get("issue_number") != issue
            or result.get("status") not in ("not-needed", "sufficient")
            or result.get("substantial_hypothesis_admissible") is not True
            or any(result.get(k) is not False for k in (
                "execution_authorized", "github_writes_authorized",
                "merge_authorized", "closure_authorized", "side_effects_performed"))
            or not bridge.ckr6_result_admits_boundary(result)):
        raise DirectCkr6Blocked("ckr6-direct-evaluation-incomplete")
    data = _canonical(result)
    if len(data) > 65536:
        raise DirectCkr6Blocked("ckr6-direct-result-oversized")
    return result


@dataclass(frozen=True, slots=True)
class DirectCkr6Receipt:
    """Canonical payload and keyed integrity, not an aggregate/merge verdict."""

    payload: Mapping[str, object]
    mac: str


def decode_direct_receipt(source: object) -> DirectCkr6Receipt:
    """Read a bounded canonical envelope; signature verification stays separate."""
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

def _criterion_hint_groups(criteria: tuple) -> tuple[tuple[str, ...], ...]:
    """Split approved text only when it preserves the selector's semantics.

    The bridge limits each public hint to 512 characters. Blind wrapping can
    detach "Exclude" (or a negated pre-state) from the words it governs and
    turn forbidden lesson matches into positive evidence. Compare the canonical
    CKR2 positive *and* exclusion token projections before accepting fragments.
    An unsafe long criterion is a STOP, never a partial interpretation.
    """
    groups = []
    for item in criteria:
        pieces = tuple(textwrap.wrap(item.text, bridge.MAX_TEXT))
        if not pieces:
            raise DirectCkr6Blocked("ckr6-direct-criteria-oversized")
        if len(pieces) == 1:
            # One bounded hint is already one coherent semantic scope.
            groups.append(pieces)
            continue
        for exclusion in (False, True):
            original = _hint_tokens(item.text, exclusion=exclusion)
            fragmented = frozenset().union(
                *(_hint_tokens(piece, exclusion=exclusion) for piece in pieces)
            )
            if original != fragmented:
                raise DirectCkr6Blocked("ckr6-direct-criteria-unsafe-split")
        groups.append(pieces)
    if sum(map(len, groups)) > bridge.MAX_HINTS:
        raise DirectCkr6Blocked("ckr6-direct-criteria-oversized")
    return tuple(groups)


def approved_lesson_hints(
    metadata: Any, criteria: tuple,
) -> tuple[dict[str, list[str]], tuple[tuple[str, ...], ...]]:
    """(selector hints, criterion groups) from one owner-approved task.

    The owner's approval pins the issue body by digest, so its criteria are
    approved text. Without them the selector sees only a task number and can
    neither match a lesson nor establish that none applies.
    """
    hints = {name: list(values) for name, values in metadata.hints.items() if values}
    groups = _criterion_hint_groups(criteria)
    hints["capability_keywords"] = [
        *hints.get("capability_keywords", ()),
        *(hint for group in groups for hint in group),
    ]
    return hints, groups


def approved_lesson_request(
    metadata: Any, criteria: tuple, *, pr_number: int, head_sha: str,
) -> tuple[Any, tuple[tuple[str, ...], ...]]:
    """(envelope, criterion groups) for one approved task at one head.

    The producer and the worker's own lesson session must ask the same question,
    so both build it here.
    """
    hints, groups = approved_lesson_hints(metadata, criteria)
    return bridge.parse_envelope(dict(
        operation="issue-start", repository=metadata.repository,
        issue_number=metadata.linked_issue_numbers[0],
        task_reference=f"PR #{pr_number}, exact head {head_sha}. {metadata.task_reference}",
        **hints)), groups


def produce_direct_head(
    *, store: Any, transport: Any, approval_key: bytes, receipt_key: bytes,
    original_metadata: Any, pr_number: int, event_head: str,
    run_id: str, issued_at: datetime, clock: Any,
) -> DirectCkr6Receipt:
    """Revalidate protected intake, run canonical CKR6 directly and seal evidence.

    No owner-comment or bot postback is involved. The independent consumer
    must separately attest the claimed run ID against a trusted run registry.
    """
    _key(receipt_key)
    if (type(pr_number) is not int or pr_number < 1
            or type(event_head) is not str or _SHA.fullmatch(event_head) is None
            or type(run_id) is not str or _RUN.fullmatch(run_id) is None
            or not isinstance(issued_at, datetime)
            or issued_at.tzinfo is None):
        raise DirectCkr6Blocked("ckr6-direct-input-invalid")
    try:
        original_metadata.validate()
        repository = original_metadata.repository
        linked = original_metadata.linked_issue_numbers
        if repository != _REPO or type(linked) is not tuple or len(linked) != 1:
            raise ValueError("metadata")
        issue = linked[0]
        if type(issue) is not int or issue < 1:
            raise ValueError("issue")
        initial = bind_live_pull_request(
            transport.read_pull(pr_number), repository=repository,
            pr_number=pr_number, head_sha=event_head, issue_number=issue)
        before = store.bind_current_head(
            transport, repository=repository, pr_number=pr_number,
            event_head=event_head, key=approval_key, clock=clock)
        if before.head_sha != event_head or before.issue_number != issue:
            raise ValueError("bound head mismatch")
    except Exception:
        raise DirectCkr6Blocked("ckr6-direct-approval-unavailable") from None

    # Do not derive authority, flags, or task metadata from the PR body/event.
    # The result is computed by the SAME canonical engine as the comment bridge.
    try:
        envelope, criterion_groups = approved_lesson_request(
            original_metadata, before.criteria, pr_number=pr_number, head_sha=event_head)
        plan = bridge.classify_envelope(envelope)
        if type(plan.get("retrieval_required")) is not bool:
            raise ValueError("materiality")
        raw_result = bridge.execute_envelope(
            envelope, retrieval_required=plan["retrieval_required"],
            approved_criterion_groups=criterion_groups)
        result = _validate_result(raw_result, repository, issue)
    except DirectCkr6Blocked:
        raise
    except Exception:
        raise DirectCkr6Blocked("ckr6-direct-evaluation-unavailable") from None

    try:
        if bind_live_pull_request(
                transport.read_pull(pr_number), repository=repository,
                pr_number=pr_number, head_sha=event_head, issue_number=issue) != initial:
            raise ValueError("head changed")
        after = store.bind_current_head(
            transport, repository=repository, pr_number=pr_number,
            event_head=event_head, key=approval_key, clock=clock)
        if after != before:
            raise ValueError("grant changed")
        if bind_live_pull_request(
                transport.read_pull(pr_number), repository=repository,
                pr_number=pr_number, head_sha=event_head, issue_number=issue) != initial:
            raise ValueError("head changed")
    except Exception:
        raise DirectCkr6Blocked("ckr6-direct-head-or-grant-changed") from None

    result_bytes = _canonical(result)
    evidence = {
        "schema": _SCHEMA,
        "producer_run_id": run_id,
        "repository": repository, "pr_number": pr_number,
        "issue_number": issue, "head_sha": event_head,
        "task_approval_id": before.task_approval_id,
        # Non-secret scope the owner authorized. A keyless verifier recomputes the
        # owner-record binding from it; it cannot widen what the owner signed.
        "approval": approval_payload(before.approval),
        "issue_digest": before.issue_digest,
        "result_digest": hashlib.sha256(result_bytes).hexdigest(),
        "status": result["status"],
        "result": result,
        "issued_at": issued_at.astimezone(timezone.utc).isoformat(),
    }
    encoded = _canonical(evidence)
    return DirectCkr6Receipt(
        payload=evidence,
        mac=hmac.digest(_key(receipt_key), _DOMAIN + encoded, "sha256").hex(),
    )


def verify_direct_receipt(receipt: object, *, receipt_key: bytes) -> dict:
    """Authenticate exact canonical evidence to the dedicated trusted key.

    This does NOT authenticate a specific GitHub workflow: the independent
    aggregate must also verify the claimed producer_run_id with its provider.
    """
    key = _key(receipt_key)
    if not isinstance(receipt, DirectCkr6Receipt):
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")
    p, mac = receipt.payload, receipt.mac
    if not isinstance(p, Mapping) or type(mac) is not str:
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")
    p = dict(p)
    _require_schema(p)
    encoded = _canonical(p)
    if len(encoded) > _MAX_RECEIPT_BYTES or len(mac) != 64 or not hmac.compare_digest(
            hmac.digest(key, _DOMAIN + encoded, "sha256").hex(), mac):
        raise DirectCkr6Blocked("ckr6-direct-receipt-unauthenticated")
    return validate_receipt_payload(p)


def _require_schema(p: Mapping[str, object]) -> None:
    expected = {
        "schema", "producer_run_id", "repository", "pr_number",
        "issue_number", "head_sha", "task_approval_id", "issue_digest",
        "result_digest", "status", "result", "issued_at", "approval",
    }
    if set(p) != expected or p.get("schema") != _SCHEMA:
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")


def validate_receipt_payload(payload: object) -> dict:
    """Content checks only. Origin must be proven separately (MAC or provider run)."""
    if not isinstance(payload, Mapping):
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")
    p = dict(payload)
    _require_schema(p)
    if (p.get("repository") != _REPO or type(p.get("pr_number")) is not int
            or type(p.get("issue_number")) is not int
            or type(p.get("head_sha")) is not str
            or _SHA.fullmatch(p["head_sha"]) is None
            or type(p.get("producer_run_id")) is not str
            or _RUN.fullmatch(p["producer_run_id"]) is None
            or type(p.get("task_approval_id")) is not str
            or not p["task_approval_id"]
            or type(p.get("issue_digest")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", p["issue_digest"]) is None
            or type(p.get("result_digest")) is not str):
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid")
    result = _validate_result(p.get("result"), _REPO, p["issue_number"])
    if (p.get("status") != result.get("status") or
            hashlib.sha256(_canonical(result)).hexdigest() != p["result_digest"]):
        raise DirectCkr6Blocked("ckr6-direct-receipt-result-mismatch")
    try:
        dt = datetime.fromisoformat(p["issued_at"])
        if dt.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        raise DirectCkr6Blocked("ckr6-direct-receipt-invalid") from None
    return p
