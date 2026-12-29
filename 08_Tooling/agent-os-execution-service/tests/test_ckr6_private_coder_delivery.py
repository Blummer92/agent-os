"""Fail-closed tests for the private GitHub -> real provider coding handoff."""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass

import pytest

from agent_os_execution_service import ckr6_private_coder_delivery as bridge
from agent_os_execution_service.ckr_guidance_delivery import (
    ResolvedGuidance, compose_context,
)
from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
from agent_os_execution_service.ckr6_model_gateway.provider import ProviderDelivery
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from agent_os_execution_service.ckr6_private_github_handoff import (
    PrivateRecordAttestation,
)

REPOSITORY_ID = 424242
COMMIT_SHA = "c" * 40


def attestation_for(raw, *, thread=4375, request_id=777,
                    repository="Blummer92/private-lessons"):
    blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
    return PrivateRecordAttestation(
        repository=repository, repository_id=REPOSITORY_ID,
        owner_id=32861845,
        path=f"ckr6/v1/issues/{thread}/requests/{request_id}.json",
        commit_sha=COMMIT_SHA, blob_sha=hashlib.sha1(blob).hexdigest())


def synthetic_attestation(*, thread=4375, request_id=777,
                          repository="Blummer92/private-lessons"):
    """Owner pin for mocked-resolver tests (no private read occurs)."""
    return PrivateRecordAttestation(
        repository=repository, repository_id=REPOSITORY_ID,
        owner_id=32861845,
        path=f"ckr6/v1/issues/{thread}/requests/{request_id}.json",
        commit_sha=COMMIT_SHA, blob_sha="d" * 40)


def guidance():
    return (ResolvedGuidance(
        "LL-103", "2026-12-11T15:11:00.000Z",
        "Check the exact applicability case.", "Never assume generic words prove relevance.",
        guidance_digest("LL-103", "2026-12-11T15:11:00.000Z",
                        "Check the exact applicability case.",
                        "Never assume generic words prove relevance."),
    ),)


def test_positive_real_provider_boundary_checks_exact_sent_prompt():
    expected = compose_context("Follow the bounded coding assignment.", "Write a minimal patch.", guidance())
    class Backend:
        calls = 0
        def complete_with_receipt(self, prompt):
            self.calls += 1
            assert prompt == expected
            return "proposed patch", ProviderDelivery(
                received_prompt=prompt,
                request_body_sha256=sha256_text(prompt),
                provider_request_id="provider_request_1234",
            )
    backend = Backend()
    output, evidence = bridge.deliver_verified_guidance(
        guidance=guidance(), host_instructions="Follow the bounded coding assignment.",
        coding_task="Write a minimal patch.", backend=backend)
    assert output == "proposed patch"
    assert evidence["classification"] == "request-bytes-sent-and-http-acknowledged"
    assert evidence["provider_consumption_verified"] is False
    assert evidence["guidance_application_verified"] is False
    assert evidence["provider_request_id"] == "provider_request_1234"
    assert evidence["code_applied"] is False
    assert backend.calls == 1


@pytest.mark.parametrize("mutation", [
    "wrong-prompt", "no-request-id", "wrong-receipt-type", "empty-output",
])
def test_negative_provider_receipt_refuses(mutation):
    class Backend:
        def complete_with_receipt(self, prompt):
            receipt = ProviderDelivery(
                received_prompt="forged" if mutation == "wrong-prompt" else prompt,
                request_body_sha256=sha256_text(prompt),
                provider_request_id=None if mutation == "no-request-id" else "provider_request_1234",
            )
            return ("" if mutation == "empty-output" else "patch"), (
                object() if mutation == "wrong-receipt-type" else receipt)
    with pytest.raises(bridge.PrivateCoderDeliveryRefused):
        bridge.deliver_verified_guidance(
            guidance=guidance(), host_instructions="Host authority.",
            coding_task="Test task.", backend=Backend())


def test_negative_missing_guidance_never_calls_provider():
    class Backend:
        def complete_with_receipt(self, prompt):
            pytest.fail("provider called before guidance verification")
    with pytest.raises(bridge.PrivateCoderDeliveryRefused, match="verified-guidance-required"):
        bridge.deliver_verified_guidance(
            guidance=(), host_instructions="Host authority.",
            coding_task="Test task.", backend=Backend())


