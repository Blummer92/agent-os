from scripts.agent_os_execution_interface.finite_batch_admission import evaluate_finite_batch_admission
from scripts.agent_os_execution_interface.mission_completion_admission import evaluate_mission_completion_admission
from tests.completion_fixtures import (
    CONTINUE_ACTION, ENGINEERING_ACTION, ENGINEERING_REASONS, assert_admission, green_admission,
)


def test_code_commit_without_pr_cannot_finish_candidate_or_parent_batch():
    completion = evaluate_mission_completion_admission(**green_admission(2203, draft_pr_exists=False))
    assert_admission(completion, action=CONTINUE_ACTION, reasons=("draft-pr-not-proven",))

    batch = evaluate_finite_batch_admission(
        requested_count=10,
        delivered_count=0,
        reconciled_candidate_count=1,
        population_exhausted=False,
        shared_blocker=False,
    )
    assert batch.completion_admissible is False
    assert batch.next_action == "continue-candidate-cursor"


def test_verified_pr_does_not_finish_ten_item_batch_early():
    completion = evaluate_mission_completion_admission(**green_admission(2203))
    assert_admission(completion, complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS)

    batch = evaluate_finite_batch_admission(
        requested_count=10,
        delivered_count=1,
        reconciled_candidate_count=1,
        population_exhausted=False,
        shared_blocker=False,
    )
    assert batch.completion_admissible is False
    assert batch.next_action == "continue-candidate-cursor"
