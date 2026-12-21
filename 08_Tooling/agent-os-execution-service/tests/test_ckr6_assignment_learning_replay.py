"""One assignment from owner approval to a verified dormant lesson, replayed offline.

Real components: the autonomy service and its SQLite stores, the Scheduler claim
and settled task, the signed QA producer, store and reader, assignment
completion, the trusted host and CKR5 intake, the private journal, the protected
publisher, and the Notion writer with its reservation, readback and receipt.

Only the outside world is simulated: GitHub, the coding worker, Notion's HTTP
endpoint, and the deployment's independent reviewer, policy and grant providers.
Passing this file proves nothing about a deployed host.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.qa_producer import ProtectedQARecordStore
from scripts.agent_os_notion_lessons_write import protected_publisher, writer
from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest
from scripts.agent_os_notion_lessons_write.create_reservation import title_reservation_ref
from scripts.agent_os_notion_lessons_write.learning_connection import VerifiedNovelQualification
import test_ckr6_qa_producer as qa
import test_ckr6_trusted_host as trusted
from test_ckr6_autonomous_e2e import (  # noqa: F401  (fixtures and helpers reused, not copied)
    A, B, ISSUE, MAIN, PR, REPO, _completion_world, _drive_to_published_b, _terminal_lines, world,
)
from test_ckr6_learning_lifecycle import existing_from
from tests.agent_os_notion_lessons_write import test_protected_publisher_repair as publication
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import repo  # noqa: F401
from tests.agent_os_notion_lessons_write.test_protected_publisher_repair import protected  # noqa: F401
from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID

ASSIGNMENT = "task-4254-direct"
SOURCE = f"https://github.com/{REPO}/issues/{ISSUE}"
HEAD_REF = f"https://github.com/{REPO}/pull/{PR}/commits/{B}"
FINDING = {
    "source_reference": HEAD_REF, "signal": "substantive-review-finding",
    "failure_signature": "dispatch-checkpoint-availability", "ecosystem": "python",
    "capability_kind": "dispatch-evidence",
    "lesson_summary": "Keep both lease readback checks when deduplicating dispatch evidence",
    "what_happened": "The later lease readback refused after the first one had reported success.",
    "severity": "medium", "owner_agent": "Coder", "evidence_refs": [HEAD_REF],
    "reusable_rule_proven": True,
    "what_to_do_next_time": "Deduplicate the mapping but retain both lease readback checks.",
    "guardrail": "Exercise a positive first lease readback followed by a failed later check.",
    "root_cause_or_diagnosis": "The lease can change between two observations.",
}
# Supplied by the independent reviewer, never by CKR5 or the worker.
METADATA = {
    "Area": "Testing",
    "Supporting Cases": ("Apply when a dispatch lease readback is checked twice around a claim; "
                         "Do not apply to display-only lease history"),
}
LESSON = {
    "Lesson Learned": FINDING["lesson_summary"],
    "What Happened": f"{FINDING['what_happened']} Diagnosis: {FINDING['root_cause_or_diagnosis']}",
    "What To Do Next Time": FINDING["what_to_do_next_time"],
    "Guardrail": FINDING["guardrail"],
    "Learning Type": "QA feedback", "Source Link": SOURCE, **METADATA,
}


class NotionAndReservations(publication.Transport):
    """The existing durable provider model, expecting this assignment's lesson."""

    expected_reservation = title_reservation_ref(LESSON["Lesson Learned"])
    expected_properties = staticmethod(lambda: writer._lesson_properties(LESSON))


def _request(reference, *hints):
    return CodingKnowledgeRequest(
        task_reference=reference, ecosystem_hints=("python",), capability_keywords=hints,
        canonical_rule_refs=(SOURCE,), specialized_knowledge_required=True)


