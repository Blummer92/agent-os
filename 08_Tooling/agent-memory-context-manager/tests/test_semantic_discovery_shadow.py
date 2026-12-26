"""Offline Phase 5 synthetic semantic evaluation and adversarial controls."""
import math
from dataclasses import fields, FrozenInstanceError

import pytest

from agent_memory_context_manager.semantic_discovery_shadow import (
    SemanticFixture, evaluate_synthetic_semantic_discovery,
    MAX_RECORDS, MAX_DIMENSIONS, MAX_TOP_K, MAX_INPUT_CHARS,
    MAX_ABS_COORDINATE, UnqualifiedSemanticLead, SemanticShadowResult,
    _validate_hint, _validate_synthetic_identity, _vector,
)

FIXTURES = (
    SemanticFixture("SYN-2", "authentication session token"),
    SemanticFixture("SYN-1", "session token renewal"),
    SemanticFixture("SYN-3", "render images"),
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
    # Zero-similarity results must not be promoted into advisory leads.
    assert [x.identity for x in a.unqualified_semantic_leads] == [
        "SYN-1", "SYN-2"]
    assert a.unqualified_semantic_leads[0].cosine_similarity == 1.0
    assert len(a.unqualified_semantic_leads) == 2
    assert all(lead.authoritative is False
               for lead in a.unqualified_semantic_leads)
    assert a.selection_authorized is False
    assert a.embedding_runtime_approved is False
    assert not hasattr(a, "corpus_sha256")
    assert not hasattr(a, "selected_lesson_ids")


def test_top_k_exact_and_stable():
    result = evaluate_synthetic_semantic_discovery(
        "session", FIXTURES, embed_local=local_embed,
        top_k=1, enabled=True)
    assert [x.identity for x in result.unqualified_semantic_leads] == ["SYN-1"]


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
    [], (), None, "text", [SemanticFixture("SYN-1", "x")] * 2,
    [SemanticFixture("SYN-1", "x"), SemanticFixture("SYN-1", "y")],
    [SemanticFixture("SYN-1", "private: secret")],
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
        "session", (SemanticFixture("SYN-1", "token"),),
        embed_local=embed, enabled=True)
    assert math.isclose(
        result.unqualified_semantic_leads[0].cosine_similarity, 1.0)



def test_default_top_k_five_and_no_reversible_receipt():
    fixtures = tuple(SemanticFixture(f"SYN-{n:02d}", f"session hint {n}") for n in range(1, 7))
    result = evaluate_synthetic_semantic_discovery(
        "session", fixtures, embed_local=local_embed, enabled=True)
    assert result.state == "scored"
    assert result.reason == "synthetic-unqualified-leads"
    assert len(result.unqualified_semantic_leads) == 5
    assert [lead.identity for lead in result.unqualified_semantic_leads] == [
        f"SYN-{n:02d}" for n in range(1, 6)]
    assert not hasattr(result, "corpus_sha256")
    assert result.selection_authorized is False
    assert result.embedding_runtime_approved is False

@pytest.mark.parametrize("value", [
    "x", "x" * 192, "X _./-", "A-Z", "alpha/beta", "abc.def",
])
def test_exact_valid_hint_boundaries(value):
    from agent_memory_context_manager.semantic_discovery_shadow import _validate_hint
    assert _validate_hint(value) == value


@pytest.mark.parametrize("value", [
    "", "x" * 193, "private:token", "contains:colon", "bad+plus",
    "x@domain", "x=secret", "hello\nworld", "é",
    " ", "...", "/", "../../etc/passwd", "alpha..beta", " leading", "trailing ",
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
        SemanticFixture(f"SYN-{i:03d}", "session")
        for i in range(128)
    )
    result = evaluate_synthetic_semantic_discovery(
        "session", fixtures, embed_local=local_embed, top_k=10, enabled=True)
    assert len(result.unqualified_semantic_leads) == 10
    assert result.unqualified_semantic_leads[0].identity == "SYN-000"
    assert result.unqualified_semantic_leads[-1].identity == "SYN-009"
    with pytest.raises(ValueError) as exc:
        evaluate_synthetic_semantic_discovery(
            "session", fixtures + (SemanticFixture("SYN-129", "session"),),
            embed_local=local_embed, enabled=True)
    assert str(exc.value) == "semantic-experiment-invalid"


def test_exact_fixture_and_dimension_error_contracts():
    from agent_memory_context_manager.semantic_discovery_shadow import SemanticFixture
    for bad in (object(), None, {"identity": "SYN-1"}):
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
        "query", (SemanticFixture("SYN-1", "candidate"),),
        embed_local=embed, enabled=True)
    assert result.unqualified_semantic_leads[0].cosine_similarity == round(
        2 ** -0.5, 12)


