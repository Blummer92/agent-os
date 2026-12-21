"""Read-only private journal bridge for separate trusted Linux service UIDs.

The broker runs under the journal owner's UID. No credentials,
receipt data, write operations, or file paths are accepted over this socket.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import struct

from .learning_connection import _EVENT

MAX_MESSAGE = 128 * 1024
MAX_KEYS = 128
MAX_JOURNAL_KEYS = 4096
_TIMEOUT = 3


def _peer_is(sock, uid):
    if (type(uid) is not int or uid <= 0 or uid == os.geteuid()
            or sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM
            or not hasattr(socket, "SO_PEERCRED")):
        raise PermissionError("learning-journal-peer-unverified")
    _, peer_uid, _ = struct.unpack("3i", sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    if peer_uid != uid:
        raise PermissionError("learning-journal-peer-unverified")
    sock.settimeout(_TIMEOUT)


def _read(sock):
    with sock.makefile("rb") as stream:
        raw = stream.readline(MAX_MESSAGE + 1)
    if not raw.endswith(b"\n") or len(raw) > MAX_MESSAGE:
        raise ValueError("learning-journal-message-invalid")
    return json.loads(raw)


def _write(sock, value):
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode() + b"\n"
    if len(payload) > MAX_MESSAGE:
        raise ValueError("learning-journal-message-unbounded")
    sock.sendall(payload)


def _key(key):
    return type(key) is str and _EVENT.fullmatch(key) is not None


def _keys(keys, maximum=MAX_KEYS):
    if (type(keys) not in (tuple, list) or len(keys) > maximum
            or not all(_key(k) for k in keys) or list(keys) != sorted(set(keys))):
        raise ValueError("learning-journal-keys-unverified")
    return tuple(keys)


def serve_one(sock, *, publisher_uid, journal):
    """Check the kernel-authenticated publisher UID before exposing journal data."""
    _peer_is(sock, publisher_uid)
    req = _read(sock)
    if (type(req) is dict and set(req) == {"op", "after"} and req["op"] == "list"
            and (req["after"] is None or _key(req["after"]))):
        keys, more = journal.staged_learning_page(req["after"], limit=MAX_KEYS)
        keys = _keys(keys)
        if (type(more) is not bool or (more and len(keys) != MAX_KEYS)
                or (req["after"] is not None and keys and keys[0] <= req["after"])):
            raise ValueError("learning-journal-keys-unverified")
        result = {"keys": list(keys), "has_more": more}
    elif (type(req) is dict and set(req) == {"op", "key"}
          and req["op"] == "read" and _key(req["key"])):
        result = journal.read_staged_learning(req["key"])
        if result is not None and (type(result) is not dict
                or result.get("publication_authorized") is not False
                or result.get("activation_authorized") is not False):
            raise ValueError("learning-journal-stage-unverified")
    else:
        raise ValueError("learning-journal-operation-invalid")
    _write(sock, result)


class JournalReader:
    """Publisher read port; authenticates the journal owner on every connection."""

    def __init__(self, path, *, journal_uid):
        if type(path) is not str or not os.path.isabs(path):
            raise ValueError("learning-journal-socket-invalid")
        self._path, self._uid = path, journal_uid

    def _request(self, value):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(_TIMEOUT)
            sock.connect(self._path)
            _peer_is(sock, self._uid)
            _write(sock, value)
            return _read(sock)

    def staged_learning_page(self, after=None):
        if after is not None and not _key(after):
            raise ValueError("learning-journal-key-invalid")
        response = self._request({"op": "list", "after": after})
        if (type(response) is not dict or set(response) != {"keys", "has_more"}
                or type(response["has_more"]) is not bool):
            raise ValueError("learning-journal-keys-unverified")
        keys = _keys(response["keys"])
        if ((after is not None and keys and keys[0] <= after)
                or (response["has_more"] and len(keys) != MAX_KEYS)):
            raise ValueError("learning-journal-keys-unverified")
        return keys, response["has_more"]

    def staged_learning_keys(self):
        """Legacy bounded snapshot; publisher uses the streaming page port."""
        keys = []
        after = None
        while True:
            page, more = self.staged_learning_page(after)
            if len(keys) + len(page) > MAX_JOURNAL_KEYS:
                raise ValueError("learning-journal-keys-unverified")
            keys.extend(page)
            if not more:
                return tuple(keys)
            after = page[-1]

    def read_staged_learning(self, key):
        if not _key(key):
            raise ValueError("learning-journal-key-invalid")
        return self._request({"op": "read", "key": key})


def main():
    """Bind as the journal owner in a supervisor-managed private socket directory."""
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    try:
        path = os.environ["AGENT_OS_LEARNING_JOURNAL_DIR"]
        endpoint = Path(os.environ["AGENT_OS_LEARNING_JOURNAL_SOCKET"])
        uid = int(os.environ["AGENT_OS_LEARNING_PUBLISHER_UID"])
        if (not os.path.isabs(path) or not os.path.isdir(path) or not endpoint.is_absolute()
                or uid <= 0 or uid == os.geteuid()):
            return 1
        parent = endpoint.parent
        if parent.resolve() != parent or parent.stat().st_uid != os.geteuid() or parent.stat().st_mode & 0o027:
            return 1
        journal = FileTaskRequestJournal(path, task_id="learning-staging")
        os.umask(0o117)  # socket owner/group read-write; never world-accessible
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(endpoint))
            listener.listen(8)
            while True:
                sock, _ = listener.accept()
                with sock:
                    try:
                        serve_one(sock, publisher_uid=uid, journal=journal)
                    except (OSError, ValueError, RecursionError):
                        continue
                    except RuntimeError:
                        continue  # corrupted/unavailable journal: no partial data
    except Exception:
        return 1  # Never log credential material, source IDs, stage or key.


if __name__ == "__main__":
    raise SystemExit(main())
