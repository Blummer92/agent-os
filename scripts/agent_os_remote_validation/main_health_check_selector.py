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

* a ``push`` to main,
* a scheduled recovery from the registered validator on main, or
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
from typing import Any

CHECK_NAME = "Run aggregate validation"
OUTPUT_FIELDS = ("status", "conclusion", "details_url", "started_at", "completed_at")

_RUN_ID_RE = re.compile(r"actions/runs/(\d+)")

# The only sanctioned non-push origin of main-health evidence: a diagnostic
# dispatch issued by the validation workflow itself via its GITHUB_TOKEN.
SANCTIONED_DISPATCH_ACTOR = "github-actions[bot]"
VALIDATION_WORKFLOW_ID = 314047915
VALIDATION_WORKFLOW_PATH = ".github/workflows/agent-os-validation.yml"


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
                "{event, head_sha, head_branch, workflow_id, path, run_attempt, actor: .triggering_actor.login}",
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
    if event == "schedule":
        return (
            provenance.get("workflow_id") == VALIDATION_WORKFLOW_ID
            and provenance.get("path") == VALIDATION_WORKFLOW_PATH
            and provenance.get("head_branch") == "main"
        )
    if event == "workflow_dispatch" and provenance.get("actor") == SANCTIONED_DISPATCH_ACTOR:
        return True
    return False


def _scheduled_success_ran_tests(
    job: Mapping[str, Any] | None,
    run_id: str,
    provenance: Mapping[str, Any],
    main_sha: str,
) -> bool:
    if (
        not isinstance(job, Mapping)
        or str(job.get("run_id")) != run_id
        or type(provenance.get("run_attempt")) is not int
        or job.get("run_attempt") != provenance["run_attempt"]
        or job.get("head_sha") != main_sha
        or job.get("name") != CHECK_NAME
        or job.get("status") != "completed"
        or job.get("conclusion") != "success"
        or not isinstance(job.get("steps"), list)
    ):
        return False
    return all(
        [step.get("conclusion") for step in job["steps"]
         if isinstance(step, Mapping) and step.get("name") == name] == ["success"]
        for name in ("Verify aggregate checkout identity", CHECK_NAME, "Upload aggregate JUnit evidence")
    )


