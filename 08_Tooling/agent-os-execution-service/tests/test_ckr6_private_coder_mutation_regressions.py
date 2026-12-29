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
    # The bound public issue thread is the verified target; there is no
    # separate unchecked parent-issue input in the producer verifier.
    assert producer[0]["thread"] == THREAD
    assert "expected_issue" not in producer[0]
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


# --- Dispatch fence exactness (negative-lane survivors) ---

_FENCE_IDENTITY = "a" * 64
_FENCE_PAYLOAD = (
    b'{"identity_sha256": "' + b"a" * 64 + b'", '
    b'"schema": "agent-os-ckr6-dispatch-fence/v1", '
    b'"state": "dispatch-uncertain"}'
)


def _fence_dir(tmp_path, mode=0o700):
    path = tmp_path / "dispatch-fence"
    path.mkdir(mode=mode)
    path.chmod(mode)
    return path


def test_claim_dispatch_fence_exact_file_flags_mode_and_payload(tmp_path, monkeypatch):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    opens, fsyncs = [], []
    real_open, real_fsync = os.open, os.fsync
    def recording_open(name, flags, mode=0o777, *, dir_fd=None):
        opens.append((name, flags, mode, dir_fd))
        return real_open(name, flags, mode, dir_fd=dir_fd)
    monkeypatch.setattr(subject.os, "open", recording_open)
    monkeypatch.setattr(subject.os, "fsync",
                        lambda fd: (fsyncs.append(fd), real_fsync(fd))[1])
    try:
        subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
    finally:
        monkeypatch.undo()
    expected_flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                      | os.O_NOFOLLOW | os.O_CLOEXEC)
    assert opens == [(_FENCE_IDENTITY + ".json", expected_flags, 0o600, dir_fd)]
    entries = list(fence.iterdir())
    assert [entry.name for entry in entries] == [_FENCE_IDENTITY + ".json"]
    assert entries[0].read_bytes() == _FENCE_PAYLOAD
    assert entries[0].stat().st_mode & 0o777 == 0o600
    # File fsync first, then the containing directory fsync.
    assert len(fsyncs) == 2 and fsyncs[1] == dir_fd and fsyncs[0] != dir_fd
    os.close(dir_fd)


@pytest.mark.parametrize("identity", [
    "A" * 64, "a" * 63, "a" * 65, "g" * 64, "", None, 123, b"a" * 64,
    "a" * 63 + "\n",
])
def test_claim_dispatch_fence_refuses_non_sha256_identity_exactly(tmp_path, identity):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    try:
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._claim_dispatch_fence(dir_fd, identity)
    finally:
        os.close(dir_fd)
    assert str(exc.value) == "dispatch-fence-unconfigured"
    assert list(fence.iterdir()) == []


def test_claim_dispatch_fence_second_claim_and_symlink_refuse_exactly(tmp_path):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    try:
        subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
        assert str(exc.value) == "provider-dispatch-already-fenced"
        other = "b" * 64
        (fence / (other + ".json")).symlink_to(fence / (_FENCE_IDENTITY + ".json"))
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._claim_dispatch_fence(dir_fd, other)
        assert str(exc.value) == "provider-dispatch-already-fenced"
    finally:
        os.close(dir_fd)
    assert (fence / (_FENCE_IDENTITY + ".json")).read_bytes() == _FENCE_PAYLOAD


def test_claim_dispatch_fence_open_oserror_refuses_exactly(tmp_path):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    os.close(dir_fd)  # stale dir_fd: open fails with EBADF, not EEXIST
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
    assert str(exc.value) == "dispatch-fence-unconfigured"
    assert list(fence.iterdir()) == []


def test_claim_dispatch_fence_write_failure_refuses_and_stays_fenced(
        tmp_path, monkeypatch):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    monkeypatch.setattr(subject, "_write_all",
                        lambda fd, raw: (_ for _ in ()).throw(OSError("disk")))
    try:
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
    finally:
        monkeypatch.undo()
        os.close(dir_fd)
    assert str(exc.value) == "dispatch-fence-unconfigured"
    # The fence file exists despite the failed payload write: fail closed.
    assert [entry.name for entry in fence.iterdir()] == [_FENCE_IDENTITY + ".json"]


def test_claim_dispatch_fence_dir_fsync_failure_refuses_exactly(
        tmp_path, monkeypatch):
    fence = _fence_dir(tmp_path)
    dir_fd = os.open(fence, os.O_RDONLY)
    real_fsync = os.fsync
    def failing_dir_fsync(fd):
        if fd == dir_fd:
            raise OSError("dir fsync")
        return real_fsync(fd)
    monkeypatch.setattr(subject.os, "fsync", failing_dir_fsync)
    try:
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._claim_dispatch_fence(dir_fd, _FENCE_IDENTITY)
    finally:
        monkeypatch.undo()
        os.close(dir_fd)
    assert str(exc.value) == "dispatch-fence-unconfigured"
    assert (fence / (_FENCE_IDENTITY + ".json")).read_bytes() == _FENCE_PAYLOAD


