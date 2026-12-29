"""Carry one trusted intake decision to successive PR heads, without granting writes.

The intake and the head verifier run on trusted hosts. Only the intake can publish
to the authoritative active-record source; the verifier reads that source twice.
Neither PR metadata nor a requestor can select the source, key or approval record.
"""

from __future__ import annotations

import hmac
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from pathlib import PurePosixPath

from scripts.agent_os_execution_checkpoint.identity import (
    canonical_identifier,
    canonical_json_bytes,
    domain_digest,
    parse_canonical_utc,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import (
    AcceptanceCriterion,
    parse_criteria_section,
)
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from scripts.agent_os_issue_labels.pr_branch_refresh_provider import project_github_changed_paths

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..ckr6_mutation_gate import ISSUE_LINK_AMBIGUOUS, ISSUE_LINK_MISSING
from .github_transport import GitHubRestTransport, GitHubTransportError, bind_live_pull_request

_DOMAIN = "agent-os.ckr6-task-approval"
_MAX_RECORD = 65536
_MAX_PATHS = 100
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class TaskApprovalBlocked(ValueError):
    """A finite, safe-to-report reason; never includes the record or credentials."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise TaskApprovalBlocked(reason)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _path(value: object) -> bool:
    if type(value) is not str or not value or len(value) > 240:
        return False
    # A narrow exact-file scope, not a glob, path prefix, or filesystem path lookup.
    path = PurePosixPath(value)
    return (
        value not in {".", ".."}
        and not path.is_absolute()
        and path.as_posix() == value
        and all(re.fullmatch(r"[A-Za-z0-9_.-]+", p) and p != ".." for p in path.parts)
    )


@dataclass(frozen=True, slots=True)
class ScopedTaskApproval:
    """Original, deliberately bounded intake decision; construction confers no authority."""

    decision_id: str
    task_id: str
    repository: str
    issue_number: int
    issue_digest: str
    pr_number: int
    head_ref: str
    base_ref: str
    base_sha: str
    first_head_sha: str
    allowed_paths: tuple[str, ...]
    approved_at: str
    expires_at: str

    def __post_init__(self) -> None:
        try:
            for value in (self.decision_id, self.task_id, self.head_ref, self.base_ref):
                canonical_identifier(value, max_length=128)
            start = parse_canonical_utc(self.approved_at)
            end = parse_canonical_utc(self.expires_at)
        except (TypeError, ValueError):
            raise TaskApprovalBlocked("ckr6-task-approval-invalid") from None
        _require(
            type(self.repository) is str and self.repository == GITHUB_REPOSITORY
            and all(type(i) is int and i > 0 for i in (self.issue_number, self.pr_number))
            and self.issue_number != self.pr_number
            and self.head_ref != self.base_ref
            and _matches(_SHA, self.base_sha)
            and _matches(_SHA, self.first_head_sha) and self.first_head_sha != self.base_sha
            and _matches(_DIGEST, self.issue_digest)
            and timedelta(0) < end - start <= timedelta(days=7),
            "ckr6-task-approval-invalid",
        )
        paths = self.allowed_paths
        _require(
            type(paths) is tuple
            and 0 < len(paths) <= _MAX_PATHS
            and all(_path(p) for p in paths)
            and tuple(sorted(set(paths))) == paths,
            "ckr6-task-approval-scope-invalid",
        )


def _tag(payload: bytes, key: bytes) -> str:
    # Dedicated deployment key, never a GitHub token and never from a PR event.
    _require(type(key) is bytes and len(key) == 32, "ckr6-task-approval-key-unavailable")
    return hmac.digest(key, b"agent-os.ckr6-task-approval:v1\0" + payload, "sha256").hex()


def seal_intake_approval(approval: ScopedTaskApproval, *, key: bytes) -> bytes:
    """Called only by trusted intake after authenticating its original decision."""
    _require(type(approval) is ScopedTaskApproval, "ckr6-task-approval-invalid")
    payload = asdict(approval)
    return canonical_json_bytes({"approval": payload, "mac": _tag(canonical_json_bytes(payload), key)})


def _require_approval_payload(payload: object) -> None:
    """The JSON shape of an approval: exactly its fields, paths as a list."""
    _require(
        type(payload) is dict and set(payload) == {f.name for f in fields(ScopedTaskApproval)}
        and type(payload["allowed_paths"]) is list,
        "ckr6-task-approval-invalid",
    )


def approval_from_payload(payload: object) -> ScopedTaskApproval:
    """Parse the JSON form of an approval. Parsing confers no authority."""
    _require_approval_payload(payload)
    try:
        return ScopedTaskApproval(**{**payload, "allowed_paths": tuple(payload["allowed_paths"])})
    except TaskApprovalBlocked:
        raise
    except (ValueError, TypeError):
        raise TaskApprovalBlocked("ckr6-task-approval-invalid") from None


def approval_payload(approval: ScopedTaskApproval) -> dict[str, object]:
    return {**asdict(approval), "allowed_paths": list(approval.allowed_paths)}


def task_approval_identity(approval: ScopedTaskApproval) -> str:
    return domain_digest(_DOMAIN, asdict(approval))


def _open_record(record: bytes | None, key: bytes) -> ScopedTaskApproval:
    _require(record is not None, "ckr6-task-approval-missing")
    # An empty record is refused by the JSON parse below, with the same reason.
    _require(type(record) is bytes and len(record) <= _MAX_RECORD, "ckr6-task-approval-invalid")
    try:
        wrapped = json.loads(record)
        _require(
            type(wrapped) is dict
            and set(wrapped) == {"approval", "mac"}
            and _matches(_DIGEST, wrapped["mac"])
            and canonical_json_bytes(wrapped) == record,
            "ckr6-task-approval-invalid",
        )
        payload = wrapped["approval"]
        # Shape first, so a malformed payload never reaches the MAC check.
        _require_approval_payload(payload)
        _require(
            hmac.compare_digest(_tag(canonical_json_bytes(payload), key), wrapped["mac"]),
            "ckr6-task-approval-unauthenticated",
        )
        return approval_from_payload(payload)
    except TaskApprovalBlocked:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise TaskApprovalBlocked("ckr6-task-approval-invalid") from None


def _read_record(
    read_active: Callable[[str, int], bytes | None], repository: str, pr_number: int,
) -> bytes | None:
    try:
        return read_active(repository, pr_number)
    except (OSError, RuntimeError, ValueError):
        raise TaskApprovalBlocked("ckr6-task-approval-source-unavailable") from None


def _check_time(approval: ScopedTaskApproval, now: datetime) -> None:
    _require(isinstance(now, datetime) and now.utcoffset() is not None, "ckr6-task-approval-clock-invalid")
    _require(now >= parse_canonical_utc(approval.approved_at), "ckr6-task-approval-not-yet-active")
    _require(now < parse_canonical_utc(approval.expires_at), "ckr6-task-approval-expired")


def _read_provider(read: Callable[..., dict], *args: object) -> dict:
    try:
        return read(*args)
    except GitHubTransportError:
        raise TaskApprovalBlocked("ckr6-task-approval-github-unavailable") from None


def _read_target(transport: GitHubRestTransport, a: ScopedTaskApproval, head: str) -> int:
    pr = _read_provider(transport.read_pull, a.pr_number)
    try:
        binding = bind_live_pull_request(
            pr, repository=a.repository, pr_number=a.pr_number,
            head_sha=head, issue_number=a.issue_number,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "pr-head-not-current":
            reason = "ckr6-task-approval-head-stale"
        elif code in (ISSUE_LINK_MISSING, ISSUE_LINK_AMBIGUOUS, "pr-issue-mismatch"):
            reason = "ckr6-task-approval-issue-link-mismatch"
        else:
            reason = "ckr6-task-approval-pr-mismatch"
        raise TaskApprovalBlocked(reason) from None
    _require((binding.head_ref, binding.base_ref) == (a.head_ref, a.base_ref),
             "ckr6-task-approval-pr-mismatch")
    _require(binding.base_sha == a.base_sha, "ckr6-task-approval-base-changed")
    count = pr.get("changed_files")
    _require(type(count) is int and 0 < count <= _MAX_PATHS, "ckr6-task-approval-change-evidence-invalid")
    return count


def _read_criteria(transport: GitHubRestTransport, a: ScopedTaskApproval) -> tuple[AcceptanceCriterion, ...]:
    issue = _read_provider(transport.read_issue, a.issue_number)
    body = issue.get("body")
    _require(
        type(issue.get("number")) is int and issue["number"] == a.issue_number
        and issue.get("state") == "open" and "pull_request" not in issue
        and type(body) is str,
        "ckr6-task-approval-issue-unavailable",
    )
    try:
        digest = issue_body_digest(body)
    except UnicodeError:
        raise TaskApprovalBlocked("ckr6-task-approval-issue-unavailable") from None
    _require(digest == a.issue_digest, "ckr6-task-approval-issue-changed")
    entries = parse_criteria_section(body)
    _require(bool(entries) and all(e.parsable for e in entries), "ckr6-task-approval-criteria-unavailable")
    return tuple(AcceptanceCriterion(e.index, e.text, e.identity) for e in entries)


def _read_forward_comparison(transport: GitHubRestTransport, base: str, head: str) -> dict:
    comparison = _read_provider(transport.read_base_comparison, base, head)
    for field in ("base_commit", "merge_base_commit"):
        commit = comparison.get(field)
        _require(isinstance(commit, Mapping) and commit.get("sha") == base,
                 "ckr6-task-approval-lineage-mismatch")
    _require(comparison.get("status") == "ahead", "ckr6-task-approval-lineage-mismatch")
    return comparison


@dataclass(frozen=True, slots=True)
class VerifiedTaskHead:
    """Exact-head input for a trusted producer, not a CKR6 verdict or an execution grant."""

    task_approval_id: str
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    base_sha: str
    issue_digest: str
    criteria: tuple[AcceptanceCriterion, ...]
    changed_paths: tuple[str, ...]
    approval: ScopedTaskApproval


def bind_current_task_head(
    transport: GitHubRestTransport,
    *,
    read_active: Callable[[str, int], bytes | None],
    key: bytes,
    repository: str,
    pr_number: int,
    event_head: str,
    clock: Callable[[], datetime],
) -> VerifiedTaskHead:
    """Verify an Actions wake without taking authorization from the event.

    The reader must use the protected current-record source, not a record supplied
    by the event, a PR checkout, a comment, or a stale cache. Revocation is removal
    at the source and a failed read never falls back to an old record.
    """
    _require(
        type(repository) is str and repository == GITHUB_REPOSITORY and type(pr_number) is int and pr_number > 0
        and _matches(_SHA, event_head),
        "ckr6-task-approval-event-invalid",
    )
    record = _read_record(read_active, repository, pr_number)
    approval = _open_record(record, key)
    _require(approval.repository == repository and approval.pr_number == pr_number,
             "ckr6-task-approval-target-mismatch")
    verified = verify_task_head(transport, approval, event_head, clock=clock)
    current = _read_record(read_active, repository, pr_number)
    _require(type(current) is bytes and current == record, "ckr6-task-approval-record-changed")
    _check_time(approval, clock())
    return verified


def verify_task_head(
    transport: GitHubRestTransport, approval: ScopedTaskApproval, event_head: str, *,
    clock: Callable[[], datetime],
) -> VerifiedTaskHead:
    """Live PR, criteria, lineage and exact-file checks for ``approval`` on one head.

    The caller must separately establish that ``approval`` is owner-authorized.
    """
    _check_time(approval, clock())
    count = _read_target(transport, approval, event_head)
    criteria = _read_criteria(transport, approval)
    if event_head != approval.first_head_sha:
        _read_forward_comparison(transport, approval.first_head_sha, event_head)
    compare = _read_forward_comparison(transport, approval.base_sha, event_head)
    rows = compare.get("files")
    _require(
        type(rows) is list and all(
            isinstance(r, Mapping)
            and r.get("status") in ("added", "modified", "removed", "renamed")
            for r in rows
        ),
        "ckr6-task-approval-change-evidence-invalid",
    )
    try:
        paths = project_github_changed_paths(rows, expected_row_count=count)
    except (TypeError, ValueError):
        raise TaskApprovalBlocked("ckr6-task-approval-change-evidence-invalid") from None
    _require(set(paths) <= set(approval.allowed_paths), "ckr6-task-approval-scope-exceeded")

    # Check the live input again every time. An old evaluation isn't proof for B.
    _read_criteria(transport, approval)
    _require(_read_target(transport, approval, event_head) == count, "ckr6-task-approval-change-evidence-invalid")
    _check_time(approval, clock())
    return VerifiedTaskHead(
        task_approval_identity(approval),
        approval.repository, approval.issue_number, approval.pr_number, event_head,
        approval.base_sha, approval.issue_digest, criteria, paths, approval,
    )
