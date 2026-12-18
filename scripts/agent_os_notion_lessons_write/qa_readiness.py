"""Read-only Actions ingress; a CI success is not a verified lesson finding."""

from __future__ import annotations

import json
import os
import re
from functools import partial

from .admission import REPOSITORY_ID, WORKFLOW_REF, _get
from .qa_finding_handoff import evaluate_read_only_finding

VALIDATION_WORKFLOW_ID = 314047915
VALIDATION_PATH = ".github/workflows/agent-os-validation.yml"
_MAX_PAYLOAD = 512 * 1024


def _repo_id(record: dict, key: str) -> object:
    value = record.get(key)
    return value.get("id") if type(value) is dict else None


def inspect_completed_run(event, *, event_name, workflow_ref, read,
                          read_attested_finding=None,
                          authenticate_attested_finding=None) -> str:
    if (event_name, workflow_ref) != ("workflow_run", WORKFLOW_REF):
        return "untrusted-workflow-context"
    if (
        type(event) is not dict or event.get("action") != "completed"
        or _repo_id(event, "repository") != REPOSITORY_ID
    ):
        return "untrusted-completion-event"
    notice = event.get("workflow_run")
    if type(notice) is not dict:
        return "untrusted-completion-event"
    run_id = notice.get("id")
    head = notice.get("head_sha")
    attempt = notice.get("run_attempt")
    if (
        type(run_id) is not int or not 0 < run_id < 2**63
        or type(attempt) is not int or not 0 < attempt < 2**31
        or type(head) is not str or re.fullmatch(r"[0-9a-f]{40}", head) is None
    ):
        return "invalid-run-binding"
    try:
        source = read(f"/actions/runs/{run_id}")
        if (
            source.get("id") != run_id or source.get("run_attempt") != attempt
            or source.get("head_sha") != head or source.get("status") != "completed"
            or source.get("workflow_id") != VALIDATION_WORKFLOW_ID
            or source.get("path") != VALIDATION_PATH or source.get("event") != "pull_request"
            or _repo_id(source, "repository") != REPOSITORY_ID
            or _repo_id(source, "head_repository") != REPOSITORY_ID
        ):
            return "untrusted-or-stale-source-run"
        associations = source.get("pull_requests")
        if type(associations) is not list or len(associations) != 1:
            return "ambiguous-pr-binding"
        pr_number = associations[0].get("number")
        if type(pr_number) is not int or not 0 < pr_number <= 9_999_999:
            return "ambiguous-pr-binding"
        current = read(f"/pulls/{pr_number}")
        if (
            current.get("number") != pr_number or current.get("state") != "open"
            or current["base"].get("ref") != "main"
            or _repo_id(current["base"], "repo") != REPOSITORY_ID
            or _repo_id(current["head"], "repo") != REPOSITORY_ID
            or current["head"].get("sha") != head
        ):
            return "untrusted-or-stale-pr-head"
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return "github-evidence-unavailable"
    # Run identity is necessary but not independent CKR5 finding evidence.
    # The hosted job supplies no protected issuer ports, so it fails closed.
    return evaluate_read_only_finding(
        expected_repository="Blummer92/agent-os",
        expected_pr_number=pr_number, expected_head_sha=head,
        validation_run_id=run_id, validation_run_attempt=attempt,
        read_attested=read_attested_finding,
        authenticate_attested=authenticate_attested_finding,
    ).disposition


def main() -> None:
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], "rb") as event_file:
            raw = event_file.read(_MAX_PAYLOAD + 1)
        event = json.loads(raw) if len(raw) <= _MAX_PAYLOAD else None
    except (KeyError, OSError, ValueError):
        event = None
    reason = inspect_completed_run(
        event, event_name=os.environ.get("GITHUB_EVENT_NAME"),
        workflow_ref=os.environ.get("GITHUB_WORKFLOW_REF"),
        read=partial(_get, qa_read_token=os.environ.get("GITHUB_TOKEN", "")),
    )
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"### Automatic lesson draft: no write\n\nDisposition: `{reason}`\n")


if __name__ == "__main__":
    main()
