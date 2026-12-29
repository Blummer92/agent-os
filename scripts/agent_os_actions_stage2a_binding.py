"""Stage 2A: read-only GitHub Actions-to-existing-Scheduler binding evidence.

This is an observer, NOT a claim issuer, agent dispatcher or authorizer. Only
independently authenticated GitHub metadata and protected, durable Scheduler
state could eventually make this usable for a real task. Local fixtures and
workflow artifacts are never substitutes for either source of authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from scripts.agent_os_actions_qa_evidence import verify_readback
from workflow_scheduler.models import TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

SCHEMA = "agent-os-actions-stage2a-binding/1"
REPOSITORY = "Blummer92/agent-os"
AGENTS = frozenset({"claude", "muse", "chatgpt", "instinct"})
_SHA = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
_EXPECTED = frozenset({"repository", "head_sha", "run_id", "run_attempt", "event"})
_OBSERVED = _EXPECTED | {"status", "conclusion"}


def _valid_identity(record: object, *, observed: bool) -> bool:
    if type(record) is not dict or set(record) != (_OBSERVED if observed else _EXPECTED):
        return False
    if (record["repository"] != REPOSITORY
            or type(record["head_sha"]) is not str
            or _SHA.fullmatch(record["head_sha"]) is None
            or type(record["run_id"]) is not int or record["run_id"] < 1
            or type(record["run_attempt"]) is not int or record["run_attempt"] < 1
            or record["event"] not in ("pull_request", "workflow_dispatch")):
        return False
    if not observed:
        return True
    status, conclusion = record["status"], record["conclusion"]
    return ((status == "completed" and conclusion in
             ("success", "failure", "cancelled", "timed_out"))
            or (status in ("queued", "in_progress") and conclusion is None))


def _content_digest(report: dict[str, object]) -> str:
    raw = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def evaluate_binding(
    *, scheduler: SQLiteRepository | None, task_id: str, workflow_id: str,
    expected_owner: str, idempotency_key: str, agent: str,
    expected_run: dict[str, object], observed_run: object,
    manifest: object, junit: bytes | None,
) -> dict[str, object]:
    """Project a candidate run/task match; never claim or settle a task.

    expected_run is caller-selected identity; observed_run MUST come from an
    independent authenticated Actions reader in any future live integration.
    This function does not authenticate that reader and cannot grant execution.
    """
    for value in (task_id, workflow_id, expected_owner, idempotency_key):
        if type(value) is not str or not 0 < len(value) <= 256 or any(ord(c) < 32 for c in value):
            raise ValueError("scheduler-identity-invalid")
    if type(agent) is not str or agent not in AGENTS:
        raise ValueError("agent-not-registered")
    if not _valid_identity(expected_run, observed=False):
        raise ValueError("expected-run-invalid")

    report: dict[str, object] = {
        "schema": SCHEMA,
        "repository": REPOSITORY,
        "head_sha": expected_run["head_sha"],
        "run_id": expected_run["run_id"],
        "run_attempt": expected_run["run_attempt"],
        "event": expected_run["event"],
        "task_id": task_id,
        "workflow_id": workflow_id,
        "agent": agent,
        "scheduler_task_observed": False,
        "run_identity_matched": False,
        "qa_evidence_matched": False,
        "qa_result": "unverified",
        "provider_metadata_authenticated_here": False,
        "original_owner_grant_verified": False,
        "ckr6_admission_verified": False,
        "cross_runner_atomic_claim_verified": False,
        "provider_receipt_verified": False,
        "execution_authorized": False,
        "redispatch_authorized": False,
        "settlement_authorized": False,
        "publication_authorized": False,
        "disposition": "blocked",
        "reason": "unverified-input",
    }

    def finish(reason: str, *, matched: bool = False) -> dict[str, object]:
        report["disposition"] = "matched-readonly" if matched else "blocked"
        report["reason"] = reason
        report["evidence_sha256"] = _content_digest(report)
        return report

    if not _valid_identity(observed_run, observed=True):
        return finish("provider-run-invalid")
    if any(observed_run[key] != expected_run[key] for key in _EXPECTED):
        return finish("run-identity-mismatch")
    report["run_identity_matched"] = True
    if observed_run["status"] != "completed":
        return finish("run-not-terminal")
    if observed_run["conclusion"] in ("cancelled", "timed_out"):
        return finish("run-outcome-uncertain")
    if type(manifest) is not dict or type(junit) is not bytes:
        return finish("qa-evidence-missing")
    try:
        qa_status = verify_readback(
            manifest, junit, repository=REPOSITORY,
            head_sha=expected_run["head_sha"],
            run_id=expected_run["run_id"],
            run_attempt=expected_run["run_attempt"],
            event=expected_run["event"],
            conclusion=observed_run["conclusion"],
        )
    except (ValueError, TypeError):
        return finish("qa-evidence-mismatch")
    report["qa_evidence_matched"] = True
    report["qa_result"] = qa_status
    if scheduler is None:
        return finish("durable-scheduler-unavailable")
    if not isinstance(scheduler, SQLiteRepository):
        return finish("scheduler-reader-invalid")
    try:
        task = scheduler.get_task(task_id)
    except (OSError, ValueError):
        return finish("scheduler-read-unavailable")
    if task is None:
        return finish("scheduler-task-missing")
    if (task.id != task_id or task.workflow_id != workflow_id
            or task.owner != expected_owner
            or task.idempotency_key != idempotency_key):
        return finish("scheduler-task-identity-mismatch")
    report["scheduler_task_observed"] = True
    if task.status is TaskStatus.RUNNING or task.lease_lock is not None:
        return finish("scheduler-claim-uncertain")
    if task.status is not TaskStatus.APPROVED:
        return finish("scheduler-task-not-approved")
    if task.mode is TaskMode.PRODUCTION and task.production_ready is not True:
        return finish("scheduler-production-not-ready")
    if qa_status != "pass":
        return finish("qa-failed")
    if agent == "instinct":
        return finish("instinct-adapter-unverified")
    # A matched task and hosted QA run are informational. Scheduler approval
    # status does NOT establish an original owner grant or a shared claim.
    return finish("claim-and-authority-not-proven", matched=True)


def checkout_evidence(*, root: Path, expected_sha: str,
                      run_id: int, run_attempt: int) -> dict[str, object]:
    """Record what a hosted Actions job actually knows: no Scheduler store."""
    if type(expected_sha) is not str or _SHA.fullmatch(expected_sha) is None:
        raise ValueError("invalid-exact-head")
    if (type(run_id) is not int or run_id < 1 or
            type(run_attempt) is not int or run_attempt < 1):
        raise ValueError("run-identity-invalid")
    actual = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        stderr=subprocess.DEVNULL, text=True,
    ).strip()
    if actual != expected_sha:
        raise ValueError("stale-checkout")
    report: dict[str, object] = {
        "schema": SCHEMA,
        "repository": REPOSITORY,
        "head_sha": actual,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "event": "pull_request",
        "agents": sorted(AGENTS),
        "scheduler_task_observed": False,
        "run_identity_matched": False,
        "qa_evidence_matched": False,
        "original_owner_grant_verified": False,
        "ckr6_admission_verified": False,
        "cross_runner_atomic_claim_verified": False,
        "provider_receipt_verified": False,
        "execution_authorized": False,
        "redispatch_authorized": False,
        "settlement_authorized": False,
        "publication_authorized": False,
        "disposition": "blocked",
        "reason": "durable-scheduler-unavailable",
    }
    report["evidence_sha256"] = _content_digest(report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--run-attempt", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = checkout_evidence(
            root=args.root, expected_sha=args.expected_sha,
            run_id=args.run_id, run_attempt=args.run_attempt,
        )
        if not args.output.parent.is_dir():
            raise ValueError("output-parent-unavailable")
        args.output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n",
                               encoding="utf-8")
    except (ValueError, OSError, subprocess.CalledProcessError):
        print("stage2a: exact-head or output verification failed")
        return 2
    print("stage2a: source verified, durable Scheduler execution binding blocked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
