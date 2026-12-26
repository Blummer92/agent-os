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


# --- Phase 5 survivor strengthening: exact observable behavior ---
# Every refusal below pins the complete reason string (str(exc)), not a
# substring, and every numeric bound is exercised on both sides.

def _exact(reason):
    return pytest.raises(SemanticVectorUnavailable, match=f"^{reason}$")


def _exact_value(reason):
    return pytest.raises(ValueError, match=f"^{reason}$")


def test_lead_identity_exact_refusals_and_valid_forms():
    from agent_memory_context_manager.semantic_lesson_vectors import (
        RealLessonVectorLead,
    )
    for identity in ("LL-101", "101", "A-1", "LL-123456789"):
        lead = RealLessonVectorLead(identity, "rev-1", 0.5)
        assert (lead.lesson_id, lead.source_revision, lead.similarity,
                lead.authoritative) == (identity, "rev-1", 0.5, False)
    for identity in (101, None, True, b"LL-101", "", "LL-", "LL-1234567890",
                     "LL 101", "-101", "LL--101"):
        with _exact_value("vector-lead-identity-invalid"):
            RealLessonVectorLead(identity, "rev-1", 0.5)


def test_lead_revision_exact_refusals_and_length_boundary():
    from agent_memory_context_manager.semantic_lesson_vectors import (
        RealLessonVectorLead,
    )
    assert RealLessonVectorLead("LL-1", "r" * 512, 0.0).source_revision == "r" * 512
    for revision in ("", " ", "r" * 513, 123, None, b"rev"):
        with _exact_value("vector-lead-revision-invalid"):
            RealLessonVectorLead("LL-1", revision, 0.0)


@pytest.mark.parametrize("similarity", [-1.0, -0.5, 0.0, 0.5, 1.0])
def test_lead_similarity_inclusive_bounds_accepted(similarity):
    from agent_memory_context_manager.semantic_lesson_vectors import (
        RealLessonVectorLead,
    )
    assert RealLessonVectorLead("LL-1", "rev", similarity).similarity == similarity


@pytest.mark.parametrize("similarity", [
    -2.0, -1.5, -1.0000001, 1.0000001, 1.5, 2.0,
    0, 1, True, "0.5", None, float("nan"), float("inf"), float("-inf"),
])
def test_lead_similarity_exact_refusals(similarity):
    # int 0/1 and bool are refused: similarity must be exactly float.
    from agent_memory_context_manager.semantic_lesson_vectors import (
        RealLessonVectorLead,
    )
    with _exact_value("vector-lead-similarity-invalid"):
        RealLessonVectorLead("LL-1", "rev", similarity)


def test_unit_vector_exact_normalization_and_tiny_components():
    assert _unit_vector((3.0, 4.0), 2) == (0.6, 0.8)
    assert _unit_vector((3, 4), 2) == (0.6, 0.8)
    assert _unit_vector((-3.0, 4.0), 2) == (-0.6, 0.8)
    assert _unit_vector((1e-200, 0.0), 2) == (1.0, 0.0)
    assert _unit_vector((5e-324, 0.0), 2) == (1.0, 0.0)
    assert _unit_vector((1e8, 0.0), 2) == (1.0, 0.0)
    assert _unit_vector((-1e8, 0.0), 2) == (-1.0, 0.0)
    assert _unit_vector((7.0,), 1) == (1.0,)


@pytest.mark.parametrize("vector,dimension,reason", [
    ((), 2, "vector-dimension-invalid"),
    ((1.0,), 2, "vector-dimension-invalid"),
    ((1.0, 0.0, 0.0), 2, "vector-dimension-invalid"),
    ("ab", 2, "vector-dimension-invalid"),
    (None, 2, "vector-dimension-invalid"),
    ((True, 0.0), 2, "vector-component-invalid"),
    (("1", 0.0), 2, "vector-component-invalid"),
    ((None, 0.0), 2, "vector-component-invalid"),
    ((float("nan"), 0.0), 2, "vector-component-invalid"),
    ((0.0, float("nan")), 2, "vector-component-invalid"),
    ((float("inf"), 0.0), 2, "vector-component-invalid"),
    ((float("-inf"), 0.0), 2, "vector-component-invalid"),
    ((100000000.5, 0.0), 2, "vector-component-invalid"),
    ((100000001.0, 0.0), 2, "vector-component-invalid"),
    ((-100000001.0, 0.0), 2, "vector-component-invalid"),
    ((2e8, 0.0), 2, "vector-component-invalid"),
    ((10**400, 0.0), 2, "vector-component-invalid"),
    ((0.0, 0.0), 2, "vector-zero-invalid"),
    ((0, 0), 2, "vector-zero-invalid"),
])
def test_unit_vector_exact_refusal_reasons(vector, dimension, reason):
    with _exact(reason):
        _unit_vector(vector, dimension)


