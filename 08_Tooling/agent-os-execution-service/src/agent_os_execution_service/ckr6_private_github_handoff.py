"""Private GitHub delivery for already-selected CKR6 guidance.

A default-off protected GitHub Actions step reuses the canonical Notion row
reader and digest-checked guidance resolver, then creates an immutable record
in an owner-configured PRIVATE repository. Nothing is written to a public
comment or uploaded to a public Actions artifact. This does not install a
native ChatGPT hook or prove that a model applied the guidance.
"""
from __future__ import annotations

import argparse
import base64
import errno
import hashlib
import json
import math
import os
import re
import secrets
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from .ckr6_github_bridge import envelope_from_event
from .ckr_guidance_delivery import resolve_guidance, selection_from_verified_result
from .lesson_reader_composition import bind_selected_lesson_row_reader, resolve_lesson_read_route

SOURCE_REPOSITORY = "Blummer92/agent-os"
SCHEMA = "agent-os-ckr6-private-guidance/v1"
RECEIPT_SCHEMA = "agent-os-ckr6-private-record-receipt/v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RECEIPT_FIELDS = frozenset({
    "schema", "repository", "repository_id", "owner_id", "path",
    "commit_sha", "blob_sha", "record_sha256", "issue_number",
    "request_comment_id", "operation", "attempt_id",
})
_PRIVATE_REPO = re.compile(r"^Blummer92/[A-Za-z0-9_.-]{1,100}$")
_BRANCH = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_MAX_LESSONS = 20
_MAX_BODY_BYTES = 48 * 1024
_TIMEOUT_SECONDS = 20


class PrivateHandoffRefused(ValueError):
    """Finite refusal; never includes private lesson text or credentials."""


_SAFE_HANDOFF_REASONS = frozenset({
    "handoff-identity-invalid", "handoff-request-result-mismatch",
    "handoff-attempt-mismatch", "handoff-selection-bounds",
    "handoff-selection-mismatch", "handoff-record-oversize",
    "handoff-guidance-unverifiable", "handoff-api-request-invalid",
    "handoff-credential-invalid", "handoff-api-response-oversize",
    "handoff-api-response-invalid", "handoff-github-http-error",
    "handoff-github-unavailable", "handoff-destination-unconfigured",
    "handoff-record-invalid", "handoff-destination-not-verified-private",
    "handoff-private-create-unverified", "handoff-not-enabled",
    "handoff-input-invalid", "handoff-notion-reader-unavailable",
    "handoff-receipt-unavailable", "handoff-receipt-persist-failed",
})

_MAX_CREDENTIAL_CHARS = 512
_MAX_JSON_DEPTH = 64
_OWNER_ID = 32861845
_RECORD_FIELDS = frozenset({
    "schema", "source_repository", "issue_number", "request_comment_id",
    "request_sha256", "result_sha256", "operation", "lessons",
})


def valid_credential(value: object) -> bool:
    """One finite credential shape: bounded visible ASCII, never echoed.

    Rejects every ASCII control (including HTAB), space padding, DEL,
    non-ASCII, wrong types and oversized values at every boundary that
    accepts a token, so a malformed credential cannot reach a header.
    """
    return (type(value) is str and 1 <= len(value) <= _MAX_CREDENTIAL_CHARS
            and all(33 <= ord(char) <= 126 for char in value))


