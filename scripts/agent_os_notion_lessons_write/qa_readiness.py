"""Read-only Actions ingress; a CI success is not a verified lesson finding."""

from __future__ import annotations

import json
import os
import re
from functools import partial

from ..agent_os_required_check import (
    AUTHORITATIVE_STATUS_CONTEXT, certified_attempt, select_trusted_status,
)
from .admission import REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, _get

VALIDATION_WORKFLOW_ID = 314047915
VALIDATION_PATH = ".github/workflows/agent-os-validation.yml"
_MAX_PAYLOAD = 512 * 1024
_MAX_STATUSES = 1024 * 1024


def _required_aggregate_ran(read, head: str, run_id: int, attempt: int) -> bool:
    """The required aggregate passed in exactly this validation attempt.

    A Validation Gate run can conclude success while its aggregate job was
    skipped (every Draft PR run). Only the trusted required-check status,
    certified to this run attempt, shows that the aggregate actually ran.
    """
    # Newest first; the newest trusted status is always on the first page.
    statuses = read(f"/commits/{head}/statuses?per_page=100")
    if type(statuses) is not list:
        return False
    trusted = select_trusted_status(statuses, AUTHORITATIVE_STATUS_CONTEXT)
    return (
        trusted is not None and trusted.get("state") == "success"
        and certified_attempt(trusted, REPOSITORY) == (run_id, attempt)
    )


def _repo_id(record: dict, key: str) -> object:
    value = record.get(key)
    return value.get("id") if type(value) is dict else None


def _pr_head_current(read, pr_number: int, head: str) -> bool:
    """The PR is open against main here, and its head is still ``head``."""
    current = read(f"/pulls/{pr_number}")
    return not (
        current.get("number") != pr_number or current.get("state") != "open"
        or current["base"].get("ref") != "main"
        or _repo_id(current["base"], "repo") != REPOSITORY_ID
        or _repo_id(current["head"], "repo") != REPOSITORY_ID
        or current["head"].get("sha") != head
    )


def inspect_completed_run(event, *, event_name, workflow_ref, read,
                          read_assignment_for_pr=None, qa_reader=None) -> str:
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
    # Event payload alone is not trusted; independently recheck REST below.
    if notice.get("conclusion") != "success":
        return "untrusted-or-unsuccessful-run"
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
            or source.get("conclusion") != "success"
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
        if not _pr_head_current(read, pr_number, head):
            return "untrusted-or-stale-pr-head"
        if not _required_aggregate_ran(read, head, run_id, attempt):
            return "required-aggregate-not-established"
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return "github-evidence-unavailable"
    # A completed successful validation run is NOT the independent QA verdict.
    # The hosted workflow supplies no protected assignment lookup or reader.
    if read_assignment_for_pr is None and qa_reader is None:
        return "independent-lesson-finding-unavailable"
    try:
        # Reuse the authenticated QA-v2 readback from #4422: it checks the
        # reader type, exact repository/PR/head/assignment, a pass verdict and
        # two identical signed reads. Do not restate those checks here.
        from .qa_v2_assignment_readback import resolve_verified_qa_for_pr

        outcome = resolve_verified_qa_for_pr(
            pr_number, head,
            read_assignment_for_pr=read_assignment_for_pr, qa_reader=qa_reader,
        )
        if outcome is None:
            return "independent-qa-evidence-unverified"
        # The live head must still match after the signed read. This ingress
        # is observational: it cannot qualify a CKR5 lesson, stage an event,
        # post a PR comment or grant publication.
        if not _pr_head_current(read, pr_number, head):
            return "independent-qa-evidence-changed"
        # The authoritative aggregate is mutable. It can be revoked while
        # the independently signed QA-v2 outcome is read, so recheck its
        # exact run/attempt certification at the final observation boundary.
        # Reuse the canonical verifier; this does not grant a learning action.
        if not _required_aggregate_ran(read, head, run_id, attempt):
            return "independent-qa-evidence-changed"
        return "independent-qa-outcome-observed-no-learning-proposal"
    except Exception:
        return "independent-qa-evidence-unavailable"


def _probe_get(path: str, *, qa_read_token: str):
    if path.startswith("/commits/"):
        return _get(path, qa_read_token=qa_read_token, expect=list, max_bytes=_MAX_STATUSES)
    return _get(path, qa_read_token=qa_read_token)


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
        read=partial(_probe_get, qa_read_token=os.environ.get("GITHUB_TOKEN", "")),
    )
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"### Automatic lesson draft: no write\n\nDisposition: `{reason}`\n")


if __name__ == "__main__":
    main()
