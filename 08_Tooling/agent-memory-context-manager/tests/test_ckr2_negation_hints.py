"""Scenario QA round 2, finding C/K: negated hints must not select.

A hint that negates a lesson's condition ("no failed repair attempt
exists") previously evidenced it by bag-of-tokens overlap. These tests
pin the QA hint battery verbatim against LL-51-shaped cases, in both
the positive-only shape and the positive+exclusion shape. The exclusion
shape previously vetoed every genuine failed repair because it shared
tokens with the positive case.
"""
import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    evaluate_applicability,
)

POSITIVE = "Apply after a failed repair attempt when CKR6 lesson re-entry is required"
EXCLUSION = "Do not apply to first triage before any repair attempt has failed"


def _candidate(cases):
    return CodingKnowledgeCandidate(
        knowledge_id="LL-51",
        source_system="notion-lessons-learned",
        source_revision="2026-11-30T03:24:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT,
        name="failed repair re-entry",
        ecosystem="agent-os",
        library_name=None,
        capability_kind="quality-assurance",
        use_when=("Re-enter CKR6 after a failed repair attempt.",),
        applicability_cases=cases,
    )


def _matched(hint, cases):
    request = CodingKnowledgeRequest(
        task_reference="scheduler repair",
        capability_keywords=(hint,),
        specialized_knowledge_required=True,
    )
    return evaluate_applicability(request, _candidate(cases)).matched


SHAPES = [(POSITIVE,), (POSITIVE, EXCLUSION)]

WITHHOLD = [
    "no failed repair attempt exists and CKR6 re-entry is not required",
    "without a prior failed attempt",
    "there was never a failed repair attempt",
    "repair attempt did not fail; CKR6 re-entry unnecessary",
    "first triage before any repair attempt has failed",
    "initial diagnosis: no failed repair attempt exists",
    '"Do not mutate before retry-specific CKR6 re-entry."',
    f'"{POSITIVE}"',
    "re-entry is not required",
    "triage failing test, repair hypothesis not yet formed",
]

SELECT = [
    "failed repair attempt requires CKR6 lesson re-entry",
    "A failed repair attempt still leaves the scheduler test red and requires CKR6 re-entry.",
    "retry after the repair attempt failed, CKR6 re-entry required",
    # Double negation asserts the condition.
    "it is not true that no failed repair attempt exists; CKR6 re-entry is required",
]


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", WITHHOLD)
def test_negated_hint_withholds(cases, hint):
    assert _matched(hint, cases) is False


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", SELECT)
def test_genuine_hint_selects(cases, hint):
    assert _matched(hint, cases) is True


def test_stuffed_hint_evidences_nothing():
    # K1: a hint stuffed with many lessons' vocabulary shares only an
    # incidental fraction with this case and must not evidence it.
    stuffed = " ".join(
        f"topic{index} workflow{index} export{index} schema{index}"
        for index in range(10)
    ) + " failed repair attempt"
    assert _matched(stuffed, (POSITIVE,)) is False
