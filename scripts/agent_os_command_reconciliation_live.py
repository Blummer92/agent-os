"""Bounded provider-backed, read-only audit of governed issue-command ingress.

Queries GitHub server-owned comments and workflow runs. Reconstructs command
identity from comments, then treats each exact-run artifact only as evidence,
never as authority. Does not dispatch, retry, post comments, or mutate GitHub.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
import re
from pathlib import Path
from typing import Callable
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

from .agent_os_command_reconciliation import OPERATIONS, REPOSITORY, reconcile

PAGE_SIZE = 100
MAX_PAGES = 5
WINDOW_HOURS = 36
MAX_JSON = 2 * 1024 * 1024
MAX_ZIP = 1 * 1024 * 1024
# The provider job this audit observes does not handle dedicated routes.
# Retain their operation support in the receipt reconciler for other callers.
INGRESS_OPERATIONS = OPERATIONS - {
    "ready-admit", "merge-admit", "validate-draft", "recover-ready", "codespace-start",
}
ISSUE_URL = re.compile(r"https://api\.github\.com/repos/Blummer92/agent-os/issues/([1-9][0-9]*)\Z")
OP = re.compile(r"\A/agent-os ([a-z][a-z0-9-]{0,63})(?:\s|\Z)")


def _timestamp(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError("provider-timestamp-invalid")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("provider-timestamp-invalid") from None


def _pages(fetch_json: Callable[[str], object], endpoint: str, cutoff: datetime,
           *, array_key: str | None = None) -> list[dict]:
    result: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        raw = fetch_json(endpoint + f"&per_page={PAGE_SIZE}&page={page}")
        if array_key is not None:
            if type(raw) is not dict:
                raise ValueError("provider-page-invalid")
            raw = raw.get(array_key)
        if type(raw) is not list or len(raw) > PAGE_SIZE:
            raise ValueError("provider-page-invalid")
        reached_old = False
        for entry in raw:
            if type(entry) is not dict:
                raise ValueError("provider-row-invalid")
            when = _timestamp(entry.get("created_at"))
            if when < cutoff:
                reached_old = True
                break
            result.append(entry)
        if reached_old or len(raw) < PAGE_SIZE:
            return result
    # An overflowing window can silently hide a command. Fail rather than
    # issuing a misleading all-clear on a truncated provider history.
    raise ValueError("provider-audit-window-truncated")


def _artifact_receipt(download: Callable[[str], bytes], artifact_id: int) -> dict:
    raw = download(f"repos/{REPOSITORY}/actions/artifacts/{artifact_id}/zip")
    if type(raw) is not bytes or len(raw) > MAX_ZIP:
        raise ValueError("receipt-archive-unavailable")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        if len(files) != 1 or files[0].filename != "command-reconciliation.json":
            raise ValueError("receipt-archive-invalid")
        if files[0].file_size > 32768:
            raise ValueError("receipt-too-large")
        content = archive.read(files[0])
    receipt = json.loads(content)
    if type(receipt) is not dict:
        raise ValueError("receipt-not-object")
    return receipt


def _ingress_job_state(fetch_json: Callable[[str], object], run_id: int) -> str:
    """Separate an expected skipped ingress from a started job missing evidence.

    The run's overall conclusion cannot establish whether this conditional job
    ran. Jobs are separately returned by GitHub, not supplied by the receipt.
    Unknown/truncated inventories are blockers, never successful exclusions.
    """
    response = fetch_json(f"repos/{REPOSITORY}/actions/runs/{run_id}/jobs?per_page=100")
    if (type(response) is not dict or type(response.get("jobs")) is not list
            or type(response.get("total_count")) is not int
            or response["total_count"] != len(response["jobs"])
            or len(response["jobs"]) > PAGE_SIZE):
        return "unknown"
    jobs = [x for x in response["jobs"] if type(x) is dict
            and x.get("name") == "Validate and transport bounded Agent OS invocation"]
    if len(jobs) != 1 or jobs[0].get("status") != "completed":
        return "unknown"
    conclusion = jobs[0].get("conclusion")
    if conclusion == "skipped":
        return "skipped"
    if conclusion in {"success", "failure", "cancelled", "timed_out", "neutral", "action_required"}:
        return "started"
    return "unknown"


def observe(fetch_json: Callable[[str], object], download: Callable[[str], bytes],
            *, now: datetime) -> dict:
    if now.tzinfo is None:
        raise ValueError("utc-time-required")
    cutoff = now.astimezone(timezone.utc) - timedelta(hours=WINDOW_HOURS)
    comments = _pages(
        fetch_json, f"repos/{REPOSITORY}/issues/comments?sort=created&direction=desc",
        cutoff,
    )
    issue_cache: dict[int, object] = {}
    selected: list[dict] = []
    edited_source_comments = 0
    for row in comments:
        author = row.get("user")
        if not isinstance(author, dict) or type(author.get("id")) is not int or author["id"] != 32861845:
            continue
        body = row.get("body")
        if type(body) is not str or len(body.encode("utf-8")) > 1048576:
            continue
        operation = OP.match(body)
        if operation is None or operation.group(1) not in INGRESS_OPERATIONS:
            continue
        # GitHub's present-day comment body is mutable. Do not silently treat
        # edited command text as immutable source evidence.
        if _timestamp(row.get("updated_at")) != _timestamp(row.get("created_at")):
            edited_source_comments += 1
        url = row.get("issue_url")
        match = ISSUE_URL.fullmatch(url) if type(url) is str else None
        if match is None or type(row.get("id")) is not int or row["id"] <= 0:
            raise ValueError("source-comment-identity-invalid")
        issue = int(match.group(1))
        if issue not in issue_cache:
            issue_cache[issue] = fetch_json(f"repos/{REPOSITORY}/issues/{issue}")
        issue_data = issue_cache[issue]
        if (type(issue_data) is not dict or issue_data.get("number") != issue):
            raise ValueError("source-issue-identity-invalid")
        if "pull_request" in issue_data:
            continue
        selected.append(dict(repository=REPOSITORY, issue_number=issue,
                             comment_id=row["id"], actor="Blummer92",
                             operation=operation.group(1)))
    if len(selected) > 500:
        raise ValueError("provider-command-set-too-large")
    # Server-generated workflow runs are a separate authority from comments.
    runs = _pages(
        fetch_json,
        f"repos/{REPOSITORY}/actions/workflows/agent-os-governed-invocation.yml/runs?event=issue_comment",
        cutoff, array_key="workflow_runs",
    )
    known = {(x["issue_number"], x["comment_id"], x["operation"]) for x in selected}
    observed: list[dict] = []
    missing_artifacts: list[int] = []
    skipped_non_ingress_runs: list[int] = []
    unknown_run_ids: list[int] = []
    unmatched_receipt_runs: list[int] = []
    for run in runs:
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if (type(run_id) is not int or run_id <= 0
                or type(attempt) is not int or attempt <= 0
                or run.get("event") != "issue_comment"
                or run.get("path") != ".github/workflows/agent-os-governed-invocation.yml"
                or run.get("repository", {}).get("full_name") != REPOSITORY):
            raise ValueError("source-run-identity-invalid")
        listing = fetch_json(f"repos/{REPOSITORY}/actions/runs/{run_id}/artifacts?per_page=100")
        if (type(listing) is not dict or type(listing.get("artifacts")) is not list
                or listing.get("total_count") != len(listing["artifacts"])
                or len(listing["artifacts"]) > PAGE_SIZE):
            raise ValueError("source-artifact-list-invalid")
        name = f"agent-os-command-receipt-{run_id}-{attempt}"
        artifacts = [a for a in listing["artifacts"] if a.get("name") == name
                     and a.get("expired") is False and type(a.get("id")) is int]
        if len(artifacts) > 1:
            raise ValueError("duplicate-provider-artifact")
        job_state = _ingress_job_state(fetch_json, run_id)
        if not artifacts:
            if job_state == "skipped":
                skipped_non_ingress_runs.append(run_id)
            elif job_state == "started":
                missing_artifacts.append(run_id)
            else:
                unknown_run_ids.append(run_id)
            continue
        if job_state != "started":
            # Even an apparent receipt cannot certify a skipped or unknown job.
            unknown_run_ids.append(run_id)
            continue
        receipt = _artifact_receipt(download, artifacts[0]["id"])
        identity = (receipt.get("issue_number"), receipt.get("comment_id"),
                    receipt.get("operation"))
        if identity not in known:
            # Covers deleted commands and edits to different or non-command
            # text. A historic receipt may not disappear from the audit just
            # because the mutable live comment no longer matches it.
            unmatched_receipt_runs.append(run_id)
            continue
        observed.append(dict(repository=REPOSITORY, event="issue_comment",
                             operation=identity[2], run_id=run_id,
                             run_attempt=attempt, receipt=receipt))
    findings = reconcile(selected, observed)
    return dict(schema_version=1, repository=REPOSITORY,
                window_hours=WINDOW_HOURS, comments_considered=len(comments),
                source_commands=len(selected), source_runs=len(runs),
                missing_artifact_runs=len(missing_artifacts),
                skipped_non_ingress_runs=len(skipped_non_ingress_runs),
                unknown_run_count=len(unknown_run_ids),
                unmatched_receipt_runs=len(unmatched_receipt_runs),
                edited_source_comments=edited_source_comments,
                findings=findings, external_writes=0, auto_retries=0)


class _NoCredentialRedirect(HTTPRedirectHandler):
    """Artifact download URLs are external signed storage URLs, not GitHub API.

    Never forward the GitHub bearer credential or API headers to any redirect
    destination, even when it happens to be another GitHub-controlled host.
    """
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit
        if urlsplit(newurl).scheme != "https":
            raise ValueError("artifact-redirect-not-https")
        target = super().redirect_request(request, fp, code, msg, headers, newurl)
        if target is not None:
            for name in ("Authorization", "X-GitHub-Api-Version"):
                target.remove_header(name)
                target.unredirected_hdrs.pop(name, None)
        return target


def _client(token: str):
    if type(token) is not str or not token:
        raise ValueError("read-only-github-token-required")
    opener = build_opener(_NoCredentialRedirect())
    def read(url: str, *, binary: bool = False):
        req = Request("https://api.github.com/" + url,
                      headers={"Authorization": "Bearer " + token,
                               "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})
        with opener.open(req, timeout=20) as response:
            data = response.read(MAX_JSON + 1)
        if len(data) > MAX_JSON:
            raise ValueError("provider-response-oversized")
        return data if binary else json.loads(data)
    return lambda path: read(path), lambda path: read(path, binary=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    fetch_json, download = _client(os.environ.get("GITHUB_TOKEN", ""))
    outcome = observe(fetch_json, download, now=datetime.now(timezone.utc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(outcome, sort_keys=True, separators=(",", ":")) + "\n")
    # Do not certify history completeness or external effects with a green
    # report if an accepted command cannot be associated with a run artifact.
    gaps = sum(x["reconciliation_status"] in (
        "no-started-run-receipt", "duplicate-or-replayed-attempt",
        "receipt-invalid-or-incomplete") for x in outcome["findings"])
    print(json.dumps({"commands": outcome["source_commands"], "gaps": gaps,
                      "unbound_runs": outcome["missing_artifact_runs"],
                      "unknown_runs": outcome["unknown_run_count"],
                      "unmatched_receipts": outcome["unmatched_receipt_runs"],
                      "edited_commands": outcome["edited_source_comments"]}))
    return 1 if any((gaps, outcome["missing_artifact_runs"],
                     outcome["unknown_run_count"], outcome["unmatched_receipt_runs"],
                     outcome["edited_source_comments"])) else 0


if __name__ == "__main__":
    raise SystemExit(main())
