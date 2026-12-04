"""Trusted-host continuation for chat-requested PR refresh.

This is an adapter for an already authenticated owner decision, not a chat
authentication service. GitHub Actions remains the only branch writer.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol

from scripts.agent_os_github_git_objects.models import require_sha40
from scripts.agent_os_issue_acceptance.parse_pr import _mask_non_authoritative_markdown

from .pr_branch_refresh_actions import _OWNER_ID, _REPOSITORY, _REPOSITORY_ID
from .pr_branch_refresh_authorization_renderer import (
    render_refresh_authorization_comment,
)
from .pr_branch_refresh_authorization_source import (
    AUTHORIZATION_MARKER,
    MAX_COMMENTS,
    _authorization,
    _two_line_payload,
)
from .pr_branch_refresh_operator import _CANONICAL_REFRESH_VALIDATION_COMMAND_IDS
from .pr_branch_refresh_provider import project_github_changed_paths

_DECISION = re.compile(r"owner-chat:sha256:[0-9a-f]{64}")
_MAX_BATCH = 10
_MAX_ISSUE_WORKERS = 4
_ISSUE_LINK = re.compile(r"^Part of #([1-9][0-9]*)[ \t]*$", re.MULTILINE)
_ISSUE_CLAIM = re.compile(r"^[ \t]*(?:[-*][ \t]+)?Part[ \t]+of\b", re.IGNORECASE | re.MULTILINE)
_API = f"https://api.github.com/repos/{_REPOSITORY}"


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
        body = _mask_non_authoritative_markdown(pr["body"] or "")
        links = _ISSUE_LINK.findall(body)
        issue_number = int(links[0]) if len(links) == len(_ISSUE_CLAIM.findall(body)) == 1 else 0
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
    pr_number: int
    status: str
    approval_comment_id: int | None = None
    trigger_comment_id: int | None = None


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


def _matches_decision(
    comment: RefreshComment, pr_number: int, decision_reference: str,
) -> bool:
    if comment.author_id != _OWNER_ID:
        return False
    payload = _two_line_payload(comment.body, AUTHORIZATION_MARKER)
    if payload is None:
        return False
    record = _authorization(payload)
    if (comment.target != pr_number or record.repository.casefold() != _REPOSITORY.casefold()
            or record.pr_number != pr_number):
        raise ValueError("owner decision binding mismatch")
    return record.owner_decision_reference == decision_reference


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
    try:
        if any(_matches_decision(c, pr_number, decision_reference) for c in connector.read_comments(pr_number)):
            return RefreshSubmission(pr_number, "decision-already-recorded")
        approval = render_refresh_authorization_comment(
            repository=_REPOSITORY, pr_number=pr_number,
            expected_head_sha=scope.head_sha, expected_main_sha=scope.main_sha,
            allowed_changed_paths=scope.changed_paths, forbidden_paths=(),
            required_validation_command_ids=_CANONICAL_REFRESH_VALIDATION_COMMAND_IDS,
            branch_refresh_authorized=True, label_write_authorized=False,
            owner_decision_reference=decision_reference, state="authorized",
        )
        if connector.read_scope(pr_number) != scope:
            return RefreshSubmission(pr_number, "scope-changed")
    except Exception:  # noqa: BLE001 - a connector exception leaves the operation unverified.
        return RefreshSubmission(pr_number, "preflight-unavailable")

    try:
        approval_id = _post_and_verify(connector, pr_number, approval)
    except Exception:  # noqa: BLE001 - a connector exception leaves the operation unverified.
        return RefreshSubmission(pr_number, "approval-unconfirmed")
    try:
        if connector.read_scope(pr_number) != scope:
            return RefreshSubmission(pr_number, "scope-changed", approval_id)
    except Exception:  # noqa: BLE001 - a connector exception leaves the operation unverified.
        return RefreshSubmission(pr_number, "preflight-unavailable", approval_id)
    try:
        trigger_id = _post_and_verify(connector, scope.issue_number, f"/agent-os refresh-pr {pr_number}")
    except Exception:  # noqa: BLE001 - a connector exception leaves the operation unverified.
        return RefreshSubmission(pr_number, "trigger-unconfirmed", approval_id)
    return RefreshSubmission(pr_number, "submitted", approval_id, trigger_id)


def submit_refresh_batch(
    connector: RefreshConnector,
    *,
    pr_numbers: tuple[int, ...],
    decision_reference: str,
    max_issue_workers: int = 1,
) -> tuple[RefreshSubmission, ...]:
    """Submit separately bound refreshes from one explicit owner decision.

    The trusted host serializes per PR and holds each linked-issue lane until
    its workflow reaches a terminal result. Only opt into multiple workers
    with a thread-safe connector. An uncertain post must not be retried blindly.
    The decision reference is audit evidence, not authentication.
    Submitted means both comments were read back, not that Actions succeeded.
    """
    if (
        type(pr_numbers) is not tuple
        or not 0 < len(pr_numbers) <= _MAX_BATCH
        or any(type(pr) is not int or pr <= 0 for pr in pr_numbers)
        or len(set(pr_numbers)) != len(pr_numbers)
        or type(max_issue_workers) is not int
        or not 1 <= max_issue_workers <= _MAX_ISSUE_WORKERS
        or type(decision_reference) is not str
        or _DECISION.fullmatch(decision_reference) is None
    ):
        raise ValueError("expected bounded, unique PR targets and a trusted host decision reference")
    def preflight(pr: int) -> RefreshScope | RefreshSubmission:
        return _read_initial_scope(connector, pr)

    def select(
        candidates: tuple[RefreshScope | RefreshSubmission, ...],
    ) -> tuple[RefreshScope | RefreshSubmission, ...]:
        issues: set[int] = set()
        selected: list[RefreshScope | RefreshSubmission] = []
        for candidate in candidates:
            if isinstance(candidate, RefreshScope):
                if candidate.issue_number in issues:
                    selected.append(RefreshSubmission(candidate.pr_number, "shared-issue-deferred"))
                    continue
                issues.add(candidate.issue_number)
            selected.append(candidate)
        return tuple(selected)

    def submit(candidate: RefreshScope | RefreshSubmission) -> RefreshSubmission:
        if isinstance(candidate, RefreshSubmission):
            return candidate
        return _submit(connector, candidate, decision_reference)

    if max_issue_workers == 1:
        return tuple(map(submit, select(tuple(map(preflight, pr_numbers)))))
    with ThreadPoolExecutor(max_workers=max_issue_workers, thread_name_prefix="refresh-issue") as executor:
        # Do not write before resolving the issue groups. GitHub can replace a
        # pending workflow in the same concurrency group, even without cancel.
        candidates = select(tuple(executor.map(preflight, pr_numbers)))
        return tuple(executor.map(submit, candidates))
