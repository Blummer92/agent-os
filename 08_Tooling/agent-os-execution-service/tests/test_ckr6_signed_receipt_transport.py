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


# Positive-lane exact-head mutation regressions. All I/O is synthetic.
# These distinguish producer/reader contracts from superficially equivalent
# responses, preserve the original acceptance behavior and never use secrets.

@pytest.mark.parametrize("thread,request_id", [
    (1, 1), (1, REQUEST), (THREAD, 1),
])
def test_receipt_path_accepts_valid_minimum_identifiers(thread, request_id):
    assert subject.receipt_path(thread, request_id) == (
        f"ckr6/v1/receipts/issues/{thread}/requests/{request_id}.json"
    )


@pytest.mark.parametrize("thread,request_id", [
    (True, REQUEST), (THREAD, True), (1.0, REQUEST),
    (THREAD, 1.0), (0, REQUEST), (THREAD, 0),
    (-1, REQUEST), (THREAD, -1),
])
def test_receipt_path_strict_identity_boundaries(thread, request_id):
    with pytest.raises(subject.SignedReceiptRefused):
        subject.receipt_path(thread, request_id)


def _publisher_api(monkeypatch, *, status=201, malformed=None):
    signed = subject.signed_envelope(receipt(), SECRET)
    raw = subject._canonical(signed)
    expected = hashlib.sha1(
        b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
    ).hexdigest()
    path = subject.receipt_path(THREAD, REQUEST)
    seen = []
    monkeypatch.setattr(
        subject, "_checked_private_repo",
        lambda repository, token: {"id": 123456, "default_branch": "main"},
    )

    def api(method, url, token, payload=None):
        assert (method, url, token) == (
            "PUT", f"/repos/{REPO}/contents/{path}", "private-token"
        )
        assert payload["message"] == (
            "Store signed CKR6 record receipt for authenticated reader"
        )
        assert payload["branch"] == "main"
        assert base64.b64decode(payload["content"], validate=True) == raw
        seen.append((method, url))
        item = {"path": path, "sha": expected}
        if malformed == "path":
            item["path"] = "wrong/path.json"
        elif malformed == "sha":
            item["sha"] = "0" * 40
        elif malformed == "content":
            item = None
        return status, {"content": item}

    monkeypatch.setattr(subject, "github_api", api)
    return raw, seen


@pytest.mark.parametrize("status,malformed", [
    (403, None), (200, None), (201, "path"), (201, "sha"),
    (201, "content"),
])
def test_publisher_requires_authenticated_create_only_response(
    monkeypatch, status, malformed,
):
    _raw, seen = _publisher_api(monkeypatch, status=status, malformed=malformed)
    with pytest.raises(subject.SignedReceiptRefused):
        subject.publish_receipt(
            receipt(), repository=REPO, token="private-token",
            signing_key_hex=SECRET,
        )
    assert len(seen) == 1


def test_publisher_accepts_exact_signed_envelope_size_limit(monkeypatch):
    raw, seen = _publisher_api(monkeypatch)
    monkeypatch.setattr(subject, "_MAX_SIGNED_BYTES", len(raw))
    subject.publish_receipt(
        receipt(), repository=REPO, token="private-token",
        signing_key_hex=SECRET,
    )
    assert len(seen) == 1


def _reader_response(monkeypatch, *, status=200, change=None):
    original = receipt()
    raw = subject._canonical(subject.signed_envelope(original, SECRET))
    path = subject.receipt_path(THREAD, REQUEST)
    blob = hashlib.sha1(
        b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
    ).hexdigest()
    data = {
        "type": "file", "path": path, "encoding": "base64",
        "size": len(raw), "sha": blob,
        "content": base64.b64encode(raw).decode("ascii"),
    }
    if change == "type":
        data["type"] = "dir"
    elif change == "path":
        data["path"] = "untrusted/path.json"
    elif change == "encoding":
        data["encoding"] = "hex"
    elif change == "content-type":
        data["content"] = []
    elif change == "size-type":
        data["size"] = str(len(raw))
    elif change == "size-mismatch":
        data["size"] = len(raw) - 1
    elif change == "size-zero":
        data["size"] = 0
    elif change == "sha":
        data["sha"] = "0" * 40
    elif change == "base64-junk":
        data["content"] = data["content"][:8] + "!" + data["content"][8:]
    elif change == "newline":
        data["content"] = data["content"][:60] + "\n" + data["content"][60:]
    monkeypatch.setattr(
        subject, "_checked_private_repo",
        lambda repository, token: {"id": 123456, "default_branch": "main"},
    )
    calls = []

    def api(method, url, token, payload=None):
        assert (method, url, token, payload) == (
            "GET", f"/repos/{REPO}/contents/{path}", "read-token", None,
        )
        calls.append(url)
        return status, data

    monkeypatch.setattr(subject, "github_api", api)
    return raw, calls


