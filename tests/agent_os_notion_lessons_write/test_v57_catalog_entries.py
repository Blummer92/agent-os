"""V5.7 (#4026) reviewed applicability catalog entries.

These entries authorize content only. A Notion write still needs a
separate owner `/agent-os notion-write` command binding the fresh
live revision for each record. This suite pins the reviewed batch's
scope: 78 update entries, no protected fields, no narrative rewrites
except the single verified LL-86 Guardrail, and the eight lessons
deliberately excluded from this batch.
"""
import re
import unittest

from scripts.agent_os_notion_lessons_write.catalog import (
    LESSONS,
    PROTECTED_FIELDS,
    entry_for,
    valid_supporting_cases,
)

V57_PREFIX = "v57-ll-"
# Lessons deliberately excluded from this batch; see the QA report.
# LL-39/LL-65 cannot select as worded; LL-70/LL-78/LL-85 need owner
# adjudication as a cross-draft family; LL-124 is selection-contradicted
# by its unchanged What To Do; LL-111/LL-114 are writer-invalid.
EXCLUDED_TARGETS = {
    "LL-39", "LL-65", "LL-70", "LL-78", "LL-85", "LL-111", "LL-114", "LL-124",
}


def v57_entries():
    return {key: LESSONS[key] for key in LESSONS if key.startswith(V57_PREFIX)}


class V57CatalogEntriesTests(unittest.TestCase):
    def test_batch_has_78_unique_update_entries(self):
        entries = v57_entries()
        self.assertEqual(len(entries), 78)
        targets = [entry["target_lesson_id"] for entry in entries.values()]
        self.assertEqual(len(set(targets)), 78)
        for key, entry in entries.items():
            with self.subTest(request_id=key):
                self.assertIsNotNone(entry["target_lesson_id"])
                self.assertRegex(
                    key, r"^[a-z0-9][a-z0-9-]{0,79}$",
                    "request ids must satisfy the admission finite pattern",
                )
                self.assertIs(entry_for(key), entry)

    def test_no_protected_or_narrative_rewrite_fields(self):
        field_names = set()
        for key, entry in v57_entries().items():
            with self.subTest(request_id=key):
                names = set(entry["properties"])
                self.assertFalse(PROTECTED_FIELDS & names)
                field_names |= names
        # Supporting Cases only, plus the two verified LL-67/LL-70-style
        # Supporting Source Links moves (LL-67 only in this batch) and the
        # single verified LL-86 Guardrail. No Lesson Learned, What Happened,
        # or What To Do rewrites are registered here.
        self.assertEqual(
            field_names,
            {"Supporting Cases", "Supporting Source Links", "Guardrail"},
        )

    def test_guardrail_change_is_ll86_only(self):
        changed = [
            entry["target_lesson_id"]
            for entry in v57_entries().values()
            if "Guardrail" in entry["properties"]
        ]
        self.assertEqual(changed, ["LL-86"])

    def test_all_supporting_cases_are_writer_valid_with_a_positive(self):
        exclusion = re.compile(
            r"^(?:(?:do|must|should|shall) not|don't|never|not applicable"
            r"|does not apply|excludes)\b",
            re.IGNORECASE,
        )
        for key, entry in v57_entries().items():
            with self.subTest(request_id=key):
                cases = entry["properties"].get("Supporting Cases")
                if cases is None:
                    continue
                self.assertTrue(valid_supporting_cases(cases))
                clauses = [clause.strip() for clause in cases.split(";")]
                self.assertTrue(
                    any(not exclusion.match(clause) and ":" not in clause
                        for clause in clauses),
                    "every entry needs at least one positive clause",
                )

    def test_supporting_source_links_are_bare_canonical_tuples(self):
        for key, entry in v57_entries().items():
            with self.subTest(request_id=key):
                refs = entry["properties"].get("Supporting Source Links")
                if refs is None:
                    continue
                self.assertIs(type(refs), tuple)
                for ref in refs:
                    self.assertRegex(
                        ref,
                        r"^https://github\.com/Blummer92/agent-os/(?:issues|pull)/[1-9][0-9]*$",
                    )

    def test_excluded_lessons_have_no_v57_entry(self):
        targets = {
            entry["target_lesson_id"] for entry in v57_entries().values()
        }
        self.assertFalse(EXCLUDED_TARGETS & targets)


if __name__ == "__main__":
    unittest.main()
