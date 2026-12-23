"""Adversarial mutation regressions for exact private guidance and one-shot CLI.

All provider and GitHub interactions are synthetic and assert no network access.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_coder_delivery as subject
from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from test_ckr6_private_coder_delivery import (
    REPOSITORY_ID, attestation_for, guidance, Response, synthetic_attestation,
)


THREAD, REQUEST = 4375, 777
REPOSITORY = "Blummer92/private-lessons"
BODY = ('/agent-os ckr6 {"issue_number":4375,"operation":"issue-start",'
        '"repository":"Blummer92/agent-os",'
        '"task_reference":"Synthetic private guidance delivery"}')
CREATED = "2026-12-22T12:00:00Z"
API = "https://api.github.com"


def owner_record(**changes):
    record = {
        "id": REQUEST, "created_at": CREATED, "updated_at": CREATED,
        "user": {"login": "Blummer92", "id": 32861845},
        "issue_url": f"{API}/repos/Blummer92/agent-os/issues/{THREAD}",
        "body": BODY,
    }
    record.update(changes)
    return record


class Public:
    def __init__(self, record=None):
        self.record = owner_record() if record is None else record
        self.calls = []
    def get_issue_comment(self, repository, request_id):
        self.calls.append((repository, request_id))
        assert repository == "Blummer92/agent-os"
        assert request_id == REQUEST
        return self.record


class Reader:
    def __init__(self):
        self.calls = []
    def read_issue_comments(self, repository, thread):
        self.calls.append((repository, thread))
        return [{"id": 888, "body": "canonical synthetic result"}]


def producer_result():
    item = guidance()[0]
    return {
        "status": "sufficient", "selected_lesson_ids": [item.lesson_id],
        "selected_lessons": [{
            "lesson_id": item.lesson_id, "source_revision": item.source_revision,
            "guidance_sha256": item.digest,
        }],
    }


def configure_selection(monkeypatch, *, result=None, record=None, valid=True):
    selections, producer_calls, privacy_calls, verify_calls = [], [], [], []
    selected_result = producer_result() if result is None else result
    def select(comments, **kw):
        selections.append((comments, kw))
        assert kw["expected_request_comment_id"] == REQUEST
        assert kw["expected_request_created_at"] == CREATED
        assert kw["expected_issue_number"] == THREAD
        assert kw["expected_repository"] == "Blummer92/agent-os"
        assert kw["expected_operation"] == "issue-start"
        return selected_result
    def producer(transport, reader, **kwargs):
        assert isinstance(transport, Public)
        assert isinstance(reader, Reader)
        producer_calls.append(kwargs)
        assert kwargs["request_id"] == REQUEST
        assert kwargs["request_created"] == CREATED
        assert kwargs["request_body"] == BODY
        assert kwargs["expected_result"] is selected_result
        return 888
    actual_record = {"lessons": [{
        "lesson_id": x.lesson_id,
        "source_revision": x.source_revision,
        "what_to_do_next_time": x.what_to_do_next_time,
        "guardrail": x.guardrail,
        "guidance_sha256": x.digest,
    } for x in guidance()]} if record is None else record
    def private(**kwargs):
        privacy_calls.append(kwargs)
        assert kwargs["thread"] == THREAD
        assert kwargs["request_id"] == REQUEST
        assert kwargs["repository"] == REPOSITORY
        assert kwargs["token"] == "private-token"
        return actual_record
    def verify(record_value, result_value, body, req_id):
        verify_calls.append((record_value, result_value, body, req_id))
        assert record_value is actual_record
        assert result_value is selected_result
        assert body == BODY
        assert req_id == REQUEST
        return valid
    monkeypatch.setattr(subject, "select_ckr6_result_comment", select)
    monkeypatch.setattr(subject, "verify_producer", producer)
    monkeypatch.setattr(subject, "read_private_guidance_record", private)
    monkeypatch.setattr(subject, "verify_private_record", verify)
    return selections, producer_calls, privacy_calls, verify_calls


def resolve(**kwargs):
    return subject.resolve_verified_private_guidance(
        public_transport=kwargs.pop("public_transport", Public()),
        public_reader=kwargs.pop("public_reader", Reader()),
        private_http=object(), private_repository=REPOSITORY,
        private_token="private-token", thread=THREAD, request_id=REQUEST,
        kind="issue", attestation=synthetic_attestation(), **kwargs,
    )


def test_positive_producer_and_private_record_chain_is_exact(monkeypatch):
    selections, producer, privacy, verified = configure_selection(monkeypatch)
    lessons, evidence = resolve()
    assert lessons == guidance()
    assert len(selections) == len(producer) == len(privacy) == len(verified) == 1
    assert producer[0]["now"].tzinfo is timezone.utc
    assert producer[0]["selector_created"].endswith("Z")
    assert evidence == {
        "thread": THREAD, "request_comment_id": REQUEST, "producer_comment_id": 888,
        "lesson_ids": ["LL-103"],
        "guidance_identity_sha256": guidance_identity_sha256([
            (item.lesson_id, item.source_revision, item.digest) for item in guidance()
        ]),
        "private_repository_id": REPOSITORY_ID,
        "private_record_path": "ckr6/v1/issues/4375/requests/777.json",
        "private_record_commit_sha": "c" * 40,
        "private_record_blob_sha": "d" * 40,
    }


@pytest.mark.parametrize("change", [
    {"id": 778}, {"user": None},
    {"user": {"login": "Attacker", "id": 32861845}},
    {"user": {"login": "Blummer92", "id": 1}},
    {"created_at": CREATED, "updated_at": "2026-12-23T12:00:00Z"},
    {"issue_url": API + "/repos/Blummer92/agent-os/issues/111"},
    {"body": "not a CKR6 command"}, {"body": None},
])
def test_untrusted_owner_request_refused_before_selection(monkeypatch, change):
    selections, producer, privacy, verified = configure_selection(monkeypatch)
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="public-request-not-owner-verified"):
        resolve(public_transport=Public(owner_record(**change)))
    assert not selections and not producer and not privacy and not verified


@pytest.mark.parametrize("kind,thread,request_id", [
    ("unknown", THREAD, REQUEST), ("pr", 0, REQUEST),
    ("issue", True, REQUEST), ("issue", THREAD, 0),
    ("issue", THREAD, True),
])
def test_invalid_request_identity_refused_before_public_read(kind, thread, request_id):
    class Never:
        def get_issue_comment(self, *args):
            pytest.fail("must reject before public read")
    with pytest.raises(subject.PrivateCoderDeliveryRefused):
        subject.resolve_verified_private_guidance(
            public_transport=Never(), public_reader=object(),
            private_http=object(), private_repository=REPOSITORY,
            private_token="private-token", thread=thread, request_id=request_id,
            kind=kind,
        )


def test_no_relevant_lesson_prevents_private_read_and_producer(monkeypatch):
    selected = producer_result()
    selected["status"] = "insufficient"
    _, producer, private_reads, checks = configure_selection(monkeypatch, result=selected)
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="public-selection-not-sufficient"):
        resolve()
    assert not producer and not private_reads and not checks


def test_private_content_must_bind_to_public_selection(monkeypatch):
    _, producer, private_reads, checks = configure_selection(monkeypatch, valid=False)
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-record-not-bound-to-producer"):
        resolve()
    assert len(producer) == len(private_reads) == len(checks) == 1


@pytest.mark.parametrize("change", [
    {"lesson_id": "LL-999"}, {"source_revision": "2025-01-01T00:00:00.000Z"},
    {"guidance_sha256": "0" * 64},
])
def test_mismatched_selected_identity_refuses(monkeypatch, change):
    item = guidance()[0]
    row = {
        "lesson_id": item.lesson_id, "source_revision": item.source_revision,
        "what_to_do_next_time": item.what_to_do_next_time,
        "guardrail": item.guardrail, "guidance_sha256": item.digest,
    }
    row.update(change)
    configure_selection(monkeypatch, record={"lessons": [row]})
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-guidance-selection-mismatch"):
        resolve()


@pytest.mark.parametrize("token", ["", "token with spaces", "bad\nheader", "bad\rheader", "bad\x00header"])
def test_private_token_invalid_before_network(token):
    class NoNetwork:
        def request(self, *args, **kwargs):
            pytest.fail("bad token reached network")
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-token-unavailable"):
        subject._json_response(NoNetwork(), path="/repos/Blummer92/private-lessons", token=token)


@pytest.mark.parametrize("status,data,reason", [
    (401, b"{}", "private-github-read-unavailable"),
    (404, b"{}", "private-github-read-unavailable"),
    (200, b"invalid json", "private-github-json-invalid"),
    (200, b"[]", "private-github-json-invalid"),
    (200, b"null", "private-github-json-invalid"),
    (200, b'{"ok":true}', None),
])
def test_private_json_http_protocol_exact(status, data, reason):
    seen = []
    class Fake:
        def request(self, method, url, *, headers):
            seen.append((method, url, headers))
            return Response(status, data)
    if reason:
        with pytest.raises(subject.PrivateCoderDeliveryRefused, match=reason):
            subject._json_response(Fake(), path="/repos/Blummer92/private-lessons", token="private-token")
    else:
        assert subject._json_response(Fake(), path="/repos/Blummer92/private-lessons", token="private-token") == {"ok": True}
    assert len(seen) == 1
    assert seen[0][0] == "GET"
    assert seen[0][1] == API + "/repos/Blummer92/private-lessons"
    assert seen[0][2]["Authorization"] == "Bearer private-token"


def test_private_response_size_is_bounded():
    class Oversized:
        def request(self, *_a, **_k):
            return Response(200, b" " * (subject._MAX_PRIVATE_RESPONSE + 1))
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-github-read-unavailable"):
        subject._json_response(Oversized(), path="/repos/Blummer92/private-lessons", token="private-token")


@pytest.mark.parametrize("record_change", [
    {"private": False}, {"private": None}, {"full_name": "Blummer92/agent-os"},
    {"owner": None}, {"owner": {"login": "Other"}},
])
def test_private_repository_identity_exacts(monkeypatch, record_change):
    base = {"id": REPOSITORY_ID, "private": True, "archived": False,
            "full_name": REPOSITORY,
            "owner": {"login": "Blummer92", "id": 32861845}}
    base.update(record_change)
    called = []
    def stub(http, *, path, token):
        called.append(path)
        if len(called) == 1:
            return base
        pytest.fail("private contents read despite invalid repository")
    monkeypatch.setattr(subject, "_json_response", stub)
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-destination-not-private"):
        subject.read_private_guidance_record(
            repository=REPOSITORY, token="private-token",
            thread=THREAD, request_id=REQUEST, http=object(),
            attestation=synthetic_attestation())
    assert called == ["/repos/" + REPOSITORY]


@pytest.mark.parametrize("invalid", ["Blummer92/agent-os", "broken", "", None])
def test_invalid_private_repository_refused_without_read(invalid):
    class NoHTTP:
        def request(self, *a, **kw):
            pytest.fail("invalid destination requested")
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-destination-invalid"):
        subject.read_private_guidance_record(
            repository=invalid, token="private-token", thread=THREAD,
            request_id=REQUEST, http=NoHTTP())


def test_private_content_type_and_blob_are_checked(monkeypatch):
    path = "ckr6/v1/issues/4375/requests/777.json"
    raw = json.dumps({"lessons": []}).encode()
    blob = b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
    good = {
        "type": "file", "path": path, "encoding": "base64",
        "content": base64.b64encode(raw).decode(), "size": len(raw),
        "sha": hashlib.sha1(blob).hexdigest(),
    }
    for bad in (
        {"type": "dir"}, {"path": "wrong"}, {"encoding": "utf-8"},
        {"content": None}, {"sha": "0" * 40},
        {"content": "%%%"}, {"content": base64.b64encode(b"not-json").decode(),
                            "sha": hashlib.sha1(b"blob 8\x00not-json").hexdigest()},
    ):
        payload = {**good, **bad}
        def fake(http, *, path, token):
            if path == "/repos/" + REPOSITORY:
                return {"id": REPOSITORY_ID, "private": True, "archived": False,
                        "full_name": REPOSITORY,
                        "owner": {"login": "Blummer92", "id": 32861845}}
            return payload
        monkeypatch.setattr(subject, "_json_response", fake)
        with pytest.raises(subject.PrivateCoderDeliveryRefused):
            subject.read_private_guidance_record(
                repository=REPOSITORY, token="private-token",
                thread=THREAD, request_id=REQUEST, http=object(),
                attestation=attestation_for(raw))


def test_private_record_rejects_non_object_even_with_valid_blob(monkeypatch):
    raw = b"[]"
    blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
    def fake(http, *, path, token):
        if path == "/repos/" + REPOSITORY:
            return {"id": REPOSITORY_ID, "private": True, "archived": False,
                    "full_name": REPOSITORY,
                    "owner": {"login": "Blummer92", "id": 32861845}}
        return {"type": "file", "path": "ckr6/v1/issues/4375/requests/777.json",
                "encoding": "base64", "content": base64.b64encode(raw).decode(),
                "size": len(raw), "sha": hashlib.sha1(blob).hexdigest()}
    monkeypatch.setattr(subject, "_json_response", fake)
    with pytest.raises(subject.PrivateCoderDeliveryRefused, match="private-record-content-invalid"):
        subject.read_private_guidance_record(
            repository=REPOSITORY, token="private-token", thread=THREAD,
            request_id=REQUEST, http=object(),
            attestation=attestation_for(raw))


@pytest.mark.parametrize("token,reason", [
    ("", "private-token-unavailable"),
    ("bad\nheader", "private-token-unavailable"),
    ("bad\rheader", "private-token-unavailable"),
    ("bad token", "private-token-unavailable"),
])
def test_private_http_rejects_unsafe_token_before_request(token, reason):
    class Never:
        def request(self, *args, **kwargs):
            pytest.fail("unsafe token reached private HTTP")
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject._json_response(Never(), path="/repos/" + REPOSITORY, token=token)
    assert str(exc.value) == reason


@pytest.mark.parametrize("status,data,reason", [
    (401, b"{}", "private-github-read-unavailable"),
    (404, b"{}", "private-github-read-unavailable"),
    (500, b"{}", "private-github-read-unavailable"),
    (200, b"not-json", "private-github-json-invalid"),
    (200, b"[]", "private-github-json-invalid"),
])
def test_private_http_exact_headers_and_failure_reasons(status, data, reason):
    calls = []
    class FakeAPI:
        def request(self, method, url, *, headers):
            calls.append((method, url, headers))
            return Response(status, data)
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject._json_response(FakeAPI(), path="/repos/" + REPOSITORY,
                               token="private-token")
    assert str(exc.value) == reason
    assert calls == [(
        "GET", API + "/repos/" + REPOSITORY,
        {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer private-token",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "agent-os-ckr6-private-coder",
        },
    )]


def test_private_http_exact_success_headers_and_json_mapping():
    calls = []
    class FakeAPI:
        def request(self, method, url, *, headers):
            calls.append((method, url, headers))
            return Response(200, b'{"ok":true}')
    assert subject._json_response(
        FakeAPI(), path="/repos/" + REPOSITORY,
        token="private-token") == {"ok": True}
    assert calls == [(
        "GET", API + "/repos/" + REPOSITORY,
        {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer private-token",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "agent-os-ckr6-private-coder",
        },
    )]


@pytest.mark.parametrize("kind,thread,request_id,reason", [
    ("other", THREAD, REQUEST, "public-target-invalid"),
    ("issue", 0, REQUEST, "public-target-invalid"),
    ("issue", True, REQUEST, "public-target-invalid"),
    ("issue", THREAD, 0, "public-request-invalid"),
    ("issue", THREAD, False, "public-request-invalid"),
])
def test_private_selector_rejects_exact_invalid_identity_before_network(
    kind, thread, request_id, reason,
):
    class Never:
        def get_issue_comment(self, *args, **kwargs):
            pytest.fail("invalid identity reached GitHub")
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject.resolve_verified_private_guidance(
            public_transport=Never(), public_reader=object(),
            private_http=object(), private_repository=REPOSITORY,
            private_token="private-token", thread=thread,
            request_id=request_id, kind=kind,
        )
    assert str(exc.value) == reason


def test_private_selector_forwards_exact_owner_request_and_producer_fields(monkeypatch):
    seen = {}
    selections, producer, privacy, verified = configure_selection(monkeypatch)
    owner = owner_record()
    class RecordingPublic(Public):
        def get_issue_comment(self, repository, request_id):
            seen["owner_lookup"] = (repository, request_id)
            return owner
    class RecordingReader(Reader):
        def read_issue_comments(self, repository, thread):
            seen["comments"] = (repository, thread)
            return [{"id": 888, "body": "canonical synthetic result"}]
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    http, pin = object(), synthetic_attestation()
    lessons, evidence = subject.resolve_verified_private_guidance(
        public_transport=RecordingPublic(), public_reader=RecordingReader(),
        private_http=http, private_repository=REPOSITORY,
        private_token="private-token", thread=THREAD, request_id=REQUEST,
        kind="issue", now=now, attestation=pin,
    )
    assert privacy[0]["http"] is http
    assert privacy[0]["attestation"] is pin
    assert lessons == guidance()
    assert seen == {
        "owner_lookup": ("Blummer92/agent-os", REQUEST),
        "comments": ("Blummer92/agent-os", THREAD),
    }
    assert len(selections) == len(producer) == len(privacy) == len(verified) == 1
    selected_kw = selections[0][1]
    assert selected_kw["expected_target_kind"] == "issue"
    assert selected_kw["expected_request_comment_id"] == REQUEST
    assert selected_kw["expected_request_created_at"] == CREATED
    assert producer[0]["selector_created"] == "2026-12-22T12:00:00Z"
    assert producer[0]["now"] == now
    assert producer[0]["thread"] == THREAD
    assert producer[0]["kind"] == "issue"
    assert producer[0]["expected_issue"] == THREAD
    assert producer[0]["expected_result"] == producer_result()
    assert evidence["producer_comment_id"] == 888


def test_first_valid_ids_reach_owner_lookup():
    calls = []

    def missing(repository, request_id):
        calls.append((repository, request_id))
        return None

    with pytest.raises(subject.PrivateCoderDeliveryRefused,
                       match="^public-request-not-owner-verified$"):
        subject.resolve_verified_private_guidance(
            public_transport=SimpleNamespace(get_issue_comment=missing),
            public_reader=Reader(), private_http=object(),
            private_repository=REPOSITORY, private_token="private-token",
            thread=1, request_id=1, kind="issue")
    assert calls == [("Blummer92/agent-os", 1)]


def test_empty_verified_selection_refuses_after_record_check(monkeypatch):
    _, _, _, verified = configure_selection(monkeypatch)
    monkeypatch.setattr(subject, "selection_from_verified_result", lambda result: ())
    with pytest.raises(subject.PrivateCoderDeliveryRefused,
                       match="^public-selection-not-sufficient$"):
        resolve()
    assert len(verified) == 1


def test_private_response_at_byte_limit_is_accepted():
    body = b'{"private":true}'.ljust(subject._MAX_PRIVATE_RESPONSE)
    http = SimpleNamespace(request=lambda *a, **kw: Response(200, body))
    assert subject._json_response(
        http, path="/repos/Blummer92/private-lessons", token="private-token",
    ) == {"private": True}
