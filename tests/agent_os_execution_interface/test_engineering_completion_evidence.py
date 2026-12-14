"""Exercise each criterion, assignment and head binding independently."""

import pytest

from scripts.agent_os_execution_interface import mission_completion_admission as gate
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
OLD_HEAD = "b" * 40
ISSUE_BODY = "## Acceptance criteria\n- [ ] producer\n- [ ] consumer\n"
BODY = issue_body_digest(ISSUE_BODY)
IDENTITIES = tuple(x.identity for x in parse_criteria_section(ISSUE_BODY))
DRAFT_BODY = "assignment_goal: draft-pr-delivery\n"
DELIVERED = "canonical-implementation-delivery-proven"
REACQUIRE = "reacquire-current-acceptance-evidence"


def satisfaction(*states, body=ISSUE_BODY):
    entries = parse_criteria_section(body) or parse_criteria_section(ISSUE_BODY)
    return {
        "repository": REPO, "issue_number": 4400, "issue_body_digest": issue_body_digest(body),
        "status": "complete" if all(s == "satisfied" for s in states) else "incomplete",
        "criteria": [
            {"index": i, "identity": entries[i - 1].identity, "disposition": state,
             "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
             "evidence": ["current-pr-criterion-verdict" if state == "satisfied" else "missing-reason"]}
            for i, state in enumerate(states, 1)
        ],
    }


def classify(**changes):
    values = {
        "repository": REPO, "issue_number": 4400, "branch_exists": True,
        "implementation_commit_count": 1, "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": "readback-digest:canonical-pr:4400",
        "capable_route_available": True, "subordinate_writes_only": False,
        "satisfaction": satisfaction("satisfied", "satisfied"), "current_issue_body_digest": BODY,
        "canonical_issue_body": ISSUE_BODY,
        "current_pr_head_sha": HEAD, "satisfaction_head_sha": HEAD,
        "validation_status": "passed", "validation_head_sha": HEAD,
        "independent_qa_status": "passed", "independent_qa_head_sha": HEAD,
    }
    return gate.evaluate_mission_completion_admission(**(values | changes))


def test_independent_delivery_and_engineering_controls():
    result = classify()
    assert result.completion_admissible is True
    assert result.reason_codes == (DELIVERED, "engineering-assignment-verified")
    assert result.next_action == "report-engineering-assignment-verified"
    assert result.unresolved_criteria == ()
    assert not any((result.github_writes_authorized, result.merge_authorized,
                    result.issue_closure_authorized, result.workflow_authorized,
                    result.production_authorized, result.external_system_write_authorized))

    result = classify(
        assignment_goal="draft-pr-delivery", canonical_issue_body=DRAFT_BODY,
        current_issue_body_digest=issue_body_digest(DRAFT_BODY), satisfaction=None,
        current_pr_head_sha=None, satisfaction_head_sha=None, validation_status="unknown",
        validation_head_sha=None, independent_qa_status="unknown", independent_qa_head_sha=None,
    )
    assert result.completion_admissible is True
    assert result.reason_codes == (DELIVERED,)
    assert result.next_action == "report-canonically-verified-draft-pr-delivery"


@pytest.mark.parametrize(("field", "value", "expected", "action"), [
    ("canonical_issue_body", None, ("canonical-assignment-unavailable",), REACQUIRE),
    ("assignment_goal", "draft-pr-delivery", ("assignment-goal-not-canonical",), REACQUIRE),
    ("independent_qa_required", False, ("assignment-qa-requirement-not-canonical",), REACQUIRE),
    ("satisfaction", None, ("assignment-criterion-evidence-missing",), REACQUIRE),
    ("satisfaction", {}, ("assignment-criterion-evidence-invalid",), REACQUIRE),
    ("satisfaction_head_sha", None, ("assignment-criterion-pr-lineage-not-current",), REACQUIRE),
    ("satisfaction_head_sha", OLD_HEAD, ("assignment-criterion-pr-lineage-not-current",), REACQUIRE),
    ("current_pr_head_sha", None, ("current-pr-head-not-proven", "assignment-criterion-pr-lineage-not-current",
                                  "required-validation-head-not-current", "independent-qa-head-not-current"), REACQUIRE),
    ("current_issue_body_digest", "c" * 64, ("canonical-assignment-revision-mismatch",
                                            "assignment-criterion-issue-revision-stale"), REACQUIRE),
    ("current_issue_body_digest", None, ("canonical-assignment-revision-mismatch",
                                        "assignment-criterion-issue-revision-stale",
                                        "current-issue-revision-not-proven"), REACQUIRE),
    ("validation_status", "failed", ("required-validation-not-passed",), "repair-or-rerun-required-validation"),
    ("validation_head_sha", OLD_HEAD, ("required-validation-head-not-current",), "repair-or-rerun-required-validation"),
    ("independent_qa_status", "failed", ("independent-qa-not-passed",), "repair-or-reconcile-independent-qa"),
    ("independent_qa_head_sha", OLD_HEAD, ("independent-qa-head-not-current",), "repair-or-reconcile-independent-qa"),
])
def test_each_engineering_field_has_exact_failure(field, value, expected, action):
    result = classify(**{field: value})
    assert result.completion_admissible is False
    assert result.reason_codes == expected
    assert result.next_action == action


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("repository", "other/agent-os", "assignment-criterion-issue-mismatch"),
    ("issue_number", 4401, "assignment-criterion-issue-mismatch"),
    ("issue_body_digest", "d" * 64, "assignment-criterion-issue-revision-stale"),
])
def test_snapshot_identity_is_independent_of_current_head(field, value, reason):
    result = classify(satisfaction=satisfaction("satisfied", "satisfied") | {field: value})
    assert result.completion_admissible is False
    assert result.reason_codes == (reason,)


