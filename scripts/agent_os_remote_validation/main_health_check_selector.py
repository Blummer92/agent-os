"""Select authoritative exact-current-main aggregate evidence (#3461).

The ``Project exact-current main health`` workflow step queries the check-runs
attached to the current main SHA and must choose the check that is genuine
main-health evidence.  A bare name+SHA match is not enough: failed wrong-ref
``final-candidate`` workflow_dispatch runs can attach ``Run aggregate
validation`` checks to the main SHA, and the newest-by-start-time selection
would then pick one of them, poisoning main-health admission for unrelated
PRs (#3461).

A candidate check run is authoritative main-health evidence only when its
originating workflow run is:

* a ``push`` to main, or
* a ``workflow_dispatch`` diagnostic issued by the validation workflow itself
  (``github-actions[bot]``) bound to the exact main SHA — the sanctioned
  "Recover missing exact-current main aggregate evidence" path.

Everything else (human-dispatched runs, runs bound to a different SHA,
unresolvable provenance) is excluded fail-closed: the selector then reports
no evidence and the caller keeps its existing missing-evidence behavior.
A genuine failing main aggregate is never hidden — a failed ``push`` check
is authoritative and is still selected.

Reads the ``/commits/{sha}/check-runs`` API payload from stdin.  Prints the
selected check as JSON in the shape the workflow consumes
(``{status, conclusion, details_url, started_at, completed_at}``) or ``{}``
when no authoritative check exists.  With ``--count`` prints the number of
authoritative candidates instead (used by the recovery step).

Environment:
  MAIN_HEALTH_SHA     exact current main SHA the evidence must be bound to
  GITHUB_REPOSITORY   owner/repo, used to resolve check -> workflow run
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

CHECK_NAME = "Run aggregate validation"
OUTPUT_FIELDS = ("status", "conclusion", "details_url", "started_at", "completed_at")

_RUN_ID_RE = re.compile(r"actions/runs/(\d+)")

# The only sanctioned non-push origin of main-health evidence: a diagnostic
# dispatch issued by the validation workflow itself via its GITHUB_TOKEN.
SANCTIONED_DISPATCH_ACTOR = "github-actions[bot]"


def extract_run_id(details_url: object) -> str | None:
    """Return the workflow run id embedded in a check's details_url, if any."""
    if not isinstance(details_url, str):
        return None
    match = _RUN_ID_RE.search(details_url)
    return match.group(1) if match else None


