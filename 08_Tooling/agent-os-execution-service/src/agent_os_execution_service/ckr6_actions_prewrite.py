"""GitHub MCP issue-comment -> fail-closed CKR6 gate for Actions coding entry.

This checks one immutable, owner-authored PR Conversation selector against
live GitHub and the existing CKR6 mutation-boundary reader. It neither executes
a worker nor grants GitHub write, merge or completion authority.

Runs ONLY from trusted default-branch GitHub Actions workflow source.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import ckr6_mutation_gate as gate
from .ckr6_github_bridge import GITHUB_REPOSITORY
from .ckr6_production.github_transport import GitHubRestTransport, env_token_source
from .ckr6_production.http import UrllibHttpClient

_COMMAND = re.compile(r"/agent-os begin-coding (?P<head>[0-9a-f]{40})\Z", re.ASCII)
_MAX_EVENT_BYTES = 1024 * 1024
_MAX_REASON = 100
_MAX_AGE = timedelta(hours=24)


class PrewriteBlocked(ValueError):
    """One finite, content-free refusal code."""


def _record(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PrewriteBlocked("prewrite-event-invalid")
    return value


def _event_identity(event: object) -> tuple[int, str]:
    """The comment is a selector, never a grant or a source of commands."""
    row = _record(event)
    repository = _record(row.get("repository"))
    issue = _record(row.get("issue"))
    comment = _record(row.get("comment"))
    actor = _record(row.get("sender"))
    user = _record(comment.get("user"))
    number, comment_id = issue.get("number"), comment.get("id")
    if (row.get("action") != "created"
            or repository.get("full_name") != GITHUB_REPOSITORY
            or type(number) is not int or number < 1
            or not isinstance(issue.get("pull_request"), Mapping)
            or type(comment_id) is not int or comment_id < 1
            or actor.get("id") != gate.DEFAULT_ALLOWED_ACTOR_ID
            or user.get("id") != gate.DEFAULT_ALLOWED_ACTOR_ID
            or user.get("login") != gate.DEFAULT_ALLOWED_ACTOR
            or type(comment.get("created_at")) is not str
            or comment.get("updated_at") != comment.get("created_at")
            or comment.get("issue_url") != (
                f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{number}")
            or comment.get("html_url") != (
                f"https://github.com/{GITHUB_REPOSITORY}/pull/{number}"
                f"#issuecomment-{comment_id}")):
        raise PrewriteBlocked("prewrite-event-untrusted")
    body = comment.get("body")
    if type(body) is not str:
        raise PrewriteBlocked("prewrite-command-invalid")
    match = _COMMAND.fullmatch(body)
    if match is None:
        raise PrewriteBlocked("prewrite-command-invalid")
    return number, match.group("head")


def _pr_binding(pull: object, pr: int, head: str) -> tuple[int, str]:
    """Recheck the live PR; the caller cannot assert the task scope."""
    row = _record(pull)
    if (row.get("number") != pr or row.get("state") != "open"
            or row.get("draft") is not True):
        raise PrewriteBlocked("prewrite-pr-unavailable")
    phead, pbase = _record(row.get("head")), _record(row.get("base"))
    for side in (phead, pbase):
        if _record(side.get("repo")).get("full_name") != GITHUB_REPOSITORY:
            raise PrewriteBlocked("prewrite-cross-repository")
    if (phead.get("sha") != head
            or type(phead.get("ref")) is not str or not phead["ref"].strip()
            or pbase.get("ref") != "main"):
        raise PrewriteBlocked("prewrite-head-not-current")
    try:
        issue = gate._pr_parent_issue(row, pr)
    except ValueError:
        raise PrewriteBlocked("prewrite-linked-issue-invalid") from None
    if type(issue) is not int or issue < 1 or issue == pr:
        raise PrewriteBlocked("prewrite-linked-issue-invalid")
    return issue, phead["ref"]



def _utc(value: object) -> datetime:
    if type(value) is not str:
        raise PrewriteBlocked("prewrite-time-invalid")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None:
            raise ValueError("missing timezone")
        return instant
    except ValueError:
        raise PrewriteBlocked("prewrite-time-invalid") from None


def _same_owner_comment(event_comment: Mapping[str, Any], fresh: object) -> bool:
    if type(fresh) is not dict:
        return False
    user = fresh.get("user")
    return (
        isinstance(user, Mapping)
        and user.get("id") == gate.DEFAULT_ALLOWED_ACTOR_ID
        and user.get("login") == gate.DEFAULT_ALLOWED_ACTOR
        and all(fresh.get(key) == event_comment.get(key) for key in (
            "id", "body", "created_at", "updated_at", "issue_url", "html_url"))
    )


def prewrite_decision(event: object, *, transport: Any, reader: Any) -> dict[str, object]:
    """Authorize proceeding to the next protected stage, never writing.

    The protected downstream stage MUST independently bind a Scheduler
    claim and a qualified coding provider; none is installed here.
    """
    blocked = {"admitted": False, "write_authorized": False,
               "worker_executed": False, "merge_authorized": False}
    try:
        pr, head = _event_identity(event)
        # The event is a selector, not evidence: independently reread the
        # immutable comment through GitHub before trusting its author or text.
        event_comment = _record(event)["comment"]
        fresh_comment = transport.read_comment(event_comment["id"])
        if not _same_owner_comment(event_comment, fresh_comment):
            raise PrewriteBlocked("prewrite-comment-readback-mismatch")
        issue, branch = _pr_binding(transport.read_pull(pr), pr, head)
        selector_at = _utc(event_comment["created_at"])
        decision = gate.run_gate(
            reader=reader, repository=GITHUB_REPOSITORY,
            issue_number=issue, pr_number=pr,
            head_repository=GITHUB_REPOSITORY, head_branch=branch,
            head_sha=head,
        )
        if (decision.admitted is not True or decision.operation != "issue-start"
                or decision.status not in ("sufficient", "not-needed")):
            return {**blocked, "reason": decision.reason_code[:_MAX_REASON]}
        # After reading CKR6 evidence, prove the PR's grant context and
        # exact head have not moved. Re-evaluate latest comment population
        # to prevent a newly blocked request rescuing an earlier admission.
        if _pr_binding(transport.read_pull(pr), pr, head) != (issue, branch):
            raise PrewriteBlocked("prewrite-pr-changed")
        fresh = gate.run_gate(
            reader=reader, repository=GITHUB_REPOSITORY,
            issue_number=issue, pr_number=pr,
            head_repository=GITHUB_REPOSITORY, head_branch=branch,
            head_sha=head,
        )
        if (fresh.admitted is not True or fresh.operation != "issue-start"
                or fresh.status not in ("sufficient", "not-needed")
                or fresh.request_comment_id != decision.request_comment_id):
            raise PrewriteBlocked("prewrite-ckr6-changed")
        # An admission must have a recent owner selector. A GitHub event can
        # arrive long after the relevant task and result; do not let a fresh
        # replay of old evidence authorize a new work attempt.
        if not timedelta(0) <= datetime.now(selector_at.tzinfo) - selector_at <= _MAX_AGE:
            raise PrewriteBlocked("prewrite-selector-stale")
        # The second CKR6 read is not the last authority read: an owner may
        # revoke/edit the selector or the PR head while that read is in flight.
        # Recheck both immediately before issuing even a bounded receipt.
        final_comment = transport.read_comment(event_comment["id"])
        if not _same_owner_comment(event_comment, final_comment):
            raise PrewriteBlocked("prewrite-comment-changed")
        if _pr_binding(transport.read_pull(pr), pr, head) != (issue, branch):
            raise PrewriteBlocked("prewrite-pr-changed")
        return {**blocked, "admitted": True, "reason": "prewrite-ckr6-admitted",
                "pr_number": pr, "head_sha": head,
                "request_comment_id": fresh.request_comment_id}
    except PrewriteBlocked as exc:
        return {**blocked, "reason": str(exc)}
    except Exception:  # no provider text, tokens, or comment bodies in receipts
        return {**blocked, "reason": "prewrite-source-unavailable"}


def main() -> int:
    # GitHub-native issue_comment events execute only default-branch source.
    if (os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY
            or os.getenv("GITHUB_EVENT_NAME") != "issue_comment"
            or os.getenv("GITHUB_REF") != "refs/heads/main"):
        print(json.dumps({"admitted": False, "reason": "prewrite-event-not-trusted"}))
        return 1
    try:
        path = Path(os.environ["GITHUB_EVENT_PATH"])
        with path.open("rb") as stream:
            raw = stream.read(_MAX_EVENT_BYTES + 1)
        if len(raw) > _MAX_EVENT_BYTES:
            raise PrewriteBlocked("prewrite-event-oversized")
        event = json.loads(raw)
        transport = GitHubRestTransport(
            UrllibHttpClient(timeout=15, max_response_bytes=4 * 1024 * 1024),
            repository=GITHUB_REPOSITORY, token_source=env_token_source(),
        )
        reader = gate.PaginatedIssueCommentReader(token_provider=gate._EnvTokenProvider())
        decision = prewrite_decision(event, transport=transport, reader=reader)
    except (OSError, ValueError, KeyError, TypeError):
        decision = {"admitted": False, "reason": "prewrite-source-unavailable"}
    print(json.dumps(decision, sort_keys=True))
    return 0 if decision.get("admitted") is True else 1


if __name__ == "__main__":
    sys.exit(main())