@dataclass
class Response:
    status: int
    body: bytes


class PrivateAPI:
    def __init__(self, *, private=True, corrupt=False):
        self.calls = []
        self.private = private
        self.corrupt = corrupt
        self.record = {"schema": "synthetic-private-test"}
    def request(self, method, url, *, headers):
        assert method == "GET"
        assert headers["Authorization"] == "Bearer private-read-token"
        self.calls.append(url)
        if url.endswith("/repos/Blummer92/private-lessons"):
            return Response(200, json.dumps({
                "id": REPOSITORY_ID, "private": self.private,
                "archived": False, "full_name": "Blummer92/private-lessons",
                "owner": {"login": "Blummer92", "id": 32861845},
            }).encode())
        if url.endswith("/contents/ckr6/v1/issues/4375/requests/777.json?ref=" + COMMIT_SHA):
            raw = json.dumps(self.record).encode()
            blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
            sha = hashlib.sha1(blob).hexdigest()
            return Response(200, json.dumps({
                "type": "file", "path": "ckr6/v1/issues/4375/requests/777.json",
                "encoding": "base64", "content": base64.encodebytes(raw).decode(),
                "size": len(raw),
                "sha": "0" * 40 if self.corrupt else sha,
            }).encode())
        pytest.fail("unexpected private GitHub path")


def test_positive_private_github_record_read_checks_visibility_and_blob():
    api = PrivateAPI()
    record = bridge.read_private_guidance_record(
        repository="Blummer92/private-lessons", token="private-read-token",
        thread=4375, request_id=777, http=api,
        attestation=attestation_for(json.dumps(api.record).encode()))
    assert record == api.record
    assert len(api.calls) == 2


@pytest.mark.parametrize("private,corrupt", [(False, False), (True, True)])
def test_negative_private_visibility_and_blob_are_refused(private, corrupt):
    api = PrivateAPI(private=private, corrupt=corrupt)
    with pytest.raises(bridge.PrivateCoderDeliveryRefused):
        bridge.read_private_guidance_record(
            repository="Blummer92/private-lessons", token="private-read-token",
            thread=4375, request_id=777, http=api,
            attestation=attestation_for(json.dumps(api.record).encode()))


def test_negative_public_destination_refused_without_http():
    class NoHTTP:
        def request(self, *args, **kwargs):
            pytest.fail("public destination must fail before network")
    with pytest.raises(bridge.PrivateCoderDeliveryRefused, match="private-destination-invalid"):
        bridge.read_private_guidance_record(
            repository="Blummer92/agent-os", token="private-read-token",
            thread=4375, request_id=777, http=NoHTTP())


@pytest.mark.parametrize("credential", [
    "", "x" * 513, "has space", "bad\ttoken", "bad\ntoken",
    "non-ascii-é", " padded", "padded ", None, 123,
])
def test_provider_backend_init_rejects_unsafe_credential(credential):
    from agent_os_execution_service.ckr6_model_gateway.provider import (
        HttpProviderBackend,
    )
    with pytest.raises(ValueError, match="provider credential"):
        HttpProviderBackend("api.anthropic.com", 443, credential,
                            scheme="https", wire="anthropic-messages",
                            model="synthetic-model")


def test_provider_backend_init_accepts_boundary_credential_and_model():
    from agent_os_execution_service.ckr6_model_gateway.provider import (
        HttpProviderBackend,
    )
    backend = HttpProviderBackend(
        "api.anthropic.com", 443, "x" * 512, scheme="https",
        wire="anthropic-messages", model="a" * 128)
    assert backend._model == "a" * 128
    with pytest.raises(ValueError, match="provider model"):
        HttpProviderBackend("api.anthropic.com", 443, "token",
                            scheme="https", wire="anthropic-messages",
                            model="a" * 129)
    with pytest.raises(ValueError, match="provider model"):
        HttpProviderBackend("api.anthropic.com", 443, "token",
                            scheme="https", wire="anthropic-messages",
                            model="bad model\n")