@pytest.mark.parametrize("status,change", [
    (403, None), (201, None),
    (200, "type"), (200, "path"), (200, "encoding"),
    (200, "content-type"), (200, "size-type"),
    (200, "size-mismatch"), (200, "size-zero"),
    (200, "sha"), (200, "base64-junk"),
])
def test_download_transport_rejects_untrusted_response_fields(
    monkeypatch, status, change,
):
    _raw, calls = _reader_response(monkeypatch, status=status, change=change)
    with pytest.raises(subject.SignedReceiptRefused):
        subject.download_receipt(
            repository=REPO, token="read-token", key_hex=PUBLIC,
            thread=THREAD, request_id=REQUEST,
        )
    assert len(calls) == 1


@pytest.mark.parametrize("change", [None, "newline"])
def test_download_succeeds_for_authenticated_blob_and_allowed_base64_wrap(
    monkeypatch, change,
):
    raw, calls = _reader_response(monkeypatch, change=change)
    monkeypatch.setattr(subject, "_MAX_SIGNED_BYTES", len(raw))
    assert subject.download_receipt(
        repository=REPO, token="read-token", key_hex=PUBLIC,
        thread=THREAD, request_id=REQUEST,
    ) == receipt()
    assert len(calls) == 1


def test_install_rejects_non_path_destination_before_directory_open(monkeypatch, tmp_path):
    monkeypatch.setattr(
        subject, "_open_pinned_dir",
        lambda *args: pytest.fail("invalid destination reached directory access"),
    )
    with pytest.raises(subject.SignedReceiptRefused):
        subject.install_receipt(
            receipt(), destination=str(tmp_path / "receipt.json"),
            repository=REPO, thread=THREAD, request_id=REQUEST,
        )
    assert not (tmp_path / "receipt.json").exists()


