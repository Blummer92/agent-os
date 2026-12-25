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

# Refined in Notion on 2026-12-12, after the batch was written. The catalog
# follows the live text so a resent request cannot undo the refinement.
REFINED_IN_NOTION = {
    "v57-ll-043-20261209": (
        "Apply before spending implementation or CI work on any refactor whose main "
        "payoff is less code or less repetition, such as folding scheduler test callers "
        "into a shared helper; for shortening names or methods, also apply LL-60"),
    "v57-ll-044-20261209": (
        "Apply when an immutable baseline validation is red before a planned refactor "
        "branch or feature change; Do not apply when the baseline is green and a failure "
        "first appears after the planned change"),
    "v57-ll-060-20261209": (
        "Apply when shortening long function or method names, decomposing long methods, or "
        "extracting a shared shorthand for repeated verbose call patterns; run LL-43's "
        "value gate first, then use these naming and method-size measures"),
    "v57-ll-063-20261209": (
        "Apply before forming the first implementation or repair hypothesis, when relevant "
        "Lessons Learned have not yet been consulted; after a failed attempt, use LL-51 "
        "instead"),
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

    def test_entries_refined_in_notion_match_the_live_text(self):
        for key, text in REFINED_IN_NOTION.items():
            with self.subTest(request_id=key):
                self.assertEqual(dict(entry_for(key)["properties"]), {"Supporting Cases": text})

    def test_excluded_lessons_have_no_v57_entry(self):
        targets = {
            entry["target_lesson_id"] for entry in v57_entries().values()
        }
        self.assertFalse(EXCLUDED_TARGETS & targets)


if __name__ == "__main__":
    unittest.main()
