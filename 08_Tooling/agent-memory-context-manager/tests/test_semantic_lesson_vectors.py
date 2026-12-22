"""Contract tests for real CKR11 lesson vector discovery (not synthetic IDs)."""
from dataclasses import replace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest, KnowledgeCurrentness,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
from agent_memory_context_manager.semantic_lesson_vectors import (
    LoopbackOllamaEmbeddings, SemanticVectorUnavailable,
    find_real_lesson_vectors, _unit_vector,
)


def lesson(identity="LL-101", revision="rev-1", **overrides):
    row = LessonRecordEvidence(
        lesson_id=identity, source_revision=revision, title="repair flaky timeout",
        ecosystem="Python", capability_kind="testing", status="Applied",
        surface_before_work=True, currentness=KnowledgeCurrentness.CURRENT,
        what_to_do_next_time="retry bounded failed jobs",
        guardrail="verify original run and commit", canonical_github_refs=(
            "https://github.com/Blummer92/agent-os/pull/4462",),
        evidence_refs=(), keywords=("timeouts",),
    )
    return replace(row, **overrides)


def embed(texts):
    return tuple(
        (1.0, 0.0) if "timeout" in text else (0.0, 1.0)
        for text in texts
    )


def request():
    return CodingKnowledgeRequest(task_reference="fix timeout handling")


def search(rows, **kwargs):
    return find_real_lesson_vectors(
        request(), rows, complete_snapshot=True, embed_local=embed,
        dimensions=2, **kwargs,
    )


def test_real_lesson_identity_revision_and_non_authority():
    rows = (lesson(), lesson("LL-102", title="images", keywords=("graphics",),
                             what_to_do_next_time="render", guardrail="verify frames"))
    leads = search(rows)
    assert [(x.lesson_id, x.source_revision) for x in leads] == [("LL-101", "rev-1")]
    assert leads[0].similarity == 1.0
    assert leads[0].authoritative is False


def test_complete_canonical_snapshot_required():
    with pytest.raises(SemanticVectorUnavailable, match="snapshot-required"):
        find_real_lesson_vectors(request(), (lesson(),), complete_snapshot=False,
                                 embed_local=embed, dimensions=2)


@pytest.mark.parametrize("kwargs", [
    {"archived": True}, {"surface_before_work": False},
    {"currentness": KnowledgeCurrentness.STALE},
    {"currentness": KnowledgeCurrentness.UNVERIFIABLE},
    {"authority_conflict": True}, {"canonical_github_refs": ()},
])
def test_unqualified_rows_never_embedded(kwargs):
    def forbidden(_):
        pytest.fail("ineligible record embedded")
    assert find_real_lesson_vectors(
        request(), (lesson(**kwargs),), complete_snapshot=True,
        embed_local=forbidden, dimensions=2) == ()


def test_conflicting_revisions_fail_closed():
    with pytest.raises(SemanticVectorUnavailable, match="conflicting-revision"):
        search((lesson(), lesson(revision="rev-2")))


def test_duplicate_revision_deduplicates():
    assert len(search((lesson(), lesson()))) == 1


def test_embedding_failure_is_sanitized():
    def bad(_):
        raise RuntimeError("private model failure")
    with pytest.raises(SemanticVectorUnavailable, match="^vector-model-unavailable$"):
        find_real_lesson_vectors(
            request(), (lesson(),), complete_snapshot=True,
            embed_local=bad, dimensions=2)


@pytest.mark.parametrize("vector", [
    (), (0.0, 0.0), (float("nan"), 0.0),
    (float("inf"), 1.0), (True, 1.0), (10**400, 0.0),
])
def test_malformed_embeddings_refused(vector):
    with pytest.raises(SemanticVectorUnavailable):
        _unit_vector(vector, 2)


def test_invalid_embedding_model_refused():
    with pytest.raises(ValueError, match="model-pin-required"):
        LoopbackOllamaEmbeddings(model="anything:latest", dimensions=768)


def test_all_records_are_embedded_without_lexical_prefilter():
    rows = tuple(lesson(f"LL-{n}", title=f"document {n}",
                        keywords=("general",),
                        what_to_do_next_time="review", guardrail="verify") for n in range(33))
    batches = []
    def observe(batch):
        batches.append(batch)
        return tuple((1.0, 0.0) for _ in batch)
    leads = find_real_lesson_vectors(
        request(), rows, complete_snapshot=True, embed_local=observe, dimensions=2)
    assert len(batches) == 3
    assert sum(len(b) for b in batches) == 34
    assert len(leads) == 5
    assert all(x.authoritative is False for x in leads)
