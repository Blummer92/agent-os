"""Behavioral regression for checksum-pinned experimental overlay (not a production CKR2 test)."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch as mock_patch

SCRIPT = Path(__file__).with_name("ckr2_focused_pilot_overlay.py")
SPEC = importlib.util.spec_from_file_location("ckr2_focused_pilot_overlay", SCRIPT)
overlay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(overlay)

BASE_PROTOCOL = """def coding_case(name):
    issue = 'synthetic'
    return {'body':{'task_reference':issue,'specialized_knowledge_required':True,'value':name}}
"""
BASE_MINI = (
    "import re\n"
    "def validate_help(help_):\n"
    + overlay.CLI_OLD + "\n"
    "        pass\n"
)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class FrozenOverlayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "coding_suite").mkdir()
        self.protocol = self.root / "protocol_pilot.py"
        self.mini = self.root / "coding_suite" / "pilot_ab.py"
        self.protocol.write_text(BASE_PROTOCOL)
        self.mini.write_text(BASE_MINI)

    def call(self):
        with mock_patch.object(overlay, "ORIGINAL_SHA256", digest(self.protocol.read_bytes())), \
             mock_patch.object(overlay, "ORIGINAL_MINI_AB_SHA256", digest(self.mini.read_bytes())):
            overlay.patch(self.root)

    def test_positive_patch_and_hash_reports_have_real_lines(self):
        self.call()
        changed_protocol = self.protocol.read_text()
        changed_mini = self.mini.read_text()
        self.assertIn("fixture_task_reference(issue, name)", changed_protocol)
        self.assertIn("plain_help", changed_mini)
        self.assertNotIn("'task_reference':issue,", changed_protocol)
        self.assertNotIn(overlay.CLI_OLD, changed_mini)
        compile(changed_protocol, "protocol_pilot.py", "exec")
        compile(changed_mini, "pilot_ab.py", "exec")
        for report in [self.root / "PATCHED_PROTOCOL_SHA256.txt", self.root / "PATCHED_MINI_CLI_SHA256.txt"]:
            data = report.read_text()
            self.assertNotIn("\\n", data)
            self.assertTrue(data.endswith("\n"))
            fields = dict(line.split("=", 1) for line in data.splitlines())
            self.assertEqual(len(fields["baseline_sha256"]), 64)
            self.assertEqual(len(fields["patched_sha256"]), 64)
            self.assertEqual(len(fields), 4 if "PROTOCOL" in report.name else 3)
        self.assertEqual(digest(self.protocol.read_bytes()), dict(line.split("=", 1) for line in (self.root / "PATCHED_PROTOCOL_SHA256.txt").read_text().splitlines())["patched_sha256"])
        self.assertEqual(digest(self.mini.read_bytes()), dict(line.split("=", 1) for line in (self.root / "PATCHED_MINI_CLI_SHA256.txt").read_text().splitlines())["patched_sha256"])

    def test_second_checksum_refusal_changes_nothing(self):
        prior = self.protocol.read_bytes()
        mini_prior = self.mini.read_bytes()
        with mock_patch.object(overlay, "ORIGINAL_SHA256", digest(prior)), \
             mock_patch.object(overlay, "ORIGINAL_MINI_AB_SHA256", "0" * 64):
            with self.assertRaises(SystemExit):
                overlay.patch(self.root)
        self.assertEqual(self.protocol.read_bytes(), prior)
        self.assertEqual(self.mini.read_bytes(), mini_prior)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())
        self.assertFalse((self.root / "PATCHED_MINI_CLI_SHA256.txt").exists())

    def test_first_checksum_refusal_changes_nothing(self):
        prior = self.protocol.read_bytes()
        with mock_patch.object(overlay, "ORIGINAL_SHA256", "0" * 64):
            with self.assertRaises(SystemExit):
                overlay.patch(self.root)
        self.assertEqual(self.protocol.read_bytes(), prior)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())

    def test_missing_second_anchor_changes_nothing(self):
        self.mini.write_text("import re\ndef f():\n    return 1\n")
        prior = self.protocol.read_bytes()
        with self.assertRaises(SystemExit):
            self.call()
        self.assertEqual(self.protocol.read_bytes(), prior)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())

    def test_missing_first_anchor_changes_nothing(self):
        self.protocol.write_text("def coding_case(name):\n    return {'x': name}\n")
        prior = self.mini.read_bytes()
        with self.assertRaises(SystemExit):
            self.call()
        self.assertEqual(self.mini.read_bytes(), prior)
        self.assertFalse((self.root / "PATCHED_MINI_CLI_SHA256.txt").exists())

    def test_invalid_second_compilation_changes_nothing(self):
        self.mini.write_text(BASE_MINI + "\ndef broken(:\n")
        prior = self.protocol.read_bytes()
        with self.assertRaises(SyntaxError):
            self.call()
        self.assertEqual(self.protocol.read_bytes(), prior)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())

    def test_invalid_first_compilation_changes_nothing(self):
        self.protocol.write_text(BASE_PROTOCOL + "\ndef broken(:\n")
        prior = self.mini.read_bytes()
        with self.assertRaises(SyntaxError):
            self.call()
        self.assertEqual(self.mini.read_bytes(), prior)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())

    def test_repeated_patch_refuses_without_side_effects(self):
        self.call()
        saved = {p: p.read_bytes() for p in [self.protocol, self.mini, self.root / "PATCHED_PROTOCOL_SHA256.txt", self.root / "PATCHED_MINI_CLI_SHA256.txt"]}
        with self.assertRaises(SystemExit):
            overlay.patch(self.root)
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})

    def test_second_commit_failure_restores_all_targets_and_manifests(self):
        # No cross-file atomic rename exists; rollback must restore committed entries.
        original_protocol, original_mini = self.protocol.read_bytes(), self.mini.read_bytes()
        original_mode = self.protocol.stat().st_mode & 0o777
        real_replace = overlay.__dict__.get("os").replace
        calls = 0
        def fail_once(src, dst):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated second-file replacement failure")
            return real_replace(src, dst)
        with mock_patch.object(overlay.os, "replace", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.call()
        self.assertEqual(self.protocol.read_bytes(), original_protocol)
        self.assertEqual(self.mini.read_bytes(), original_mini)
        self.assertEqual(self.protocol.stat().st_mode & 0o777, original_mode)
        self.assertFalse((self.root / "PATCHED_PROTOCOL_SHA256.txt").exists())
        self.assertFalse((self.root / "PATCHED_MINI_CLI_SHA256.txt").exists())


if __name__ == "__main__":
    unittest.main()
