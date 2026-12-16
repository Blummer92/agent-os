"""Guard coverage found missing by the full-component mutation campaign (PR #4276).

Each test removes nothing; it asserts a protected guard fires on its own, with
no help from a redundant downstream layer, and that no provider side effect
occurs. The mutation IDs (M01...) refer to the campaign matrix in the PR report.
"""
from copy import deepcopy
import json
import os
import socket
import struct
from pathlib import Path

import pytest

from scripts.agent_os_notion_lessons_write import learning_journal_ipc as ipc
from scripts.agent_os_notion_lessons_write import protected_publisher as runtime
from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest
from tests.agent_os_notion_lessons_write.test_auto_publish import BASE, KEY
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import repo  # noqa: F401
from tests.agent_os_notion_lessons_write.test_auto_publish_integrity import (
    DraftClient, _staged_create,
)
from tests.agent_os_notion_lessons_write.test_protected_journal_recovery import journal
from tests.agent_os_notion_lessons_write.test_protected_publisher_repair import EVENT, protected, providers, publish  # noqa: F401
from tests.agent_os_notion_lessons_write.test_protected_publisher_runtime import key
from tests.agent_os_notion_lessons_write.test_learning_connection import stage


@pytest.fixture
def spy(monkeypatch):
    """Record every event the publisher hands to the provider-facing consumer."""
    handed = []
    monkeypatch.setattr(runtime, "consume_protected_novel_event",
                        lambda config, event_key, **ports: handed.append(event_key)
                        or "learning-publication-verified")
    return handed


