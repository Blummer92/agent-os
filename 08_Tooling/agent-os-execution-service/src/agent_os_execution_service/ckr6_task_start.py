"""Finite host-side Stage A CKR6 handoff using the existing GitHub connector.

Install this at the trusted task start, not inside a worker or tool callable by
the worker. Adapters must use the host's existing authorized GitHub connector.
An observation carries neither launch admission nor PR landing authority.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic, sleep

from . import ckr6_github_bridge as bridge
from .ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR,
    DEFAULT_ALLOWED_ACTOR_ID,
    _trusted_boundary_requests,
    read_bounded_comment_pages,
)
from .ckr6_request_composer import ComposeBlocked, compose_request_comment

_MAX_POLLS = 12
_POLL_INTERVAL = 30
_DEADLINE = 360
_NO_RESULT = "CKR6 result not returned for the pending request"

Record = Mapping[str, object]


@dataclass(frozen=True, slots=True)
class TaskStartObservation:
    reason: str
    request_comment_id: int | None = None
    result: Record | None = None


def observe_task_start(
    *,
    enabled: bool = False,
    verified_linked_issues: tuple[int, ...],
    request: dict[str, object],
    read_issue: Callable[[int], Record],
    post_comment: Callable[[int, str], int],
    read_comment: Callable[[int], Record],
    read_comment_page: Callable[[int, int], list[Record]],
    now: Callable[[], float] = monotonic,
    wait: Callable[[float], None] = sleep,
) -> TaskStartObservation:
    """Run once per trusted task initialization, before Coder's first edit.

    The host supplies linked issue evidence independently of task prose and a
    public-safe request; never include secrets or private guidance in it.
    `read_comment_page` must request the canonical 100-record GitHub page, not an
    abbreviated connector summary. Connector
    operations must be bounded, no-retry for comment creation, and use the
    existing owner's authorization; this function grants none. The host must
    persist the request ID or mark an uncertain write for review rather than
    start this function again on a task retry or resume.
    """
    if enabled is not True:
        return TaskStartObservation("disabled")
    if not verified_linked_issues:
        return TaskStartObservation("issue-link-missing")
    if type(verified_linked_issues) is not tuple or any(
        type(number) is not int or number < 1 for number in verified_linked_issues
    ):
        return TaskStartObservation("issue-link-invalid")
    if len(verified_linked_issues) != 1:
        return TaskStartObservation("issue-link-ambiguous")
    issue = verified_linked_issues[0]
    repository = bridge.GITHUB_REPOSITORY
    if (
        type(request) is not dict
        or request.get("operation") != "issue-start"
        or request.get("repository") != repository
        or request.get("issue_number") != issue
    ):
        return TaskStartObservation("request-link-mismatch")
    try:
        body = compose_request_comment(request)
    except ComposeBlocked:
        return TaskStartObservation("request-invalid")

    issue_api = f"https://api.github.com/repos/{repository}/issues/{issue}"
    issue_html = f"https://github.com/{repository}/issues/{issue}"
    try:
        record = read_issue(issue)
    except Exception:
        return TaskStartObservation("issue-read-unavailable")
    if (
        not isinstance(record, Mapping)
        or type(record.get("number")) is not int
        or record.get("number") != issue
        or record.get("url") != issue_api
        or record.get("html_url") != issue_html
        or "pull_request" in record
        or record.get("state") != "open"
    ):
        return TaskStartObservation("issue-link-inconsistent")
    deadline = now() + _DEADLINE
    try:
        comment_id = post_comment(issue, body)
    except Exception:
        return TaskStartObservation("request-post-unconfirmed")
    if type(comment_id) is not int or comment_id < 1:
        return TaskStartObservation("request-post-unconfirmed")

    def outcome(reason: str, result: Record | None = None) -> TaskStartObservation:
        return TaskStartObservation(reason, comment_id, result)

    try:
        posted = read_comment(comment_id)
        trusted = _trusted_boundary_requests(
            [posted], repository=repository, thread_number=issue, target_kind="issue",
            allowed_actor=DEFAULT_ALLOWED_ACTOR, allowed_actor_id=DEFAULT_ALLOWED_ACTOR_ID,
        )
        if (
            not trusted or trusted[0].comment_id != comment_id or posted.get("body") != body
            or posted.get("issue_url") != issue_api
            or posted.get("html_url") != f"{issue_html}#issuecomment-{comment_id}"
        ):
            return outcome("request-readback-inconsistent")
    except Exception:
        return outcome("request-readback-unavailable")

    def fetch_page(page: int) -> list[Record]:
        if now() >= deadline:
            raise TimeoutError
        return read_comment_page(issue, page)

    for attempt in range(_MAX_POLLS):
        if now() >= deadline:
            break
        try:
            comments = read_bounded_comment_pages(fetch_page, require_unique_ids=True)
        except Exception:
            return outcome("result-timeout" if now() >= deadline else "result-read-unavailable")
        if now() >= deadline:
            break
        try:
            result = bridge.select_ckr6_result_comment(
                comments,
                expected_request_comment_id=comment_id,
                expected_request_created_at=trusted[0].created_at,
                expected_issue_number=issue,
                expected_repository=repository,
                expected_operation="issue-start",
            )
        except ValueError as exc:
            if str(exc) != _NO_RESULT:
                return outcome("result-refused")
        else:
            return outcome("result-consumed", result)
        if attempt + 1 < _MAX_POLLS and now() + _POLL_INTERVAL < deadline:
            try:
                wait(_POLL_INTERVAL)
            except Exception:
                return outcome("result-timeout" if now() >= deadline else "result-wait-unavailable")
        else:
            break
    return outcome("result-timeout")
