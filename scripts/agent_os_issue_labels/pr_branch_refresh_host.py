"""Trusted-host continuation for chat-requested PR refresh.

This is an adapter for an already authenticated owner decision, not a chat
authentication service. GitHub Actions remains the only branch writer.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from scripts.agent_os_github_git_objects.models import require_sha40
from scripts.agent_os_issue_acceptance.parse_pr import (
    _mask_non_authoritative_markdown,
    detect_github_effective_closing_references,
)

from .pr_branch_refresh_actions import _OWNER_ID, _REPOSITORY, _REPOSITORY_ID
from .pr_branch_refresh_authorization import RefreshAuthorization, _record_blockers
from .pr_branch_refresh_authorization_renderer import (
    render_refresh_authorization_comment,
)
from .pr_branch_refresh_authorization_source import (
    AUTHORIZATION_MARKER,
    MAX_COMMENTS,
    RECEIPT_MARKER,
    RefreshAuthorizationReceipt,
    _authorization,
    _malformed_authorization_is_provably_historical,
    _receipt,
    _two_line_payload,
)
from .pr_branch_refresh_operator import _CANONICAL_REFRESH_VALIDATION_COMMAND_IDS
from .pr_branch_refresh_provider import project_github_changed_paths

_DECISION = re.compile(r"owner-chat:sha256:[0-9a-f]{64}")
_MAX_BATCH = 10
_ISSUE_LINK = re.compile(r"^Part of #([1-9][0-9]*)[ \t]*$", re.MULTILINE)
_ISSUE_CLAIM = re.compile(r"^[ \t]*(?:[-*][ \t]+)?Part[ \t]+of\b", re.IGNORECASE | re.MULTILINE)
_API = f"https://api.github.com/repos/{_REPOSITORY}"
# github-actions[bot], the identity that publishes refresh receipts.
_ACTIONS_BOT_ID = 41898282
# A recorded decision whose authorization already has a terminal receipt
# no longer holds its linked-issue lane; every other recorded state might.
DECISION_RECORDED_RECEIPT = "host.decision-recorded:receipt-present"
DECISION_RECORDED_TRIGGER = "host.decision-recorded:trigger-present"
DECISION_RECORDED_NOT_CURRENT = "host.decision-recorded:authorization-not-current"


@dataclass(frozen=True, slots=True)
class RefreshScope:
    repository_id: int
    head_repository_id: int
    pr_number: int
    issue_number: int
    open_main_target_and_linked_issue: bool
    head_sha: str
    main_sha: str
    changed_file_count: int
    changed_paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RefreshComment:
    comment_id: int
    target: int
    author_id: int
    body: str


class RefreshConnector(Protocol):
    """Fixed repository only. Reads must be fresh, complete, and fail closed.

    read_scope uses GitHub metadata and a single canonical Part of link to
    an open ordinary issue; the caller must never infer or supply that link.
    read_comments raises if pagination or comment provenance is incomplete.
    post_comment makes exactly one attempt and raises on an uncertain result.
    """

    def read_scope(self, pr_number: int) -> RefreshScope: ...
    def read_comments(self, pr_number: int) -> tuple[RefreshComment, ...]: ...
    def post_comment(self, target: int, body: str) -> int: ...
    def read_comment(self, comment_id: int) -> RefreshComment: ...


@dataclass(frozen=True, slots=True)
class GitHubRefreshConnector:
    """Bridge existing GitHub connector GET and comment operations; no token."""

    get: Callable[[str], object]
    post_comment: Callable[[int, str], int]

    def _rows(self, route: str, maximum: int) -> tuple[dict, ...]:
        rows = []
        for page in range(1, maximum // 100 + 2):
            chunk = self.get(f"{_API}/{route}?per_page=100&page={page}")
            if type(chunk) is not list or len(chunk) > 100:
                raise ValueError("GitHub page unavailable")
            rows.extend(chunk)
            if len(rows) > maximum:
                break
            if len(chunk) < 100:
                return tuple(rows)
        raise ValueError("GitHub pagination incomplete")

    def read_scope(self, pr_number: int) -> RefreshScope:
        pr = self.get(f"{_API}/pulls/{pr_number}")
        raw_body = pr.get("body")
        title = pr.get("title")
        body = _mask_non_authoritative_markdown(raw_body) if type(raw_body) is str else ""
        links = _ISSUE_LINK.findall(body)
        issue_number = 0
        if (
            len(links) == len(_ISSUE_CLAIM.findall(body)) == 1
            and type(title) is str and title.strip()
            and not detect_github_effective_closing_references(raw_body, title)
        ):
            issue_number = int(links[0])
        issue = self.get(f"{_API}/issues/{issue_number}") if issue_number else {}
        files = self._rows(f"pulls/{pr_number}/files", 256)
        raw_count = pr["changed_files"]
        if type(raw_count) is not int:
            raise ValueError("missing exact GitHub file row count")
        paths = project_github_changed_paths(files, expected_row_count=raw_count)
        return RefreshScope(
            repository_id=pr["base"]["repo"]["id"],
            head_repository_id=pr["head"]["repo"]["id"],
            pr_number=pr["number"],
            issue_number=issue_number,
            open_main_target_and_linked_issue=(
                pr["state"] == issue.get("state") == "open"
                and pr["base"]["ref"] == "main"
                and issue.get("number") == issue_number
                and issue.get("repository_url") == _API
                and issue.get("pull_request") is None
            ),
            head_sha=pr["head"]["sha"],
            main_sha=self.get(f"{_API}/branches/main")["commit"]["sha"],
            # Raw count was proved separately; the authorization counts Git paths.
            changed_file_count=len(paths),
            changed_paths=paths,
        )

    @staticmethod
    def _comment(row: dict) -> RefreshComment:
        target = row["issue_url"].removeprefix(f"{_API}/issues/")
        if not target.isascii() or not target.isdecimal():
            raise ValueError("comment outside canonical repository")
        return RefreshComment(row["id"], int(target), row["user"]["id"], row["body"])

    def read_comments(self, pr_number: int) -> tuple[RefreshComment, ...]:
        rows = tuple(self._comment(row) for row in self._rows(f"issues/{pr_number}/comments", MAX_COMMENTS))
        if any(row.target != pr_number for row in rows) or len({row.comment_id for row in rows}) != len(rows):
            raise ValueError("comment pagination or target mismatch")
        return rows

    def read_comment(self, comment_id: int) -> RefreshComment:
        return self._comment(self.get(f"{_API}/issues/comments/{comment_id}"))


@dataclass(frozen=True, slots=True)
class RefreshSubmission:
    """One PR's adapter result.

    ``reason_codes`` names why a zero-post status was chosen.
    ``evidence_comment_id`` is the existing comment that decided it (a
    blocking malformed record, a prior current authorization, or this
    decision's own record). ``resumed`` marks a submission that posted
    only the trigger under this decision's already-recorded approval.
    """

    pr_number: int
    status: str
    approval_comment_id: int | None = None
    trigger_comment_id: int | None = None
    reason_codes: tuple[str, ...] = ()
    evidence_comment_id: int | None = None
    resumed: bool = False


def _valid_scope(scope: RefreshScope, pr_number: int) -> bool:
    try:
        require_sha40(scope.head_sha, "head_sha")
        require_sha40(scope.main_sha, "main_sha")
    except ValueError:
        return False
    return (
        scope.repository_id == scope.head_repository_id == _REPOSITORY_ID
        and scope.pr_number == pr_number
        and type(scope.issue_number) is int and scope.issue_number > 0
        and scope.issue_number != pr_number
        and scope.open_main_target_and_linked_issue is True
        and type(scope.changed_file_count) is int
        and 0 < scope.changed_file_count == len(set(scope.changed_paths)) == len(scope.changed_paths) <= 256
        and all(type(path) is str and path and path.isprintable() for path in scope.changed_paths)
    )


def _post_and_verify(connector: RefreshConnector, target: int, body: str) -> int:
    comment_id = connector.post_comment(target, body)
    if type(comment_id) is not int or comment_id < 1:
        raise ValueError("comment id missing")
    if connector.read_comment(comment_id) != RefreshComment(comment_id, target, _OWNER_ID, body):
        raise ValueError("comment readback mismatch")
    return comment_id


@dataclass(frozen=True, slots=True)
class _ConversationEvidence:
    """What the governed Actions resolver will see on this PR, host-side."""

    malformed_comment_id: int | None
    records: tuple[tuple[int, RefreshAuthorization], ...] = ()
    receipted_authorization_ids: frozenset[str] = frozenset()


def _bound(item: RefreshAuthorization | RefreshAuthorizationReceipt, pr_number: int) -> bool:
    return item.repository.casefold() == _REPOSITORY.casefold() and item.pr_number == pr_number


def _conversation_evidence(
    comments: tuple[RefreshComment, ...], scope: RefreshScope,
) -> _ConversationEvidence:
    """Parse owner records exactly as the Actions authorization source does.

    An owner comment carrying a trusted marker that the source cannot
    parse, or that binds another PR, makes the source refuse every
    refresh on this PR, except a malformed authorization record whose
    exact PR binding and valid head/main differ from current state
    (provably historical). The first such blocking comment is returned
    so the host can refuse with a reason instead of posting into a
    refusal. Bot receipts are read leniently: a malformed one proves
    nothing either way and is ignored here.
    """
    pr_number = scope.pr_number
    records = []
    receipted = set()
    for comment in sorted(comments, key=lambda item: item.comment_id):
        if comment.author_id == _ACTIONS_BOT_ID:
            try:
                # A comment without the marker yields None, which _receipt
                # rejects like any other non-canonical payload.
                receipt = _receipt(_two_line_payload(comment.body, RECEIPT_MARKER))
            except Exception:  # noqa: BLE001 - garbage proves no receipt.
                continue
            if _bound(receipt, pr_number):
                receipted.add(receipt.authorization_id)
            continue
        if comment.author_id != _OWNER_ID:
            continue
        payload = None
        try:
            payload = _two_line_payload(comment.body, AUTHORIZATION_MARKER)
            if payload is None:
                receipt_payload = _two_line_payload(comment.body, RECEIPT_MARKER)
                if receipt_payload is None or _bound(_receipt(receipt_payload), pr_number):
                    continue
            else:
                record = _authorization(payload)
                if _bound(record, pr_number):
                    records.append((comment.comment_id, record))
                    continue
        except Exception:  # noqa: BLE001 - the Actions source refuses on this comment.
            if payload is not None and _malformed_authorization_is_provably_historical(
                payload, repository=_REPOSITORY, pr_number=pr_number,
                current_head_sha=scope.head_sha, current_main_sha=scope.main_sha,
            ):
                continue
        # Malformed, or a canonical record bound to another PR: the
        # Actions source refuses the whole conversation either way.
        return _ConversationEvidence(comment.comment_id)
    return _ConversationEvidence(None, tuple(records), frozenset(receipted))


def _applicable(record: RefreshAuthorization, scope: RefreshScope) -> bool:
    """The Actions resolver's own test for an applicable record."""
    return not _record_blockers(
        record, current_head_sha=scope.head_sha,
        current_main_sha=scope.main_sha, changed=scope.changed_paths,
    )


def _trigger_after(
    connector: RefreshConnector, scope: RefreshScope, approval_comment_id: int,
) -> int | None:
    """Newest owner trigger for this PR posted after the approval, if any.

    GitHub comment ids increase over time, so an owner trigger with a
    larger id than the approval may have consumed it; none means no
    trigger could have run under that approval.
    """
    trigger = f"/agent-os refresh-pr {scope.pr_number}"
    found = [
        comment.comment_id
        for comment in connector.read_comments(scope.issue_number)
        if comment.author_id == _OWNER_ID
        and comment.target == scope.issue_number
        and comment.body == trigger
        and comment.comment_id > approval_comment_id
    ]
    return max(found) if found else None


def _recorded_decision(
    connector: RefreshConnector,
    scope: RefreshScope,
    decision_reference: str,
) -> RefreshSubmission | int | None:
    """Decide from the PR conversation before anything is posted.

    Returns a zero-post refusal, the comment id of this decision's own
    current, unreceipted, untriggered approval (to resume with the
    trigger only), or None when a fresh approval may be posted. A
    second applicable authorization is never stacked next to an
    existing one, because the Actions resolver refuses that pair as
    ambiguous without publishing anything.
    """
    pr_number = scope.pr_number
    comments = connector.read_comments(pr_number)
    if any(comment.target != pr_number for comment in comments):
        return RefreshSubmission(
            pr_number, "preflight-unavailable", reason_codes=("host.comment-target-mismatch",),
        )
    evidence = _conversation_evidence(comments, scope)
    if evidence.malformed_comment_id is not None:
        return RefreshSubmission(
            pr_number, "authorization-record-malformed",
            reason_codes=("host.trusted-record-malformed",),
            evidence_comment_id=evidence.malformed_comment_id,
        )
    applicable = [(cid, rec) for cid, rec in evidence.records if _applicable(rec, scope)]
    mine = [(cid, rec) for cid, rec in evidence.records if rec.owner_decision_reference == decision_reference]
    if not mine:
        if applicable:
            return RefreshSubmission(
                pr_number, "prior-authorization-current",
                reason_codes=("host.prior-authorization-current",),
                evidence_comment_id=applicable[0][0],
            )
        return None
    newest = mine[-1][0]
    if any(rec.authorization_id in evidence.receipted_authorization_ids for _, rec in mine):
        return RefreshSubmission(
            pr_number, "decision-already-recorded", newest,
            reason_codes=(DECISION_RECORDED_RECEIPT,), evidence_comment_id=newest,
        )
    mine_applicable = [(cid, rec) for cid, rec in mine if _applicable(rec, scope)]
    if not mine_applicable:
        return RefreshSubmission(
            pr_number, "decision-already-recorded", newest,
            reason_codes=(DECISION_RECORDED_NOT_CURRENT,), evidence_comment_id=newest,
        )
    approval_id, own = mine_applicable[0]
    # The resolver deduplicates identical records by authorization_id;
    # any other applicable identity next to this one is ambiguous to it.
    others = [cid for cid, rec in applicable if rec.authorization_id != own.authorization_id]
    if others:
        other = others[0]
        return RefreshSubmission(
            pr_number, "prior-authorization-current", approval_id,
            reason_codes=("host.prior-authorization-current",),
            evidence_comment_id=other,
        )
    if _trigger_after(connector, scope, approval_id) is not None:
        return RefreshSubmission(
            pr_number, "decision-already-recorded", approval_id,
            reason_codes=(DECISION_RECORDED_TRIGGER,), evidence_comment_id=approval_id,
        )
    return approval_id


def _read_initial_scope(connector: RefreshConnector, pr_number: int) -> RefreshScope | RefreshSubmission:
    try:
        scope = connector.read_scope(pr_number)
        if not _valid_scope(scope, pr_number):
            return RefreshSubmission(pr_number, "scope-unverified")
        return scope
    except Exception:  # noqa: BLE001 - a connector exception leaves the operation unverified.
        return RefreshSubmission(pr_number, "preflight-unavailable")


def _submit(
    connector: RefreshConnector, scope: RefreshScope, decision_reference: str,
) -> RefreshSubmission:
    pr_number = scope.pr_number
    approval_id = None
    resumed = False
    failure_status = "preflight-unavailable"
    try:
        recorded = _recorded_decision(connector, scope, decision_reference)
        if isinstance(recorded, RefreshSubmission):
            return recorded
        posts = []
        if recorded is None:
            approval = render_refresh_authorization_comment(
                repository=_REPOSITORY, pr_number=pr_number,
                expected_head_sha=scope.head_sha, expected_main_sha=scope.main_sha,
                allowed_changed_paths=scope.changed_paths, forbidden_paths=(),
                required_validation_command_ids=_CANONICAL_REFRESH_VALIDATION_COMMAND_IDS,
                branch_refresh_authorized=True, label_write_authorized=False,
                owner_decision_reference=decision_reference, state="authorized",
            )
            posts.append((pr_number, approval, "approval-unconfirmed"))
        else:
            # This decision's approval landed earlier but no trigger
            # followed it (an uncertain approval write): post the trigger
            # only, never a second authorization record.
            approval_id, resumed = recorded, True
        posts.append((scope.issue_number, f"/agent-os refresh-pr {pr_number}", "trigger-unconfirmed"))
        for target, body, unconfirmed in posts:
            failure_status = "preflight-unavailable"
            if connector.read_scope(pr_number) != scope:
                return RefreshSubmission(pr_number, "scope-changed", approval_id, resumed=resumed)
            failure_status = unconfirmed
            comment_id = _post_and_verify(connector, target, body)
            if approval_id is None:
                approval_id = comment_id
    except Exception:  # noqa: BLE001 - do not retry an unverified read or post.
        return RefreshSubmission(pr_number, failure_status, approval_id, resumed=resumed)
    return RefreshSubmission(pr_number, "submitted", approval_id, comment_id, resumed=resumed)


def _releases_lane(submission: RefreshSubmission) -> bool:
    """Only a recorded decision with a terminal receipt frees its issue lane."""
    return (
        submission.status == "decision-already-recorded"
        and DECISION_RECORDED_RECEIPT in submission.reason_codes
    )


def submit_refresh_batch(
    connector: RefreshConnector,
    *,
    pr_numbers: tuple[int, ...],
    decision_reference: str,
) -> tuple[RefreshSubmission, ...]:
    """Submit separately bound refreshes from one explicit owner decision.

    The trusted host serializes per PR and holds each linked-issue lane until
    its workflow reaches a terminal result. An uncertain post must not be retried blindly.
    The decision reference is audit evidence, not authentication.
    Submitted means both comments were read back, not that Actions succeeded
    (a resumed submission posted only the trigger, under this decision's
    earlier approval). Nothing is posted into a conversation the Actions
    source would refuse, and no second applicable authorization is stacked.
    """
    if (
        type(pr_numbers) is not tuple
        or not 0 < len(pr_numbers) <= _MAX_BATCH
        or any(type(pr) is not int or pr <= 0 for pr in pr_numbers)
        or len(set(pr_numbers)) != len(pr_numbers)
        or type(decision_reference) is not str
        or _DECISION.fullmatch(decision_reference) is None
    ):
        raise ValueError("expected bounded, unique PR targets and a trusted host decision reference")
    candidates = tuple(_read_initial_scope(connector, pr) for pr in pr_numbers)
    held: set[int] = set()
    results: list[RefreshSubmission] = []
    for candidate in candidates:
        if isinstance(candidate, RefreshSubmission):
            results.append(candidate)
            continue
        if candidate.issue_number in held:
            results.append(RefreshSubmission(
                candidate.pr_number, "shared-issue-deferred",
                reason_codes=("host.linked-issue-lane-held",),
            ))
            continue
        result = _submit(connector, candidate, decision_reference)
        if not _releases_lane(result):
            held.add(candidate.issue_number)
        results.append(result)
    return tuple(results)
