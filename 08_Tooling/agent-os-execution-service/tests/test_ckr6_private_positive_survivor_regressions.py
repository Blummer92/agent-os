"""Exact contracts for PR4467 positive mutation survivors; all network synthetic."""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_coder_delivery as delivery
from agent_os_execution_service import ckr6_private_ab_experiment as experiment
from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
from agent_os_execution_service.ckr6_model_gateway.provider import ProviderDelivery
from agent_os_execution_service.ckr_guidance_delivery import (
    advisory_context, guidance_identity_sha256, compose_context,
)
from test_ckr6_private_coder_delivery import (
    COMMIT_SHA, REPOSITORY_ID, attestation_for, guidance, Response,
    synthetic_attestation,
)


REPO = "Blummer92/private-lessons"
PATH = "ckr6/v1/issues/4375/requests/777.json"


def read_record(monkeypatch, raw, *, thread=4375, request=777, blob_sha=None,
                encoding="base64", type_="file", content=None, attestation=None):
    observed = []
    blob = b"blob " + str(len(raw)).encode() + b"\x00" + raw
    record = {
        "type": type_, "path": PATH, "encoding": encoding,
        "content": base64.b64encode(raw).decode() if content is None else content,
        "size": len(raw),
        "sha": hashlib.sha1(blob).hexdigest() if blob_sha is None else blob_sha,
    }
    def fetch(http, *, path, token):
        observed.append((path, token))
        if len(observed) == 1:
            assert path == "/repos/" + REPO
            return {"id": REPOSITORY_ID, "private": True, "archived": False,
                    "full_name": REPO,
                    "owner": {"login": "Blummer92", "id": 32861845}}
        assert len(observed) == 2
        assert path == "/repos/" + REPO + "/contents/" + PATH + "?ref=" + COMMIT_SHA
        return record
    monkeypatch.setattr(delivery, "_json_response", fetch)
    return observed, lambda: delivery.read_private_guidance_record(
        repository=REPO, token="private-read", thread=thread,
        request_id=request, http=object(),
        attestation=(attestation if attestation is not None else
                     attestation_for(raw, thread=thread, request_id=request)))


@pytest.mark.parametrize("thread,request_id", [
    (0, 777), (1, 0), (-1, 777), (4375, -1),
    (True, 777), (4375, False),
    ("4375", 777), (4375, "777"),
])
def test_invalid_private_record_numeric_identity_fails_before_network(monkeypatch, thread, request_id):
    calls, run = read_record(monkeypatch, b"{}", thread=thread, request=request_id)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused, match="^private-record-identity-invalid$"):
        run()
    assert calls == []


def test_lowest_valid_issue_and_request_are_allowed(monkeypatch):
    calls, run = read_record(monkeypatch, b"{}", thread=1, request=1)
    # GitHub path comes from exactly the IDs, not a hardcoded fixture path;
    # the second fake read therefore checks the correct dynamic destination.
    with pytest.raises(AssertionError):
        run()
    assert len(calls) == 2


def test_exact_private_content_digest_and_payload(monkeypatch):
    raw = b'{"selected":true}'
    calls, run = read_record(monkeypatch, raw)
    assert run() == {"selected": True}
    assert len(calls) == 2


@pytest.mark.parametrize("content,reason", [
    ("%%%e30=", "private-record-content-invalid"),
    ("%", "private-record-content-invalid"),
])
def test_invalid_base64_does_not_silently_decode(monkeypatch, content, reason):
    calls, run = read_record(monkeypatch, b"{}", content=content)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused, match="^" + reason + "$"):
        run()
    assert len(calls) == 2


def test_oversize_private_content_has_exact_refusal(monkeypatch):
    monkeypatch.setattr(delivery, "_MAX_BODY_BYTES", 2)
    calls, run = read_record(monkeypatch, b'{} ')
    with pytest.raises(delivery.PrivateCoderDeliveryRefused, match="^private-record-oversize$"):
        run()
    assert len(calls) == 2


def test_exact_byte_limit_is_allowed(monkeypatch):
    monkeypatch.setattr(delivery, "_MAX_BODY_BYTES", 2)
    calls, run = read_record(monkeypatch, b'{}')
    assert run() == {}
    assert len(calls) == 2


