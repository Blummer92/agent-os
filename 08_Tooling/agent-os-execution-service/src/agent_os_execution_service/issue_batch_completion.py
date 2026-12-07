"""Finite PR-or-no-PR completion proof for bounded multi-issue missions (#2607).

This is a thin host projection over the existing #2220 single-issue mission
completion admission. It creates no scheduler, persistence, retry, readiness,
or write authority. PR-required lanes delegate to the canonical single-issue
gate; no-PR lanes terminate only from finite canonical evidence bound to the
authenticated issue scope and to that lane's remaining acceptance criteria.
"""
from __future__ import annotations

from typing import Mapping

from scripts.agent_os_execution_interface.continuation_driver import (
    completion_continuation_payload,
)
from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_canonical_criterion_evidence,
    evaluate_mission_completion_admission,
)

_REPOSITORY_GAP = {"yes", "no", "unknown"}
_PR_REQUIRED = {"yes", "no", "unknown"}
_NO_PR_REASONS = {
    "current-main-satisfies",
    "external-only",
    "excluded-surface",
    "authorization-blocked",
    "no-repository-seam",
    "capability-blocked",
    "material-decision-required",
    "duplicate-consolidated",
}


def require_distinct_lane_issues(issue_numbers):
    numbers = tuple(issue_numbers)
    if len(set(numbers)) != len(numbers):
        raise ValueError("lane issue numbers must be unique")


def classify_issue_batch_completion(
    *,
    repository: str,
    issue_number: int,
    lane_evidence: list[dict[str, object]],
    canonical_issue_bodies: dict[int, str] | None = None,
) -> dict[str, object]:
    """Require a canonical PR or finite evidence-backed no-PR proof per lane."""
    repo = _repository(repository)
    batch_issue = _issue_number(issue_number, "issue_number")
    if type(lane_evidence) is not list or not lane_evidence:
        raise ValueError("lane_evidence must be a non-empty list")

    lanes = tuple(_classify_lane(repo, value, canonical_issue_bodies) for value in lane_evidence)
    require_distinct_lane_issues(item["issue_number"] for item in lanes)

    terminal = all(bool(item["terminal"]) for item in lanes)
    unfinished = tuple(item["issue_number"] for item in lanes if not item["terminal"])
    residual = tuple(
        item["issue_number"] for item in lanes
        if item["terminal"] and item.get("no_pr_reason") and item.get("unresolved_criteria")
    )
    reasons = (
        ("all-selected-lanes-terminal",)
        if terminal
        else tuple(f"lane-{number}-not-terminal" for number in unfinished)
    )
    if terminal and residual:
        # #2607 rule 5: a terminal batch must not read as fully delivered when
        # no-PR lanes leave named criteria with a non-repository owner.
        reasons += ("no-pr-residual-criteria-remain",)
    return {
        "repository": repo,
        "issue_number": batch_issue,
        "lanes": list(lanes),
        "terminal": terminal,
        "unfinished_issue_numbers": list(unfinished),
        "residual_criteria_issue_numbers": list(residual),
        "reason_codes": list(reasons),
        "agent_os_continuation": completion_continuation_payload(
            terminal=terminal,
            blocked=False,
            next_action="continue-incomplete-issue-lanes",
            reason_codes=reasons,
        ),
        "github_writes_authorized": False,
        "merge_authorized": False,
        "issue_closure_authorized": False,
        "workflow_authorized": False,
        "production_authorized": False,
        "external_system_write_authorized": False,
    }