@pytest.mark.parametrize("raw", [None, "", "relative/fence", 123, b"/tmp/fence"])
def test_open_dispatch_fence_dir_refuses_unconfigured_exactly(raw, monkeypatch):
    pinned = []
    monkeypatch.setattr(subject, "_open_pinned_dir",
                        lambda path: pinned.append(path))
    env = {} if raw is None else {"AGENT_OS_CKR6_DISPATCH_FENCE_DIR": raw}
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject._open_dispatch_fence_dir(env)
    assert str(exc.value) == "dispatch-fence-unconfigured"
    assert pinned == []


def test_open_dispatch_fence_dir_missing_and_wrong_mode_refuse_exactly(tmp_path):
    with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
        subject._open_dispatch_fence_dir(
            {"AGENT_OS_CKR6_DISPATCH_FENCE_DIR": str(tmp_path / "absent")})
    assert str(exc.value) == "dispatch-fence-unconfigured"
    for mode in (0o755, 0o750, 0o707, 0o777):
        fence = tmp_path / f"fence-{mode:o}"
        fence.mkdir(mode=mode)
        fence.chmod(mode)
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._open_dispatch_fence_dir(
                {"AGENT_OS_CKR6_DISPATCH_FENCE_DIR": str(fence)})
        assert str(exc.value) == "dispatch-fence-unconfigured", oct(mode)


def test_open_dispatch_fence_dir_valid_returns_pinned_dir_fd(tmp_path):
    fence = _fence_dir(tmp_path)
    fd = subject._open_dispatch_fence_dir(
        {"AGENT_OS_CKR6_DISPATCH_FENCE_DIR": str(fence)})
    try:
        info = os.fstat(fd)
        assert info.st_ino == fence.stat().st_ino
        assert info.st_mode & 0o777 == 0o700
    finally:
        os.close(fd)


def test_open_dispatch_fence_dir_fstat_failure_closes_fd_and_refuses_exactly(
        tmp_path, monkeypatch):
    fence = _fence_dir(tmp_path)
    closed = []
    real_close = os.close
    # Isolate the post-open fstat branch from the pinned-dir walk.
    monkeypatch.setattr(subject, "_open_pinned_dir",
                        lambda path: os.open(path, os.O_RDONLY))
    monkeypatch.setattr(subject.os, "fstat",
                        lambda fd: (_ for _ in ()).throw(OSError("fstat")))
    monkeypatch.setattr(subject.os, "close",
                        lambda fd: (closed.append(fd), real_close(fd))[1])
    try:
        with pytest.raises(subject.PrivateCoderDeliveryRefused) as exc:
            subject._open_dispatch_fence_dir(
                {"AGENT_OS_CKR6_DISPATCH_FENCE_DIR": str(fence)})
    finally:
        monkeypatch.undo()
    assert str(exc.value) == "dispatch-fence-unconfigured"
    assert len(closed) == 1 and type(closed[0]) is int


def test_resolve_forwards_exact_operation_and_attempt_to_select_and_verify(
        monkeypatch):
    seen = {}
    selected = producer_result()
    record = {"lessons": [{
        "lesson_id": x.lesson_id, "source_revision": x.source_revision,
        "what_to_do_next_time": x.what_to_do_next_time,
        "guardrail": x.guardrail, "guidance_sha256": x.digest,
    } for x in guidance()]}
    monkeypatch.setattr(
        subject, "_owner_request_envelope",
        lambda req, *, thread, request_id: SimpleNamespace(
            operation="failed-repair", attempt_id="attempt-42"))
    def select(comments, **kw):
        seen["select"] = kw
        return selected
    def producer(transport, reader, **kwargs):
        seen["producer"] = kwargs
        return 888
    monkeypatch.setattr(subject, "select_ckr6_result_comment", select)
    monkeypatch.setattr(subject, "verify_producer", producer)
    monkeypatch.setattr(subject, "read_private_guidance_record",
                        lambda **kwargs: record)
    monkeypatch.setattr(subject, "verify_private_record",
                        lambda *args: True)
    lessons, evidence = resolve()
    assert lessons == guidance()
    assert seen["select"]["expected_operation"] == "failed-repair"
    assert seen["select"]["expected_attempt_id"] == "attempt-42"
    assert seen["producer"]["expected_operation"] == "failed-repair"
    assert seen["producer"]["expected_attempt_id"] == "attempt-42"


