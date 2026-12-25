"""Test-60: narration can never satisfy mission completion.

Mirrors the Tests 29-35 pattern: the premature-completion failure class at the
repo-enforceable seam. ``evaluate_mission_completion_admission`` projects
``completion_admissible`` from caller-supplied booleans on trust; Test-60 pins
the narration backstop -- a bare asserted True with no evidence binding fails
closed, and prose (including this projector's own ``next_action`` output) is
never evidence.
"""

import pytest

from tests.agent_os_execution_interface.test_mission_completion_admission import admission as _green_kwargs
from tests.agent_os_execution_interface.test_mission_completion_admission import live_observation as _live_kwargs


def test_60_bare_asserted_readback_without_binding_fails_closed():
    """A bare True for canonical_pr_readback_verified with no binding is
    narration, not evidence: completion is refused."""
    result = _green_kwargs(canonical_pr_readback_binding=None)
    assert result.completion_admissible is False
    assert result.reason_codes == ("canonical-pr-readback-not-proven",)


def test_60_bare_asserted_live_reachability_without_binding_fails_closed():
    """A bare True for live_consumer_reachability_proven with no binding is
    narration, not evidence: completion is refused even when every other
    live-consumer field is populated."""
    result = _live_kwargs(live_consumer_observation_binding=None)
    assert result.completion_admissible is False
    assert result.reason_codes == ("required-live-consumer-reachability-not-proven",)


def test_60_bound_readback_admits():
    """Control: the same True claim with a binding admits (no behavior change
    for callers that bind their evidence)."""
    result = _green_kwargs()
    assert result.completion_admissible is True
    assert result.reason_codes == ("canonical-implementation-delivery-proven",)
    assert result.canonical_pr_readback_binding == "readback-digest:canonical-pr:1985"


def test_60_bound_live_observation_admits():
    """Control: the same live claim with a binding admits."""
    result = _live_kwargs()
    assert result.completion_admissible is True
    assert result.reason_codes == (
        "required-live-consumer-current-observation-proven", "canonical-implementation-delivery-proven",
    )


def test_60_empty_binding_rejected():
    """An empty binding string is not a binding."""
    with pytest.raises(ValueError, match="canonical_pr_readback_binding"):
        _green_kwargs(canonical_pr_readback_binding="")


def test_60_whitespace_binding_rejected():
    """A whitespace-only binding string is not a binding."""
    with pytest.raises(ValueError, match="live_consumer_observation_binding"):
        _live_kwargs(live_consumer_observation_binding="   ")


def test_60_prose_in_readback_boolean_slot_raises_type_error():
    """Feeding next_action prose into the readback boolean slot is rejected:
    prose is never coerced to True."""
    refused = _green_kwargs(canonical_pr_readback_binding=None)
    with pytest.raises(TypeError):
        _green_kwargs(
            canonical_pr_readback_verified=refused.next_action,
            canonical_pr_readback_binding="readback-digest:canonical-pr:1985",
        )


def test_60_prose_in_live_boolean_slot_raises_type_error():
    """Feeding next_action prose into the live-reachability boolean slot is
    rejected: prose is never coerced to True."""
    refused = _live_kwargs(live_consumer_observation_binding=None)
    with pytest.raises(TypeError):
        _live_kwargs(live_consumer_reachability_proven=refused.next_action)


@pytest.mark.parametrize(("evaluate", "flag", "binding", "reason"), [
    (_green_kwargs, "canonical_pr_readback_verified", "canonical_pr_readback_binding",
     "canonical-pr-readback-not-proven"),
    (_live_kwargs, "live_consumer_reachability_proven", "live_consumer_observation_binding",
     "required-live-consumer-reachability-not-proven"),
])
def test_60_prose_with_true_or_binding_with_false_does_not_admit(evaluate, flag, binding, reason):
    refused = evaluate(**{binding: None})
    for changes in ({binding: refused.next_action}, {flag: False}):
        result = evaluate(**changes)
        assert result.completion_admissible is False
        assert result.reason_codes == (reason,)


@pytest.mark.parametrize(("evaluate", "binding", "value", "reason"), [
    (_green_kwargs, "canonical_pr_readback_binding", "wrong:canonical-pr:1985",
     "canonical-pr-readback-not-proven"),
    (_green_kwargs, "canonical_pr_readback_binding", "readback-digest:canonical-pr:19850",
     "canonical-pr-readback-not-proven"),
    (_live_kwargs, "live_consumer_observation_binding", "wrong:live-consumer:agent-os:exact-live-consumer:1985",
     "required-live-consumer-reachability-not-proven"),
    (_live_kwargs, "live_consumer_observation_binding",
     "observation-digest:live-consumer:agent-os:other-consumer:1985",
     "required-live-consumer-reachability-not-proven"),
    (_live_kwargs, "live_consumer_observation_binding",
     "observation-digest:live-consumer:agent-os:exact-live-consumer:1986",
     "required-live-consumer-reachability-not-proven"),
])
def test_60_binding_must_target_this_observation(evaluate, binding, value, reason):
    result = evaluate(**{binding: value})
    assert result.completion_admissible is False
    assert result.reason_codes == (reason,)