def test_unforgeable_authority_constructor_and_synthetic_identity():
    from agent_memory_context_manager.semantic_discovery_shadow import (
        UnqualifiedSemanticLead, SemanticShadowResult, MAX_RECORDS, MAX_DIMENSIONS, MAX_TOP_K,
    )
    assert (MAX_RECORDS, MAX_DIMENSIONS, MAX_TOP_K) == (128, 256, 10)
    for constructor, kwargs in (
        (UnqualifiedSemanticLead, dict(identity="SYN-1", cosine_similarity=0.4, authoritative=True)),
        (SemanticShadowResult, dict(state="scored", reason="x", selection_authorized=True)),
        (SemanticShadowResult, dict(state="scored", reason="x", embedding_runtime_approved=True)),
    ):
        with pytest.raises(TypeError):
            constructor(**kwargs)
    lead = UnqualifiedSemanticLead("SYN-1", 0.5)
    result = SemanticShadowResult("scored", "synthetic-unqualified-leads")
    assert lead.authoritative is False
    assert result.selection_authorized is False
    assert result.embedding_runtime_approved is False
    with pytest.raises(ValueError, match="semantic-fixture-identity-invalid"):
        evaluate_synthetic_semantic_discovery(
            "session", [SemanticFixture("LL-136", "session")],
            embed_local=local_embed, enabled=True)


def test_tiny_vector_cosine_is_bounded_and_scale_invariant():
    for number in (2.3e-162, 1e-161, 1e-200, 5e-324):
        result = evaluate_synthetic_semantic_discovery(
            "session", [SemanticFixture("SYN-1", "session")],
            embed_local=lambda _: (number, 0.0), enabled=True)
        assert result.unqualified_semantic_leads[0].cosine_similarity == 1.0


def test_oversized_integer_vector_always_raises_value_error():
    for x in (10**400, -(10**400)):
        with pytest.raises(ValueError, match="semantic-vector-invalid"):
            evaluate_synthetic_semantic_discovery(
                "session", [SemanticFixture("SYN-1", "session")],
                embed_local=lambda _: (x, 0.0), enabled=True)


def test_negative_score_abstains_without_claiming_authority():
    def embed(hint):
        return (1.0, 0.0) if hint == "query" else (-1.0, 0.0)
    result = evaluate_synthetic_semantic_discovery(
        "query", [SemanticFixture("SYN-1", "candidate")],
        embed_local=embed, enabled=True)
    assert result.state == "unscorable"
    assert result.reason == "no-positive-synthetic-leads"
    assert not result.unqualified_semantic_leads


def test_embed_callback_exception_is_sanitized():
    def embed(_):
        raise RuntimeError("secret-token-exposed")
    with pytest.raises(ValueError, match="^semantic-embedder-failed$"):
        evaluate_synthetic_semantic_discovery(
            "session", [SemanticFixture("SYN-1", "session")],
            embed_local=embed, enabled=True)


def test_rounding_does_not_reorder_unrounded_cosine():
    def embed(hint):
        if hint == "query": return (1.0, 0.0)
        if hint == "first": return (0.5, 3**0.5 / 2)
        return (0.5000000000004, (1-0.5000000000004**2)**0.5)
    result = evaluate_synthetic_semantic_discovery(
        "query", [SemanticFixture("SYN-AAA", "first"), SemanticFixture("SYN-ZZZ", "second")],
        embed_local=embed, enabled=True)
    assert result.unqualified_semantic_leads[0].identity == "SYN-ZZZ"


