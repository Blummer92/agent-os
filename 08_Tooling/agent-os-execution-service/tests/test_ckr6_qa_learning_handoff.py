"""The QA learning handoff refuses missing trusted dependencies."""
from agent_os_execution_service.ckr6_production.qa_learning_handoff import stage_verified_qa_learning


def test_unconfigured_host_cannot_stage():
    assert stage_verified_qa_learning(
        pr_number=4575, head_sha="a" * 40,
        read_assignment_for_pr=lambda pr, head: "task",
        read_metadata=lambda task: None,
        qa_reader=None, host=None,
    ) == "learning-host-unavailable"
