"""Exercise one canonical engineering admission input at a time."""

import pytest

from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission as admit,
)
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from tests.completion_fixtures import (
    CRITERIA, DRAFT, DRAFT_ACTION, DRAFT_BODY, DRAFT_REASONS,
    ENGINEERING, ENGINEERING_ACTION, ENGINEERING_BODY, ENGINEERING_REASONS, OTHER_HEAD,
    assert_admission, green_admission, satisfaction_for,
)

ACCEPTANCE = "reacquire-current-acceptance-evidence"
VALIDATE = "repair-or-rerun-required-validation"
QA = "repair-or-reconcile-independent-qa"


def _names(proof, disposition):
    return tuple(
        f"{entry['index']}:{entry['identity']}:{disposition}"
        for entry in proof["satisfaction"]["criteria"]
    )


def _canonical_revision(body, *, snapshot=None):
    proof = green_admission()
    proof["canonical_issue_body"] = body
    proof["current_issue_body_digest"] = issue_body_digest(body)
    proof["satisfaction"] = snapshot or proof["satisfaction"]
    proof["satisfaction"]["issue_body_digest"] = proof["current_issue_body_digest"]
    return proof


def test_all_criteria_current_validation_and_qa_finish_engineering_goal():
    assert_admission(
        admit(**green_admission()), complete=True,
        action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS,
    )


@pytest.mark.parametrize(
    ("body", "goal"),
    [(ENGINEERING_BODY, DRAFT), (DRAFT_BODY + "\n" + CRITERIA, ENGINEERING)],
)
def test_assignment_goal_must_match_canonical_body(body, goal):
    input_ = _canonical_revision(body)
    canonical_goal = ENGINEERING if goal == DRAFT else DRAFT
    control = input_ | {"assignment_goal": canonical_goal}
    action, reasons = (ENGINEERING_ACTION, ENGINEERING_REASONS) if canonical_goal == ENGINEERING else (
        DRAFT_ACTION, DRAFT_REASONS
    )
    assert_admission(admit(**control), complete=True, action=action, reasons=reasons)
    assert_admission(
        admit(**(input_ | {"assignment_goal": goal})), action=ACCEPTANCE,
        reasons=("assignment-goal-not-canonical",),
    )


@pytest.mark.parametrize("declaration", ["", "independent_qa: not-required\n" * 2, "independent_qa: optional\n"])
def test_optional_qa_requires_one_exact_canonical_declaration(declaration):
    data = _canonical_revision(declaration + ENGINEERING_BODY)
    assert_admission(admit(**data), complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS)
    assert_admission(
        admit(**(data | {"independent_qa_required": False})), action=ACCEPTANCE,
        reasons=("assignment-qa-requirement-not-canonical",),
    )


def test_one_optional_qa_declaration_allows_omitted_qa_evidence():
    data = green_admission(qa_required=False)
    assert_admission(admit(**data), complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS)
    data.update(independent_qa_status="passed", independent_qa_head_sha=data["current_pr_head_sha"])
    assert_admission(
        admit(**(data | {"independent_qa_required": True})), action=ACCEPTANCE,
        reasons=("assignment-qa-requirement-not-canonical",),
    )


@pytest.mark.parametrize(
    ("field", "value", "reason", "action"),
    [
        ("current_issue_body_digest", "c" * 64, "canonical-assignment-revision-mismatch", ACCEPTANCE),
        ("current_issue_body_digest", None, "current-issue-revision-not-proven", ACCEPTANCE),
        ("current_issue_body_digest", "G" * 64, "current-issue-revision-not-proven", ACCEPTANCE),
        ("current_pr_head_sha", None, "current-pr-head-not-proven", ACCEPTANCE),
        ("current_pr_head_sha", "A" * 40, "current-pr-head-not-proven", ACCEPTANCE),
        ("satisfaction_head_sha", None, "assignment-criterion-pr-lineage-not-current", ACCEPTANCE),
        ("satisfaction_head_sha", OTHER_HEAD, "assignment-criterion-pr-lineage-not-current", ACCEPTANCE),
        ("validation_status", "failed", "required-validation-not-passed", VALIDATE),
        ("validation_status", "unknown", "required-validation-not-passed", VALIDATE),
        ("validation_head_sha", OTHER_HEAD, "required-validation-head-not-current", VALIDATE),
        ("validation_head_sha", None, "required-validation-head-not-current", VALIDATE),
        ("independent_qa_status", "failed", "independent-qa-not-passed", QA),
        ("independent_qa_status", "unknown", "independent-qa-not-passed", QA),
        ("independent_qa_head_sha", OTHER_HEAD, "independent-qa-head-not-current", QA),
        ("independent_qa_head_sha", None, "independent-qa-head-not-current", QA),
    ],
)
def test_engineering_revision_validation_and_qa_are_independently_required(field, value, reason, action):
    assert_admission(
        admit(**green_admission(**{field: value})), action=action, reasons=(reason,),
    )