@pytest.mark.parametrize("enabled", [False, None, 0, 1, "True", object()])
def test_only_literal_true_enables_experiment(enabled):
    def forbidden(_):
        pytest.fail("disabled experiment invoked embedder")
    result = evaluate_synthetic_semantic_discovery(
        None, object(), embed_local=forbidden, enabled=enabled)
    assert result == SemanticShadowResult("unscorable", "semantic-shadow-disabled")


@pytest.mark.parametrize("hint", ["/alpha", "---", "___", "..a", "a..b", " a", "a ", "é", "a:b"])
def test_hint_alpha_and_position_rejection(hint):
    with pytest.raises(ValueError, match="^semantic-hint-invalid$"):
        _validate_hint(hint)


@pytest.mark.parametrize("hint", ["0", "1-2", "a.b", "a/b", "a//b", "a/",
                                  "./a", "a_b", "a - b", "x" * 192])
def test_hint_digit_and_punctuation_valid(hint):
    assert _validate_hint(hint) == hint


@pytest.mark.parametrize("identity,accepted", [
    ("SYN-", False), ("SYN-lower", False), ("SYN-A.B", False),
    ("SYN-A/B", False), ("SYN-A B", False), ("SYN-0", True),
    ("SYN-A_B", True), ("SYN-A-B", True), ("SYN--", True),
    ("SYN-_", True), ("SYN-" + "A" * 188, True),
    ("SYN-" + "A" * 189, False),
])
def test_identity_grammar_exact(identity, accepted):
    if accepted:
        assert _validate_synthetic_identity(identity) == identity
    else:
        with pytest.raises(ValueError) as exc:
            _validate_synthetic_identity(identity)
        assert str(exc.value) in (
            "semantic-hint-invalid", "semantic-fixture-identity-invalid")


@pytest.mark.parametrize("container", [
    (), {SemanticFixture("SYN-A", "a")},
    {"SYN-A": SemanticFixture("SYN-A", "a")},
    (x for x in (SemanticFixture("SYN-A", "a"),)), "SYN-A",
    type("TupleSubclass", (tuple,), {})((SemanticFixture("SYN-A", "a"),)),
    type("ListSubclass", (list,), {})((SemanticFixture("SYN-A", "a"),)),
])
def test_invalid_container_exact_failure(container):
    with pytest.raises(ValueError, match="^semantic-experiment-invalid$"):
        evaluate_synthetic_semantic_discovery(
            "query", container, enabled=True, embed_local=lambda _: (1.,))


@pytest.mark.parametrize("bad,reason", [
    (object(), "semantic-fixture-invalid"),
    (SemanticFixture("LL-1", "hint"), "semantic-fixture-identity-invalid"),
    (SemanticFixture("SYN-A", "bad:hint"), "semantic-hint-invalid"),
    (SemanticFixture("SYN-A", "hint"), "semantic-fixture-duplicate"),
])
def test_last_fixture_refuses_before_any_embedding(bad, reason):
    prior = SemanticFixture("SYN-A", "hint")
    with pytest.raises(ValueError) as exc:
        evaluate_synthetic_semantic_discovery(
            "query", (prior, bad), enabled=True,
            embed_local=lambda _: pytest.fail("validation reached embedder"))
    assert str(exc.value) == reason


def test_fixture_subclass_refused_and_constructor_validation_deferred():
    class FixtureChild(SemanticFixture):
        pass
    # Construction is a simple frozen value container; evaluation validates.
    assert SemanticFixture("LL-1", ":") == SemanticFixture("LL-1", ":")
    with pytest.raises(ValueError, match="^semantic-fixture-invalid$"):
        evaluate_synthetic_semantic_discovery(
            "query", (FixtureChild("SYN-A", "a"),),
            enabled=True, embed_local=lambda _: pytest.fail("called"))


def test_noncallable_and_callable_object_embedding():
    with pytest.raises(ValueError, match="^semantic-experiment-invalid$"):
        evaluate_synthetic_semantic_discovery(
            "query", (SemanticFixture("SYN-A", "a"),),
            enabled=True, embed_local=None)
    class Recorder:
        def __init__(self):
            self.seen = []
        def __call__(self, text):
            self.seen.append(text)
            return (1., 0.)
    recorder = Recorder()
    result = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "a"),),
        enabled=True, embed_local=recorder)
    assert recorder.seen == ["query", "a"]
    assert result.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 1.0),)