def test_strict_json_exact_messages_and_integer_boundary():
    from agent_memory_context_manager.semantic_lesson_vectors import _strict_json
    assert _strict_json(b'{"a": [1, 2.5, "x", true, null]}') == {
        "a": [1, 2.5, "x", True, None]}
    assert _strict_json(b"12345678901234567890") == 12345678901234567890
    assert _strict_json(b"-1234567890123456789") == -1234567890123456789
    assert _strict_json(b"1e400") == float("inf")  # float overflow is json's
    cases = [
        (b'{"a": 1, "a": 2}', "duplicate JSON key"),
        (b'{"a": {"b": 1, "b": 2}}', "duplicate JSON key"),
        (b"123456789012345678901", "oversized JSON integer"),
        (b"-12345678901234567890", "oversized JSON integer"),
        (b'{"a": NaN}', "non-finite JSON constant"),
        (b'{"a": Infinity}', "non-finite JSON constant"),
        (b'{"a": -Infinity}', "non-finite JSON constant"),
    ]
    for raw, reason in cases:
        with pytest.raises(ValueError) as exc:
            _strict_json(raw)
        assert str(exc.value) == reason


def test_document_exact_length_boundary_and_refusals():
    from types import SimpleNamespace
    from agent_memory_context_manager.semantic_lesson_vectors import (
        _document, MAX_TEXT_CHARS,
    )
    row = SimpleNamespace(
        title="", ecosystem="", capability_kind="", keywords=(),
        applicability_cases=(), what_to_do_next_time="", guardrail="")
    # Five fixed parts joined by four newlines is the minimum document.
    assert _document(row) == "\n\n\n\n"
    row.title = "x" * (MAX_TEXT_CHARS - 4)
    assert len(_document(row)) == MAX_TEXT_CHARS
    row.title = "x" * (MAX_TEXT_CHARS - 3)
    with _exact("vector-document-oversized"):
        _document(row)
    for field_name in ("title", "ecosystem", "capability_kind",
                       "what_to_do_next_time", "guardrail"):
        bad = SimpleNamespace(
            title="t", ecosystem="e", capability_kind="c", keywords=(),
            applicability_cases=(), what_to_do_next_time="w", guardrail="g")
        setattr(bad, field_name, 123)
        with _exact("vector-document-invalid"):
            _document(bad)
    bad = SimpleNamespace(
        title="t", ecosystem="e", capability_kind="c", keywords=(123,),
        applicability_cases=(), what_to_do_next_time="w", guardrail="g")
    with _exact("vector-document-invalid"):
        _document(bad)


def test_batches_exact_request_size_boundary(monkeypatch):
    import json as _json
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    texts = ("alpha", "beta")
    payload = _json.dumps({"model": "m:v1", "input": texts,
                           "truncate": False}).encode("utf-8")
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(payload))
    # Exactly at the cap: one batch, no split, no refusal.
    assert list(vectors._batches(texts, "m:v1")) == [texts]
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(payload) - 1)
    # One byte under: the pair splits into singletons that each fit.
    assert list(vectors._batches(texts, "m:v1")) == [("alpha",), ("beta",)]
    single = _json.dumps({"model": "m:v1", "input": ("alpha",),
                          "truncate": False}).encode("utf-8")
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(single))
    assert list(vectors._batches(("alpha",), "m:v1")) == [("alpha",)]
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(single) - 1)
    with _exact("vector-request-oversized"):
        list(vectors._batches(("alpha",), "m:v1"))


def test_batches_exact_refusals_and_batch_size_boundary():
    from agent_memory_context_manager.semantic_lesson_vectors import _batches
    assert [len(b) for b in _batches(tuple("t%d" % i for i in range(16)),
                                     "m:v1")] == [16]
    assert [len(b) for b in _batches(tuple("t%d" % i for i in range(32)),
                                     "m:v1")] == [16, 16]
    with _exact("vector-request-oversized"):
        list(_batches(("x" * 300000,), "m:v1"))


def _find(rows=(lesson(),), **kwargs):
    kwargs.setdefault("complete_snapshot", True)
    kwargs.setdefault("embed_local", embed)
    kwargs.setdefault("dimensions", 2)
    return find_real_lesson_vectors(request(), rows, **kwargs)


def test_find_snapshot_gate_exact_refusals():
    for kwargs in ({"complete_snapshot": False},
                   {"complete_snapshot": 1},
                   {"complete_snapshot": "true"},
                   {"complete_snapshot": None}):
        with _exact("vector-canonical-snapshot-required"):
            _find(**kwargs)
    with _exact("vector-canonical-snapshot-required"):
        find_real_lesson_vectors(
            object(), (lesson(),), complete_snapshot=True,
            embed_local=embed, dimensions=2)


@pytest.mark.parametrize("overrides", [
    {"dimensions": 0}, {"dimensions": 2049}, {"dimensions": True},
    {"dimensions": 2.0}, {"dimensions": "2"}, {"dimensions": None},
    {"top_k": 0}, {"top_k": 6}, {"top_k": True}, {"top_k": "5"},
    {"top_k": 2.5}, {"top_k": None},
    {"minimum_similarity": 0}, {"minimum_similarity": 0.0},
    {"minimum_similarity": -0.5}, {"minimum_similarity": 1.5},
    {"minimum_similarity": 2}, {"minimum_similarity": "0.5"},
    {"minimum_similarity": True}, {"minimum_similarity": None},
    {"minimum_similarity": float("nan")},
    {"minimum_similarity": float("inf")},
    {"embed_local": None}, {"embed_local": 42},
])
def test_find_configuration_exact_refusals(overrides):
    with _exact("vector-configuration-invalid"):
        _find(**overrides)


