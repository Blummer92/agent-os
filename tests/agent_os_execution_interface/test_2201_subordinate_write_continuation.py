from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission,
)
from tests.completion_fixtures import CONTINUE_ACTION, assert_admission, green_admission


def test_subordinate_write_with_remaining_pr_delivery_cannot_complete_parent():
    result = evaluate_mission_completion_admission(**green_admission(2201, subordinate_writes_only=True))
    assert_admission(result, action=CONTINUE_ACTION, reasons=("subordinate-write-is-not-parent-completion",))