def _qualification(event_key, staged):
    return VerifiedNovelQualification(
        event_key, staged["assignment_id"], staged["repository"], staged["issue_number"],
        staged["pr_number"], staged["head_sha"],
        reviewed_entry_digest(staged["outcome"]["lesson_proposal"]["catalog_entry_draft"]),
        SOURCE_ID, dict(METADATA),
        (_request("Review duplicate claim checks", "qa feedback",
                  "dispatch lease readback checked twice around a claim"),),
        (_request("Review a read-only report", "qa feedback", "display-only lease history"),), True)


class Assignment:
    """Deployment wiring for one assignment; every restart rebuilds the host objects."""

    def __init__(self, world, tmp_path, provider, *, finding=FINDING, verdict="pass", existing=([], True)):
        self.world, self.tmp_path, self.provider = world, tmp_path, provider
        self.existing = existing
        records = tmp_path / "qa"
        records.mkdir(mode=0o700)
        self.qa_store = ProtectedQARecordStore(records / "qa_records.db")
        self.qa_store.bootstrap()
        self.qa = qa.world(verdict)
        self.finding = finding
        self.observe_qa_at(B)
        self.qa["linked_issue"] = ISSUE
        self.read_qa = qa.reader(self.qa_store, self.qa)
        self.coding = _completion_world(world, tmp_path, trusted_host=self._trusted_host(),
                                        read_qa=self.read_qa)

    def finish(self):
        assert len(self.coding.launches) == 1, "learning or publication reran coding"
        self.coding.repository.close()

    def observe_qa_at(self, head):
        """The independent QA run, its assessment and the owner's grant all name one head."""
        binding = dict(assignment_id=ASSIGNMENT, repository=REPO, issue_number=ISSUE,
                       pr_number=PR, head_sha=head)
        evidence = [f"https://github.com/{REPO}/pull/{PR}/commits/{head}"]
        self.qa["authorized"] = binding
        self.qa["assessment"].update(binding, finding_candidate={
            **deepcopy(self.finding), "source_reference": evidence[0], "evidence_refs": evidence})
        self.qa["head"] = self.qa["run"]["head_sha"] = self.qa["job"]["head_sha"] = head

    def _trusted_host(self):
        service, self.github, _ = trusted.build(self.tmp_path)
        self.journal = FileTaskRequestJournal(service.config.journal_dir, task_id="learning-staging")
        return service.host(
            read_verified_learning_outcome=self.read_qa,
            read_verified_learning_head=lambda pr, sha: self.world.host.verify_coding_head(pr, sha)[0],
            read_existing_lessons=lambda: self.existing)

    def restart(self):
        self.world.host = self.world.make_service()
        self.coding.install(self.world.host, self._trusted_host())

    def deliver_signed_qa(self, head=B):
        qa.attest(self.qa_store, self.qa, task_id=ASSIGNMENT, pr_number=PR, head_sha=head)

    def reconcile(self):
        """The one place to see where this assignment stopped."""
        (outcome,) = self.world.host.reconcile()
        return outcome.state, outcome.reason

    def staged(self):
        keys, more = self.journal.staged_learning_page(None)
        assert more is False
        return {key: self.journal.read_staged_learning(key) for key in keys}

    def publish(self, **changed):
        ports = dict(policy_is_current=lambda *_: True, novel_policy_is_current=lambda *_: True,
                     novel_grant_is_current=lambda *_: True,
                     read_novel_qualification=lambda key: _qualification(key, self.staged()[key]))
        return protected_publisher.run_protected_publisher(**{**ports, **changed})

    def receipts(self):
        return [self.provider.receipts.read_staged_learning(key) for key in self.staged()]

    def writes(self):
        """(title reservations, Notion creates) the outside world has ever seen."""
        return self.provider.transport.counts()


