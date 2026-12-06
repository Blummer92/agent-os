"""Lane A (#3278). Exact live evidence reaches both registered public tools."""

import pytest

from tests.completion_fixtures import (
    CONTINUE_ACTION, DELEGATED, DRAFT, DRAFT_ACTION, DRAFT_REASONS, ISSUE, LIVE_ACTION,
    NO_PR_REASONS, OBSERVED, assert_batch, assert_projection, call_mcp_batch, call_mcp_single,
    green_admission, live_failure_cases, live_observation, no_pr_lane, pr_lane, successor_evidence,
    successor_failure_cases,
)


def test_mcp_defaults_preserve_repository_only_draft_delivery(monkeypatch):
    result = call_mcp_single(monkeypatch, green_admission(goal=DRAFT))
    assert_projection(result, complete=True, action=DRAFT_ACTION, reasons=DRAFT_REASONS)


@pytest.mark.parametrize("required", [False, True])
def test_mcp_live_requirement_switch_is_forwarded_to_single_and_batch(monkeypatch, required):
    live = live_observation() | {
        "live_consumer_reachability_proven": False,
        "live_consumer_required": required,
    }
    reasons = ("required-live-consumer-reachability-not-proven",) if required else DRAFT_REASONS
    action = LIVE_ACTION if required else DRAFT_ACTION
    single = call_mcp_single(monkeypatch, green_admission(goal=DRAFT) | live)
    assert_projection(single, complete=not required, action=action, reasons=reasons)
    batch = call_mcp_batch(monkeypatch, pr_lane(goal=DRAFT) | live)
    assert_batch(batch, (ISSUE, not required, reasons, action))


def test_mcp_completion_tool_accepts_bound_live_observation(monkeypatch):
    result = call_mcp_single(monkeypatch, green_admission(goal=DRAFT) | live_observation())
    assert_projection(result, complete=True, action=DRAFT_ACTION, reasons=(OBSERVED, *DRAFT_REASONS))


@pytest.mark.parametrize(("field", "value", "reason"), live_failure_cases())
def test_mcp_single_falsifies_one_live_field(monkeypatch, field, value, reason):
    evidence = green_admission(goal=DRAFT) | live_observation() | {field: value}
    result = call_mcp_single(monkeypatch, evidence)
    assert_projection(result, action=LIVE_ACTION, reasons=(reason,))


def test_mcp_completion_tool_accepts_bound_successor(monkeypatch):
    result = call_mcp_single(monkeypatch, green_admission(goal=DRAFT) | successor_evidence())
    assert_projection(result, complete=True, action=DRAFT_ACTION, reasons=(DELEGATED, *DRAFT_REASONS))


@pytest.mark.parametrize(("field", "value", "reason"), successor_failure_cases())
def test_mcp_single_falsifies_one_successor_field(monkeypatch, field, value, reason):
    result = call_mcp_single(
        monkeypatch, green_admission(goal=DRAFT) | successor_evidence() | {field: value}
    )
    assert_projection(result, action=LIVE_ACTION, reasons=(reason,))


@pytest.mark.parametrize(
    "binding",
    [None, f"wrong-prefix:canonical-pr:{ISSUE}", f"readback-digest:canonical-pr:{ISSUE + 1}", DRAFT_ACTION],
)
def test_mcp_projects_exact_pr_binding_failure_through_both_tools(monkeypatch, binding):
    change = {"canonical_pr_readback_binding": binding}
    reasons = ("canonical-pr-readback-not-proven",)
    result = call_mcp_single(monkeypatch, green_admission(goal=DRAFT) | change)
    assert_projection(result, action=CONTINUE_ACTION, reasons=reasons)
    batch = call_mcp_batch(monkeypatch, pr_lane(goal=DRAFT) | change)
    assert_batch(batch, (ISSUE, False, reasons, CONTINUE_ACTION))


