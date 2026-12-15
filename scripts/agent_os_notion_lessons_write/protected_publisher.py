"""Protected startup/drain adapter for one existing Notion create lane.

Call from the protected supervisor with the independently authenticated policy
and assignment providers. The worker process must never import or invoke this
launcher. Nothing in this module registers or enables a deployment.
"""
from __future__ import annotations

import fcntl
import json
import os
import stat
import time
from contextlib import contextmanager
from copy import deepcopy
from uuid import uuid4

from .admission import _get
from .auto_publish import _git, _main_sha, _read_manifest, _manifest, reviewed_entry_digest
from .learning_connection import (
    _EVENT, consume_protected_event, consume_protected_novel_event,
    load_protected_publication_config,
)
from .learning_journal_ipc import JournalReader, MAX_JOURNAL_KEYS, MAX_KEYS
from .live import LessonsReadback, LiveLessonsClient


def _main_protected():
    # The bound source comes from the one publisher identity contract.
    from ..agent_os_required_check import (
        AUTHORITATIVE_PUBLISHER, AUTHORITATIVE_STATUS_CONTEXT, publisher_is_configured,
    )

    branch = _get("/branches/main")
    rules = _get("/rulesets/19123362")
    checks = [r.get("parameters", {}).get("required_status_checks") for r in rules.get("rules", [])
              if r.get("type") == "required_status_checks"]
    # Extra required checks (for example the App candidate during migration)
    # only add requirements; the authoritative context must appear exactly
    # once and be bound to the contract's source.
    bound = [check for group in checks if isinstance(group, list) for check in group
             if isinstance(check, dict) and check.get("context") == AUTHORITATIVE_STATUS_CONTEXT]
    return (branch.get("name") == "main" and branch.get("protected") is True
            and _get("").get("default_branch") == "main" and rules.get("id") == 19123362
            and rules.get("target") == "branch" and rules.get("enforcement") == "active"
            and rules.get("conditions", {}).get("ref_name") == {"include": ["~DEFAULT_BRANCH"], "exclude": []}
            and len(checks) == 1 and isinstance(checks[0], list)
            and bound == [{"context": AUTHORITATIVE_STATUS_CONTEXT,
                           "integration_id": AUTHORITATIVE_PUBLISHER.integration_id}]
            and publisher_is_configured(AUTHORITATIVE_PUBLISHER))


def _receipt_writer(journal):
    """Persist first verified disposition; replay confirms immutable identity."""
    from agent_os_execution_service.ckr6_production.journal import JournalUnavailable

    fields = ("page_id", "lesson_id", "revision", "source_id", "request_id",
              "content_digest", "runtime_head")

    def record(event_key, receipt):
        if type(receipt) is not dict:
            raise JournalUnavailable("learning-receipt-invalid")
        try:
            identity = {name: receipt[name] for name in fields}
        except KeyError:
            raise JournalUnavailable("learning-receipt-invalid") from None
        identity.update(write_causality_established=False,
                        publication_authorized=False, activation_authorized=False)
        existing = receipt.get("existing")
        attempts = receipt.get("write_attempts")
        recovered = receipt.get("recovered_identity")
        if (existing is not None and type(existing) is not bool
                or attempts is not None and (type(attempts) is not int or attempts not in (0, 1))
                or recovered is not None and type(recovered) is not bool
                or existing is True and attempts not in (None, 0)
                or existing is False and attempts not in (None, 1)):
            raise JournalUnavailable("learning-receipt-disposition-invalid")
        first = {**identity,
                 "publication_disposition": (
                     "reconciled-existing" if existing is True else
                     "observed-persisted" if existing is False else "unspecified"),
                 "write_attempts": attempts, "recovered_identity": recovered}

        def identical(saved):
            return (type(saved) is dict
                    and all(saved.get(name) == value for name, value in identity.items()))
        prior = journal.read_staged_learning(event_key)
        if prior is not None:
            if not identical(prior):
                raise JournalUnavailable("learning-receipt-identity-conflict")
            return True
        try:
            journal.stage_learning_once(event_key, first)
        except JournalUnavailable:
            prior = journal.read_staged_learning(event_key)
            if not identical(prior):
                raise
            return True
        return journal.read_staged_learning(event_key) == first

    return record


_CURSOR_FILE = ".learning-recovery-cursor.json"
_CURSOR_LOCK = ".learning-recovery.lock"
_PAGE_BUDGET_SECONDS = 45


