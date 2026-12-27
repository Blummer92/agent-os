"""Private signed transport for the CKR6 publisher's existing text-free receipt.

The publish half runs on the trusted main-branch Actions producer. The install
half runs on an owner-controlled reader host with a separately installed Ed25519
public key. No private lesson text is included in the receipt, signature, logs
or local installer output. A private-repo writer alone cannot authenticate it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)

from .ckr6_private_github_handoff import (
    _BRANCH, _OWNER_ID, _PRIVATE_REPO,
    _attestation_from_receipt, _canonical, _open_pinned_dir,
    private_attestation_from_file, read_bounded_regular_file,
    github_api, strict_json_loads, valid_credential,
    SOURCE_REPOSITORY,
)

SCHEMA = "agent-os-ckr6-signed-receipt/v1"
_DOMAIN = b"Agent OS CKR6 publisher receipt v1\n"
_MAX_RECEIPT_BYTES = 4096
_MAX_SIGNED_BYTES = 8192
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX128 = re.compile(r"[0-9a-f]{128}\Z")


class SignedReceiptRefused(ValueError):
    """Opaque failure: never include remote responses, private content or keys."""


def _refuse():
    raise SignedReceiptRefused("signed-receipt-unavailable")


def receipt_path(thread: int, request_id: int) -> str:
    if (type(thread) is not int or thread < 1
            or type(request_id) is not int or request_id < 1):
        _refuse()
    return f"ckr6/v1/receipts/issues/{thread}/requests/{request_id}.json"


def _private_signer(secret_hex: str) -> Ed25519PrivateKey:
    if type(secret_hex) is not str or _HEX64.fullmatch(secret_hex) is None:
        _refuse()
    try:
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(secret_hex))
    except (ValueError, TypeError):
        _refuse()


def _public_verifier(key_hex: str) -> Ed25519PublicKey:
    if type(key_hex) is not str or _HEX64.fullmatch(key_hex) is None:
        _refuse()
    try:
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex))
    except (ValueError, TypeError):
        _refuse()


def _validated_receipt(receipt: object, *, repository: str, thread: int,
                       request_id: int):
    # The canonical attestation decoder already checks exact fields, schema,
    # identity and types. Do not duplicate a second independent validator.
    pin = _attestation_from_receipt(receipt, repository=repository,
                                    thread=thread, request_id=request_id)
    if pin is None:
        _refuse()
    return pin


def signed_envelope(receipt: dict, signing_key_hex: str) -> dict:
    repository = receipt.get("repository") if type(receipt) is dict else None
    thread = receipt.get("issue_number") if type(receipt) is dict else None
    request_id = receipt.get("request_comment_id") if type(receipt) is dict else None
    _validated_receipt(receipt, repository=repository, thread=thread,
                       request_id=request_id)
    key = _private_signer(signing_key_hex)
    return {"schema": SCHEMA, "receipt": receipt,
            "signature": key.sign(_DOMAIN + _canonical(receipt)).hex()}


def verify_envelope(envelope: object, *, key_hex: str, repository: str,
                    thread: int, request_id: int) -> dict:
    if (type(envelope) is not dict
            or set(envelope) != {"schema", "receipt", "signature"}
            or envelope["schema"] != SCHEMA
            or type(envelope["signature"]) is not str
            or _HEX128.fullmatch(envelope["signature"]) is None):
        _refuse()
    receipt = envelope["receipt"]
    _validated_receipt(receipt, repository=repository, thread=thread,
                       request_id=request_id)
    verifier = _public_verifier(key_hex)
    try:
        verifier.verify(bytes.fromhex(envelope["signature"]),
                        _DOMAIN + _canonical(receipt))
    except (InvalidSignature, ValueError, TypeError):
        _refuse()
    return receipt


def _checked_private_repo(repository: str, token: str, *, api=None):
    if (type(repository) is not str or _PRIVATE_REPO.fullmatch(repository) is None
            or repository == SOURCE_REPOSITORY or not valid_credential(token)):
        _refuse()
    request = github_api if api is None else api
    status, repo = request("GET", f"/repos/{repository}", token)
    if not isinstance(repo, dict):
        _refuse()
    owner = repo.get("owner")
    if (status != 200 or repo.get("private") is not True
            or repo.get("archived") is not False
            or repo.get("full_name") != repository
            or type(repo.get("id")) is not int or repo["id"] < 1
            or not isinstance(owner, dict)
            or owner.get("login") != "Blummer92"
            or owner.get("id") != _OWNER_ID
            or type(repo.get("default_branch")) is not str
            or _BRANCH.fullmatch(repo["default_branch"]) is None):
        _refuse()
    return repo


def publish_receipt(receipt: dict, *, repository: str, token: str,
                    signing_key_hex: str) -> None:
    """Create-only detached signed receipt in the approved PRIVATE inbox."""
    envelope = signed_envelope(receipt, signing_key_hex)
    pin = _validated_receipt(receipt, repository=repository,
                             thread=receipt["issue_number"],
                             request_id=receipt["request_comment_id"])
    repo = _checked_private_repo(repository, token)
    if repo["id"] != pin.repository_id:
        _refuse()
    raw = _canonical(envelope)
    if len(raw) > _MAX_SIGNED_BYTES:
        _refuse()
    path = receipt_path(receipt["issue_number"], receipt["request_comment_id"])
    status, response = github_api(
        "PUT", f"/repos/{repository}/contents/{path}", token,
        {"message": "Store signed CKR6 record receipt for authenticated reader",
         "branch": repo["default_branch"],
         "content": base64.b64encode(raw).decode()},
    )
    file = response.get("content")
    expected = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\x00" + raw).hexdigest()
    if (status != 201 or not isinstance(file, dict)
            or file.get("path") != path or file.get("sha") != expected):
        _refuse()


def download_receipt(*, repository: str, token: str, key_hex: str,
                     thread: int, request_id: int) -> dict:
    """Fetch untrusted private content and authenticate against OWNER's key."""
    _public_verifier(key_hex)
    repo = _checked_private_repo(repository, token)
    path = receipt_path(thread, request_id)
    status, response = github_api("GET", f"/repos/{repository}/contents/{path}", token)
    if (status != 200 or response.get("type") != "file"
            or response.get("path") != path
            or response.get("encoding") != "base64"
            or type(response.get("content")) is not str
            or type(response.get("size")) is not int
            or response["size"] > _MAX_SIGNED_BYTES):
        _refuse()
    # A size of zero or a negative metadata value cannot match the decoded
    # signed envelope. The exact byte-count and strict envelope checks below
    # refuse those cases; only an oversized claim needs early rejection.
    encoded = response["content"].replace("\n", "")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        _refuse()
    if len(raw) != response["size"] or len(raw) > _MAX_SIGNED_BYTES:
        _refuse()
    expected = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\x00" + raw).hexdigest()
    if response.get("sha") != expected:
        _refuse()
    try:
        envelope = strict_json_loads(raw, max_bytes=_MAX_SIGNED_BYTES)
    except ValueError:
        _refuse()
    receipt = verify_envelope(envelope, key_hex=key_hex,
                              repository=repository, thread=thread,
                              request_id=request_id)
    if receipt["repository_id"] != repo["id"]:
        _refuse()
    return receipt


