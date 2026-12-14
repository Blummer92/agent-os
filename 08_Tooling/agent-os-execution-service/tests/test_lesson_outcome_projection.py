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
        "repository": KEY.repository, "request_comment_id": 11,
        "operation": "issue-start", "status": "insufficient", "reason_codes": ["no-relevant-candidate"],
        "selected_lesson_ids": [], "selected_lessons": [],
        "handoff_projection": {"known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"]}})


def selected_observation():
    return TaskStartObservation("result-consumed", 12, {
        "repository": KEY.repository, "request_comment_id": 12,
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
    assert record["reported_use"] == {"state": "invalid", "self_reported": True, "counts_as_outcome": False}
    assert record["independent_outcome"]["state"] == "not-observed"
    assert record["learning_effectiveness_claimed"] is False
    summary = aggregate_attempt_outcomes([record])
    assert summary["verified"] == 0 and summary["unknown"] == 1 and summary["attempts"] == 1
    assert summary["learning_effectiveness_claimed"] is False and summary["causality_inferred"] is False


def test_caller_asserted_failure_with_complete_zero_selection_has_no_review_candidate():
    record = project_attempt_outcome(KEY, selections=[selection(no_match_observation())], verdicts=[verdict()])
    assert record["selection"]["state"] == "complete-zero-selection"
    assert record["independent_outcome"]["state"] == "unavailable"
    assert record["gap_review_candidate"] is None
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
def test_selection_state_does_not_upgrade_a_claim(selections, state):
    record = project_attempt_outcome(KEY, selections=selections, verdicts=[verdict()])
    assert record["selection"]["state"] == state
    assert record["independent_outcome"]["state"] == "unavailable"
    assert record["gap_review_candidate"] is None


@pytest.mark.parametrize(("verdicts", "state"), [
    ([], "not-observed"),
    ([verdict(trusted=False)], "unavailable"),
    ([{**verdict(), "provenance": {"workflow_run_id": 9100}}], "incomplete"),
    ([verdict(head_sha=OTHER_HEAD)], "stale"),
    ([verdict(attempt_id="attempt-1")], "wrong-identity"),
    ([verdict(invariant="tests.other::test_x")], "wrong-identity"),
    ([verdict("unknown")], "incomplete"),
    ([{**verdict(), "provenance": {**verdict()["provenance"], "artifact_sha256": "short"}}], "incomplete"),
    ([verdict("passed"), verdict("failed")], "conflicted"),
    ([verdict("passed")], "unavailable"),
])
def test_independent_outcome_states_are_explicit(verdicts, state):
    record = project_attempt_outcome(KEY, selections=[selection(no_match_observation())], verdicts=verdicts)
    assert record["independent_outcome"]["state"] == state
    assert record["gap_review_candidate"] is None


def test_an_incomplete_same_key_verdict_is_reported_not_silently_dropped():
    first, second = verdict("unknown"), verdict("failed")
    for order in ([first, second], [second, first, first]):
        record = project_attempt_outcome(KEY, verdicts=order)
        assert record["independent_outcome"]["state"] == "incomplete"
        summary = aggregate_attempt_outcomes([record, record])
        assert summary["independent_outcomes"]["incomplete"] == summary["unknown"] == 1


def test_conflicting_self_reports_are_order_insensitive():
    first = project_attempt_outcome(KEY, receipts=[receipt("applied"), receipt("skipped")])
    second = project_attempt_outcome(KEY, receipts=[receipt("skipped"), receipt("applied")])
    assert first["reported_use"]["state"] == second["reported_use"]["state"] == "invalid"
    # A receipt for another head or attempt is not this attempt's report.
    other = project_attempt_outcome(KEY, receipts=[receipt("applied", head_sha=OTHER_HEAD)])
    assert other["reported_use"]["state"] == "none"


def test_delivery_is_bound_to_the_selected_identity_digest():
    good = {**BINDING, "guidance_identity_sha256": guidance_identity_digest(SELECTED)}
    record = project_attempt_outcome(KEY, selections=[selection(selected_observation())], deliveries=[good])
    assert record["delivery"]["state"] == "unavailable"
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
    assert summary["attempts"] == 4 and summary["verified"] == 0 and summary["unknown"] == 4
    assert set(summary["independent_outcomes"]) == set(OUTCOME_STATES)
    assert summary["independent_outcomes"]["verified-pass"] == summary["independent_outcomes"]["verified-fail"] == 0
    assert summary["reported_use_self_reported"] == {"none": 3, "invalid": 1}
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
    assert forward["independent_outcome"]["state"] == "conflicted"
    assert aggregate_attempt_outcomes([forward])["independent_outcomes"]["conflicted"] == 1


def test_replayed_projection_is_idempotent_and_conflicting_duplicate_is_rejected():
    baseline = project_attempt_outcome(KEY, verdicts=[verdict("passed")])
    conflict = project_attempt_outcome(KEY, verdicts=[verdict("failed")])
    assert aggregate_attempt_outcomes(iter([baseline, baseline])) == aggregate_attempt_outcomes([baseline])
    for records in ([baseline, conflict], [conflict, baseline]):
        summary = aggregate_attempt_outcomes(records)
        assert summary["independent_outcomes"]["conflicted"] == summary["unknown"] == 1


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



@pytest.mark.parametrize("change", [{"reason": "result-pending"}, {"result": []}])
def test_malformed_or_pending_selection_is_bounded(change):
    observation = replace(selected_observation(), **change)
    assert project_attempt_outcome(KEY, selections=[selection(observation)])["selection"]["state"] == "incomplete"


@pytest.mark.parametrize("digest", ["D" * 64, 123])
def test_noncanonical_artifact_digest_is_incomplete(digest):
    claim = verdict()
    claim["provenance"]["artifact_sha256"] = digest
    assert project_attempt_outcome(KEY, verdicts=[claim])["independent_outcome"]["state"] == "incomplete"


def test_selector_rejects_nonstring_guidance_digest():
    observation = selected_observation()
    observation.result["selected_lessons"] = [{**SELECTED[0], "guidance_sha256": 17}]
    assert project_attempt_outcome(KEY, selections=[selection(observation)])["selection"]["state"] == "incomplete"


def test_aggregate_never_authenticates_a_serialized_projection():
    record = project_attempt_outcome(KEY)
    record.update(independent_outcome={"state": "verified-fail"}, gap_review_candidate={"route": "ckr5-manual-review"})
    summary = aggregate_attempt_outcomes([record])
    assert summary["verified"] == summary["gap_review_candidates"] == 0
    assert summary["independent_outcomes"]["unavailable"] == summary["unknown"] == 1


@pytest.mark.parametrize(("mutation", "expected"), [
    ("", "unavailable"), ("outsider", "invalid"), ("edited", "invalid"), ("wrong-pr", "invalid"),
    ("wrong-revision", "invalid"), ("duplicate-id", "conflicted"),
    ("foreign-result", "invalid"), ("mixed-result-repositories", "invalid"),
    ("foreign-task-repository", "invalid"),
])
def test_owner_receipt_requires_canonical_result_and_still_lacks_attempt_binding(mutation, expected):
    from test_ckr_v2_metrics_trust import BOT, OUTSIDER, OWNER, rec, receipt_body, result_body

    task = f"https://github.com/{KEY.repository}/pull/{KEY.pr_number}"
    body = receipt_body().replace("https://github.com/Blummer92/agent-os/issues/4026", task)
    if mutation == "wrong-pr":
        body = body.replace(task, task + "1")
    if mutation == "wrong-revision":
        body = body.replace("2026-11-25", "2026-11-26")
    owner = rec(502, body, OUTSIDER if mutation == "outsider" else OWNER)
    if mutation == "edited":
        owner["updated_at"] = "2026-11-25T12:02:00Z"
    result = result_body()
    foreign = result.replace('"Blummer92/agent-os"', '"another-owner/another-repo"')
    key = replace(KEY, repository="another-owner/another-repo") if mutation == "foreign-task-repository" else KEY
    comments = [rec(501, foreign if mutation in {"foreign-result", "foreign-task-repository"} else result, BOT), owner]
    if mutation == "mixed-result-repositories":
        comments.append(rec(503, foreign, BOT))
    if mutation == "duplicate-id":
        comments.append({**owner, "user": OUTSIDER})
    bound = [{**BINDING, "repository": key.repository, **comment} for comment in comments]
    for order in (bound, reversed(bound)):
        record = project_attempt_outcome(key, receipts=order)
        assert record["reported_use"]["state"] == expected
        assert record["independent_outcome"]["state"] == "not-observed"


def test_mixed_deliveries_cannot_prove_delivery():
    good = {**BINDING, "guidance_identity_sha256": guidance_identity_digest(SELECTED)}
    bad = {**good, "guidance_identity_sha256": "0" * 64}
    for order in ([good, bad], [bad, good]):
        record = project_attempt_outcome(KEY, selections=[selection(selected_observation())], deliveries=order)
        assert record["delivery"]["state"] == "identity-mismatch"


def test_wrong_attempt_does_not_hide_stale_evidence():
    records = [verdict(head_sha=OTHER_HEAD), verdict(attempt_id="other")]
    for order in (records, reversed(records)):
        record = project_attempt_outcome(KEY, verdicts=order)
        assert aggregate_attempt_outcomes([record])["independent_outcomes"]["stale"] == 1
        assert aggregate_attempt_outcomes([record])["unknown"] == 1


def test_cross_snapshot_disagreement_and_incompleteness_both_survive_totals():
    incomplete = project_attempt_outcome(KEY, verdicts=[verdict("passed"), verdict("unknown")])
    complete = project_attempt_outcome(KEY, verdicts=[verdict("failed")])
    for snapshots in ([incomplete, complete], [complete, incomplete, incomplete]):
        result = aggregate_attempt_outcomes(snapshots)
        assert result["independent_outcomes"]["conflicted"] == 1
        assert result["independent_incomplete_attempts"] == 1
        assert result["verified"] == result["gap_review_candidates"] == 0


def test_foreign_repository_attempt_records_are_not_bound():
    """F01: matching PR, head and attempt cannot override repository identity."""
    foreign = "another-owner/another-repo"
    cases = [
        ("selection", {"selections": [selection(
            no_match_observation(), repository=foreign)]}, "selection", "wrong-identity"),
        ("verdict", {"verdicts": [verdict(repository=foreign)]},
         "independent_outcome", "wrong-identity"),
        ("receipt", {"receipts": [receipt("applied", repository=foreign)]},
         "reported_use", "none"),
    ]
    for name, inputs, field, expected in cases:
        record = project_attempt_outcome(KEY, **inputs)
        assert record[field]["state"] == expected, name
        assert record["authority_created"] is False


def test_foreign_repository_inside_consumed_selection_is_rejected():
    """F03: correct outer binding cannot authenticate a foreign inner result."""
    observation = selected_observation()
    foreign_result = {**observation.result,
                      "repository": "another-owner/another-repo"}
    foreign_observation = replace(observation, result=foreign_result)

    record = project_attempt_outcome(
        KEY,
        selections=[selection(foreign_observation)],
        verdicts=[verdict()],
    )

    assert record["selection"]["state"] == "wrong-identity"
    assert record["delivery"]["state"] == "not-applicable"
    assert record["independent_outcome"]["state"] == "unavailable"
    assert record["gap_review_candidate"] is None
    assert record["authority_created"] is False
