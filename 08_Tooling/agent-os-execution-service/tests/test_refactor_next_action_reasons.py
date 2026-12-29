"""Contract tests for the extracted failed-repair next-action dispatcher."""
from __future__ import annotations

import pytest
from agent_os_execution_service import failed_repair_admission as module


@pytest.mark.parametrize("reason,action", [
    ("retry-specific-lessons-not-consumed", "reenter-ckr6-for-exact-failed-attempt"),
    ("retry-outcome-bound-to-different-attempt", "reenter-ckr6-for-exact-failed-attempt"),
    ("required-check-configuration-drift", "reconcile-required-check-configuration-before-code-repair"),
    ("branch-freshness-blocking-or-unresolved", "route-branch-state-through-existing-refresh-conflict-owner"),
    ("mergeability-conflict-signal", "route-branch-state-through-existing-refresh-conflict-owner"),
    ("review-state-blocking-or-unresolved", "resolve-or-reacquire-review-state"),
    ("recovery-stalled-repeated-equivalent-transition", "route-stalled-recovery-to-canonical-owner-for-human-decision"),
    ("recovery-equivalent-no-semantic-progress", "record-equivalent-recovery-transition-before-retry"),
    ("synthetic-unknown-reason", "reacquire-independent-diagnostics"),
])
def test_refactor_next_action_for_each_reason(reason, action):
    assert module._next_action_for_reasons([reason]) == action


def test_first_matching_reason_has_priority():
    assert module._next_action_for_reasons([
        "review-state-blocking-or-unresolved",
        "retry-outcome-bound-to-different-attempt",
    ]) == "reenter-ckr6-for-exact-failed-attempt"


def test_empty_reasons_require_fresh_diagnostics():
    assert module._next_action_for_reasons([]) == "reacquire-independent-diagnostics"
