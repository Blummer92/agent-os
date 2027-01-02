"""Finite host-side CKR6 task-start handoff over the host's GitHub connector.

Registered by ``ckr6_production.host.TrustedCoderHost.start_task``, which runs it
in the trusted host process through the durable
``FileTaskRequestJournal`` and the production ``GitHubRestTransport``, before
any edit or worker is allowed. It is never callable from a worker. CKR6 stays
off unless the production config enables it. An observation carries neither
launch admission nor PR landing authority. Provider access is decided by the
gateway; a landing decision requires separate verification.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import isfinite
from time import monotonic, sleep
from typing import Protocol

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


class _ClockUnavailable(RuntimeError):
    pass


class RequestWriteNotAttempted(RuntimeError):
    """Raised by trusted transport only before it calls the write endpoint."""


class TaskRequestJournal(Protocol):
    """Trusted host journal scoped to one durable task identity.

    claim atomically reserves a previously unseen task+body. Return 0 for
    a winner, a positive comment ID for a known request, or None for an
    in-flight, uncertain, or conflicting claim. The host owns persistence
    and must never expire an uncertain claim into a new write.
    """

    def claim(self, issue: int, body: str) -> int | None: ...

    def record(self, issue: int, body: str, comment_id: int) -> None: ...


@dataclass(frozen=True, slots=True)
class TaskStartObservation:
    reason: str
    request_comment_id: int | None = None
    result: Record | None = None

    @property
    def completed_no_match(self) -> bool:
        """Recognize the canonical correlated no-match; grant no authority."""
        result = self.result
        if (
            self.reason != "result-consumed"
            or result is None
            or result.get("operation") != "issue-start"
            or result.get("status") != "insufficient"
            or result.get("reason_codes") != ["no-relevant-candidate"]
            or result.get("selected_lesson_ids") != []
            or result.get("selected_lessons") != []
        ):
            return False
        return _no_relevant_signal(result)

    @property
    def assessed_no_match(self) -> bool:
        """Recognize the consumer-admitted complete-assessment no-match.

        This is the ``not-needed`` result the producer emits only after a
        complete current lesson snapshot found no applicable lesson. It must
        already be admitted by the canonical boundary predicate, so a partial
        lookup, fallback, or forged flag never qualifies. It is evidence of a
        knowledge gap only: it grants no Notion, GitHub, or coding authority
        beyond the admission the consumer already decided.
        """
        return _assessed_no_match(self.reason, self.request_comment_id, self.result)

    @property
    def verified_no_match(self) -> bool:
        """Either canonical correlated no-match form; never an authorization."""
        return self.completed_no_match or self.assessed_no_match


def _assessed_no_match(reason: str, request_comment_id: int | None, result: Record | None) -> bool:
    # The canonical boundary predicate already requires the complete-snapshot
    # reason, an empty selection, retrieval and Notion-read proof and the
    # admission flag for ``not-needed``; reuse it rather than restate it.
    if (
        reason != "result-consumed"
        or result is None
        or type(request_comment_id) is not int
        or result.get("request_comment_id") != request_comment_id
        or result.get("operation") != "issue-start"
        or result.get("status") != "not-needed"
        or not bridge.ckr6_result_admits_boundary(result)
    ):
        return False
    return _no_relevant_signal(result)


def _no_relevant_signal(result: Record) -> bool:
    handoff = result.get("handoff_projection")
    facts = handoff.get("known_facts") if isinstance(handoff, Mapping) else None
    if type(facts) is not list or any(type(fact) is not str for fact in facts):
        return False
    return [
        fact for fact in facts if fact.startswith("coding-knowledge-selection-basis:")
    ] == ["coding-knowledge-selection-basis:no-relevant-signal"]


def observe_task_start(
    *,
    enabled: bool = False,
    verified_linked_issues: tuple[int, ...],
    request: dict[str, object],
    read_issue: Callable[[int], Record],
    post_comment: Callable[[int, str], int],
    read_comment: Callable[[int], Record],
    read_comment_page: Callable[[int, int], list[Record]],
    resume_request_comment_id: int | None = None,
    producer_ready: Callable[[int, str, str, Record], bool] | None = None,
    request_journal: TaskRequestJournal | None = None,
    release_unposted: Callable[[int, str], bool] | None = None,
    now: Callable[[], float] = monotonic,
    wait: Callable[[float], None] = sleep,
    max_polls: int = _MAX_POLLS,
    poll_spacing_seconds: int = _POLL_INTERVAL,
    deadline_seconds: int = _DEADLINE,
) -> TaskStartObservation:
    """Run once per trusted task initialization, before Coder's first edit.

    The host supplies linked issue evidence independently of task prose and a
    public-safe request; never include secrets or private guidance in it.
    `read_comment_page` must request the canonical 100-record GitHub page, not an
    abbreviated connector summary. The canonical issue record must include
    GitHub's comment count; two reads bracket every paginated snapshot.
    Connector
    operations must be bounded, no-retry for comment creation, and use the
    existing owner's authorization; this function grants none.

    On a retry, the host may supply a request ID from trusted state bound to
    the same task, original request, and overall retry deadline. This helper
    does not establish that task binding or renew the host's retry deadline.
    Supply the trusted host's atomic journal for automatic task starts.
    The resume path never posts and makes one bounded observation.
    The host must persist known IDs and must quarantine uncertain writes;
    never re-enter the new-request path to recover an uncertain write.
    """
    if enabled is not True:
        return TaskStartObservation("disabled")
    if any(type(value) is not int or value < 1
           for value in (max_polls, poll_spacing_seconds, deadline_seconds)):
        return TaskStartObservation("task-start-bounds-invalid")
    if request_journal is not None and resume_request_comment_id is not None:
        return TaskStartObservation("request-state-conflict")
    if resume_request_comment_id is not None and (
        type(resume_request_comment_id) is not int or resume_request_comment_id < 1
    ):
        return TaskStartObservation("resume-request-id-invalid")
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
    def issue_snapshot(record: object) -> tuple[int, str] | None:
        if (
            not isinstance(record, Mapping)
            or type(record.get("number")) is not int
            or record.get("number") != issue
            or record.get("url") != issue_api
            or record.get("html_url") != issue_html
            or "pull_request" in record
            or record.get("state") != "open"
        ):
            return None
        count = record.get("comments")
        updated_at = record.get("updated_at")
        if type(count) is not int or count < 0 or type(updated_at) is not str or not updated_at:
            return None
        return count, updated_at

    def clock() -> float:
        try:
            stamp = now()
            if type(stamp) not in (int, float) or not isfinite(stamp):
                raise ValueError
            return stamp
        except Exception:
            raise _ClockUnavailable from None

    try:
        record = read_issue(issue)
    except Exception:
        return TaskStartObservation("issue-read-unavailable")
    if issue_snapshot(record) is None:
        return TaskStartObservation("issue-link-inconsistent")
    try:
        deadline = clock() + deadline_seconds
    except _ClockUnavailable:
        return TaskStartObservation("request-clock-unavailable")
    comment_id = resume_request_comment_id
    resuming = comment_id is not None
    if request_journal is not None:
        try:
            claimed = request_journal.claim(issue, body)
        except Exception:
            return TaskStartObservation("request-state-unavailable")
        if type(claimed) is not int or claimed < 0:
            return TaskStartObservation("request-state-unconfirmed")
        if claimed > 0:
            comment_id = claimed
            resuming = True
    if comment_id is None:
        try:
            comment_id = post_comment(issue, body)
        except RequestWriteNotAttempted:
            if request_journal is not None:
                try:
                    if release_unposted is None or not release_unposted(issue, body):
                        return TaskStartObservation("request-state-unconfirmed")
                except Exception:
                    return TaskStartObservation("request-state-unconfirmed")
            return TaskStartObservation("request-post-not-attempted")
        except Exception:
            return TaskStartObservation("request-post-unconfirmed")
        if type(comment_id) is not int or comment_id < 1:
            return TaskStartObservation("request-post-unconfirmed")
        if request_journal is not None:
            try:
                request_journal.record(issue, body, comment_id)
            except Exception:
                return TaskStartObservation("request-state-unavailable", comment_id)

    def outcome(reason: str, result: Record | None = None) -> TaskStartObservation:
        return TaskStartObservation(reason, comment_id, result)

    try:
        posted = read_comment(comment_id)
        trusted = _trusted_boundary_requests(
            [posted], repository=repository, thread_number=issue, target_kind="issue",
            allowed_actor=DEFAULT_ALLOWED_ACTOR, allowed_actor_id=DEFAULT_ALLOWED_ACTOR_ID,
        )
        if (
            not trusted or trusted[0].comment_id != comment_id
            or not bridge.is_posted_request(posted.get("body"), body)
            or posted.get("issue_url") != issue_api
            or posted.get("html_url") != f"{issue_html}#issuecomment-{comment_id}"
        ):
            return outcome("request-readback-inconsistent")
        # Producer proof hashes the stored comment, including any host trailer.
        posted_body = posted["body"]
    except Exception:
        return outcome("request-readback-unavailable")

    def fetch_page(page: int) -> list[Record]:
        if clock() >= deadline:
            raise TimeoutError
        return read_comment_page(issue, page)

    try:
        polls = 1 if resuming else max_polls
        for attempt in range(polls):
            if clock() >= deadline:
                break
            try:
                before = issue_snapshot(read_issue(issue))
                if before is None:
                    return outcome("result-snapshot-incomplete")
                comments = read_bounded_comment_pages(fetch_page, require_unique_ids=True)
                if clock() >= deadline:
                    break
                after = issue_snapshot(read_issue(issue))
                if len(comments) != before[0] or after != before:
                    return outcome("result-snapshot-incomplete")
            except _ClockUnavailable:
                raise
            except Exception:
                return outcome("result-timeout" if clock() >= deadline else "result-read-unavailable")
            if clock() >= deadline:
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
                # A result comment can precede the completed Actions run and
                # its attestation. Use the same polling budget, never repost.
                if producer_ready is None or not bridge.ckr6_result_admits_boundary(result):
                    return outcome("result-consumed", result)
                try:
                    ready = producer_ready(comment_id, trusted[0].created_at, posted_body, result)
                except Exception:
                    return outcome("result-refused")
                if clock() >= deadline:
                    break
                if ready is True:
                    return outcome("result-consumed", result)
            if resuming:
                return outcome("result-pending")
            if attempt + 1 < polls and clock() + poll_spacing_seconds < deadline:
                try:
                    wait(poll_spacing_seconds)
                except Exception:
                    return outcome("result-timeout" if clock() >= deadline else "result-wait-unavailable")
            else:
                break
        return outcome("result-timeout")
    except _ClockUnavailable:
        return outcome("result-clock-unavailable")
