"""Default-branch-only, data-only publisher for a future trusted CI status.

This is a staged, non-required status; no existing merge rule is changed by it.
Never execute source-run code, checked-out PR code, or downloaded artifacts here.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable

CONTEXT = "agent-os/trusted-aggregate-pilot"
SOURCE_PATH = ".github/workflows/agent-os-validation.yml"
PAGE_SIZE = 100
# Changes to CI authority need an independently governed change path before this
# pilot status can be required. Conservatively reject source-trust modifications.
AUTHORITY_PATHS = frozenset({
    SOURCE_PATH,
    ".github/workflows/agent-os-trusted-status-pilot.yml",
    "scripts/agent_os_trusted_status_publisher.py",
    "scripts/validate-all.sh",
    "scripts/ci-local.sh",
    "scripts/ci-coverage-suites.tsv",
    "scripts/ci-branch-coverage.ini",
    "scripts/agent_os_aggregate_gate.py",
    "scripts/agent_os_ci_test_completeness.py",
    "scripts/agent_os_ci_junit_diff.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_gate_revalidate.py",
    "scripts/agent_os_frontend_checks.py",
    # Four direct pip / editable-project inputs installed in both the plan
    # and aggregate jobs of agent-os-validation.yml.
    "requirements-dev.txt",
    "08_Tooling/workflow-scheduler/requirements.txt",
    "08_Tooling/instructional-materials-coach/pyproject.toml",
    "08_Tooling/notion-navigation-client/pyproject.toml",
    # npm ci consumes a package manifest and lockfile for the focused plan.
    "08_Tooling/instructional-materials-coach/picture-perfect-coach/package.json",
    "08_Tooling/instructional-materials-coach/picture-perfect-coach/package-lock.json",
})
AUTHORITY_PREFIXES = (
    "scripts/agent_os_ci_",
    "scripts/agent_os_remote_validation/",
    ".github/actions/",
    ".github/workflows/",
    # The CKR6 mutation gate and comment revalidation entry modules are listed
    # in AUTHORITY_PATHS, but protecting only the entry points leaves their
    # transitive import closure open: the pull_request gate job installs and
    # executes these packages from the PR head, so a PR that modified any
    # module the gate imports (the trusted-read layer, the envelope parser,
    # or anything they reach) would change the gate's decision inputs while
    # the publisher certified the change. Every repo package that executes on
    # import of the two entry modules is therefore authority-covered. The
    # regression test recomputes the live import closure and fails on drift.
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/",
    "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/",
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/",
    "scripts/agent_os_candidate_packet/",
    "scripts/agent_os_execution_capabilities/",
    "scripts/agent_os_execution_checkpoint/",
    "scripts/agent_os_execution_interface/",
    "scripts/agent_os_github_git_objects/",
    "scripts/agent_os_github_issue_provider/",
    "scripts/agent_os_issue_acceptance/",
)
AUTHORITY_SUFFIXES = ("/conftest.py",)
# Dependencies are selected dynamically by some validation branches. Reject
# *any* package/test runner configuration change rather than assuming the four
# direct pip inputs above are the exhaustive future authority surface.
AUTHORITY_FILENAMES = frozenset({
    "ruff.toml", ".ruff.toml",
    "pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "pytest.ini",
    "package.json", "package-lock.json", "npm-shrinkwrap.json",
    "pnpm-lock.yaml", "yarn.lock", "uv.lock", "Pipfile", "Pipfile.lock",
})


def touches_authority(paths: set[str]) -> bool:
    def is_authority_path(path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        return (
            path in AUTHORITY_PATHS
            or path in {"tests/conftest.py", "07_Agent_Tests/validate-repo-structure.sh"}
            or path.startswith(AUTHORITY_PREFIXES)
            or path.endswith(AUTHORITY_SUFFIXES)
            or name in AUTHORITY_FILENAMES
            or name == "conftest.py"
            or (name.startswith("requirements") and name.endswith(".txt"))
        )

    return any(is_authority_path(path) for path in paths)


JOBS = (
    "Run validation plan",
    "Run aggregate validation",
    "Run frontend checks",
    "Agent OS aggregate gate",
)
# Reviewed non-authorizing reporting and recovery jobs cannot satisfy required jobs.
OPTIONAL_JOBS = frozenset({
    "Check whether exact main needs validation",
    "jscpd duplicate-code advisory",
    "pyan3 call-graph advisory",
    "Python quality pilot (advisory)",
})
KNOWN_JOBS = frozenset(JOBS) | OPTIONAL_JOBS
REQUIRED_STEPS = {
    "Run aggregate validation": (
        "Verify aggregate checkout identity",
        "Run aggregate validation",
        "Upload aggregate JUnit evidence",
    ),
    "Run frontend checks": ("Run applicable frontend checks",),
    "Agent OS aggregate gate": ("Enforce authoritative aggregate disposition",),
}
# Ready-for-Review may legitimately reuse a prior exact-head aggregate. Provider
# job records can prove the *shape* of that reuse, but not the original JUnit,
# status producer, or previous run's source/attempt association. Never certify
# reuse from step names alone: it is a non-certifying pending disposition.
REUSE_STEP_CONCLUSIONS = {
    "Set up job": "success",
    "Check out workflow source for ingress verification": "skipped",
    "Admit exact-head Draft final candidate": "skipped",
    "Resolve authoritative candidate identity": "success",
    "Reuse valid exact-head aggregate evidence": "success",
    "Publish authoritative aggregate pending status": "skipped",
    "Check out repository": "skipped",
    "Check out admitted candidate commit": "skipped",
    "Verify aggregate checkout identity": "skipped",
    "Recover missing exact-current main aggregate evidence": "skipped",
    "Stop candidate while exact-current main recovery runs": "skipped",
    "Project exact-current main health": "skipped",
    "Set up Python": "skipped",
    "Install validation dependencies": "skipped",
    "Run aggregate validation": "skipped",
    "Record not-executed infrastructure receipt": "skipped",
    "Upload aggregate JUnit evidence": "skipped",
    "Publish validation summary": "success",
    "Complete job": "success",
}


REUSE_MARKER = "Reuse valid exact-head aggregate evidence"
RETIRED_RECOVERY_STEPS = frozenset({
    "Recover missing exact-current main aggregate evidence",
    "Stop candidate while exact-current main recovery runs",
})
REVIEWED_DIRECT_STEPS = frozenset({"Upload branch coverage evidence"})
REVIEWED_AGGREGATE_POST_STEPS = frozenset({
    "Post Check out workflow source for ingress verification",
    "Post Check out repository",
    "Post Check out admitted candidate commit",
    "Post Set up Python",
})
DIRECT_AGGREGATE_STEPS = (
    REUSE_STEP_CONCLUSIONS.keys() - {REUSE_MARKER} - RETIRED_RECOVERY_STEPS
    | REVIEWED_DIRECT_STEPS | REVIEWED_AGGREGATE_POST_STEPS
)


def _provider_observed_reuse(steps: list[dict[str, Any]]) -> bool:
    # Match the entire provider-observed job (including GitHub's setup and
    # completion steps). Any extra, omitted, duplicated, or mixed step rejects
    # reuse; the shape alone still cannot certify its original producer.
    if len(steps) != len(REUSE_STEP_CONCLUSIONS):
        return False
    seen: set[str] = set()
    for step in steps:
        name = step["name"]  # evaluate() already checked step types.
        if name not in REUSE_STEP_CONCLUSIONS or name in seen:
            return False
        if step["conclusion"] != REUSE_STEP_CONCLUSIONS[name]:
            return False
        if step.get("status") != "completed":
            return False
        seen.add(name)
    return len(seen) == len(REUSE_STEP_CONCLUSIONS)


SHA = re.compile(r"[0-9a-f]{40}\Z")


def result(state: str | None, description: str) -> dict[str, Any]:
    return {"state": state, "description": description[:140], "context": CONTEXT}


def api(endpoint: str) -> Any:
    """Read provider-owned GitHub objects; never print response on API failure."""
    p = subprocess.run(["gh", "api", endpoint], text=True, capture_output=True, check=False, timeout=45)
    if p.returncode:
        raise RuntimeError("GitHub provider request failed")
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("GitHub provider response is invalid JSON") from exc


def jobs_for_attempt(repository: str, run_id: int, attempt: int) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for page in range(1, 21):
        data = api(f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page={PAGE_SIZE}&page={page}")
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise ValueError("provider jobs payload is malformed")
        batch = data["jobs"]
        jobs.extend(batch)
        if len(batch) < PAGE_SIZE:
            return jobs
    raise ValueError("provider jobs pagination incomplete")


def changed_paths(repository: str, pr_number: int) -> set[str]:
    paths: set[str] = set()
    for page in range(1, 21):
        data = api(f"repos/{repository}/pulls/{pr_number}/files?per_page={PAGE_SIZE}&page={page}")
        if not isinstance(data, list):
            raise ValueError("provider files payload is malformed")
        for f in data:
            if not isinstance(f, dict) or not isinstance(f.get("filename"), str):
                raise ValueError("provider file entry is malformed")
            paths.add(f["filename"])
            if isinstance(f.get("previous_filename"), str):
                paths.add(f["previous_filename"])
        if len(data) < PAGE_SIZE:
            if not paths:
                raise ValueError("PR changed-file set is empty")
            return paths
    raise ValueError("provider files pagination incomplete")


def lookup_pr(repository: str, head_sha: str, branch: str) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []
    for page in range(1, 21):
        data = api(f"repos/{repository}/commits/{head_sha}/pulls?per_page={PAGE_SIZE}&page={page}")
        if not isinstance(data, list):
            raise ValueError("provider associated PRs payload is malformed")
        # Reject malformed provider entries even when another PR matches.
        if any(not isinstance(p, dict) for p in data):
            raise ValueError("provider associated PR entry is malformed")
        matches.extend([p for p in data if p.get("state") == "open"
                        and p.get("draft") is False
                        and p.get("base", {}).get("ref") == "main"
                        and p.get("base", {}).get("repo", {}).get("full_name") == repository
                        and p.get("head", {}).get("sha") == head_sha
                        and p.get("head", {}).get("ref") == branch
                        and p.get("head", {}).get("repo", {}).get("full_name") == repository])
        if len(data) < PAGE_SIZE:
            break
    else:
        raise ValueError("provider associated PR pagination incomplete")
    if len(matches) > 1:
        raise ValueError("ambiguous source PR association")
    if not matches:
        return None
    candidate = matches[0]
    number = candidate.get("number")
    if type(number) is not int or number <= 0:
        raise ValueError("source PR number is malformed")
    # The association identifies a candidate; the current numbered PR proves it.
    return _current_pr(repository, number, head_sha, branch)


def _current_pr(repository: str, number: int, head_sha: str, branch: str) -> dict[str, Any] | None:
    current = api(f"repos/{repository}/pulls/{number}")
    if (not isinstance(current, dict) or type(current.get("number")) is not int
            or current["number"] != number or current.get("head", {}).get("sha") != head_sha):
        return None
    if current.get("state") != "open" or current.get("draft") is not False:
        return None
    if current.get("head", {}).get("repo", {}).get("full_name") != repository:
        return None
    if current.get("head", {}).get("ref") != branch:
        return None
    if current.get("base", {}).get("repo", {}).get("full_name") != repository:
        return None
    if current.get("base", {}).get("ref") != "main":
        return None
    return current


def latest_attempt(repository: str, workflow_id: int, sha: str) -> tuple[int, int] | None:
    all_runs: list[dict[str, Any]] = []
    workflow = SOURCE_PATH.rsplit("/", 1)[1]
    for page in range(1, 21):
        data = api(f"repos/{repository}/actions/workflows/{workflow}/runs?head_sha={sha}&event=pull_request&per_page={PAGE_SIZE}&page={page}")
        if not isinstance(data, dict) or not isinstance(data.get("workflow_runs"), list):
            raise ValueError("source run list is malformed")
        batch = data["workflow_runs"]
        if any(not isinstance(r, dict) for r in batch):
            raise ValueError("source run entry is malformed")
        all_runs.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    else:
        raise ValueError("provider source run pagination incomplete")
    runs = [r for r in all_runs if r.get("head_sha") == sha
            and r.get("event") == "pull_request" and r.get("path") == SOURCE_PATH]
    if not runs:
        return None
    if any(type(run.get("workflow_id")) is not int or run["workflow_id"] != workflow_id
           for run in runs):
        raise ValueError("source run workflow identity differs")
    # Validate every matching run before choosing one. With a single row,
    # max() never compares keys, so a malformed created_at could previously
    # authorize publication from unverified provider metadata.
    verified: list[tuple[datetime, int, int]] = []
    for run in runs:
        created_at = run.get("created_at")
        if not isinstance(created_at, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", created_at
        ):
            raise ValueError("latest run created_at is malformed")
        try:
            timestamp = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise ValueError("latest run created_at is malformed") from exc
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
            raise ValueError("latest run identity is malformed")
        verified.append((timestamp, run_id, attempt))
    # Reruns retain a run ID and created_at; use attempt as the tie-breaker.
    newest = max(verified, key=lambda row: (row[0], row[1], row[2]))
    return newest[1], newest[2]


def evaluate(
    source: dict[str, Any], jobs: list[dict[str, Any]], paths: set[str],
    *, protected_shadow: bool = False,
) -> dict[str, Any]:
    if not isinstance(source, dict):
        return result("error", "Malformed source evidence")
    repo = source.get("repository")
    repo = repo.get("full_name") if isinstance(repo, dict) else None
    if not isinstance(repo, str) or not _eligible_source(source, repo):
        return result("error", "Malformed source evidence")
    if not isinstance(paths, set) or not paths or any(
        not isinstance(path, str) or not path for path in paths
    ):
        return result("error", "Malformed changed-file evidence")
    # A protected reader may observe the intentionally failing legacy final gate,
    # but every underlying independently verified producer must have succeeded.
    allowed = ("success", "failure") if protected_shadow else ("success",)
    if source.get("conclusion") not in allowed:
        return result("failure", "Source validation run did not finish successfully")
    if not isinstance(jobs, list):
        return result("error", "Malformed job evidence")
    selected = {}
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        if not isinstance(name, str) or name not in KNOWN_JOBS or name in selected:
            return result("error", "Unexpected, malformed, or duplicate job evidence")
        selected[name] = job
    required_jobs = JOBS[:-1] if protected_shadow else JOBS
    reuse_observed = False
    for name in required_jobs:
        job = selected.get(name)
        if job is None:
            return result("error", f"Required job missing or ambiguous: {name}")
        if job.get("conclusion") != "success":
            return result("failure", f"Required job did not succeed: {name}")
        if job.get("status", "completed") != "completed":
            return result("error", f"Required job not completed: {name}")
        steps = job.get("steps")
        if not isinstance(steps, list):
            return result("error", f"Step evidence unavailable: {name}")
        seen = {}
        for step in steps:
            step_name = step.get("name") if isinstance(step, dict) else None
            conclusion = step.get("conclusion") if isinstance(step, dict) else None
            if (not isinstance(step_name, str) or not step_name or step_name in seen
                    or not isinstance(conclusion, str) or not conclusion
                    or step.get("status", "completed") != "completed"):
                return result("error", f"Malformed step evidence: {name}")
            seen[step_name] = conclusion
        if name == "Run aggregate validation":
            if REUSE_MARKER in seen:
                if not _provider_observed_reuse(steps):
                    return result("error", "Malformed or mixed aggregate reuse evidence")
                reuse_observed = True
                continue
            if seen.keys() - DIRECT_AGGREGATE_STEPS:
                return result("error", "Unreviewed aggregate step evidence")
        for required in REQUIRED_STEPS.get(name, ()):
            if seen.get(required) != "success":
                return result("error", f"Required step not proven: {required}")
    if touches_authority(paths):
        return result("pending", "Trust review pending: CI authority files changed; not certified")
    if reuse_observed:
        return result("pending", "Aggregate reuse observed; source producer not independently certified")
    if protected_shadow:
        return result("validation-observed", "Source jobs and steps passed; protected proof not checked")
    return result("success", "Trusted pilot: source jobs and steps passed on exact PR head")


def _eligible_source(source: dict[str, Any], repository: str) -> bool:
    repo = source.get("repository")
    sha, branch = source.get("head_sha"), source.get("head_branch")
    return (
        isinstance(repository, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) is not None
        and isinstance(repo, dict) and repo.get("full_name") == repository
        and source.get("event") == "pull_request" and source.get("path") == SOURCE_PATH
        and source.get("status") == "completed"
        and isinstance(sha, str) and SHA.fullmatch(sha) is not None and sha != "0" * 40
        and isinstance(branch, str) and bool(branch)
        and all(type(source.get(key)) is int and source[key] > 0
                for key in ("id", "run_attempt", "workflow_id"))
    )


def decide(
    event: dict[str, Any], repository: str,
    *, protected_completion: Callable[[str, int, str], bool] | None = None,
) -> dict[str, Any]:
    source = event.get("workflow_run") if isinstance(event, dict) else None
    if not isinstance(source, dict) or not _eligible_source(source, repository):
        description = ("Non-PR source: no trusted pilot status published"
                       if not isinstance(source, dict) or source.get("event") != "pull_request"
                       else "Invalid source workflow or run identity: no status published")
        return result(None, description)
    try:
        return _decide(source, repository, protected_completion)
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, AttributeError,
            TypeError, KeyError, OSError, ImportError):
        return result(None, "Provider evidence unavailable: no status published")


def _decide(
    source: dict[str, Any], repository: str,
    protected_completion: Callable[[str, int, str], bool] | None,
) -> dict[str, Any]:
    run_id, attempt, workflow_id = source["id"], source["run_attempt"], source["workflow_id"]
    sha, branch = source["head_sha"], source["head_branch"]
    pr = lookup_pr(repository, sha, branch)
    if pr is None:
        return result(None, "No exact-current Ready PR associated with source run")
    newest = latest_attempt(repository, workflow_id, sha)
    if newest != (run_id, attempt):
        return result(None, "Stale attempt: a newer source run owns this head")
    paths = changed_paths(repository, pr["number"])
    jobs = jobs_for_attempt(repository, run_id, attempt)
    if any(j.get("run_id") != run_id or j.get("run_attempt") != attempt for j in jobs):
        return result("error", "Job identity differs from source run attempt")
    outcome = evaluate(source, jobs, paths, protected_shadow=protected_completion is not None)
    if protected_completion is None or outcome["state"] != "validation-observed":
        return outcome
    if protected_completion(repository, pr["number"], sha) is not True:
        return result("pending", "Protected CKR6 completion not independently verified")
    # The protected read can take time; rebind both provider inputs.
    if (latest_attempt(repository, workflow_id, sha) != (run_id, attempt)
            or _current_pr(repository, pr["number"], sha, branch) is None):
        return result(None, "Head or source attempt changed during protected verification")
    return result("shadow-verified", "Observed current validation and protected CKR6; no status published")


def decide_protected_aggregate(
    event: dict[str, Any], repository: str, *,
    protected_completion: Callable[[str, int, str], bool] | None,
) -> dict[str, Any]:
    """Trusted-host aggregate candidate, not a GitHub status or write grant.

    Reuse the existing provider-observed validation producer and independently
    authenticated CKR6 completion. The ordinary GitHub-hosted gate is blocked
    in autonomous mode; ONLY a separately privileged, approved publisher may
    use this data-only verdict. An ordinary status or worker assertion cannot
    stand in for protected_completion.
    """
    if not callable(protected_completion):
        return result("pending", "Protected CKR6 reader is not installed")
    observed = decide(event, repository, protected_completion=protected_completion)
    if observed["state"] in ("failure", "error"):
        return observed
    if observed["state"] != "shadow-verified":
        return result("pending", "Protected aggregate not independently verified")
    return result("protected-verified", "Validation and protected CKR6 verified; no status published")


def read_protected_completion(repository: str, pr_number: int, sha: str) -> bool:
    """Trusted-host-only reader; never load a status-writer credential."""
    if os.environ.get("AGENT_OS_CKR6_AUTONOMY") != "enabled":
        return False
    from agent_os_execution_service.ckr6_production.autonomous_cli import build_service

    service = build_service(os.environ, with_status_writer=False, verify_status_writer=True)
    proof = service.verify_completed(pr_number, sha)
    return (type(proof.pr_number) is int and proof.pr_number == pr_number
            and proof.repository == repository and proof.head_sha == sha)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--event", type=Path, default=Path(os.getenv("GITHUB_EVENT_PATH", "")))
    p.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY", ""))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--protected-ckr6-shadow", action="store_true",
                      help="verify on a protected host without publishing a status")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository):
        raise SystemExit("Invalid repository identity")
    event = json.loads(args.event.read_text(encoding="utf-8"))
    if not isinstance(event, dict):
        raise SystemExit("Invalid workflow event")
    outcome = decide(
        event, args.repository,
        protected_completion=read_protected_completion if args.protected_ckr6_shadow else None,
    )
    if args.publish and outcome["state"] in ("success", "pending", "failure", "error"):
        # Provider records are not transactional. Narrow the time-of-check gap
        # by reacquiring the exact Ready PR and latest run attempt immediately
        # before the status write. Never publish even a red/pending verdict from
        # an attempt that is no longer authoritative for this PR head.
        source = event["workflow_run"]
        try:
            current_pr = lookup_pr(args.repository, source["head_sha"], source["head_branch"])
            current_attempt = latest_attempt(args.repository, source["workflow_id"], source["head_sha"])
            if current_pr is None or current_attempt != (source["id"], source["run_attempt"]):
                outcome = result(None, "Head or source attempt changed before status publication")
        except (ValueError, RuntimeError, subprocess.TimeoutExpired, AttributeError,
                TypeError, KeyError, OSError):
            outcome = result(None, "Provider recheck unavailable: no status published")
    safe = {"state": outcome["state"], "context": outcome["context"], "description": outcome["description"]}
    print(json.dumps(safe, sort_keys=True))
    if args.publish and outcome["state"] in ("success", "pending", "failure", "error"):
        sha = event["workflow_run"]["head_sha"]
        run_id = event["workflow_run"]["id"]
        cmd = ["gh", "api", "-X", "POST", f"repos/{args.repository}/statuses/{sha}",
               "-f", f"context={CONTEXT}", "-f", f"state={outcome['state']}",
               "-f", f"description={outcome['description']}",
               "-f", f"target_url=https://github.com/{args.repository}/actions/runs/{run_id}"]
        completed = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=45)
        if completed.returncode:
            raise SystemExit("Provider rejected trusted status publication")
    # A published non-certifying pending disposition is a successful reporting
    # operation, NOT a successful trusted attestation. Failures remain red.
    if args.protected_ckr6_shadow:
        return 0 if outcome["state"] == "shadow-verified" else 1
    return 0 if outcome["state"] in (None, "success", "pending") else 1


if __name__ == "__main__":
    raise SystemExit(main())
