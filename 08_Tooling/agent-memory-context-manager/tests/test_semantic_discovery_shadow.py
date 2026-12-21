"""Offline Phase 5 synthetic semantic evaluation and adversarial controls."""
import math

import pytest

from agent_memory_context_manager.semantic_discovery_shadow import (
    SemanticFixture, evaluate_synthetic_semantic_discovery,
)

FIXTURES = (
    SemanticFixture("PR-2", "authentication session token"),
    SemanticFixture("PR-1", "session token renewal"),
    SemanticFixture("PR-3", "render images"),
)


def local_embed(hint):
    if "session" in hint or "authentication" in hint:
        return (1.0, 0.0, 0.0)
    if "render" in hint:
        return (0.0, 1.0, 0.0)
    return (0.0, 0.0, 1.0)


def test_disabled_never_calls_embedder_or_reads_fixtures():
    def forbidden(_):
        pytest.fail("disabled vector shadow invoked embedder")
    result = evaluate_synthetic_semantic_discovery(
        "session", object(), embed_local=forbidden)
    assert (result.state, result.reason) == (
        "unscorable", "semantic-shadow-disabled")
    assert result.unqualified_semantic_leads == ()
    assert result.selection_authorized is False


def test_synthetic_ranking_is_deterministic_and_advisory_only():
    a = evaluate_synthetic_semantic_discovery(
        "session", FIXTURES, embed_local=local_embed, enabled=True)
    b = evaluate_synthetic_semantic_discovery(
        "session", list(reversed(FIXTURES)),
        embed_local=local_embed, enabled=True)
    assert a == b
    assert [x.identity for x in a.unqualified_semantic_leads] == [
        "PR-1", "PR-2", "PR-3"]
    assert a.unqualified_semantic_leads[0].cosine_similarity == 1.0
    assert a.unqualified_semantic_leads[-1].cosine_similarity == 0.0
    assert all(lead.authoritative is False
               for lead in a.unqualified_semantic_leads)
    assert a.selection_authorized is False
    assert a.embedding_runtime_approved is False
    assert len(a.corpus_sha256) == 64
    assert not hasattr(a, "selected_lesson_ids")


def test_top_k_exact_and_stable():
    result = evaluate_synthetic_semantic_discovery(
        "session", FIXTURES, embed_local=local_embed,
        top_k=1, enabled=True)
    assert [x.identity for x in result.unqualified_semantic_leads] == ["PR-1"]


@pytest.mark.parametrize("vector", [
    (), (0, 0), (float("nan"), 1), (float("inf"), 1),
    (True, 1), [1.0, 0.0], (1e7, 0), ("1", 0),
])
def test_malformed_or_zero_vectors_refused(vector):
    with pytest.raises(ValueError, match="semantic-vector-invalid"):
        evaluate_synthetic_semantic_discovery(
            "session", FIXTURES,
            embed_local=lambda _: vector, enabled=True)


def test_mismatched_dimensions_fail_closed():
    with pytest.raises(ValueError, match="semantic-dimension-mismatch"):
        evaluate_synthetic_semantic_discovery(
            "session", FIXTURES, enabled=True,
            embed_local=lambda text: (1.0, 0.0) if text == "session"
            else (1.0, 0.0, 0.0))


@pytest.mark.parametrize("bad", [
    [], (), None, "text", [SemanticFixture("PR-1", "x")] * 2,
    [SemanticFixture("PR-1", "x"), SemanticFixture("PR-1", "y")],
    [SemanticFixture("PR-1", "private: secret")],
])
def test_invalid_corpus_or_private_style_hint_refused(bad):
    with pytest.raises(ValueError):
        evaluate_synthetic_semantic_discovery(
            "session", bad, embed_local=local_embed, enabled=True)


@pytest.mark.parametrize("top_k", [0, 11, True, "5"])
def test_invalid_top_k_refused(top_k):
    with pytest.raises(ValueError, match="semantic-experiment-invalid"):
        evaluate_synthetic_semantic_discovery(
            "session", FIXTURES, embed_local=local_embed,
            top_k=top_k, enabled=True)


def test_invalid_query_refused_before_embedder():
    with pytest.raises(ValueError, match="semantic-hint-invalid"):
        evaluate_synthetic_semantic_discovery(
            "secret: token", FIXTURES,
            embed_local=lambda _: pytest.fail("must not embed"),
            enabled=True)


def test_finite_vector_cosine_normalization():
    def embed(value):
        return (2.0, 0.0) if value == "session" else (4.0, 0.0)
    result = evaluate_synthetic_semantic_discovery(
        "session", (SemanticFixture("PR-1", "token"),),
        embed_local=embed, enabled=True)
    assert math.isclose(
        result.unqualified_semantic_leads[0].cosine_similarity, 1.0)
