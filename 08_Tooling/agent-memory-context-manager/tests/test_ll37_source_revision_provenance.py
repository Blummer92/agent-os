"""LL-37: advisory evidence cannot invent or replace a source revision.

A GitHub supporting reference is not the verified revision identifier of the
retrieved lesson; it must be preserved separately from the original revision.
"""
from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness
from agent_memory_context_manager.lesson_enrichment import (
    CurrentLessonEvidence,
    EvidenceEffect,
    LessonEnrichmentDisposition,
    RelatedGitHubEvidence,
    evaluate_lesson_enrichment,
)


SOURCE_REVISION = "2026-12-10T15:00:56.624Z"


def lesson(**kwargs):
    values = dict(
        lesson_id="LL-37", source_revision=SOURCE_REVISION,
        title="Preserve source provenance", ecosystem="python",
        capability_kind="lesson-provenance",
        what_happened="Retrieved metadata lost its authoritative revision.",
        what_to_do_next_time="Keep source revision distinct from supporting links.",
        guardrail="Do not infer source revision from a GitHub reference.",
        canonical_github_refs=("https://github.com/Blummer92/agent-os/issues/1364",),
        evidence_refs=("https://github.com/Blummer92/agent-os/pull/1366",),
        origin_refs=("https://github.com/Blummer92/agent-os/issues/1364",),
        currentness=KnowledgeCurrentness.CURRENT,
    )
    values.update(kwargs)
    return CurrentLessonEvidence(**values)


def evidence(reference, effect=EvidenceEffect.CONFIRMS, **kwargs):
    return RelatedGitHubEvidence(
        reference=reference, effect=effect,
        canonical_github_refs=(reference,), evidence_refs=(reference,), **kwargs,
    )


def test_ll37_confirming_evidence_never_changes_verified_source_revision():
    result = evaluate_lesson_enrichment(lesson(), (
        evidence("https://github.com/Blummer92/agent-os/pull/4512"),))
    assert result.disposition is LessonEnrichmentDisposition.UNCHANGED
    assert result.proposal.source_revision == SOURCE_REVISION
    assert "https://github.com/Blummer92/agent-os/pull/4512" in result.proposal.new_supporting_refs


def test_ll37_new_guardrail_remains_bound_to_original_source_revision():
    result = evaluate_lesson_enrichment(lesson(), (
        evidence(
            "https://github.com/Blummer92/agent-os/pull/4512",
            EvidenceEffect.ADDS_GUARDRAIL,
            revised_guardrail="Retain original source revisions and proposal provenance.",
        ),))
    assert result.disposition is LessonEnrichmentDisposition.ENRICH_EXISTING
    assert result.proposal.source_revision == SOURCE_REVISION
    assert result.proposal.authority_created is False
    assert result.proposal.publication_or_revision_authorized is False


def test_ll37_reference_order_cannot_spoof_a_projected_ckr6_revision():
    first = evidence("https://github.com/Blummer92/agent-os/pull/4512")
    second = evidence("https://github.com/Blummer92/agent-os/issues/4513")
    for changes in ((first, second), (second, first)):
        result = evaluate_lesson_enrichment(lesson(), changes)
        assert result.proposal.source_revision == SOURCE_REVISION
        projected = result.proposal.to_lesson_record_evidence()
        assert projected.source_revision == SOURCE_REVISION
        assert set(result.proposal.new_supporting_refs) == {first.reference, second.reference}


def test_ll37_superseded_synthesis_retains_original_revision_and_fails_closed():
    result = evaluate_lesson_enrichment(lesson(), (
        evidence("https://github.com/Blummer92/agent-os/pull/4512", EvidenceEffect.SUPERSEDES),
    ))
    assert result.disposition is LessonEnrichmentDisposition.SUPERSEDE_EXISTING
    assert result.proposal.source_revision == SOURCE_REVISION
    assert result.proposal.currentness is KnowledgeCurrentness.STALE
    assert result.proposal.surface_before_work is False


def test_ll37_compatible_distinct_lesson_consolidation_preserves_origin_refs():
    other = lesson(
        lesson_id="LL-99",
        source_revision="2026-12-11T15:00:56.624Z",
        origin_refs=("https://github.com/Blummer92/agent-os/issues/1370",),
    )
    result = evaluate_lesson_enrichment(lesson(), (), (other,))
    assert result.disposition is LessonEnrichmentDisposition.CONSOLIDATE_COMPATIBLE
    assert result.proposal.source_revision == SOURCE_REVISION
    assert result.proposal.origin_refs == tuple(sorted(set(lesson().origin_refs + other.origin_refs)))
    assert result.proposal.consolidated_from == ("LL-99",)
