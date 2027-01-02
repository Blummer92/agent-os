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
import heapq
import json
import os
import re
import stat
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Mapping, Sequence
from uuid import uuid4

_LOCK_NAME = ".journal.lock"
_VERSION = 1
_MAX_RULE_REVIEWS = 5
_RULE_REVIEW_SPACING = timedelta(hours=1)
_LEARNING_KEY = re.compile(r"ckr6-learning-v1:([0-9a-f]{64})")
_WORKER_REQUEST = re.compile(r"coding-worker-request:([0-9a-f]{64})")
_CI_ATTEMPT = re.compile(r"ci-[1-9][0-9]{0,18}-attempt-[1-9][0-9]*")
_CI_REPAIR_KEYS = frozenset({"attempt_id", "prompt_sha256", "reason", "output"})
_LEARNING_FILENAME = re.compile(r"learning-([0-9a-f]{64})\.json")
_MAX_LEARNING_DISCOVERY_ENTRIES = 4096
_MAX_ENTRY_BYTES = 64 * 1024


class JournalUnavailable(RuntimeError):
    """The journal cannot be trusted for this call. ``args[0]`` is a finite code."""


def _entry_key(issue: int, body: str) -> str:
    return hashlib.sha256(f"ckr6-task-request\x00{issue}\x00{body}".encode("utf-8")).hexdigest()


def _body_sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()