@pytest.mark.parametrize("rows", [
    "lessons", {"LL-101": lesson()}, {lesson()}, 42, None,
])
def test_find_lessons_container_exact_refusal(rows):
    with _exact("vector-configuration-invalid"):
        _find(rows=rows)


def test_find_row_count_boundary_exact():
    from agent_memory_context_manager.semantic_lesson_vectors import MAX_ROWS
    assert len(_find(rows=[lesson()] * MAX_ROWS)) == 1
    with _exact("vector-configuration-invalid"):
        _find(rows=[lesson()] * (MAX_ROWS + 1))


def test_find_dimension_and_topk_and_similarity_boundaries_accepted():
    one = _find(dimensions=1, embed_local=lambda batch: tuple(
        (1.0,) for _ in batch))
    assert [(x.lesson_id, x.similarity) for x in one] == [("LL-101", 1.0)]
    wide = _find(dimensions=2048, embed_local=lambda batch: tuple(
        (1.0,) + (0.0,) * 2047 for _ in batch))
    assert wide[0].similarity == 1.0
    assert len(_find(top_k=1)) == 1
    assert len(_find(top_k=5)) == 1
    assert _find(minimum_similarity=1)[0].similarity == 1.0
    assert _find(minimum_similarity=1.0)[0].similarity == 1.0
    assert _find(minimum_similarity=0.000001)[0].similarity == 1.0


def test_find_evidence_conflict_and_duplicate_exact_refusals():
    with _exact("vector-evidence-invalid"):
        _find(rows=(lesson(), object()))
    with _exact("vector-evidence-invalid"):
        _find(rows=("LL-101",))
    with _exact("vector-conflicting-revision"):
        _find(rows=(lesson(), lesson(revision="rev-2")))
    with _exact("vector-duplicate-identity-conflict"):
        _find(rows=(lesson(), lesson(title="different title")))
    # An exact duplicate is not a conflict.
    assert len(_find(rows=(lesson(), lesson()))) == 1


def test_find_ineligible_first_row_does_not_stop_search():
    rows = (lesson("LL-100", archived=True), lesson("LL-101"),
            lesson("LL-102", currentness=KnowledgeCurrentness.STALE))
    assert [x.lesson_id for x in _find(rows=rows)] == ["LL-101"]


def test_find_query_exact_join_and_length_boundary():
    seen = []
    def record(batch):
        seen.extend(batch)
        return tuple((1.0, 0.0) for _ in batch)
    req = CodingKnowledgeRequest(
        task_reference="task", capability_keywords=("kw1", "kw2"),
        target_path_hints=("path/hint",), library_hints=("lib",))
    find_real_lesson_vectors(req, (lesson(),), complete_snapshot=True,
                             embed_local=record, dimensions=2)
    assert seen[0] == "task\nkw1\nkw2\npath/hint\nlib"
    # Query of exactly MAX_TEXT_CHARS is accepted; one more char refuses
    # before any embedding or approval-gated callback runs.
    from agent_memory_context_manager.semantic_lesson_vectors import MAX_TEXT_CHARS
    seen.clear()
    exact_req = CodingKnowledgeRequest(
        task_reference="x" * 504,
        capability_keywords=tuple("k" * 512 for _ in range(8)))
    find_real_lesson_vectors(exact_req, (lesson(),), complete_snapshot=True,
                             embed_local=record, dimensions=2)
    assert len(seen[0]) == MAX_TEXT_CHARS
    over_req = CodingKnowledgeRequest(
        task_reference="x" * 505,
        capability_keywords=tuple("k" * 512 for _ in range(8)))
    seen.clear()
    with _exact("vector-query-oversized"):
        find_real_lesson_vectors(over_req, (lesson(),),
                                 complete_snapshot=True,
                                 embed_local=record, dimensions=2)
    assert seen == []


def test_find_approval_receives_exact_embedder_and_dimensions(monkeypatch):
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    calls = []
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        lambda obj, dims: calls.append((obj, dims)))
    _find(dimensions=2)
    assert calls == [(embed, 2)]


@pytest.mark.parametrize("raised,expected", [
    (SemanticVectorUnavailable("vector-input-invalid"), "vector-input-invalid"),
    (SemanticVectorUnavailable("vector-zero-invalid"), "vector-zero-invalid"),
    (SemanticVectorUnavailable("private-detail"), "vector-model-unavailable"),
    (SemanticVectorUnavailable(""), "vector-model-unavailable"),
    (RuntimeError("vector-input-invalid"), "vector-model-unavailable"),
])
def test_find_embedder_failure_safe_reason_exact(raised, expected):
    def bad(_batch):
        raise raised
    with _exact(expected):
        _find(embed_local=bad)


def test_find_embedder_failure_subclass_reason_not_preserved():
    class SubReason(SemanticVectorUnavailable):
        pass
    def bad(_batch):
        raise SubReason("vector-input-invalid")
    with _exact("vector-model-unavailable"):
        _find(embed_local=bad)


