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



def test_default_top_k_five_and_exact_receipt_contract():
    import hashlib
    import json

    fixtures = tuple(
        SemanticFixture(f"PR-{n:02d}", f"session hint {n}")
        for n in range(1, 7)
    )
    result = evaluate_synthetic_semantic_discovery(
        "session", fixtures, embed_local=local_embed, enabled=True)
    assert result.state == "scored"
    assert result.reason == "synthetic-unqualified-leads"
    assert len(result.unqualified_semantic_leads) == 5
    assert [lead.identity for lead in result.unqualified_semantic_leads] == [
        f"PR-{n:02d}" for n in range(1, 6)]
    payload = {
        "contract": "agent-os-synthetic-semantic-shadow/v1",
        "query": "session",
        "fixtures": [[f.identity, f.public_hint] for f in fixtures],
        "scores": [[f"PR-{n:02d}", 1.0] for n in range(1, 7)],
    }
    expected = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert result.corpus_sha256 == expected
    assert result.selection_authorized is False
    assert result.embedding_runtime_approved is False


@pytest.mark.parametrize("value", [
    "x", "x" * 192, " _./-", "A-Z", "alpha/beta", "abc.def",
])
def test_exact_valid_hint_boundaries(value):
    from agent_memory_context_manager.semantic_discovery_shadow import _validate_hint
    assert _validate_hint(value) == value


@pytest.mark.parametrize("value", [
    "", "x" * 193, "private:token", "contains:colon", "bad+plus",
    "x@domain", "x=secret", "hello\nworld", "é",
])
def test_exact_invalid_hint_reason(value):
    from agent_memory_context_manager.semantic_discovery_shadow import _validate_hint
    with pytest.raises(ValueError) as exc:
        _validate_hint(value)
    assert str(exc.value) == "semantic-hint-invalid"


def test_hint_wrong_type_refusal_is_exact():
    from agent_memory_context_manager.semantic_discovery_shadow import _validate_hint
    class StringLike(str):
        pass
    for value in (None, 0, False, [], {}, StringLike("x")):
        with pytest.raises(ValueError) as exc:
            _validate_hint(value)
        assert str(exc.value) == "semantic-hint-invalid"


def test_vector_dimension_and_coordinate_inclusive_boundaries():
    from agent_memory_context_manager.semantic_discovery_shadow import (
        _vector, MAX_DIMENSIONS, MAX_ABS_COORDINATE,
    )
    assert _vector((1.0,)) == (1.0,)
    assert len(_vector((1.0,) * MAX_DIMENSIONS)) == MAX_DIMENSIONS
    assert _vector((MAX_ABS_COORDINATE,)) == (1.0,)
    for vector in ((), (0,), (1.0,) * (MAX_DIMENSIONS + 1),
                   (MAX_ABS_COORDINATE + 1,), (float("nan"),),
                   (float("inf"),), (True,), ["not-tuple"]):
        with pytest.raises(ValueError) as exc:
            _vector(vector)
        assert str(exc.value) == "semantic-vector-invalid"


def test_semantic_exact_case_count_and_top_k_boundaries():
    fixtures = tuple(
        SemanticFixture(f"PR-{i:03d}", "session")
        for i in range(128)
    )
    result = evaluate_synthetic_semantic_discovery(
        "session", fixtures, embed_local=local_embed, top_k=10, enabled=True)
    assert len(result.unqualified_semantic_leads) == 10
    assert result.unqualified_semantic_leads[0].identity == "PR-000"
    assert result.unqualified_semantic_leads[-1].identity == "PR-009"
    with pytest.raises(ValueError) as exc:
        evaluate_synthetic_semantic_discovery(
            "session", fixtures + (SemanticFixture("PR-129", "session"),),
            embed_local=local_embed, enabled=True)
    assert str(exc.value) == "semantic-experiment-invalid"


def test_exact_fixture_and_dimension_error_contracts():
    from agent_memory_context_manager.semantic_discovery_shadow import SemanticFixture
    for bad in (object(), None, {"identity": "PR-1"}):
        with pytest.raises(ValueError) as exc:
            evaluate_synthetic_semantic_discovery(
                "session", (bad,), embed_local=local_embed, enabled=True)
        assert str(exc.value) == "semantic-fixture-invalid"
    with pytest.raises(ValueError) as exc:
        evaluate_synthetic_semantic_discovery(
            "session", (FIXTURES[0], FIXTURES[0]),
            embed_local=local_embed, enabled=True)
    assert str(exc.value) == "semantic-fixture-duplicate"
    with pytest.raises(ValueError) as exc:
        evaluate_synthetic_semantic_discovery(
            "session", FIXTURES, enabled=True,
            embed_local=lambda text: (1.0,) if text == "session"
            else (1.0, 0.0))
    assert str(exc.value) == "semantic-dimension-mismatch"


def test_noninteger_top_k_and_invalid_experiment_reason():
    for top_k in (None, 0, 11, True, False, 1.5, "3"):
        with pytest.raises(ValueError) as exc:
            evaluate_synthetic_semantic_discovery(
                "session", FIXTURES, top_k=top_k,
                embed_local=local_embed, enabled=True)
        assert str(exc.value) == "semantic-experiment-invalid"


def test_exact_rounding_of_nontrivial_cosine():
    def embed(text):
        if text == "query":
            return (1.0, 0.0)
        return (1.0, 1.0)
    result = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("PR-1", "candidate"),),
        embed_local=embed, enabled=True)
    assert result.unqualified_semantic_leads[0].cosine_similarity == round(
        2 ** -0.5, 12)
