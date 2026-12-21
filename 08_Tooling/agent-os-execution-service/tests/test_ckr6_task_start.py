"""Exercise task-start orchestration with the real production comment codec."""
from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_task_start import TaskStartObservation, observe_task_start

REPO = "Blummer92/agent-os"
ISSUE = 4190
ISSUE_URL = f"https://api.github.com/repos/{REPO}/issues/{ISSUE}"
HTML_URL = f"https://github.com/{REPO}/issues/{ISSUE}"
SENT_AT = "2026-12-02T01:00:00Z"
RESULT_AT = "2026-12-02T01:00:01Z"
REQUEST = {
    "operation": "issue-start", "repository": REPO, "issue_number": ISSUE,
    "task_reference": "Inspect the Coder task-start connection.",
}


def comment(comment_id, at, body, login, account_id, account_type):
    return dict(id=comment_id, body=body, user=dict(login=login, id=account_id, type=account_type),
                created_at=at, updated_at=at, issue_url=ISSUE_URL,
                html_url=f"{HTML_URL}#issuecomment-{comment_id}")


def result_comment(*, request_id=51, comment_id=52, **updates):
    payload = {
        "operation": "issue-start", "repository": REPO, "issue_number": ISSUE,
        "status": "sufficient", "reason_codes": ["lesson-retrieval-required"],
        "selected_lesson_ids": ["LL-111"], "substantial_hypothesis_admissible": True,
        "mutation_admissible": False, "execution_authorized": False,
        "github_writes_authorized": False, "merge_authorized": False,
        "closure_authorized": False, "side_effects_performed": False,
        **updates,
    }
    return comment(comment_id, RESULT_AT,
                   bridge.serialize_ckr6_result_comment(payload, request_comment_id=request_id),
                   "github-actions[bot]", 41898282, "Bot")


class FakeConnector:
    def __init__(self):
        self.events = []
        self.posted = {}
        self.issue = dict(number=ISSUE, url=ISSUE_URL, html_url=HTML_URL, state="open")
        self.comments = [result_comment()]
        self.clock = 0

    def read_issue(self, issue):
        self.events.append(("read-issue", issue))
        return {"comments": len(self.comments), "updated_at": SENT_AT, **self.issue}

    def post_comment(self, issue, body):
        self.events.append(("post-comment", issue))
        self.posted = comment(51, SENT_AT, body, "Blummer92", 32861845, "User")
        return 51

    def read_comment(self, comment_id):
        self.events.append(("read-comment", comment_id))
        return self.posted

    def read_comments(self, issue, page):
        self.events.append(("list-comments", issue))
        self.assert_first_page(page)
        return self.comments

    @staticmethod
    def assert_first_page(page):
        if page != 1:
            raise AssertionError("unexpected extra comment page")

    def wait(self, seconds):
        self.events.append(("wait", seconds))
        self.clock += seconds

    def start(self, **updates):
        return observe_task_start(**{
            "enabled": True, "verified_linked_issues": (ISSUE,), "request": REQUEST,
            "read_issue": self.read_issue, "post_comment": self.post_comment,
            "read_comment": self.read_comment, "read_comment_page": self.read_comments,
            "now": lambda: self.clock, "wait": self.wait,
            **updates,
        })


