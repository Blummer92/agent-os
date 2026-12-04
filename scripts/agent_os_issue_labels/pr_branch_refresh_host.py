"""Trusted-host continuation for chat-requested PR refresh.

This is an adapter for an already authenticated owner decision, not a chat
authentication service. GitHub Actions remains the only branch writer.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from zipfile import ZipFile

from scripts.agent_os_github_git_objects.models import require_sha40
from scripts.agent_os_issue_acceptance.parse_pr import _mask_non_authoritative_markdown

from .pr_branch_refresh_actions import _OWNER_ID, _REPOSITORY, _REPOSITORY_ID
from .pr_branch_refresh_actions_runner import _proven_branch_write
from .pr_branch_refresh_authorization import (
    RefreshAuthorization,
    RefreshAuthorizationState,
)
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
_SUBMISSION_STATES = frozenset({
    "submitted", "scope-unverified", "preflight-unavailable", "decision-already-recorded",
    "scope-changed", "approval-unconfirmed", "trigger-unconfirmed", "shared-issue-deferred",
})
_ISSUE_LINK = re.compile(r"^Part of #([1-9][0-9]*)[ \t]*$", re.MULTILINE)
_ISSUE_CLAIM = re.compile(r"^[ \t]*(?:[-*][ \t]+)?Part[ \t]+of\b", re.IGNORECASE | re.MULTILINE)
_API = f"https://api.github.com/repos/{_REPOSITORY}"
_INGRESS_WORKFLOW_ID = 336237141
_MAX_RESULT_BYTES = 64 * 1024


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
    download_artifact: Callable[[int], bytes] | None = None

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
        prefix = f"{_API}/issues/"
        target_url = row["issue_url"]
        target = target_url.removeprefix(prefix)
        if target == target_url or not target.isascii() or not target.isdecimal():
            raise ValueError("comment outside canonical repository")
        return RefreshComment(row["id"], int(target), row["user"]["id"], row["body"])

    def read_comments(self, pr_number: int) -> tuple[RefreshComment, ...]:
        rows = tuple(self._comment(row) for row in self._rows(f"issues/{pr_number}/comments", MAX_COMMENTS))
        if any(row.target != pr_number for row in rows) or len({row.comment_id for row in rows}) != len(rows):
            raise ValueError("comment pagination or target mismatch")
        return rows

    def read_comment(self, comment_id: int) -> RefreshComment:
        return self._comment(self.get(f"{_API}/issues/comments/{comment_id}"))

    def read_refresh_outcome(
        self, submission: RefreshSubmission, *, run_id: int,
    ) -> RefreshOutcome:
        """Check one known run; never wait, dispatch, or infer success."""
        unknown = RefreshOutcome(submission.pr_number, "workflow-unverified")
        if (
            submission.status != "submitted"
            or not all(_positive_id(value) for value in (
                submission.pr_number, submission.approval_comment_id,
                submission.trigger_comment_id, run_id,
            ))
            or self.download_artifact is None
        ):
            return unknown
        try:
            return self._verified_outcome(submission, run_id) or unknown
        except Exception:  # Connector and artifact errors cannot verify a run.
            return unknown

    def read_refresh_batch_outcome(
        self, submissions: tuple[RefreshSubmission, ...], *, run_ids: Mapping[int, int],
    ) -> RefreshBatchOutcome:
        """Summarize one explicit batch in input order; uncertainty never counts."""
        if (
            type(submissions) is not tuple
            or not 0 < len(submissions) <= _MAX_BATCH
            or any(
                type(item) is not RefreshSubmission
                or not _positive_id(item.pr_number)
                or item.status not in _SUBMISSION_STATES
                for item in submissions
            )
            or len({item.pr_number for item in submissions}) != len(submissions)
            or not isinstance(run_ids, Mapping)
            or len(run_ids) > len(submissions)
            or any(type(pr) is not int or pr not in {item.pr_number for item in submissions}
                   for pr in run_ids)
        ):
            raise ValueError("expected one bounded batch and only its known run IDs")
        outcomes = tuple(
            self.read_refresh_outcome(item, run_id=run_ids.get(item.pr_number, 0))
            if item.status == "submitted" else RefreshOutcome(item.pr_number, item.status)
            for item in submissions
        )
        return RefreshBatchOutcome(outcomes)

    def _verified_outcome(
        self, submission: RefreshSubmission, run_id: int,
    ) -> RefreshOutcome | None:
        approval = self.read_comment(submission.approval_comment_id)
        trigger = self.read_comment(submission.trigger_comment_id)
        pr = submission.pr_number
        admitted = _owner_approval(approval, pr)
        if (
            admitted is None
            or admitted.state is not RefreshAuthorizationState.AUTHORIZED
            or admitted.branch_refresh_authorized is not True
            or approval.comment_id != submission.approval_comment_id
            or trigger.comment_id != submission.trigger_comment_id
            or trigger.author_id != _OWNER_ID
            or trigger.body != f"/agent-os refresh-pr {pr}"
            or not _positive_id(trigger.target)
            or trigger.target == pr
        ):
            return None
        route = f"{_API}/actions/runs/{run_id}"
        run = self.get(route)
        if (
            run["id"] != run_id
            or run["repository"]["id"] != _REPOSITORY_ID
            or run["head_repository"]["id"] != _REPOSITORY_ID
            or run["workflow_id"] != _INGRESS_WORKFLOW_ID
            or run["event"] != "issue_comment"
            or run["head_branch"] != "main"
            or run["head_sha"] != admitted.expected_main_sha
            or run["actor"]["id"] != _OWNER_ID
            or type(run["run_attempt"]) is not int or run["run_attempt"] != 1
            or run["status"] != "completed"
            or run["conclusion"] not in {"success", "failure"}
        ):
            return None

        name = f"agent-os-refresh-{run_id}-1"
        listing = self.get(f"{route}/artifacts?name={name}&per_page=2")
        if type(listing["total_count"]) is not int or listing["total_count"] != 1:
            return None
        artifact, = listing["artifacts"]
        if (
            not _positive_id(artifact["id"])
            or artifact["name"] != name
            or artifact["expired"] is not False
            or artifact["workflow_run"]["id"] != run_id
        ):
            return None
        result = _download_refresh_result(artifact, self.download_artifact)
        if (
            result["repository"] != _REPOSITORY or result["pr_number"] != pr
            or result["invocation_id"] != f"actions:{run_id}:1"
            or result["trigger_comment_id"] != submission.trigger_comment_id
            or type(result["mutation_count"]) is not int
        ):
            return None
        if (
            result["status"] == "blocked"
            and result["authorization_id"] in (None, admitted.authorization_id)
            and result["mutation_count"] == 0
            and result["side_effects_performed"] is False
        ):
            return RefreshOutcome(pr, "workflow-blocked", run_id)
        receipt = result["refresh_receipt"]
        receipt_unverified = (
            result["status"] == "needs-decision"
            and result["authorization_receipt_published"] is False
            and type(result["reason_codes"]) is list
            and "authorization.receipt-publication-failed" in result["reason_codes"]
        )
        status = receipt["status"] if receipt_unverified else result["status"]
        if (
            result["authorization_id"] != admitted.authorization_id
            or receipt["status"] != status
            or not _proven_branch_write(
                receipt,
                status=status,
                side_effects=result["side_effects_performed"] is True,
                mutation_count=result["mutation_count"],
                authorization_id=admitted.authorization_id,
                head_sha=admitted.expected_head_sha,
                main_sha=admitted.expected_main_sha,
            )
        ):
            return None
        current = self.read_scope(pr)
        if (
            not _valid_scope(current, pr)
            or current.issue_number != trigger.target
            or current.head_sha != receipt["new_head_sha"]
            or current.main_sha != admitted.expected_main_sha
            or tuple(sorted(current.changed_paths)) != admitted.allowed_changed_paths
        ):
            return None
        if (
            result.get("authorization_receipt_published") is not True
            or not _positive_id(result.get("authorization_receipt_comment_id"))
        ):
            outcome = "refreshed-receipt-unverified"
        else:
            outcome = "refreshed" if status == "converged" else "refreshed-validation-failing"
        return RefreshOutcome(pr, outcome, run_id, current.head_sha, receipt["validation_status"])


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    pr_number: int
    status: str
    run_id: int | None = None
    new_head_sha: str | None = None
    validation_status: str | None = None


@dataclass(frozen=True, slots=True)
class RefreshBatchOutcome:
    outcomes: tuple[RefreshOutcome, ...]

    @property
    def status_counts(self) -> tuple[tuple[str, int], ...]:
        return tuple(sorted(Counter(item.status for item in self.outcomes).items()))

    @property
    def complete(self) -> bool:
        return bool(self.outcomes) and all(item.status == "refreshed" for item in self.outcomes)


def _positive_id(value: object) -> bool:
    return type(value) is int and value > 0


def _download_refresh_result(
    artifact: dict, download_artifact: Callable[[int], bytes],
) -> dict:
    size = artifact["size_in_bytes"]
    if not _positive_id(size) or size > _MAX_RESULT_BYTES:
        raise ValueError("artifact exceeds the readback bound")
    archive = download_artifact(artifact["id"])
    if (
        type(archive) is not bytes
        or len(archive) != size
        or artifact["digest"] != f"sha256:{hashlib.sha256(archive).hexdigest()}"
    ):
        raise ValueError("artifact bytes do not match canonical metadata")
    # Reuse the existing archive policy without loading the CI collector when
    # the host only submits comments.
    from scripts.agent_os_ci_evidence_collector import validate_archive_members

    if validate_archive_members(archive, max_total_bytes=_MAX_RESULT_BYTES, max_entries=1) != ["result.json"]:
        raise ValueError("artifact is not one bounded refresh result")
    with ZipFile(io.BytesIO(archive)) as bundle, bundle.open("result.json") as source:
        raw = source.read(_MAX_RESULT_BYTES + 1)
    result = json.loads(raw)
    canonical = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if type(result) is not dict or (canonical + "\n").encode("utf-8") != raw:
        raise ValueError("artifact does not contain a canonical refresh result")
    return result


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


def _owner_approval(comment: RefreshComment, pr_number: int) -> RefreshAuthorization | None:
    if comment.author_id != _OWNER_ID:
        return None
    payload = _two_line_payload(comment.body, AUTHORIZATION_MARKER)
    if payload is None:
        return None
    record = _authorization(payload)
    if (comment.target != pr_number or record.repository.casefold() != _REPOSITORY.casefold()
            or record.pr_number != pr_number):
        raise ValueError("owner decision binding mismatch")
    return record


def _matches_decision(
    comment: RefreshComment, pr_number: int, decision_reference: str,
) -> bool:
    record = _owner_approval(comment, pr_number)
    return record is not None and record.owner_decision_reference == decision_reference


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
    failure_status = "preflight-unavailable"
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
        for target, body, unconfirmed in (
            (pr_number, approval, "approval-unconfirmed"),
            (scope.issue_number, f"/agent-os refresh-pr {pr_number}", "trigger-unconfirmed"),
        ):
            failure_status = "preflight-unavailable"
            if connector.read_scope(pr_number) != scope:
                return RefreshSubmission(pr_number, "scope-changed", approval_id)
            failure_status = unconfirmed
            comment_id = _post_and_verify(connector, target, body)
            if approval_id is None:
                approval_id = comment_id
    except Exception:  # noqa: BLE001 - do not retry an unverified read or post.
        return RefreshSubmission(pr_number, failure_status, approval_id)
    return RefreshSubmission(pr_number, "submitted", approval_id, comment_id)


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
    Submitted means both comments were read back, not that Actions succeeded.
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

    return tuple(map(submit, select(tuple(map(preflight, pr_numbers)))))
