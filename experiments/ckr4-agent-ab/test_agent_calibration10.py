"""Offline negatives for the real-agent calibration's narrow tool surface."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from run_agent_calibration10 import tool_result, visible_test_source
from select_calibration10 import INDICES, PUBLIC_HINTS, select


class Calibration10ContractTests(unittest.TestCase):
    def test_hidden_test_is_redacted_but_visible_test_remains(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "src.py").write_text("safe = True\n")
            (root / "tests.py").write_text(
                "def test_visible():\n"
                "    assert 1 == 1\n"
                "\n"
                "@mark\n"
                "def test_secret():\n"
                "    assert 9 == 9  # SECRET_EXPECTATION\n"
            )
            task = {
                "source_file": "src.py", "test_file": "tests.py",
                "test_case": "tests.test_module::test_secret",
            }
            masked = visible_test_source(root, task)
            self.assertIn("def test_visible()", masked)
            self.assertNotIn("SECRET_EXPECTATION", masked)
            self.assertNotIn("def test_secret", masked)
            out, done = tool_result(
                {"action": "inspect", "file": "visible_tests", "line": 1},
                task=task, checkout=root, state={"edits": 0, "tests": 0},
            )
            self.assertNotIn("SECRET_EXPECTATION", out)
            self.assertFalse(done)

    def test_exact_bounded_edit_and_arbitrary_command_refusal(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "src.py").write_text("value = False\n")
            task = {"source_file": "src.py", "test_file": "tests.py",
                    "test_case": "tests.test_module::test_hidden"}
            state = {"edits": 0, "tests": 0}
            action = {"action": "edit", "old": "False", "new": "True"}
            response, done = tool_result(action, task=task, checkout=root,
                                         state=state)
            self.assertIn("Applied", response)
            self.assertFalse(done)
            self.assertEqual(state["edits"], 1)
            self.assertEqual((root / "src.py").read_text(), "value = True\n")
            for bad in (
                {"action": "shell", "command": "curl otherhost"},
                {"action": "edit", "old": "True", "new": "False", "path": "/etc/passwd"},
                {"action": "inspect", "file": "../../etc/passwd", "line": 1},
            ):
                result, _ = tool_result(bad, task=task, checkout=root, state=state)
                self.assertTrue(result.startswith("INVALID"), result)
            self.assertEqual((root / "src.py").read_text(), "value = True\n")

    def test_selection_refuses_partial_corpus(self):
        with self.assertRaises(ValueError):
            select({"schema": "agent-os-ckr4-100-qualification/v1",
                    "source_sha": "a" * 40, "status": "qualified",
                    "tasks": [{}] * 99, "model_calls": 0}, "a" * 40)

    def test_calibration_indices_and_hint_count_are_fixed(self):
        self.assertEqual(len(INDICES), 10)
        self.assertEqual(len(set(INDICES)), 10)
        self.assertEqual(len(PUBLIC_HINTS), 10)
        self.assertEqual(sum(x is not None for x in PUBLIC_HINTS), 9)


if __name__ == "__main__":
    unittest.main()
