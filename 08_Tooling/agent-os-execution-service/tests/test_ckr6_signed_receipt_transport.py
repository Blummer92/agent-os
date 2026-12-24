"""Synthetic contract tests: no real GitHub network, private records or secrets."""
import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_os_execution_service import ckr6_signed_receipt_transport as subject
from agent_os_execution_service.ckr6_private_github_handoff import RECEIPT_SCHEMA

REPO = "Blummer92/agent-os-ckr6-lessons"
THREAD = 4375
REQUEST = 7744359682
SECRET = "01" * 32
PUBLIC = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(SECRET)).public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw).hex()


def receipt():
    return {
        "schema": RECEIPT_SCHEMA, "repository": REPO,
        "repository_id": 123456, "owner_id": 32861845,
        "path": f"ckr6/v1/issues/{THREAD}/requests/{REQUEST}.json",
        "commit_sha": "a" * 40, "blob_sha": "b" * 40,
        "record_sha256": "c" * 64,
        "issue_number": THREAD, "request_comment_id": REQUEST,
        "operation": "issue-start", "attempt_id": None,
    }


def test_valid_sign_and_verify_roundtrip():
    record = receipt()
    envelope = subject.signed_envelope(record, SECRET)
    assert subject.verify_envelope(envelope, key_hex=PUBLIC, repository=REPO,
                                   thread=THREAD, request_id=REQUEST) == record


@pytest.mark.parametrize("change", [
    {"repository_id": 99}, {"commit_sha": "d" * 40},
    {"record_sha256": "e" * 64}, {"request_comment_id": 88},
])
def test_signature_or_identity_tampering_fails_closed(change):
    envelope = subject.signed_envelope(receipt(), SECRET)
    envelope["receipt"] = {**receipt(), **change}
    with pytest.raises(subject.SignedReceiptRefused):
        subject.verify_envelope(envelope, key_hex=PUBLIC, repository=REPO,
                                thread=THREAD, request_id=REQUEST)


def test_wrong_public_key_is_rejected():
    envelope = subject.signed_envelope(receipt(), SECRET)
    wrong = Ed25519PrivateKey.from_private_bytes(bytes.fromhex("02" * 32)).public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw).hex()
    with pytest.raises(subject.SignedReceiptRefused):
        subject.verify_envelope(envelope, key_hex=wrong, repository=REPO,
                                thread=THREAD, request_id=REQUEST)


def test_missing_invalid_keys_and_schema_fail_closed():
    for secret in ("", "not-a-key", "f" * 63, None):
        with pytest.raises(subject.SignedReceiptRefused):
            subject.signed_envelope(receipt(), secret)
    for bad in ({"schema": "wrong"}, [], None, {**receipt(), "extra": "oops"}):
        with pytest.raises(subject.SignedReceiptRefused):
            subject.signed_envelope(bad, SECRET)


def test_publisher_creates_only_private_signed_receipt(monkeypatch):
    seen = []
    signed = subject.signed_envelope(receipt(), SECRET)
    raw = subject._canonical(signed)
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

    def api(method, path, token, payload=None):
        seen.append((method, path))
        assert token == "private-token"
        if method == "GET":
            return 200, {"private": True, "archived": False, "full_name": REPO,
                         "id": 123456, "default_branch": "main",
                         "owner": {"login": "Blummer92", "id": 32861845}}
        assert payload["branch"] == "main"
        assert base64.b64decode(payload["content"]) == raw
        return 201, {"content": {"path": subject.receipt_path(THREAD, REQUEST), "sha": blob}}

    monkeypatch.setattr(subject, "github_api", api)
    subject.publish_receipt(receipt(), repository=REPO, token="private-token",
                            signing_key_hex=SECRET)
    assert [entry[0] for entry in seen] == ["GET", "PUT"]
    assert seen[-1][1] == f"/repos/{REPO}/contents/{subject.receipt_path(THREAD, REQUEST)}"


def test_private_signed_receipt_download_and_secure_install(monkeypatch, tmp_path):
    envelope = subject.signed_envelope(receipt(), SECRET)
    raw = subject._canonical(envelope)
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

    def api(method, path, token, payload=None):
        assert method == "GET"
        if path == f"/repos/{REPO}":
            return 200, {"private": True, "archived": False, "full_name": REPO,
                         "id": 123456, "default_branch": "main",
                         "owner": {"login": "Blummer92", "id": 32861845}}
        assert path == f"/repos/{REPO}/contents/{subject.receipt_path(THREAD, REQUEST)}"
        return 200, {"type": "file", "path": subject.receipt_path(THREAD, REQUEST),
                     "encoding": "base64", "size": len(raw), "sha": blob,
                     "content": base64.b64encode(raw).decode()}

    monkeypatch.setattr(subject, "github_api", api)
    actual = subject.download_receipt(repository=REPO, token="private-token",
                                      key_hex=PUBLIC, thread=THREAD, request_id=REQUEST)
    assert actual == receipt()
    target = tmp_path / "pin.json"
    subject.install_receipt(actual, destination=target, repository=REPO,
                            thread=THREAD, request_id=REQUEST)
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_text()) == actual
    with pytest.raises(subject.SignedReceiptRefused):
        subject.install_receipt(actual, destination=target, repository=REPO,
                                thread=THREAD, request_id=REQUEST)


def test_private_repo_id_mismatch_blocks_before_write(monkeypatch):
    def api(method, path, token, payload=None):
        assert method == "GET", "must not PUT on mismatch"
        return 200, {"private": True, "archived": False, "full_name": REPO,
                     "id": 999, "default_branch": "main",
                     "owner": {"login": "Blummer92", "id": 32861845}}
    monkeypatch.setattr(subject, "github_api", api)
    with pytest.raises(subject.SignedReceiptRefused):
        subject.publish_receipt(receipt(), repository=REPO, token="private-token",
                                signing_key_hex=SECRET)