@pytest.mark.parametrize("change,reason", [
    ({"type": "dir"}, "private-record-content-invalid"),
    ({"path": "/unexpected"}, "private-record-content-invalid"),
    ({"encoding": "utf-8"}, "private-record-content-invalid"),
    ({"sha": "0" * 40}, "private-record-blob-mismatch"),
])
def test_bad_private_file_metadata_returns_exact_reason(monkeypatch, change, reason):
    raw = b'{}'
    blob = b"blob " + str(len(raw)).encode() + b"\x00" + raw
    payload = {"type": "file", "path": PATH, "encoding": "base64",
               "content": base64.b64encode(raw).decode(), "size": len(raw),
               "sha": hashlib.sha1(blob).hexdigest()}
    payload.update(change)
    calls = []
    def fetch(http, *, path, token):
        calls.append(path)
        return ({"id": REPOSITORY_ID, "private": True, "archived": False,
                 "full_name": REPO,
                 "owner": {"login": "Blummer92", "id": 32861845}}
                if len(calls) == 1 else payload)
    monkeypatch.setattr(delivery, "_json_response", fetch)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused, match="^" + reason + "$"):
        delivery.read_private_guidance_record(
            repository=REPO, token="private-read",
            thread=4375, request_id=777, http=object(),
            attestation=attestation_for(raw))
    assert len(calls) == 2


@pytest.mark.parametrize("text", ["", " \n ", None, False, 11])
def test_bad_coding_task_preparation_is_explicit(text):
    kw = dict(base_sha="a" * 40, task=text, setup="setup", rubric="rubric",
              lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
              guidance_sha256="b" * 64, private_record_path=PATH)
    with pytest.raises(ValueError, match="^task-empty$"):
        experiment.prepare(**kw)


def test_prepare_manifest_fields_are_contractual():
    kw = dict(base_sha="a" * 40, task="task", setup="setup", rubric="rubric",
              lesson_id="LL-103", lesson_revision="2026-12-11T15:11:00.000Z",
              guidance_sha256="b" * 64, private_record_path=PATH)
    pair = experiment.prepare(**kw)
    expected = {
        "schema": experiment.SCHEMA,
        "base_sha": "a" * 40,
        "task_sha256": sha256_text("task"),
        "setup_sha256": sha256_text("setup"),
        "rubric_sha256": sha256_text("rubric"),
        "lesson_id": "LL-103",
        "lesson_revision": "2026-12-11T15:11:00.000Z",
        "guidance_sha256": "b" * 64,
        "private_record_path": PATH,
        "token_accounting": "end-to-end-total",
        "execution_authorized": False,
        "provider_received": False,
    }
    assert pair == {
        "control": {**expected, "arm": "control",
                    "guidance_policy": "experiment-only-withhold-designated-lesson"},
        "lesson": {**expected, "arm": "lesson",
                   "guidance_policy": "verify-private-record-before-model"},
    }


@pytest.mark.parametrize("variant,code", [
    ("invalid-guidance", "verified-guidance-required"),
    ("bad-receipt", "provider-receipt-unsupported"),
    ("no-provider-id", "provider-delivery-not-proven"),
    ("empty-answer", "provider-output-invalid"),
])
def test_provider_deliver_refusal_codes_are_exact(variant, code):
    class Fake:
        def complete_with_receipt(self, context):
            prompt = context
            receipt = ProviderDelivery(prompt, sha256_text(prompt),
                                        None if variant == "no-provider-id" else "provider_1234")
            if variant == "bad-receipt":
                receipt = object()
            return ("   " if variant == "empty-answer" else "patch", receipt)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        delivery.deliver_verified_guidance(
            guidance=() if variant == "invalid-guidance" else guidance(),
            host_instructions="Host rules.", coding_task="Patch this.", backend=Fake())
    assert str(exc.value) == code