def test_install_flags_and_creation_mode_preserve_host_file_security(
    monkeypatch, tmp_path,
):
    import os
    target = tmp_path / "secure-receipt.json"
    # A readable/traversable but non-writable-for-others parent is allowed.
    tmp_path.chmod(0o755)
    opened = []
    original_open = os.open

    def audited_open(filename, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None and (flags & os.O_WRONLY or str(filename) == target.name):
            if flags & os.O_WRONLY:
                assert str(filename) != target.name
                assert str(filename).startswith(".receipt-")
                assert len(str(filename)) == len(".receipt-") + 32
            opened.append((flags, mode))
        return original_open(filename, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(subject.os, "open", audited_open)
    subject.install_receipt(
        receipt(), destination=target, repository=REPO,
        thread=THREAD, request_id=REQUEST,
    )
    # The installer must create the file once, then the canonical pin reader
    # independently opens it read-only to verify the persisted receipt.
    writes = [(flags, mode) for flags, mode in opened if flags & os.O_WRONLY]
    reads = [(flags, mode) for flags, mode in opened if not flags & os.O_WRONLY]
    assert len(writes) == 1
    assert len(reads) == 1
    flags, mode = writes[0]
    assert mode == 0o600
    assert flags & os.O_WRONLY
    assert flags & os.O_CREAT
    assert flags & os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        assert flags & os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        assert flags & os.O_CLOEXEC
    assert target.stat().st_mode & 0o777 == 0o600


def test_install_accepts_exact_receipt_size_limit(monkeypatch, tmp_path):
    raw = subject._canonical(receipt())
    monkeypatch.setattr(subject, "_MAX_RECEIPT_BYTES", len(raw))
    destination = tmp_path / "exact-maximum-receipt.json"
    subject.install_receipt(
        receipt(), destination=destination, repository=REPO,
        thread=THREAD, request_id=REQUEST,
    )
    assert destination.read_bytes() == raw


@pytest.mark.parametrize("untrusted_uid", [-1, 1])
def test_install_refuses_untrusted_parent_owner_without_creating_file(
    monkeypatch, tmp_path, untrusted_uid,
):
    import os
    from types import SimpleNamespace

    original_open = os.open
    original_fstat = os.fstat
    pinned = set()
    destination = tmp_path / "untrusted-owner.json"

    def open_parent(path):
        fd = original_open(path, os.O_RDONLY)
        pinned.add(fd)
        return fd

    def fstat(fd):
        info = original_fstat(fd)
        if fd in pinned:
            return SimpleNamespace(st_uid=untrusted_uid, st_mode=info.st_mode)
        return info

    monkeypatch.setattr(subject, "_open_pinned_dir", open_parent)
    # UID 1 is not root and must never be accepted as a trusted owner.\n    monkeypatch.setattr(subject.os, "geteuid", lambda: 10001)
    monkeypatch.setattr(subject.os, "fstat", fstat)
    with pytest.raises(subject.SignedReceiptRefused):
        subject.install_receipt(
            receipt(), destination=destination, repository=REPO,
            thread=THREAD, request_id=REQUEST,
        )
    assert not destination.exists()


def _install(target):
    subject.install_receipt(receipt(), destination=target, repository=REPO,
                            thread=THREAD, request_id=REQUEST)


@pytest.mark.parametrize("failure", ["fdopen", "fsync", "link", "directory", "readback"])
def test_failed_install_is_clean_and_retryable(tmp_path, monkeypatch, failure):
    import os
    import stat

    target = tmp_path / "receipt.json"
    sync = os.fsync
    unlink = os.unlink
    hits = []
    removed = []

    def track_cleanup(path, *, dir_fd):
        removed.append(path)
        unlink(path, dir_fd=dir_fd)

    def fail(*args, **kwargs):
        hits.append(failure)
        raise OSError("injected")

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            fail()
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", track_cleanup)
        if failure == "directory":
            patch.setattr(os, "fsync", fail_directory)
        elif failure == "readback":
            patch.setattr(subject, "private_attestation_from_file",
                          lambda *a, **kw: hits.append(failure))
        else:
            patch.setattr(os, failure, fail)
        with pytest.raises(subject.SignedReceiptRefused, match="^signed-receipt-unavailable$"):
            _install(target)
    assert hits == [failure]
    # Once staging is unlinked, rollback may only remove the published name.
    assert removed[0].startswith(".receipt-")
    assert removed[1:] == ([target.name] if failure in {"directory", "readback"} else [])
    assert list(tmp_path.iterdir()) == []
    _install(target)
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == subject._canonical(receipt())


def test_oversized_install_never_opens_parent(tmp_path, monkeypatch):
    target = tmp_path / "receipt.json"
    with monkeypatch.context() as patch:
        patch.setattr(subject, "_MAX_RECEIPT_BYTES", len(subject._canonical(receipt())) - 1)
        patch.setattr(subject, "_open_pinned_dir", lambda *a: pytest.fail("parent opened"))
        with pytest.raises(subject.SignedReceiptRefused):
            _install(target)
    assert list(tmp_path.iterdir()) == []
    _install(target)


@pytest.mark.parametrize("symlink", [False, True])
def test_existing_install_is_untouched(tmp_path, symlink):
    target = tmp_path / "receipt.json"
    existing = tmp_path / "existing" if symlink else target
    existing.write_bytes(b"original")
    if symlink:
        target.symlink_to(existing)
    before = set(tmp_path.iterdir())
    with pytest.raises(subject.SignedReceiptRefused):
        _install(target)
    assert set(tmp_path.iterdir()) == before
    assert target.is_symlink() is symlink
    assert target.read_bytes() == b"original"


def test_install_syncs_completed_temp_before_create_only_link(tmp_path, monkeypatch):
    import os
    import stat

    target = tmp_path / "receipt.json"
    sync, link = os.fsync, os.link
    events = []

    def observe_sync(fd):
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            assert not target.exists()
            assert os.fstat(fd).st_size == len(subject._canonical(receipt()))
            events.append("file")
        else:
            assert list(tmp_path.iterdir()) == [target]
            events.append("directory")
        sync(fd)

    def observe_link(src, dst, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert not target.exists()
        assert dst == target.name
        assert follow_symlinks is False
        assert src_dir_fd == dst_dir_fd
        assert os.path.samestat(os.fstat(src_dir_fd), tmp_path.stat())
        assert (tmp_path / src).read_bytes() == subject._canonical(receipt())
        events.append("publish")
        link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
             follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "fsync", observe_sync)
    monkeypatch.setattr(os, "link", observe_link)
    _install(target)
    assert events == ["file", "publish", "directory"]


def test_install_refuses_staging_name_collision(tmp_path, monkeypatch):
    monkeypatch.setattr(subject.secrets, "token_hex", lambda n: "a" * 32)
    target = tmp_path / (".receipt-" + "a" * 32)
    monkeypatch.setattr(subject.os, "fdopen", lambda *a, **kw: pytest.fail("opened target"))
    with pytest.raises(subject.SignedReceiptRefused):
        _install(target)
    assert list(tmp_path.iterdir()) == []


def test_failed_readback_preserves_replacement(tmp_path, monkeypatch):
    import os
    target = tmp_path / "receipt.json"
    observed = []
    original_stat = os.stat

    def replace(*args, **kwargs):
        target.unlink()
        target.write_bytes(b"replacement")

    def check_stat(path, *args, **kwargs):
        if path == target.name:
            assert kwargs["follow_symlinks"] is False
            assert os.path.samestat(os.fstat(kwargs["dir_fd"]), tmp_path.stat())
            observed.append(path)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(subject, "private_attestation_from_file", replace)
    monkeypatch.setattr(os, "stat", check_stat)
    with pytest.raises(subject.SignedReceiptRefused):
        _install(target)
    assert observed == [target.name]
    assert target.read_bytes() == b"replacement"


def test_transient_staging_unlink_failure_rolls_back(tmp_path, monkeypatch):
    import os

    target = tmp_path / "receipt.json"
    unlink = os.unlink
    calls = []

    def fail_once(path, *, dir_fd):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("transient")
        unlink(path, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", fail_once)
        with pytest.raises(subject.SignedReceiptRefused):
            _install(target)
    assert calls == [calls[0], target.name, calls[0]]
    assert list(tmp_path.iterdir()) == []
    _install(target)


def test_verified_installed_receipt_must_match_signed_private_source(monkeypatch, tmp_path):
    target = tmp_path / "pin.json"
    record = receipt()
    expected = subject._validated_receipt(record, repository=REPO,
                                         thread=THREAD, request_id=REQUEST)
    monkeypatch.setattr(subject, "download_receipt", lambda **kwargs: record)
    monkeypatch.setattr(subject, "private_attestation_from_file",
                        lambda *args, **kwargs: expected)
    subject.verify_installed_receipt(
        destination=target, repository=REPO, token="private-token",
        key_hex=PUBLIC, thread=THREAD, request_id=REQUEST,
    )


@pytest.mark.parametrize("local_pin", [None, "different-pinned-identity"])
def test_verified_installed_receipt_blocks_absent_or_changed_local_pin(
    monkeypatch, tmp_path, local_pin,
):
    monkeypatch.setattr(subject, "download_receipt", lambda **kwargs: receipt())
    monkeypatch.setattr(subject, "private_attestation_from_file",
                        lambda *args, **kwargs: local_pin)
    with pytest.raises(subject.SignedReceiptRefused, match="signed-receipt-unavailable"):
        subject.verify_installed_receipt(
            destination=tmp_path / "pin.json", repository=REPO,
            token="private-token", key_hex=PUBLIC,
            thread=THREAD, request_id=REQUEST,
        )


def test_cli_verified_installed_receipt_is_read_only(monkeypatch, tmp_path, capsys):
    target = tmp_path / "pin.json"
    called = []
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", REPO)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "read-token")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY", PUBLIC)
    monkeypatch.setattr(
        subject, "install_receipt",
        lambda *args, **kwargs: pytest.fail("verification must not install"),
    )
    monkeypatch.setattr(
        subject, "verify_installed_receipt",
        lambda **kwargs: called.append(kwargs),
    )
    assert subject.main([
        "verify-installed", "--thread", str(THREAD),
        "--request-id", str(REQUEST), "--destination", str(target),
    ]) == 0
    assert called == [{
        "destination": target, "repository": REPO, "token": "read-token",
        "key_hex": PUBLIC, "thread": THREAD, "request_id": REQUEST,
    }]
    assert json.loads(capsys.readouterr().out) == {
        "status": "installed-receipt-source-matches",
    }



def test_verify_installed_receipt_preserves_every_download_and_local_pin_binding(
    monkeypatch, tmp_path,
):
    """A missing or changed identity argument breaks signed-source reconciliation.

    The real download/file-reader are tested independently; these transport
    seams must pass the exact caller-selected repository, credential,
    verification key, thread, request and absolute destination unchanged.
    """
    destination = tmp_path / "signed-receipt.json"
    record = receipt()
    expected_pin = subject._validated_receipt(
        record, repository=REPO, thread=THREAD, request_id=REQUEST,
    )
    calls = []

    def download(*, repository, token, key_hex, thread, request_id):
        assert (repository, token, key_hex, thread, request_id) == (
            REPO, "reader-token", PUBLIC, THREAD, REQUEST,
        )
        calls.append("authenticated-private-download")
        return record

    def local(path, *, repository, thread, request_id):
        assert (path, repository, thread, request_id) == (
            str(destination), REPO, THREAD, REQUEST,
        )
        calls.append("protected-local-pin")
        return expected_pin

    monkeypatch.setattr(subject, "download_receipt", download)
    monkeypatch.setattr(subject, "private_attestation_from_file", local)
    subject.verify_installed_receipt(
        destination=destination, repository=REPO,
        token="reader-token", key_hex=PUBLIC,
        thread=THREAD, request_id=REQUEST,
    )
    assert calls == ["authenticated-private-download", "protected-local-pin"]
