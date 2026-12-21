"""LL-39 Supporting Cases catalog entry (Dec 18 evidence intake, Test 6).

LL-39 is Applied with Surface Before Work? = YES and empty Supporting
Cases, so it selects through the legacy generic keyword fallback. This
entry adds authoritative applicability cases through the existing
reviewed-catalog route; it changes no protected field and activates
nothing. Publication still requires the owner notion-write command with
the exact live revision after this entry lands on main.

The selection tests below run the real CKR2 selector on LL-39 as it reads
in Notion (fixture copied from the live record, last edited 2026-08-24),
once as it is today and once with this entry's properties applied.
"""
import unittest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest,
    SufficiencyStatus,
    _match_candidate,
    select_coding_knowledge,
)
from agent_memory_context_manager.lesson_activation_bridge import (
    LessonActivationSkip,
    _as_selection_candidate,
    normalize_lesson_row,
)
from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus
from agent_memory_context_manager.lesson_retrieval_orchestrator import (
    orchestrate_lesson_retrieval,
)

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


# --- Selection: the entry must change what the real selector picks. -------

# Live LL-39 text (Notion Lessons Learned, read 2026-12-20). Only the
# catalog entry's own properties are layered on top for the "after" row.
LL39_LIVE = {
    "Lesson Learned": (
        "Knowledge-retrieval failure must not trigger hallucinated "
        "replacement guidance"
    ),
    "What To Do Next Time": (
        "When retrieval fails or returns no qualified record, continue from "
        "the smallest authoritative GitHub context that is actually available "
        "and label the secondary-knowledge gap explicitly. Never fabricate a "
        "lesson, source, exception, or rule to make the context packet appear "
        "complete; route stale/contradictory/insufficient evidence through the "
        "CKR fail-closed states."
    ),
    "Guardrail": (
        "Retrieval outage, no result, stale knowledge, and insufficient "
        "evidence are first-class evidence states; none creates permission to "
        "invent replacement guidance or authority."
    ),
    "Supporting Cases": "",
}
EVIDENCE = ("applicability-evidence-text-match",)


def _rich(value, kind="rich_text"):
    return {kind: [{"type": "text", "plain_text": value, "text": {"content": value}}],
            "type": kind}


def _select(value):
    return {"type": "select", "select": {"name": value}}


def _ll39_row(text):
    properties = {
        "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": "LL", "number": 39}},
        "Lesson Learned": _rich(text["Lesson Learned"], "title"),
        "Status": _select("Applied"),
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
        "Area": _select("Automation"),
        "Learning Type": _select("Trigger lesson"),
        "Applies To": {"type": "multi_select", "multi_select": [{"name": "Notion"}]},
        "Source Link": {"type": "url",
                        "url": "https://github.com/Blummer92/agent-os/issues/1145"},
        "What To Do Next Time": _rich(text["What To Do Next Time"]),
        "Guardrail": _rich(text["Guardrail"]),
        "Supporting Cases": _rich(text["Supporting Cases"]),
    }
    return {"object": "page", "id": "fixture-39", "url": "https://www.notion.so/fixture-39",
            "last_edited_time": "2026-08-24T13:52:44.473Z", "properties": properties}


def _before_row():
    return _ll39_row(LL39_LIVE)


def _after_row():
    return _ll39_row({**LL39_LIVE, **dict(lesson_for(REQUEST_ID))})


def _candidate(raw):
    normalized = normalize_lesson_row(raw)
    assert not isinstance(normalized, LessonActivationSkip), normalized
    return _as_selection_candidate(normalized)


def _request(task, *keywords):
    return CodingKnowledgeRequest(
        task_reference=task, ecosystem_hints=("agent-os",),
        capability_keywords=keywords, specialized_knowledge_required=True,
    )


