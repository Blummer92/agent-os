"""Read-only Actions ingress; a CI success is not a verified lesson finding."""

from __future__ import annotations

import json
import os
import re
from functools import partial

from .admission import REPOSITORY_ID, WORKFLOW_REF, _get

VALIDATION_WORKFLOW_ID = 314047915
VALIDATION_PATH = ".github/workflows/agent-os-validation.yml"
_MAX_PAYLOAD = 512 * 1024


def _repo_id(record: dict, key: str) -> object:
    value = record.get(key)
    return value.get("id") if type(value) is dict else None


def inspect_completed_run(event, *, event_name, workflow_ref, read,
                          read_verified_qa=None) -> str:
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
    # A completed successful validation run is NOT the independent QA verdict.
    # The hosted workflow supplies no independently authenticated QA reader.
    if not callable(read_verified_qa):
        return "independent-lesson-finding-unavailable"
    try:
        # Reuse the signed QA-v2 reader's output type; do not define another
        # QA record schema, learning decision enum, or review-key namespace.
        # This callback must be independently composed from the protected
        # AuthenticatedQAOutcomeReader, including grant and GitHub readbacks.
        from agent_os_execution_service.ckr6_production.learning import (
            VerifiedEngineeringOutcome,
        )

        def verified_outcome():
            value = read_verified_qa(pr_number, head)
            if (type(value) is not VerifiedEngineeringOutcome
                    or value.repository != "Blummer92/agent-os"
                    or value.pr_number != pr_number or value.head_sha != head
                    or type(value.assignment_id) is not str or not value.assignment_id
                    or type(value.issue_number) is not int or value.issue_number <= 0
                    or type(value.candidate) is not dict
                    or value.qa_verdict != "pass"
                    or type(value.qa_evidence_id) is not str
                    or re.fullmatch(r"qa-run:[1-9][0-9]*[.][1-9][0-9]*:[1-9][0-9]*",
                                    value.qa_evidence_id) is None):
                return None
            return value

        first = verified_outcome()
        if first is None:
            return "independent-qa-evidence-unverified"
        # The live head and independently authenticated outcome must remain
        # identical. This ingress is observational: it cannot qualify a
        # CKR5 lesson, stage an event, post a PR comment or grant publication.
        current = read(f"/pulls/{pr_number}")
        if (current.get("state") != "open"
                or current.get("number") != pr_number
                or current["head"].get("sha") != head
                or _repo_id(current["head"], "repo") != REPOSITORY_ID
                or _repo_id(current["base"], "repo") != REPOSITORY_ID
                or current["base"].get("ref") != "main"
                or verified_outcome() != first):
            return "independent-qa-evidence-changed"
        return "independent-qa-outcome-observed-no-learning-proposal"
    except Exception:
        return "independent-qa-evidence-unavailable"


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