@pytest.mark.parametrize(("field", "value", "reason"), live_failure_cases())
def test_mcp_batch_falsifies_one_live_field_per_lane(monkeypatch, field, value, reason):
    lane = pr_lane(goal=DRAFT) | live_observation() | {field: value}
    direct_sibling = pr_lane(ISSUE + 1, 3281, goal=DRAFT) | live_observation(ISSUE + 1)
    external = no_pr_lane(1386)
    result = call_mcp_batch(monkeypatch, lane, external, direct_sibling)
    assert_batch(
        result, (ISSUE, False, (reason,), LIVE_ACTION), (1386, True, NO_PR_REASONS, None),
        (ISSUE + 1, True, (OBSERVED, *DRAFT_REASONS), DRAFT_ACTION),
    )


@pytest.mark.parametrize(("field", "value", "reason"), successor_failure_cases())
def test_mcp_batch_falsifies_one_successor_field_per_lane(monkeypatch, field, value, reason):
    lane = pr_lane(goal=DRAFT) | successor_evidence() | {field: value}
    successor_sibling = pr_lane(ISSUE + 1, 3281, goal=DRAFT) | successor_evidence(ISSUE + 1)
    result = call_mcp_batch(monkeypatch, lane, successor_sibling)
    assert_batch(
        result, (ISSUE, False, (reason,), LIVE_ACTION),
        (ISSUE + 1, True, (DELEGATED, *DRAFT_REASONS), DRAFT_ACTION),
    )


def test_mcp_direct_observation_wins_over_partial_successor_in_both_tools(monkeypatch):
    live = live_observation() | successor_evidence() | {"successor_current": False}
    result = call_mcp_single(monkeypatch, green_admission(goal=DRAFT) | live)
    assert_projection(result, complete=True, action=DRAFT_ACTION, reasons=(OBSERVED, *DRAFT_REASONS))
    other = pr_lane(ISSUE + 1, 3281, goal=DRAFT) | successor_evidence(ISSUE + 1)
    batch = call_mcp_batch(monkeypatch, pr_lane(goal=DRAFT) | live, other)
    assert_batch(
        batch, (ISSUE, True, (OBSERVED, *DRAFT_REASONS), DRAFT_ACTION),
        (ISSUE + 1, True, (DELEGATED, *DRAFT_REASONS), DRAFT_ACTION),
    )


def test_mcp_no_pr_lane_blocks_even_with_complete_live_observation(monkeypatch):
    external = no_pr_lane(1386) | live_observation(1386)
    verified_pr = pr_lane(goal=DRAFT)
    assert_batch(
        call_mcp_batch(monkeypatch, external, verified_pr),
        (1386, False, ("live-consumer-requirement-cannot-use-no-pr-terminal",),
         "reconcile-pr-lane-live-consumer-requirement"),
        (ISSUE, True, DRAFT_REASONS, DRAFT_ACTION),
    )
    assert_batch(
        call_mcp_batch(monkeypatch, external | {"live_consumer_required": False}, verified_pr),
        (1386, True, NO_PR_REASONS, None), (ISSUE, True, DRAFT_REASONS, DRAFT_ACTION),
    )


@pytest.mark.parametrize(
    ("issue", "field", "value", "reason"),
    [
        (2731, "live_consumer_reachability_proven", False, "required-live-consumer-reachability-not-proven"),
        (1456, "live_consumer_identity", None, "required-live-consumer-identity-not-proven"),
        (687, "live_consumer_evidence_current", False, "required-live-consumer-evidence-not-current"),
        (2992, "live_consumer_evidence_kind", "unit-tests", "required-live-consumer-evidence-not-live-observation"),
    ],
    ids=["hostless-consumer", "no-composition-seam", "uncalled-publication-route", "zero-production-importers"],
)
def test_historical_false_completions_use_their_own_canonical_issue(monkeypatch, issue, field, value, reason):
    live = live_observation(issue) | {field: value}
    single = call_mcp_single(monkeypatch, green_admission(issue, goal=DRAFT) | live)
    assert_projection(single, action=LIVE_ACTION, reasons=(reason,))
    batch = call_mcp_batch(monkeypatch, pr_lane(issue, issue + 1, goal=DRAFT) | live)
    assert_batch(batch, (issue, False, (reason,), LIVE_ACTION))
