"""Fail-closed GitHub-native Scheduler state qualification (synthetic only)."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json

import pytest

from scripts.agent_os_scheduler_github_native_state_qualification import (
    ClaimObservation, SyntheticTrial, assess, main,
)


def good() -> SyntheticTrial:
    a = ClaimObservation(
        repository="Blummer92/agent-os",
        assignment_id="issue-4267:pr-4420",
        pr_head="a" * 40,
        store_identity="protected:single-canonical-state",
        run_id=1001,
        run_attempt=1,
        claim_accepted=True,
        original_claim_digest="b" * 64,
    )
    return SyntheticTrial(
        first=a,
        second=replace(a, run_id=1002, claim_accepted=False),
        restart_preserved_original_claim=True,
        ambiguous_outcome_redispatched=False,
    )


def test_positive_synthetic_example_is_not_runtime_authority():
    result = assess(good())
    assert result["status"] == "synthetic-consistent"
    assert result["failed_checks"] == []
    for key in (
        "independent_live_provenance_verified", "remote_atomic_claim_verified",
        "cross_runner_claim_verified", "durable_recovery_verified",
        "owner_authorization_verified", "execution_authorized",
        "redispatch_authorized", "production_activated",
    ):
        assert result[key] is False
    expected = dict(result)
    digest = expected.pop("evidence_sha256")
    assert digest == hashlib.sha256(
        json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@pytest.mark.parametrize(("side", "field", "value"), [
    ("first", "repository", "other/repo"),
    ("first", "assignment_id", ""),
    ("first", "pr_head", "a" * 39),
    ("first", "pr_head", "A" * 40),
    ("first", "store_identity", ""),
    ("first", "run_id", True),
    ("first", "run_attempt", 0),
    ("first", "claim_accepted", 1),
    ("first", "original_claim_digest", "not-a-digest"),
    ("second", "repository", "another/repo"),
    ("second", "assignment_id", "different-task"),
    ("second", "pr_head", "c" * 40),
    ("second", "store_identity", "runner-local-db"),
    ("second", "run_id", 1001),
    ("second", "run_attempt", False),
    ("second", "claim_accepted", True),
    ("second", "original_claim_digest", "c" * 64),
])
def test_negative_identity_and_split_brain_refusals(side, field, value):
    t = good()
    t = replace(t, **{side: replace(getattr(t, side), **{field: value})})
    result = assess(t)
    assert result["status"] == "blocked"
    assert result["failed_checks"]
    assert result["execution_authorized"] is False


@pytest.mark.parametrize("mutation", [
    {"restart_preserved_original_claim": False},
    {"ambiguous_outcome_redispatched": True},
    {"restart_preserved_original_claim": 1},
    {"ambiguous_outcome_redispatched": 0},
])
def test_recovery_and_boolean_confusion_refused(mutation):
    result = assess(replace(good(), **mutation))
    assert result["status"] == "blocked"
    assert result["execution_authorized"] is False


def test_two_denials_are_not_success():
    t = good()
    t = replace(t, first=replace(t.first, claim_accepted=False))
    assert "one_claim_winner" in assess(t)["failed_checks"]


def test_two_winners_are_split_brain():
    t = good()
    t = replace(t, second=replace(t.second, claim_accepted=True))
    assert "one_claim_winner" in assess(t)["failed_checks"]


def test_bad_record_type_does_not_accidentally_pass():
    t = good()
    t = replace(t, first={"claim_accepted": True})
    assert assess(t)["status"] == "blocked"


def test_wrong_trial_type_raises():
    with pytest.raises(TypeError):
        assess({"first": "untrusted"})


def test_cli_is_read_only_and_never_reports_go(capsys):
    assert main() == 2
    output = json.loads(capsys.readouterr().out)
    assert output["execution_authorized"] is False
    assert output["github_native_state_qualified"] is False
