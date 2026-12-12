"""The CKR5 learning direction on the Scheduler route: decision labels, trusted catalogue, durable staging.

Everything here is offline. A *candidate* is not a published lesson, publication stays default-off and owner
activation is owner-only. The lifecycle test labels its publication and activation steps as SIMULATIONS.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_os_execution_service.ckr6_production.learning import (
    HOLD, LINK_EXISTING_LESSON, NEW_LESSON_CANDIDATE, NO_LESSON_WARRANTED, REVISE_EXISTING_LESSON,
    EngineeringLearningIntake, VerifiedEngineeringOutcome, lesson_decision,
)
from agent_os_execution_service.ckr6_task_start import TaskStartObservation
from test_ckr6_trusted_host import (  # noqa: F401  (existing fixtures reused, not copied)
    _complete_no_match_observation, _learning_outcome, build, meta,
)

REPO = "Blummer92/agent-os"
REVISION = "2026-12-01T00:00:00.000Z"


def existing_from(outcome, *, lesson_id="LL-7", extra_refs=(), **overrides):
    """The existing-lesson summary a trusted catalogue read would return for ``outcome``'s own guidance."""
    c = outcome.candidate
    summary = {
        "lesson_id": lesson_id, "source_revision": REVISION, "title": c["lesson_summary"],
        "what_to_do_next_time": c["what_to_do_next_time"], "guardrail": c["guardrail"],
        "canonical_github_refs": [f"https://github.com/{REPO}/issues/{outcome.issue_number}",
                                  f"https://github.com/{REPO}/pull/{outcome.pr_number}", *extra_refs],
    }
    summary.update(overrides)
    return summary


def staged(service):
    files = sorted(Path(service.config.journal_dir).glob("learning-*.json"))
    return [json.loads(f.read_text())["payload"] for f in files]


def run_qa(tmp_path, *, outcome=None, existing=None, dispatch=None,
           head_verifier=None, **kw):
    service, sim, _ = build(tmp_path)
    outcome = outcome or _learning_outcome()
    publish = None if dispatch is None else (lambda key, read: dispatch(key, read))
    if head_verifier is None and "trusted_head_proof" in kw:
        # Synthetic, independently supplied positive proof for local contract
        # testing only. Production MUST install a trusted live readback port.
        head_verifier = lambda _pr, _sha: kw["trusted_head_proof"]
    host = service.host(
        read_verified_learning_outcome=lambda _: outcome, publish_learning_event=publish,
        read_verified_learning_head=head_verifier,
        **({} if existing is None else {"read_existing_lessons": existing}))
    return service, sim, host, host.after_verified_qa(meta(), **kw)


# --------------------------------------------------------------------------------------- the decision
def test_novel_verified_failure_with_a_trusted_complete_catalogue_is_a_staged_new_candidate(tmp_path):
    woken = []
    service, sim, host, status = run_qa(tmp_path, existing=lambda: ([], True),
                                        dispatch=lambda key, read: woken.append(key) or "learning-publication-queued")
    (record,) = staged(service)
    assert status == "learning-publication-queued" and len(woken) == 1
    assert record["decision"]["label"] == NEW_LESSON_CANDIDATE
    assert record["publication_authorized"] is False and record["activation_authorized"] is False
    assert record["outcome"]["lesson_proposal"]["owner_activation_required"] == ["Status", "Surface Before Work?"]
    assert sim.posts == 0, "staging a candidate performs no Notion or GitHub write"


def test_a_single_incident_does_not_claim_validation_across_cases(tmp_path):
    service, _, _, _ = run_qa(tmp_path, existing=lambda: ([], True))
    (record,) = staged(service)
    proposal = record["outcome"]["lesson_proposal"]
    assert proposal["proposed_recurrence_count"] == 1 and proposal["operation"] == "create"
    assert proposal["surface_before_work_recommendation"] is False
    assert "validated across" not in json.dumps(record)


def test_existing_identical_lesson_is_linked_not_republished(tmp_path):
    outcome = _learning_outcome()
    woken = []
    service, _, _, status = run_qa(
        tmp_path, outcome=outcome, existing=lambda: ([existing_from(outcome)], True),
        dispatch=lambda key, read: woken.append(key) or "learning-publication-queued")
    (record,) = staged(service)
    assert record["decision"]["label"] == LINK_EXISTING_LESSON
    assert record["decision"]["matched_lesson_id"] == "LL-7" and record["decision"]["expected_revision"] == REVISION
    assert woken == [] and status == "learning-proposal-staged"


