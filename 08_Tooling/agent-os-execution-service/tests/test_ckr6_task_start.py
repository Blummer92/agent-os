"""Exercise task-start orchestration with the real production comment codec."""
from __future__ import annotations

import unittest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_task_start import observe_task_start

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
        return self.issue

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
            ("list-comments", ISSUE),
        ])

    def test_never_post_without_bound_issue(self):
        for updates, reason in [
            ({"enabled": False}, "disabled"),
            ({"verified_linked_issues": ()}, "issue-link-missing"),
            ({"verified_linked_issues": (ISSUE, ISSUE + 1)}, "issue-link-ambiguous"),
            ({"verified_linked_issues": (True,)}, "issue-link-invalid"),
            ({"request": {**REQUEST, "issue_number": ISSUE + 1}}, "request-link-mismatch"),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(self.connector.start(**updates).reason, reason)
                self.assertEqual(self.connector.events, [])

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
            return [] if len(calls) == 1 else self.connector.read_comments(issue, page)

        outcome = self.connector.start(read_comment_page=read_comments)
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

    def test_post_without_exact_id_stays_unconfirmed(self):
        for bad_id in (None, False, "51", 0):
            with self.subTest(bad_id=bad_id):
                connector = FakeConnector()
                outcome = connector.start(post_comment=lambda *_: bad_id)
                self.assertEqual(outcome.reason, "request-post-unconfirmed")
                self.assertIsNone(outcome.request_comment_id)
                self.assertEqual(connector.events, [("read-issue", ISSUE)])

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


    def test_interrupted_poll_wait_retains_id_and_does_not_repost(self):
        for time, reason in ((12, "result-wait-unavailable"), (360, "result-timeout")):
            with self.subTest(reason=reason):
                connector = FakeConnector()
                connector.comments = []

                def fail_wait(_delay):
                    connector.clock = time
                    raise TimeoutError("simulated wait interruption")

                outcome = connector.start(wait=fail_wait)
                self.assertEqual(outcome.reason, reason)
                self.assertEqual(outcome.request_comment_id, 51)
                self.assertIsNone(outcome.result)
                self.assertEqual(connector.events.count(("post-comment", ISSUE)), 1)
                self.assertEqual(connector.events.count(("list-comments", ISSUE)), 1)
