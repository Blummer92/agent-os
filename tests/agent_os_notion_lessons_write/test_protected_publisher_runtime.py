"""Offline tests for the protected launcher; no external service calls."""
import os
import socket
import tempfile
import unittest
from unittest.mock import patch

import pytest

from scripts.agent_os_notion_lessons_write import learning_journal_ipc as ipc
from scripts.agent_os_notion_lessons_write import protected_publisher as runtime


def key(n):
    return "ckr6-learning-v1:" + format(n, "064x")


class RuntimeTests(unittest.TestCase):
    def test_missing_switch_never_loads_trust_or_provider_credentials(self):
        def forbidden(*_):
            self.fail("default-off must not access provider")
        with patch.dict(os.environ, {}, clear=True), patch.object(runtime, "_git", forbidden):
            self.assertEqual(runtime.run_protected_publisher(
                policy_is_current=forbidden, grant_is_current=forbidden),
                "learning-publication-disabled")

    def test_same_uid_peer_is_refused_before_read(self):
        a, b = socket.socketpair()
        with a, b:
            with self.assertRaises(PermissionError):
                ipc.serve_one(a, publisher_uid=os.geteuid(), journal=None)

    def test_protocol_has_no_mutation_operation(self):
        a, b = socket.socketpair()
        with a, b, patch.object(ipc, "_peer_is"):
            ipc._write(b, {"op": "write", "key": key(1)})
            with self.assertRaisesRegex(ValueError, "operation-invalid"):
                ipc.serve_one(a, publisher_uid=1, journal=None)

    def test_broker_pages_through_protocol(self):
        source = tuple(key(n) for n in range(257))

        class Journal:
            def staged_learning_page(self, after, *, limit):
                remaining = [k for k in source if after is None or k > after]
                return tuple(remaining[:limit]), len(remaining) > limit

        class Reader(ipc.JournalReader):
            def _request(self, value):
                a, b = socket.socketpair()
                with a, b, patch.object(ipc, "_peer_is"):
                    ipc._write(b, value)
                    ipc.serve_one(a, publisher_uid=1, journal=Journal())
                    return ipc._read(b)

        self.assertEqual(Reader("/unused.sock", journal_uid=1).staged_learning_keys(), source)

    def test_repeated_page_fails_closed(self):
        class Reader(ipc.JournalReader):
            def _request(self, value):
                return {"keys": [key(n) for n in range(128)], "has_more": True}

        with self.assertRaisesRegex(ValueError, "keys-unverified"):
            Reader("/unused.sock", journal_uid=1).staged_learning_keys()

    def test_broker_refuses_non_advisory_record(self):
        class Journal:
            def read_staged_learning(self, k):
                return {"publication_authorized": True, "activation_authorized": False}

        a, b = socket.socketpair()
        with a, b, patch.object(ipc, "_peer_is"):
            ipc._write(b, {"op": "read", "key": key(1)})
            with self.assertRaisesRegex(ValueError, "stage-unverified"):
                ipc.serve_one(a, publisher_uid=1, journal=Journal())

    def test_receipt_identity_is_durable_idempotent_and_conflict_fails(self):
        from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

        with tempfile.TemporaryDirectory() as d:
            entry = dict(page_id="page", lesson_id="lesson", revision="rev", source_id="source",
                         request_id="request", content_digest="digest", runtime_head="head")
            journal = FileTaskRequestJournal(d, task_id="learning-receipts")
            self.assertTrue(runtime._receipt_writer(journal)(key(0), entry))
            reopened = FileTaskRequestJournal(d, task_id="learning-receipts")
            self.assertTrue(runtime._receipt_writer(reopened)(key(0), {**entry, "existing": True}))
            with self.assertRaises(JournalUnavailable):
                runtime._receipt_writer(reopened)(key(0), {**entry, "revision": "different"})
            self.assertEqual(reopened.read_staged_learning(key(0))["revision"], "rev")
            saved = reopened.read_staged_learning(key(0))
            self.assertEqual(saved["publication_disposition"], "unspecified")
            self.assertIsNone(saved["write_attempts"])
            self.assertIsNone(saved["recovered_identity"])
            self.assertFalse(saved["write_causality_established"])
            self.assertFalse(saved["publication_authorized"])
            self.assertFalse(saved["activation_authorized"])
            recovered_key = key(1)
            self.assertTrue(runtime._receipt_writer(reopened)(
                recovered_key, {**entry, "existing": True, "write_attempts": 0,
                                "recovered_identity": True}))
            recovered = reopened.read_staged_learning(recovered_key)
            self.assertEqual(recovered["publication_disposition"], "reconciled-existing")
            self.assertEqual(recovered["write_attempts"], 0)
            self.assertTrue(recovered["recovered_identity"])
            # A later re-observation must not overwrite the initial record.
            self.assertTrue(runtime._receipt_writer(reopened)(
                recovered_key, {**entry, "existing": False, "write_attempts": 1}))
            self.assertEqual(reopened.read_staged_learning(recovered_key), recovered)
            persisted_key = key(2)
            self.assertTrue(runtime._receipt_writer(reopened)(
                persisted_key, {**entry, "existing": False, "write_attempts": 1,
                                "recovered_identity": False}))
            persisted = reopened.read_staged_learning(persisted_key)
            self.assertEqual(persisted["publication_disposition"], "observed-persisted")
            self.assertEqual(persisted["write_attempts"], 1)
            self.assertFalse(persisted["recovered_identity"])


def test_peer_credential_check_accepts_exact_distinct_uid_and_rejects_mismatch(monkeypatch):
    """Synthetic SO_PEERCRED contract; real two-UID supervisor remains separate."""
    import socket
    import struct
    from scripts.agent_os_notion_lessons_write import learning_journal_ipc as ipc

    class Socket:
        family = socket.AF_UNIX
        type = socket.SOCK_STREAM

        def __init__(self, uid):
            self.uid = uid
            self.timeouts = []

        def getsockopt(self, level, option, size):
            assert level == socket.SOL_SOCKET
            assert option == socket.SO_PEERCRED
            assert size == struct.calcsize("3i")
            return struct.pack("3i", 123, self.uid, 123)

        def settimeout(self, timeout):
            self.timeouts.append(timeout)

    current = os.geteuid()
    peer_uid = current + 1234
    monkeypatch.setattr(ipc.os, "geteuid", lambda: current)
    if not hasattr(socket, "SO_PEERCRED"):
        pytest.skip("Linux SO_PEERCRED is unavailable")
    valid = Socket(peer_uid)
    ipc._peer_is(valid, peer_uid)
    assert valid.timeouts == [ipc._TIMEOUT]
    for observed in (current, peer_uid + 1):
        invalid = Socket(observed)
        with pytest.raises(PermissionError, match="learning-journal-peer-unverified"):
            ipc._peer_is(invalid, peer_uid)
        assert invalid.timeouts == []

