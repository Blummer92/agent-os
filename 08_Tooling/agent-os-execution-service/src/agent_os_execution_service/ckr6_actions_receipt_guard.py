"""Independently enforce the Actions prewrite CLI's structured receipt contract.

A process returning exit status zero is NOT admission. The trusted workflow
must validate the exact owner selector and the authority-false receipt before
any subsequent step, and must not ingest caller-authored result JSON.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .ckr6_actions_prewrite import PrewriteBlocked, _event_identity

_MAX_BYTES = 1024 * 1024
_ADMITTED_KEYS = frozenset({
    "admitted", "write_authorized", "worker_executed", "merge_authorized",
    "reason", "pr_number", "head_sha", "linked_issue_number",
    "request_comment_id", "selector_comment_id",
    "task_digest", "producer_result_comment_id",
})


def receipt_is_admitted(receipt: object, event: object) -> bool:
    if type(receipt) is not dict or set(receipt) != _ADMITTED_KEYS:
        return False
    if (receipt.get("admitted") is not True
            or receipt.get("reason") != "prewrite-ckr6-admitted"
            or any(receipt.get(flag) is not False for flag in (
                "write_authorized", "worker_executed", "merge_authorized"))
            or type(receipt.get("request_comment_id")) is not int
            or receipt["request_comment_id"] < 1
            or type(receipt.get("selector_comment_id")) is not int
            or receipt["selector_comment_id"] < 1
            or type(receipt.get("producer_result_comment_id")) is not int
            or receipt["producer_result_comment_id"] < 1):
        return False
    try:
        pr, sha, issue, request_id, task_hash = _event_identity(event)
        selector_id = event["comment"]["id"]
    except (PrewriteBlocked, TypeError, KeyError, ValueError):
        return False
    return (
        receipt["pr_number"] == pr
        and receipt["head_sha"] == sha
        and receipt["linked_issue_number"] == issue
        and receipt["selector_comment_id"] == selector_id
        and receipt["request_comment_id"] == request_id
        and receipt["task_digest"] == task_hash
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    try:
        event_raw = Path(args.event).read_bytes()
        receipt_raw = Path(args.receipt).read_bytes()
        if not 0 < len(event_raw) <= _MAX_BYTES or not 0 < len(receipt_raw) <= _MAX_BYTES:
            return 1
        event = json.loads(event_raw)
        receipt = json.loads(receipt_raw)
        return 0 if receipt_is_admitted(receipt, event) else 1
    except (OSError, ValueError, TypeError, RecursionError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


_REPAIR_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled", "error"})
_REPAIR_SOURCES = frozenset({"check-run", "commit-status"})


def repair_evidence_is_bound(evidence: object, receipt: object) -> bool:
    """Exact-head CI failure evidence for a REPAIR launch (F25/F26).

    The evidence is host-read GitHub state at the admitted head: at least
    one check run or commit status in a failing conclusion, each named and
    bounded. It never grants authority by itself; the admitted receipt,
    claim binding and Scheduler claim below still decide the launch.
    """
    if type(evidence) is not dict or set(evidence) != {"head_sha", "failures"}:
        return False
    if type(receipt) is not dict or evidence.get("head_sha") != receipt.get("head_sha"):
        return False
    failures = evidence.get("failures")
    if type(failures) is not list or not 1 <= len(failures) <= 20:
        return False
    for failure in failures:
        if type(failure) is not dict or set(failure) != {"name", "conclusion", "source"}:
            return False
        name = failure.get("name")
        if (type(name) is not str or not name.strip() or len(name) > 200
                or any(ord(char) < 32 for char in name)
                or failure.get("conclusion") not in _REPAIR_CONCLUSIONS
                or failure.get("source") not in _REPAIR_SOURCES):
            return False
    return True


def require_claim_bound_worker(
    receipt: object,
    event: object,
    *,
    scheduler_claim: object,
    worker_request: object,
    provider_invoke: object,
    verify_result: object,
    delivery_binding: object = None,
    repair_evidence: object = None,
) -> object:
    """Construct the existing durable-claim adapter only with trusted inputs.

    This does not execute a worker or grant a write. The caller must run the
    adapter through workflow_scheduler.execution.Executor on a durable
    SQLiteRepository, not call execute() or _execute_worker_stage() directly.
    """
    if not receipt_is_admitted(receipt, event):
        raise ValueError("ckr6-worker-prewrite-refused")
    if not callable(provider_invoke) or not callable(verify_result):
        raise ValueError("ckr6-worker-provider-unavailable")
    from .ckr6_scheduler_dispatch import SCHEDULER_CLAIM_KEYS
    if type(scheduler_claim) is not dict or set(scheduler_claim) != SCHEDULER_CLAIM_KEYS:
        raise ValueError("ckr6-worker-claim-unbound")
    from .coding_worker_contract import CodingWorkerOperation, CodingWorkerRequest

    if type(worker_request) is not CodingWorkerRequest:
        raise ValueError("ckr6-worker-request-invalid")
    # A repair launch needs its own exact-attempt evidence: a fresh admitted
    # receipt for this head (checked above) plus host-read CI failure
    # evidence bound to that same head (F25). An issue-start receipt alone,
    # recycled without failing-check/status evidence at the admitted head,
    # still refuses; so does repair evidence attached to a non-repair launch.
    if worker_request.operation is CodingWorkerOperation.REPAIR:
        if not repair_evidence_is_bound(repair_evidence, receipt):
            raise ValueError("ckr6-failed-repair-reentry-unconnected")
    elif repair_evidence is not None:
        raise ValueError("ckr6-worker-claim-mismatch")
    if (
        scheduler_claim["repository"] != "Blummer92/agent-os"
        or scheduler_claim["pr_number"] != receipt["pr_number"]
        or scheduler_claim["head_sha"] != receipt["head_sha"]
        or scheduler_claim["issue_number"] != receipt["linked_issue_number"]
        or scheduler_claim["request_id"] != worker_request.request_id
        or scheduler_claim["task_id"] != worker_request.task_id
        or scheduler_claim["assignment_id"] != worker_request.task_id
        or worker_request.repository != scheduler_claim["repository"]
        # CodingWorkerRequest.base_sha is the checked-out PR HEAD at the
        # initial worker edit, NOT the PR's base-branch commit. The original
        # contract name is retained for wire and request-id compatibility.
        or worker_request.base_sha != scheduler_claim["head_sha"]
        or type(scheduler_claim["workflow_id"]) is not str
        or not scheduler_claim["workflow_id"].strip()
        or type(scheduler_claim["owner"]) is not str
        or not scheduler_claim["owner"].strip()
    ):
        raise ValueError("ckr6-worker-claim-mismatch")
    # Import the merged-main adapter only after rejecting a retry without
    # attempt-specific admission; the Draft branch may not contain that module.
    from .scheduler_coding_worker_adapter import GovernedCodingWorkerTaskAdapter
    return GovernedCodingWorkerTaskAdapter(
        request=worker_request,
        workflow_id=scheduler_claim["workflow_id"],
        expected_owner=scheduler_claim["owner"],
        invoke=provider_invoke,
        verify=verify_result,
        delivery_binding=delivery_binding,
    )
