"""Test-60. A true claim still needs exact readback or observation proof."""

import pytest

from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission as admit,
)
from tests.completion_fixtures import (
    CONTINUE_ACTION, ENGINEERING_ACTION, ENGINEERING_REASONS, ISSUE, LIVE_ACTION, OBSERVED,
    assert_admission, green_admission, live_observation, observation_binding,
)

READBACK = "canonical_pr_readback_binding"
OBSERVATION = "live_consumer_observation_binding"
READBACK_UNPROVEN = ("canonical-pr-readback-not-proven",)
OBSERVATION_UNPROVEN = ("required-live-consumer-reachability-not-proven",)


def test_60_bound_readback_admits():
    data = green_admission()
    result = admit(**data)
    assert result.canonical_pr_readback_binding == f"readback-digest:canonical-pr:{ISSUE}"
    assert_admission(result, complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS)


def test_60_bound_live_observation_admits():
    data = green_admission() | live_observation()
    result = admit(**data)
    assert result.live_consumer_observation_binding == observation_binding()
    assert_admission(result, complete=True, action=ENGINEERING_ACTION, reasons=(OBSERVED, *ENGINEERING_REASONS))


@pytest.mark.parametrize(
    ("binding", "forged"),
    [
        (READBACK, None),
        (READBACK, f"unverified:canonical-pr:{ISSUE}"),
        (READBACK, f"readback-digest:canonical-pr:{ISSUE + 1}"),
        (READBACK, f"readback-digest:canonical-pr:{ISSUE}0"),
        (READBACK, f"readback-digest:canonical-pr:{ISSUE} completed"),
        (OBSERVATION, None),
        (OBSERVATION, f"wrong-prefix:live-consumer:agent-os:live-consumer:issue:{ISSUE}"),
        (OBSERVATION, observation_binding(ISSUE + 1)),
        (OBSERVATION, observation_binding(identity="agent-os:other-consumer")),
        (OBSERVATION, observation_binding() + " completed"),
    ],
)
def test_60_asserted_true_requires_exact_binding(binding, forged):
    live = binding == OBSERVATION
    data = green_admission() | (live_observation() if live else {})
    assert_admission(
        admit(**(data | {binding: forged})),
        action=LIVE_ACTION if live else CONTINUE_ACTION,
        reasons=OBSERVATION_UNPROVEN if live else READBACK_UNPROVEN,
    )


@pytest.mark.parametrize(
    ("binding", "verified", "action", "reason"),
    [
        (READBACK, "canonical_pr_readback_verified", CONTINUE_ACTION, READBACK_UNPROVEN),
        (OBSERVATION, "live_consumer_reachability_proven", LIVE_ACTION, OBSERVATION_UNPROVEN),
    ],
)
def test_60_next_action_output_is_never_evidence(binding, verified, action, reason):
    data = green_admission() | (live_observation() if binding == OBSERVATION else {})
    text = admit(**data).next_action
    assert text == ENGINEERING_ACTION
    assert_admission(admit(**(data | {binding: text})), action=action, reasons=reason)
    assert_admission(admit(**(data | {verified: False})), action=action, reasons=reason)
    with pytest.raises(TypeError, match=f"{verified} must be built-in bool"):
        admit(**(data | {verified: text}))


@pytest.mark.parametrize(("field", "value"), [(READBACK, ""), (OBSERVATION, "   ")])
def test_60_blank_bindings_are_refused(field, value):
    data = green_admission() | live_observation()
    with pytest.raises(ValueError, match=field):
        admit(**(data | {field: value}))