def test_provider_delivery_returns_complete_exact_audit_fields():
    items = guidance()
    context = compose_context("Host rules.", "Patch this.", items)
    class Fake:
        calls = []
        def complete_with_receipt(self, prompt):
            self.calls.append(prompt)
            return "a patch", ProviderDelivery(
                prompt, sha256_text(prompt), "provider_1234")
    backend = Fake()
    output, observed = delivery.deliver_verified_guidance(
        guidance=items, host_instructions="Host rules.",
        coding_task="Patch this.", backend=backend)
    assert backend.calls == [context]
    assert output == "a patch"
    assert observed == {
        "classification": "request-bytes-sent-and-http-acknowledged",
        "evidence_class": "request-bytes-sent-and-http-acknowledged",
        "provider_consumption_verified": False,
        "guidance_application_verified": False,
        "provider_request_id": "provider_1234",
        "request_body_sha256": sha256_text(context),
        "context_sha256": sha256_text(context),
        "guidance_identity_sha256": guidance_identity_sha256([
            (g.lesson_id, g.source_revision, g.digest) for g in items]),
        "code_applied": False,
        "independent_qa": "not-verified",
    }


def test_exact_invalid_private_repository_refusal_without_network(monkeypatch):
    calls = []
    def fail(http, *, path, token):
        calls.append(path)
        raise AssertionError("invalid repository must not reach GitHub")
    monkeypatch.setattr(delivery, "_json_response", fail)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        delivery.read_private_guidance_record(
            repository="Blummer92/agent-os", token="private-read",
            thread=4375, request_id=777, http=object())
    assert str(exc.value) == "private-destination-invalid"
    assert calls == []


def test_exact_non_private_repository_refusal_before_file_read(monkeypatch):
    calls = []
    def fake(http, *, path, token):
        calls.append(path)
        assert len(calls) == 1
        return {"private": False, "full_name": REPO,
                "owner": {"login": "Blummer92"}}
    monkeypatch.setattr(delivery, "_json_response", fake)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        delivery.read_private_guidance_record(
            repository=REPO, token="private-read",
            thread=4375, request_id=777, http=object(),
            attestation=synthetic_attestation())
    assert str(exc.value) == "private-destination-not-private"
    assert calls == ["/repos/" + REPO]


def test_exact_nonobject_private_record_refusal(monkeypatch):
    calls, run = read_record(monkeypatch, b'[]')
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        run()
    assert str(exc.value) == "private-record-content-invalid"
    assert len(calls) == 2


def test_wrapped_github_base64_is_accepted_without_interstitial_bytes(monkeypatch):
    payload = {"long": "x" * 300}
    raw = json.dumps(payload).encode()
    wrapped = base64.encodebytes(raw).decode()
    assert len(wrapped.splitlines()) > 2
    calls, run = read_record(monkeypatch, raw, content=wrapped)
    assert run() == payload
    assert len(calls) == 2


@pytest.mark.parametrize("content", [
    "e31=",  # non-canonical unused pad bits: decodes to the same b"{}"
    "e32=",
    "e3/=",
])
def test_private_record_rejects_noncanonical_base64_even_when_decodable(monkeypatch, content):
    raw = b"{}"
    assert base64.b64decode(content) != raw or base64.b64encode(raw).decode() != content
    calls, run = read_record(monkeypatch, raw, content=content)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-content-invalid$"):
        run()
    assert len(calls) == 2


@pytest.mark.parametrize("tamper", ["suffix", "unrelated", "wrong-type"])
def test_delivery_verifier_refuses_altered_receipt_prompt(tamper):
    items = guidance()
    class Backend:
        def complete_with_receipt(self, context):
            received = (context + " unexpected" if tamper == "suffix"
                        else "unrelated" if tamper == "unrelated"
                        else None)
            receipt = ProviderDelivery(context, sha256_text(context), "provider_1234")
            object.__setattr__(receipt, "received_prompt", received)
            return "synthetic patch", receipt
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^provider-delivery-not-proven$"):
        delivery.deliver_verified_guidance(
            guidance=items, host_instructions="Host rules.",
            coding_task="Patch this.", backend=Backend())


def test_dispatch_fence_identity_is_canonically_pinned():
    """Golden wire identity binds every owner request and private record field."""
    pin = replace(synthetic_attestation(), record_sha256="e" * 64)
    digest = delivery._dispatch_identity(
        thread=4375, request_id=777, kind="pr",
        head="a" * 40, attestation=pin,
    )
    assert digest == "27a03d04dc339939c91362cd326f6b1aeeaf1f029de8453633d5a9057b7685a6"


def test_private_record_rejects_forged_sha1_even_when_file_metadata_agrees(monkeypatch):
    raw = b'{"selected":true}'
    forged_sha = "f" * 40
    pin = replace(attestation_for(raw), blob_sha=forged_sha)
    calls, read = read_record(monkeypatch, raw, blob_sha=forged_sha, attestation=pin)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-blob-mismatch$"):
        read()
    assert len(calls) == 2


