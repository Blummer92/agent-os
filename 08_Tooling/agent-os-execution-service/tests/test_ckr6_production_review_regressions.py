"""Regressions for #4189 startup, reconciliation, and alert expiry."""

import json
import os
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from agent_os_execution_service.ckr6_production.config import PROVIDER_CREDENTIAL_ENV, ConfigError, _provider
from agent_os_execution_service.ckr6_production.factory import _provider_backend
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.observability import AlertEvaluator, AlertRule


def _settings(ca_file):
    return _provider({"base_url": "https://provider.example", "wire": "agent-os-v1", "ca_file": str(ca_file)})


class ReviewRegressions(unittest.TestCase):
    def test_unusable_ca_paths_are_refused(self):
        for shape in ("missing", "directory", "unreadable"):
            with self.subTest(shape=shape), TemporaryDirectory() as work:
                path = Path(work) / "ca.pem"
                if shape == "directory":
                    path.mkdir()
                if shape == "unreadable":
                    path.touch()
                check = os.access
                with patch.object(os, "access", side_effect=lambda p, mode: (
                    False if shape == "unreadable" and p == str(path) else check(p, mode)
                )), self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$"):
                    _settings(path)

    def test_invalid_pem_does_not_leak_startup_exception(self):
        with TemporaryDirectory() as work:
            path = Path(work) / "ca.pem"
            path.write_text("not a CA certificate", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$") as exc:
                _provider_backend(SimpleNamespace(provider=_settings(path)), {PROVIDER_CREDENTIAL_ENV: "test-only"})
            self.assertNotIn(str(path), str(exc.exception))

    def test_valid_ca_retains_hostname_and_certificate_checks(self):
        from ckr6_tls_server import CA_FILE

        backend = _provider_backend(SimpleNamespace(provider=_settings(CA_FILE)), {PROVIDER_CREDENTIAL_ENV: "test-only"})
        self.assertTrue(backend._context.check_hostname)
        self.assertEqual(backend._context.verify_mode, ssl.CERT_REQUIRED)

    def test_unusable_pending_timestamp_cannot_reconcile_or_reopen_claim(self):
        utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for claimed_at in (None, "invalid", "2026-01-01T00:00:00", "0001-01-01T00:00:00+00:00"):
            with self.subTest(claimed_at=claimed_at), TemporaryDirectory() as work:
                directory = Path(work) / "journal"
                journal = FileTaskRequestJournal(str(directory), task_id="qa", clock=lambda: utc)
                self.assertEqual(journal.claim(4026, "request"), 0)
                (path,) = directory.glob("*.json")
                entry = json.loads(path.read_text(encoding="utf-8"))
                if claimed_at is None:
                    del entry["claimed_at"]
                else:
                    entry["claimed_at"] = claimed_at
                path.write_text(json.dumps(entry), encoding="utf-8")
                comments = [{"id": 17, "body": "request", "created_at": utc.isoformat()}]
                self.assertIsNone(journal.reconcile(4026, "request", comments, is_trusted_request=lambda _: True,
                                                    max_clock_skew_seconds=60))
                self.assertEqual(journal.state(4026, "request"), "pending")
                self.assertIsNone(journal.claim(4026, "request"))

    def test_valid_pending_claim_adopts_once(self):
        utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with TemporaryDirectory() as work:
            directory = str(Path(work) / "journal")
            journal = FileTaskRequestJournal(directory, task_id="qa", clock=lambda: utc)
            self.assertEqual(journal.claim(4026, "request"), 0)
            comments = [{"id": 17, "body": "request", "created_at": utc.isoformat()}]
            self.assertEqual(journal.reconcile(4026, "request", comments, is_trusted_request=lambda _: True,
                                              max_clock_skew_seconds=60), 17)
            restarted = FileTaskRequestJournal(directory, task_id="qa", clock=lambda: utc)
            self.assertEqual(restarted.claim(4026, "request"), 17)

    def test_sliding_alert_expires_when_idle_or_recording_other_reasons_and_rearms(self):
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        evaluator = AlertEvaluator([AlertRule("test", frozenset({"stall"}), 2, 60)], clock=lambda: now[0])
        evaluator.record("stall", denied=True)
        self.assertEqual(evaluator.firing, set())
        evaluator.record("stall", denied=True)
        self.assertEqual(evaluator.firing, {"test"})
        now[0] += timedelta(seconds=60)
        self.assertEqual(evaluator.firing, {"test"})
        now[0] += timedelta(seconds=1)
        self.assertEqual(evaluator.firing, set())
        evaluator.record("unrelated", denied=False)
        evaluator.record("stall", denied=True)
        self.assertEqual(evaluator.firing, set())
        evaluator.record("stall", denied=True)
        self.assertEqual(evaluator.firing, {"test"})
        now[0] += timedelta(seconds=61)
        evaluator.record("unrelated", denied=True)
        self.assertEqual(evaluator.firing, set())