class TaskStartTests(unittest.TestCase):
    def setUp(self):
        self.connector = FakeConnector()

    def test_one_read_back_and_correlated_result(self):
        outcome = self.connector.start()
        self.assertEqual(outcome.reason, "result-consumed")
        self.assertEqual(outcome.result["selected_lesson_ids"], ["LL-111"])
        self.assertIs(outcome.result["mutation_admissible"], False)
        self.assertEqual(self.connector.events, [
            ("read-issue", ISSUE), ("post-comment", ISSUE), ("read-comment", 51),
            ("read-issue", ISSUE), ("list-comments", ISSUE), ("read-issue", ISSUE),
        ])

    def test_pr_record_is_not_a_verified_issue(self):
        self.connector.issue["pull_request"] = {}
        self.assertEqual(self.connector.start().reason, "issue-link-inconsistent")
        self.assertEqual(self.connector.events, [("read-issue", ISSUE)])

    def test_edited_or_forged_request_does_not_allow_result_read(self):
        def read_comment(comment_id):
            return {**self.connector.read_comment(comment_id), "updated_at": RESULT_AT}
        outcome = self.connector.start(read_comment=read_comment)
        self.assertEqual(outcome.reason, "request-readback-inconsistent")
        self.assertNotIn(("list-comments", ISSUE), self.connector.events)

    def test_uncertain_post_does_not_retry(self):
        def post_comment(issue, body):
            self.connector.post_comment(issue, body)
            raise TimeoutError
        self.assertEqual(self.connector.start(post_comment=post_comment).reason,
                         "request-post-unconfirmed")
        self.assertEqual(self.connector.events.count(("post-comment", ISSUE)), 1)
        self.assertNotIn(("list-comments", ISSUE), self.connector.events)

    def test_forged_and_cross_request_results_timeout_without_reposting(self):
        forged = result_comment()
        forged["user"] = {"login": "github-actions[bot]", "id": 1, "type": "Bot"}
        self.connector.comments = [forged, result_comment(request_id=50, comment_id=53)]
        outcome = self.connector.start()
        self.assertEqual(outcome.reason, "result-timeout")
        self.assertEqual(outcome.request_comment_id, 51)
        self.assertEqual(self.connector.events.count(("post-comment", ISSUE)), 1)
        self.assertEqual(self.connector.events.count(("list-comments", ISSUE)), 12)
        self.assertEqual(self.connector.clock, 330)

    def test_ambiguous_results_refused(self):
        self.connector.comments.append(result_comment(comment_id=53, selected_lesson_ids=["LL-9"]))
        self.assertEqual(self.connector.start().reason, "result-refused")
        self.assertNotIn(("wait", 30), self.connector.events)

    def test_incomplete_population_does_not_become_a_no_match(self):
        def read_comments(_issue, _page):
            raise RuntimeError("pagination incomplete")
        outcome = self.connector.start(read_comment_page=read_comments)
        self.assertEqual(outcome.reason, "result-read-unavailable")
        self.assertIsNone(outcome.result)

    def test_duplicate_records_across_pages_fail_closed(self):
        first_page = [{"id": i} for i in range(100, 200)]
        def read_comments(_issue, page):
            return first_page if page == 1 else [first_page[-1], *self.connector.comments]
        outcome = self.connector.start(read_comment_page=read_comments)
        self.assertEqual(outcome.reason, "result-read-unavailable")
        self.assertIsNone(outcome.result)

    def test_expired_result_not_consumed(self):
        def read_comments(issue, page):
            self.connector.clock = 360
            return self.connector.read_comments(issue, page)
        self.assertEqual(self.connector.start(read_comment_page=read_comments).reason,
                         "result-timeout")

    def test_result_arriving_after_first_poll_is_consumed_without_reposting(self):
        calls = []
        def read_comments(issue, page):
            calls.append((issue, page))
            return self.connector.read_comments(issue, page)

        self.connector.comments = []

        def wait(delay):
            self.connector.wait(delay)
            self.connector.comments = [result_comment()]

        outcome = self.connector.start(read_comment_page=read_comments, wait=wait)
        self.assertEqual(outcome.reason, "result-consumed")
        self.assertEqual(outcome.request_comment_id, 51)
        self.assertEqual(calls, [(ISSUE, 1), (ISSUE, 1)])
        self.assertEqual(self.connector.events.count(("post-comment", ISSUE)), 1)
        self.assertEqual(self.connector.clock, 30)

    def test_valid_blocked_reply_is_observed_without_granting_admission(self):
        self.connector.comments = [result_comment(
            status="manual-review", selected_lesson_ids=[],
            substantial_hypothesis_admissible=False,
        )]
        outcome = self.connector.start()
        self.assertEqual(outcome.reason, "result-consumed")
        self.assertEqual(outcome.result["status"], "manual-review")
        self.assertIs(outcome.result["substantial_hypothesis_admissible"], False)
        self.assertIs(outcome.result["mutation_admissible"], False)

    def test_issue_read_outage_is_not_a_missing_issue_link(self):
        def fail(_issue):
            raise ConnectionError("offline connector")

        outcome = self.connector.start(read_issue=fail)
        self.assertEqual(outcome.reason, "issue-read-unavailable")
        self.assertIsNone(outcome.request_comment_id)
        self.assertEqual(self.connector.events, [])

    def test_malformed_request_does_not_read_or_post(self):
        outcome = self.connector.start(request={**REQUEST, "task_reference": ""})
        self.assertEqual(outcome.reason, "request-invalid")
        self.assertEqual(self.connector.events, [])

    def test_readback_outage_retains_id_without_polling(self):
        def fail(_comment_id):
            raise ConnectionError("offline connector")

        outcome = self.connector.start(read_comment=fail)
        self.assertEqual(outcome.reason, "request-readback-unavailable")
        self.assertEqual(outcome.request_comment_id, 51)
        self.assertIsNone(outcome.result)
        self.assertEqual(self.connector.events, [("read-issue", ISSUE), ("post-comment", ISSUE)])

    def test_deadline_between_pages_stops_further_reads(self):
        calls = []
        def read_comments(_issue, page):
            calls.append(page)
            if page == 1:
                self.connector.clock = 360
                return [{"id": i} for i in range(100, 200)]
            return self.connector.comments

        outcome = self.connector.start(read_comment_page=read_comments)
        self.assertEqual(outcome.reason, "result-timeout")
        self.assertEqual(outcome.request_comment_id, 51)
        self.assertIsNone(outcome.result)
        self.assertEqual(calls, [1])


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"enabled": False}, "disabled"),
        ({"verified_linked_issues": ()}, "issue-link-missing"),
        ({"verified_linked_issues": (ISSUE, ISSUE + 1)}, "issue-link-ambiguous"),
        ({"verified_linked_issues": (True,)}, "issue-link-invalid"),
        ({"request": {**REQUEST, "issue_number": ISSUE + 1}}, "request-link-mismatch"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_never_post_without_bound_issue(updates, reason):
    connector = FakeConnector()
    assert connector.start(**updates).reason == reason
    assert connector.events == []


@pytest.mark.parametrize("bad_id", [None, False, "51", 0], ids=[
    "missing", "boolean", "string", "zero",
])
def test_post_without_exact_id_stays_unconfirmed(bad_id):
    connector = FakeConnector()
    outcome = connector.start(post_comment=lambda *_: bad_id)
    assert outcome.reason == "request-post-unconfirmed"
    assert outcome.request_comment_id is None
    assert connector.events == [("read-issue", ISSUE)]


@pytest.mark.parametrize(
    ("time", "reason"),
    [(12, "result-wait-unavailable"), (360, "result-timeout")],
    ids=["before-deadline", "at-deadline"],
)
def test_interrupted_poll_wait_retains_id_and_does_not_repost(time, reason):
    connector = FakeConnector()
    connector.comments = []

    def fail_wait(_delay):
        connector.clock = time
        raise TimeoutError("simulated wait interruption")

    outcome = connector.start(wait=fail_wait)
    assert outcome.reason == reason
    assert outcome.request_comment_id == 51
    assert outcome.result is None
    assert connector.events.count(("post-comment", ISSUE)) == 1
    assert connector.events.count(("list-comments", ISSUE)) == 1


def test_resume_observes_existing_request_without_post_or_wait():
    connector = FakeConnector()
    connector.comments = []
    first = connector.start()
    assert first.reason == "result-timeout"
    assert first.request_comment_id == 51

    connector.events.clear()
    connector.comments = [result_comment()]
    resumed = connector.start(resume_request_comment_id=first.request_comment_id)
    assert resumed.reason == "result-consumed"
    assert resumed.request_comment_id == first.request_comment_id
    assert resumed.result["selected_lesson_ids"] == ["LL-111"]
    assert connector.events == [
        ("read-issue", ISSUE), ("read-comment", 51), ("read-issue", ISSUE),
        ("list-comments", ISSUE), ("read-issue", ISSUE),
    ]


def test_resume_with_pending_result_only_reads_once():
    connector = FakeConnector()
    connector.start()
    connector.events.clear()
    connector.comments = []
    resumed = connector.start(resume_request_comment_id=51)
    assert resumed.reason == "result-pending"
    assert resumed.request_comment_id == 51
    assert resumed.result is None
    assert connector.events == [
        ("read-issue", ISSUE), ("read-comment", 51), ("read-issue", ISSUE),
        ("list-comments", ISSUE), ("read-issue", ISSUE),
    ]


def test_resume_rejects_a_different_request_body_without_posting():
    connector = FakeConnector()
    connector.start()
    connector.events.clear()
    resumed = connector.start(
        resume_request_comment_id=51,
        request={**REQUEST, "task_reference": "A distinct task on the same issue."},
    )
    assert resumed.reason == "request-readback-inconsistent"
    assert resumed.request_comment_id == 51
    assert resumed.result is None
    assert connector.events == [("read-issue", ISSUE), ("read-comment", 51)]


@pytest.mark.parametrize("bad_id", [False, 0, "51"])
def test_resume_refuses_invalid_id_before_any_io(bad_id):
    connector = FakeConnector()
    assert connector.start(resume_request_comment_id=bad_id).reason == "resume-request-id-invalid"
    assert connector.events == []


def test_resume_rechecks_that_the_issue_is_open():
    connector = FakeConnector()
    connector.start()
    connector.events.clear()
    connector.issue["state"] = "closed"
    assert connector.start(resume_request_comment_id=51).reason == "issue-link-inconsistent"
    assert connector.events == [("read-issue", ISSUE)]


@pytest.mark.parametrize(
    ("status", "reasons", "facts", "selected", "expected"),
    [
        ("insufficient", ["no-relevant-candidate"], ["no-relevant-signal"], [], True),
        ("manual-review", ["lesson-read-incomplete"], ["not-evaluated"], [], False),
        ("not-needed", ["no-relevant-candidate"], ["no-relevant-signal"], [], False),
        ("insufficient", ["no-relevant-candidate"], [], [], False),
        ("insufficient", ["no-relevant-candidate"],
         ["no-relevant-signal", "not-evaluated"], [], False),
        ("insufficient", ["no-relevant-candidate"], ["no-relevant-signal"],
         [{"lesson_id": "LL-111"}], False),
    ],
    ids=["complete", "incomplete", "not-needed", "missing-basis",
         "conflicting-basis", "unexpected-selection"],
)
def test_completed_no_match_requires_consistent_result(status, reasons, facts, selected, expected):
    connector = FakeConnector()
    connector.comments = [result_comment(
        status=status, reason_codes=reasons, selected_lesson_ids=[],
        selected_lessons=selected, substantial_hypothesis_admissible=status == "not-needed",
        handoff_projection={"known_facts": [
            "coding-knowledge-selection-basis:" + fact for fact in facts
        ]},
    )]
    observation = connector.start()
    assert observation.completed_no_match is expected


def test_unavailable_read_is_not_completed_no_match():
    connector = FakeConnector()

    def fail(*_args):
        raise ConnectionError("simulated outage")

    observation = connector.start(read_comment_page=fail)
    assert observation.reason == "result-read-unavailable"
    assert observation.completed_no_match is False


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ({"results": [], "has_more": False, "next_cursor": None}, True),
        ({"results": []}, False),
    ],
    ids=["complete", "incomplete"],
)
def test_completion_through_existing_retrieval_producer(page, expected):
    request = {**REQUEST, "specialized_knowledge_required": True}
    result = bridge._execute_with_read_route(
        bridge.parse_envelope(request),
        retrieval_required=True,
        route=SimpleNamespace(execute_read=lambda _query: page),
    )
    connector = FakeConnector()
    connector.comments = [result_comment(**result)]
    observation = connector.start(request=request)
    assert observation.reason == "result-consumed"
    assert observation.completed_no_match is expected


