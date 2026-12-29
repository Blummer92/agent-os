"""From QA's regression evidence to one dormant lesson, with nobody handling it.

The rig is the offline assignment replay. The reviewer is a fake, and GitHub and
Notion are simulated; passing this file proves nothing about a deployed host.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import lesson_review as review
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from scripts.agent_os_notion_lessons_write import protected_publisher, publication_ports
import test_ckr6_assignment_learning_replay as replay
from test_ckr6_assignment_learning_replay import (  # noqa: F401
    FINDING, HEAD_REF, assignment, protected, repo, world, _drive_to_published_b,
)
from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID

TEST = "tests/test_lease.py::test_later_check"
STATEMENT = {
    "lesson_summary": FINDING["lesson_summary"], "what_happened": FINDING["what_happened"],
    "root_cause": FINDING["root_cause_or_diagnosis"], "what_to_do_next_time": FINDING["what_to_do_next_time"],
    "guardrail": FINDING["guardrail"], "area": "Testing",
    "supporting_cases": replay.METADATA["Supporting Cases"].split("; "),
    "positive_tasks": [
        {"task": "Review duplicate claim checks", "keywords": ["dispatch lease readback checked twice around a claim"]},
        {"task": "A claim passes its first check and fails later",
         "keywords": ["a dispatch lease readback is checked twice around the claim"]}],
    "hard_negative_tasks": [
        {"task": "Review a read-only report", "keywords": ["display-only lease history"]},
        {"task": "Rename a report column", "keywords": ["report column wording"]}],
}
ORDINARY_PASS = {
    "signal": "ordinary-pass", "failure_signature": "independent-qa-pass", "ecosystem": "python",
    "capability_kind": "full-test-suite", "severity": "low", "owner_agent": "independent-qa-workflow",
    "lesson_summary": "Independent QA verdict: pass.", "what_happened": "The full test suite ran.",
    "reusable_rule_proven": False,
}


class Reviewed(replay.Assignment):
    """The same assignment, with the QA lane's real kind of finding and the repository's own ports."""

    def __init__(self, world, tmp_path, provider, *, monkeypatch, proven=True, answer=None):
        self.prompts, self.proven, self.monkeypatch = [], proven, monkeypatch
        self.answer = {"reusable": True, "test": TEST, **STATEMENT} if answer is None else answer
        self.policy = tmp_path.parent / (tmp_path.name + "-policy")
        self.policy.mkdir(mode=0o700)
        self.grant()
        super().__init__(world, tmp_path, provider, finding=ORDINARY_PASS)

    def grant(self, **changes):
        path = self.policy / "policy.json"
        path.write_text(json.dumps({
            "schema": publication_ports.SCHEMA, "policy_revision": "policy-r1", "source_id": SOURCE_ID,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "reviewers": ["automatic:fake-model"], **changes}))
        path.chmod(0o600)
        self.monkeypatch.setenv(publication_ports.POLICY_ENV, str(path))

    def observe_qa_at(self, head):
        super().observe_qa_at(head)
        if self.proven:
            refs = self.qa["assessment"]["finding_candidate"]["evidence_refs"]
            refs.append(review.regression_ref(refs[0], TEST))

    def _trusted_host(self):
        service, self.github, _ = replay.trusted.build(self.tmp_path)
        service.transport = SimpleNamespace(
            read_pull=lambda _: {"base": {"sha": "c" * 40}},
            read_base_comparison=lambda *_: {"files": [{
                "filename": "tests/test_lease.py", "status": "added", "patch": "+def test_later_check():\n+    pass\n"}]})
        self.journal = FileTaskRequestJournal(service.config.journal_dir, task_id="learning-staging")

        def answer(_outcome, prompt):
            self.prompts.append(prompt)
            return json.dumps(self.answer)

        return service.host(
            read_verified_learning_outcome=self.read_qa,
            read_verified_learning_head=lambda pr, sha: self.world.host.verify_coding_head(pr, sha)[0],
            read_existing_lessons=lambda: self.existing,
            load_lesson_reviewer=lambda: review.LessonReviewer("automatic:fake-model", answer, ("Testing",), True))

    def publish(self):
        return protected_publisher.run_protected_publisher(**publication_ports.load_publication_ports())

    def complete(self):
        _drive_to_published_b(self.world)
        self.deliver_signed_qa()
        return self.reconcile()


@pytest.fixture(autouse=True)
def independent_collector(monkeypatch):
    """These tests cover the route as it works once a trusted collector exists. It ships switched off."""
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", True)


@pytest.fixture
def reviewed(assignment, monkeypatch):  # noqa: F811
    return lambda **changes: assignment(Reviewed, monkeypatch=monkeypatch, **changes)


def test_a_proven_fix_becomes_exactly_one_dormant_lesson_without_anyone_handling_it(reviewed):
    run = reviewed()
    assert run.complete() == ("awaiting-governed-merge", "learning-proposal-staged")
    assert run.writes() == (0, 0)
    assert run.publish() == "learning-recovery-scan-complete" and run.writes() == (1, 1)
    (receipt,) = run.receipts()
    assert receipt["publication_disposition"] == "observed-persisted" and receipt["activation_authorized"] is False
    for _ in range(2):
        run.restart()
        assert run.reconcile() == ("awaiting-governed-merge", "learning-event-already-staged")
        run.publish()
    assert run.writes() == (1, 1) and len(run.prompts) == 1


@pytest.mark.parametrize("changes", [
    {"proven": False}, {"answer": {"reusable": False}},
])
def test_no_evidence_or_no_rule_publishes_nothing(reviewed, changes):
    run = reviewed(**changes)
    assert run.complete() == ("awaiting-governed-merge", "learning-outcome-recorded")
    run.publish()
    assert run.writes() == (0, 0) and len(run.prompts) == (0 if "proven" in changes else 1)


@pytest.mark.parametrize("grant", [
    {"policy_revision": "policy-r2"}, {"reviewers": ["manual"]}, {"expires_at": "2026-01-01T00:00:00+00:00"},
    {"source_id": "c" * 8 + "-cccc-cccc-cccc-" + "c" * 12},
])
def test_without_a_current_standing_grant_nothing_is_written(reviewed, grant):
    run = reviewed()
    run.complete()
    run.grant(**grant)
    assert run.publish() != "learning-recovery-scan-complete" and run.writes() == (0, 0)
    run.grant()
    assert run.publish() == "learning-recovery-scan-complete" and run.writes() == (1, 1)


def test_reviewed_cases_that_do_not_discriminate_are_refused(reviewed):
    answer = deepcopy({"reusable": True, "test": TEST, **STATEMENT})
    answer["hard_negative_tasks"][0]["keywords"] = ["dispatch lease readback is checked twice around a claim"]
    run = reviewed(answer=answer)
    run.complete()
    run.publish()
    assert run.writes() == (0, 0)


def test_a_model_review_of_unproven_evidence_is_never_published(reviewed, monkeypatch):
    """Even a record staged earlier: the publisher checks for itself."""
    run = reviewed()
    assert run.complete() == ("awaiting-governed-merge", "learning-proposal-staged")
    monkeypatch.setattr(review, "INDEPENDENT_REGRESSION_EVIDENCE", False)
    run.publish()
    assert run.writes() == (0, 0)
