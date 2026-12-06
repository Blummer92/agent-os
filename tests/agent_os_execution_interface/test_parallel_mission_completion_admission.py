"""Parallel admission retains independent lane facts and derived actions."""

from dataclasses import replace

import pytest

from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission as admit,
    evaluate_parallel_mission_completion_admission as parallel,
)
from tests.completion_fixtures import (
    CONTINUE_ACTION, DELEGATED, ENGINEERING_ACTION, ENGINEERING_REASONS, ISSUE, LIVE_ACTION,
    OBSERVED, green_admission, live_observation, successor_evidence,
)


def _assert_parallel(result, *, terminal_count, reasons, actions, lane_reasons, complete):
    assert result.lane_count == len(lane_reasons)
    assert result.terminal_lane_count == terminal_count
    assert result.completion_admissible is complete
    assert result.reason_codes == reasons
    assert result.next_actions == actions
    assert result.lane_reason_codes == lane_reasons
    assert (result.github_writes_authorized, result.merge_authorized, result.issue_closure_authorized) == (
        False, False, False,
    )


def test_parallel_actionable_lane_blocks_even_with_terminal_next_action():
    done = admit(**(green_admission() | live_observation()))
    remaining = admit(**green_admission(ISSUE + 1, branch_exists=False))
    remaining = replace(remaining, next_action=ENGINEERING_ACTION)
    _assert_parallel(
        parallel((done, remaining)), complete=False, terminal_count=1,
        reasons=(f"lane-{ISSUE + 1}-nonterminal", "parallel-mission-has-actionable-lanes"),
        actions=(CONTINUE_ACTION,),
        lane_reasons=((ISSUE, (OBSERVED, *ENGINEERING_REASONS)),
                      (ISSUE + 1, ("implementation-branch-not-proven",))),
    )


def test_terminal_blocker_does_not_finish_actionable_sibling():
    blocker = admit(**green_admission(branch_exists=False, capable_route_available=False))
    sibling = admit(**green_admission(ISSUE + 1, validation_status="failed"))
    _assert_parallel(
        parallel((blocker, sibling)), complete=False, terminal_count=1,
        reasons=(f"lane-{ISSUE}-terminal-capability-blocker", f"lane-{ISSUE + 1}-nonterminal",
                 "parallel-mission-has-actionable-lanes"),
        actions=("repair-or-rerun-required-validation",),
        lane_reasons=((ISSUE, ("implementation-branch-not-proven",)),
                      (ISSUE + 1, ("required-validation-not-passed",))),
    )


def test_all_terminal_lanes_admit_even_with_nonterminal_next_action():
    delivered = admit(**(green_admission() | successor_evidence()))
    delivered = replace(delivered, next_action=LIVE_ACTION)
    blocked = admit(**green_admission(ISSUE + 1, branch_exists=False, capable_route_available=False))
    _assert_parallel(
        parallel((delivered, blocked)), complete=True, terminal_count=2,
        reasons=(f"lane-{ISSUE + 1}-terminal-capability-blocker", "all-parallel-lanes-terminal"),
        actions=(),
        lane_reasons=((ISSUE, (DELEGATED, *ENGINEERING_REASONS)),
                      (ISSUE + 1, ("implementation-branch-not-proven",))),
    )


def test_duplicate_parallel_issue_numbers_rejected():
    lane = admit(**green_admission())
    with pytest.raises(ValueError, match="parallel lane issue numbers must be unique"):
        parallel((lane, lane))


def test_mixed_parallel_repositories_rejected():
    lane = admit(**green_admission())
    foreign = admit(**green_admission(ISSUE + 1, repository="Other/agent-os"))
    with pytest.raises(ValueError, match="parallel lanes must belong to one repository"):
        parallel((lane, foreign))


def test_parallel_rejects_empty_or_untyped_lanes():
    with pytest.raises(ValueError, match="non-empty tuple"):
        parallel(())
    with pytest.raises(TypeError, match="exact MissionCompletionAdmission"):
        parallel((object(),))


def test_parallel_requires_tuple_even_with_valid_lane():
    lane = admit(**green_admission())
    with pytest.raises(ValueError, match="lanes must be a non-empty tuple"):
        parallel([lane])
