"""F-01 regression: Notion-maintained properties do not obscure persisted updates."""
from copy import deepcopy
import unittest

from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from scripts.agent_os_notion_lessons_write.writer import execute
from tests.agent_os_notion_lessons_write import test_writer as T


def live_like_page():
    page = T.page()
    page["properties"]["Last Edited"] = {
        "id": "le", "type": "last_edited_time", "last_edited_time": T.REVISION,
    }
    page["properties"]["Last Edited By"] = {
        "id": "lb", "type": "last_edited_by", "last_edited_by": {"id": "u1"},
    }
    page["properties"]["Created"] = {
        "id": "cr", "type": "created_time", "created_time": "2026-09-01T00:00:00.000Z",
    }
    return page


class LiveLikeClient(T.Client):
    def update(self, page_id, intended):
        result = super().update(page_id, intended)
        properties = self.page["properties"]
        properties["Last Edited"]["last_edited_time"] = self.page["last_edited_time"]
        properties["Last Edited By"]["last_edited_by"] = {"id": "bot"}
        return result


class ServerDerivedPropertyTests(unittest.TestCase):
    def test_update_with_changing_system_properties_persists_and_verifies(self):
        client = LiveLikeClient(live_like_page())
        result = execute(T.update_request(), client)
        self.assertEqual((result["status"], result["reason_code"]),
                         ("persisted", "exact-canonical-readback-confirmed"))
        self.assertEqual(client.calls.count("write"), 1)
        verdict = verify_persisted_write(
            result, lambda _request: client, expected_request_id=result["request_id"],
        )
        self.assertEqual(verdict["status"], "verified-current-state")

    def test_formula_and_rollup_recalculation_are_server_derived(self):
        before = live_like_page()
        before["properties"]["Computed Summary"] = {
            "type": "formula", "formula": {"type": "string", "string": "before"},
        }
        before["properties"]["Total"] = {
            "type": "rollup", "rollup": {"type": "number", "number": 1},
        }
        client = LiveLikeClient(before)
        original_update = client.update

        def recalculate(page_id, intended):
            receipt = original_update(page_id, intended)
            client.page["properties"]["Computed Summary"]["formula"]["string"] = "after"
            client.page["properties"]["Total"]["rollup"]["number"] = 2
            return receipt

        client.update = recalculate
        result = execute(T.update_request(), client)
        self.assertEqual((result["status"], result["reason_code"]),
                         ("persisted", "exact-canonical-readback-confirmed"))
        self.assertEqual(client.calls.count("write"), 1)
        verdict = verify_persisted_write(
            result, lambda _request: client, expected_request_id=result["request_id"],
        )
        self.assertEqual(verdict["status"], "verified-current-state")

    def test_non_routine_changes_still_fail_closed(self):
        for case, mutate in (
            ("status", lambda p: p.update(Status={
                "type": "select", "select": {"name": "Applied"},
            })),
            ("created-time", lambda p: p["Created"].update(
                created_time="2030-01-01T00:00:00.000Z",
            )),
            ("owner", lambda p: p.update({"Owner / Agent": {
                "type": "rich_text",
                "rich_text": [{"type": "text", "plain_text": "x"}],
            }})),
            ("system-name-but-writable-type", lambda p: p.update({"Last Edited": {
                "type": "rich_text",
                "rich_text": [{"type": "text", "plain_text": "x"}],
            }})),
            ("writable-owner-camouflaged-as-formula", lambda p: p.update({
                "Owner / Agent": {"type": "formula",
                                  "formula": {"type": "string", "string": "x"}},
            })),
        ):
            with self.subTest(case=case):
                client = LiveLikeClient(deepcopy(live_like_page()))
                original_update = client.update

                def injected(page_id, intended, _mutate=mutate, _orig=original_update):
                    receipt = _orig(page_id, intended)
                    _mutate(client.page["properties"])
                    return receipt

                client.update = injected
                result = execute(T.update_request(), client)
                self.assertEqual((result["status"], result["reason_code"]),
                                 ("uncertain", "non-routine-property-changed"))


if __name__ == "__main__":
    unittest.main()