@pytest.mark.parametrize("result", [
    None, 42, "ab", {"a": 1, "b": 2}, (), ((1.0, 0.0),),
    ((1.0, 0.0), (1.0, 0.0), (1.0, 0.0)),
])
def test_find_response_shape_exact_refusal(result):
    # Batch is query + one document == 2 rows.
    with _exact("vector-response-invalid"):
        _find(embed_local=lambda _batch: result)


def test_find_response_list_accepted_and_exact_similarity_rounding():
    import math as _math
    def diagonal(batch):
        return [(1.0, 0.0) if i == 0 else (1.0, 1.0)
                for i, _ in enumerate(batch)]
    leads = _find(embed_local=diagonal, minimum_similarity=0.5)
    assert leads[0].similarity == round(2 ** -0.5, 12)
    assert leads[0].similarity != round(2 ** -0.5, 13)
    assert _math.isclose(leads[0].similarity, 0.707106781187, abs_tol=0.0)


def test_find_threshold_equality_and_rounded_threshold():
    def half(batch):
        return tuple((1.0, 0.0) if i == 0 else (0.5, 0.75 ** 0.5)
                      for i, _ in enumerate(batch))
    # score == rounded == minimum: the lead is included.
    leads = _find(embed_local=half, minimum_similarity=0.5)
    assert [(x.lesson_id, x.similarity) for x in leads] == [("LL-101", 0.5)]
    # score just above the minimum but rounding to 12 places drops the
    # reported similarity below it: no lead may be reported.
    def barely(batch):
        s = 0.5000000000004
        return tuple((1.0, 0.0) if i == 0 else (s, (1.0 - s * s) ** 0.5)
                     for i, _ in enumerate(batch))
    assert _find(embed_local=barely,
                 minimum_similarity=0.5000000000002) == ()


def test_find_ordering_score_then_identity_then_topk():
    rows = (
        lesson("LL-103", revision="rev-a", title="gamma timeout"),
        lesson("LL-101", revision="rev-z", title="alpha timeout"),
        lesson("LL-102", revision="rev-m", title="beta timeout"),
        lesson("LL-104", revision="rev-b", title="delta timeout"),
    )
    # Query first, then documents in row order: scores .5, 1, 1, .25
    # (as exact cosines against the query vector (1, 0)).
    scores = iter([1.0, 0.5, 1.0, 1.0, 0.25])
    def scored(batch):
        out = []
        for _ in batch:
            s = next(scores)
            out.append((s, (1.0 - s * s) ** 0.5) if s < 1.0 else (1.0, 0.0))
        return tuple(out)
    leads = _find(rows=rows, embed_local=scored, minimum_similarity=0.1,
                  top_k=5)
    # Descending score; the 1.0 tie breaks by lesson_id, not revision
    # (LL-101/rev-z precedes LL-102/rev-m).
    assert [(x.lesson_id, x.similarity) for x in leads] == [
        ("LL-101", 1.0), ("LL-102", 1.0), ("LL-103", 0.5), ("LL-104", 0.25)]


def test_loopback_model_exact_boundaries_and_refusals():
    model128 = "a" * 63 + ":" + "b" * 64
    assert len(model128) == 128
    assert LoopbackOllamaEmbeddings(model=model128, dimensions=2).model == model128
    for model in ("a" * 64 + ":" + "b" * 64, "anything:latest",
                  "anything:LATEST", "anything:Latest", "no-colon",
                  ":v1", "model:", "", "has space:v1", "model:v1:extra",
                  123, None, b"model:v1"):
        with _exact_value("vector-model-pin-required"):
            LoopbackOllamaEmbeddings(model=model, dimensions=2)
    assert LoopbackOllamaEmbeddings(model="m:v1", dimensions=2).port == 11434
    assert LoopbackOllamaEmbeddings(
        model="m:v1", dimensions=2).timeout_seconds == 20.0


@pytest.mark.parametrize("dimensions", [1, 2, 2048])
def test_loopback_dimensions_boundaries_accepted(dimensions):
    assert LoopbackOllamaEmbeddings(
        model="m:v1", dimensions=dimensions).dimensions == dimensions


@pytest.mark.parametrize("dimensions", [0, -1, 2049, True, 2.0, "2", None])
def test_loopback_dimensions_exact_refusals(dimensions):
    with _exact_value("vector-dimensions-invalid"):
        LoopbackOllamaEmbeddings(model="m:v1", dimensions=dimensions)


@pytest.mark.parametrize("port", [1, 11434, 65535])
def test_loopback_port_boundaries_accepted(port):
    assert LoopbackOllamaEmbeddings(
        model="m:v1", dimensions=2, port=port).port == port


@pytest.mark.parametrize("port", [0, -1, 65536, True, 11434.0, "11434", None])
def test_loopback_port_exact_refusals(port):
    with _exact_value("vector-loopback-port-invalid"):
        LoopbackOllamaEmbeddings(model="m:v1", dimensions=2, port=port)


@pytest.mark.parametrize("timeout", [0.5, 1, 20, 20.0, 59.999, 60, 60.0])
def test_loopback_timeout_boundaries_accepted(timeout):
    assert LoopbackOllamaEmbeddings(
        model="m:v1", dimensions=2,
        timeout_seconds=timeout).timeout_seconds == timeout