def strict_json_loads(raw: object, *, max_bytes: int) -> object:
    """Parse bounded strict JSON or raise ValueError with a finite code.

    Duplicate keys, NaN/Infinity, oversized integers/floats, nesting past
    64 levels, lone surrogates and oversized/non-UTF-8 input are refused
    before any caller can act on an ambiguous value.
    """
    if type(raw) is str:
        try:
            raw = raw.encode()
        except UnicodeError:
            raise ValueError("strict-json-invalid") from None
    if type(raw) is not bytes or len(raw) > max_bytes:
        raise ValueError("strict-json-invalid")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def integer(text):
        if len(text) > 64:
            raise ValueError
        return int(text)

    def floating(text):
        if len(text) > 64:
            raise ValueError
        value = float(text)
        if not math.isfinite(value):
            raise ValueError
        return value

    def constant(_text):
        raise ValueError

    try:
        value = json.loads(raw.decode(), object_pairs_hook=pairs,
                           parse_int=integer, parse_float=floating,
                           parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("strict-json-invalid") from None
    # Examine the parsed structure instead of manually scanning JSON syntax.
    # This counts actual containers, not bracket characters in string values.
    stack = [(value, 0)]
    while stack:
        item, level = stack.pop()
        if type(item) is str:
            try:
                item.encode()
            except UnicodeError:
                raise ValueError("strict-json-invalid") from None
        elif type(item) in (dict, list):
            if level >= _MAX_JSON_DEPTH:
                raise ValueError("strict-json-invalid")
            if type(item) is dict:
                for key in item:
                    try:
                        key.encode()
                    except UnicodeError:
                        raise ValueError("strict-json-invalid") from None
                stack.extend((child, level + 1) for child in item.values())
            else:
                stack.extend((child, level + 1) for child in item)
    return value


def _open_pinned_dir(directory: Path, *, create_missing: bool = False) -> int:
    """Open a directory by walking components with dir_fd + O_NOFOLLOW.

    Every ancestor inode is pinned as it is opened, so swapping a parent
    for a symlink after any earlier check cannot redirect the open (F10).
    With ``create_missing``, missing components are created mode 0700
    (fchmod defeats umask) -- but never through a symlinked ancestor,
    because the walk refuses the symlink before creating beyond it.
    Raises ValueError with a finite ``bounded-file-*`` code.
    """
    # Platforms without O_NOFOLLOW/O_DIRECTORY degrade to the legacy
    # lstat-per-component check below (TOCTOU residual documented in
    # F10); Linux protected hosts always take the pinned no-follow walk.
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow
             | getattr(os, "O_CLOEXEC", 0))
    try:
        if directory.is_absolute():
            fd = os.open("/", flags)
            parts = directory.parts[1:]
        else:
            fd = os.open(".", flags)
            parts = directory.parts
    except OSError:
        raise ValueError("bounded-file-unavailable") from None
    try:
        for part in parts:
            if not nofollow:
                try:
                    mode = os.stat(part, dir_fd=fd,
                                   follow_symlinks=False).st_mode
                except FileNotFoundError:
                    mode = None
                except OSError:
                    raise ValueError("bounded-file-unavailable") from None
                if mode is not None and stat.S_ISLNK(mode):
                    raise ValueError("bounded-file-symlink")
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create_missing:
                    raise ValueError("bounded-file-unavailable") from None
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    # Raced creation: re-validate by opening, but never
                    # re-mode a directory we did not create.
                    try:
                        child = os.open(part, flags, dir_fd=fd)
                    except OSError:
                        raise ValueError(
                            "bounded-file-unavailable") from None
                except OSError:
                    raise ValueError("bounded-file-unavailable") from None
                else:
                    try:
                        try:
                            child = os.open(part, flags, dir_fd=fd)
                        except PermissionError:
                            # A restrictive umask (e.g. 0777) can create
                            # the directory mode 0000, which a non-root
                            # service cannot open to fchmod. Only the
                            # directory just created, still lstat-verified
                            # as our own real directory under the pinned
                            # parent, is chmodded by name and retried;
                            # anything else fails closed.
                            info = os.stat(part, dir_fd=fd,
                                           follow_symlinks=False)
                            if (not stat.S_ISDIR(info.st_mode)
                                    or info.st_uid != os.geteuid()):
                                raise ValueError(
                                    "bounded-file-unavailable") from None
                            os.chmod(part, 0o700, dir_fd=fd)
                            child = os.open(part, flags, dir_fd=fd)
                        os.fchmod(child, 0o700)
                        if os.fstat(child).st_uid != os.geteuid():
                            os.close(child)
                            raise ValueError("bounded-file-unavailable")
                    except ValueError:
                        raise
                    except OSError:
                        raise ValueError(
                            "bounded-file-unavailable") from None
            except OSError as exc:
                # A symlinked directory component reports ENOTDIR (not
                # ELOOP) with O_DIRECTORY|O_NOFOLLOW on Linux; classify
                # by lstat so callers keep the precise symlink reason.
                try:
                    is_link = stat.S_ISLNK(os.stat(
                        part, dir_fd=fd, follow_symlinks=False).st_mode)
                except OSError:
                    is_link = exc.errno == errno.ELOOP
                if is_link:
                    raise ValueError("bounded-file-symlink") from None
                raise ValueError("bounded-file-unavailable") from None
            except ValueError:  # embedded NUL in a component
                raise ValueError("bounded-file-unavailable") from None
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_bounded_regular_file(path: object, *, max_bytes: int) -> bytes:
    """Read one bounded regular file without following any symlink.

    The parent directory is opened component-by-component with
    ``dir_fd``/``O_NOFOLLOW`` (pinning every ancestor inode), the final
    component is opened relative to that pinned parent, and the opened
    descriptor is fstat-checked (regular, single-link, size-bounded)
    before reading at most ``max_bytes + 1`` bytes. Raises ValueError
    with a finite ``bounded-file-*`` code; callers map it to their own
    safe reason vocabulary.
    """
    if type(path) is str:
        if not path:
            raise ValueError("bounded-file-unavailable")
        file = Path(path)
    elif isinstance(path, Path):
        file = path
    else:
        raise ValueError("bounded-file-unavailable")
    if not file.name:
        raise ValueError("bounded-file-not-regular")
    parent_fd = _open_pinned_dir(file.parent)
    try:
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            fd = os.open(file.name, flags, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:  # final component is a symlink
                raise ValueError("bounded-file-symlink") from None
            raise ValueError("bounded-file-unavailable") from None
        except ValueError:
            raise ValueError("bounded-file-unavailable") from None
    finally:
        os.close(parent_fd)
    try:
        stream = os.fdopen(fd, "rb")
    except OSError:
        # fdopen did not take ownership of the descriptor; close it here
        # so this failure path cannot leak the fd.
        os.close(fd)
        raise ValueError("bounded-file-unavailable") from None
    try:
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("bounded-file-not-regular")
            if info.st_size > max_bytes:
                raise ValueError("bounded-file-size-invalid")
            raw = stream.read(max_bytes + 1)
    except OSError:
        raise ValueError("bounded-file-unavailable") from None
    if not 0 < len(raw) <= max_bytes:
        raise ValueError("bounded-file-size-invalid")
    return raw


@dataclass(frozen=True, slots=True)
class PrivateRecordAttestation:
    """Owner-installed provenance pin for one private guidance record.

    This is trusted-host configuration, never caller/PR/comment data: it
    binds the private repository identity (canonical name plus numeric
    repository/owner IDs), the exact record path, and the immutable
    commit/blob the producer created. Without it the private read fails
    closed; a caller-supplied blob SHA alone grants nothing.
    """

    repository: str
    repository_id: int
    owner_id: int
    path: str
    commit_sha: str
    blob_sha: str = field(repr=False)
    # SHA-256 of the canonical record bytes, when the pin came from a
    # persisted producer receipt (F4). Env-only pins leave it None; the
    # blob SHA check still binds the exact bytes either way.
    record_sha256: str | None = field(default=None, repr=False)


def attestation_matches(attestation: object, *, repository: object,
                        thread: object, request_id: object) -> bool:
    """True only for a well-formed pin naming this exact record."""
    if type(attestation) is not PrivateRecordAttestation:
        return False
    try:
        expected_path = private_path(thread, request_id)  # type: ignore[arg-type]
    except PrivateHandoffRefused:
        return False
    return (
        attestation.repository == repository
        and type(repository) is str
        and _PRIVATE_REPO.fullmatch(repository) is not None
        and repository != SOURCE_REPOSITORY
        and type(attestation.repository_id) is int
        and attestation.repository_id > 0
        and attestation.owner_id == _OWNER_ID
        and attestation.path == expected_path
        and type(attestation.commit_sha) is str
        and _SHA.fullmatch(attestation.commit_sha) is not None
        and type(attestation.blob_sha) is str
        and _SHA.fullmatch(attestation.blob_sha) is not None
        and (attestation.record_sha256 is None
             or (type(attestation.record_sha256) is str
                 and _SHA256.fullmatch(attestation.record_sha256) is not None))
    )


def private_attestation_from_env(env: Mapping[str, str], *,
                                 repository: str, thread: int,
                                 request_id: int) -> PrivateRecordAttestation | None:
    """Build the owner-installed pin from trusted-host environment only.

    Returns None (fail closed at the caller) unless every pin field is
    present and well-formed. Values are configuration, not credentials,
    and are never printed by callers.
    """
    raw_ids = (env.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID"),
               env.get("AGENT_OS_CKR6_PRIVATE_OWNER_ID"))
    if any(type(value) is not str or not value.isdigit()
           or len(value) > 19 or value.startswith("0") for value in raw_ids):
        return None
    try:
        repository_id = int(raw_ids[0])
        owner_id = int(raw_ids[1])
        attestation = PrivateRecordAttestation(
            repository=repository, repository_id=repository_id,
            owner_id=owner_id, path=private_path(thread, request_id),
            commit_sha=env.get("AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA"),
            blob_sha=env.get("AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA"),
        )
    except (TypeError, ValueError, PrivateHandoffRefused):
        return None
    if not attestation_matches(attestation, repository=repository,
                               thread=thread, request_id=request_id):
        return None
    return attestation


def _attestation_from_receipt(value: object, *, repository: str,
                              thread: int,
                              request_id: int) -> PrivateRecordAttestation | None:
    """Validate one persisted producer receipt into a reader pin.

    Exact field set and types; the receipt carries only identity/digest
    metadata (no lesson text, no token, no request body). It is not
    self-authenticating: authority is owner installation of the file
    through a trusted channel, exactly as with the env pin. Producer
    proof, private-repo identity and blob/digest checks at read time
    remain authoritative.
    """
    if type(value) is not dict or set(value) != _RECEIPT_FIELDS:
        return None
    if value.get("schema") != RECEIPT_SCHEMA:
        return None
    if (type(value.get("repository_id")) is not int
            or not 1 <= value["repository_id"] < 10 ** 19
            or value.get("issue_number") != thread
            or type(value.get("issue_number")) is not int
            or value.get("request_comment_id") != request_id
            or type(value.get("request_comment_id")) is not int
            or value.get("operation") not in ("issue-start", "failed-repair")
            or (value["operation"] == "failed-repair"
                and not (type(value.get("attempt_id")) is str
                         and value["attempt_id"].strip()))
            or (value["operation"] == "issue-start"
                and value.get("attempt_id") is not None)
            or type(value.get("record_sha256")) is not str
            or _SHA256.fullmatch(value["record_sha256"]) is None):
        return None
    attestation = PrivateRecordAttestation(
        repository=value.get("repository"),
        repository_id=value["repository_id"],
        owner_id=value.get("owner_id"),
        path=value.get("path"),
        commit_sha=value.get("commit_sha"),
        blob_sha=value.get("blob_sha"),
        record_sha256=value["record_sha256"],
    )
    if not attestation_matches(attestation, repository=repository,
                               thread=thread, request_id=request_id):
        return None
    return attestation


def private_attestation_from_file(path: object, *, repository: str,
                                  thread: int,
                                  request_id: int) -> PrivateRecordAttestation | None:
    """Load the reader pin from an owner-installed receipt file (F4).

    Absolute path only; parent pinned component-wise and required
    root/service-owned and not group/other-writable; file regular,
    single-link, root/service-owned, mode with no group/other bits,
    at most 4096 bytes. Any failure returns None (fail closed).
    """
    if type(path) is not str or not path or not Path(path).is_absolute():
        return None
    file = Path(path)
    if not file.name:
        return None
    try:
        parent_fd = _open_pinned_dir(file.parent)
    except ValueError:
        return None
    try:
        parent = os.fstat(parent_fd)
        if (parent.st_uid not in (0, os.geteuid())
                or stat.S_IMODE(parent.st_mode) & 0o022):
            return None
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            fd = os.open(file.name, flags, dir_fd=parent_fd)
        except (OSError, ValueError):
            return None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid not in (0, os.geteuid())
                    or stat.S_IMODE(info.st_mode) & 0o077
                    or not 1 <= info.st_size <= 4096):
                return None
            chunks = []
            remaining = 4097
            while remaining > 0:
                chunk = os.read(fd, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
    except OSError:
        return None
    finally:
        os.close(parent_fd)
    if not 1 <= len(raw) <= 4096:
        return None
    try:
        value = strict_json_loads(raw, max_bytes=4096)
    except ValueError:
        return None
    return _attestation_from_receipt(value, repository=repository,
                                     thread=thread, request_id=request_id)


def private_attestation_from_host_config(env: Mapping[str, str], *,
                                         repository: str, thread: int,
                                         request_id: int) -> PrivateRecordAttestation | None:
    """Reader pin from host configuration: receipt file and/or env pin.

    If ``AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE`` is set, the pin is
    loaded from that owner-installed receipt file. If env pin fields are
    also set they must agree exactly (core identity) with the file pin;
    disagreement or an invalid file fails closed -- there is no silent
    precedence and no fallback. Without the file variable, the existing
    env pin behavior is unchanged.
    """
    receipt_file = env.get("AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE")
    if receipt_file is None or receipt_file == "":
        return private_attestation_from_env(
            env, repository=repository, thread=thread, request_id=request_id)
    file_pin = private_attestation_from_file(
        receipt_file, repository=repository, thread=thread,
        request_id=request_id)
    if file_pin is None:
        return None
    pin_vars = ("AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID",
                "AGENT_OS_CKR6_PRIVATE_OWNER_ID",
                "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA",
                "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA")
    if any(env.get(name) for name in pin_vars):
        env_pin = private_attestation_from_env(
            env, repository=repository, thread=thread, request_id=request_id)
        if env_pin is None:
            return None
        core = ("repository", "repository_id", "owner_id", "path",
                "commit_sha", "blob_sha")
        if any(getattr(env_pin, name) != getattr(file_pin, name) for name in core):
            return None
    return file_pin


class _ReceiptReservation:
    """Reserve the receipt destination BEFORE publishing (F4).

    Publish is create-only, so a receipt-write failure after publish
    would lose the commit SHA permanently. Reservation preflights the
    parent (pinned, trusted owner/mode), proves the destination absent,
    and claims a 0600 temp file in the same directory. Commit writes the
    receipt, fsyncs, and link()s it into place atomically without ever
    clobbering an installed pin. Abort removes only the temp inode this
    reservation created.
    """

    def __init__(self, path: str):
        self._path = Path(path) if type(path) is str else None
        self._parent_fd: int | None = None
        self._temp_name: str | None = None
        self._temp_fd: int | None = None
        self._temp_identity: tuple[int, int] | None = None

    def __enter__(self) -> "_ReceiptReservation":
        if (self._path is None or not self._path.is_absolute()
                or not self._path.name):
            raise PrivateHandoffRefused("handoff-receipt-unavailable")
        try:
            self._parent_fd = _open_pinned_dir(self._path.parent)
            parent = os.fstat(self._parent_fd)
            if (parent.st_uid not in (0, os.geteuid())
                    or stat.S_IMODE(parent.st_mode) & 0o022):
                raise PrivateHandoffRefused("handoff-receipt-unavailable")
            try:
                os.stat(self._path.name, dir_fd=self._parent_fd,
                        follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise PrivateHandoffRefused("handoff-receipt-unavailable")
            self._temp_name = (self._path.name + ".tmp-"
                               + secrets.token_hex(16))
            flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
            self._temp_fd = os.open(self._temp_name, flags, 0o600,
                                    dir_fd=self._parent_fd)
            os.fchmod(self._temp_fd, 0o600)
            info = os.fstat(self._temp_fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise PrivateHandoffRefused("handoff-receipt-unavailable")
            self._temp_identity = (info.st_dev, info.st_ino)
        except PrivateHandoffRefused:
            self.abort()
            raise
        except (OSError, ValueError):
            self.abort()
            raise PrivateHandoffRefused("handoff-receipt-unavailable") from None
        return self

    def commit(self, receipt: Mapping[str, Any], *, repository: str,
               thread: int, request_id: int) -> None:
        """Persist the validated receipt; record is already published.

        Failure raises ``handoff-receipt-persist-failed``: the record
        exists in the private repository, publish must NOT be retried,
        and the temp file is left for owner reconciliation.
        """
        if _attestation_from_receipt(receipt, repository=repository,
                                     thread=thread,
                                     request_id=request_id) is None:
            raise PrivateHandoffRefused("handoff-receipt-persist-failed")
        raw = _canonical(dict(receipt)) + b"\n"
        try:
            pending = memoryview(raw)
            while pending:
                written = os.write(self._temp_fd, pending)
                if written <= 0:
                    raise OSError("receipt-write-stalled")
                pending = pending[written:]
            os.fsync(self._temp_fd)
            os.close(self._temp_fd)
            self._temp_fd = None
            os.link(self._temp_name, self._path.name,
                    src_dir_fd=self._parent_fd, dst_dir_fd=self._parent_fd)
            os.unlink(self._temp_name, dir_fd=self._parent_fd)
            self._temp_name = None
            os.fsync(self._parent_fd)
        except OSError:
            raise PrivateHandoffRefused(
                "handoff-receipt-persist-failed") from None
        finally:
            self._close_parent()

    def abort(self) -> None:
        try:
            if self._temp_fd is not None:
                os.close(self._temp_fd)
                self._temp_fd = None
            if (self._parent_fd is not None and self._temp_name is not None
                    and self._temp_identity is not None):
                try:
                    info = os.stat(self._temp_name, dir_fd=self._parent_fd,
                                   follow_symlinks=False)
                    if (info.st_dev, info.st_ino) == self._temp_identity:
                        os.unlink(self._temp_name, dir_fd=self._parent_fd)
                        os.fsync(self._parent_fd)
                except OSError:
                    pass
                self._temp_name = None
        finally:
            self._close_parent()

    def _close_parent(self) -> None:
        if self._parent_fd is not None:
            try:
                os.close(self._parent_fd)
            except OSError:
                pass
            self._parent_fd = None

    def __exit__(self, *exc) -> bool:
        if self._parent_fd is not None:
            self.abort()
        return False


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def private_path(issue_number: int, request_id: int) -> str:
    if type(issue_number) is not int or issue_number < 1 or type(request_id) is not int or request_id < 1:
        raise PrivateHandoffRefused("handoff-identity-invalid")
    return f"ckr6/v1/issues/{issue_number}/requests/{request_id}.json"


def build_private_record(
    event: Mapping[str, Any],
    result: Mapping[str, Any],
    execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Read only canonically selected lessons; require every revision/digest.

    The source event is GitHub's authenticated issue_comment event on main.
    The result is the exact same-job CKR6 result.json, not caller-invented
    lesson names or guidance. No incomplete selected set is ever published.
    """
    try:
        envelope = envelope_from_event(
            event, expected_repository=SOURCE_REPOSITORY, allowed_actor="Blummer92",
        )
        comment = event["comment"]
        request_id = comment["id"]
        request_body = comment["body"]
        if (type(request_id) is not int or request_id < 1
                or not request_body.startswith("/agent-os ckr6 ")
                or result.get("repository") != SOURCE_REPOSITORY
                or result.get("issue_number") != envelope.issue_number
                or result.get("operation") != envelope.operation
                or envelope.operation not in ("issue-start", "failed-repair")):
            raise PrivateHandoffRefused("handoff-request-result-mismatch")
        if envelope.operation == "failed-repair" and result.get("attempt_id") != envelope.attempt_id:
            raise PrivateHandoffRefused("handoff-attempt-mismatch")
        if result.get("status") != "sufficient":
            return None
        selected = selection_from_verified_result(result)
        if not 1 <= len(selected) <= _MAX_LESSONS:
            raise PrivateHandoffRefused("handoff-selection-bounds")
        resolved = resolve_guidance(selected, bind_selected_lesson_row_reader(execute_read))
        if tuple(g.lesson_id for g in resolved) != tuple(item.lesson_id for item in selected):
            raise PrivateHandoffRefused("handoff-selection-mismatch")
        lessons = [{
            "lesson_id": item.lesson_id,
            "source_revision": item.source_revision,
            "guidance_sha256": item.guidance_sha256,
            "what_to_do_next_time": guidance.what_to_do_next_time,
            "guardrail": guidance.guardrail,
        } for item, guidance in zip(selected, resolved)]
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "source_repository": SOURCE_REPOSITORY,
            "issue_number": envelope.issue_number,
            "request_comment_id": request_id,
            "request_sha256": hashlib.sha256(request_body.encode()).hexdigest(),
            "result_sha256": _digest(result),
            "operation": envelope.operation,
            "lessons": lessons,
        }
        if envelope.operation == "failed-repair":
            record["attempt_id"] = envelope.attempt_id
        if len(_canonical(record)) > _MAX_BODY_BYTES:
            raise PrivateHandoffRefused("handoff-record-oversize")
        return record
    except PrivateHandoffRefused:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RuntimeError) as exc:
        raise PrivateHandoffRefused("handoff-guidance-unverifiable") from None


def verify_private_record(
    record: Mapping[str, Any],
    trusted_result: Mapping[str, Any],
    request_body: str,
    request_id: int,
) -> bool:
    """Bind a private GitHub read to an independently VERIFIED public result.

    The caller MUST first verify the canonical public GitHub producer and
    exact request. This validation does not authenticate an arbitrary file
    supplied by a caller and does not establish provider receipt.
    """
    try:
        if (type(record) is not dict
                or set(record) not in (_RECORD_FIELDS,
                                       _RECORD_FIELDS | {"attempt_id"})
                or record.get("schema") != SCHEMA
                or record.get("source_repository") != SOURCE_REPOSITORY
                or record.get("request_comment_id") != request_id
                or record.get("issue_number") != trusted_result.get("issue_number")
                or record.get("operation") != trusted_result.get("operation")
                or record.get("request_sha256") != hashlib.sha256(request_body.encode()).hexdigest()):
            return False
        result_without_request = {k: v for k, v in trusted_result.items() if k != "request_comment_id"}
        if record.get("result_sha256") != _digest(result_without_request):
            return False
        if record.get("operation") == "failed-repair" and record.get("attempt_id") != trusted_result.get("attempt_id"):
            return False
        from .issue_start_lesson_preflight import guidance_digest
        selected = selection_from_verified_result(trusted_result)
        lessons = record.get("lessons")
        if (type(lessons) is not list or len(lessons) != len(selected)
                or not 1 <= len(lessons) <= _MAX_LESSONS):
            return False
        for data, item in zip(lessons, selected):
            if (type(data) is not dict
                    or set(data) != {"lesson_id", "source_revision", "guidance_sha256",
                                    "what_to_do_next_time", "guardrail"}
                    or data["lesson_id"] != item.lesson_id
                    or data["source_revision"] != item.source_revision
                    or data["guidance_sha256"] != item.guidance_sha256
                    or not all(type(data[k]) is str and data[k].strip()
                               for k in ("what_to_do_next_time", "guardrail"))
                    or guidance_digest(item.lesson_id, item.source_revision,
                                       data["what_to_do_next_time"], data["guardrail"]) != item.guidance_sha256):
                return False
        return len(_canonical(record)) <= _MAX_BODY_BYTES
    except (ValueError, TypeError, KeyError, UnicodeError, RuntimeError):
        return False


def github_api(method: str, path: str, token: str, payload: Mapping[str, Any] | None = None) -> tuple[int, dict]:
    """Fixed GitHub API host; return only a bounded JSON object."""
    if method not in ("GET", "PUT") or not path.startswith("/repos/"):
        raise PrivateHandoffRefused("handoff-api-request-invalid")
    if not valid_credential(token):
        raise PrivateHandoffRefused("handoff-credential-invalid")
    request = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=_canonical(payload) if payload is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": "Bearer " + token,
            "User-Agent": "agent-os-ckr6-private-handoff",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read(16384 + 1)
            if len(raw) > 16384:
                raise PrivateHandoffRefused("handoff-api-response-oversize")
            data = strict_json_loads(raw, max_bytes=len(raw))
            if type(data) is not dict:
                raise PrivateHandoffRefused("handoff-api-response-invalid")
            return response.status, data
    except PrivateHandoffRefused:
        raise
    except urllib.error.HTTPError as exc:
        raise PrivateHandoffRefused("handoff-github-http-error") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise PrivateHandoffRefused("handoff-github-unavailable") from None


def publish_private_record(
    target_repository: str, token: str, record: Mapping[str, Any],
    *, api: Callable[..., tuple[int, dict]] = github_api,
) -> dict[str, Any]:
    """Create-only private file. Verify repository privacy BEFORE the write.

    A GitHub App installation token must be narrowly scoped to the selected
    private repository. Normal GITHUB_TOKEN must never be used here.
    """
    if (type(target_repository) is not str
            or _PRIVATE_REPO.fullmatch(target_repository) is None
            or target_repository == SOURCE_REPOSITORY
            or not valid_credential(token)):
        raise PrivateHandoffRefused("handoff-destination-unconfigured")
    if type(record) is not dict or record.get("schema") != SCHEMA:
        raise PrivateHandoffRefused("handoff-record-invalid")
    raw = _canonical(record)
    if len(raw) > _MAX_BODY_BYTES:
        raise PrivateHandoffRefused("handoff-record-oversize")
    status, repo = api("GET", f"/repos/{target_repository}", token)
    branch = repo.get("default_branch")
    owner = repo.get("owner")
    if (status != 200 or repo.get("private") is not True
            or repo.get("archived") is not False
            or repo.get("full_name") != target_repository
            or type(repo.get("id")) is not int or repo["id"] <= 0
            or not isinstance(owner, dict)
            or owner.get("login") != "Blummer92"
            or owner.get("id") != _OWNER_ID
            or type(branch) is not str or _BRANCH.fullmatch(branch) is None):
        raise PrivateHandoffRefused("handoff-destination-not-verified-private")
    path = private_path(record.get("issue_number"), record.get("request_comment_id"))
    request = {
        "message": "Store CKR6 verified private guidance for approved GitHub connector read",
        "content": base64.b64encode(raw).decode(),
        "branch": branch,
    }
    created, receipt = api("PUT", f"/repos/{target_repository}/contents/{path}", token, request)
    c = receipt.get("content")
    commit = receipt.get("commit")
    expected_blob = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    if (created != 201 or not isinstance(c, dict) or c.get("path") != path
            or c.get("sha") != expected_blob
            or not isinstance(commit, dict)
            or type(commit.get("sha")) is not str
            or _SHA.fullmatch(commit["sha"]) is None):
        raise PrivateHandoffRefused("handoff-private-create-unverified")
    # Text-free provenance receipt: identity/digest metadata only (no
    # lesson text). Persisted via _ReceiptReservation it becomes the
    # reader's attestation pin file; the receipt itself grants nothing --
    # producer proof and private-repo checks remain authoritative.
    return {"schema": RECEIPT_SCHEMA,
            "repository": target_repository, "repository_id": repo["id"],
            "owner_id": _OWNER_ID, "path": path,
            "commit_sha": commit["sha"], "blob_sha": expected_blob,
            "record_sha256": hashlib.sha256(raw).hexdigest(),
            "issue_number": record.get("issue_number"),
            "request_comment_id": record.get("request_comment_id"),
            "operation": record.get("operation"),
            "attempt_id": record.get("attempt_id")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument(
        "--receipt-file",
        help="owner-specified absolute path; the text-free producer "
             "receipt is reserved before publish and persisted 0600 "
             "there for the reader pin (never printed or uploaded)")
    args = parser.parse_args()
    try:
        if os.environ.get("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED") != "enabled":
            raise PrivateHandoffRefused("handoff-not-enabled")
        target = os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY")
        token = os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN")
        if not valid_credential(token) or not target:
            raise PrivateHandoffRefused("handoff-destination-unconfigured")
        event_bytes = read_bounded_regular_file(
            args.event, max_bytes=1024 * 1024)
        event = strict_json_loads(event_bytes, max_bytes=len(event_bytes))
        result_bytes = read_bounded_regular_file(
            args.result, max_bytes=1024 * 1024)
        result = strict_json_loads(result_bytes, max_bytes=len(result_bytes))
        if type(event) is not dict or type(result) is not dict:
            raise PrivateHandoffRefused("handoff-input-invalid")
        if result.get("status") != "sufficient":
            print("ckr6-private-handoff: no-selected-guidance")
            return 0
        route = resolve_lesson_read_route()
        if route.execute_read is None:
            raise PrivateHandoffRefused("handoff-notion-reader-unavailable")
        record = build_private_record(event, result, route.execute_read)
        if record is None:
            raise PrivateHandoffRefused("handoff-guidance-unverifiable")
        if args.receipt_file:
            # Reserve first: publish is create-only, so discovering an
            # unwritable receipt destination after publish would lose
            # the commit SHA. Without --receipt-file the receipt is
            # discarded (legacy behavior; reader pin stays env-only).
            with _ReceiptReservation(args.receipt_file) as reservation:
                receipt = publish_private_record(target, token, record)
                reservation.commit(
                    receipt, repository=target,
                    thread=record["issue_number"],
                    request_id=record["request_comment_id"])
        else:
            receipt = publish_private_record(target, token, record)
        # Public Actions logs may show only the outcome; no private path,
        # lesson identity, text, source link, provider data or token.
        print("ckr6-private-handoff: published-private-verified")
        return 0
    except Exception as exc:
        # Avoid tracing exceptions that could contain private lesson text.
        reason = (str(exc) if isinstance(exc, PrivateHandoffRefused)
                  and str(exc) in _SAFE_HANDOFF_REASONS
                  else "handoff-unavailable")
        print("ckr6-private-handoff: " + reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