@contextmanager
def _recovery_lock(directory):
    """Serialize separate publisher processes without introducing a queue."""
    fd = os.open(os.path.join(directory, _CURSOR_LOCK),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise PermissionError("learning-recovery-lock-untrusted")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _read_cursor(directory):
    path = os.path.join(directory, _CURSOR_FILE)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, False
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 256):
            raise ValueError("learning-recovery-cursor-untrusted")
        raw = os.read(fd, 257)
    finally:
        os.close(fd)
    try:
        record = json.loads(raw)
        if (type(record) is not dict or set(record) != {"version", "after", "unresolved"}
                or type(record["version"]) is not int or record["version"] != 1
                or type(record["unresolved"]) is not bool
                or (record["after"] is None and record["unresolved"])
                or (record["after"] is not None and
                    (type(record["after"]) is not str
                     or _EVENT.fullmatch(record["after"]) is None))
                or raw != json.dumps(record, sort_keys=True, separators=(",", ":")).encode()):
            raise ValueError("learning-recovery-cursor-untrusted")
    except (TypeError, ValueError, UnicodeDecodeError):
        raise ValueError("learning-recovery-cursor-untrusted") from None
    return record["after"], record["unresolved"]


def _save_cursor(directory, after, unresolved):
    raw = json.dumps({"version": 1, "after": after, "unresolved": unresolved},
                     sort_keys=True, separators=(",", ":")).encode()
    destination = os.path.join(directory, _CURSOR_FILE)
    tmp = os.path.join(directory, "." + uuid4().hex + ".cursor.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, destination)
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def run_protected_publisher(*, policy_is_current, grant_is_current, window=0,
                            read_novel_qualification=None,
                            novel_policy_is_current=None,
                            novel_grant_is_current=None):
    """Run a bounded page, advancing a durable cursor across retained history.

    This is a *cooperative* processing budget, not a hard in-flight timeout.
    The supervisor must enforce the independent hard process deadline. Each
    invocation checkpoints its attempted prefix and a completed sweep rewinds
    for late keys.
    """
    switch = os.environ.get("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    if switch == "false":
        return "learning-publication-disabled"
    novel_switch = os.environ.get("AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED", "false")
    if novel_switch not in ("false", "true"):
        return "learning-publication-blocked"
    novel_enabled = novel_switch == "true"
    try:
        if (switch != "true" or not callable(policy_is_current) or not callable(grant_is_current)
                or (novel_enabled and not all(callable(port) for port in (
                    read_novel_qualification, novel_policy_is_current,
                    novel_grant_is_current)))
                or type(window) is not int or not 0 <= window < MAX_JOURNAL_KEYS // MAX_KEYS):
            return "learning-publication-blocked"
        config = load_protected_publication_config(os.environ)
        checkout = _git("rev-parse", "--verify", "HEAD")
        clean = _git("status", "--porcelain", "--untracked-files=all")
        if (checkout.returncode != 0 or clean.returncode != 0 or clean.stdout
                or checkout.stdout.decode("ascii").strip() != config.main_sha
                or _main_sha() != config.main_sha or not _main_protected()
                or policy_is_current(config.policy_revision, config.source_id) is not True):
            return "learning-publication-blocked"
        token = os.environ.get("AGENT_OS_LEARNING_READBACK_TOKEN", "").strip()
        if not token or token == os.environ.get("NOTION_TOKEN", "").strip():
            return "learning-independent-reader-unavailable"
        reservation_token = os.environ.get("AGENT_OS_LEARNING_RESERVATION_TOKEN", "").strip()
        if not reservation_token:
            return "learning-reservation-credential-unavailable"

        from agent_os_execution_service.ckr6_production.journal import (
            FileTaskRequestJournal, JournalUnavailable,
        )
        from agent_os_notion_binding import read_adapter_factory_for_token

        journal = JournalReader(os.environ["AGENT_OS_LEARNING_JOURNAL_SOCKET"],
                                journal_uid=int(os.environ["AGENT_OS_LEARNING_JOURNAL_UID"]))
        receipt_directory = os.path.abspath(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"])
        receipts = FileTaskRequestJournal(receipt_directory, task_id="learning-receipts")
        record = _receipt_writer(receipts)

        readback_factory = read_adapter_factory_for_token(token)

        def reader(_request_id):
            return LessonsReadback(config.source_id, adapter_factory=readback_factory)

        def client_factory(request_id, draft):
            from .admission import WriteBlocked
            from .catalog import lesson_for
            from .live import ProtectedNovelLessonsClient
            from .writer import _check_schema

            independent = reader(request_id)
            if independent.verify_binding() != config.source_id:
                raise WriteBlocked("canonical-lessons-destination-mismatch")
            _check_schema(independent.schema(), config.source_id,
                          lesson_for(request_id) if draft is None else draft)
            credentials = dict(reservation_token=reservation_token, reservation_sha=config.main_sha)
            if draft is None:
                return LiveLessonsClient(request_id, **credentials)
            return ProtectedNovelLessonsClient(request_id, draft, **credentials)

        def read_protected_sources(head):
            paths = (
                "scripts/agent_os_notion_lessons_write/catalog.py",
                "scripts/agent_os_notion_lessons_write/relevance_qualification.py",
            )
            sources = []
            for path in paths:
                result = _git("show", head + ":" + path)
                if result.returncode != 0:
                    raise ValueError("novel-review-source-unavailable")
                sources.append(result.stdout.decode("utf-8"))
            return {"catalog_source": sources[0],
                    "relevance_source": sources[1],
                    "manifest_bytes": _read_manifest(head)}

        def recover(key):
            try:
                if receipts.read_staged_learning(key) is not None:
                    return True
                stage = deepcopy(journal.read_staged_learning(key))
                if type(stage) is not dict:
                    return False
                outcome = stage.get("outcome")
                proposal = outcome.get("lesson_proposal") if type(outcome) is dict else None
                if (type(proposal) is not dict
                        or type(proposal.get("catalog_entry_draft")) is not dict):
                    return False
                digest = reviewed_entry_digest(proposal["catalog_entry_draft"])
                reviewed = _manifest(_read_manifest(config.main_sha))
                # Never fall back to a novel POST after a reviewed attempt,
                # even when the reviewed receipt is lost or uncertain.
                enrolled = digest in reviewed.values()
            except Exception:
                return False
            def read_selected(event_key):
                # The route was selected from the first detached journal read.
                # Refuse any changed record before either consumer creates a client.
                if event_key != key:
                    return None
                selected = journal.read_staged_learning(key)
                return selected if selected == stage else None

            if enrolled:
                return consume_protected_event(
                    config, key, read_staged=read_selected,
                    current_main=_main_sha, main_is_protected=_main_protected,
                    policy_is_current=policy_is_current,
                    grant_is_current=grant_is_current,
                    read_reviewed_manifest=_read_manifest,
                    client_factory=client_factory, reader_factory=reader,
                    record_verified=record,
                ) in ("learning-publication-verified", "learning-existing-lesson-verified")
            if not novel_enabled:
                return False
            return consume_protected_novel_event(
                config, key, read_staged=read_selected,
                read_qualification=read_novel_qualification,
                read_protected_sources=read_protected_sources,
                current_main=_main_sha, main_is_protected=_main_protected,
                policy_is_current=policy_is_current,
                novel_policy_is_current=novel_policy_is_current,
                novel_grant_is_current=novel_grant_is_current,
                client_factory=client_factory, reader_factory=reader,
                record_verified=record,
            ) in ("learning-publication-verified", "learning-existing-lesson-verified")

        # Serialize checkpoint updates in the private receipts directory.
        # An overlapping wake returns without touching events or the cursor.
        with _recovery_lock(receipt_directory):
            after, unresolved = _read_cursor(receipt_directory)
            # Include broker pagination in the cooperative processing budget.
            # A timed-out page cannot justify starting even the first event.
            deadline = time.monotonic() + _PAGE_BUDGET_SECONDS
            keys, more = journal.staged_learning_page(after)
            attempted = 0
            for key in keys:
                if time.monotonic() >= deadline:
                    more = True
                    break
                attempted += 1
                if not recover(key):
                    unresolved = True
                after = key
            if keys and not attempted:
                # Listing alone used the whole budget. Leave the cursor as it
                # was and report a stall: a window that attempted nothing is
                # not complete, and repeating it would make no progress.
                return "learning-recovery-budget-exhausted"

            # Advance past attempted keys even if uncertain. Carry that fact
            # through the sweep, then rewind to revisit uncertain and late keys.
            _save_cursor(receipt_directory, after if more else None, unresolved if more else False)
            if unresolved:
                return "learning-publication-unconfirmed"
            return "learning-recovery-window-complete" if more else "learning-recovery-scan-complete"
    except Exception:
        return "learning-publication-unconfirmed"
