"""Existing trusted re-entry -> existing exact-head repair continuation; offline."""
import pytest

from agent_os_execution_service.ckr6_model_gateway.admission import Ckr6Admitter
from agent_os_execution_service.ckr6_model_gateway.contract import StopBoundary, Trace
from agent_os_execution_service.ckr_guidance_delivery import selection_from_admitted_result
from agent_os_execution_service.mcp_facade import admit_agent_os_failed_repair

from ckr_v2_fixtures import CFG, env, issue_start, lesson
from test_failed_repair_validation_owners import CURRENT, FAILED, OLD, _failure, _head, _run


def _attempt():
    return issue_start().with_(
        operation="failed-repair",
        attempt_id="attempt-3280",
        failed_hypothesis="Fixture cleanup runs on both exits.",
        result_summary="Focused current-head validation failed during fixture teardown.",
    )


def _readback(clock, github, expected, request):
    admitter = Ckr6Admitter(
        github, CFG, clock, clock.sleep,
        verify_failed_attempt=lambda recorded: recorded == expected,
    )
    return admitter.admit(request, Trace(clock))


@pytest.mark.parametrize(
    "current_attempt, run_head, disposition",
    [
        ("attempt-3280", CURRENT, "continue-authorized-repair-mutation"),
        ("attempt-3290", CURRENT, "reenter-ckr6-for-exact-failed-attempt"),
        ("attempt-3280", OLD, "reacquire-current-head-validation-evidence"),
    ],
)
def test_authenticated_failed_repair_result_feeds_existing_continuation(current_attempt, run_head, disposition):
    request = _attempt()
    clock, github = env([lesson()])
    proof, result = _readback(clock, github, request, request)
    [selected] = selection_from_admitted_result(result, proof)
    assert selected.lesson_id == "LL-1"
    assert proof.attempt_id == request.attempt_id
    assert github.posts == 1

    report = admit_agent_os_failed_repair(
        activation_result=result,
        failed_repair_attempt_id=current_attempt,
        check_state="red",
        required_check_configuration_state="current",
        review_state="clear",
        branch_freshness="current",
        mergeability="mergeable",
        validation_head=_head(_run(head=run_head, status=FAILED)),
        validation_failure=_failure(pr_head_sha=run_head),
    )
    assert report["next_action"] == disposition
    permissible = disposition == "continue-authorized-repair-mutation"
    assert report["mutation_admissible"] is permissible
    continuation = report["agent_os_continuation"]
    assert continuation["action"] == (disposition if permissible else "")
    assert continuation["blocked"] is not permissible
    assert continuation["execution_authorized"] is False
    assert continuation["github_writes_authorized"] is False
    assert continuation["side_effects_performed"] is False
    assert github.posts == 1


def test_unverified_attempt_stops_before_ckr6_request_or_continuation():
    request = _attempt()
    clock, github = env([lesson()])
    with pytest.raises(StopBoundary, match="^failed-attempt-record-not-verified$"):
        _readback(clock, github, request, request.with_(attempt_id="different-attempt"))
    assert github.posts == 0
    assert github.producer_runs == []
