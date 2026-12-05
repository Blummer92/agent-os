"""CKR PR-7 candidate: independently verified outcomes are measured apart from selection, delivery and self-reports.

Synthetic, offline fixtures only. No real labels, no metrics writes, no Notion or GitHub I/O, no effectiveness claim.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from agent_os_execution_service.ckr6_task_start import TaskStartObservation
from agent_os_execution_service.lesson_learning_metrics import (
    OUTCOME_STATES, AttemptKey, aggregate_attempt_outcomes, guidance_identity_digest, project_attempt_outcome,
)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
KEY = AttemptKey("Blummer92/agent-os", 4300, HEAD, "attempt-2", "tests.test_clock::test_restores_clock")
BINDING = {"repository": KEY.repository, "pr_number": KEY.pr_number, "head_sha": KEY.head_sha,
           "attempt_id": KEY.attempt_id}
SELECTED = [{"lesson_id": "LL-1", "source_revision": "2026-11-20T10:00:00.000Z", "guidance_sha256": "c" * 64}]


def no_match_observation():
    return TaskStartObservation("result-consumed", 11, {
        "operation": "issue-start", "status": "insufficient", "reason_codes": ["no-relevant-candidate"],
        "selected_lesson_ids": [], "selected_lessons": [],
        "handoff_projection": {"known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"]}})


def selected_observation():
    return TaskStartObservation("result-consumed", 12, {
        "operation": "issue-start", "status": "sufficient", "reason_codes": ["knowledge-sufficient"],
        "selected_lesson_ids": ["LL-1"], "selected_lessons": SELECTED})


def selection(observation, **binding):
    return {**BINDING, **binding, "observation": observation}


def verdict(value="failed", *, trusted=True, invariant=KEY.invariant_id, **binding):
    return {**BINDING, **binding, "invariant_id": invariant, "verdict": value, "provenance": {
        "trusted": trusted, "workflow_run_id": 9100, "run_attempt": 1, "job_id": 9200,
        "artifact_sha256": "d" * 64, "verifier_sha256": "e" * 64}}


def receipt(disposition, **binding):
    return {**BINDING, **binding, "lesson_id": "LL-1", "disposition": disposition}


def test_self_reported_use_is_never_an_outcome():
    record = project_attempt_outcome(KEY, selections=[selection(selected_observation())],
                                     receipts=[receipt("applied")])
    assert record["reported_use"] == {"state": "reported-applied", "self_reported": True, "counts_as_outcome": False}
    assert record["independent_outcome"]["state"] == "not-observed"
    assert record["learning_effectiveness_claimed"] is False
    summary = aggregate_attempt_outcomes([record])
    assert summary["verified"] == 0 and summary["unknown"] == 1 and summary["attempts"] == 1
    assert summary["learning_effectiveness_claimed"] is False and summary["causality_inferred"] is False


def test_verified_failure_with_complete_zero_selection_is_an_authority_free_ckr5_review_candidate():
    record = project_attempt_outcome(KEY, selections=[selection(no_match_observation())], verdicts=[verdict()])
    assert record["selection"]["state"] == "complete-zero-selection"
    assert record["independent_outcome"]["state"] == "verified-fail"
    gap = record["gap_review_candidate"]
    assert gap["route"] == "ckr5-manual-review" and gap["disposition"] == "manual-review"
    assert gap["authority_created"] is False and gap["reusable_rule_proven"] is False and gap["lesson_text"] is None
    assert gap["evidence"]["head_sha"] == HEAD and gap["evidence"]["attempt_id"] == "attempt-2"
    assert gap["evidence"]["workflow_run_id"] == 9100 and gap["evidence"]["selection_request_comment_id"] == 11
    assert record["authority_created"] is False


@pytest.mark.parametrize(("selections", "state"), [
    ([], "missing"),
    ([selection(no_match_observation(), attempt_id="attempt-1")], "wrong-identity"),
    ([selection(no_match_observation(), head_sha=OTHER_HEAD)], "stale"),
    ([selection(TaskStartObservation("result-timeout", 11))], "incomplete"),
    ([selection(TaskStartObservation("result-consumed", 11, {"operation": "issue-start", "status": "insufficient",
                                                             "reason_codes": ["lesson-retrieval-unavailable"],
                                                             "selected_lessons": []}))], "incomplete"),
    ([selection(no_match_observation()), selection(selected_observation())], "conflicted"),
    ([selection(selected_observation())], "selected"),
])
def test_only_a_same_attempt_complete_zero_selection_routes_a_verified_failure(selections, state):
    record = project_attempt_outcome(KEY, selections=selections, verdicts=[verdict()])
    assert record["selection"]["state"] == state
    assert record["independent_outcome"]["state"] == "verified-fail"
    assert record["gap_review_candidate"] is None


@pytest.mark.parametrize(("verdicts", "state", "untrusted"), [
    ([], "not-observed", 0),
    ([verdict(trusted=False)], "not-observed", 1),
    ([{**verdict(), "provenance": {"workflow_run_id": 9100}}], "not-observed", 1),  # trust not asserted by reader
    ([verdict(head_sha=OTHER_HEAD)], "stale", 0),
    ([verdict(attempt_id="attempt-1")], "wrong-identity", 0),
    ([verdict(invariant="tests.other::test_x")], "wrong-identity", 0),
    ([verdict("unknown")], "incomplete", 0),
    ([{**verdict(), "provenance": {**verdict()["provenance"], "artifact_sha256": "short"}}], "incomplete", 0),
    ([verdict("passed"), verdict("failed")], "conflicted", 0),
    ([verdict("passed")], "verified-pass", 0),
])
def test_independent_outcome_states_are_explicit(verdicts, state, untrusted):
    record = project_attempt_outcome(KEY, selections=[selection(no_match_observation())], verdicts=verdicts)
    assert record["independent_outcome"]["state"] == state
    assert record["independent_outcome"]["untrusted_ignored"] == untrusted
    assert record["gap_review_candidate"] is None


def test_an_incomplete_same_key_verdict_is_reported_not_silently_dropped():
    record = project_attempt_outcome(KEY, selections=[selection(no_match_observation())],
                                     verdicts=[verdict("unknown"), verdict("failed")])
    assert record["independent_outcome"]["state"] == "verified-fail"
    assert record["independent_outcome"]["incomplete_ignored"] == 1


def test_conflicting_self_reports_are_order_insensitive():
    first = project_attempt_outcome(KEY, receipts=[receipt("applied"), receipt("skipped")])
    second = project_attempt_outcome(KEY, receipts=[receipt("skipped"), receipt("applied")])
    assert first["reported_use"]["state"] == second["reported_use"]["state"] == "conflicted"
    # A receipt for another head or attempt is not this attempt's report.
    other = project_attempt_outcome(KEY, receipts=[receipt("applied", head_sha=OTHER_HEAD)])
    assert other["reported_use"]["state"] == "none"


def test_delivery_is_bound_to_the_selected_identity_digest():
    good = {**BINDING, "guidance_identity_sha256": guidance_identity_digest(SELECTED)}
    record = project_attempt_outcome(KEY, selections=[selection(selected_observation())], deliveries=[good])
    assert record["delivery"]["state"] == "delivered"
    tampered = [{**s, "guidance_sha256": "f" * 64} for s in SELECTED]
    bad = {**BINDING, "guidance_identity_sha256": guidance_identity_digest(tampered)}
    assert project_attempt_outcome(KEY, selections=[selection(selected_observation())],
                                   deliveries=[bad])["delivery"]["state"] == "identity-mismatch"
    assert project_attempt_outcome(KEY, selections=[selection(selected_observation())])["delivery"]["state"] == \
        "not-observed"
    assert project_attempt_outcome(KEY, selections=[selection(no_match_observation())],
                                   deliveries=[good])["delivery"]["state"] == "unexpected-delivery"


def test_unknown_outcomes_stay_in_the_denominator():
    keys = [replace(KEY, attempt_id=f"attempt-{n}") for n in range(4)]
    records = [
        project_attempt_outcome(keys[0], verdicts=[verdict("passed", attempt_id="attempt-0")]),
        project_attempt_outcome(keys[1], verdicts=[verdict("failed", attempt_id="attempt-1")]),
        project_attempt_outcome(keys[2], verdicts=[verdict("unknown", attempt_id="attempt-2")]),
        project_attempt_outcome(keys[3], receipts=[receipt("applied", attempt_id="attempt-3")]),
    ]
    summary = aggregate_attempt_outcomes(records)
    assert summary["attempts"] == 4 and summary["verified"] == 2 and summary["unknown"] == 2
    assert set(summary["independent_outcomes"]) == set(OUTCOME_STATES)
    assert summary["independent_outcomes"]["verified-pass"] == summary["independent_outcomes"]["verified-fail"] == 1
    assert summary["reported_use_self_reported"] == {"none": 3, "reported-applied": 1}
    assert summary["gap_review_candidates"] == 0


@pytest.mark.parametrize("change", [{"head_sha": "A" * 40}, {"pr_number": 0}, {"attempt_id": ""},
                                    {"invariant_id": ""}, {"repository": ""}])
def test_attempt_key_is_strict(change):
    with pytest.raises(ValueError):
        AttemptKey(**{**{n: getattr(KEY, n) for n in KEY.__slots__}, **change})


def test_equivalent_verdict_order_does_not_change_proof_or_review_lead():
    first, second = verdict(), verdict()
    second["provenance"]["workflow_run_id"] += 1
    options = {"selections": [selection(no_match_observation())]}
    forward = project_attempt_outcome(KEY, verdicts=[first, second], **options)
    assert forward == project_attempt_outcome(KEY, verdicts=[second, first], **options)
    assert forward["gap_review_candidate"]["evidence"]["workflow_run_id"] == 9100


def test_replayed_projection_is_idempotent_and_conflicting_duplicate_is_rejected():
    baseline = project_attempt_outcome(KEY, verdicts=[verdict("passed")])
    conflict = project_attempt_outcome(KEY, verdicts=[verdict("failed")])
    assert aggregate_attempt_outcomes(iter([baseline, baseline])) == aggregate_attempt_outcomes([baseline])
    for records in ([baseline, conflict], [conflict, baseline]):
        with pytest.raises(ValueError, match="conflicting attempt projections"):
            aggregate_attempt_outcomes(records)


def test_different_lookup_requests_cannot_supply_one_review_lead():
    first = no_match_observation()
    second = replace(first, request_comment_id=first.request_comment_id + 1)
    for observations in ([first, second], [second, first]):
        record = project_attempt_outcome(KEY, selections=map(selection, observations), verdicts=[verdict()])
        assert record["selection"]["state"] == "conflicted"
        assert record["gap_review_candidate"] is None


@pytest.mark.parametrize("bad_attempt", [0, True])
def test_numeric_provenance_requires_positive_non_boolean_attempt(bad_attempt):
    evidence = verdict()
    evidence["provenance"]["run_attempt"] = bad_attempt
    assert project_attempt_outcome(KEY, verdicts=[evidence])["independent_outcome"]["state"] == "incomplete"


def test_digest_matches_independent_ordered_identity():
    rows = [{"lesson_id": "LL-2", "source_revision": "r2", "guidance_sha256": "f" * 64}, *SELECTED]
    assert guidance_identity_digest(rows) == "a3ca505d4ec2461461e6ec97f6af87185411589cb8187a7f117360df2e18b3f7"
    assert guidance_identity_digest(reversed(rows)) != guidance_identity_digest(rows)