@pytest.mark.parametrize("timeout", [
    0, 0.0, -1, 60.5, 61, True, "20", None,
    float("nan"), float("inf"), float("-inf"),
])
def test_loopback_timeout_exact_refusals(timeout):
    with _exact_value("vector-timeout-invalid"):
        LoopbackOllamaEmbeddings(model="m:v1", dimensions=2,
                                 timeout_seconds=timeout)


def _host_with_http(monkeypatch, *, status=200, body=None,
                    request_error=False, read_error=False):
    import json as _json
    from types import SimpleNamespace
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    host = LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)
    record = {"connect": [], "request": [], "read_sizes": [], "close": 0}
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        lambda obj, dims: record.setdefault("approve", (obj, dims)))

    class FakeHTTP:
        def __init__(self, ip, port, *, timeout):
            record["connect"].append((ip, port, timeout))
        def request(self, method, path, *, body, headers):
            record["request"].append((method, path, body, headers))
            if request_error:
                raise OSError("synthetic transport failure")
        def getresponse(self):
            def read(n):
                record["read_sizes"].append(n)
                if read_error:
                    raise OSError("synthetic read failure")
                payload = body
                if payload is None:
                    sent = _json.loads(record["request"][-1][2])
                    payload = _json.dumps({
                        "model": "synthetic:v1",
                        "embeddings": [[1.0, 0.0]] * len(sent["input"]),
                    }).encode()
                return payload[:n]
            return SimpleNamespace(status=status, read=read)
        def close(self):
            record["close"] += 1

    monkeypatch.setattr(vectors.http.client, "HTTPConnection", FakeHTTP)
    return host, record


def test_loopback_call_input_boundaries_accepted(monkeypatch):
    from agent_memory_context_manager.semantic_lesson_vectors import (
        MAX_RESPONSE_BYTES,
    )
    host, record = _host_with_http(monkeypatch)
    assert host(("x",)) == ((1.0, 0.0),)
    assert host(("x" * 4608,)) == ((1.0, 0.0),)
    assert host(tuple("t%d" % i for i in range(16))) == ((1.0, 0.0),) * 16
    assert record["read_sizes"] == [MAX_RESPONSE_BYTES + 1] * 3
    assert record["connect"] == [("127.0.0.1", 11434, 20.0)] * 3
    assert record["close"] == 3


@pytest.mark.parametrize("inputs", [
    (), ("",), ("x" * 4609,), ("x",) * 17, ["x"], "x", None,
    (123,), (None,), ("ok", ""),
])
def test_loopback_call_input_exact_refusals(monkeypatch, inputs):
    host, record = _host_with_http(monkeypatch)
    with _exact("vector-input-invalid"):
        host(inputs)
    assert record["connect"] == []


def test_loopback_call_request_size_exact_boundary(monkeypatch):
    import json as _json
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    host, record = _host_with_http(monkeypatch)
    payload = _json.dumps({"model": "synthetic:v1", "input": ("hello",),
                           "truncate": False}).encode("utf-8")
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(payload))
    assert host(("hello",)) == ((1.0, 0.0),)
    assert record["request"][0][2] == payload
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", len(payload) - 1)
    with _exact("vector-request-oversized"):
        host(("hello",))
    assert len(record["connect"]) == 1  # refused before any socket


@pytest.mark.parametrize("status", [201, 301, 404, 500])
def test_loopback_call_non200_exact_refusal(monkeypatch, status):
    host, _record = _host_with_http(monkeypatch, status=status)
    with _exact("vector-model-unavailable"):
        host(("hello",))


def test_loopback_call_transport_failures_exact_refusal(monkeypatch):
    host, _ = _host_with_http(monkeypatch, request_error=True)
    with _exact("vector-model-unavailable"):
        host(("hello",))
    host, _ = _host_with_http(monkeypatch, read_error=True)
    with _exact("vector-model-unavailable"):
        host(("hello",))


def test_loopback_call_response_size_exact_boundary(monkeypatch):
    import json as _json
    from agent_memory_context_manager.semantic_lesson_vectors import (
        MAX_RESPONSE_BYTES,
    )
    def padded(total):
        base = _json.dumps({"model": "synthetic:v1",
                            "embeddings": [[1.0, 0.0]], "pad": ""}).encode()
        return _json.dumps({"model": "synthetic:v1",
                            "embeddings": [[1.0, 0.0]],
                            "pad": "x" * (total - len(base))}).encode()
    exact = padded(MAX_RESPONSE_BYTES)
    assert len(exact) == MAX_RESPONSE_BYTES
    host, record = _host_with_http(monkeypatch, body=exact)
    assert host(("hello",)) == ((1.0, 0.0),)
    assert record["read_sizes"] == [MAX_RESPONSE_BYTES + 1]
    host, _ = _host_with_http(monkeypatch, body=padded(MAX_RESPONSE_BYTES + 1))
    with _exact("vector-model-unavailable"):
        host(("hello",))


