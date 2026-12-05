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
            os.chmod(path, 0o600)  # Exercise PEM parsing rather than preflight permissions.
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


    def test_deeply_nested_json_is_rejected_by_finite_decoders(self):
        from agent_os_execution_service.ckr6_production.config import CONFIG_ENV, load_config
        from agent_os_execution_service.ckr6_production.github_transport import (
            GitHubRestTransport, GitHubTransportError,
        )
        from agent_os_execution_service.ckr6_production.journal import JournalUnavailable

        # JSON recursion limits differ across runtimes; explicitly inject a
        # decoder recursion failure to verify each finite fail-closed mapping.
        deep = b"[" * 1500 + b"0" + b"]" * 1500
        with TemporaryDirectory() as work:
            path = Path(work) / "config.json"
            path.write_bytes(deep)
            os.chmod(path, 0o600)  # Reach the JSON decoder, not file-permission refusal.
            with patch("json.loads", side_effect=RecursionError("decoder-depth")):
                with self.assertRaisesRegex(ConfigError, "^config-file-unreadable$"):
                    load_config({CONFIG_ENV: str(path)})

            journal = FileTaskRequestJournal(str(Path(work) / "journal"), task_id="qa")
            self.assertEqual(journal.claim(42, "request"), 0)
            (entry,) = (Path(work) / "journal").glob("*.json")
            entry.write_bytes(deep)
            with patch("json.loads", side_effect=RecursionError("decoder-depth")):
                with self.assertRaisesRegex(JournalUnavailable, "^journal-entry-corrupt$"):
                    journal._read(journal._key(42, "request"))

        class DeepResponseClient:
            def request(self, *_args, **_kwargs):
                return SimpleNamespace(status=200, headers={}, body=deep)

        transport = GitHubRestTransport(
            DeepResponseClient(), repository="Blummer92/agent-os", token_source=lambda: "test-token",
        )
        with patch("json.loads", side_effect=RecursionError("decoder-depth")):
            with self.assertRaisesRegex(GitHubTransportError, "^github-response-invalid$"):
                transport.read_issue(42)


    def test_provider_ca_rejects_symlinks_hardlinks_and_untrusted_permissions(self):
        with TemporaryDirectory() as work:
            ca = Path(work) / "ca.pem"
            ca.write_text("not used for TLS in config validation", encoding="ascii")
            os.chmod(ca, 0o600)
            _settings(ca)  # Private owner-controlled regular file is acceptable.
            os.chmod(ca, 0o666)
            with self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$"):
                _settings(ca)
            os.chmod(ca, 0o600)
            link = Path(work) / "linked.pem"
            os.link(ca, link)
            with self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$"):
                _settings(ca)
            link.unlink()
            alias = Path(work) / "alias.pem"
            alias.symlink_to(ca)
            with self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$"):
                _settings(alias)
            alias.unlink()
            os.chmod(work, 0o777)
            with self.assertRaisesRegex(ConfigError, "^config-provider-ca-file-invalid$"):
                _settings(ca)

    def test_mode_file_never_follows_replaced_links_or_blocks_on_fifo(self):
        from ckr_v2_fixtures import write_config
        from agent_os_execution_service.ckr6_production.config import (
            Ckr6Mode, ModeSwitch, load_config,
        )

        with TemporaryDirectory() as work:
            env = write_config(Path(work))
            config = load_config(env)
            switch = ModeSwitch(config)
            mode = Path(work) / "ckr6" / "mode"
            self.assertEqual(switch.current(), Ckr6Mode.ENFORCE)
            os.chmod(mode, 0o666)
            self.assertEqual(switch.current(), Ckr6Mode.OFF)
            with self.assertRaisesRegex(ConfigError, "^config-mode-file-untrusted$"):
                ModeSwitch(config)
            os.chmod(mode, 0o600)
            trusted = mode.with_suffix(".regular")
            trusted.write_text("enforce", encoding="ascii")
            os.chmod(trusted, 0o600)  # A trusted target isolates no-follow enforcement from mode checks.
            mode.unlink()
            mode.symlink_to(trusted)
            self.assertEqual(switch.current(), Ckr6Mode.OFF)
            with self.assertRaisesRegex(ConfigError, "^config-mode-file-untrusted$"):
                ModeSwitch(config)
            mode.unlink()
            os.mkfifo(mode)
            self.assertEqual(switch.current(), Ckr6Mode.OFF)
            with self.assertRaisesRegex(ConfigError, "^config-mode-file-untrusted$"):
                ModeSwitch(config)