@pytest.mark.parametrize(
    ("body", "reason"),
    [(None, "canonical-assignment-unavailable"),
     (ENGINEERING_BODY + "\ud800", "canonical-assignment-body-invalid")],
)
def test_missing_or_malformed_canonical_body_keeps_criteria_unverified(body, reason):
    data = green_admission()
    assert_admission(
        admit(**(data | {"canonical_issue_body": body})), action=ACCEPTANCE, reasons=(reason,),
        unresolved=_names(data, "unverified") + ("canonical-criteria-unavailable",),
    )


def test_criterion_parser_rejection_is_a_closed_admission(monkeypatch):
    from scripts.agent_os_execution_interface import mission_completion_admission

    def reject_body(_):
        raise ValueError("malformed canonical criteria")

    monkeypatch.setattr(mission_completion_admission, "parse_criteria_section", reject_body)
    data = green_admission()
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("canonical-assignment-body-invalid",),
        unresolved=_names(data, "unverified") + ("canonical-criteria-unavailable",),
    )


@pytest.mark.parametrize("section", ["", "## Acceptance Criteria\n", CRITERIA * 2])
def test_unavailable_criteria_release_no_satisfaction_claim(section):
    data = _canonical_revision(f"assignment_goal: {ENGINEERING}\n\n{section}")
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("canonical-assignment-criteria-unavailable",),
        unresolved=_names(data, "unverified") + ("canonical-criteria-unavailable",),
    )


def test_oversized_criteria_fail_closed_and_keep_pending_population_bounded():
    body = "## Acceptance Criteria\n" + "- [ ] Criterion.\n" * 129
    data = _canonical_revision(body, snapshot=satisfaction_for(body))
    assert_admission(
        admit(**data), action=ACCEPTANCE,
        reasons=("canonical-assignment-criteria-unavailable",),
        unresolved=_names(data, "unverified")[:128] + ("canonical-criteria-unavailable",),
    )


def test_unparsable_criterion_is_explicit_even_if_snapshot_says_complete():
    body = ENGINEERING_BODY.replace("- [ ] Exercise the consumer.", "2. Exercise the consumer.")
    data = _canonical_revision(body, snapshot=satisfaction_for(body))
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("canonical-assignment-criteria-unparsable",),
        unresolved=_names(data, "manual-review")[1:],
    )


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("repository", "Other/agent-os", "assignment-criterion-issue-mismatch"),
        ("issue_number", 2, "assignment-criterion-issue-mismatch"),
        ("issue_body_digest", "d" * 64, "assignment-criterion-issue-revision-stale"),
        ("status", "incomplete", "assignment-criterion-evidence-invalid"),
        ("status", True, "assignment-criterion-evidence-invalid"),
    ],
)
def test_rejected_snapshot_keeps_canonical_criteria_named(field, value, reason):
    data = green_admission()
    data["satisfaction"][field] = value
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=(reason,), unresolved=_names(data, "unverified"),
    )


def test_missing_satisfaction_lists_each_unresolved_canonical_criterion():
    data = green_admission()
    assert_admission(
        admit(**(data | {"satisfaction": None})), action=ACCEPTANCE,
        reasons=("assignment-criterion-evidence-missing",),
        unresolved=_names(data, "unverified"),
    )


@pytest.mark.parametrize("invalid_index", [0, -1])
def test_snapshot_criterion_must_have_positive_index(invalid_index):
    data = green_admission()
    pending = _names(data, "unverified")
    data["satisfaction"]["criteria"][0]["index"] = invalid_index
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("assignment-criterion-evidence-invalid",),
        unresolved=pending,
    )


