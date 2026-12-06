"""Exact dispositions from the bounded issue batch classifier."""

import pytest

from agent_os_execution_service.issue_batch_completion import classify_issue_batch_completion
from tests.completion_fixtures import (
    CONTINUE_ACTION, ENGINEERING_ACTION, ENGINEERING_REASONS, NO_PR_REASONS, REPOSITORY,
    assert_batch, canonical_bodies, no_pr_lane, pr_lane,
)


def _classify(*lanes):
    return classify_issue_batch_completion(
        repository=REPOSITORY, issue_number=1241, lane_evidence=list(lanes),
        canonical_issue_bodies=canonical_bodies(*lanes),
    )


def test_2600_1386_recurrence_requires_pr_or_explicit_external_only_proof():
    result = _classify(pr_lane(2600, 2606), no_pr_lane(1386))
    assert_batch(
        result, (2600, True, ENGINEERING_REASONS, ENGINEERING_ACTION), (1386, True, NO_PR_REASONS, None),
    )
    assert result["lanes"][0]["pr_number"] == 2606
    assert result["lanes"][1]["no_pr_reason"] == "external-only"


def test_repository_ready_lane_without_canonical_pr_readback_keeps_batch_unfinished():
    lane = pr_lane(2600, 2606, canonical_pr_readback_verified=False)
    assert_batch(
        _classify(lane, no_pr_lane(1386)),
        (2600, False, ("canonical-pr-readback-not-proven",), CONTINUE_ACTION),
        (1386, True, NO_PR_REASONS, None),
    )


def test_2981_pr_required_lane_cannot_terminalize_without_draft_pr():
    lane = pr_lane(2981, 2998, draft_pr_exists=False)
    assert_batch(
        _classify(lane),
        (2981, False, ("draft-pr-not-proven", "required-implementation-pr-not-proven"), CONTINUE_ACTION),
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"canonical_no_pr_evidence_verified": False}, "canonical-no-pr-evidence-not-proven"),
        ({"no_pr_reason": "done"}, "finite-no-pr-reason-not-proven"),
        ({"no_pr_reason": True}, "finite-no-pr-reason-not-proven"),
        ({"remaining_owner": None}, "remaining-owner-not-proven"),
        ({"repository_gap": "unknown"}, "lane-terminal-classification-unknown"),
        ({"pr_required": "unknown"}, "lane-terminal-classification-unknown"),
    ],
)
def test_each_no_pr_lane_precondition_blocks_independently(change, reason):
    assert_batch(
        _classify(pr_lane(2600, 2606), no_pr_lane(1386, **change)),
        (2600, True, ENGINEERING_REASONS, ENGINEERING_ACTION), (1386, False, (reason,), None),
    )


def test_authorized_repository_gap_cannot_be_hidden_as_no_pr_terminal():
    lane = no_pr_lane(2607, "authorization-blocked", repository_gap="yes", implementation_authorized=True)
    assert_batch(
        _classify(lane), (2607, False, ("authorized-repository-gap-cannot-use-no-pr-terminal",), None),
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"repository_gap": "no"}, "pr-required-classification-inconsistent"),
        ({"implementation_authorized": False}, "pr-required-classification-inconsistent"),
        ({"pr_number": None}, "canonical-pr-not-proven"),
        ({"pr_number": 0}, "canonical-pr-not-proven"),
    ],
)
def test_pr_classification_proof_is_required_prior_to_admission(changes, reason):
    proof = pr_lane(2600, 2606) | changes
    assert_batch(_classify(proof), (2600, False, (reason,), None))


def test_duplicate_lane_numbers_are_rejected():
    with pytest.raises(ValueError, match="lane issue numbers must be unique"):
        _classify(pr_lane(2600, 2606), no_pr_lane(2600))


def test_empty_batch_is_rejected():
    with pytest.raises(ValueError, match="lane_evidence must be a non-empty list"):
        _classify()


def test_2647_known_60_item_population_remains_nonterminal_across_tool_batches():
    lanes = [no_pr_lane(issue, "current-main-satisfies") for issue in range(1, 26)]
    lanes.extend(no_pr_lane(issue, "current-main-satisfies", pr_required="unknown") for issue in range(26, 61))
    assert_batch(
        _classify(*lanes),
        *((issue, True, ("no-pr-terminal:current-main-satisfies",), None) for issue in range(1, 26)),
        *((issue, False, ("lane-terminal-classification-unknown",), None) for issue in range(26, 61)),
    )


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("issue_number", True, ValueError, "lane issue_number must be a positive built-in integer"),
        ("issue_number", 0, ValueError, "lane issue_number must be a positive built-in integer"),
        ("current_state", 1, ValueError, "current_state must be non-empty exact text"),
        ("current_state", "", ValueError, "current_state must be non-empty exact text"),
        ("current_state", " open-ready", ValueError, "current_state must be non-empty exact text"),
        ("repository_gap", 1, ValueError, "repository_gap is unsupported"),
        ("repository_gap", "maybe", ValueError, "repository_gap is unsupported"),
        ("implementation_authorized", 1, TypeError, "implementation_authorized must be built-in bool"),
        ("implementation_commit_count", True, ValueError, "implementation_commit_count must be a non-negative"),
        ("implementation_commit_count", -1, ValueError, "implementation_commit_count must be a non-negative"),
    ],
)
def test_malformed_batch_fields_are_refused(field, value, error, message):
    with pytest.raises(error, match=message):
        _classify(pr_lane() | {field: value})


@pytest.mark.parametrize(
    ("lanes", "error", "message"),
    [
        ((pr_lane(),), ValueError, "lane_evidence must be a non-empty list"),
        ([1], TypeError, "lane evidence entries must be mappings"),
    ],
)
def test_malformed_batch_envelope_is_refused(lanes, error, message):
    with pytest.raises(error, match=message):
        classify_issue_batch_completion(
            repository=REPOSITORY, issue_number=1241, lane_evidence=lanes,
            canonical_issue_bodies=canonical_bodies(pr_lane()),
        )


def test_no_pr_authorization_blocker_can_explain_an_unimplemented_gap():
    lane = no_pr_lane(2607, "authorization-blocked", repository_gap="yes")
    assert_batch(_classify(lane), (2607, True, ("no-pr-terminal:authorization-blocked",), None))