def test_reordered_fixtures_have_exact_identity_sorted_embedding_calls():
    items = (SemanticFixture("SYN-Z", "z"), SemanticFixture("SYN-A", "a"),
             SemanticFixture("SYN-M", "m"))
    calls = []
    def record(text):
        calls.append(text)
        return (1.0, 0.0)
    a = evaluate_synthetic_semantic_discovery(
        "query", items, enabled=True, embed_local=record)
    assert calls == ["query", "a", "m", "z"]
    calls.clear()
    b = evaluate_synthetic_semantic_discovery(
        "query", tuple(reversed(items)), enabled=True, embed_local=record)
    assert a == b
    assert calls == ["query", "a", "m", "z"]
    assert [x.identity for x in a.unqualified_semantic_leads] == [
        "SYN-A", "SYN-M", "SYN-Z"]


def test_duplicate_hint_and_query_equal_hint_not_cached():
    calls = []
    def record(text):
        calls.append(text)
        return (1., 0.)
    result = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-B", "query"),
                  SemanticFixture("SYN-A", "query")),
        enabled=True, embed_local=record)
    assert calls == ["query", "query", "query"]
    assert [x.identity for x in result.unqualified_semantic_leads] == [
        "SYN-A", "SYN-B"]


@pytest.mark.parametrize("query_vector,candidate_vector", [
    ((1., 0.), (1.,)), ((1.,), (1., 0.)),
])
def test_dimension_mismatch_exact_after_candidate_call(query_vector, candidate_vector):
    seen = []
    mapping = {"query": query_vector, "candidate": candidate_vector}
    def record(text):
        seen.append(text)
        return mapping[text]
    with pytest.raises(ValueError, match="^semantic-dimension-mismatch$"):
        evaluate_synthetic_semantic_discovery(
            "query", (SemanticFixture("SYN-A", "candidate"),),
            enabled=True, embed_local=record)
    assert seen == ["query", "candidate"]


@pytest.mark.parametrize("bad", [(), (0.,), (True,), ("1",), [1.],
                                   (float("nan"),), (1_000_001.,)])
def test_malformed_candidate_after_valid_reference(bad):
    seen = []
    def record(text):
        seen.append(text)
        return (1., 0.) if text == "query" else bad
    with pytest.raises(ValueError, match="^semantic-vector-invalid$"):
        evaluate_synthetic_semantic_discovery(
            "query", (SemanticFixture("SYN-A", "candidate"),),
            enabled=True, embed_local=record)
    assert seen == ["query", "candidate"]


def test_positive_quarter_cosine_and_orthogonal_abstention():
    mapping = {"query": (1., 0.), "quarter": (0.25, (1.-0.25**2)**0.5),
               "orthogonal": (0., 1.)}
    a = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "quarter"),
                  SemanticFixture("SYN-B", "orthogonal")),
        enabled=True, embed_local=mapping.__getitem__)
    assert a.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 0.25),)
    b = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-B", "orthogonal"),),
        enabled=True, embed_local=mapping.__getitem__)
    assert b == SemanticShadowResult("unscorable", "no-positive-synthetic-leads")


def test_small_positive_score_rounds_zero_without_abstaining():
    mapping = {"query": (1.0, 0.), "tiny": (1e-13, (1.-1e-26)**0.5)}
    a = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "tiny"),),
        enabled=True, embed_local=mapping.__getitem__)
    assert a.state == "scored"
    assert a.reason == "synthetic-unqualified-leads"
    assert a.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 0.0),)


def test_identical_three_component_vectors_clamp_at_one():
    result = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "same"),), enabled=True,
        embed_local={"query": (1.,1.,1.), "same": (1.,1.,1.)}.__getitem__)
    assert result.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 1.0),)


