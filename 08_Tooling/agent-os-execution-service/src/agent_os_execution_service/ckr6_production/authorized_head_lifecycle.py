"""Trusted-host CKR6 per-head connector, not a new evaluator or status writer.

Requires an authenticated host, owner-authenticated refresh, and protected
original intake. No Actions credential, workflow, or authority is created here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .github_transport import bind_live_pull_request
from .protected_state import ProtectedStateBlocked
from .. import ckr6_mutation_gate as gate

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_REASON = re.compile(r"[a-z0-9-]+(?::[a-z0-9-]+)*\Z")


class HeadLifecycleBlocked(ValueError):
    """Finite STOP reason, never a provider exception or authority grant."""


@dataclass(frozen=True, slots=True)
class VerifiedHeadLearning:
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    task_approval_id: str
    request_comment_id: int
    status: str
    gate_reason: str
    # Only evidence for an independent aggregate, never a merge verdict.


def _stopped(reason: object) -> HeadLifecycleBlocked:
    return HeadLifecycleBlocked(
        reason if type(reason) is str and 1 <= len(reason) <= 85 and _REASON.fullmatch(reason)
        else "ckr6-head-evaluation-unavailable"
    )


def evaluate_authorized_head(
    *,
    host: Any,
    metadata: Any,
    store: Any,
    transport: Any,
    key: bytes,
    clock: Any,
    pr_number: int,
    head_sha: str,
) -> VerifiedHeadLearning:
    """Verify original grant, reuse journaled host refresh, then recheck gate.

    The host already posts through an authenticated owner credential, recovers
    its durable journal, and consumes the canonical CKR6 bridge result. This
    wrapper adds protected-scope checks and independently replays the existing
    mutation gate over bounded GitHub comment reads. It does not publish status.
    """
    try:
        metadata.validate()
    except (AttributeError, TypeError, ValueError):
        raise HeadLifecycleBlocked("ckr6-head-task-invalid") from None
    repository = metadata.repository
    issues = metadata.linked_issue_numbers
    if (
        type(pr_number) is not int or pr_number < 1
        or type(head_sha) is not str or _SHA.fullmatch(head_sha) is None
        or type(issues) is not tuple or len(issues) != 1
        or type(issues[0]) is not int or issues[0] < 1
        or type(key) is not bytes or len(key) < 32
    ):
        raise HeadLifecycleBlocked("ckr6-head-binding-invalid")
    issue_number = issues[0]

    def check_live():
        return bind_live_pull_request(
            transport.read_pull(pr_number), repository=repository,
            pr_number=pr_number, head_sha=head_sha, issue_number=issue_number,
        )

    def check_grant():
        verified = store.bind_current_head(
            transport, repository=repository, pr_number=pr_number,
            event_head=head_sha, key=key, clock=clock,
        )
        if (
            verified.head_sha != head_sha or verified.pr_number != pr_number
            or verified.issue_number != issue_number or verified.repository != repository
            or type(verified.task_approval_id) is not str or not verified.task_approval_id
        ):
            raise HeadLifecycleBlocked("ckr6-head-grant-mismatch")
        return verified

    try:
        initial = check_live()
        bound = check_grant()
    except HeadLifecycleBlocked:
        raise
    except ProtectedStateBlocked as exc:
        raise _stopped(str(exc)) from None
    except Exception:
        raise HeadLifecycleBlocked("ckr6-head-grant-unavailable") from None

    # No new CKR6 engine. Do not bypass the trusted host or its request journal.
    try:
        observation = host.refresh_pr_request(
            metadata, pr_number=pr_number, event_head_sha=head_sha,
        )
    except Exception:
        raise HeadLifecycleBlocked("ckr6-head-producer-unavailable") from None
    if type(observation.reason) is not str or observation.reason != "result-consumed":
        raise _stopped(observation.reason)
    request_id = observation.request_comment_id
    result = observation.result
    if (
        type(request_id) is not int or request_id < 1
        or not isinstance(result, Mapping)
        or result.get("request_comment_id") != request_id
        or result.get("repository") != repository
        or result.get("issue_number") != issue_number
        or result.get("operation") != "issue-start"
    ):
        raise HeadLifecycleBlocked("ckr6-head-result-mismatch")

    try:
        try:
            before_gate = check_live()
        except ValueError:
            raise HeadLifecycleBlocked("ckr6-head-superseded") from None
        if before_gate != initial:
            raise HeadLifecycleBlocked("ckr6-head-superseded")
        observed_at = transport.read_pr_head_observed_at(
            pr_number, initial.head_ref, head_sha,
        )
        if type(observed_at) is not str or not observed_at:
            raise HeadLifecycleBlocked("ckr6-head-proposal-unverified")
        issue_comments = gate.read_bounded_comment_pages(
            lambda page: transport.read_comment_page(issue_number, page),
            require_unique_ids=True,
        )
        pr_comments = gate.read_bounded_comment_pages(
            lambda page: transport.read_comment_page(pr_number, page),
            require_unique_ids=True,
        )
        decision = gate.evaluate_mutation_boundary(
            repository=repository, issue_number=issue_number,
            issue_comments=issue_comments, pr_number=pr_number,
            pr_comments=pr_comments, head_sha=head_sha,
            head_proposed_at=observed_at,
        )
        if (
            decision.admitted is not True or decision.reason_code != gate.ADMITTED
            or decision.operation != "issue-start"
        ):
            raise _stopped(decision.reason_code)
        if decision.request_comment_id != request_id or decision.status != result.get("status"):
            raise HeadLifecycleBlocked("ckr6-head-result-mismatch")
        # Historical infrastructure fallback is not a completed evaluation.
        if decision.status not in ("sufficient", "not-needed"):
            raise HeadLifecycleBlocked("ckr6-head-evaluation-incomplete")
        try:
            if check_live() != initial:
                raise HeadLifecycleBlocked("ckr6-head-superseded")
        except ValueError:
            raise HeadLifecycleBlocked("ckr6-head-superseded") from None
        try:
            after = check_grant()
        except HeadLifecycleBlocked:
            raise
        except ProtectedStateBlocked as exc:
            raise _stopped(str(exc)) from None
        except Exception:
            raise HeadLifecycleBlocked("ckr6-head-grant-unavailable") from None
        if after != bound:
            raise HeadLifecycleBlocked("ckr6-head-grant-changed")
        try:
            if check_live() != initial:
                raise HeadLifecycleBlocked("ckr6-head-superseded")
        except ValueError:
            raise HeadLifecycleBlocked("ckr6-head-superseded") from None
    except HeadLifecycleBlocked:
        raise
    except Exception:
        raise HeadLifecycleBlocked("ckr6-head-verification-unavailable") from None

    return VerifiedHeadLearning(
        repository=repository, issue_number=issue_number,
        pr_number=pr_number, head_sha=head_sha,
        task_approval_id=bound.task_approval_id,
        request_comment_id=request_id, status=decision.status,
        gate_reason=decision.reason_code,
    )
