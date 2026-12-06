"""One-field inputs and exact success projections for mission admission."""

import pytest

from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission as admit,
)
from tests.completion_fixtures import (
    BLOCKED_ACTION, CONTINUE_ACTION, DELEGATED, ENGINEERING_ACTION, ENGINEERING_REASONS, ISSUE,
    LIVE_ACTION, OBSERVED, assert_admission, green_admission, live_failure_cases, live_observation, observation_binding,
    successor_evidence, successor_failure_cases,
)


@pytest.mark.parametrize(
    ("changes", "reasons"),
    [
        ({"branch_exists": False}, ("implementation-branch-not-proven",)),
        ({"implementation_commit_count": 0}, ("implementation-not-started",)),
        ({"draft_pr_exists": False}, ("draft-pr-not-proven",)),
        ({"canonical_pr_readback_verified": False}, ("canonical-pr-readback-not-proven",)),
        ({"subordinate_writes_only": True}, ("subordinate-write-is-not-parent-completion",)),
        ({"implementation_pr_required": True, "draft_pr_exists": False},
         ("draft-pr-not-proven", "required-implementation-pr-not-proven")),
    ],
)
def test_each_delivery_input_is_independently_required(changes, reasons):
    assert_admission(admit(**green_admission(**changes)), action=CONTINUE_ACTION, reasons=reasons)


def test_required_implementation_pr_proof_admits():
    assert_admission(
        admit(**green_admission(implementation_pr_required=True)), complete=True,
        action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS,
    )


def test_no_capable_route_projects_exact_blocker():
    result = admit(**green_admission(branch_exists=False, capable_route_available=False))
    assert_admission(result, action=BLOCKED_ACTION, reasons=("implementation-branch-not-proven",))


@pytest.mark.parametrize("repository", ["owner", "owner/repo/more", "/repo", "owner/", "own er/repo", "owner/\trepo"])
def test_repository_requires_bounded_owner_and_name(repository):
    evidence = green_admission() | {"repository": repository}
    with pytest.raises(ValueError, match="bounded owner/name syntax"):
        admit(**evidence)


def test_repository_only_lane_needs_no_live_observation():
    unchanged = green_admission()
    assert_admission(admit(**unchanged), complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS)
    evidence = unchanged | live_observation() | {"live_consumer_reachability_proven": False}
    assert_admission(
        admit(**(evidence | {"live_consumer_required": False})),
        complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS,
    )
    assert_admission(
        admit(**evidence), action=LIVE_ACTION, reasons=("required-live-consumer-reachability-not-proven",),
    )


def test_required_live_observation_control():
    assert_admission(
        admit(**(green_admission() | live_observation())), complete=True,
        action=ENGINEERING_ACTION, reasons=(OBSERVED, *ENGINEERING_REASONS),
    )


@pytest.mark.parametrize(("field", "value", "reason"), live_failure_cases())
def test_required_live_observation_falsifies_exactly_one_input(field, value, reason):
    evidence = green_admission() | live_observation() | {field: value}
    assert_admission(admit(**evidence), action=LIVE_ACTION, reasons=(reason,))


def test_successor_delegation_control():
    assert_admission(
        admit(**(green_admission() | successor_evidence())), complete=True,
        action=ENGINEERING_ACTION, reasons=(DELEGATED, *ENGINEERING_REASONS),
    )


@pytest.mark.parametrize(("field", "value", "reason"), successor_failure_cases())
def test_successor_falsifies_exactly_one_input(field, value, reason):
    evidence = green_admission() | successor_evidence() | {field: value}
    assert_admission(admit(**evidence), action=LIVE_ACTION, reasons=(reason,))


def test_direct_observation_wins_over_incomplete_successor_claim():
    evidence = green_admission() | live_observation() | successor_evidence() | {"successor_current": False}
    assert_admission(
        admit(**evidence), complete=True, action=ENGINEERING_ACTION,
        reasons=(OBSERVED, *ENGINEERING_REASONS),
    )


@pytest.mark.parametrize(("evidence", "success"), [(live_observation(), OBSERVED), (successor_evidence(), DELEGATED)])
def test_blocked_assignment_preserves_proven_live_or_successor_reason(evidence, success):
    proof = green_admission(validation_status="failed") | evidence
    assert_admission(
        admit(**proof), action="repair-or-rerun-required-validation", reasons=("required-validation-not-passed", success),
    )


@pytest.mark.parametrize(
    ("issue", "identity", "source", "kind"),
    [
        (2525, "ppux-picture-perfect-prompt-projection", "repository-runtime-registration:#2525", "repository-registration"),
        (1621, "self-defect-triage-bridge", "pytest:self-defect-bridge", "fixture-or-unit-test"),
    ],
)
def test_repository_registration_and_fixture_results_do_not_prove_live_consumption(issue, identity, source, kind):
    evidence = live_observation(issue) | {
        "live_consumer_identity": identity,
        "live_consumer_evidence_source": source,
        "live_consumer_observation_binding": observation_binding(issue, identity),
    }
    control = green_admission(issue) | evidence
    assert_admission(
        admit(**control), complete=True, action=ENGINEERING_ACTION, reasons=(OBSERVED, *ENGINEERING_REASONS),
    )
    assert_admission(
        admit(**(control | {"live_consumer_evidence_kind": kind})), action=LIVE_ACTION,
        reasons=("required-live-consumer-evidence-not-live-observation",),
    )


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("repository", None, ValueError, "bounded owner/name syntax"),
        ("issue_number", True, ValueError, "issue_number must be a positive built-in integer"),
        ("issue_number", 0, ValueError, "issue_number must be a positive built-in integer"),
        ("implementation_commit_count", True, ValueError, "implementation_commit_count must be a non-negative"),
        ("implementation_commit_count", -1, ValueError, "implementation_commit_count must be a non-negative"),
        ("branch_exists", 1, TypeError, "branch_exists must be built-in bool"),
        ("live_consumer_identity", 1, ValueError, "live_consumer_identity must be None or non-empty exact text"),
        ("successor_issue_number", True, TypeError, "successor_issue_number must be None or a built-in integer"),
        ("assignment_goal", None, ValueError, "assignment_goal must be draft-pr-delivery or engineering-verified"),
        ("assignment_goal", "invented", ValueError, "assignment_goal must be draft-pr-delivery or engineering-verified"),
        ("independent_qa_required", 0, TypeError, "independent_qa_required must be built-in bool"),
        ("independent_qa_required", 2, TypeError, "independent_qa_required must be built-in bool"),
    ],
)
def test_malformed_input_is_independently_refused(field, value, error, message):
    with pytest.raises(error, match=message):
        admit(**(green_admission() | {field: value}))


def test_missing_pr_does_not_also_require_readback_for_a_nonexistent_pr():
    proof = green_admission(draft_pr_exists=False, canonical_pr_readback_verified=False)
    assert_admission(admit(**proof), action=CONTINUE_ACTION, reasons=("draft-pr-not-proven",))


def test_current_successor_still_needs_the_childs_requirement_source():
    proof = green_admission() | successor_evidence() | {"live_consumer_requirement_source": None}
    assert_admission(
        admit(**proof), action=LIVE_ACTION, reasons=("required-live-consumer-contract-source-not-proven",),
    )


def test_ownership_assertion_alone_cannot_bind_successor():
    proof = green_admission() | live_observation() | {
        "live_consumer_reachability_proven": False, "successor_owns_residual_live_acceptance": True,
    }
    assert_admission(
        admit(**proof), action=LIVE_ACTION, reasons=(
            "residual-live-successor-identity-not-proven", "residual-live-successor-currentness-not-proven",
        ),
    )
