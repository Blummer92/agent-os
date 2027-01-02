"""GitHub MCP issue-comment -> fail-closed CKR6 gate for Actions coding entry.

This checks one immutable, owner-authored PR Conversation selector against
live GitHub and the existing CKR6 mutation-boundary reader. It neither executes
a worker nor grants GitHub write, merge or completion authority.

Runs ONLY from trusted default-branch GitHub Actions workflow source.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import ckr6_mutation_gate as gate
from .ckr6_github_bridge import (
    ATTRIBUTION_TRAILER, GITHUB_REPOSITORY, COMMAND_PREFIX, parse_envelope, _command_payload,
)
from .ckr6_producer_verification import MAX_AGE, ProducerUnproven, utc_time, verify_producer
from .ckr6_production.github_transport import GitHubRestTransport, env_token_source
from .ckr6_production.http import UrllibHttpClient

_COMMAND = re.compile(r"/agent-os begin-coding (?P<head>[0-9a-f]{40}) issue=(?P<issue>[1-9][0-9]{0,9}) request=(?P<request>[1-9][0-9]{0,19}) task=(?P<task>[0-9a-f]{64})(?: repair=(?P<repair>ci-[1-9][0-9]{0,18}-attempt-[1-9][0-9]{0,8}|qa-[1-9][0-9]{0,18}))?\Z", re.ASCII)
_MAX_EVENT_BYTES = 1024 * 1024
_MAX_REASON = 100


def match_selector(body: object) -> re.Match[str] | None:
    """One exact selector line, followed by at most the documented host trailer."""
    if type(body) is not str:
        return None
    command, newline, rest = body.partition("\n")
    if newline and ATTRIBUTION_TRAILER.fullmatch(newline + rest) is None:
        return None
    return _COMMAND.fullmatch(command)


class PrewriteBlocked(ValueError):
    """One finite, content-free refusal code."""


def _record(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PrewriteBlocked("prewrite-event-invalid")
    return value


def _event_identity(event: object) -> tuple[int, str, int, int, str]:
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
    match = match_selector(body)
    if match is None:
        raise PrewriteBlocked("prewrite-command-invalid")
    return (number, match.group("head"), int(match.group("issue")),
            int(match.group("request")), match.group("task"))


def _repair_attempt(event: object) -> str | None:
    """Read the optional exact attempt on an authenticated owner selector."""
    body = _record(_record(event).get("comment")).get("body")
    match = match_selector(body)
    if match is None:
        raise PrewriteBlocked("prewrite-command-invalid")
    return match.group("repair")


def confirmed_hosted_failure(event: object, transport: Any):
    """Re-read actionable CI evidence for the attempt named by the owner."""
    from .ckr6_production.ci_failure_source import TrustedCIFailureSource, hosted_repair_metadata

    attempt = _repair_attempt(event)
    if attempt is None:
        return None
    pr, head, issue, _, _ = _event_identity(event)
    metadata = hosted_repair_metadata(pr, head, issue)
    if attempt.startswith("qa-"):
        from .ckr6_production.qa_repair_evidence import read_hosted_qa_failure

        failure = read_hosted_qa_failure(transport, metadata, pr, attempt)
    else:
        failure = TrustedCIFailureSource(transport).read_hosted_failure(metadata, pr, attempt)
    if failure is None or failure.attempt_id != attempt or failure.head_sha != head:
        raise PrewriteBlocked("prewrite-repair-attempt-unverified")
    return failure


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
            or type(phead.get("ref")) is not str or not phead["ref"]
            or phead["ref"].strip() != phead["ref"]
            or pbase.get("ref") != "main"):
        raise PrewriteBlocked("prewrite-head-not-current")
    try:
        issue = gate._pr_parent_issue(row, pr)
    except ValueError:
        raise PrewriteBlocked("prewrite-linked-issue-invalid") from None
    if type(issue) is not int or issue < 1 or issue == pr:
        raise PrewriteBlocked("prewrite-linked-issue-invalid")
    return issue, phead["ref"]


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


def _request_scope(transport: Any, *, pr: int, head: str, issue: int,
                   request_id: int, task_hash: str, selector_at: str,
                   expected_attempt_id: str | None = None
                   ) -> tuple[int, str, str, str]:
    """Bind the immutable CKR6 command, its exact task and current PR head.

    The selector timestamp is part of the proof, not decoration: the
    selector comment must not predate the CKR6 request it selects, and
    must fall within the producer evidence window (MAX_AGE) after it --
    the same freshness semantics verify_producer applies. A stale or
    backdated selector fails closed here, before any admission.
    """
    record = _record(transport.read_comment(request_id))
    user = _record(record.get("user"))
    thread_url = record.get("issue_url")
    pr_thread = thread_url == (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{pr}")
    issue_thread = thread_url == (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{issue}")
    thread = pr if pr_thread else issue
    kind = "pr" if pr_thread else "issue"
    url_kind = "pull" if pr_thread else "issues"
    if (not (pr_thread or issue_thread)
            or record.get("id") != request_id
            or user.get("id") != gate.DEFAULT_ALLOWED_ACTOR_ID
            or user.get("login") != gate.DEFAULT_ALLOWED_ACTOR
            or record.get("updated_at") != record.get("created_at")
            or record.get("html_url") != (
                f"https://github.com/{GITHUB_REPOSITORY}/{url_kind}/{thread}"
                f"#issuecomment-{request_id}")):
        raise PrewriteBlocked("prewrite-request-untrusted")
    body = record.get("body")
    if type(body) is not str or not body.startswith(COMMAND_PREFIX):
        raise PrewriteBlocked("prewrite-request-invalid")
    try:
        envelope = parse_envelope(_command_payload(body[len(COMMAND_PREFIX):]))
    except (TypeError, ValueError):
        raise PrewriteBlocked("prewrite-request-invalid") from None
    heads = {m.group(0).lower() for m in gate._HEAD_REFERENCE_RE.finditer(
        envelope.task_reference)}
    try:
        selected_at, request_at = utc_time(selector_at), utc_time(record["created_at"])
    except ProducerUnproven:
        raise PrewriteBlocked("prewrite-selector-invalid") from None
    if not request_at <= selected_at <= request_at + MAX_AGE:
        raise PrewriteBlocked("prewrite-selector-stale")
    if (envelope.repository != GITHUB_REPOSITORY
            or envelope.operation != ("failed-repair" if expected_attempt_id else "issue-start")
            or envelope.attempt_id != expected_attempt_id
            or envelope.issue_number != thread
            or gate._target_pr_numbers(envelope.task_reference) != {pr}
            or heads != {head}
            or hashlib.sha256(body.encode("utf-8")).hexdigest() != task_hash):
        raise PrewriteBlocked("prewrite-task-mismatch")
    return thread, kind, record["created_at"], body

def prewrite_decision(event: object, *, transport: Any, reader: Any) -> dict[str, object]:
    """Authorize proceeding to the next protected stage, never writing.

    The protected downstream stage MUST independently bind a Scheduler
    claim and a qualified coding provider; none is installed here.
    """
    blocked = {"admitted": False, "write_authorized": False,
               "worker_executed": False, "merge_authorized": False}
    try:
        pr, head, expected_issue, request_id, task_hash = _event_identity(event)
        attempt = _repair_attempt(event)
        operation = "failed-repair" if attempt else "issue-start"
        scope_kwargs = {"expected_attempt_id": attempt} if attempt else {}
        # The event is a selector, not evidence: independently reread the
        # immutable comment through GitHub before trusting its author or text.
        event_comment = _record(event)["comment"]
        fresh_comment = transport.read_comment(event_comment["id"])
        if not _same_owner_comment(event_comment, fresh_comment):
            raise PrewriteBlocked("prewrite-comment-readback-mismatch")
        issue, branch = _pr_binding(transport.read_pull(pr), pr, head)
        if issue != expected_issue:
            raise PrewriteBlocked("prewrite-linked-issue-mismatch")
        thread, kind, request_at, request_body = _request_scope(
            transport, pr=pr, head=head, issue=issue,
            request_id=request_id, task_hash=task_hash,
            selector_at=event_comment["created_at"], **scope_kwargs)
        verified_result_comment_id = verify_producer(
            transport, reader, thread=thread, kind=kind,
            request_id=request_id, request_created=request_at,
            request_body=request_body, selector_created=event_comment["created_at"],
            **({"expected_operation": operation, **scope_kwargs} if attempt else {}),
        )
        # One fresh gate after producer proof. Its paginated reads can outlive
        # the selector, request or head, so recheck those before issuing a receipt.
        fresh = gate.run_gate(
            reader=reader, repository=GITHUB_REPOSITORY,
            issue_number=issue, pr_number=pr,
            head_repository=GITHUB_REPOSITORY, head_branch=branch,
            head_sha=head,
        )
        if (fresh.admitted is not True or fresh.operation != operation
                or fresh.status not in ("sufficient", "not-needed")
                or fresh.request_comment_id != request_id):
            raise PrewriteBlocked("prewrite-ckr6-changed")
        final_comment = transport.read_comment(event_comment["id"])
        if not _same_owner_comment(event_comment, final_comment):
            raise PrewriteBlocked("prewrite-comment-changed")
        # Refuse a late request edit or deletion before issuing the receipt.
        if _request_scope(
            transport, pr=pr, head=head, issue=issue,
            request_id=request_id, task_hash=task_hash,
            selector_at=event_comment["created_at"], **scope_kwargs,
        ) != (thread, kind, request_at, request_body):
            raise PrewriteBlocked("prewrite-request-changed")
        if _pr_binding(transport.read_pull(pr), pr, head) != (issue, branch):
            raise PrewriteBlocked("prewrite-pr-changed")
        if attempt:
            confirmed_hosted_failure(event, transport)
        # Last read before the receipt: a different, newer applicable owner
        # request posted after the gate snapshot supersedes this admission
        # even though selector, old request and PR are unchanged.
        if not gate.recheck_mutation_boundary(
                reader, repository=GITHUB_REPOSITORY, issue_number=issue,
                pr_number=pr, head_sha=head, expected=fresh):
            raise PrewriteBlocked("prewrite-ckr6-changed")
        return {**blocked, "admitted": True, "reason": "prewrite-ckr6-admitted",
                "pr_number": pr, "head_sha": head,
                "request_comment_id": fresh.request_comment_id,
                "selector_comment_id": event_comment["id"],
                "linked_issue_number": issue,
                "task_digest": task_hash,
                "producer_result_comment_id": verified_result_comment_id}
    except PrewriteBlocked as exc:
        return {**blocked, "reason": str(exc)}
    except Exception:  # no provider text, tokens, or comment bodies in receipts
        return {**blocked, "reason": "prewrite-source-unavailable"}


def default_transport() -> GitHubRestTransport:
    """The one live GitHub read transport for Actions entry points."""
    return GitHubRestTransport(
        UrllibHttpClient(timeout=15, max_response_bytes=4 * 1024 * 1024),
        repository=GITHUB_REPOSITORY, token_source=env_token_source(),
    )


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
        transport = default_transport()
        reader = gate.PaginatedIssueCommentReader(token_provider=gate._EnvTokenProvider())
        decision = prewrite_decision(event, transport=transport, reader=reader)
    except (OSError, ValueError, KeyError, TypeError):
        decision = {"admitted": False, "reason": "prewrite-source-unavailable"}
    print(json.dumps(decision, sort_keys=True))
    return 0 if decision.get("admitted") is True else 1


if __name__ == "__main__":
    sys.exit(main())