def test_same_guidance_with_new_evidence_revises_the_existing_lesson_without_publishing(tmp_path):
    outcome = _learning_outcome()
    other = "https://github.com/Blummer92/agent-os/pull/1"
    summary = existing_from(outcome, canonical_github_refs=[other])
    woken = []
    service, _, _, _ = run_qa(tmp_path, outcome=outcome, existing=lambda: ([summary], True),
                              dispatch=lambda key, read: woken.append(key) or "learning-publication-queued")
    (record,) = staged(service)
    assert record["decision"]["label"] == REVISE_EXISTING_LESSON
    assert record["decision"]["matched_lesson_id"] == "LL-7"
    assert woken == []


def test_ordinary_task_with_no_reusable_rule_warrants_no_lesson_but_keeps_the_gap(tmp_path):
    base = _learning_outcome()
    ordinary = replace(base, candidate={**base.candidate, "reusable_rule_proven": False}, issue_start_observation=_complete_no_match_observation())
    woken = []
    service, _, _, status = run_qa(tmp_path, outcome=ordinary, existing=lambda: ([], True),
                                   dispatch=lambda key, read: woken.append(key) or "learning-publication-queued")
    (record,) = staged(service)
    assert record["decision"]["label"] == NO_LESSON_WARRANTED
    assert record["outcome"]["lesson_proposal"] is None
    assert record["knowledge_gap"]["selection_basis"] == "no-relevant-signal"
    assert woken == [] and status == "learning-outcome-recorded"


@pytest.mark.parametrize("patch", [
    {"root_cause_or_diagnosis": ""},
    {"what_to_do_next_time": "Be careful.", "guardrail": "Be careful."},
])
def test_weak_evidence_is_held_not_published(tmp_path, patch):
    base = _learning_outcome()
    weak = replace(base, candidate={**base.candidate, **patch})
    woken = []
    service, _, _, _ = run_qa(tmp_path, outcome=weak, existing=lambda: ([], True),
                              dispatch=lambda key, read: woken.append(key) or "learning-publication-queued")
    for record in staged(service):
        assert record["decision"]["label"] != NEW_LESSON_CANDIDATE
    assert woken == []


# ------------------------------------------------------------- the producer cannot assert catalogue facts
def test_producer_asserted_complete_empty_catalogue_is_stripped_and_held(tmp_path):
    base = _learning_outcome()
    forged = replace(base, candidate={**base.candidate, "existing_lessons": [], "existing_set_complete": True})
    woken = []
    service, _, _, _ = run_qa(
        tmp_path, outcome=forged,
        # Production now installs its canonical reader by default. Simulate
        # an independently incomplete trusted read, never a producer claim.
        existing=lambda: ([], False),
        dispatch=lambda key, read: woken.append(key) or "learning-publication-queued",
    )
    (record,) = staged(service)
    review = record["outcome"]["lesson_proposal"]["publication_review"]
    assert review["verdict"] == "human-review" and "existing-set-incomplete" in review["reason_codes"]
    assert record["decision"]["label"] == HOLD and woken == []


def test_producer_cannot_hide_a_duplicate_by_omitting_the_existing_lesson(tmp_path):
    outcome = _learning_outcome()
    forged = replace(outcome, candidate={**outcome.candidate, "existing_lessons": [], "existing_set_complete": True})
    service, _, _, _ = run_qa(tmp_path, outcome=forged, existing=lambda: ([existing_from(outcome)], True))
    (record,) = staged(service)
    assert record["decision"]["label"] == LINK_EXISTING_LESSON


@pytest.mark.parametrize("port", [lambda: ([], False), lambda: ([], "yes"), lambda: ("x", True)])
def test_an_incomplete_or_malformed_catalogue_read_holds(tmp_path, port):
    service, _, _, _ = run_qa(tmp_path, existing=port)
    (record,) = staged(service)
    assert record["decision"]["label"] == HOLD


def test_lesson_decision_is_a_finite_pure_label():
    assert lesson_decision({"status": "non-reusable", "lesson_proposal": None})["label"] == NO_LESSON_WARRANTED
    assert lesson_decision({"status": "insufficient-evidence", "lesson_proposal": None})["label"] == HOLD
    assert lesson_decision({"status": "manual-review", "lesson_proposal": None})["label"] == HOLD
    assert lesson_decision({"status": "reusable-new", "lesson_proposal": {
        "operation": "create", "catalog_ready": True,
        "publication_review": {"verdict": "no-lexical-match"}}})["label"] == NEW_LESSON_CANDIDATE
    assert lesson_decision({"status": "reusable-new", "lesson_proposal": {
        "operation": "create", "catalog_ready": True}})["label"] == HOLD, "no review verdict is never a new candidate"


