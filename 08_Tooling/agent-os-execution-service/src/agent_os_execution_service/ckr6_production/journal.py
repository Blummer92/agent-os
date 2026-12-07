"""Durable, concurrency-safe ``TaskRequestJournal`` for the trusted task-start host.

One entry per (issue, exact request body). The entry key is a SHA-256 of both,
so the journal never stores or logs the request text itself.

States
  pending   claimed by a winner that may or may not have posted (uncertain)
  recorded  the GitHub comment ID of the confirmed request

Rules enforced here
  * ``claim`` is atomic across threads AND processes (``flock`` on a lock file
    plus an in-process lock): 0 = this caller won and must post exactly once;
    >0 = the known request ID (resume, never post); None = in flight, uncertain,
    corrupt, or conflicting (STOP).
  * A pending claim NEVER expires into a new write. The only way out of
    ``pending`` is ``record`` (by the winner) or ``reconcile`` (which can only
    adopt a request that verifiably already exists on GitHub; it never posts).
  * ``record`` is idempotent for the same ID and refuses a different ID.
  * Every state change is written to a temp file, fsync'd, atomically renamed,
    and the directory is fsync'd, so a crash leaves either the old or the new
    state, never a torn one.
  * The directory must be a real directory owned by this uid with mode 0700.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Mapping, Sequence
from uuid import uuid4

_LOCK_NAME = ".journal.lock"
_VERSION = 1


class JournalUnavailable(RuntimeError):
    """The journal cannot be trusted for this call. ``args[0]`` is a finite code."""


def _entry_key(issue: int, body: str) -> str:
    return hashlib.sha256(f"ckr6-task-request\x00{issue}\x00{body}".encode("utf-8")).hexdigest()


def _body_sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class FileTaskRequestJournal:
    """File-backed journal. Construct once per trusted host process."""

    def __init__(self, directory: str, *, task_id: str,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 key_by_task: bool = False) -> None:
        if type(task_id) is not str or not task_id or len(task_id) > 128:
            raise ValueError("journal-task-id-invalid")
        self._dir = os.path.abspath(directory)
        self._task_id = task_id
        self._key_by_task = key_by_task
        self._clock = clock
        self._thread_lock = _process_lock(self._dir)
        self._fresh_claim = threading.local()
        try:
            os.makedirs(self._dir, mode=0o700, exist_ok=True)
            st = os.lstat(self._dir)
        except OSError:
            raise JournalUnavailable("journal-dir-unavailable") from None
        if (os.path.realpath(self._dir) != self._dir or not stat.S_ISDIR(st.st_mode)
                or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077):
            raise JournalUnavailable("journal-dir-untrusted")

    def __repr__(self) -> str:
        return f"FileTaskRequestJournal(task_id={self._task_id!r})"

    # ----------------------------------------------------------------- storage
    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._thread_lock:
            fd = os.open(os.path.join(self._dir, _LOCK_NAME),
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # releases the flock

    def _key(self, issue: int, body: str) -> str:
        if self._key_by_task:
            # Reserve one slot per host-owned PR/head identity. The entry
            # still checks issue and body digest before reusing a receipt.
            return hashlib.sha256(f"ckr6-pr-head\x00{self._task_id}".encode("utf-8")).hexdigest()
        return _entry_key(issue, body)

    def _path(self, key: str) -> str:
        return os.path.join(self._dir, key + ".json")

    def _read(self, key: str) -> Mapping[str, Any] | None:
        """None when absent. Raises ``JournalUnavailable`` when present but untrustworthy."""
        try:
            fd = os.open(self._path(key), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        except OSError:
            raise JournalUnavailable("journal-entry-unreadable") from None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise JournalUnavailable("journal-entry-corrupt")
            raw = os.read(fd, 64 * 1024 + 1)
        except OSError:
            raise JournalUnavailable("journal-entry-unreadable") from None
        finally:
            os.close(fd)
        try:
            entry = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise JournalUnavailable("journal-entry-corrupt") from None
        if (not isinstance(entry, dict) or entry.get("version") != _VERSION or entry.get("key") != key
                or entry.get("state") not in ("pending", "recorded")):
            raise JournalUnavailable("journal-entry-corrupt")
        cid = entry.get("comment_id")
        if entry["state"] == "recorded" and (type(cid) is not int or cid < 1):
            raise JournalUnavailable("journal-entry-corrupt")
        if entry["state"] == "pending" and cid is not None:
            raise JournalUnavailable("journal-entry-corrupt")
        return entry

    def _write(self, key: str, entry: Mapping[str, Any]) -> None:
        data = json.dumps(dict(entry), sort_keys=True, separators=(",", ":")).encode("utf-8")
        tmp = os.path.join(self._dir, f".{key}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            remaining = memoryview(data)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise JournalUnavailable("journal-entry-write-failed")
                remaining = remaining[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self._path(key))
        self._sync_directory()

    def _sync_directory(self) -> None:
        dfd = os.open(self._dir, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    # -------------------------------------------------------- journal protocol
    def claim(self, issue: int, body: str) -> int | None:
        if type(issue) is not int or issue < 1 or type(body) is not str or not body:
            return None
        key = self._key(issue, body)
        with self._locked():
            try:
                entry = self._read(key)
            except JournalUnavailable:
                return None  # corrupt or unreadable: uncertain, STOP
            if entry is None:
                claim_id = uuid4().hex
                self._write(key, {
                    "version": _VERSION, "key": key, "state": "pending", "issue": issue,
                    "body_sha256": _body_sha256(body), "comment_id": None, "task_id": self._task_id,
                    "claimed_at": self._clock().isoformat(), "claim_id": claim_id,
                })
                self._fresh_claim.identity = (key, claim_id)
                return 0
            if entry.get("issue") != issue or entry.get("body_sha256") != _body_sha256(body):
                return None
            if entry["state"] == "recorded":
                return int(entry["comment_id"])
            return None  # pending: in flight or uncertain; never expires into a new write

    def release_unposted(self, issue: int, body: str) -> bool:
        """Release only this thread's fresh claim after a proven pre-write refusal."""
        identity = getattr(self._fresh_claim, "identity", None)
        key = self._key(issue, body)
        if identity is None or identity[0] != key:
            return False
        with self._locked():
            entry = self._read(key)
            if (entry is None or entry["state"] != "pending" or entry.get("claim_id") != identity[1]
                    or entry.get("issue") != issue or entry.get("body_sha256") != _body_sha256(body)):
                return False
            os.unlink(self._path(key))
            self._fresh_claim.identity = None
            self._sync_directory()
            return True

    def record(self, issue: int, body: str, comment_id: int) -> None:
        if type(issue) is not int or issue < 1 or type(body) is not str or not body:
            raise JournalUnavailable("journal-record-invalid")
        if type(comment_id) is not int or comment_id < 1:
            raise JournalUnavailable("journal-record-invalid")
        key = self._key(issue, body)
        with self._locked():
            entry = self._read(key)
            if entry is None:
                raise JournalUnavailable("journal-record-without-claim")
            if entry.get("issue") != issue or entry.get("body_sha256") != _body_sha256(body):
                raise JournalUnavailable("journal-record-conflict")
            if entry["state"] == "recorded":
                if entry["comment_id"] != comment_id:
                    raise JournalUnavailable("journal-record-conflict")
                return  # idempotent
            self._write(key, {**entry, "state": "recorded", "comment_id": comment_id,
                              "recorded_at": self._clock().isoformat()})

    # ---------------------------------------------------------------- recovery
    def state(self, issue: int, body: str) -> str:
        """Finite state for observability: absent | pending | recorded | corrupt."""
        try:
            with self._locked():
                entry = self._read(self._key(issue, body))
        except JournalUnavailable:
            return "corrupt"
        if entry is None:
            return "absent"
        if entry.get("issue") != issue or entry.get("body_sha256") != _body_sha256(body):
            return "corrupt"
        return str(entry["state"])

    def reconcile(self, issue: int, body: str, comments: Sequence[Mapping[str, Any]], *,
                  is_trusted_request: Callable[[Mapping[str, Any]], bool],
                  max_clock_skew_seconds: int) -> int | None:
        """Adopt an already-posted request after a crash between post and record.

        ``comments`` must be a COMPLETE, independently read comment population
        for the issue. Exactly one trusted owner comment with this exact body,
        created between the claim minus skew and the current time plus skew,
        is adopted. A claim beyond that upper limit, zero matches, or more than
        one match leaves the claim pending (STOP). This never posts.
        """
        if type(max_clock_skew_seconds) is not int or not 0 <= max_clock_skew_seconds <= 300:
            raise JournalUnavailable("journal-reconcile-invalid")
        key = self._key(issue, body)
        with self._locked():
            entry = self._read(key)
            if entry is None or entry.get("body_sha256") != _body_sha256(body) or entry.get("issue") != issue:
                return None
            if entry["state"] == "recorded":
                return int(entry["comment_id"])
            claimed = entry.get("claimed_at")
            if type(claimed) is not str:
                return None
            try:
                claimed_at = datetime.fromisoformat(claimed)
                now = self._clock()
                if claimed_at.utcoffset() is None or now.utcoffset() is None:
                    return None
                skew = timedelta(seconds=max_clock_skew_seconds)
                floor, ceiling = claimed_at - skew, now + skew
                if claimed_at > ceiling:
                    return None
            except (ValueError, OverflowError):
                return None
            matches = []
            for comment in comments:
                if not isinstance(comment, Mapping) or comment.get("body") != body:
                    continue
                if not is_trusted_request(comment):
                    continue
                try:
                    created = datetime.fromisoformat(str(comment.get("created_at")).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if created.tzinfo is None or not floor <= created <= ceiling:
                    continue
                matches.append(comment.get("id"))
            if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
                return None
            self._write(key, {**entry, "state": "recorded", "comment_id": matches[0],
                              "recorded_at": now.isoformat(), "reconciled": True})
            return matches[0]


_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _process_lock(directory: str) -> threading.Lock:
    with _PROCESS_LOCKS_GUARD:
        return _PROCESS_LOCKS.setdefault(directory, threading.Lock())
