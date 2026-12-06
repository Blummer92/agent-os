from __future__ import annotations

import pytest

from agent_os_execution_service.issue_batch_completion import classify_issue_batch_completion

from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPOSITORY = "Blummer92/agent-os"
DRAFT_BODY = "assignment_goal: draft-pr-delivery\n"


def pr_lane(issue: int, pr: int) -> dict[str, object]:
    return {
        "issue_number": issue,
        "current_state": "open-ready",
        "repository_gap": "yes",
        "implementation_authorized": True,
        "pr_required": "yes",
        "assignment_goal": "draft-pr-delivery",
        "current_issue_body_digest": issue_body_digest(DRAFT_BODY),
        "pr_number": pr,
        "remaining_owner": "GitHub Service Agent",
        "branch_exists": True,
        "implementation_commit_count": 1,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{issue}",
        "capable_route_available": True,
        "subordinate_writes_only": False,
    }


def no_pr_lane(issue: int, reason: str = "external-only") -> dict[str, object]:
    return {
        "issue_number": issue,
        "current_state": "open-external-boundary",
        "repository_gap": "no",
        "implementation_authorized": False,
        "pr_required": "no",
        "pr_number": None,
        "no_pr_reason": reason,
        "canonical_no_pr_evidence_verified": True,
        "remaining_owner": "ChatGPT Orchestrator",
    }


def _classify(*, repository, issue_number, lane_evidence):
    return classify_issue_batch_completion(
        repository=repository,
        issue_number=issue_number,
        lane_evidence=lane_evidence,
        canonical_issue_bodies={
            lane["issue_number"]: DRAFT_BODY for lane in lane_evidence
            if lane["pr_required"] == "yes"
        },
    )


def test_2600_1386_recurrence_requires_pr_or_explicit_external_only_proof() -> None:
    result = _classify(
        repository=REPOSITORY,
        issue_number=1241,
        lane_evidence=[pr_lane(2600, 2606), no_pr_lane(1386)],
    )
    assert result["terminal"] is True
    assert result["unfinished_issue_numbers"] == []
    assert result["lanes"][0]["pr_number"] == 2606
    assert result["lanes"][0]["terminal"] is True
    assert result["lanes"][0]["reason_codes"] == ["canonical-implementation-delivery-proven"]
    assert result["lanes"][1]["no_pr_reason"] == "external-only"
    assert result["lanes"][1]["terminal"] is True
    assert result["lanes"][1]["reason_codes"] == ["no-pr-terminal:external-only"]
    assert result["reason_codes"] == ["all-selected-lanes-terminal"]
    assert result["agent_os_continuation"]["terminal"] is True
    assert result["github_writes_authorized"] is False
    assert result["merge_authorized"] is False


def test_repository_ready_lane_without_canonical_pr_readback_keeps_batch_unfinished() -> None:
    lane = pr_lane(2600, 2606)
    lane["canonical_pr_readback_verified"] = False
    result = _classify(
        repository=REPOSITORY,
        issue_number=1241,
        lane_evidence=[lane, no_pr_lane(1386)],
    )
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [2600]
    assert result["lanes"][0]["reason_codes"] == ["canonical-pr-readback-not-proven"]
    assert result["agent_os_continuation"]["action"] == "continue-incomplete-issue-lanes"


def test_2981_pr_required_lane_cannot_terminalize_without_draft_pr() -> None:
    lane = pr_lane(2981, 2998)
    lane["draft_pr_exists"] = False
    result = _classify(
        repository=REPOSITORY,
        issue_number=2981,
        lane_evidence=[lane],
    )
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [2981]
    assert result["lanes"][0]["reason_codes"] == [
        "draft-pr-not-proven", "required-implementation-pr-not-proven",
    ]


def test_external_lane_without_canonical_no_pr_evidence_is_not_terminal() -> None:
    lane = no_pr_lane(1386)
    lane["canonical_no_pr_evidence_verified"] = False
    result = _classify(
        repository=REPOSITORY,
        issue_number=1241,
        lane_evidence=[pr_lane(2600, 2606), lane],
    )
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [1386]
    assert result["lanes"][1]["reason_codes"] == ["canonical-no-pr-evidence-not-proven"]


def test_authorized_repository_gap_cannot_be_hidden_as_no_pr_terminal() -> None:
    lane = no_pr_lane(2607, "authorization-blocked")
    lane["repository_gap"] = "yes"
    lane["implementation_authorized"] = True
    result = _classify(
        repository=REPOSITORY,
        issue_number=2607,
        lane_evidence=[lane],
    )
    assert result["terminal"] is False
    assert result["lanes"][0]["reason_codes"] == [
        "authorized-repository-gap-cannot-use-no-pr-terminal"
    ]


@pytest.mark.parametrize("field", ["repository_gap", "pr_required"])
def test_unknown_lane_classification_cannot_complete_batch(field) -> None:
    lane = no_pr_lane(1386)
    lane[field] = "unknown"
    result = _classify(
        repository=REPOSITORY,
        issue_number=1241,
        lane_evidence=[lane],
    )
    assert result["terminal"] is False
    assert result["lanes"][0]["reason_codes"] == ["lane-terminal-classification-unknown"]


def test_duplicate_lane_numbers_are_rejected() -> None:
    with pytest.raises(ValueError, match=r"^lane issue numbers must be unique$"):
        _classify(
            repository=REPOSITORY,
            issue_number=1241,
            lane_evidence=[pr_lane(2600, 2606), no_pr_lane(2600)],
        )


def test_2647_known_60_item_population_remains_nonterminal_across_tool_batches() -> None:
    lanes = [
        no_pr_lane(number, "current-main-satisfies")
        for number in range(1, 26)
    ]
    lanes.extend(
        {
            **no_pr_lane(number, "current-main-satisfies"),
            "repository_gap": "unknown",
            "pr_required": "unknown",
        }
        for number in range(26, 61)
    )
    partial = _classify(
        repository=REPOSITORY,
        issue_number=2647,
        lane_evidence=lanes,
    )
    assert partial["terminal"] is False
    assert partial["unfinished_issue_numbers"] == list(range(26, 61))
    assert partial["agent_os_continuation"]["action"] == "continue-incomplete-issue-lanes"