POSITIVE = _request(
    "Lesson retrieval returned no qualified lesson for this repair; continue "
    "without inventing replacement guidance.",
    "lesson retrieval", "no qualified lesson", "replacement guidance",
)
NEAR_MISS = _request(
    "A verified lesson record is present and only its ranking order is disputed.",
    "lesson retrieval", "ranking order", "verified record",
)
# Matches only LL-39's Applies To metadata, not anything it is about.
METADATA_ONLY = _request("reviewed task", "notion")


def _selected(request, raw):
    decision = select_coding_knowledge(request, (_candidate(raw),))
    return [item.candidate.knowledge_id for item in decision.selected], decision


class Ll39SelectionTests(unittest.TestCase):
    def test_positive_case_selects_ll39_only_after_the_entry(self):
        self.assertEqual(_match_candidate(POSITIVE, _candidate(_before_row()))[0], 0)
        self.assertEqual(_selected(POSITIVE, _before_row())[0], [])
        self.assertEqual(
            _match_candidate(POSITIVE, _candidate(_after_row())), (2, EVIDENCE))
        ids, decision = _selected(POSITIVE, _after_row())
        self.assertEqual(ids, ["LL-39"])
        self.assertIs(decision.sufficiency_status, SufficiencyStatus.SUFFICIENT)
        self.assertEqual(decision.selected[0].reason_codes, EVIDENCE)

    def test_near_miss_fires_the_exclusion(self):
        self.assertEqual(
            _match_candidate(NEAR_MISS, _candidate(_after_row())),
            (0, ("applicability-exclusion-fired",)),
        )
        self.assertEqual(_selected(NEAR_MISS, _after_row())[0], [])

    def test_metadata_only_hint_stops_selecting(self):
        # Today the empty cases let a metadata keyword select LL-39.
        self.assertEqual(
            _match_candidate(METADATA_ONLY, _candidate(_before_row())),
            (1, ("keyword-overlap",)),
        )
        self.assertEqual(_selected(METADATA_ONLY, _before_row())[0], ["LL-39"])
        # With the entry, applicability evidence decides and it does not hold.
        self.assertEqual(
            _match_candidate(METADATA_ONLY, _candidate(_after_row())),
            (0, ("applicability-conditions-unsatisfied",)),
        )
        self.assertEqual(_selected(METADATA_ONLY, _after_row())[0], [])

    def test_a_retrieval_failure_alone_selects_ll39(self):
        # The positive clause is about failed retrieval, not only about
        # replacement guidance: this request names no guidance at all.
        request = _request(
            "Lesson retrieval failed and returned no qualified lesson for this repair.",
            "lesson retrieval", "no qualified lesson",
        )
        self.assertEqual(_match_candidate(request, _candidate(_after_row())), (2, EVIDENCE))
        self.assertEqual(_selected(request, _after_row())[0], ["LL-39"])

    def test_each_half_of_the_exclusion_fires_on_its_own(self):
        positive = ("Lesson retrieval returned no qualified lesson and replacement "
                    "guidance must not be invented; ")
        for extra, keyword in (("only ranking order is disputed.", "ranking order"),
                               ("a verified record is present.", "verified record")):
            with self.subTest(keyword=keyword):
                request = _request(positive + extra, "no qualified lesson",
                                   "replacement guidance", keyword)
                self.assertEqual(
                    _match_candidate(request, _candidate(_after_row())),
                    (0, ("applicability-exclusion-fired",)),
                )

    def test_positive_case_selects_through_the_retrieval_orchestrator(self):
        def read(row):
            return lambda query: {"results": [row], "has_more": False, "next_cursor": None}

        after = orchestrate_lesson_retrieval(POSITIVE, execute_read=read(_after_row()))
        self.assertIs(after.lesson_retrieval_status, LessonRetrievalStatus.SUFFICIENT)
        self.assertEqual(after.selected_lesson_ids, ("LL-39",))
        before = orchestrate_lesson_retrieval(POSITIVE, execute_read=read(_before_row()))
        self.assertEqual(before.selected_lesson_ids, ())


if __name__ == "__main__":
    unittest.main()