def fetch_run_provenance(repo: str, run_id: str) -> Mapping[str, Any] | None:
    """Resolve one workflow run's event/head_sha/actor via the GitHub API.

    Returns None when the run cannot be resolved — the caller treats that
    candidate as non-authoritative (fail-closed), never as evidence.
    """
    try:
        completed = subprocess.run(
            [
                "gh",
                "api",
                f"/repos/{repo}/actions/runs/{run_id}",
                "--jq",
                "{event, head_sha, actor: .triggering_actor.login}",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def is_authoritative(
    provenance: Mapping[str, Any] | None, main_sha: str
) -> bool:
    """Decide whether a resolved workflow run is authoritative main evidence."""
    if not isinstance(provenance, Mapping):
        return False
    if provenance.get("head_sha") != main_sha:
        return False
    event = provenance.get("event")
    if event == "push":
        return True
    if event == "workflow_dispatch" and provenance.get("actor") == SANCTIONED_DISPATCH_ACTOR:
        return True
    return False


def authoritative_checks(
    check_runs: Sequence[Mapping[str, Any]],
    main_sha: str,
    resolve_run: Callable[[str], Mapping[str, Any] | None],
) -> list[Mapping[str, Any]]:
    """Return every candidate check run that is authoritative main evidence."""
    authoritative: list[Mapping[str, Any]] = []
    provenance_cache: dict[str, Mapping[str, Any] | None] = {}
    for check in check_runs:
        if not isinstance(check, Mapping):
            continue
        if check.get("name") != CHECK_NAME:
            continue
        run_id = extract_run_id(check.get("details_url"))
        if run_id is None:
            continue
        if run_id not in provenance_cache:
            provenance_cache[run_id] = resolve_run(run_id)
        if not is_authoritative(provenance_cache[run_id], main_sha):
            continue
        authoritative.append(check)
    return authoritative


def select_authoritative_check(
    check_runs: Sequence[Mapping[str, Any]],
    main_sha: str,
    resolve_run: Callable[[str], Mapping[str, Any] | None],
) -> Mapping[str, Any] | None:
    """Select the newest authoritative check run, or None when there is none.

    ``resolve_run`` maps a workflow run id to its provenance mapping (as
    returned by :func:`fetch_run_provenance`); it is a parameter so the pure
    selection logic stays testable without subprocesses.
    """
    candidates = authoritative_checks(check_runs, main_sha, resolve_run)
    if not candidates:
        return None
    # Same ordering as the previous inline jq: ascending by started_at, take last.
    newest = sorted(candidates, key=lambda c: str(c.get("started_at") or ""))[-1]
    return {field: newest.get(field) for field in OUTPUT_FIELDS}



# Opt-in typed read path. The legacy CLI remains unchanged until trusted
# observation acquisition and the workflow consumer are separately approved.
_MAX_OBSERVATIONS = 100
_VALIDATION_WORKFLOW = ".github/workflows/agent-os-validation.yml"
_MAIN_REF = "refs/heads/main"
_SHA = re.compile(r"[0-9a-f]{40}")


class EvidenceState(str, Enum):
    UNKNOWN = "api-or-evidence-unknown"
    NO_RUN = "no-observable-run"
    NO_JOB = "no-aggregate-job"
    PENDING = "validation-pending"
    SUCCESS = "executed-aggregate-success"
    FAILED = "validation-infrastructure-unproven"
    REPOSITORY_FAILED = "executed-aggregate-failed"
    CANCELLED = "validation-cancelled"
    WRONG_ORIGIN = "nonauthoritative-evidence"


@dataclass(frozen=True)
class MainEvidenceTarget:
    repository: str
    main_sha: str
    workflow_id: int
    workflow_revision: str  # Git blob of the trusted validation workflow.


@dataclass(frozen=True)
class DispatchEvidence:
    """Provider-bound ingress receipt; never derive this from a run title."""

    target: MainEvidenceTarget
    run_id: int
    run_attempt: int
    verified: bool


@dataclass(frozen=True)
class AggregateEvidence:
    """Canonical job identity plus independently verified execution receipt."""

    job_id: int
    name: str
    run_id: int
    run_attempt: int
    status: str
    conclusion: str | None
    checkout_sha: str | None
    executed_test_count: int | None
    execution_receipt_verified: bool
    aggregate_test_step_conclusion: str | None


@dataclass(frozen=True)
class MainRunEvidence:
    target: MainEvidenceTarget
    run_id: int
    run_number: int
    run_attempt: int
    workflow_path: str
    ref: str
    event: str
    mode: str
    actor: str
    status: str
    conclusion: str | None
    jobs_complete: bool
    jobs: tuple[AggregateEvidence, ...]
    dispatch_receipt: DispatchEvidence | None = None


@dataclass(frozen=True)
class MainEvidenceSnapshot:
    """Construct only from independently acquired trusted provider records.

    Completeness means the target-specific run inventory and any pagination
    are resolved; a transport failure or overflow is not an empty inventory.
    A checkout, receipt flag or identifier supplied by a PR is not this input.
    """

    current_main_sha: str | None
    inventory_complete: bool
    runs: tuple[MainRunEvidence, ...]


@dataclass(frozen=True)
class MainEvidenceSelection:
    state: EvidenceState
    run_id: int | None = None
    job_id: int | None = None
    run_attempt: int | None = None

    @property
    def eligible_baseline(self) -> bool:
        return self.state is EvidenceState.SUCCESS


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _valid_target(target: MainEvidenceTarget) -> bool:
    return (
        isinstance(target, MainEvidenceTarget)
        and type(target.repository) is str
        and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target.repository) is not None
        and type(target.main_sha) is str
        and _SHA.fullmatch(target.main_sha) is not None
        and _positive_int(target.workflow_id)
        and type(target.workflow_revision) is str
        and _SHA.fullmatch(target.workflow_revision) is not None
    )


def _strict_origin(run: MainRunEvidence, target: MainEvidenceTarget) -> bool:
    if run.target != target or run.ref != _MAIN_REF or run.workflow_path != _VALIDATION_WORKFLOW:
        return False
    if run.event == "push":
        return run.mode == "push" and run.dispatch_receipt is None
    receipt = run.dispatch_receipt
    return (
        run.event == "workflow_dispatch"
        and run.mode == "main-health-recovery"
        and run.actor == SANCTIONED_DISPATCH_ACTOR
        and isinstance(receipt, DispatchEvidence)
        and receipt.verified is True
        and receipt.target == target
        and _positive_int(receipt.run_id)
        and _positive_int(receipt.run_attempt)
        and receipt.run_id == run.run_id
        and receipt.run_attempt == run.run_attempt
    )


def select_main_evidence(
    target: MainEvidenceTarget, snapshot: MainEvidenceSnapshot
) -> MainEvidenceSelection:
    """Select the latest qualified producer, then classify its real job.

    Retains the existing main-health projector as the only admission model.
    This function neither grants dispatch authority nor publishes a status.
    """
    unknown = MainEvidenceSelection(EvidenceState.UNKNOWN)
    if (
        not _valid_target(target)
        or not isinstance(snapshot, MainEvidenceSnapshot)
        or snapshot.current_main_sha != target.main_sha
        or snapshot.inventory_complete is not True
        or type(snapshot.runs) is not tuple
        or len(snapshot.runs) > _MAX_OBSERVATIONS
    ):
        return unknown
    if not snapshot.runs:
        return MainEvidenceSelection(EvidenceState.NO_RUN)
    if any(
        not isinstance(run, MainRunEvidence)
        or not _valid_target(run.target)
        or not all(_positive_int(n) for n in (run.run_id, run.run_number, run.run_attempt))
        for run in snapshot.runs
    ):
        return unknown
    matches = [run for run in snapshot.runs if _strict_origin(run, target)]
    if not matches:
        return MainEvidenceSelection(EvidenceState.WRONG_ORIGIN)
    # Source adapter must supply one canonical latest attempt per run.
    # Do not pick one of several contradictory entries or fall back to old green.
    if len({run.run_number for run in matches}) != len(matches) or len(
        {run.run_id for run in matches}
    ) != len(matches):
        return unknown
    run = max(matches, key=lambda item: item.run_number)

    def selected(state: EvidenceState, job_id: int | None = None) -> MainEvidenceSelection:
        return MainEvidenceSelection(state, run.run_id, job_id, run.run_attempt)

    if (
        run.jobs_complete is not True
        or type(run.jobs) is not tuple
        or len(run.jobs) > _MAX_OBSERVATIONS
        or any(not isinstance(job, AggregateEvidence) for job in run.jobs)
    ):
        return selected(EvidenceState.UNKNOWN)
    jobs = [job for job in run.jobs if job.name == CHECK_NAME]
    if not jobs:
        if run.status == "completed" and run.conclusion == "cancelled":
            return selected(EvidenceState.CANCELLED)
        if run.status in ("queued", "in_progress", "waiting", "pending", "requested"):
            return selected(EvidenceState.PENDING)
        return selected(EvidenceState.NO_JOB)
    if len(jobs) != 1:
        return selected(EvidenceState.UNKNOWN)
    job = jobs[0]
    if not all(_positive_int(n) for n in (job.job_id, job.run_id, job.run_attempt)) or (
        job.run_id != run.run_id or job.run_attempt != run.run_attempt
    ):
        return selected(EvidenceState.UNKNOWN)
    if run.status == "completed" and run.conclusion == "cancelled":
        return selected(EvidenceState.CANCELLED, job.job_id)
    pending = ("queued", "in_progress", "waiting", "pending", "requested")
    if run.status in pending or job.status in pending:
        return selected(EvidenceState.PENDING, job.job_id)
    if run.status != "completed" or job.status != "completed":
        return selected(EvidenceState.UNKNOWN, job.job_id)
    if job.conclusion == "cancelled":
        return selected(EvidenceState.CANCELLED, job.job_id)
    if run.conclusion != "success" or job.conclusion != "success":
        if (
            job.conclusion == "failure"
            and job.aggregate_test_step_conclusion == "failure"
            and job.checkout_sha == target.main_sha
            and job.execution_receipt_verified is True
            and _positive_int(job.executed_test_count)
        ):
            return selected(EvidenceState.REPOSITORY_FAILED, job.job_id)
        return selected(EvidenceState.FAILED, job.job_id)
    if (
        job.checkout_sha != target.main_sha
        or job.execution_receipt_verified is not True
        or not _positive_int(job.executed_test_count)
        or job.aggregate_test_step_conclusion != "success"
    ):
        return selected(EvidenceState.UNKNOWN, job.job_id)
    return selected(EvidenceState.SUCCESS, job.job_id)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Select authoritative exact-current-main aggregate evidence (#3461)."
    )
    parser.add_argument(
        "--count",
        action="store_true",
        help="Print the number of authoritative candidates instead of the selected check.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    main_sha = os.environ.get("MAIN_HEALTH_SHA", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        print(f"main_health_check_selector: invalid JSON on stdin: {exc}", file=sys.stderr)
        return 2
    check_runs = payload.get("check_runs", [])
    if not isinstance(check_runs, list):
        print("main_health_check_selector: expected a check-runs payload", file=sys.stderr)
        return 2
    if not main_sha or not repo:
        # Without the binding inputs no candidate can be proven authoritative.
        print(
            "main_health_check_selector: MAIN_HEALTH_SHA/GITHUB_REPOSITORY unset; "
            "reporting no evidence (fail-closed)",
            file=sys.stderr,
        )
        selected: Mapping[str, Any] | None = None
        authoritative_total = 0
    else:

        def resolve_run(run_id: str) -> Mapping[str, Any] | None:
            return fetch_run_provenance(repo, run_id)

        authoritative = authoritative_checks(check_runs, main_sha, resolve_run)
        authoritative_total = len(authoritative)
        selected = select_authoritative_check(check_runs, main_sha, resolve_run)
    if args.count:
        print(authoritative_total)
    else:
        print(json.dumps(dict(selected) if selected is not None else {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