def test_resume_readback_outage_preserves_request_id_without_posting():
    connector = FakeConnector()

    def fail(_comment_id):
        raise ConnectionError("simulated readback outage")

    observation = connector.start(resume_request_comment_id=51, read_comment=fail)
    assert observation.reason == "request-readback-unavailable"
    assert observation.request_comment_id == 51
    assert observation.completed_no_match is False
    assert connector.events == [("read-issue", ISSUE)]


@pytest.mark.parametrize("field", ["body", "issue_url", "html_url"])
def test_request_readback_must_match_body_and_location(field):
    connector = FakeConnector()
    from agent_os_execution_service.ckr6_request_composer import compose_request_comment

    def readback(comment_id):
        altered = {
            "body": compose_request_comment({**REQUEST, "task_reference": "Different task."}),
            "issue_url": ISSUE_URL + "0",
            "html_url": HTML_URL + "#issuecomment-52",
        }
        return {**connector.read_comment(comment_id), field: altered[field]}

    result = connector.start(read_comment=readback)
    assert result.reason == "request-readback-inconsistent"
    assert result.request_comment_id == 51
    assert result.result is None
    assert connector.events == [
        ("read-issue", ISSUE), ("post-comment", ISSUE), ("read-comment", 51),
    ]


def test_request_repository_mismatch_refuses_before_any_connector_operation():
    connector = FakeConnector()
    result = connector.start(request={**REQUEST, "repository": "example/other"})
    assert result.reason == "request-link-mismatch"
    assert connector.events == []


