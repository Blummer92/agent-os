from scripts.agent_os_execution_interface.finite_batch_admission import evaluate_finite_batch_admission
from tests.agent_os_execution_interface.test_mission_completion_admission import admission


def test_code_commit_without_pr_cannot_finish_candidate_or_parent_batch():
    completion = admission(issue_number=2203, draft_pr_exists=False,
                           canonical_pr_readback_verified=False)
    assert completion.reason_codes == ("draft-pr-not-proven",)
    assert completion.completion_admissible is False
    assert completion.next_action == "continue-same-lineage-on-capable-implementation-route"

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
    completion = admission(issue_number=2203)
    assert completion.reason_codes == ("canonical-implementation-delivery-proven",)
    assert completion.completion_admissible is True

    batch = evaluate_finite_batch_admission(
        requested_count=10,
        delivered_count=1,
        reconciled_candidate_count=1,
        population_exhausted=False,
        shared_blocker=False,
    )
    assert batch.completion_admissible is False
    assert batch.next_action == "continue-candidate-cursor"