@pytest.mark.parametrize(("change", "expected", "unresolved"), [
    ("omission", ("assignment-criterion-population-mismatch", "assignment-criteria-incomplete"), "missing"),
    ("identity", ("assignment-criterion-identity-mismatch", "assignment-criteria-incomplete"), "missing"),
    ("disposition", ("assignment-criteria-incomplete",), "missing"),
    ("index-zero", ("assignment-criterion-evidence-invalid",), None),
    ("index-negative", ("assignment-criterion-evidence-invalid",), None),
])
def test_snapshot_must_cover_original_population(change, expected, unresolved):
    snapshot = satisfaction("satisfied", "missing" if change == "disposition" else "satisfied")
    if change == "omission":
        snapshot["criteria"].pop()
    elif change == "identity":
        snapshot["criteria"][1]["identity"] = IDENTITIES[0]
    elif change.startswith("index-"):
        snapshot["criteria"][1]["index"] = 0 if change == "index-zero" else -1
    result = classify(satisfaction=snapshot)
    assert result.completion_admissible is False
    assert result.reason_codes == expected
    assert result.unresolved_criteria == ((f"2:{IDENTITIES[1]}:{unresolved}",) if unresolved else ())


@pytest.mark.parametrize(("body", "reason"), [
    (DRAFT_BODY + ISSUE_BODY, "assignment-goal-not-canonical"),
    ("## Scope\nNo criteria\n", "canonical-assignment-criteria-unavailable"),
    (ISSUE_BODY.replace("- [ ] consumer", "Malformed criterion"), "canonical-assignment-criteria-unparsable"),
    ("independent_qa: required\nindependent_qa: required\n" + ISSUE_BODY,
     "assignment-qa-requirement-not-canonical"),
    ("independent_qa: unknown\n" + ISSUE_BODY, "assignment-qa-requirement-not-canonical"),
    ("assignment_goal: engineering-verified\nassignment_goal: engineering-verified\n" + ISSUE_BODY,
     "assignment-goal-not-canonical"),
    ("assignment_goal: engineering\n" + ISSUE_BODY, "assignment-goal-not-canonical"),
])
def test_canonical_assignment_controls(body, reason):
    result = classify(canonical_issue_body=body, current_issue_body_digest=issue_body_digest(body),
                      satisfaction=satisfaction("satisfied", "satisfied", body=body))
    assert result.completion_admissible is False
    assert result.reason_codes == (reason,)


def test_explicit_optional_qa_positive_control():
    body = "independent_qa: not-required\n" + ISSUE_BODY
    result = classify(canonical_issue_body=body, current_issue_body_digest=issue_body_digest(body),
                      satisfaction=satisfaction("satisfied", "satisfied", body=body),
                      independent_qa_required=False, independent_qa_status="unknown", independent_qa_head_sha=None)
    assert result.completion_admissible is True
    assert result.reason_codes == (DELIVERED, "engineering-assignment-verified")


@pytest.mark.parametrize("field", ["issue_body_digest", "parse_criteria_section"])
def test_malformed_canonical_body_fails_closed(monkeypatch, field):
    def invalid_body(_body):
        raise ValueError("invalid body")
    monkeypatch.setattr(gate, field, invalid_body)
    result = classify()
    assert result.completion_admissible is False
    assert result.reason_codes == ("canonical-assignment-malformed",)


def test_invalid_utf8_body_fails_closed_without_exception():
    result = classify(canonical_issue_body=ISSUE_BODY + "\ud800")
    assert result.completion_admissible is False
    assert result.reason_codes == ("canonical-assignment-malformed",)



@pytest.mark.parametrize("goal", ["staging", 1])
def test_unsupported_assignment_goal_cannot_be_interpreted_as_engineering(goal):
    assert classify().reason_codes == (DELIVERED, "engineering-assignment-verified")
    with pytest.raises(ValueError, match="assignment_goal must be draft-pr-delivery or engineering-verified"):
        classify(assignment_goal=goal)


def test_stale_issue_revision_still_reports_noncanonical_assignment():
    actual = "assignment_goal: draft-pr-delivery\n" + ISSUE_BODY
    evidence = satisfaction("satisfied", "satisfied", body=actual)
    result = classify(canonical_issue_body=actual, satisfaction=evidence)
    assert result.completion_admissible is False
    assert result.reason_codes == (
        "canonical-assignment-revision-mismatch",
        "assignment-goal-not-canonical",
        "assignment-criterion-issue-revision-stale",
    )