def test_rounded_tie_preserves_unrounded_rank_and_emitted_scores():
    def fake(text):
        if text == "query":
            return (1., 0.)
        if text == "first":
            return (0.5, 3**0.5 / 2)
        return (0.5000000000004, (1-0.5000000000004**2)**0.5)
    a = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "first"),
                  SemanticFixture("SYN-Z", "second")),
        enabled=True, embed_local=fake)
    assert [(x.identity, x.cosine_similarity)
            for x in a.unqualified_semantic_leads] == [
                ("SYN-Z", 0.5), ("SYN-A", 0.5)]


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError])
def test_embedder_error_context_visibility_is_explicit(error_type):
    def fail(_):
        raise error_type("SENSITIVE SYNTHETIC ERROR")
    with pytest.raises(ValueError, match="^semantic-embedder-failed$") as exc:
        evaluate_synthetic_semantic_discovery(
            "query", (SemanticFixture("SYN-A", "a"),),
            enabled=True, embed_local=fail)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True
    # Python's "from None" suppresses display, not __context__ inspection.
    assert isinstance(exc.value.__context__, error_type)
    assert str(exc.value.__context__) == "SENSITIVE SYNTHETIC ERROR"


@pytest.mark.parametrize("bad", ["LL-1", "SYN-", "SYN-lower", "SYN-ABC.DEF"])
def test_direct_lead_invalid_identity(bad):
    with pytest.raises(ValueError, match="^semantic-fixture-identity-invalid$"):
        UnqualifiedSemanticLead(bad, 0.5)


@pytest.mark.parametrize("score", [
    True, "0.5", None, float("nan"), float("inf"), -1.1, 1.1,
])
def test_direct_lead_invalid_similarity(score):
    with pytest.raises(ValueError, match="^semantic-score-invalid$"):
        UnqualifiedSemanticLead("SYN-A", score)


def test_exact_dataclass_fields_freeze_and_limit_constants():
    assert (MAX_RECORDS, MAX_DIMENSIONS, MAX_TOP_K, MAX_INPUT_CHARS,
            MAX_ABS_COORDINATE) == (128, 256, 10, 192, 1_000_000.0)
    assert tuple(f.name for f in fields(SemanticFixture)) == (
        "identity", "public_hint")
    assert tuple(f.name for f in fields(UnqualifiedSemanticLead)) == (
        "identity", "cosine_similarity", "authoritative")
    assert tuple(f.name for f in fields(SemanticShadowResult)) == (
        "state", "reason", "unqualified_semantic_leads",
        "selection_authorized", "embedding_runtime_approved")
    fixture = SemanticFixture("SYN-A", "a")
    lead = UnqualifiedSemanticLead("SYN-A", 1.0)
    result = SemanticShadowResult("scored", "synthetic-unqualified-leads", (lead,))
    for obj, name in [
        (fixture, "identity"), (lead, "authoritative"),
        (result, "selection_authorized"), (result, "embedding_runtime_approved"),
    ]:
        with pytest.raises(FrozenInstanceError):
            setattr(obj, name, "forged")
    assert (lead.authoritative, result.selection_authorized,
            result.embedding_runtime_approved) == (False, False, False)


def test_coordinate_lower_cap_and_next_float_boundary():
    assert _vector((-MAX_ABS_COORDINATE, 0.)) == (-1., 0.)
    for value in [
        math.nextafter(MAX_ABS_COORDINATE, math.inf),
        math.nextafter(-MAX_ABS_COORDINATE, -math.inf),
    ]:
        with pytest.raises(ValueError, match="^semantic-vector-invalid$"):
            _vector((value,))


def test_integer_coords_and_full_256_dimensions_public_api():
    dimensions = (1,) * MAX_DIMENSIONS
    a = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "a"),),
        enabled=True, embed_local=lambda _: dimensions)
    assert a.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 1.0),)


def test_topk_more_than_positive_leads_does_not_pad():
    a = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "a"),
                  SemanticFixture("SYN-B", "b")),
        top_k=10, enabled=True,
        embed_local={"query": (1.,0.), "a": (1.,0.), "b": (0.,1.)}.__getitem__)
    assert a.unqualified_semantic_leads == (UnqualifiedSemanticLead("SYN-A", 1.0),)


# --- F6: direct coverage for newly gated functions ---

@pytest.mark.parametrize("identity", ["SYN-1", "SYN-ABC_123", "SYN-A"])
def test_validate_synthetic_identity_accepts_synthetic_namespace(identity):
    assert _validate_synthetic_identity(identity) == identity


@pytest.mark.parametrize("identity", [
    "LL-101", "SYN-", "SYN-abc", "SYN-a b", "syn-ABC", "", "SYN-ABC/def",
    None, 123,
])
def test_validate_synthetic_identity_refuses_real_or_malformed(identity):
    with pytest.raises(ValueError):
        _validate_synthetic_identity(identity)


