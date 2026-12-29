"""Old ``DIRECT:``/``SUPPORTING:`` link text is replaced only when no link is lost.

Synthetic pages only. Lessons written before applicability clauses existed keep
evidence links in Supporting Cases; the writer used to refuse them unread.
"""
from copy import deepcopy
import unittest

from scripts.agent_os_notion_lessons_write.admission import AdmittedRequest
from scripts.agent_os_notion_lessons_write.catalog import (
    LESSONS, SUPPORTING_CASES, SUPPORTING_SOURCE_LINKS, lesson_for, target_for,
)
from scripts.agent_os_notion_lessons_write.sanitize_receipt import REASONS
from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from scripts.agent_os_notion_lessons_write.writer import execute
from tests.agent_os_notion_lessons_write import test_writer as T
from tests.agent_os_notion_lessons_write.test_f01_server_derived_properties import (
    LiveLikeClient, live_like_page,
)

BASE = "https://github.com/Blummer92/agent-os/"
PRIMARY, SECOND, OTHER = BASE + "issues/901", BASE + "issues/902", BASE + "pull/903"
CASES_ONLY = "v57-ll-068-20261209"
CASES_AND_LINKS = "v57-ll-067-20261209"
LOST = "legacy-source-link-would-be-lost"
MALFORMED = "malformed-supporting-cases"


def segment(text, link=None):
    return {"type": "text", "plain_text": text, "href": link,
            "text": {"content": text, "link": None if link is None else {"url": link}}}


def linked(*pairs):
    """``LABEL: url`` lines the way Notion returns them: the URL is its own link."""
    items = []
    for number, (label, url) in enumerate(pairs):
        items += [segment(("\n" if number else "") + label + ": "), segment(url, url)]
    return items


def old_page(items, *, primary=PRIMARY, supporting=(), number=68):
    page = live_like_page()
    page["properties"]["Lesson ID"]["unique_id"]["number"] = number
    page["properties"]["Source Link"] = {"type": "url", "url": primary}
    page["properties"][SUPPORTING_CASES] = {"type": "rich_text", "rich_text": items}
    page["properties"][SUPPORTING_SOURCE_LINKS] = {
        "type": "rich_text", "rich_text": [segment(url, url) for url in supporting]}
    return page


def run(page, request_id=CASES_ONLY, client_type=LiveLikeClient):
    client = client_type(page)
    result = execute(AdmittedRequest(
        request_id=request_id, comment_id=100,
        expected_lesson_id=target_for(request_id), expected_revision=T.REVISION,
    ), client)
    return client, result