def install_receipt(receipt: dict, *, destination: Path,
                    repository: str, thread: int, request_id: int) -> None:
    """Owner-controlled secure install; never overwrite or follow symlinks."""
    _validated_receipt(receipt, repository=repository, thread=thread,
                       request_id=request_id)
    if type(destination) is not type(Path()) or not destination.is_absolute():
        _refuse()
    data = _canonical(receipt)
    if len(data) > _MAX_RECEIPT_BYTES:
        _refuse()
    try:
        fd = _open_pinned_dir(destination.parent)
    except ValueError:
        _refuse()
    try:
        parent = os.fstat(fd)
        if (parent.st_uid not in (0, os.geteuid())
                or stat.S_IMODE(parent.st_mode) & 0o022):
            _refuse()
        # Unlike the publisher reservation, an interrupted reader install is
        # retryable. Keep the canonical bytes and discard failed staging files.
        temp = ".receipt-" + secrets.token_hex(16)
        if temp == destination.name:
            _refuse()
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | os.O_NOFOLLOW | os.O_CLOEXEC)
        dest_fd = os.open(temp, flags, 0o600, dir_fd=fd)
        try:
            try:
                os.fchmod(dest_fd, 0o600)
                with os.fdopen(dest_fd, "wb", closefd=False) as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(dest_fd)
                os.link(temp, destination.name, src_dir_fd=fd, dst_dir_fd=fd,
                        follow_symlinks=False)
            except BaseException:
                os.unlink(temp, dir_fd=fd)
                raise
            try:
                os.unlink(temp, dir_fd=fd)
                temp = None
                os.fsync(fd)
                if private_attestation_from_file(
                    str(destination), repository=repository,
                    thread=thread, request_id=request_id,
                ) is None:
                    _refuse()
            except (OSError, SignedReceiptRefused):
                # Never remove a competing install or a replaced destination.
                current = os.stat(destination.name, dir_fd=fd, follow_symlinks=False)
                if os.path.samestat(current, os.fstat(dest_fd)):
                    os.unlink(destination.name, dir_fd=fd)
                if temp is not None:
                    os.unlink(temp, dir_fd=fd)
                raise
        finally:
            os.close(dest_fd)
    except OSError:
        _refuse()
    finally:
        os.close(fd)


