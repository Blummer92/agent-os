#!/usr/bin/env python3
"""Decide whether a Ready event may reuse the exact-head Draft aggregate (#3690).

An admitted ``ready_for_review`` run still publishes its own pending
``agent-os/authoritative-aggregate`` status and still runs the plan, frontend
and exact-current main-health checks fresh. This module decides one thing
only: whether the expensive ``scripts/ci-local.sh --hosted`` aggregate step can
be skipped because an admitted Draft final-candidate dispatch already ran it
on the same exact head under the same workflow file.

Reuse is an optimisation, never an authority. Every check fails toward
``reused=false``, which runs the aggregate exactly as before. Nothing here can
fail the job, publish a status, or change any check name or protection rule.

Reuse requires all of:

* this run is a ``pull_request`` ``ready_for_review`` event whose
  authoritative head equals the pull request head;
* this run's own pending status is the newest canonical status on the head,
  and the canonical status immediately before it is ``success``, written by
  ``github-actions[bot]`` and pointing at one run of this repository;
* that run is a completed, successful ``workflow_dispatch`` run of
  ``agent-os-validation.yml`` (same workflow id) on the same head and branch,
  whose complete job listing has exactly one successful
  ``Run aggregate validation`` job and exactly one successful
  ``Agent OS aggregate gate`` job;
* the workflow file blob at that head equals the blob at this run's workflow
  revision, so the validation contract is unchanged.

Both runs check out the pull request head, not a merge commit, so the tested
tree is the same whenever these hold.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence

CONTEXT = "agent-os/authoritative-aggregate"
WORKFLOW_PATH = ".github/workflows/agent-os-validation.yml"
AGGREGATE_JOB = "Run aggregate validation"
GATE_JOB = "Agent OS aggregate gate"
TRUSTED_CREATOR = "github-actions[bot]"
RECEIPT_NAME = "aggregate-reuse-receipt.json"
RECEIPT_SCHEMA = "agent-os-aggregate-reuse/1"

_SHA = re.compile(r"[0-9a-f]{40}")
_ID = re.compile(r"[1-9][0-9]*")


class Decision(NamedTuple):
    reused: bool
    reason: str
    source_run_id: int | None = None


def _no(reason: str) -> Decision:
    return Decision(False, reason, None)


def _is_id(value: object) -> bool:
    return type(value) is int and value > 0


def _completed_success(job: Mapping[str, Any]) -> bool:
    return job.get("status") == "completed" and job.get("conclusion") == "success"


def select_prior_status(
    statuses: object, *, pending_id: int, server_url: str, repository: str
) -> Decision:
    """Return the source run named by the status just before this run's pending."""
    if not isinstance(statuses, list) or not all(isinstance(s, dict) for s in statuses):
        return _no("statuses-invalid")
    canonical = [s for s in statuses if s.get("context") == CONTEXT]
    if not all(_is_id(s.get("id")) for s in canonical):
        return _no("statuses-invalid")
    canonical.sort(key=lambda s: s["id"], reverse=True)
    if not canonical or canonical[0]["id"] != pending_id or canonical[0].get("state") != "pending":
        return _no("pending-not-newest")
    if len(canonical) < 2:
        return _no("prior-missing")
    prior = canonical[1]
    if prior.get("state") != "success":
        return _no("prior-not-success")
    creator = prior.get("creator")
    if not isinstance(creator, dict) or creator.get("login") != TRUSTED_CREATOR:
        return _no("prior-creator-untrusted")
    prefix = f"{server_url}/{repository}/actions/runs/"
    target = prior.get("target_url")
    if not isinstance(target, str) or not target.startswith(prefix):
        return _no("prior-target-invalid")
    run_id = target[len(prefix):]
    if not _ID.fullmatch(run_id):
        return _no("prior-target-invalid")
    return Decision(False, "prior-selected", int(run_id))


def check_source_run(
    run: object,
    *,
    run_id: int,
    head_sha: str,
    head_ref: str,
    repository: str,
    workflow_id: int,
) -> str | None:
    """Return a rejection reason, or ``None`` when the source run qualifies."""
    if not isinstance(run, dict):
        return "source-run-invalid"
    repo = run.get("repository")
    checks = (
        run.get("id") == run_id,
        run.get("event") == "workflow_dispatch",
        run.get("head_sha") == head_sha,
        run.get("head_branch") == head_ref,
        run.get("status") == "completed",
        run.get("conclusion") == "success",
        run.get("path") == WORKFLOW_PATH,
        _is_id(run.get("workflow_id")) and run.get("workflow_id") == workflow_id,
        isinstance(repo, dict) and repo.get("full_name") == repository,
    )
    return None if all(checks) else "source-run-mismatch"


def check_source_jobs(listing: object, *, run_id: int) -> str | None:
    """Require a complete listing with one successful aggregate and one successful gate."""
    if not isinstance(listing, dict) or not isinstance(listing.get("jobs"), list):
        return "source-jobs-invalid"
    jobs = listing["jobs"]
    total = listing.get("total_count")
    if type(total) is not int or total != len(jobs) or len(jobs) >= 100:
        return "source-jobs-incomplete"
    if not all(isinstance(job, dict) and job.get("run_id") == run_id for job in jobs):
        return "source-jobs-invalid"
    for name in (AGGREGATE_JOB, GATE_JOB):
        named = [job for job in jobs if job.get("name") == name]
        if len(named) != 1 or not _completed_success(named[0]):
            return "source-jobs-not-green"
    return None