def test_closed_issue_refuses_before_any_post():
    connector = FakeConnector()
    connector.issue["state"] = "closed"
    assert connector.start().reason == "issue-link-inconsistent"
    assert connector.events == [("read-issue", ISSUE)]


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ((2, 2), "result-snapshot-incomplete"),
        ((1, 2), "result-snapshot-incomplete"),
        ((2, 1), "result-snapshot-incomplete"),
        ((1, 1), "result-consumed"),
    ],
    ids=["short-page", "growing", "shrinking", "complete"],
)
def test_comment_snapshot_requires_stable_canonical_count(counts, expected):
    connector = FakeConnector()
    sizes = iter((0, *counts))

    def read_issue(issue):
        return {**connector.read_issue(issue), "comments": next(sizes)}

    observation = connector.start(read_issue=read_issue)
    assert observation.reason == expected
    assert observation.request_comment_id == 51
    assert (observation.result is not None) is (expected == "result-consumed")
    assert connector.events.count(("post-comment", ISSUE)) == 1


def test_complete_multipage_snapshot_preserves_ambiguity():
    connector = FakeConnector()
    connector.issue["comments"] = 101
    first = [{"id": i} for i in range(100, 199)] + [result_comment(comment_id=199)]
    seen = []

    def read_page(_issue, page):
        seen.append(page)
        return first if page == 1 else [result_comment(comment_id=200, selected_lesson_ids=["LL-9"])]

    observation = connector.start(read_comment_page=read_page)
    assert observation.reason == "result-refused"
    assert observation.result is None
    # The canonical multi-page reader verifies the population on a second scan.
    assert seen == [1, 2, 1, 2]