# --------------------------------------------------------------------------- durability and idempotence
def test_repeated_qa_delivery_and_restart_stage_exactly_one_record(tmp_path):
    service, _, host, first = run_qa(tmp_path, existing=lambda: ([], True))
    assert first == "learning-proposal-staged"
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    restarted = service.host(read_verified_learning_outcome=lambda _: _learning_outcome(),
                             read_existing_lessons=lambda: ([], True))
    assert restarted.after_verified_qa(meta()) == "learning-event-already-staged"
    assert len(staged(service)) == 1


def test_publication_disabled_stages_and_never_reports_published(tmp_path):
    service, sim, host, status = run_qa(tmp_path, existing=lambda: ([], True))  # no publisher installed
    assert status == "learning-proposal-staged"
    assert not status.endswith("verified") and sim.posts == 0
    (record,) = staged(service)
    assert record["publication_authorized"] is False


def test_publisher_failure_leaves_one_recoverable_stage_and_no_repeat_write(tmp_path):
    calls = []

    def flaky(key, read):
        calls.append(key)
        raise RuntimeError("provider down")
    service, _, host, status = run_qa(tmp_path, existing=lambda: ([], True), dispatch=flaky)
    assert status in ("learning-publication-unconfirmed", "learning-handoff-unavailable")
    assert len(staged(service)) == 1 and len(calls) == 1


def test_worker_reported_qa_is_not_evidence(tmp_path):
    service, sim, _ = build(tmp_path)
    fake = {"assignment_id": "task-1", "candidate": _learning_outcome().candidate}
    host = service.host(read_verified_learning_outcome=lambda _: fake)
    assert host.after_verified_qa(meta()) == "learning-evidence-binding-invalid"
    assert staged(service) == [] and sim.posts == 0


# --------------------------------------------------------- no-match observation on the Scheduler route
def test_scheduler_route_no_match_observation_is_recorded_as_a_gap(tmp_path):
    service, _, host, status = run_qa(tmp_path, existing=lambda: ([], True),
                                      trusted_no_match=_complete_no_match_observation())
    (record,) = staged(service)
    assert record["knowledge_gap"] == {"selection_basis": "no-relevant-signal", "request_comment_id": 337}
    assert record["decision"]["label"] == NEW_LESSON_CANDIDATE, "a gap is context, never the reason for a lesson"


def _direct_no_lesson_proof(**updates):
    from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateReceipt
    values = dict(
        repository=REPO, issue_number=4026, pr_number=4255,
        head_sha="a" * 40, producer_run_id="123",
        receipt_digest="b" * 64, result_digest="c" * 64,
        status="not-needed", task_approval_id="owner-approval",
        selection=(), selected_lesson_ids=(),
    )
    values.update(updates)
    return AggregateReceipt(**values)


def test_autonomous_verified_no_lesson_is_staged_for_qa_review_not_published(tmp_path):
    service, sim, host, status = run_qa(
        tmp_path, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(),
    )
    assert status == "learning-proposal-staged"
    (record,) = staged(service)
    assert record["knowledge_gap"] == {
        "selection_basis": "verified-zero-selection",
        "head_sha": "a" * 40, "receipt_digest": "b" * 64,
    }
    assert record["decision"]["label"] == NEW_LESSON_CANDIDATE
    assert record["publication_authorized"] is False
    assert record["activation_authorized"] is False
    # Exactly the same authenticated QA event is recovered after losing
    # the active live-head proof, rather than losing its original gap marker.
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert staged(service) == [record]
    assert sim.posts == 0


def test_autonomous_verified_no_lesson_may_warrant_no_new_lesson(tmp_path):
    base = _learning_outcome()
    ordinary = replace(base, candidate={**base.candidate, "reusable_rule_proven": False})
    service, sim, host, status = run_qa(
        tmp_path, outcome=ordinary, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(),
    )
    assert status == "learning-outcome-recorded"
    (record,) = staged(service)
    assert record["knowledge_gap"]["selection_basis"] == "verified-zero-selection"
    assert record["decision"]["label"] == NO_LESSON_WARRANTED
    assert record["outcome"]["lesson_proposal"] is None
    assert record["publication_authorized"] is False
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert sim.posts == 0


@pytest.mark.parametrize("change", [
    {"repository": "other/repository"},
    {"issue_number": 1},
    {"pr_number": 9999},
    {"head_sha": "e" * 40},
    {"status": "sufficient"},
    {"receipt_digest": "not-a-digest"},
    {"result_digest": "not-a-digest"},
    {"producer_run_id": "not-an-id"},
    {"selected_lesson_ids": ("LL-1",)},
    {"selection": (("LL-1", "r", "digest"),)},
])
def test_autonomous_no_lesson_evidence_misbinding_cannot_stage(tmp_path, change):
    service, sim, _, status = run_qa(
        tmp_path, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(**change),
    )
    assert status == "learning-pr-head-evidence-invalid"
    assert staged(service) == []
    assert sim.posts == 0