@pytest.fixture
def assignment(world, tmp_path, monkeypatch, request):  # noqa: F811
    monkeypatch.setattr(publication, "Transport", NotionAndReservations)
    _, receipts, _, transport = request.getfixturevalue("protected")
    # The host's private state shares this temporary folder; it is not checkout content.
    (tmp_path / ".git" / "info" / "exclude").write_text("/trusted/\n/scheduler/\n/audit/\n/qa/\n/ckr6/\n/worker/\n/state/\n/agent_os_*\n")
    provider = SimpleNamespace(receipts=receipts, transport=transport)
    opened = []

    def start(kind=Assignment, **changes):
        value = kind(world, tmp_path, provider, **changes)
        opened.append(value)
        monkeypatch.setattr(protected_publisher, "JournalReader", lambda *_a, **_kw: value.journal)
        return value

    yield start
    for value in opened:
        value.finish()


def _complete_with_qa(assignment):
    _drive_to_published_b(assignment.world)
    assignment.deliver_signed_qa()
    return assignment.reconcile()


def test_late_signed_qa_resumes_the_assignment_and_publishes_exactly_once(assignment):
    run = assignment()
    _drive_to_published_b(run.world)
    # Coding is settled and QA has not answered: say so, stage nothing, publish nothing.
    for _ in range(2):
        assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    assert run.staged() == {} and run.publish() == "learning-recovery-scan-complete"
    assert run.writes() == (0, 0)

    # QA arrives while the host is down.
    run.deliver_signed_qa()
    run.restart()
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    (event, record), = run.staged().items()
    assert record["decision"]["label"] == "new-lesson-candidate"
    assert record["assignment_id"] == ASSIGNMENT and record["head_sha"] == B
    assert record["publication_authorized"] is False and record["activation_authorized"] is False
    assert run.writes() == (0, 0) and run.github.posts == 0, "staging is not publication"

    # Nobody wakes the publisher: its own journal scan finds the record.
    assert run.publish() == "learning-recovery-scan-complete"
    assert run.writes() == (1, 1)
    (receipt,) = run.receipts()
    assert receipt["publication_disposition"] == "observed-persisted"
    assert receipt["publication_authorized"] is False and receipt["activation_authorized"] is False
    writing, independent = run.provider.transport.gets
    assert type(writing) is not type(independent), "the writer may not verify itself"

    # Restart and replay everything, then finish the lifecycle.
    for _ in range(2):
        run.restart()
        assert run.reconcile() == ("awaiting-governed-merge", "learning-event-already-staged")
        assert run.publish() == "learning-recovery-scan-complete"
    run.world.gh.pr_state, run.world.gh.merge_commit = "closed", MAIN
    run.world.gh.issue_state, run.world.gh.issue_state_reason = "closed", "completed"
    assert run.reconcile()[0] == "terminal-completed"
    assert len(_terminal_lines(run.coding.audit_path)) == 1
    assert run.staged() == {event: record} and run.writes() == (1, 1)


def test_failed_independent_qa_still_teaches_but_never_reports_merge_readiness(assignment):
    run = assignment(verdict="fail")
    assert _complete_with_qa(run) == ("repair-task-approval-required", "learning-proposal-staged")
    assert len(run.staged()) == 1


def _matching(**changes):
    outcome = SimpleNamespace(candidate=FINDING, issue_number=ISSUE, pr_number=PR)
    return existing_from(outcome, **changes)


@pytest.mark.parametrize("changes, label", [
    ({"finding": {**FINDING, "reusable_rule_proven": False}}, "no-lesson-warranted"),
    ({"existing": ([_matching()], True)}, "link-existing-lesson"),
    ({"existing": ([_matching(canonical_github_refs=[f"https://github.com/{REPO}/pull/1"])], True)},
     "revise-existing-lesson"),
    ({"existing": ([], False)}, "hold"),
], ids=["no-reusable-finding", "existing-lesson", "refinement", "incomplete-catalogue"])
def test_only_a_new_lesson_can_reach_notion(assignment, changes, label):
    run = assignment(**changes)
    state, reason = _complete_with_qa(run)
    assert state == "awaiting-governed-merge", "learning never holds up the assignment"
    assert reason in ("learning-proposal-staged", "learning-outcome-recorded")
    (record,) = run.staged().values()
    assert record["decision"]["label"] == label
    asked = []
    run.publish(read_novel_qualification=asked.append)
    assert asked == [] and run.writes() == (0, 0) and run.receipts() == [None]