def test_unknown_github_comment_count_prevents_request():
    connector = FakeConnector()
    connector.issue["comments"] = None
    assert connector.start().reason == "issue-link-inconsistent"
    assert connector.events == [("read-issue", ISSUE)]


def test_clock_outage_after_post_preserves_id_and_reports_failure():
    connector = FakeConnector()

    def clock():
        if connector.posted:
            raise RuntimeError("simulated clock outage")
        return 0

    observation = connector.start(now=clock)
    assert observation.reason == "result-clock-unavailable"
    assert observation.request_comment_id == 51
    assert observation.result is None
    assert connector.events.count(("post-comment", ISSUE)) == 1
    assert ("list-comments", ISSUE) not in connector.events


class InMemoryJournal:
    """Simulation of the host atomic claim interface, not a durable store."""

    def __init__(self):
        self.lock = Lock()
        self.key = None
        self.comment_id = None

    def claim(self, issue, body):
        with self.lock:
            key = (issue, body)
            if self.key is None:
                self.key = key
                return 0
            return self.comment_id if self.key == key else None

    def record(self, issue, body, comment_id):
        with self.lock:
            assert self.key == (issue, body)
            self.comment_id = comment_id


def test_atomic_journal_winner_posts_once_even_with_concurrent_start():
    connector = FakeConnector()
    journal = InMemoryJournal()

    def post(issue, body):
        with ThreadPoolExecutor(max_workers=1) as executor:
            concurrent = executor.submit(connector.start, request_journal=journal).result(timeout=5)
        assert concurrent.reason == "request-state-unconfirmed"
        return connector.post_comment(issue, body)

    first = connector.start(post_comment=post, request_journal=journal)
    replay = connector.start(request_journal=journal)
    changed = connector.start(
        request_journal=journal,
        request={**REQUEST, "task_reference": "Not the same task payload."},
    )
    assert first.reason == replay.reason == "result-consumed"
    assert first.request_comment_id == replay.request_comment_id == 51
    assert changed.reason == "request-state-unconfirmed"
    assert connector.events.count(("post-comment", ISSUE)) == 1


def test_uncertain_post_is_quarantined_by_journal():
    connector = FakeConnector()
    journal = InMemoryJournal()

    def post(issue, body):
        connector.post_comment(issue, body)
        raise TimeoutError

    first = connector.start(post_comment=post, request_journal=journal)
    replay = connector.start(request_journal=journal)
    assert first.reason == "request-post-unconfirmed"
    assert replay.reason == "request-state-unconfirmed"
    assert connector.events.count(("post-comment", ISSUE)) == 1