class LegacySupportingCasesTests(unittest.TestCase):
    def assert_refused(self, page, reason, request_id=CASES_ONLY):
        before = deepcopy(page)
        client, result = run(page, request_id)
        self.assertEqual((result["status"], result["reason_code"], result["write_attempts"]),
                         ("blocked", reason, 0))
        self.assertNotIn("write", client.calls)
        self.assertEqual(client.page, before)

    def test_old_link_kept_as_primary_source_is_replaced_and_verified(self):
        for shape, items in (("linked", linked(("DIRECT", PRIMARY))),
                             ("plain", [segment("DIRECT: " + PRIMARY)]),
                             ("supporting", linked(("SUPPORTING", PRIMARY)))):
            with self.subTest(shape=shape):
                client, result = run(old_page(items, supporting=(OTHER,)))
                self.assertEqual((result["status"], result["reason_code"]),
                                 ("persisted", "exact-canonical-readback-confirmed"))
                self.assertEqual(client.calls.count("write"), 1)
                self.assertEqual([set(sent) for sent in client.sent], [{SUPPORTING_CASES}])
                props = client.page["properties"]
                self.assertEqual(
                    "".join(i["text"]["content"] for i in props[SUPPORTING_CASES]["rich_text"]),
                    lesson_for(CASES_ONLY)[SUPPORTING_CASES])
                self.assertEqual(props["Source Link"]["url"], PRIMARY)
                self.assertEqual(
                    [i["text"]["content"] for i in props[SUPPORTING_SOURCE_LINKS]["rich_text"]], [OTHER])
                verdict = verify_persisted_write(
                    result, lambda _request: client, expected_request_id=CASES_ONLY)
                self.assertEqual(verdict["status"], "verified-current-state")

    def test_old_link_already_in_supporting_sources_is_replaced(self):
        page = old_page(linked(("DIRECT", PRIMARY), ("SUPPORTING", SECOND)), supporting=(SECOND,))
        client, result = run(page)
        self.assertEqual(result["status"], "persisted")
        self.assertEqual(client.calls.count("write"), 1)

    def test_old_link_carried_by_the_reviewed_update_is_replaced(self):
        kept, = lesson_for(CASES_AND_LINKS)[SUPPORTING_SOURCE_LINKS]
        page = old_page(linked(("DIRECT", PRIMARY), ("SUPPORTING", kept)), number=67)
        client, result = run(page, CASES_AND_LINKS)
        self.assertEqual(result["status"], "persisted")
        stored = client.page["properties"][SUPPORTING_SOURCE_LINKS]["rich_text"]
        self.assertEqual([item["text"]["content"] for item in stored], [kept])

    def test_a_link_saved_nowhere_else_is_never_dropped(self):
        for case, page, request_id in (
            ("other primary", old_page(linked(("DIRECT", SECOND))), CASES_ONLY),
            ("no primary", old_page(linked(("DIRECT", PRIMARY)), primary=None), CASES_ONLY),
            ("one of two", old_page(linked(("DIRECT", PRIMARY), ("SUPPORTING", SECOND)),
                                    supporting=(OTHER,)), CASES_ONLY),
            ("update omits it", old_page(linked(("DIRECT", PRIMARY), ("SUPPORTING", SECOND)),
                                         number=67), CASES_AND_LINKS),
        ):
            with self.subTest(case=case):
                self.assert_refused(page, LOST, request_id)

    def test_anything_beyond_plain_source_lines_is_still_refused(self):
        for case, items in (
            ("note", [segment("DIRECT: " + PRIMARY + " see the second comment")]),
            ("extra line", [segment("DIRECT: " + PRIMARY + "\nOwner note")]),
            ("unknown label", linked(("RELATED", PRIMARY))),
            ("other repository", linked(("DIRECT", "https://github.com/someone/else/issues/1"))),
            ("comment anchor", linked(("DIRECT", PRIMARY + "#issuecomment-1"))),
            ("hidden target", [segment("DIRECT: "), segment(PRIMARY, SECOND)]),
            ("hidden href", [segment("DIRECT: "), {**segment(PRIMARY), "href": SECOND}]),
            ("linked label", [segment("DIRECT: ", SECOND), segment(PRIMARY, PRIMARY)]),
            ("mention", [segment("DIRECT: "), {"type": "mention", "plain_text": PRIMARY}]),
            ("text mismatch", [{**segment("DIRECT: " + PRIMARY), "plain_text": "DIRECT: " + SECOND}]),
            ("bare link", [segment(PRIMARY, PRIMARY)]),
            ("no text object", [{"type": "text", "plain_text": "DIRECT: " + PRIMARY}]),
            ("link without target", [segment("DIRECT: "), {
                **segment(PRIMARY), "text": {"content": PRIMARY, "link": {}}}]),
        ):
            with self.subTest(case=case):
                self.assert_refused(old_page(items), MALFORMED)

    def test_source_link_removed_during_the_write_is_not_certified(self):
        class LosesPrimary(LiveLikeClient):
            def update(self, page_id, intended):
                receipt = super().update(page_id, intended)
                self.page["properties"]["Source Link"]["url"] = None
                return receipt

        client, result = run(old_page(linked(("DIRECT", PRIMARY))), client_type=LosesPrimary)
        self.assertEqual((result["status"], result["reason_code"]),
                         ("uncertain", "non-routine-property-changed"))

    def test_old_text_after_the_write_is_not_certified(self):
        class KeepsOldText(LiveLikeClient):
            def update(self, page_id, intended):
                old = deepcopy(self.page["properties"][SUPPORTING_CASES])
                receipt = super().update(page_id, intended)
                self.page["properties"][SUPPORTING_CASES] = old
                return receipt

        _, result = run(old_page(linked(("DIRECT", PRIMARY))), client_type=KeepsOldText)
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(result["readback_verified"])

    def test_stale_revision_is_still_refused(self):
        page = old_page(linked(("DIRECT", PRIMARY)))
        page["last_edited_time"] = "2026-10-06T21:00:00.000Z"
        client, result = run(page)
        self.assertEqual(result["reason_code"], "stale-revision-refused")
        self.assertNotIn("write", client.calls)

    def test_refusal_reasons_are_public(self):
        self.assertLessEqual({LOST, MALFORMED}, REASONS)

    def test_reviewed_entries_still_cannot_contain_links(self):
        for entry in LESSONS.values():
            self.assertNotIn("://", entry["properties"].get(SUPPORTING_CASES, ""))


if __name__ == "__main__":
    unittest.main()