def verify_installed_receipt(*, destination: Path, repository: str, token: str,
                             key_hex: str, thread: int, request_id: int) -> None:
    """Reconcile the locally pinned receipt with the still-signed private source.

    A successfully installed file is not by itself ongoing proof that the
    owner-pinned signed source has the same identity. This check performs no
    mutation. The actual MCP reader must independently reopen its protected
    pin when the worker receives guidance; this preflight is not a delivery
    or application receipt.
    """
    expected = download_receipt(
        repository=repository, token=token, key_hex=key_hex,
        thread=thread, request_id=request_id,
    )
    expected_pin = _validated_receipt(
        expected, repository=repository, thread=thread, request_id=request_id,
    )
    local_pin = private_attestation_from_file(
        str(destination), repository=repository, thread=thread, request_id=request_id,
    )
    if local_pin is None or local_pin != expected_pin:
        _refuse()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check-signer")
    publish = sub.add_parser("publish")
    publish.add_argument("--receipt-file", required=True)
    install = sub.add_parser("install")
    verify = sub.add_parser("verify-installed")
    for command in (install, verify):
        command.add_argument("--thread", type=int, required=True)
        command.add_argument("--request-id", type=int, required=True)
        command.add_argument("--destination", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "check-signer":
            _private_signer(os.environ.get("AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY"))
            print(json.dumps({"status": "signer-configured"}))
            return 0
        if args.action == "publish":
            if os.environ.get("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED") != "enabled":
                _refuse()
            raw = read_bounded_regular_file(args.receipt_file, max_bytes=_MAX_RECEIPT_BYTES)
            receipt = strict_json_loads(raw, max_bytes=_MAX_RECEIPT_BYTES)
            publish_receipt(
                receipt, repository=os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY"),
                token=os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN"),
                signing_key_hex=os.environ.get("AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY"),
            )
            print(json.dumps({"status": "signed-receipt-published-private"}))
            return 0
        if args.action == "verify-installed":
            verify_installed_receipt(
                destination=Path(args.destination),
                repository=os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY"),
                token=os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN"),
                key_hex=os.environ.get("AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY"),
                thread=args.thread, request_id=args.request_id,
            )
            print(json.dumps({"status": "installed-receipt-source-matches"}))
            return 0
        receipt = download_receipt(
            repository=os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY"),
            token=os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN"),
            key_hex=os.environ.get("AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY"),
            thread=args.thread, request_id=args.request_id,
        )
        install_receipt(receipt, destination=Path(args.destination),
                        repository=receipt["repository"],
                        thread=args.thread, request_id=args.request_id)
        print(json.dumps({"status": "owner-verified-receipt-installed",
                          "attestation_file": args.destination,
                          "thread": args.thread, "request_id": args.request_id}))
        return 0
    except Exception:
        print(json.dumps({"status": "blocked", "reason": "signed-receipt-unavailable"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