def test_private_record_checks_optional_sha256_pin_against_exact_bytes(monkeypatch):
    raw = b'{"selected":true}'
    good = replace(attestation_for(raw),
                   record_sha256=hashlib.sha256(raw).hexdigest())
    calls, read = read_record(monkeypatch, raw, attestation=good)
    assert read() == {"selected": True}
    assert len(calls) == 2

    wrong = replace(good, record_sha256="0" * 64)
    calls, read = read_record(monkeypatch, raw, attestation=wrong)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-blob-mismatch$"):
        read()
    assert len(calls) == 2


def _synthetic_ckr11_records():
    from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness
    from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence

    def lesson(identity, match):
        return LessonRecordEvidence(
            lesson_id=identity, source_revision="rev-1",
            title="recheck Python tests" if match else "unrelated policy",
            ecosystem="Python" if match else "governance",
            capability_kind="testing" if match else "unrelated",
            status="Applied", surface_before_work=True,
            currentness=KnowledgeCurrentness.CURRENT,
            what_to_do_next_time="recheck tests", guardrail="verify exact revision",
            canonical_github_refs=("https://github.com/Blummer92/agent-os/pull/4467",),
            evidence_refs=(), keywords=("testing",) if match else (),
        )
    return {"LL-101": lesson("LL-101", True),
            "LL-102": lesson("LL-102", True),
            "LL-103": lesson("LL-103", False)}


def _synthetic_ckr11_request():
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
    return CodingKnowledgeRequest(
        task_reference="fix tests", ecosystem_hints=("python",),
        capability_keywords=("testing",), specialized_knowledge_required=True,
    )


def test_ckr11_semantic_ranking_does_not_admit_unmatched_leads(monkeypatch):
    """Whole canonical snapshot, opt-in leads, existing CKR2 veto and budget."""
    from agent_memory_context_manager import lesson_retrieval_orchestrator as orch
    from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus
    from agent_memory_context_manager.semantic_lesson_vectors import RealLessonVectorLead

    records = _synthetic_ckr11_records()
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
    req = CodingKnowledgeRequest(
        task_reference="fix tests", ecosystem_hints=("python",),
        capability_keywords=("testing",), library_hints=(),
        specialized_knowledge_required=True,
    )
    monkeypatch.setenv("AGENT_OS_CKR11_VECTOR_MODE", "on")
    monkeypatch.setattr(orch, "normalize_lesson_row", lambda row: records[row["id"]])
    monkeypatch.setattr(orch, "_owner_configured_vector_runtime",
                        lambda: SimpleNamespace(dimensions=2))
    observed = []
    def leads(req, snapshot, *, complete_snapshot, embed_local, dimensions):
        observed.append((complete_snapshot, dimensions,
                         tuple(row.lesson_id for row in snapshot)))
        return (RealLessonVectorLead("LL-103", "rev-1", 0.99),
                RealLessonVectorLead("LL-102", "rev-1", 0.98))
    monkeypatch.setattr(orch, "find_real_lesson_vectors", leads)
    result = orch.orchestrate_lesson_retrieval(
        req, execute_read=lambda query: {
            "results": [{"id": identity} for identity in records],
            "has_more": False,
        },
    )
    assert observed == [(True, 2, ("LL-101", "LL-102", "LL-103"))]
    assert result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ("LL-102", "LL-101")
    assert result.retrieval_diagnostics["semantic_state"] == "reranked"


def test_ckr11_incomplete_snapshot_blocks_vector_execution(monkeypatch):
    from agent_memory_context_manager import lesson_retrieval_orchestrator as orch

    monkeypatch.setenv("AGENT_OS_CKR11_VECTOR_MODE", "on")
    monkeypatch.setattr(
        orch, "find_real_lesson_vectors",
        lambda *args, **kw: pytest.fail("partial Notion snapshot reached vectors"),
    )
    result = orch.orchestrate_lesson_retrieval(
        _synthetic_ckr11_request(), execute_read=lambda query: {
            "results": [{"object": "page"}],
            "has_more": True, "next_cursor": None,
        },
    )
    assert result.selected_lesson_ids == ()
    assert result.retrieval_diagnostics["selection_basis"] == "not-evaluated"