@pytest.mark.parametrize("score", [-1.0, 0, 0.5, 1.0])
def test_unqualified_lead_accepts_bounded_scores(score):
    lead = UnqualifiedSemanticLead("SYN-1", score)
    assert lead.cosine_similarity == score
    assert lead.authoritative is False


@pytest.mark.parametrize("score", [-1.0001, 1.0001, float("nan"),
                                   float("inf"), "0.5", True, None])
def test_unqualified_lead_refuses_unbounded_scores(score):
    with pytest.raises(ValueError, match="semantic-score-invalid"):
        UnqualifiedSemanticLead("SYN-1", score)


def test_embed_vector_sanitizes_embedder_failure():
    from agent_memory_context_manager.semantic_discovery_shadow import (
        _embed_vector,
    )
    assert _embed_vector(lambda hint: (3.0, 4.0), "hint") == (0.6, 0.8)

    def boom(hint):
        raise RuntimeError("private detail must not leak")

    with pytest.raises(ValueError, match="^semantic-embedder-failed$"):
        _embed_vector(boom, "hint")
    with pytest.raises(ValueError, match="semantic-vector-invalid"):
        _embed_vector(lambda hint: (0.0, 0.0), "hint")


# --- Phase 5 survivor strengthening: exact observable behavior ---

@pytest.mark.parametrize("identity", [
    "SYN-.A", "SYN-/A", "SYN- A", "SYN-.", "SYN-/", "SYN- ",
    "SYN-.ABC", "SYN-A.B", "SYN-AB/",
])
def test_identity_first_suffix_character_is_validated_exactly(identity):
    # The character immediately after "SYN-" is part of the grammar; a
    # punctuation/space there must refuse even if the rest is valid.
    with pytest.raises(ValueError) as exc:
        _validate_synthetic_identity(identity)
    assert str(exc.value) in (
        "semantic-hint-invalid", "semantic-fixture-identity-invalid")
    if identity not in ("SYN- ",):
        assert str(exc.value) == "semantic-fixture-identity-invalid"


def test_identity_suffix_alphabet_exact_boundaries():
    for identity in ("SYN-X", "SYN-0", "SYN-_", "SYN--", "SYN-A_B-C9"):
        assert _validate_synthetic_identity(identity) == identity
    for identity in ("SYN-x", "SYN-+", "SYN-A+", "SYN-É"):
        with pytest.raises(ValueError) as exc:
            _validate_synthetic_identity(identity)
        assert str(exc.value) in (
            "semantic-hint-invalid", "semantic-fixture-identity-invalid")


def test_vector_exact_normalization_values():
    assert _vector((3.0, 4.0)) == (0.6, 0.8)
    assert _vector((-3.0, 4.0)) == (-0.6, 0.8)
    assert _vector((5,)) == (1.0,)
    assert _vector((-5,)) == (-1.0,)
    assert _vector((1e-200, 0.0)) == (1.0, 0.0)
    for bad in ((0.0, 0.0), (float("nan"), 1.0), (float("inf"), 1.0)):
        with pytest.raises(ValueError) as exc:
            _vector(bad)
        assert str(exc.value) == "semantic-vector-invalid"


def test_score_above_one_from_rounding_cannot_outrank_an_exact_match():
    # Unclamped, the self dot product of a normalized (1, 1, 1) is
    # 1.0000000000000002 and would rank ahead of a candidate scoring 1.0.
    near = (0.9999999999999994, 1.0, 1.0)
    unit = _vector((1.0, 1.0, 1.0))
    assert math.fsum(a * a for a in unit) > 1.0
    assert math.fsum(a * b for a, b in zip(unit, _vector(near))) == 1.0
    result = evaluate_synthetic_semantic_discovery(
        "query", (SemanticFixture("SYN-A", "near"),
                  SemanticFixture("SYN-Z", "same")), enabled=True,
        embed_local=lambda text: near if text == "near" else (1.0, 1.0, 1.0))
    assert [lead.identity for lead in result.unqualified_semantic_leads] == [
        "SYN-A", "SYN-Z"]
