"""Exact repository identity must agree across admission seams."""

import pytest

from scripts.agent_os_execution_interface.repository_identity import (
    is_repository_name, validate_repository_issue,
)
from scripts.agent_os_execution_interface.investigation_completion_admission import (
    evaluate_investigation_completion_admission,
)
from scripts.agent_os_execution_interface.operation_target_admission import (
    LifecycleOperation, TargetKind, evaluate_operation_target_admission,
)


@pytest.mark.parametrize("repository", [
    "", "owner", "/repo", "owner/", "owner/repo/extra",
    "owner/with space", "owner//repo", "bad@owner/repo", "owner\\repo",
])
def test_malformed_repository_fails_closed_across_admissions(repository):
    assert not is_repository_name(repository)
    with pytest.raises(ValueError):
        validate_repository_issue(repository, 1)
    with pytest.raises(ValueError):
        evaluate_investigation_completion_admission(
            repository=repository, issue_number=1,
            material_branch_states=("resolved-supported",),
            executable_next_action_available=False,
            subordinate_write_performed=False,
        )
    with pytest.raises(ValueError):
        evaluate_operation_target_admission(
            repository=repository, target_number=1,
            operation=LifecycleOperation.UPDATE_ISSUE,
            selected_target_kind=TargetKind.ISSUE,
            prior_effect_none_proven=True,
            current_target_reacquired=True,
            capable_alternative_available=True,
        )


@pytest.mark.parametrize("number", [True, 1.0, 0, -1, "1", None])
def test_non_exact_issue_number_is_refused(number):
    with pytest.raises(ValueError):
        validate_repository_issue("Blummer92/agent-os", number)


def test_valid_identity():
    assert is_repository_name("Blummer92/agent-os")
    validate_repository_issue("Blummer92/agent-os", 3333)
