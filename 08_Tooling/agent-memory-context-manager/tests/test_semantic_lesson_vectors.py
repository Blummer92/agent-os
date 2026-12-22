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


@pytest.fixture(autouse=True)
def _synthetic_only_search_gate(monkeypatch):
    # Synthetic fixture records and deterministic fake embedders ONLY.
    # Never use this fixture as authorization for real private lessons.
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        lambda embedder, dimensions: None)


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
    # All 33 documents are identical except the title, so query + 33
    # unique documents retain the original three 16-row batches.
    assert len(batches) == 3
    assert sum(len(b) for b in batches) == 34
    assert len(leads) == 5
    assert all(x.authoritative is False for x in leads)


def test_unapproved_direct_transport_never_creates_connection(monkeypatch):
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    def denied(*args):
        raise SemanticVectorUnavailable("vector-host-not-approved")
    monkeypatch.setattr(vectors, "_require_owner_approval", denied)
    monkeypatch.setattr(vectors.http.client, "HTTPConnection",
                        lambda *a, **kw: pytest.fail("socket created before approval"))
    with pytest.raises(SemanticVectorUnavailable) as exc:
        host(("synthetic query",))
    assert str(exc.value) == "vector-host-not-approved"


def test_direct_transport_calls_approval_before_loopback_http(monkeypatch):
    import json
    from types import SimpleNamespace
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    calls = []
    class FakeHTTP:
        def __init__(self, ip, port, *, timeout):
            calls.append(("connect", ip, port, timeout))
        def request(self, method, path, *, body, headers):
            calls.append(("request", method, path, json.loads(body), headers))
        def getresponse(self):
            return SimpleNamespace(
                status=200,
                read=lambda n: json.dumps({
                    "model": "synthetic:v1",
                    "embeddings": [[1.0, 0.0]],
                }).encode())
        def close(self):
            calls.append(("close",))
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        lambda obj, dims: calls.append(("approve", obj, dims)))
    monkeypatch.setattr(vectors.http.client, "HTTPConnection", FakeHTTP)
    assert host(("synthetic query",)) == ((1.0, 0.0),)
    assert calls[0] == ("approve", host, 2)
    assert calls[1] == ("connect", "127.0.0.1", 11434, 20.0)
    assert calls[2] == (
        "request", "POST", "/api/embed",
        {"model": "synthetic:v1", "input": ["synthetic query"],
         "truncate": False},
        {"Content-Type": "application/json", "Accept": "application/json"},
    )
    assert calls[3] == ("close",)


def test_direct_transport_invalid_input_never_opens_socket(monkeypatch):
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    monkeypatch.setattr(vectors.http.client, "HTTPConnection",
                        lambda *a, **kw: pytest.fail("invalid input opened socket"))
    for invalid in ((), ("",), ("x" * 4609,), ("x",) * 17):
        with pytest.raises(SemanticVectorUnavailable) as exc:
            host(invalid)
        assert str(exc.value) == "vector-input-invalid"


def test_owner_gate_rejects_fake_callback_before_embedding(monkeypatch):
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    def denied(*args):
        raise SemanticVectorUnavailable("vector-host-not-approved")
    monkeypatch.setattr(vectors, "_require_owner_approval", denied)
    calls = []
    with pytest.raises(SemanticVectorUnavailable) as exc:
        find_real_lesson_vectors(
            request(), (lesson(),), complete_snapshot=True,
            embed_local=lambda batch: calls.append(batch),
            dimensions=2,
        )
    assert str(exc.value) == "vector-host-not-approved"
    assert calls == []
