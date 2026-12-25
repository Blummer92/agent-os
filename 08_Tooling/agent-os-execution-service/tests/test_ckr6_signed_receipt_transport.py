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


def test_refusal_code_is_constant_and_opaque():
    with pytest.raises(subject.SignedReceiptRefused) as error:
        subject._refuse()
    assert str(error.value) == "signed-receipt-unavailable"


@pytest.mark.parametrize("invalid", [None, 27, b"x" * 32, "x" * 64, "0" * 63])
def test_public_verifier_refuses_bad_key_types_and_lengths_without_leaking(invalid):
    with pytest.raises(subject.SignedReceiptRefused) as error:
        subject._public_verifier(invalid)
    assert str(error.value) == "signed-receipt-unavailable"


@pytest.mark.parametrize("field,value", [
    ("schema", "untrusted-signed-receipt/v1"),
    ("signature", 7),
    ("signature", "g" * 128),
])
def test_signed_container_rejects_wrong_schema_or_signature_type(field, value):
    envelope = subject.signed_envelope(receipt(), SECRET)
    envelope[field] = value
    with pytest.raises(subject.SignedReceiptRefused):
        subject.verify_envelope(envelope, key_hex=PUBLIC, repository=REPO,
                                thread=THREAD, request_id=REQUEST)


@pytest.mark.parametrize("alteration", ["extra", "missing", "list", "object"])
def test_signed_container_requires_exact_dictionary_shape(alteration):
    envelope = subject.signed_envelope(receipt(), SECRET)
    if alteration == "extra":
        envelope["extra"] = "not-authoritative"
    elif alteration == "missing":
        del envelope["schema"]
    elif alteration == "list":
        envelope = [envelope]
    else:
        envelope = 17
    with pytest.raises(subject.SignedReceiptRefused) as error:
        subject.verify_envelope(envelope, key_hex=PUBLIC, repository=REPO,
                                thread=THREAD, request_id=REQUEST)
    assert str(error.value) == "signed-receipt-unavailable"


@pytest.mark.parametrize("repository,token", [
    ("Blummer92/agent-os", "private-token"),
    (REPO, None),
    ("", "private-token"),
    ("../private-repo", "private-token"),
    (None, "private-token"),
    (99, "private-token"),
])
def test_bad_private_repo_or_credential_refuses_before_network(
    monkeypatch, repository, token,
):
    requested = []

    def forbidden_api(*args, **kwargs):
        requested.append((args, kwargs))
        raise AssertionError("Invalid private repository input reached GitHub API")

    monkeypatch.setattr(subject, "github_api", forbidden_api)
    with pytest.raises(subject.SignedReceiptRefused):
        subject._checked_private_repo(repository, token)
    assert requested == []


@pytest.mark.parametrize("field,value", [
    ("private", False), ("private", "true"), ("archived", True),
    ("full_name", "Blummer92/agent-os"), ("id", "123456"), ("id", True),
    ("owner", None), ("owner", {}),
    ("owner", {"login": "untrusted", "id": 32861845}),
    ("owner", {"login": "Blummer92", "id": 12}),
    ("owner", {"login": "Blummer92", "id": "32861845"}),
    ("default_branch", 123), ("default_branch", "invalid branch"),
])
def test_repository_metadata_validation_rejects_every_untrusted_identity(
    monkeypatch, field, value,
):
    repo = {"private": True, "archived": False, "full_name": REPO,
            "id": 123456, "default_branch": "main",
            "owner": {"login": "Blummer92", "id": 32861845}}
    repo[field] = value
    requests = []

    def api(method, path, token, payload=None):
        requests.append((method, path))
        return 200, repo

    monkeypatch.setattr(subject, "github_api", api)
    with pytest.raises(subject.SignedReceiptRefused):
        subject._checked_private_repo(REPO, "private-token")
    assert requests == [("GET", f"/repos/{REPO}")]


def test_repository_http_status_not_success_must_refuse(monkeypatch):
    monkeypatch.setattr(subject, "github_api", lambda *args: (
        403, {"private": True, "archived": False, "full_name": REPO,
              "id": 123456, "default_branch": "main",
              "owner": {"login": "Blummer92", "id": 32861845}}))
    with pytest.raises(subject.SignedReceiptRefused):
        subject._checked_private_repo(REPO, "private-token")


