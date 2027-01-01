"""Read-only, exact-head CKR6 refresh planning for the GitHub-owned event lane.

An event wakes the planner, but does not authorize posting. A previous owner
request is context for a candidate, never a grant for a different head.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass

from . import ckr6_mutation_gate as gate
from .ckr6_github_bridge import GITHUB_REPOSITORY
from .ckr6_production.github_transport import GitHubRestTransport, GitHubTransportError, env_token_source
from .ckr6_production.http import MAX_RESPONSE_BYTES_CEILING, HttpTransportError, UrllibHttpClient


class RefreshBlocked(ValueError):
    """Finite, safe-to-publish reason."""


@dataclass(frozen=True)
class RefreshPlan:
    reason: str
    pr_number: int | None = None
    issue_number: int | None = None
    head_sha: str | None = None
    previous_request_id: int | None = None

    def summary(self) -> dict[str, object]:
        return {
            "reason": self.reason,
            "pr_number": self.pr_number,
            "issue_number": self.issue_number,
            "head_sha": self.head_sha,
            "previous_request_id": self.previous_request_id,
            "candidate_prepared": False,
            "request_posted": False,
        }


def _mapping(value):
    if not isinstance(value, Mapping):
        raise RefreshBlocked("pr-identity-invalid")
    return value


def _binding(pull: object, default_branch: str) -> tuple[int, str, str]:
    record = _mapping(pull)
    number = record.get("number")
    head, base = _mapping(record.get("head")), _mapping(record.get("base"))
    if (
        type(number) is not int or number < 1
        or record.get("state") != "open"
        or not default_branch or base.get("ref") != default_branch
        or any(_mapping(side.get("repo")).get("full_name") != GITHUB_REPOSITORY for side in (head, base))
    ):
        raise RefreshBlocked("pr-identity-invalid")
    ref, sha = head.get("ref"), head.get("sha")
    if type(ref) is not str or not ref.strip() or type(sha) is not str or not gate._HEAD_SHA_RE.fullmatch(sha):
        raise RefreshBlocked("pr-identity-invalid")
    return number, ref, sha


def plan_refresh(event, *, default_branch, transport):
    if not isinstance(event, Mapping) or event.get("action") not in ("opened", "synchronize", "reopened", "edited"):
        return RefreshPlan("event-not-applicable")
    number = issue = sha = None
    try:
        number, ref, sha = _binding(event.get("pull_request"), default_branch)
        live = transport.read_pull(number)
        if _binding(live, default_branch) != (number, ref, sha):
            return RefreshPlan("pr-head-not-current", number, head_sha=sha)
        try:
            issue = gate._pr_parent_issue(live, number)
        except ValueError as exc:
            if str(exc) == gate.ISSUE_LINK_AMBIGUOUS:
                return RefreshPlan(gate.ISSUE_LINK_AMBIGUOUS, number, head_sha=sha)
            return RefreshPlan("pr-body-invalid", number, head_sha=sha)
        if issue is None:
            return RefreshPlan(gate.ISSUE_LINK_MISSING, number, head_sha=sha)

        observed = transport.read_pr_head_observed_at(number, ref, sha)
        if observed is None:
            return RefreshPlan(gate.HEAD_PROPOSAL_UNPROVEN, number, issue, sha)
        def comments(thread: int):
            return gate.read_bounded_comment_pages(
                lambda page: transport.read_comment_page(thread, page), require_unique_ids=True,
            )

        issue_rows, pr_rows = comments(issue), comments(number)

        def evaluate(head, timestamp):
            return gate.evaluate_mutation_boundary(
                repository=GITHUB_REPOSITORY, issue_number=issue, issue_comments=issue_rows,
                pr_number=number, pr_comments=pr_rows, head_sha=head, head_proposed_at=timestamp,
            )

        current = evaluate(sha, observed)
        plan = RefreshPlan(current.reason_code, number, issue, sha, current.request_comment_id)
        if current.reason_code != gate.REQUEST_HEAD_UNBOUND:
            return plan
        if current.operation != "issue-start":
            return RefreshPlan("previous-request-not-issue-start", number, issue, sha, current.request_comment_id)

        # A changed PR head needs fresh CI, not a new owner lesson request.
        return RefreshPlan("head-change-no-new-request-required", number, issue, sha, current.request_comment_id)
    except RefreshBlocked as exc:
        return RefreshPlan(str(exc), number, issue, sha)
    except (GitHubTransportError, gate.GitHubIssueCommentReadUnavailable, HttpTransportError, OSError, ValueError):
        return RefreshPlan(gate.READ_UNAVAILABLE, number, issue, sha)


def main() -> int:
    if sys.argv[1:]:
        return 2
    if os.getenv("GITHUB_EVENT_NAME") != "pull_request" or os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY:
        print(json.dumps(RefreshPlan("event-not-applicable").summary()))
        return 0
    try:
        event = gate._load_event(os.environ["GITHUB_EVENT_PATH"])
        transport = GitHubRestTransport(
            UrllibHttpClient(timeout=5, max_response_bytes=MAX_RESPONSE_BYTES_CEILING),
            repository=GITHUB_REPOSITORY, token_source=env_token_source(),
        )
        for attempt in range(3):
            plan = plan_refresh(event, default_branch=os.getenv("CKR6_DEFAULT_BRANCH", ""),
                                transport=transport)
            if plan.reason != gate.HEAD_PROPOSAL_UNPROVEN or attempt == 2:
                break
            time.sleep(5)  # bounded read-only wait for Actions observation
    except (OSError, KeyError, ValueError):
        plan = RefreshPlan(gate.EVENT_INVALID)
    print(json.dumps(plan.summary(), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