def test_persistence_failure_keeps_known_request_id_without_a_second_post():
    connector = FakeConnector()
    journal = InMemoryJournal()

    def fail(*_args):
        raise OSError("simulated storage outage")

    journal.record = fail
    first = connector.start(request_journal=journal)
    replay = connector.start(request_journal=journal)
    assert first.reason == "request-state-unavailable"
    assert first.request_comment_id == 51
    assert replay.reason == "request-state-unconfirmed"
    assert connector.events.count(("post-comment", ISSUE)) == 1


def test_changed_issue_revision_at_same_count_refuses_snapshot():
    connector = FakeConnector()

    def read_page(issue, page):
        comments = connector.read_comments(issue, page)
        connector.issue["updated_at"] = RESULT_AT
        return comments

    observation = connector.start(read_comment_page=read_page)
    assert observation.reason == "result-snapshot-incomplete"
    assert observation.result is None


_ASSESSED = dict(
    status="not-needed", reason_codes=["no-applicable-lesson-after-complete-snapshot"],
    selected_lesson_ids=[], selected_lessons=[], retrieval_required=True, notion_read_performed=True,
    materiality_source="independent-assessment-required", substantial_hypothesis_admissible=True,
    handoff_projection={"known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"]},
)


@pytest.mark.parametrize(
    ("updates", "expected"),
    [
        ({}, True),
        ({"retrieval_required": False}, False),
        ({"notion_read_performed": False}, False),
        ({"reason_codes": ["knowledge-not-needed"]}, False),
        ({"selected_lesson_ids": ["LL-111"]}, False),
        ({"handoff_projection": {"known_facts": []}}, False),
        ({"handoff_projection": {"known_facts": [
            "coding-knowledge-selection-basis:no-relevant-signal",
            "coding-knowledge-selection-basis:not-evaluated"]}}, False),
    ],
    ids=["canonical", "no-retrieval", "no-read", "legacy-reason", "selected", "missing-basis",
         "conflicting-basis"],
)
def test_assessed_no_match_requires_the_consumer_admitted_complete_assessment(updates, expected):
    connector = FakeConnector()
    connector.comments = [result_comment(**{**_ASSESSED, **updates})]
    observation = connector.start()
    if observation.reason != "result-consumed":
        # The canonical consumer itself refuses the tampered shape: never a gap.
        assert expected is False and observation.result is None
    assert observation.assessed_no_match is expected
    assert observation.verified_no_match is expected
    assert observation.completed_no_match is False


def test_assessed_no_match_is_not_recognized_without_a_consumed_result():
    connector = FakeConnector()
    connector.comments = [result_comment(**_ASSESSED)]
    observation = connector.start()
    assert observation.assessed_no_match
    for reason in ("result-timeout", "result-refused", "result-pending"):
        stale = TaskStartObservation(reason, observation.request_comment_id, observation.result)
        assert not stale.assessed_no_match and not stale.verified_no_match
    moved = TaskStartObservation(observation.reason, observation.request_comment_id + 1, observation.result)
    assert not moved.assessed_no_match


def test_assessed_no_match_rejects_other_admitted_shapes():
    connector = FakeConnector()
    connector.comments = [result_comment(**_ASSESSED)]
    base = connector.start()
    assert base.assessed_no_match
    rid = base.request_comment_id
    for result in (
        {**base.result, "status": "sufficient", "selected_lesson_ids": ["LL-111"]},
        {**base.result, "operation": "failed-repair", "mutation_admissible": True},
        {**base.result, "substantial_hypothesis_admissible": False},
        {**base.result, "materiality_source": "caller-asserted-material"},
        {**base.result, "selected_lessons": [{"lesson_id": "LL-111"}]},
    ):
        assert not TaskStartObservation("result-consumed", rid, result).assessed_no_match
    assert not TaskStartObservation("result-consumed", None, {**base.result, "request_comment_id": None}).assessed_no_match
    assert not TaskStartObservation("result-consumed", rid, None).assessed_no_match


@pytest.mark.parametrize("handoff", [
    None, ["coding-knowledge-selection-basis:no-relevant-signal"], {"known_facts": None},
    {"known_facts": "coding-knowledge-selection-basis:no-relevant-signal"},
    {"known_facts": [7, "coding-knowledge-selection-basis:no-relevant-signal"]},
])
def test_no_match_basis_requires_a_well_formed_fact_list(handoff):
    from agent_os_execution_service.ckr6_task_start import _no_relevant_signal

    assert _no_relevant_signal({"handoff_projection": handoff}) is False
    assert _no_relevant_signal({"handoff_projection": {"known_facts": [
        "coding-knowledge-selection-basis:no-relevant-signal"]}}) is True
