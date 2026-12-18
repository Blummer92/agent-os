"""Issue #4375: distinguish mechanism relevance from generic task vocabulary.

Synthetic, pure CKR2 fixtures. No private lesson text, Notion access, provider
invocation, or production selector change. This regression may initially fail:
a red negative is evidence for separate policy review, not authorization to
relax the assertion or modify the selector.
"""

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    SufficiencyStatus,
    select_coding_knowledge,
)


def _synthetic_lesson(knowledge_id: str, documented_case: str) -> CodingKnowledgeCandidate:
    return CodingKnowledgeCandidate(
        knowledge_id=knowledge_id,
        source_system="synthetic-fixture",
        source_revision="fixture-revision-1",
        currentness=KnowledgeCurrentness.CURRENT,
        name=knowledge_id,
        ecosystem="agent-os",
        library_name=None,
        capability_kind="historical-review",
        keywords=(),
        use_when=("Review the documented mechanism before changing code.",),
        avoid_when=(),
        canonical_github_refs=("https://github.com/Blummer92/agent-os/issues/4375",),
        applicability_cases=(documented_case,),
    )


def test_4375_specific_applicability_qualifies_but_generic_exact_head_does_not():
    """A generic workflow phrase must not establish lesson/task materiality.

    The task contains "exact head" incidentally; its requested code change
    concerns the canonical CKR2 lesson selector and relevance evidence.
    Both candidate records are valid/current and have a source reference,
    so the contrast isolates applicability rather than provenance or age.
    """
    request = CodingKnowledgeRequest(
        task_reference="#4375 canonical CKR2 lesson relevance regression",
        ecosystem_hints=("agent-os",),
        language_hints=("python",),
        capability_keywords=(
            "canonical selector lesson applicability",
            "exact head",
        ),
        specialized_knowledge_required=True,
    )
    task_specific = _synthetic_lesson(
        "fixture-selector-applicability",
        "canonical selector lesson applicability",
    )
    generic_only = _synthetic_lesson(
        "fixture-unrelated-pr-audit",
        "exact head",
    )

    positive = select_coding_knowledge(request, (task_specific,))
    assert positive.sufficiency_status is SufficiencyStatus.SUFFICIENT
    assert positive.knowledge_refs == ("fixture-selector-applicability",)
    assert positive.selected[0].reason_codes == ("applicability-evidence-text-match",)

    negative = select_coding_knowledge(request, (generic_only,))
    assert negative.sufficiency_status is SufficiencyStatus.INSUFFICIENT
    assert negative.selected == ()
    assert negative.reason_codes == ("no-relevant-candidate",)

    together = select_coding_knowledge(request, (task_specific, generic_only))
    assert together.knowledge_refs == ("fixture-selector-applicability",)