@pytest.mark.parametrize("body", [
    b"not json",
    b'{"model": "synthetic:v1", "model": "synthetic:v1", "embeddings": [[1,0]]}',
    b'{"model": "synthetic:v1", "embeddings": [[NaN, 0]]}',
    b'{"model": "other:v1", "embeddings": [[1.0, 0.0]]}',
    b'{"embeddings": [[1.0, 0.0]]}',
    b'{"model": "synthetic:v1"}',
    b'{"model": "synthetic:v1", "embeddings": {"a": 1}}',
    b'{"model": "synthetic:v1", "embeddings": "x"}',
    b'{"model": "synthetic:v1", "embeddings": []}',
    b'{"model": "synthetic:v1", "embeddings": [[1.0, 0.0], [1.0, 0.0]]}',
    b'[1, 2]',
    b'"synthetic:v1"',
    b'42',
    b'null',
])
def test_loopback_call_response_exact_refusals(monkeypatch, body):
    host, _ = _host_with_http(monkeypatch, body=body)
    with _exact("vector-response-invalid"):
        host(("hello",))


def test_loopback_call_embedding_rows_normalized_exactly(monkeypatch):
    import json as _json
    body = _json.dumps({"model": "synthetic:v1",
                        "embeddings": [[3.0, 4.0], [0.0, -2.0]]}).encode()
    host, _ = _host_with_http(monkeypatch, body=body)
    assert host(("a", "b")) == ((0.6, 0.8), (0.0, -1.0))


def _install_approval_exact(tmp_path, monkeypatch, payload=None, *, raw=None,
                            meta_over=None, parent_over=None,
                            observed_over=None):
    """Real approval gate over a synthetic file with independently
    controlled lstat (meta/parent) and fstat (observed) shapes."""
    import json as _json
    import os as _os
    import stat as _stat
    from types import SimpleNamespace
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    if raw is None:
        raw = _json.dumps(
            _approval_payload() if payload is None else payload).encode()
    approval = tmp_path / "approval.json"
    approval.write_bytes(raw)
    monkeypatch.setattr(vectors, "_OWNER_APPROVAL", approval)
    monkeypatch.setattr(vectors, "_require_owner_approval",
                        _real_require_owner_approval)
    meta = SimpleNamespace(st_mode=_stat.S_IFREG | 0o600, st_uid=0,
                           st_size=len(raw), st_ino=4242, st_dev=7)
    parent = SimpleNamespace(st_mode=_stat.S_IFDIR | 0o755, st_uid=0,
                             st_size=0, st_ino=4243, st_dev=7)
    observed = SimpleNamespace(st_mode=_stat.S_IFREG | 0o600, st_uid=0,
                               st_size=len(raw), st_ino=4242, st_dev=7)
    for target, over in ((meta, meta_over), (parent, parent_over),
                         (observed, observed_over)):
        for key, value in (over or {}).items():
            setattr(target, key, value)
    real_lstat, real_open, real_read = _os.lstat, _os.open, _os.read
    record = {"open_flags": [], "read_sizes": [], "fstat_fds": []}

    def fake_lstat(path):
        if str(path) == str(approval):
            return meta
        if str(path) == str(approval.parent):
            return parent
        return real_lstat(path)

    def fake_fstat(fd):
        record["fstat_fds"].append(fd)
        assert type(fd) is int
        return observed

    def fake_open(path, flags, *args):
        record["open_flags"].append(flags)
        return real_open(path, flags, *args)

    def fake_read(fd, n):
        record["read_sizes"].append(n)
        return real_read(fd, n)

    monkeypatch.setattr(vectors.os, "lstat", fake_lstat)
    monkeypatch.setattr(vectors.os, "fstat", fake_fstat)
    monkeypatch.setattr(vectors.os, "open", fake_open)
    monkeypatch.setattr(vectors.os, "read", fake_read)
    return vectors, record


def _approval_host():
    return LoopbackOllamaEmbeddings(model="synthetic:v1", dimensions=2)


def test_approval_exact_open_flags_read_size_and_fd(tmp_path, monkeypatch):
    import os as _os
    vectors, record = _install_approval_exact(tmp_path, monkeypatch)
    assert vectors._require_owner_approval(_approval_host(), 2) is None
    assert record["open_flags"] == [
        _os.O_RDONLY | _os.O_NOFOLLOW | _os.O_CLOEXEC]
    assert record["read_sizes"] == [4097]
    assert len(record["fstat_fds"]) == 1
    assert type(record["fstat_fds"][0]) is int


@pytest.mark.parametrize("meta_over,parent_over,accepted", [
    ({"st_size": 2}, None, True),
    ({"st_size": 4096}, None, True),
    ({"st_size": 1}, None, False),
    ({"st_size": 0}, None, False),
    ({"st_size": 4097}, None, False),
    ({"st_mode": 0o100601}, None, True),    # other-execute is not writable
    ({"st_mode": 0o100644}, None, True),
    ({"st_mode": 0o100622}, None, False),   # group/other writable
    ({"st_mode": 0o100620}, None, False),
    ({"st_mode": 0o100602}, None, False),
    ({"st_uid": 1000}, None, False),
    ({"st_mode": 0o040755}, None, False),   # approval path is a directory
    (None, {"st_mode": 0o100644}, False),   # parent is a regular file
    (None, {"st_mode": 0o040775}, False),
    (None, {"st_mode": 0o040757}, False),
    (None, {"st_uid": 1000}, False),
    (None, {"st_mode": 0o040751}, True),
])
def test_approval_file_shape_boundaries_exact(
        tmp_path, monkeypatch, meta_over, parent_over, accepted):
    vectors, _ = _install_approval_exact(
        tmp_path, monkeypatch, meta_over=meta_over, parent_over=parent_over)
    if accepted:
        assert vectors._require_owner_approval(_approval_host(), 2) is None
    else:
        with _exact("vector-host-not-approved"):
            vectors._require_owner_approval(_approval_host(), 2)


