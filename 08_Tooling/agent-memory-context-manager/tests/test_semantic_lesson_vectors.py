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


# --- F6: direct coverage for newly gated functions ---
# Bind the real approval gate at import time: the autouse synthetic-only
# fixture replaces it during search tests, and these direct tests must
# exercise the real function.
from agent_memory_context_manager.semantic_lesson_vectors import (
    _require_owner_approval as _real_require_owner_approval,
)

def _approval_payload(**overrides):
    payload = {
        "owner": "Blummer92",
        "scope": "ckr11-private-local-vector-embedding",
        "approved": True,
        "host_isolation_verified": True,
        "loopback_port_custody_verified": True,
        "model_digest_verified": True,
        "private_request_logging_disabled": True,
        "model_digest_sha256": "a" * 64,
        "model": "synthetic:v1",
        "dimensions": 2,
        "port": 11434,
        "timeout_seconds": 20.0,
    }
    payload.update(overrides)
    return payload


def _install_approval(tmp_path, monkeypatch, payload, *, file_mode=0o600,
                      parent_mode=0o755, file_uid=0, parent_uid=0):
    import json as _json
    import os as _os
    import stat as _stat
    from types import SimpleNamespace
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    approval = tmp_path / "approval.json"
    approval.write_text(_json.dumps(payload))
    monkeypatch.setattr(vectors, "_OWNER_APPROVAL", approval)
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        _real_require_owner_approval)
    real_lstat = _os.lstat
    real_fstat = _os.fstat
    meta = SimpleNamespace(st_mode=_stat.S_IFREG | file_mode, st_uid=file_uid,
                           st_size=approval.stat().st_size,
                           st_ino=4242, st_dev=7)
    parent = SimpleNamespace(st_mode=_stat.S_IFDIR | parent_mode,
                             st_uid=parent_uid, st_size=0,
                             st_ino=4243, st_dev=7)

    def fake_lstat(path):
        if str(path) == str(approval):
            return meta
        if str(path) == str(approval.parent):
            return parent
        return real_lstat(path)

    monkeypatch.setattr(vectors.os, "lstat", fake_lstat)
    monkeypatch.setattr(vectors.os, "fstat", lambda fd: meta)
    return vectors


def test_require_owner_approval_accepts_exact_root_owned_attestation(
        tmp_path, monkeypatch):
    vectors = _install_approval(tmp_path, monkeypatch, _approval_payload())
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    assert vectors._require_owner_approval(host, 2) is None


@pytest.mark.parametrize("overrides", [
    {"owner": "other"}, {"scope": "other"}, {"approved": False},
    {"host_isolation_verified": False},
    {"loopback_port_custody_verified": False},
    {"model_digest_verified": False},
    {"private_request_logging_disabled": False},
    {"model_digest_sha256": "xyz"}, {"model": "other:v1"},
    {"dimensions": 3}, {"dimensions": "2"}, {"port": 9999},
    {"port": "11434"}, {"timeout_seconds": 21.0},
    {"timeout_seconds": "20"},
])
def test_require_owner_approval_refuses_each_tampered_field(
        tmp_path, monkeypatch, overrides):
    vectors = _install_approval(
        tmp_path, monkeypatch, _approval_payload(**overrides))
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    with pytest.raises(SemanticVectorUnavailable,
                       match="vector-host-not-approved"):
        vectors._require_owner_approval(host, 2)


@pytest.mark.parametrize("kwargs", [
    {"file_mode": 0o622}, {"parent_mode": 0o775},
    {"file_uid": 1000}, {"parent_uid": 1000},
])
def test_require_owner_approval_refuses_untrusted_file_shape(
        tmp_path, monkeypatch, kwargs):
    vectors = _install_approval(
        tmp_path, monkeypatch, _approval_payload(), **kwargs)
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    with pytest.raises(SemanticVectorUnavailable,
                       match="vector-host-not-approved"):
        vectors._require_owner_approval(host, 2)


def test_require_owner_approval_refuses_non_loopback_embedder(
        tmp_path, monkeypatch):
    vectors = _install_approval(tmp_path, monkeypatch, _approval_payload())
    with pytest.raises(SemanticVectorUnavailable,
                       match="vector-host-not-approved"):
        vectors._require_owner_approval(lambda texts: (), 2)
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    with pytest.raises(SemanticVectorUnavailable,
                       match="vector-host-not-approved"):
        vectors._require_owner_approval(host, 3)  # dimensions mismatch


def test_strict_json_rejects_duplicates_and_nonfinite():
    from agent_memory_context_manager.semantic_lesson_vectors import _strict_json
    assert _strict_json(b'{"a": 1}') == {"a": 1}
    for raw in (b'{"a": 1, "a": 2}', b'{"a": NaN}', b'{"a": Infinity}',
                b'{"a": ' + b"9" * 100 + b"}", b"not json"):
        with pytest.raises(ValueError):
            _strict_json(raw)


def test_document_exact_join_and_bounds():
    from types import SimpleNamespace
    from agent_memory_context_manager.semantic_lesson_vectors import _document
    row = SimpleNamespace(
        title="t", ecosystem="e", capability_kind="c", keywords=("k1", "k2"),
        applicability_cases=("a1",), what_to_do_next_time="w", guardrail="g")
    assert _document(row) == "t\ne\nc\nk1\nk2\na1\nw\ng"
    row.title = 123
    with pytest.raises(SemanticVectorUnavailable, match="vector-document-invalid"):
        _document(row)
    row.title = "x" * 100000
    with pytest.raises(SemanticVectorUnavailable, match="vector-document-oversized"):
        _document(row)


def test_batches_split_at_batch_size_and_refuse_oversized():
    from agent_memory_context_manager.semantic_lesson_vectors import _batches
    texts = tuple(f"text-{i}" for i in range(17))
    batches = list(_batches(texts, "synthetic:v1"))
    assert [len(batch) for batch in batches] == [16, 1]
    assert tuple(text for batch in batches for text in batch) == texts
    assert list(_batches((), "synthetic:v1")) == []
    with pytest.raises(SemanticVectorUnavailable, match="vector-request-oversized"):
        list(_batches(("x" * 1000000,), "synthetic:v1"))