def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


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

    def _read_json(self, key: str, *, canonical: bool = False) -> Mapping[str, Any] | None:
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
            raw = os.read(fd, _MAX_ENTRY_BYTES + 1)
            if len(raw) > _MAX_ENTRY_BYTES:
                raise JournalUnavailable("journal-entry-corrupt")
        except OSError:
            raise JournalUnavailable("journal-entry-unreadable") from None
        finally:
            os.close(fd)
        try:
            entry = json.loads(raw.decode("utf-8"))
            if canonical and _json_bytes(entry) != raw:
                raise JournalUnavailable("journal-entry-corrupt")
        except (ValueError, RecursionError):
            raise JournalUnavailable("journal-entry-corrupt") from None
        if type(entry) is not dict:
            raise JournalUnavailable("journal-entry-corrupt")
        return entry

    def _read(self, key: str) -> Mapping[str, Any] | None:
        entry = self._read_json(key)
        if entry is None:
            return None
        if (entry.get("version") != _VERSION or entry.get("key") != key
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
        tmp = os.path.join(self._dir, f".{key}.{uuid4().hex}.tmp")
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

    @staticmethod
    def _learning_slot(key: str) -> str:
        match = _LEARNING_KEY.fullmatch(key) if type(key) is str else None
        if match is None:
            raise JournalUnavailable("learning-stage-key-invalid")
        return "learning-" + match.group(1)

    @staticmethod
    def _learning_entry(slot: str, payload: Mapping[str, Any]) -> dict:
        if (type(payload) is not dict
                or payload.get("publication_authorized") is not False
                or payload.get("activation_authorized") is not False):
            raise JournalUnavailable("learning-stage-payload-invalid")
        entry = {"version": _VERSION, "key": slot, "state": "staged", "payload": payload}
        try:
            encoded = _json_bytes(entry)
            if len(encoded) > _MAX_ENTRY_BYTES:
                raise JournalUnavailable("learning-stage-payload-oversized")
            return json.loads(encoded)
        except (TypeError, ValueError, RecursionError):
            raise JournalUnavailable("learning-stage-payload-invalid") from None

    def stage_learning_once(self, key: str, payload: dict) -> bool:
        """Persist an advisory outcome atomically. Neither this nor replay admits a write."""
        slot = self._learning_slot(key)
        return self._stage_once(slot, self._learning_entry(slot, payload), "learning-stage-conflict")

    # ------------------------------------------------- private CKR2 challenges
    @staticmethod
    def _challenge_slot(proposal: Mapping[str, Any]) -> str:
        """Stable identity deliberately excludes proposed text (replay conflict)."""
        fields = ("repository", "issue_number", "packet_id", "lesson_id",
                  "source_revision", "attempt_binding")
        if type(proposal) is not dict or any(k not in proposal for k in fields):
            raise JournalUnavailable("lesson-challenge-invalid")
        identity = {k: proposal[k] for k in fields}
        if (not all(type(identity[k]) is str and identity[k] for k in fields if k != "issue_number")
                or type(identity["issue_number"]) is not int or identity["issue_number"] < 1):
            raise JournalUnavailable("lesson-challenge-invalid")
        return "lesson-challenge-" + hashlib.sha256(_json_bytes(identity)).hexdigest()

    # Exact proposal vocabulary: the review fields plus the bound identity
    # fields the verified CKR2 packet projection carries. Unknown keys are
    # refused at staging instead of stored unvalidated (F6).
    _CHALLENGE_KEYS = frozenset((
        "repository", "issue_number", "packet_id", "lesson_id",
        "source_revision", "attempt_binding", "source_authority",
        "currentness", "source_preview_digest", "execution_authorized",
        "github_writes_authorized", "canonical_github_refs", "concern",
        "proposed_guidance", "review_required", "notion_write_authorized",
        "activation_authorized", "reason_code", "alternative_lesson_id",
        "source_head_sha", "agent_id", "task_evidence_refs",
        "lesson_evidence_refs", "coverage_truncated", "required_by_host",
        "alternative_source",
    ))

    @staticmethod
    def _challenge_entry(slot: str, proposal: dict) -> dict:
        if type(proposal) is dict and not set(proposal) <= FileTaskRequestJournal._CHALLENGE_KEYS:
            raise JournalUnavailable("lesson-challenge-invalid")
        if (type(proposal) is not dict
                or type(proposal.get("lesson_id")) is not str
                or re.fullmatch(r"LL-[1-9][0-9]*", proposal["lesson_id"]) is None
                or ("source_head_sha" in proposal and (
                    type(proposal["source_head_sha"]) is not str
                    or re.fullmatch("[0-9a-f]{40}", proposal["source_head_sha"]) is None))
                or ("agent_id" in proposal and (
                    type(proposal["agent_id"]) is not str
                    or not 0 < len(proposal["agent_id"]) <= 128))
                or ("reason_code" in proposal and (
                    type(proposal["reason_code"]) is not str
                    or re.fullmatch("[a-z][a-z0-9-]{0,63}", proposal["reason_code"]) is None))
                or ("alternative_lesson_id" in proposal
                    and proposal["alternative_lesson_id"] is not None and (
                        type(proposal["alternative_lesson_id"]) is not str
                        or re.fullmatch(r"LL-[1-9][0-9]*",
                                        proposal["alternative_lesson_id"]) is None))
                or any(key in proposal and type(proposal[key]) is not bool
                       for key in ("coverage_truncated", "required_by_host"))
                or any(key in proposal and (
                    type(proposal[key]) is not list or len(proposal[key]) > 64
                    or any(type(ref) is not str or not 0 < len(ref) <= 128
                           for ref in proposal[key]))
                    for key in ("task_evidence_refs", "lesson_evidence_refs"))
                or ("alternative_source" in proposal
                    and proposal["alternative_source"] is not None and (
                        type(proposal["alternative_source"]) is not dict
                        or set(proposal["alternative_source"]) != {
                            "lesson_id", "source_revision",
                            "canonical_github_refs", "source_preview_digest",
                            "currentness", "source_authority"}
                        or type(proposal["alternative_source"].get("lesson_id")) is not str
                        or re.fullmatch(r"LL-[1-9][0-9]*",
                                        proposal["alternative_source"]["lesson_id"]) is None
                        or type(proposal["alternative_source"].get("source_preview_digest")) is not str
                        or re.fullmatch("[0-9a-f]{64}",
                                        proposal["alternative_source"]["source_preview_digest"]) is None))
                or proposal.get("review_required") is not True
                or proposal.get("notion_write_authorized") is not False
                or proposal.get("activation_authorized") is not False
                or proposal.get("source_authority") != "advisory-only"
                or proposal.get("currentness") not in ("current", "stale", "unverifiable")
                or type(proposal.get("source_preview_digest")) is not str
                or re.fullmatch("[0-9a-f]{64}", proposal["source_preview_digest"]) is None
                or type(proposal.get("canonical_github_refs")) is not list
                or not proposal["canonical_github_refs"]
                or len(proposal["canonical_github_refs"]) > 5
                or any(type(ref) is not str or re.fullmatch(
                    r"https://github\.com/Blummer92/agent-os/(issues|pull)/[1-9][0-9]*", ref
                ) is None for ref in proposal["canonical_github_refs"])
                or type(proposal.get("concern")) is not str
                or not proposal["concern"].strip()
                or len(proposal["concern"]) > 512
                or (proposal.get("proposed_guidance") is not None and
                    (type(proposal["proposed_guidance"]) is not str
                     or not proposal["proposed_guidance"].strip()
                     or len(proposal["proposed_guidance"]) > 512))
                or proposal.get("execution_authorized") is not False
                or proposal.get("github_writes_authorized") is not False):
            raise JournalUnavailable("lesson-challenge-invalid")
        entry = {"version": _VERSION, "key": slot, "state": "pending",
                 "proposal": proposal, "review_status": "pending"}
        try:
            raw = _json_bytes(entry)
            if len(raw) > _MAX_ENTRY_BYTES:
                raise JournalUnavailable("lesson-challenge-oversized")
            return json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            raise JournalUnavailable("lesson-challenge-invalid") from None

    def _read_challenge_locked(self, slot: str) -> dict | None:
        """Validate a private event under the journal's existing lock."""
        if type(slot) is not str or re.fullmatch("lesson-challenge-[0-9a-f]{64}", slot) is None:
            raise JournalUnavailable("lesson-challenge-invalid")
        saved = self._read_json(slot, canonical=True)
        if saved is None:
            return None
        base = {"version", "key", "state", "proposal", "review_status"}
        state = saved.get("review_status")
        keys = base if state == "pending" else base | {"reviewer"}
        try:
            valid = (set(saved) == keys and saved["version"] == _VERSION
                     and saved["key"] == slot and saved["state"] == "pending"
                     and state in ("pending", "approved", "rejected", "revoked")
                     and self._challenge_slot(saved["proposal"]) == slot
                     and self._challenge_entry(slot, saved["proposal"])["proposal"] == saved["proposal"]
                     and (state == "pending" or
                          (type(saved["reviewer"]) is str and 0 < len(saved["reviewer"]) <= 128)))
        except (KeyError, TypeError, ValueError, JournalUnavailable):
            valid = False
        if not valid:
            raise JournalUnavailable("lesson-challenge-corrupt")
        return saved

    def stage_lesson_challenges(self, request: object, proposals: tuple[dict, ...]) -> tuple[str, ...]:
        """Atomic private persistence, exact state verification, no retries.

        The whole tuple is validated and conflict-checked under one lock
        before any write, so a validation/conflict failure stages nothing.
        A crash mid-write can still leave a prefix on disk; identical replay
        completes it idempotently and conflicting replay still refuses.
        """
        if type(proposals) is not tuple or not proposals:
            raise JournalUnavailable("lesson-challenge-invalid")
        intended = []
        for proposal in proposals:
            slot = self._challenge_slot(proposal)
            entry = self._challenge_entry(slot, proposal)
            if proposal.get("repository") != getattr(request, "repository", None):
                raise JournalUnavailable("lesson-challenge-request-mismatch")
            intended.append((slot, entry))
        if len({slot for slot, _ in intended}) != len(intended):
            raise JournalUnavailable("lesson-challenge-conflict")
        statuses = []
        with self._locked():
            plan = []
            for slot, entry in intended:
                saved = self._read_challenge_locked(slot)
                if saved is not None and saved["proposal"] != entry["proposal"]:
                    raise JournalUnavailable("lesson-challenge-conflict")
                plan.append((slot, entry, saved is None))
            for slot, entry, created in plan:
                if created:
                    self._write(slot, entry)
            self._sync_directory()
            for slot, entry, created in plan:
                verified = self._read_challenge_locked(slot)
                if (verified is None or verified["proposal"] != entry["proposal"]
                        or verified["key"] != slot
                        or verified["review_status"] not in (
                            "pending", "approved", "rejected", "revoked")):
                    raise JournalUnavailable("lesson-challenge-readback-unconfirmed")
                statuses.append("staged" if created else "verified-existing")
        return tuple(statuses)

    def read_lesson_challenge(self, slot: str) -> dict | None:
        """Private owner recovery read, independently rechecked after staging."""
        with self._locked():
            saved = self._read_challenge_locked(slot)
            if saved is not None:
                self._sync_directory()
            return saved

    def decide_lesson_challenge(self, slot: str, *, expected_proposal_sha256: str,
                                decision: str, reviewer: str) -> str:
        """Review-only event transition; this method cannot authorize a Notion update."""
        if (type(expected_proposal_sha256) is not str
                or re.fullmatch("[0-9a-f]{64}", expected_proposal_sha256) is None
                or type(decision) is not str or decision not in ("approved", "rejected", "revoked")
                or type(reviewer) is not str or not 0 < len(reviewer) <= 128):
            raise JournalUnavailable("lesson-challenge-decision-invalid")
        with self._locked():
            saved = self._read_challenge_locked(slot)
            if saved is None:
                raise JournalUnavailable("lesson-challenge-missing")
            if hashlib.sha256(_json_bytes(saved["proposal"])).hexdigest() != expected_proposal_sha256:
                raise JournalUnavailable("lesson-challenge-decision-conflict")
            previous = saved["review_status"]
            if previous == decision and saved.get("reviewer") == reviewer:
                self._sync_directory()
                return "verified-existing"
            if previous != "pending" and not (previous == "approved" and decision == "revoked"):
                raise JournalUnavailable("lesson-challenge-decision-conflict")
            updated = {**saved, "review_status": decision, "reviewer": reviewer}
            self._write(slot, updated)
            if self._read_challenge_locked(slot) != updated:
                raise JournalUnavailable("lesson-challenge-readback-unconfirmed")
            return "decided"

    def lesson_challenge_page(self, *, limit: int = 128,
                              after: str | None = None) -> tuple[tuple[str, ...], bool]:
        """Owner-only bounded discovery; every listed row still requires readback.

        Pass the last slot of a page as ``after`` to enumerate beyond one
        page; slots are returned in stable lexicographic order.
        """
        if (type(limit) is not int or not 1 <= limit <= 128
                or (after is not None and (type(after) is not str or re.fullmatch(
                    "lesson-challenge-[0-9a-f]{64}", after) is None))):
            raise JournalUnavailable("lesson-challenge-invalid")
        with self._locked():
            try:
                with os.scandir(self._dir) as entries:
                    names = heapq.nsmallest(limit + 1, (
                        entry.name[:-5] for entry in entries
                        if entry.name.endswith(".json")
                        and re.fullmatch("lesson-challenge-[0-9a-f]{64}", entry.name[:-5])
                        and (after is None or entry.name[:-5] > after)
                    ))
            except OSError:
                raise JournalUnavailable("lesson-challenge-discovery-unavailable") from None
            return tuple(names[:limit]), len(names) > limit

    @staticmethod
    def _challenge_update_slot(challenge_slot: str) -> str:
        if type(challenge_slot) is not str or re.fullmatch(
                "lesson-challenge-[0-9a-f]{64}", challenge_slot) is None:
            raise JournalUnavailable("lesson-challenge-invalid")
        return "challenge-update-" + challenge_slot[len("lesson-challenge-"):]

    def claim_challenge_update_once(self, challenge_slot: str, *, comment_id: int,
                                    request_id: str, original_revision: str) -> str:
        """Reserve exactly one external PATCH; a lost receipt cannot re-arm it."""
        slot = self._challenge_update_slot(challenge_slot)
        if (type(comment_id) is not int or comment_id < 1
                or type(request_id) is not str or not re.fullmatch("[a-z0-9][a-z0-9-]{0,79}", request_id)
                or type(original_revision) is not str or not original_revision):
            raise JournalUnavailable("challenge-update-grant-invalid")
        with self._locked():
            review = self._read_challenge_locked(challenge_slot)
            if review is None or review["review_status"] != "approved":
                raise JournalUnavailable("challenge-update-review-not-approved")
            intended = {"version": _VERSION, "key": slot, "state": "claimed",
                        "challenge_slot": challenge_slot, "comment_id": comment_id,
                        "request_id": request_id, "original_revision": original_revision}
            saved = self._read_json(slot, canonical=True)
            if saved is not None and saved.get("state") == "released":
                # A proven zero-write refusal released this claim; a fresh
                # grant may claim again. Ambiguous claims never reach here.
                if set(saved) != set(intended) | {"release_reason"}:
                    raise JournalUnavailable("challenge-update-conflict")
            elif saved is not None:
                if (any(saved.get(key) != value for key, value in intended.items() if key != "state")
                        or saved.get("state") not in ("claimed", "recorded")
                        or (saved["state"] == "claimed" and set(saved) != set(intended))
                        or (saved["state"] == "recorded" and
                            (set(saved) != set(intended) | {"receipt", "audit"} or
                             type(saved["receipt"]) is not dict))):
                    raise JournalUnavailable("challenge-update-conflict")
                self._sync_directory()
                return "recorded" if saved["state"] == "recorded" else "uncertain"
            self._write(slot, intended)
            if self._read_json(slot, canonical=True) != intended:
                raise JournalUnavailable("challenge-update-readback-unconfirmed")
            return "claimed"

    def read_challenge_update(self, challenge_slot: str) -> dict | None:
        slot = self._challenge_update_slot(challenge_slot)
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved is not None:
                if (saved.get("key") != slot or saved.get("version") != _VERSION
                        or saved.get("challenge_slot") != challenge_slot
                        or saved.get("state") not in ("claimed", "recorded", "released")):
                    raise JournalUnavailable("challenge-update-corrupt")
                self._sync_directory()
            return saved

    def release_challenge_update_claim(self, challenge_slot: str, *,
                                       comment_id: int, request_id: str,
                                       original_revision: str, reason: str) -> str:
        """Release a claim only after a proven zero-write refusal (F4).

        The caller must hold a writer receipt with ``write_attempts == 0``
        in a blocked/conflict state. An ambiguous claim (a PATCH may have
        committed) is never released here; it stays claimed for read-only
        reconciliation. Release preserves the claim identity and finite
        reason so a later fresh grant can re-claim exactly once more.
        """
        slot = self._challenge_update_slot(challenge_slot)
        if (type(reason) is not str
                or re.fullmatch("[a-z][a-z0-9-]{0,79}", reason) is None):
            raise JournalUnavailable("challenge-update-grant-invalid")
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved is None:
                raise JournalUnavailable("challenge-update-claim-missing")
            if (saved.get("comment_id") != comment_id
                    or saved.get("request_id") != request_id
                    or saved.get("original_revision") != original_revision
                    or saved.get("challenge_slot") != challenge_slot):
                raise JournalUnavailable("challenge-update-conflict")
            if saved.get("state") == "released":
                if saved.get("release_reason") != reason:
                    raise JournalUnavailable("challenge-update-conflict")
                self._sync_directory()
                return "verified-existing"
            if saved.get("state") != "claimed":
                raise JournalUnavailable("challenge-update-conflict")
            updated = {**saved, "state": "released", "release_reason": reason}
            self._write(slot, updated)
            if self._read_json(slot, canonical=True) != updated:
                raise JournalUnavailable("challenge-update-readback-unconfirmed")
            return "released"

    def record_challenge_update(self, challenge_slot: str, *, receipt: dict,
                                audit: dict) -> str:
        """Record verified result and private before/after only; never repeat PATCH."""
        slot = self._challenge_update_slot(challenge_slot)
        if (type(receipt) is not dict or receipt.get("status") not in ("persisted", "unchanged")
                or type(audit) is not dict):
            raise JournalUnavailable("challenge-update-receipt-invalid")
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved is None or saved.get("state") not in ("claimed", "recorded"):
                raise JournalUnavailable("challenge-update-claim-missing")
            updated = {**saved, "state": "recorded", "receipt": receipt, "audit": audit}
            try:
                if len(_json_bytes(updated)) > _MAX_ENTRY_BYTES:
                    raise JournalUnavailable("challenge-update-receipt-oversized")
            except (ValueError, TypeError):
                raise JournalUnavailable("challenge-update-receipt-invalid") from None
            if saved["state"] == "recorded":
                if saved != updated:
                    raise JournalUnavailable("challenge-update-conflict")
                self._sync_directory()
                return "verified-existing"
            self._write(slot, updated)
            if self._read_json(slot, canonical=True) != updated:
                raise JournalUnavailable("challenge-update-readback-unconfirmed")
            return "recorded"

    def claim_rule_review(self, key: str) -> str:
        """Count one lesson-reviewer call before it is made.

        ``claimed`` allows one call, ``wait`` means the last one was under an
        hour ago, and ``exhausted`` means the limit for this event is used up.
        """
        digest = self._learning_slot(key)[len("learning-"):]
        now = self._clock()
        with self._locked():
            # Read every slot before deciding: a gap (deleted early slot)
            # must not hide a recent later claim from the spacing check, and
            # an unknown version is corrupt, never a claim to build on.
            claimed: list[datetime] = []
            first_empty = None
            for number in range(1, _MAX_RULE_REVIEWS + 1):
                slot = f"rule-review-{digest}-{number}"
                saved = self._read_json(slot, canonical=True)
                if saved is None:
                    if first_empty is None:
                        first_empty = slot
                    continue
                try:
                    if (set(saved) != {"version", "key", "claimed_at"}
                            or type(saved["version"]) is not int
                            or saved["version"] != _VERSION or saved["key"] != slot):
                        raise ValueError
                    when = datetime.fromisoformat(saved["claimed_at"])
                    if when.tzinfo is None:
                        raise ValueError
                except (TypeError, ValueError):
                    raise JournalUnavailable("journal-entry-corrupt") from None
                claimed.append(when)
            if first_empty is None:
                return "exhausted"
            if claimed and now - max(claimed) < _RULE_REVIEW_SPACING:
                return "wait"
            self._write(first_empty,
                        {"version": _VERSION, "key": first_empty, "claimed_at": now.isoformat()})
            return "claimed"

    def _stage_once(self, slot: str, intended: dict, conflict: str) -> bool:
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved is not None:
                if _json_bytes(intended) != _json_bytes(saved):
                    raise JournalUnavailable(conflict)
                # A replay may follow a failed directory fsync after rename.
                self._sync_directory()
                return False
            self._write(slot, intended)
        return True

    # ------------------------------------------------- coding-worker receipts
    @staticmethod
    def _worker_slot(request_id: str) -> str:
        match = _WORKER_REQUEST.fullmatch(request_id) if type(request_id) is str else None
        if match is None:
            raise JournalUnavailable("worker-output-key-invalid")
        return "worker-" + match.group(1)

    def record_worker_output_once(self, request_id: str, payload: dict) -> bool:
        """Persist one host-observed worker output. A different second output is a conflict."""
        slot = self._worker_slot(request_id)
        try:
            entry = json.loads(_json_bytes(
                {"version": _VERSION, "key": slot, "state": "observed", "payload": payload}))
        except (TypeError, ValueError, RecursionError):
            raise JournalUnavailable("worker-output-invalid") from None
        if len(_json_bytes(entry)) > _MAX_ENTRY_BYTES:
            raise JournalUnavailable("worker-output-oversized")
        return self._stage_once(slot, entry, "worker-output-conflict")

    def _read_state_payload(self, slot: str, expected_state: str) -> dict | None:
        """Read a canonical journal envelope; callers retain their own payload guards.

        The common storage read does not grant worker publication, CI repair,
        replay permission, or lesson acceptance. Those states remain separate.
        """
        with self._locked():
            saved = self._read_json(slot, canonical=True)
        if saved is None:
            return None
        if (set(saved) != {"version", "key", "state", "payload"} or saved["version"] != _VERSION
                or saved["key"] != slot or saved["state"] != expected_state
                or type(saved["payload"]) is not dict):
            raise JournalUnavailable("journal-entry-corrupt")
        return saved["payload"]

    def read_worker_output(self, request_id: str) -> dict | None:
        return self._read_state_payload(self._worker_slot(request_id), "observed")

    def record_worker_publication_once(self, request_id: str) -> None:
        """Remember that this request's output reached its branch. It grants nothing."""
        slot = self._publication_slot(request_id)
        self._stage_once(slot, {"version": _VERSION, "key": slot, "state": "published"},
                         "worker-publication-conflict")

    def worker_output_was_published(self, request_id: str) -> bool:
        slot = self._publication_slot(request_id)
        with self._locked():
            saved = self._read_json(slot, canonical=True)
        if saved not in (None, {"version": _VERSION, "key": slot, "state": "published"}):
            raise JournalUnavailable("journal-entry-corrupt")
        return saved is not None

    def _publication_slot(self, request_id: str) -> str:
        return "publication-" + self._worker_slot(request_id).removeprefix("worker-")

    # ------------------------------------------- executed CI repair attempts
    def _ci_repair_slot(self, attempt_id: str) -> str:
        if type(attempt_id) is not str or _CI_ATTEMPT.fullmatch(attempt_id) is None:
            raise JournalUnavailable("ci-repair-attempt-invalid")
        identity = f"ckr6-ci-repair\x00{self._task_id}\x00{attempt_id}"
        return "ci-repair-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def record_ci_repair_once(self, attempt_id: str, payload: dict) -> bool:
        """Persist that one verified CI attempt already ran its Scheduler REPAIR stage.

        This is a replay marker so a restarted host does not post another
        failed-repair CKR6 request for the same attempt. It is never a
        publication, launch or retry permission.
        """
        slot = self._ci_repair_slot(attempt_id)
        if (type(payload) is not dict or set(payload) != _CI_REPAIR_KEYS
                or payload["attempt_id"] != attempt_id
                or any(type(payload[key]) is not str for key in _CI_REPAIR_KEYS)):
            raise JournalUnavailable("ci-repair-record-invalid")
        entry = {"version": _VERSION, "key": slot, "state": "executed", "payload": payload}
        return self._stage_once(slot, entry, "ci-repair-record-conflict")

    def read_ci_repair(self, attempt_id: str) -> dict | None:
        payload = self._read_state_payload(self._ci_repair_slot(attempt_id), "executed")
        if payload is None:
            return None
        if set(payload) != _CI_REPAIR_KEYS or payload["attempt_id"] != attempt_id:
            raise JournalUnavailable("journal-entry-corrupt")
        return payload

    def staged_learning_page(self, after: str | None = None, *,
                             limit: int = 128) -> tuple[tuple[str, ...], bool]:
        """Read one bounded ordered page regardless of retained journal size.

        A key inserted below the cursor during a scan is recovered by a
        subsequent sweep from the beginning; a page is not authorization.
        """
        if ((after is not None and (type(after) is not str
                or _LEARNING_KEY.fullmatch(after) is None))
                or type(limit) is not int or not 1 <= limit <= 128):
            raise JournalUnavailable("learning-discovery-page-invalid")

        def candidates(entries):
            for entry in entries:
                match = _LEARNING_FILENAME.fullmatch(entry.name)
                if match is None:
                    if entry.name.startswith("learning-") and entry.name.endswith(".json"):
                        raise JournalUnavailable("learning-stage-corrupt")
                    continue
                # Do not silently skip a malformed stage: it may be pending.
                # A symlink or other non-regular record keeps its key in the
                # stream, and read_staged_learning refuses it (O_NOFOLLOW and
                # a regular-file check), so it stays unresolved on its own
                # without halting discovery of every other key.
                # The protected read still verifies the record's contents.
                key = "ckr6-learning-v1:" + match.group(1)
                if after is None or key > after:
                    yield key

        try:
            with os.scandir(self._dir) as entries:
                # One directory pass with O(limit) memory. Writers publish
                # immutable names atomically and need not wait for this scan.
                selected = heapq.nsmallest(limit + 1, candidates(entries))
            # read_staged_learning checks data and directory durability before
            # the caller can consume a key listed before its staging fsync.
        except OSError:
            raise JournalUnavailable("learning-discovery-unavailable") from None
        return tuple(selected[:limit]), len(selected) > limit

    def staged_learning_keys(self) -> tuple[str, ...]:
        """Discover pending or previously seen keys; never imply write authority.

        A protected recovery caller must reopen each record with
        read_staged_learning and independently verify current evidence and
        authorization. Never treat a truncated directory as an empty queue.
        """
        keys = []
        try:
            with self._locked(), os.scandir(self._dir) as entries:
                for entry in entries:
                    match = _LEARNING_FILENAME.fullmatch(entry.name)
                    if match is None:
                        continue
                    if len(keys) >= _MAX_LEARNING_DISCOVERY_ENTRIES:
                        raise JournalUnavailable("learning-discovery-limit-exceeded")
                    if not entry.is_file(follow_symlinks=False):
                        raise JournalUnavailable("learning-stage-corrupt")
                    keys.append("ckr6-learning-v1:" + match.group(1))
                # A prior process can die after rename but before directory
                # fsync. Keep discovery durable before releasing the snapshot.
                if keys:
                    self._sync_directory()
        except OSError:
            raise JournalUnavailable("learning-discovery-unavailable") from None
        return tuple(sorted(keys))

    def read_staged_learning(self, key: str) -> dict | None:
        """Protected recovery read for the same stable key; never exposed to worker RPC."""
        slot = self._learning_slot(key)
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved is None:
                return None
            if _json_bytes(self._learning_entry(slot, saved.get("payload"))) != _json_bytes(saved):
                raise JournalUnavailable("learning-stage-corrupt")
            self._sync_directory()
            return saved["payload"]

    # -------------------------------------------------------- journal protocol
    def recorded_id(self, issue: int, body: str) -> int | None:
        """Read-only: the comment already recorded for this request, else None."""
        with self._locked():
            entry = self._read(self._key(issue, body))
        if (entry is None or entry["state"] != "recorded" or entry.get("issue") != issue
                or entry.get("body_sha256") != _body_sha256(body)):
            return None
        return int(entry["comment_id"])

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

    def supersede_recorded(self, issue: int, body: str, comment_id: int) -> bool:
        """Release only this task's exact recorded request for re-admission.

        The caller then posts a fresh identical request that supersedes the
        old one on the thread; a pending/uncertain claim is never released.
        """
        if type(issue) is not int or issue < 1 or type(body) is not str or not body:
            return False
        if type(comment_id) is not int or comment_id < 1:
            return False
        key = self._key(issue, body)
        with self._locked():
            entry = self._read(key)
            if (entry is None or entry["state"] != "recorded"
                    or entry.get("task_id") != self._task_id
                    or entry.get("comment_id") != comment_id
                    or entry.get("issue") != issue
                    or entry.get("body_sha256") != _body_sha256(body)):
                return False
            os.unlink(self._path(key))
            self._sync_directory()
            return True

    def owns_request(self, issue: int, body: str, comment_id: int) -> bool:
        """A shared lookup does not transfer coding admission to another task."""
        with self._locked():
            entry = self._read(self._key(issue, body))
            return bool(entry and entry["state"] == "recorded" and entry.get("task_id") == self._task_id
                        and entry.get("comment_id") == comment_id and entry.get("issue") == issue
                        and entry.get("body_sha256") == _body_sha256(body))

    def reserve_startup_worker(self, comment_id: int) -> bool:
        """Burn the one-shot startup launch before spawn, including across restarts."""
        return self._stage_once(f"startup-{comment_id}", {"task": self._task_id}, "startup-worker-conflict")

    def release_startup_worker(self, comment_id: int) -> bool:
        """Release only this task's exact reservation after a pre-spawn refusal.

        The caller must hold its own ``True`` reserve from this call and not
        have attempted spawn; a crashed or launched reservation is never
        released here because later callers only ever see ``False``.
        """
        slot = f"startup-{comment_id}"
        with self._locked():
            saved = self._read_json(slot, canonical=True)
            if saved != {"task": self._task_id}:
                return False
            os.unlink(self._path(slot))
            self._sync_directory()
            return True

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
        optionally followed by the one known host attribution trailer
        (``is_posted_request``), created between the claim minus skew and the
        current time plus skew, is adopted. A claim beyond that upper limit,
        zero matches, or more than one match leaves the claim pending (STOP).
        This never posts.
        """
        from ..ckr6_github_bridge import is_posted_request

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
                if not isinstance(comment, Mapping) or not is_posted_request(comment.get("body"), body):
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