@pytest.mark.parametrize("observed_over,accepted", [
    ({"st_mode": 0o100601}, True),
    ({"st_mode": 0o100622}, False),
    ({"st_mode": 0o040755}, False),   # swapped for a directory
    ({"st_uid": 1000}, False),
    ({"st_ino": 9999}, False),        # inode changed after lstat
    ({"st_dev": 99}, False),          # device changed after lstat
    ({"st_ino": 9999, "st_dev": 99}, False),
])
def test_approval_observed_file_must_match_lstat_exactly(
        tmp_path, monkeypatch, observed_over, accepted):
    vectors, _ = _install_approval_exact(
        tmp_path, monkeypatch, observed_over=observed_over)
    if accepted:
        assert vectors._require_owner_approval(_approval_host(), 2) is None
    else:
        with _exact("vector-host-not-approved"):
            vectors._require_owner_approval(_approval_host(), 2)


def test_approval_raw_length_boundaries_exact(tmp_path, monkeypatch):
    import json as _json
    base = _json.dumps(_approval_payload()).encode()
    for total, accepted in ((4096, True), (4097, False)):
        raw = base + b" " * (total - len(base))
        assert len(raw) == total
        vectors, _ = _install_approval_exact(
            tmp_path, monkeypatch, raw=raw,
            meta_over={"st_size": min(total, 4096)})
        if accepted:
            assert vectors._require_owner_approval(_approval_host(), 2) is None
        else:
            with _exact("vector-host-not-approved"):
                vectors._require_owner_approval(_approval_host(), 2)


@pytest.mark.parametrize("overrides", [
    {"owner": "other"}, {"owner": None}, {"scope": "other"},
    {"approved": False}, {"approved": 1}, {"approved": "true"},
    {"host_isolation_verified": False}, {"host_isolation_verified": 1},
    {"loopback_port_custody_verified": False},
    {"model_digest_verified": False},
    {"private_request_logging_disabled": False},
    {"model_digest_sha256": "A" * 64}, {"model_digest_sha256": "a" * 63},
    {"model_digest_sha256": "a" * 65}, {"model_digest_sha256": 123},
    {"model": "other:v1"}, {"model": None},
    {"dimensions": 3}, {"dimensions": "2"}, {"dimensions": True},
    {"dimensions": 2.0},
    {"port": 9999}, {"port": "11434"}, {"port": True}, {"port": 11434.0},
    {"timeout_seconds": 21.0}, {"timeout_seconds": "20"},
    {"timeout_seconds": True}, {"timeout_seconds": None},
])
def test_approval_each_field_exact_refusal(tmp_path, monkeypatch, overrides):
    vectors, _ = _install_approval_exact(
        tmp_path, monkeypatch, _approval_payload(**overrides))
    with _exact("vector-host-not-approved"):
        vectors._require_owner_approval(_approval_host(), 2)


@pytest.mark.parametrize("payload", [
    [], "approved", 42, {},
    {k: v for k, v in _approval_payload().items() if k != "owner"},
    {k: v for k, v in _approval_payload().items() if k != "port"},
])
def test_approval_nonobject_or_incomplete_exact_refusal(
        tmp_path, monkeypatch, payload):
    vectors, _ = _install_approval_exact(tmp_path, monkeypatch, payload)
    with _exact("vector-host-not-approved"):
        vectors._require_owner_approval(_approval_host(), 2)


def test_approval_dimensions_must_match_host_not_only_caller(
        tmp_path, monkeypatch):
    # Approval and caller agree on 3, but the host is configured for 2.
    vectors, _ = _install_approval_exact(
        tmp_path, monkeypatch, _approval_payload(dimensions=3))
    with _exact("vector-host-not-approved"):
        vectors._require_owner_approval(_approval_host(), 3)
    # Caller asks for 3 while approval and host say 2.
    vectors, _ = _install_approval_exact(tmp_path, monkeypatch)
    with _exact("vector-host-not-approved"):
        vectors._require_owner_approval(_approval_host(), 3)


def test_approval_timeout_int_float_equivalence_and_extra_keys(
        tmp_path, monkeypatch):
    vectors, _ = _install_approval_exact(
        tmp_path, monkeypatch,
        _approval_payload(timeout_seconds=20, extra_note="synthetic"))
    assert vectors._require_owner_approval(_approval_host(), 2) is None


def test_approval_malformed_json_exact_refusal(tmp_path, monkeypatch):
    for raw in (b"not json", b'{"owner": "x", "owner": "y"}', b"",
                b'{"a": NaN}', b"null", b"true"):
        vectors, _ = _install_approval_exact(
            tmp_path, monkeypatch, raw=raw,
            meta_over={"st_size": max(len(raw), 2)})
        with _exact("vector-host-not-approved"):
            vectors._require_owner_approval(_approval_host(), 2)