def fetch_validation_job(repo: str, details_url: object) -> Mapping[str, Any] | None:
    if not isinstance(details_url, str):
        return None
    match = re.fullmatch(
        rf"https://github\.com/{re.escape(repo)}/actions/runs/[1-9][0-9]*/job/([1-9][0-9]*)",
        details_url,
    )
    if not match:
        return None
    try:
        completed = subprocess.run(
            ["gh", "api", f"/repos/{repo}/actions/jobs/{match[1]}"],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if completed.returncode:
            return None
        job = json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
    return job if isinstance(job, dict) and str(job.get("id")) == match[1] else None


def _gh_json(path: str) -> Mapping[str, Any] | None:
    """Read trusted GitHub Actions metadata; unavailable evidence stays unavailable."""
    try:
        reply = subprocess.run(
            ["gh", "api", path], capture_output=True, text=True,
            timeout=60, check=False,
        )
        return json.loads(reply.stdout) if reply.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def recover_main_push_checks(repo: str, main_sha: str) -> list[Mapping[str, Any]]:
    """Recover named checks from their exact push jobs when the check index is empty.

    GitHub's check-runs index can omit an already completed aggregate. The
    workflow run and job endpoints must independently agree on the workflow,
    main commit, run attempt and actual test/JUnit steps before success counts.
    """
    if (not re.fullmatch(r"[0-9a-f]{40}", main_sha)
            or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) is None):
        return []
    path = (f"/repos/{repo}/actions/workflows/{VALIDATION_WORKFLOW_ID}/runs"
            f"?event=push&branch=main&head_sha={main_sha}&per_page=100")
    listing = _gh_json(path)
    if not isinstance(listing, Mapping):
        return []
    runs = listing.get("workflow_runs")
    if (not isinstance(runs, list) or type(listing.get("total_count")) is not int
            or listing["total_count"] != len(runs)):
        return []
    recovered: list[Mapping[str, Any]] = []
    for run in runs:
        if (not isinstance(run, Mapping) or run.get("event") != "push"
                or run.get("head_sha") != main_sha or run.get("head_branch") != "main"
                or run.get("workflow_id") != VALIDATION_WORKFLOW_ID
                or run.get("path") != VALIDATION_WORKFLOW_PATH
                or type(run.get("run_attempt")) is not int
                or type(run.get("id")) is not int
                or run["id"] < 1):
            continue
        run_id = str(run["id"])
        jobs = _gh_json(
            f"/repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
        if not isinstance(jobs, Mapping):
            continue
        entries = jobs.get("jobs")
        if (not isinstance(entries, list) or type(jobs.get("total_count")) is not int
                or jobs["total_count"] != len(entries)):
            continue
        for job in entries:
            if (not isinstance(job, Mapping) or job.get("name") != CHECK_NAME
                    or type(job.get("id")) is not int or job["id"] < 1
                    or str(job.get("run_id")) != run_id
                    or job.get("run_attempt") != run["run_attempt"]
                    or job.get("head_sha") != main_sha
                    or job.get("status") not in ("queued", "in_progress", "completed")
                    or job.get("conclusion") not in (None, "success", "failure",
                                                     "cancelled", "timed_out")):
                continue
            if job["status"] == "completed":
                if job["conclusion"] is None:
                    continue
                if job["conclusion"] == "success" and not _scheduled_success_ran_tests(
                    job, run_id, run, main_sha
                ):
                    continue
            elif job["conclusion"] is not None:
                continue
            url = f"https://github.com/{repo}/actions/runs/{run_id}/job/{job['id']}"
            if job.get("html_url") != url:
                continue
            recovered.append({
                "status": job["status"], "conclusion": job["conclusion"],
                "details_url": url, "started_at": job.get("started_at"),
                "completed_at": job.get("completed_at"),
            })
    return recovered


def authoritative_checks(
    check_runs: Sequence[Mapping[str, Any]],
    main_sha: str,
    resolve_run: Callable[[str], Mapping[str, Any] | None],
    resolve_job: Callable[[object], Mapping[str, Any] | None] | None = None,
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
        provenance = provenance_cache[run_id]
        if provenance is None or not is_authoritative(provenance, main_sha):
            continue
        if provenance.get("event") == "schedule":
            if check.get("conclusion") == "skipped":
                continue
            if check.get("conclusion") == "success" and (
                resolve_job is None or not _scheduled_success_ran_tests(
                    resolve_job(check.get("details_url")), run_id, provenance, main_sha
                )
            ):
                continue
        authoritative.append(check)
    return authoritative


def select_authoritative_check(
    check_runs: Sequence[Mapping[str, Any]],
    main_sha: str,
    resolve_run: Callable[[str], Mapping[str, Any] | None],
    resolve_job: Callable[[object], Mapping[str, Any] | None] | None = None,
) -> Mapping[str, Any] | None:
    """Select the newest authoritative check run, or None when there is none.

    ``resolve_run`` maps a workflow run id to its provenance mapping (as
    returned by :func:`fetch_run_provenance`); it is a parameter so the pure
    selection logic stays testable without subprocesses.
    """
    candidates = authoritative_checks(check_runs, main_sha, resolve_run, resolve_job)
    if not candidates:
        return None
    # Same ordering as the previous inline jq: ascending by started_at, take last.
    newest = sorted(candidates, key=lambda c: str(c.get("started_at") or ""))[-1]
    return {field: newest.get(field) for field in OUTPUT_FIELDS}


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
        output = 0 if args.count else {}
    else:
        def resolve_run(run_id: str) -> Mapping[str, Any] | None:
            return fetch_run_provenance(repo, run_id)

        def resolve_job(details_url: object) -> Mapping[str, Any] | None:
            return fetch_validation_job(repo, details_url)

        checks = authoritative_checks(check_runs, main_sha, resolve_run, resolve_job)
        if not checks:
            checks = recover_main_push_checks(repo, main_sha)
        if args.count:
            output = len(checks)
        else:
            newest = max(checks, key=lambda c: str(c.get("started_at") or "")) if checks else None
            output = ({field: newest.get(field) for field in OUTPUT_FIELDS}
                      if newest else {})
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
