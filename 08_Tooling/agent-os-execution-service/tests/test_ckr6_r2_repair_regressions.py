"""R2 repair regressions for PR #4514 findings F-03/F-04/F-05/F-13.

Each test fails on dc4211a1 and pins the fail-closed repair. Reviewers and
transports are fakes; nothing is called, published, or activated.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service import lesson_learning_loop as loop
from agent_os_execution_service.ckr6_production import lesson_review as review
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.learning import (
    EngineeringLearningIntake, VerifiedEngineeringOutcome,
)
from agent_os_execution_service.lesson_learning_metrics import (
    derive_lesson_metrics, verified_lesson_application_events,
)
from test_3973_multi_source_receipts import _comment, receipt, sufficient_result
from test_ckr6_lesson_review import BASE, HEAD, HEAD_REF, KEY, STATEMENT, TEST, Change, Fake, outcome


# --------------------------------------------------------------------- F-03
def _conflict_comments(order):
    ckr6 = bridge.serialize_ckr6_result_comment(sufficient_result(3971), request_comment_id=500)
    bodies = {
        "applied": loop.serialize_receipt_comment(receipt()),
        "skipped": loop.serialize_receipt_comment(receipt(
            disposition="skipped", reason_code="not-relevant-to-task",
            decision="Lesson was not applied.")),
    }
    return {3971: [_comment(501, ckr6)] + [_comment(502 + i, bodies[name])
                                           for i, name in enumerate(order)]}


@pytest.mark.parametrize("order", [("applied", "skipped"), ("skipped", "applied"),
                                   ("applied", "applied", "skipped"),
                                   ("skipped", "applied", "applied")])
def test_f03_conflicting_receipts_emit_no_event_in_any_order(order):
    comments = _conflict_comments(order)
    assert verified_lesson_application_events(comments) == ()
    receipts = derive_lesson_metrics(comments)["receipts"]
    assert receipts["conflicting"] == 1
    assert receipts["applied"] == {} and receipts["skipped"] == {}
    assert receipts["valid"] == 0


# --------------------------------------------------------------------- F-04
def _standalone_outcome():
    candidate = {
        "source_reference": HEAD_REF, "signal": "substantive-review-finding",
        "failure_signature": "dispatch-checkpoint-availability", "ecosystem": "agent-os",
        "capability_kind": "dispatch-evidence",
        "lesson_summary": "Keep independent readback checks",
        "what_happened": "The later readback refused after the first reported success.",
        "severity": "medium", "owner_agent": "Coder",
        "evidence_refs": [HEAD_REF, review.regression_ref(HEAD_REF, TEST)],
        "reusable_rule_proven": True,
        "what_to_do_next_time": "Deduplicate mapping but retain the two checks.",
        "guardrail": "Exercise positive initial readback followed by a failed later check.",
        "root_cause_or_diagnosis": "The lease may change between observations."}
    return VerifiedEngineeringOutcome(
        "task-1", "Blummer92/agent-os", 4026, 4255, HEAD, "independent-qa:1.1:2",
        candidate, qa_verdict="pass", qa_evidence_id="qa-run:1.1:2")


_META = TrustedTaskMetadata(task_id="task-1", repository="Blummer92/agent-os",
                            linked_issue_numbers=(4026,), task_reference="Fix a scheduler test")


def _intake(review_rule, *, read_staged=None):
    staged = {}
    intake = EngineeringLearningIntake(
        read_verified=lambda _: _standalone_outcome(),
        stage_once=lambda k, p: staged.setdefault(k, p) is p,
        read_existing_lessons=lambda: ([], True), review_rule=review_rule,
        read_staged=read_staged)
    return intake, staged


@pytest.mark.parametrize("review_rule,label", [
    (lambda o, k: {"state": "declined", "reviewer": "manual", "prompt_sha256": "0" * 64},
     "no-lesson-warranted"),
    (lambda o, k: None, "hold"),  # installed reviewer, absent review (mode none / no evidence)
    (lambda o, k: {"state": "held", "reason": "review-evidence-insufficient"}, "hold"),
    (lambda o, k: {"state": "something-else"}, "hold"),
])
def test_f04_non_accepted_review_never_stages_standalone_candidate(review_rule, label):
    intake, staged = _intake(review_rule)
    assert intake.after_task(_META) == "learning-outcome-recorded"
    (record,) = staged.values()
    assert record["outcome"]["lesson_proposal"] is None
    assert record["decision"]["label"] == label


def test_f04_replay_without_stored_review_reasks_reviewer():
    calls = []

    def review_rule(o, k):
        calls.append(k)
        return {"state": "declined", "reviewer": "manual", "prompt_sha256": "0" * 64}

    # A staged record from before review existed carries no rule_review; the
    # reviewer must be asked rather than re-entering the unreviewed path.
    intake, staged = _intake(review_rule, read_staged=lambda k: {"outcome": {}})
    intake.after_task(_META)
    assert len(calls) == 1


# --------------------------------------------------------------------- F-05
def test_f05_manual_reviewer_is_held_while_evidence_is_not_independent(monkeypatch):
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", False)
    manual = review.LessonReviewer("manual", lambda o, p: json.dumps(STATEMENT),
                                   ("Testing",), False)
    change = Change()
    record = review.RuleReview(lambda: manual, change, lambda _: 1 / 0)(outcome(), KEY)
    assert record == {"state": "held", "reason": "regression-evidence-not-independent"}
    assert change.reads == []


def test_f05_accepted_review_records_the_base_it_read(monkeypatch):
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
    record = review.RuleReview(
        lambda: review.LessonReviewer("automatic:fake", Fake(), ("Testing",), True),
        Change(), lambda _: "claimed")(outcome(), KEY)
    assert record["state"] == "accepted" and record["base_sha"] == BASE


def test_f05_retargeted_base_against_bound_outcome_is_held_unasked(monkeypatch):
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
    fake, change = Fake(), Change()
    bound = replace(outcome(), base_sha=BASE)
    change.read_pull = lambda number: {"number": number, "base": {"sha": "c" * 40}}
    record = review.RuleReview(
        lambda: review.LessonReviewer("automatic:fake", fake, ("Testing",), True),
        change, lambda _: "claimed")(bound, KEY)
    assert record["state"] == "held" and record["reason"] == "review-base-changed"
    assert fake.prompts == [] and change.reads == []


def test_f05_base_moving_during_review_is_not_accepted(monkeypatch):
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
    change = Change()
    bases = iter([BASE, "c" * 40])
    change.read_pull = lambda number: {"number": number, "base": {"sha": next(bases)}}
    record = review.RuleReview(
        lambda: review.LessonReviewer("automatic:fake", Fake(), ("Testing",), True),
        change, lambda _: "claimed")(outcome(), KEY)
    assert record["state"] == "held" and record["reason"] == "review-base-changed"


def test_f05_reviewed_candidate_rejects_a_record_for_another_base(monkeypatch):
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
    record = review.RuleReview(
        lambda: review.LessonReviewer("automatic:fake", Fake(), ("Testing",), True),
        Change(), lambda _: "claimed")(outcome(), KEY)
    with pytest.raises(ValueError, match="^rule-review-invalid$"):
        review.reviewed_candidate(replace(outcome(), base_sha="c" * 40), record)


def test_f05_tests_in_does_not_cross_product_class_and_module_def():
    patch = "+class TestAdd:\n+    pass\n+\n+def test_adds():\n+    assert add(2, 3) == 5\n"
    files = [{"filename": "tests/test_calc.py", "status": "modified", "patch": patch}]
    proven = frozenset({review.regression_ref(HEAD_REF, TEST)})
    assert review._tests_in(files, HEAD_REF, proven) == {}
    # The same def indented inside the class is the proven test.
    nested = "+class TestAdd:\n+    def test_adds(self):\n+        assert add(2, 3) == 5\n"
    files[0]["patch"] = nested
    assert review._tests_in(files, HEAD_REF, proven) == {TEST: review.regression_ref(HEAD_REF, TEST)}


# --------------------------------------------------------------------- F-13
def test_f13_slot_gap_does_not_bypass_spacing(tmp_path):
    now = [datetime(2026, 12, 28, tzinfo=timezone.utc)]
    journal = FileTaskRequestJournal(str(tmp_path / "journal"), task_id="learning-staging",
                                     clock=lambda: now[0])
    assert journal.claim_rule_review(KEY) == "claimed"
    now[0] += timedelta(hours=1)
    assert journal.claim_rule_review(KEY) == "claimed"
    slots = sorted((tmp_path / "journal").glob("rule-review-*.json"))
    slots[0].unlink()
    now[0] += timedelta(minutes=1)
    assert journal.claim_rule_review(KEY) == "wait"


def test_f13_unknown_slot_version_refuses_the_claim(tmp_path):
    journal = FileTaskRequestJournal(str(tmp_path / "journal"), task_id="learning-staging")
    assert journal.claim_rule_review(KEY) == "claimed"
    (slot,) = (tmp_path / "journal").glob("rule-review-*.json")
    value = json.loads(slot.read_text())
    value["version"] = 999
    slot.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")))
    with pytest.raises(Exception, match="^journal-entry-corrupt$"):
        journal.claim_rule_review(KEY)


@pytest.mark.parametrize("exc", [review.ReviewUnavailable(),
                                 review.ReviewUnavailable("bad\nreason: private provider text!!")])
def test_f13_bare_or_unsanitized_review_reason_fails_closed_finite(exc):
    def raiser(o, k):
        raise exc

    intake, staged = _intake(raiser)
    status = intake.after_task(_META)
    assert status == "learning-review-unavailable:review-unavailable"
    assert staged == {}