def test_find_model_name_exactly_bounds_batch_payload(monkeypatch):
    # The model string used for request-size accounting is observable at
    # the batch boundary: a longer accounted model splits the batch, a
    # shorter one does not. Fake embedders account as 128 characters; a real
    # loopback host accounts as its own configured model name.
    import json as _json
    from agent_memory_context_manager import semantic_lesson_vectors as vectors
    seen = []
    def record(batch):
        seen.append(batch)
        return tuple((1.0, 0.0) for _ in batch)
    _find(embed_local=record)
    texts = seen[0]
    assert len(texts) == 2
    def payload_len(model):
        return len(_json.dumps({"model": model, "input": texts,
                                "truncate": False}).encode("utf-8"))
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES", payload_len("M" * 128))
    seen.clear()
    _find(embed_local=record)
    assert seen == [texts]
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES",
                        payload_len("M" * 128) - 1)
    seen.clear()
    _find(embed_local=record)
    assert seen == [(texts[0],), (texts[1],)]
    host, http_record = _host_with_http(monkeypatch)
    monkeypatch.setattr(vectors, "MAX_REQUEST_BYTES",
                        payload_len("synthetic:v1"))
    assert len(_find(embed_local=host)) == 1
    assert len(http_record["request"]) == 1


# --- Refusal diagnostics: the public reason stays fixed and finite, while the
# suppressed context names the exact internal check for an on-host debugger. ---

def _refusal_context(call):
    with _exact("vector-host-not-approved") as caught:
        call()
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    return str(caught.value.__context__)


@pytest.mark.parametrize("install,expected", [
    ({"meta_over": {"st_uid": 1000}}, "untrusted approval file"),
    ({"observed_over": {"st_ino": 9999}}, "changed approval file"),
    ({"raw": b" " * 4097, "meta_over": {"st_size": 4096}}, "oversized approval"),
    ({"payload": {}}, "unapproved local runtime"),
])
def test_approval_refusal_context_names_the_failed_check(
        tmp_path, monkeypatch, install, expected):
    vectors, _ = _install_approval_exact(tmp_path, monkeypatch, **install)
    assert _refusal_context(lambda: vectors._require_owner_approval(
        _approval_host(), 2)) == expected


def test_approval_refuses_unapproved_embedder_with_exact_reason():
    with _exact("vector-host-not-approved"):
        _real_require_owner_approval(embed, 2)


@pytest.mark.parametrize("missing,kept", [
    ("O_NOFOLLOW", "O_CLOEXEC"), ("O_CLOEXEC", "O_NOFOLLOW"),
])
def test_approval_open_flags_without_an_optional_platform_flag(
        tmp_path, monkeypatch, missing, kept):
    import os as _os
    vectors, record = _install_approval_exact(tmp_path, monkeypatch)
    expected = _os.O_RDONLY | getattr(_os, kept)
    monkeypatch.delattr(vectors.os, missing)
    assert vectors._require_owner_approval(_approval_host(), 2) is None
    assert record["open_flags"] == [expected]


def test_lead_revision_refusal_context_names_the_field():
    from agent_memory_context_manager.semantic_lesson_vectors import (
        RealLessonVectorLead,
    )
    with _exact_value("vector-lead-revision-invalid") as caught:
        RealLessonVectorLead("LL-101", " ", 0.5)
    assert str(caught.value.__context__) == "source_revision must be non-empty"


def test_find_blank_query_is_refused_before_any_embedding():
    # The request constructor refuses blank text; a forged frozen instance
    # must still not send lesson text to an embedder.
    forged = request()
    object.__setattr__(forged, "task_reference", " ")
    with _exact("vector-query-invalid"):
        find_real_lesson_vectors(
            forged, (lesson(),), complete_snapshot=True, dimensions=2,
            embed_local=lambda _: pytest.fail("blank query reached embedder"))


def test_find_score_above_one_from_rounding_cannot_outrank_an_exact_match():
    near = (0.9999999999999994, 1.0, 1.0)
    rows = (lesson("LL-101", title="near"), lesson("LL-102", title="same"))
    found = _find(rows=rows, dimensions=3, embed_local=lambda batch: tuple(
        near if text.startswith("near") else (1.0, 1.0, 1.0) for text in batch))
    assert [(x.lesson_id, x.similarity) for x in found] == [
        ("LL-101", 1.0), ("LL-102", 1.0)]


@pytest.mark.parametrize("huge", [2 ** 40, -(2 ** 41), 10 ** 400, -(10 ** 400)])
def test_unit_vector_huge_integer_is_refused_without_overflow(huge):
    with _exact("vector-component-invalid"):
        _unit_vector((huge, 1), 2)


def test_transport_failure_exposes_no_private_context(monkeypatch):
    for failure in ({"request_error": True}, {"read_error": True}):
        host, record = _host_with_http(monkeypatch, **failure)
        with _exact("vector-model-unavailable") as caught:
            host(("private text",))
        assert caught.value.__context__ is None
        assert record["close"] == 1