# M01 -- the independent readback credential must differ from the writer credential.
def test_readback_credential_equal_to_writer_or_missing_is_refused(protected, monkeypatch, spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setenv("AGENT_OS_LEARNING_READBACK_TOKEN", os.environ["NOTION_TOKEN"])
    assert publish() == "learning-independent-reader-unavailable"
    monkeypatch.delenv("AGENT_OS_LEARNING_READBACK_TOKEN")
    assert publish() == "learning-independent-reader-unavailable"
    assert spy == [] and transport.counts() == (0, 0)


# M04 -- effective main protection is checked before any event is read.
def test_unprotected_main_blocks_before_any_event(protected, monkeypatch, spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setattr(runtime, "_main_protected", lambda: False)
    assert publish() == "learning-publication-blocked"
    assert spy == [] and transport.counts() == (0, 0)


# M05 -- a modified runtime checkout (untracked file) is refused.
def test_dirty_runtime_checkout_blocks_before_any_event(protected, spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    Path("tampered-runtime.py").write_text("print('not reviewed')\n")
    assert publish() == "learning-publication-blocked"
    assert spy == [] and transport.counts() == (0, 0)


# M06 -- the checkout HEAD must equal the pinned main SHA even when GitHub's main agrees with the pin.
def test_checkout_head_not_the_pinned_main_blocks(protected, monkeypatch, spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setenv("AGENT_OS_LEARNING_MAIN_SHA", BASE)
    monkeypatch.setattr(runtime, "_main_sha", lambda: BASE)  # remote and pin agree; checkout does not
    assert publish() == "learning-publication-blocked"
    assert spy == [] and transport.counts() == (0, 0)


def fake_peer(uid):
    class Socket:
        family, type = socket.AF_UNIX, socket.SOCK_STREAM

        def getsockopt(self, *_):
            return struct.pack("3i", 1, uid, 1)

        def settimeout(self, _):
            pass
    return Socket()


# M13 -- a peer running as the verifier's own UID is refused. Patch the euid to a
# non-root value so the check is not masked by the separate `uid <= 0` rule.
def test_same_nonroot_uid_peer_is_refused(monkeypatch):
    monkeypatch.setattr(ipc.os, "geteuid", lambda: 4242)
    with pytest.raises(PermissionError, match="learning-journal-peer-unverified"):
        ipc._peer_is(fake_peer(4242), 4242)
    ipc._peer_is(fake_peer(4343), 4343)  # distinct service UID is accepted


# M15/M16 -- the reader re-validates a page itself; it never trusts the broker.
@pytest.mark.parametrize("keys, after", [
    ([key(2), key(1)], None),   # unsorted
    ([key(1), key(1)], None),   # duplicate
    ([key(1)], key(1)),         # cursor does not advance
    ([key(1)], key(2)),         # cursor regresses
])
def test_reader_refuses_unordered_duplicate_or_regressing_page(monkeypatch, keys, after):
    reader = ipc.JournalReader("/run/agent-os/b.sock", journal_uid=4343)
    monkeypatch.setattr(reader, "_request", lambda value: {"keys": keys, "has_more": False})
    with pytest.raises(ValueError, match="learning-journal-keys-unverified"):
        reader.staged_learning_page(after)


@pytest.fixture
def client_spy(monkeypatch):
    built = []
    real = runtime.ProtectedNovelLessonsClient
    monkeypatch.setattr(runtime, "ProtectedNovelLessonsClient",
                        lambda *a, **kw: built.append(a) or real(*a, **kw))
    return built


# M17 -- a staged record that changes between the two protected reads never reaches a client.
def test_record_changed_between_reads_never_builds_a_client(protected, monkeypatch, client_spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    real = log.read_staged_learning
    reads = []

    def changing(event_key):
        reads.append(event_key)
        saved = real(event_key)
        if len(reads) >= 2 and saved is not None:
            saved = deepcopy(saved)
            saved["pr_number"] += 1
        return saved

    monkeypatch.setattr(log, "read_staged_learning", changing)
    publish()
    assert client_spy == [] and transport.counts() == (0, 0)


# M18 -- revocation of the create policy at the grant boundary stops the create.
def test_policy_revoked_at_grant_boundary_blocks_before_reservation(protected):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    calls = []

    def policy(*_):
        calls.append(1)
        return len(calls) < 3  # preflight and consumer pass; the grant boundary is revoked

    runtime.run_protected_publisher(**{**providers(), "policy_is_current": policy})
    assert len(calls) >= 3
    assert transport.counts() == (0, 0)
    assert receipts.read_staged_learning(EVENT) is None


# M19 -- content the owner enrolled (here twice, ambiguously) never builds a client.
def test_ambiguous_reviewed_digest_never_builds_a_client(protected, monkeypatch, client_spy):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    pinned = reviewed_entry_digest(payload["outcome"]["lesson_proposal"]["catalog_entry_draft"])
    twin = KEY + "-twin"
    ambiguous = json.dumps({"version": 2, "request_ids": sorted([KEY, twin]),
                            "entry_sha256": {KEY: pinned, twin: pinned}}).encode()
    monkeypatch.setattr(runtime, "_read_manifest", lambda head: ambiguous)
    publish()
    assert client_spy == [] and transport.counts() == (0, 0)


# M21 -- main moving after the first admission is caught at the mutation-boundary recheck.
def test_main_moving_after_admission_blocks_at_recheck():
    client = DraftClient()
    reads = []

    def moving_main():
        reads.append(1)
        return "a" * 40 if len(reads) == 1 else "c" * 40

    assert _staged_create(client, current_main=moving_main) == "learning-publication-blocked"
    assert client.calls == []


# M22 -- only the boolean True is a grant; a truthy or missing provider result is not.
@pytest.mark.parametrize("forged", [None, 1, "yes", [True]])
def test_non_boolean_grant_result_is_not_a_grant(forged):
    client = DraftClient()
    assert _staged_create(client, grant=lambda *_: forged) == "learning-publication-blocked"
    assert client.calls == []


# M31 -- a valid record copied under another key's name is rejected on read.
def test_valid_record_under_another_keys_name_is_rejected(tmp_path):
    from agent_os_execution_service.ckr6_production.journal import JournalUnavailable
    log = journal(tmp_path)
    for n in (1, 2):
        log.stage_learning_once(key(n), stage())
    first = tmp_path / ("learning-" + key(1).split(":")[1] + ".json")
    second = tmp_path / ("learning-" + key(2).split(":")[1] + ".json")
    second.write_bytes(first.read_bytes())  # a different event's authentic bytes
    with pytest.raises(JournalUnavailable):
        log.read_staged_learning(key(2))
    assert log.read_staged_learning(key(1)) is not None
