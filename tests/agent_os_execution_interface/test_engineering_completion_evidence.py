"""Engineering completion must not be confused with draft delivery."""
from scripts.agent_os_execution_interface.mission_completion_admission import evaluate_mission_completion_admission

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
BODY = "b" * 64

def satisfaction(*states):
    return {
        "repository": REPO, "issue_number": 4400, "issue_body_digest": BODY,
        "status": "complete" if states and all(s == "satisfied" for s in states) else "incomplete",
        "criteria": [
            {"index": i, "identity": f"criterion-{i}", "disposition": state,
             "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
             "evidence": ["current-pr-criterion-verdict" if state == "satisfied" else "missing-reason"]}
            for i, state in enumerate(states, 1)
        ]
    }

def classify(**changes):
    values = {
        "repository": REPO, "issue_number": 4400, "branch_exists": True,
        "implementation_commit_count": 1, "draft_pr_exists": True,
        "canonical_pr_readback_verified": True, "canonical_pr_readback_binding": "readback:4400",
        "capable_route_available": True, "subordinate_writes_only": False,
        "satisfaction": satisfaction("satisfied", "missing"), "current_issue_body_digest": BODY,
        "current_pr_head_sha": HEAD, "satisfaction_head_sha": HEAD,
        "validation_status": "passed", "validation_head_sha": HEAD,
        "independent_qa_status": "passed", "independent_qa_head_sha": HEAD,
    }
    values.update(changes)
    return evaluate_mission_completion_admission(**values)

def test_identical_pr_and_evidence_only_assignment_goal_changes_terminal():
    draft = classify(assignment_goal="draft-pr-delivery")
    full = classify(assignment_goal="engineering-verified")
    assert draft.completion_admissible is True
    assert full.completion_admissible is False
    assert full.unresolved_criteria == ("2:criterion-2:missing",)
    assert full.next_action == "reconcile-unresolved-assignment-criteria"

def test_default_engineering_goal_fails_closed_without_satisfaction():
    result = classify(satisfaction=None)
    assert not result.completion_admissible
    assert "assignment-criterion-evidence-missing" in result.reason_codes

def test_all_criteria_current_validation_and_qa_finish_engineering_goal():
    result = classify(satisfaction=satisfaction("satisfied", "satisfied"))
    assert result.completion_admissible is True
    assert result.next_action == "report-engineering-assignment-verified"

def test_stale_issue_revision_or_pr_lineage_refuses_completion():
    for kwargs, code in (
        ({"current_issue_body_digest": "c" * 64}, "assignment-criterion-issue-revision-stale"),
        ({"satisfaction_head_sha": "c" * 40}, "assignment-criterion-pr-lineage-not-current"),
        ({"validation_head_sha": "c" * 40}, "required-validation-head-not-current"),
        ({"independent_qa_head_sha": "c" * 40}, "independent-qa-head-not-current"),
    ):
        result = classify(satisfaction=satisfaction("satisfied", "satisfied"), **kwargs)
        assert result.completion_admissible is False
        assert code in result.reason_codes

def test_failed_tests_or_required_qa_cannot_complete():
    complete = satisfaction("satisfied", "satisfied")
    failed_tests = classify(satisfaction=complete, validation_status="failed")
    failed_qa = classify(satisfaction=complete, independent_qa_status="failed")
    assert failed_tests.next_action == "repair-or-rerun-required-validation"
    assert failed_qa.next_action == "repair-or-reconcile-independent-qa"
    assert not failed_tests.completion_admissible
    assert not failed_qa.completion_admissible

def test_no_grants_of_authority_on_engineering_completion():
    done = classify(satisfaction=satisfaction("satisfied", "satisfied"))
    assert done.completion_admissible
    assert not done.github_writes_authorized
    assert not done.merge_authorized
    assert not done.issue_closure_authorized