def test_both_valid_issue_start_and_pr_head_no_match_are_preserved(tmp_path):
    """Two distinct verified no-lesson observations are not a conflict."""
    outcome = replace(
        _learning_outcome(), issue_start_observation=_complete_no_match_observation()
    )
    service, sim, host, status = run_qa(
        tmp_path, outcome=outcome, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(),
    )
    assert status == "learning-proposal-staged"
    (record,) = staged(service)
    assert record["knowledge_gap"] == {
        "selection_basis": "no-relevant-signal",
        "request_comment_id": 337,
        "pr_head_zero_selection": {
            "head_sha": "a" * 40, "receipt_digest": "b" * 64,
        },
    }
    assert record["publication_authorized"] is False
    assert record["activation_authorized"] is False
    # A replay without a live current-head proof must preserve the whole
    # existing event, not stage a competing result.
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert staged(service) == [record]
    assert sim.posts == 0


def test_valid_zero_selection_cannot_stage_without_protected_verifier(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host(
        read_verified_learning_outcome=lambda _: _learning_outcome(),
        read_existing_lessons=lambda: ([], True),
    )
    assert host.after_verified_qa(
        meta(), trusted_head_proof=_direct_no_lesson_proof()
    ) == "learning-pr-head-verifier-unavailable"
    assert staged(service) == []
    assert sim.posts == 0


def test_disagreeing_or_unavailable_current_head_verifier_blocks(tmp_path):
    for i, verifier in enumerate((
        lambda _pr, _sha: _direct_no_lesson_proof(receipt_digest="f" * 64),
        lambda _pr, _sha: None,
        lambda _pr, _sha: (_ for _ in ()).throw(RuntimeError("unavailable")),
    )):
        folder = tmp_path / str(i)
        folder.mkdir()
        service, sim, _, status = run_qa(
            folder, existing=lambda: ([], True),
            trusted_head_proof=_direct_no_lesson_proof(),
            head_verifier=verifier,
        )
        assert status in (
            "learning-pr-head-evidence-invalid", "learning-pr-head-evidence-unavailable"
        )
        assert staged(service) == []
        assert sim.posts == 0


def test_dual_no_match_rejects_conflicting_replay(tmp_path):
    outcome = replace(
        _learning_outcome(), issue_start_observation=_complete_no_match_observation()
    )
    service, _, _, first = run_qa(
        tmp_path, outcome=outcome, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(),
    )
    assert first == "learning-proposal-staged"
    changed = service.host(
        read_verified_learning_outcome=lambda _: replace(
            outcome, issue_start_observation=None
        ),
        read_existing_lessons=lambda: ([], True),
    )
    # The same event identity cannot lose its initial no-match evidence.
    assert changed.after_verified_qa(meta()) == "learning-stage-conflict"
    assert len(staged(service)) == 1


def test_staged_autonomous_gap_conflict_does_not_rewrite_decision(tmp_path):
    service, _, host, status = run_qa(
        tmp_path, existing=lambda: ([], True),
        trusted_head_proof=_direct_no_lesson_proof(),
    )
    assert status == "learning-proposal-staged"
    first = staged(service)
    outcome = replace(_learning_outcome(), candidate={
        **_learning_outcome().candidate, "what_to_do_next_time": "Different proposed rule."})
    # Same stable event ID, different content: exact staging conflict, not
    # a new request/lesson.
    changed = service.host(
        read_verified_learning_outcome=lambda _: outcome,
        read_existing_lessons=lambda: ([], True))
    assert changed.after_verified_qa(meta()) == "learning-stage-conflict"
    assert staged(service) == first


def test_forged_or_foreign_no_match_observation_is_refused(tmp_path):
    good = _complete_no_match_observation()
    wrong_issue = TaskStartObservation("result-consumed", 337, {**good.result, "issue_number": 1})
    wrong_repo = TaskStartObservation("result-consumed", 337, {**good.result, "repository": "other/repo"})
    authorizing = TaskStartObservation("result-consumed", 337, {**good.result,
                                                                "substantial_hypothesis_admissible": True})
    for index, bad in enumerate((wrong_issue, wrong_repo, authorizing, "not-an-observation")):
        (tmp_path / str(index)).mkdir()
        service, sim, host, status = run_qa(tmp_path / str(index), existing=lambda: ([], True),
                                            trusted_no_match=bad)
        assert status == "learning-preflight-binding-invalid", bad
        assert staged(service) == [] and sim.posts == 0