def test_cli_check_signer_exercises_success_and_safe_failure(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY", SECRET)
    assert subject.main(["check-signer"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "signer-configured"}
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY", "invalid")
    assert subject.main(["check-signer"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "signed-receipt-unavailable",
    }


def test_cli_disabled_publisher_does_not_read_file_or_publish(monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "disabled")
    monkeypatch.setattr(
        subject, "read_bounded_regular_file",
        lambda *args, **kwargs: pytest.fail("disabled publisher read an input file"),
    )
    monkeypatch.setattr(
        subject, "publish_receipt",
        lambda *args, **kwargs: pytest.fail("disabled publisher wrote a receipt"),
    )
    assert subject.main(["publish", "--receipt-file", "/unused.json"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "signed-receipt-unavailable",
    }


def test_cli_enabled_publish_passes_exact_trusted_inputs(monkeypatch, capsys):
    raw = subject._canonical(receipt())
    calls = []
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", REPO)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY", SECRET)

    def read_file(path, *, max_bytes):
        calls.append(("read", path, max_bytes))
        return raw

    def publish(value, *, repository, token, signing_key_hex):
        calls.append(("publish", value, repository, token, signing_key_hex))

    monkeypatch.setattr(subject, "read_bounded_regular_file", read_file)
    monkeypatch.setattr(subject, "publish_receipt", publish)
    assert subject.main(["publish", "--receipt-file", "/trusted/receipt.json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "signed-receipt-published-private",
    }
    assert calls == [
        ("read", "/trusted/receipt.json", 4096),
        ("publish", receipt(), REPO, "private-token", SECRET),
    ]


def test_cli_install_passes_pinned_receipt_to_owner_destination(monkeypatch, capsys, tmp_path):
    destination = tmp_path / "installed.json"
    calls = []
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", REPO)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "read-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY", PUBLIC)

    def download(*, repository, token, key_hex, thread, request_id):
        calls.append(("download", repository, token, key_hex, thread, request_id))
        return receipt()

    def install(value, *, destination, repository, thread, request_id):
        calls.append(("install", value, destination, repository, thread, request_id))

    monkeypatch.setattr(subject, "download_receipt", download)
    monkeypatch.setattr(subject, "install_receipt", install)
    assert subject.main([
        "install", "--thread", str(THREAD), "--request-id", str(REQUEST),
        "--destination", str(destination),
    ]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "owner-verified-receipt-installed",
        "attestation_file": str(destination), "thread": THREAD,
        "request_id": REQUEST,
    }
    assert calls == [
        ("download", REPO, "read-token", PUBLIC, THREAD, REQUEST),
        ("install", receipt(), destination, REPO, THREAD, REQUEST),
    ]


def test_cli_install_failure_is_opaque_and_never_writes(monkeypatch, capsys, tmp_path):
    def download(**kwargs):
        raise subject.SignedReceiptRefused("private-data-must-not-leak")

    monkeypatch.setattr(subject, "download_receipt", download)
    monkeypatch.setattr(
        subject, "install_receipt",
        lambda *args, **kwargs: pytest.fail("failed download attempted installation"),
    )
    assert subject.main([
        "install", "--thread", str(THREAD), "--request-id", str(REQUEST),
        "--destination", str(tmp_path / "missing.json"),
    ]) == 2
    output = capsys.readouterr().out
    assert "private-data-must-not-leak" not in output
    assert json.loads(output) == {
        "status": "blocked", "reason": "signed-receipt-unavailable",
    }


def test_cli_help_presents_signed_receipt_purpose(capsys):
    with pytest.raises(SystemExit) as error:
        subject.main(["--help"])
    assert error.value.code == 0
    output = capsys.readouterr()
    assert subject.__doc__.splitlines()[0] in output.out
    assert "publish" in output.out
    assert "install" in output.out
    assert output.err == ""


@pytest.mark.parametrize("argv", [
    [],
    ["publish"],
    ["install", "--request-id", str(REQUEST), "--destination", "/unused.json"],
    ["install", "--thread", str(THREAD), "--destination", "/unused.json"],
    ["install", "--thread", str(THREAD), "--request-id", str(REQUEST)],
])
def test_cli_requires_action_and_all_security_binding_arguments(argv, capsys):
    # A missing binding is a parser error, not a caught runtime refusal.
    # This guarantees no partial or ambiguous request reaches the publisher
    # or the private reader.
    with pytest.raises(SystemExit) as error:
        subject.main(argv)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert "error:" in output.err
    assert "signed-receipt-published-private" not in output.out
    assert "owner-verified-receipt-installed" not in output.out