def _classify_lane(repository: str, value: object, canonical_issue_bodies: dict[int, str] | None = None) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError("lane evidence entries must be mappings")
    issue = _issue_number(value.get("issue_number"), "lane issue_number")
    current_state = _text(value.get("current_state"), "current_state")
    repository_gap = _finite(value.get("repository_gap"), _REPOSITORY_GAP, "repository_gap")
    implementation_authorized = _bool(value.get("implementation_authorized"), "implementation_authorized")
    pr_required = _finite(value.get("pr_required"), _PR_REQUIRED, "pr_required")
    remaining_owner = _optional_text(value.get("remaining_owner"), "remaining_owner")

    result: dict[str, object] = {
        "issue_number": issue,
        "current_state": current_state,
        "repository_gap": repository_gap,
        "implementation_authorized": implementation_authorized,
        "pr_required": pr_required,
        "pr_number": None,
        "no_pr_reason": None,
        "remaining_owner": remaining_owner,
        "terminal": False,
        "reason_codes": [],
    }

    if repository_gap == "unknown" or pr_required == "unknown":
        result["reason_codes"] = ["lane-terminal-classification-unknown"]
        return result

    if pr_required == "yes":
        if repository_gap != "yes" or not implementation_authorized:
            result["reason_codes"] = ["pr-required-classification-inconsistent"]
            return result
        pr_number = value.get("pr_number")
        if type(pr_number) is not int or pr_number < 1:
            result["reason_codes"] = ["canonical-pr-not-proven"]
            return result
        admission = evaluate_mission_completion_admission(
            repository=repository,
            issue_number=issue,
            branch_exists=_bool(value.get("branch_exists"), "branch_exists"),
            implementation_commit_count=_nonnegative_int(
                value.get("implementation_commit_count"), "implementation_commit_count"
            ),
            draft_pr_exists=_bool(value.get("draft_pr_exists"), "draft_pr_exists"),
            canonical_pr_readback_verified=_bool(
                value.get("canonical_pr_readback_verified"),
                "canonical_pr_readback_verified",
            ),
            capable_route_available=_bool(
                value.get("capable_route_available"), "capable_route_available"
            ),
            subordinate_writes_only=_bool(
                value.get("subordinate_writes_only"), "subordinate_writes_only"
            ),
            implementation_pr_required=True,
            assignment_goal=value.get("assignment_goal", "engineering-verified"),
            canonical_issue_body=(canonical_issue_bodies or {}).get(issue),
            satisfaction=value.get("satisfaction"),
            current_issue_body_digest=value.get("current_issue_body_digest"),
            current_pr_head_sha=value.get("current_pr_head_sha"),
            satisfaction_head_sha=value.get("satisfaction_head_sha"),
            validation_status=value.get("validation_status", "unknown"),
            validation_head_sha=value.get("validation_head_sha"),
            independent_qa_required=value.get("independent_qa_required", True),
            independent_qa_status=value.get("independent_qa_status", "unknown"),
            independent_qa_head_sha=value.get("independent_qa_head_sha"),
            live_consumer_required=_optional_bool(
                value.get("live_consumer_required"), "live_consumer_required"
            ),
            live_consumer_requirement_source=_optional_text(
                value.get("live_consumer_requirement_source"),
                "live_consumer_requirement_source",
            ),
            live_consumer_reachability_proven=_optional_bool(
                value.get("live_consumer_reachability_proven"),
                "live_consumer_reachability_proven",
            ),
            live_consumer_identity=_optional_text(
                value.get("live_consumer_identity"), "live_consumer_identity"
            ),
            live_consumer_evidence_source=_optional_text(
                value.get("live_consumer_evidence_source"),
                "live_consumer_evidence_source",
            ),
            live_consumer_evidence_current=_optional_bool(
                value.get("live_consumer_evidence_current"),
                "live_consumer_evidence_current",
            ),
            live_consumer_evidence_kind=_optional_text(
                value.get("live_consumer_evidence_kind"),
                "live_consumer_evidence_kind",
            ),
            successor_issue_number=_optional_issue_number(
                value.get("successor_issue_number"), "successor_issue_number"
            ),
            successor_current=_optional_bool(
                value.get("successor_current"), "successor_current"
            ),
            successor_owns_residual_live_acceptance=_optional_bool(
                value.get("successor_owns_residual_live_acceptance"),
                "successor_owns_residual_live_acceptance",
            ),
            canonical_pr_readback_binding=_optional_text(
                value.get("canonical_pr_readback_binding"),
                "canonical_pr_readback_binding",
            ),
            live_consumer_observation_binding=_optional_text(
                value.get("live_consumer_observation_binding"),
                "live_consumer_observation_binding",
            ),
        )
        result["pr_number"] = pr_number
        result["terminal"] = admission.completion_admissible
        result["reason_codes"] = list(admission.reason_codes)
        result["unresolved_criteria"] = list(admission.unresolved_criteria)
        result["next_action"] = admission.next_action
        return result

    if repository_gap == "yes" and implementation_authorized:
        result["reason_codes"] = ["authorized-repository-gap-cannot-use-no-pr-terminal"]
        return result

    if _optional_bool(value.get("live_consumer_required"), "live_consumer_required"):
        result["reason_codes"] = ["no-pr-lane-live-consumer-required"]
        return result

    no_pr_reason = value.get("no_pr_reason")
    if type(no_pr_reason) is not str or no_pr_reason not in _NO_PR_REASONS:
        result["reason_codes"] = ["finite-no-pr-reason-not-proven"]
        return result
    canonical_evidence_verified = _bool(
        value.get("canonical_no_pr_evidence_verified"),
        "canonical_no_pr_evidence_verified",
    )
    if not canonical_evidence_verified:
        result["reason_codes"] = ["canonical-no-pr-evidence-not-proven"]
        return result
    if remaining_owner is None:
        result["reason_codes"] = ["remaining-owner-not-proven"]
        return result

    # #2607: a no-PR classification is insufficient unless it is bound to the
    # current canonical issue scope and the lane's remaining criteria. Reuse the
    # completion gate's reconciliation; a caller boolean cannot stand in for it.
    evidence = evaluate_canonical_criterion_evidence(
        repository=repository,
        issue_number=issue,
        canonical_issue_body=(canonical_issue_bodies or {}).get(issue),
        current_issue_body_digest=value.get("current_issue_body_digest"),
        satisfaction=value.get("satisfaction"),
    )
    result["unresolved_criteria"] = list(evidence.unresolved_criteria)
    if any(code != "assignment-criteria-incomplete" for code in evidence.reason_codes):
        result["reason_codes"] = list(evidence.reason_codes)
        result["next_action"] = "reacquire-current-acceptance-evidence"
        return result
    if evidence.unresolved_criteria and no_pr_reason == "current-main-satisfies":
        # Only this reason claims the repository contract is already met.
        result["reason_codes"] = ["assignment-criteria-incomplete"]
        result["next_action"] = "reconcile-unresolved-assignment-criteria"
        return result

    result["no_pr_reason"] = no_pr_reason
    result["terminal"] = True
    terminal_codes = [f"no-pr-terminal:{no_pr_reason}"]
    if evidence.unresolved_criteria:
        # Terminal for this lane only; the residual criteria stay named and
        # owned by remaining_owner rather than disappearing into the batch.
        terminal_codes.append("no-pr-residual-criteria-owned-by-remaining-owner")
    result["reason_codes"] = terminal_codes
    return result


def _repository(value: object) -> str:
    if type(value) is not str or value.count("/") != 1:
        raise ValueError("repository must use bounded owner/name syntax")
    owner, name = value.split("/", 1)
    if not owner or not name or any(ch.isspace() for ch in value):
        raise ValueError("repository must use bounded owner/name syntax")
    return value


def _issue_number(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive built-in integer")
    return value


def _text(value: object, name: str) -> str:
    if type(value) is not str or not value.strip() or value.strip() != value:
        raise ValueError(f"{name} must be non-empty exact text")
    return value


def _optional_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _text(value, name)


def _finite(value: object, allowed: set[str], name: str) -> str:
    if type(value) is not str or value not in allowed:
        raise ValueError(f"{name} is unsupported")
    return value


def _bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be built-in bool")
    return value


def _optional_bool(value: object, name: str) -> bool:
    if value is None:
        return False
    return _bool(value, name)


def _optional_issue_number(value: object, name: str) -> int | None:
    if value is None:
        return None
    return _issue_number(value, name)


def _nonnegative_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative built-in integer")
    return value


__all__ = ["classify_issue_batch_completion"]