def test_stale_or_withdrawn_qa_evidence_stages_nothing(assignment):
    run = assignment()
    _drive_to_published_b(run.world)
    run.observe_qa_at(A)
    run.deliver_signed_qa(head=A)
    assert run.reconcile()[0] == "qa-pending"  # genuine QA, but for the superseded head

    run.observe_qa_at(B)
    run.deliver_signed_qa()
    run.qa["job"]["conclusion"] = "failure"  # signed earlier, no longer true at the provider
    assert run.reconcile()[0] == "qa-pending"
    assert run.staged() == {}
    run.publish()
    assert run.writes() == (0, 0)


@pytest.mark.parametrize("ports, expected", [
    ({"novel_grant_is_current": lambda *_: False}, "learning-publication-unconfirmed"),
    ({"novel_grant_is_current": None}, "learning-publication-blocked"),
    ({"read_novel_qualification": lambda _key: None}, "learning-publication-unconfirmed"),
], ids=["revoked", "missing", "unqualified"])
def test_a_staged_lesson_waits_for_its_grant_and_then_publishes_once(assignment, ports, expected):
    run = assignment()
    assert _complete_with_qa(run)[1] == "learning-proposal-staged"
    assert run.publish(**ports) == expected
    assert run.writes() == (0, 0) and run.receipts() == [None]
    assert run.publish() == "learning-recovery-scan-complete"
    assert run.writes() == (1, 1)


def test_grant_revoked_after_the_reservation_never_posts(assignment):
    run = assignment()
    _complete_with_qa(run)
    assert run.publish(novel_grant_is_current=lambda *_: run.writes()[0] == 0) == (
        "learning-publication-unconfirmed")
    assert run.writes() == (1, 0) and run.receipts() == [None]
    # The reservation is permanent, so restoring the grant cannot re-arm the create.
    assert run.publish() == "learning-publication-unconfirmed"
    assert run.writes() == (1, 0)


def test_a_disabled_publisher_keeps_the_proposal_and_writes_nothing(assignment, monkeypatch):
    run = assignment()
    _complete_with_qa(run)
    monkeypatch.setenv("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    assert run.publish() == "learning-publication-disabled"
    assert len(run.staged()) == 1 and run.writes() == (0, 0)


def test_a_duplicate_appearing_just_before_the_create_stops_it(assignment):
    run = assignment()
    _complete_with_qa(run)
    run.provider.transport.fault = "late-direct-duplicate"
    run.publish()
    assert run.writes()[1] == 0


@pytest.mark.parametrize("fault", ["independent-content", "independent-surface", "independent-timeout"])
def test_the_writers_own_success_is_not_verification(assignment, fault):
    run = assignment()
    _complete_with_qa(run)
    run.provider.transport.fault = fault
    assert run.publish() == "learning-publication-unconfirmed"
    assert run.receipts() == [None] and run.writes() == (1, 1)


def test_an_ambiguous_create_is_settled_by_reading_never_by_a_second_post(assignment):
    run = assignment()
    _complete_with_qa(run)
    run.provider.transport.fault = "notion-interrupted"
    assert run.publish() == "learning-publication-unconfirmed"
    assert run.writes() == (1, 1) and run.receipts() == [None]
    run.provider.transport.visible = False  # Notion's index has not caught up yet
    run.provider.transport.fault = None
    run.restart()
    assert run.publish() == "learning-publication-unconfirmed"
    assert run.writes() == (1, 1)
    run.provider.transport.visible = True
    assert run.publish() == "learning-recovery-scan-complete"
    (receipt,) = run.receipts()
    assert receipt["publication_disposition"] == "reconciled-existing" and receipt["write_attempts"] == 0
    assert run.writes() == (1, 1)
