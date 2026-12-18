"""LL-39 Supporting Cases catalog entry (Dec 18 evidence intake, Test 6).

LL-39 is Applied with Surface Before Work? = YES and empty Supporting
Cases, so it selects through the legacy generic keyword fallback. This
entry adds authoritative applicability cases through the existing
reviewed-catalog route; it changes no protected field and activates
nothing. Publication still requires the owner notion-write command with
the exact live revision after this entry lands on main.
"""
import unittest

from scripts.agent_os_notion_lessons_write.catalog import (
    LESSONS,
    PROTECTED_FIELDS,
    entry_for,
    lesson_for,
    target_for,
    valid_supporting_cases,
)

REQUEST_ID = "ckr6-ll39-supporting-cases-20261218"
EXPECTED_CASES = (
    "Apply when retrieval returns no qualified lesson or fails and "
    "replacement guidance must not be invented; Do not apply when a "
    "verified record is present and only ranking order is disputed"
)


class Ll39SupportingCasesEntryTests(unittest.TestCase):
    def test_entry_targets_ll39_with_exact_cases(self):
        # 1. The reviewed entry exists and validates.
        self.assertIn(REQUEST_ID, LESSONS)
        entry_for(REQUEST_ID)
        # 2. It targets LL-39 and changes Supporting Cases only.
        self.assertEqual(
            target_for(REQUEST_ID), "LL-39",
            f"expected target LL-39, got {target_for(REQUEST_ID)!r}",
        )
        properties = lesson_for(REQUEST_ID)
        self.assertEqual(
            set(properties), {"Supporting Cases"},
            f"expected only Supporting Cases, got {sorted(properties)!r}",
        )
        self.assertEqual(
            properties["Supporting Cases"], EXPECTED_CASES,
            "Supporting Cases text drifted from the validated wording",
        )

    def test_entry_is_activation_free_and_well_formed(self):
        properties = lesson_for(REQUEST_ID)
        # No protected field may ride along: Status and Surface Before
        # Work? stay manual owner actions.
        self.assertFalse(
            PROTECTED_FIELDS & set(properties),
            f"protected fields present: {PROTECTED_FIELDS & set(properties)!r}",
        )
        self.assertTrue(
            valid_supporting_cases(properties["Supporting Cases"]),
            "Supporting Cases must satisfy the catalog clause bounds",
        )
        self.assertLessEqual(len(properties["Supporting Cases"]), 512)


if __name__ == "__main__":
    unittest.main()
