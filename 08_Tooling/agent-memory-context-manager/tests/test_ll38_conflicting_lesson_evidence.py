"""LL-38: ambiguous lesson identity and revision evidence must fail closed.

Test the public CKR7 evaluation boundary, not internal helper implementation.
These cases are intentionally independent of the existing unit test fixtures.
"""
from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness
from agent_memory_context_manager.lesson_enrichment import (
    CurrentLessonEvidence,
    EvidenceEffect,
    LessonEnrichmentDisposition,
    RelatedGitHubEvidence,
    evaluate_lesson_enrichment,
)


def _lesson(**overrides):
    fields = {
        "lesson_id": "LL-11",
        "source_revision": "2026-12-01T10:00:00Z",
        "title": "Preserve source evidence",
        "ecosystem": "python",
        "capability_kind": "lesson-maintenance",
        "what_happened": "The old evidence was mixed.",
        "what_to_do_next_time": "Verify exact sources.",
        "guardrail": "Refuse stale provenance.",
        "canonical_github_refs": ("issue:1",),
        "evidence_refs": ("pr:1",),
        "origin_refs": ("issue:1",),
        "currentness": KnowledgeCurrentness.CURRENT,
    }
    fields.update(overrides)
    return CurrentLessonEvidence(**fields)


def _revision_guardrail(reference: str, value: str):
    return RelatedGitHubEvidence(
        reference=reference,
        effect=EvidenceEffect.ADDS_GUARDRAIL,
        canonical_github_refs=(reference,),
        evidence_refs=(reference,),
        revised_guardrail=value,
    )


def test_ll38_same_identity_with_conflicting_revision_refuses_consolidation():
    base = _lesson()
    conflicting = _lesson(source_revision="2026-12-03T10:00:00Z")
    result = evaluate_lesson_enrichment(base, (), (conflicting,))
    assert result.disposition is LessonEnrichmentDisposition.MANUAL_REVIEW
    assert result.reason_codes == ("consolidation-identity-conflict",)
    assert result.proposal is None
    assert result.lessons_consolidated == 0


def test_ll38_same_identity_even_with_same_revision_is_not_a_second_lesson():
    base = _lesson()
    result = evaluate_lesson_enrichment(base, (), (base,))
    assert result.disposition is LessonEnrichmentDisposition.MANUAL_REVIEW
    assert result.reason_codes == ("consolidation-identity-conflict",)
    assert result.proposal is None


def test_ll38_two_compatible_candidates_with_conflicting_revisions_refused():
    others = (
        _lesson(lesson_id="LL-12", source_revision="2026-12-02T10:00:00Z"),
        _lesson(lesson_id="LL-12", source_revision="2026-12-03T10:00:00Z"),
    )
    result = evaluate_lesson_enrichment(_lesson(), (), others)
    assert result.disposition is LessonEnrichmentDisposition.MANUAL_REVIEW
    assert result.reason_codes == ("consolidation-identity-conflict",)
    assert result.proposal is None


def test_ll38_conflicting_guardrail_revisions_refused_in_both_orders():
    left = _revision_guardrail("pr:2", "Require a current source SHA.")
    right = _revision_guardrail("pr:3", "Require manual review of old sources.")
    for evidence in ((left, right), (right, left)):
        result = evaluate_lesson_enrichment(_lesson(), evidence)
        assert result.disposition is LessonEnrichmentDisposition.MANUAL_REVIEW
        assert result.reason_codes == ("conflicting-evidence-revisions",)
        assert result.proposal is None


def test_ll38_agreeing_guardrail_proposals_remain_eligible():
    updates = (
        _revision_guardrail("pr:2", "Verify immutable source revision."),
        _revision_guardrail("pr:3", "Verify immutable source revision."),
    )
    result = evaluate_lesson_enrichment(_lesson(), updates)
    assert result.disposition is LessonEnrichmentDisposition.ENRICH_EXISTING
    assert result.proposal is not None
    assert result.proposal.guardrail == "Verify immutable source revision."


def test_ll38_two_distinct_compatible_current_lessons_still_consolidate():
    other = _lesson(
        lesson_id="LL-12",
        source_revision="2026-12-03T10:00:00Z",
        canonical_github_refs=("issue:2",),
    )
    result = evaluate_lesson_enrichment(_lesson(), (), (other,))
    assert result.disposition is LessonEnrichmentDisposition.CONSOLIDATE_COMPATIBLE
    assert result.proposal is not None
    assert result.proposal.consolidated_from == ("LL-12",)
    assert result.lessons_consolidated == 1