def test_main_claims_fence_with_exact_dispatch_identity(tmp_path, capsys,
                                                          monkeypatch):
    """The one-use fence identity binds thread, request, kind and head.

    Each field is non-None and distinct here (PR kind), so substituting
    None for any one of them mints a different fence file and fails.
    """
    head = "a" * 40
    fence = tmp_path / "dispatch-fence"
    fence.mkdir(mode=0o700)
    fence.chmod(0o700)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    for key, value in {
            "GITHUB_TOKEN": "public-token",
            "AGENT_OS_CKR6_PRIVATE_REPOSITORY": REPOSITORY,
            "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN": "private-token",
            "AGENT_OS_CKR6_PROVIDER_CREDENTIAL": "provider-token",
            "AGENT_OS_CKR6_PROVIDER_MODEL": "synthetic-model",
            "AGENT_OS_CKR6_DISPATCH_FENCE_DIR": str(fence)}.items():
        monkeypatch.setenv(key, value)
    attestation = synthetic_attestation()
    monkeypatch.setattr(
        subject, "private_attestation_from_host_config",
        lambda env, **kw: attestation)

    class Transport:
        def __init__(self, *args, **kwargs):
            pass

        def gate_reader(self):
            return object()

        def read_pull(self, number):
            assert number == THREAD
            return {"state": "open", "draft": True, "head": {"sha": head}}

        def read_comment(self, number):
            assert number == REQUEST
            body = "/agent-os ckr6 " + json.dumps({
                "issue_number": THREAD, "operation": "issue-start",
                "repository": "Blummer92/agent-os",
                "task_reference": f"PR #{THREAD} {head}",
            }, sort_keys=True, separators=(",", ":"))
            return {"id": REQUEST, "body": body,
                    "user": {"login": "Blummer92", "id": 32861845},
                    "created_at": CREATED, "updated_at": CREATED,
                    "issue_url": f"{API}/repos/Blummer92/agent-os/issues/{THREAD}"}

    monkeypatch.setattr(subject, "GitHubRestTransport", Transport)
    monkeypatch.setattr(subject, "UrllibHttpClient", lambda *a, **kw: object())
    monkeypatch.setattr(subject, "env_token_source", lambda: object())
    monkeypatch.setattr(
        subject, "resolve_verified_private_guidance",
        lambda **kw: (guidance(), {"thread": THREAD,
                                   "request_comment_id": REQUEST,
                                   "guidance_identity_sha256": "b" * 64}))
    monkeypatch.setattr(subject, "HttpProviderBackend",
                        lambda *a, **kw: object())
    monkeypatch.setattr(
        subject, "deliver_verified_guidance",
        lambda **kw: ("proposed patch", {
            "classification": "request-bytes-sent-and-http-acknowledged",
            "provider_request_id": "provider_request_1234",
            "context_sha256": "c" * 64}))
    identity_calls = []
    real_identity = subject._dispatch_identity

    def recording_identity(**kwargs):
        identity_calls.append(kwargs)
        return real_identity(**kwargs)

    monkeypatch.setattr(subject, "_dispatch_identity", recording_identity)
    assert subject.main([
        "--live", "--thread", str(THREAD), "--confirm-thread", str(THREAD),
        "--request-id", str(REQUEST), "--kind", "pr", "--head", head,
        "--task-file", str(tmp_path / "task.txt"),
        "--output", str(tmp_path / "output.txt"),
        "--receipt", str(tmp_path / "receipt.json")]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == \
        "request-bytes-sent-and-http-acknowledged"
    assert identity_calls == [{
        "thread": THREAD, "request_id": REQUEST, "kind": "pr",
        "head": head, "attestation": attestation}]
    expected_identity = hashlib.sha256(json.dumps({
        "schema": "agent-os-ckr6-dispatch-fence/v1",
        "repository": "Blummer92/agent-os",
        "thread": THREAD, "request_id": REQUEST, "kind": "pr",
        "head": head,
        "private_repository": attestation.repository,
        "private_repository_id": attestation.repository_id,
        "private_record_path": attestation.path,
        "private_record_commit_sha": attestation.commit_sha,
        "private_record_blob_sha": attestation.blob_sha,
        "private_record_sha256": attestation.record_sha256,
    }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    fence_files = list(fence.iterdir())
    assert [path.name for path in fence_files] == [expected_identity + ".json"]
    assert json.loads(fence_files[0].read_bytes()) == {
        "schema": "agent-os-ckr6-dispatch-fence/v1",
        "identity_sha256": expected_identity, "state": "dispatch-uncertain"}
    assert fence_files[0].stat().st_mode & 0o777 == 0o600