def decide(
    *,
    event_name: str,
    event_action: str,
    pr_head_sha: str,
    authority_head_sha: str,
    pr_head_ref: str,
    pending_status_id: str,
    repository: str,
    server_url: str,
    workflow_id: object,
    fetch: Callable[[str], object],
    workflow_blob_at: Callable[[str], object],
    workflow_sha: str,
) -> Decision:
    """Decide reuse; ``fetch`` and ``workflow_blob_at`` read GitHub, any error means no reuse."""
    if event_name != "pull_request" or event_action != "ready_for_review":
        return _no("not-ready-event")
    if not _SHA.fullmatch(pr_head_sha or "") or authority_head_sha != pr_head_sha:
        return _no("head-mismatch")
    if not pr_head_ref:
        return _no("head-ref-missing")
    if not _ID.fullmatch(pending_status_id or ""):
        return _no("pending-missing")
    if not _SHA.fullmatch(workflow_sha or "") or not _is_id(workflow_id):
        return _no("contract-unknown")
    try:
        statuses = fetch(f"/repos/{repository}/commits/{pr_head_sha}/statuses?per_page=100")
        prior = select_prior_status(
            statuses, pending_id=int(pending_status_id), server_url=server_url, repository=repository
        )
        if prior.source_run_id is None:
            return prior
        run_id = prior.source_run_id
        reason = check_source_run(
            fetch(f"/repos/{repository}/actions/runs/{run_id}"),
            run_id=run_id,
            head_sha=pr_head_sha,
            head_ref=pr_head_ref,
            repository=repository,
            workflow_id=workflow_id,
        )
        if reason:
            return _no(reason)
        reason = check_source_jobs(
            fetch(f"/repos/{repository}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"),
            run_id=run_id,
        )
        if reason:
            return _no(reason)
        source_blob = workflow_blob_at(pr_head_sha)
        current_blob = workflow_blob_at(workflow_sha)
    except Exception:  # noqa: BLE001 - any read failure means run the aggregate
        return _no("read-failed")
    if not (isinstance(source_blob, str) and _SHA.fullmatch(source_blob) and source_blob == current_blob):
        return _no("contract-mismatch")
    return Decision(True, "exact-head-draft-aggregate-reused", run_id)


def _gh_json(path: str) -> object:
    out = subprocess.run(
        ["gh", "api", "-H", "Accept: application/vnd.github+json", path],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    return json.loads(out)


def _blob_at(repository: str) -> Callable[[str], object]:
    def read(ref: str) -> object:
        content = _gh_json(f"/repos/{repository}/contents/{WORKFLOW_PATH}?ref={ref}")
        return content.get("sha") if isinstance(content, dict) else None

    return read


def write_receipt(junit_dir: str, *, decision: Decision, head_sha: str, run_id: str, run_attempt: str) -> None:
    directory = Path(junit_dir)
    directory.mkdir(parents=True, exist_ok=True)
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "classification": "REUSED_EXACT_HEAD_DRAFT_AGGREGATE",
        "head_sha": head_sha,
        "source_run_id": decision.source_run_id,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "note": (
            "The aggregate step did not run in this Ready run. The same exact head and "
            "workflow file passed it in the source Draft final-candidate run; its JUnit "
            "evidence is in that run. Plan, frontend and main-health checks ran fresh here."
        ),
    }
    (directory / RECEIPT_NAME).write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")


def main(env: Mapping[str, str] = os.environ, argv: Sequence[str] = ()) -> int:
    get = env.get
    repository = get("GITHUB_REPOSITORY", "")
    try:
        own_run = _gh_json(f"/repos/{repository}/actions/runs/{get('GITHUB_RUN_ID', '')}")
        workflow_id = own_run.get("workflow_id") if isinstance(own_run, dict) else None
    except Exception:  # noqa: BLE001
        workflow_id = None
    decision = decide(
        event_name=get("GITHUB_EVENT_NAME", ""),
        event_action=get("EVENT_ACTION", ""),
        pr_head_sha=get("PR_HEAD_SHA", ""),
        authority_head_sha=get("AUTHORITY_HEAD_SHA", ""),
        pr_head_ref=get("PR_HEAD_REF", ""),
        pending_status_id=get("PENDING_STATUS_ID", ""),
        repository=repository,
        server_url=get("GITHUB_SERVER_URL", ""),
        workflow_id=workflow_id,
        fetch=_gh_json,
        workflow_blob_at=_blob_at(repository),
        workflow_sha=get("GITHUB_WORKFLOW_SHA", ""),
    )
    if decision.reused:
        write_receipt(
            get("JUNIT_DIR", ""),
            decision=decision,
            head_sha=get("PR_HEAD_SHA", ""),
            run_id=get("GITHUB_RUN_ID", ""),
            run_attempt=get("GITHUB_RUN_ATTEMPT", ""),
        )
    print(f"reused={'true' if decision.reused else 'false'}")
    print(f"reason={decision.reason}")
    print(f"source_run_id={decision.source_run_id if decision.reused else ''}")
    print(f"Ready aggregate reuse: {decision.reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