def test_missing_canonical_criterion_cannot_be_hidden_by_green_subset():
    data = green_admission()
    missing = _names(data, "missing")[1:]
    data["satisfaction"]["criteria"].pop()
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("assignment-criterion-population-mismatch",),
        unresolved=missing,
    )


def test_same_count_with_wrong_criterion_identity_is_rejected():
    data = green_admission()
    missing = _names(data, "missing")[1:]
    data["satisfaction"]["criteria"][1]["identity"] = "AC-2-abcdef012345"
    assert_admission(
        admit(**data), action=ACCEPTANCE, reasons=("assignment-criterion-identity-mismatch",),
        unresolved=missing,
    )


def test_incomplete_snapshot_names_unsatisfied_criterion_and_routes_reconciliation():
    data = green_admission()
    data["satisfaction"]["status"] = "incomplete"
    data["satisfaction"]["criteria"][1]["disposition"] = "missing"
    assert_admission(
        admit(**data), action="reconcile-unresolved-assignment-criteria",
        reasons=("assignment-criteria-incomplete",), unresolved=_names(data, "missing")[1:],
    )


def test_explicit_draft_admits_without_satisfaction_validation_or_qa():
    draft = green_admission(goal=DRAFT)
    assert_admission(admit(**draft), complete=True, action=DRAFT_ACTION, reasons=DRAFT_REASONS)
    engineering = green_admission()
    for field in ("satisfaction", "validation_status", "independent_qa_status"):
        engineering.pop(field)
    assert_admission(
        admit(**engineering), action=ACCEPTANCE,
        reasons=("assignment-criterion-evidence-missing", "required-validation-not-passed", "independent-qa-not-passed"),
        unresolved=_names(green_admission(), "unverified"),
    )


def test_snapshot_extra_criterion_reports_a_foreign_population_member():
    proof = green_admission()
    extra = proof["satisfaction"]["criteria"][-1] | {"index": 3, "identity": "AC-3-abcdef012345"}
    proof["satisfaction"]["criteria"].append(extra)
    assert_admission(
        admit(**proof), action=ACCEPTANCE,
        reasons=("assignment-criterion-population-mismatch", "assignment-criterion-identity-mismatch"),
        unresolved=("3:AC-3-abcdef012345:not-in-canonical-assignment",),
    )


def test_draft_with_malformed_criteria_names_the_unparsed_entry():
    proof = green_admission(goal=DRAFT)
    body = DRAFT_BODY + "\n## Acceptance Criteria\n1. Unparsed requirement\n"
    identity = satisfaction_for(body)["criteria"][0]["identity"]
    proof.update(canonical_issue_body=body, current_issue_body_digest=issue_body_digest(body))
    assert_admission(
        admit(**proof), action=ACCEPTANCE, reasons=("canonical-assignment-criteria-unparsable",),
        unresolved=(f"1:{identity}:manual-review",),
    )


def test_canonical_crlf_declaration_retains_draft_goal():
    body = DRAFT_BODY.replace("\n", "\r\n")
    proof = green_admission(goal=DRAFT, canonical_issue_body=body, current_issue_body_digest=issue_body_digest(body))
    assert_admission(admit(**proof), complete=True, action=DRAFT_ACTION, reasons=DRAFT_REASONS)


@pytest.mark.parametrize("field", ["identity", "disposition", "reason_code"])
def test_malformed_criterion_record_names_entire_canonical_population(field):
    proof = green_admission()
    unresolved = _names(proof, "unverified")
    proof["satisfaction"]["criteria"][0][field] = True
    assert_admission(
        admit(**proof), action=ACCEPTANCE, reasons=("assignment-criterion-evidence-invalid",),
        unresolved=unresolved,
    )


def test_snapshot_record_requires_frozen_validated_criteria():
    from dataclasses import replace

    from scripts.agent_os_issue_acceptance.satisfaction_snapshot import validate_satisfaction_snapshot

    record = validate_satisfaction_snapshot(green_admission()["satisfaction"])
    with pytest.raises(TypeError, match="satisfaction criteria must be a tuple of criterion snapshots"):
        replace(record, criteria=list(record.criteria))
    with pytest.raises(TypeError, match="satisfaction criteria must be a tuple of criterion snapshots"):
        replace(record, criteria=({"index": 1},))
