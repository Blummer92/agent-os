"""Ten focused regression tests inspired by coding(0)'s zero-edit 9B failure.

Each assertion tests a different observable tool, privacy, applicability,
or transport property; no live model is required for these infrastructure
contracts. Real ten-task model repair remains a separate hosted job.
"""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from run_agent_calibration10 import visible_test_source
from run_agent_calibration10_v2 import (
    NATIVE_TOOLS, MODEL, canonical_action, execute_tool, inference, source_preview
)
from select_calibration10 import INDICES
from select_calibration10_v2 import REVIEWED_HINTS, select


def fake_task():
    return {
        "source_file": "source.py", "test_file": "tests.py",
        "test_case": "tests.test_module::test_private_regression",
    }


def native(name, arguments):
    return {
        "tool_calls": [{
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }]
    }


class FakeHttp:
    def __init__(self, data: dict):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n):
        return json.dumps(self.data).encode()


class ImprovedTenTests(unittest.TestCase):
    def test_01_native_tools_have_five_narrow_functions_with_no_path_arguments(self):
        self.assertEqual({x["function"]["name"] for x in NATIVE_TOOLS}, {
            "inspect_source", "inspect_visible_tests", "apply_edit",
            "run_visible_tests", "finish",
        })
        self.assertTrue(all(
            "file" not in x["function"]["parameters"]["properties"]
            and "path" not in x["function"]["parameters"]["properties"]
            for x in NATIVE_TOOLS
        ))

    def test_02_ollama_native_request_does_not_suppress_tools_with_json_format(self):
        captured = {}
        response = {"message": native("inspect_source", {"line": 78}),
                    "prompt_eval_count": 20, "eval_count": 9}
        def urlopen_fake(request, timeout):
            captured.update(json.loads(request.data.decode()))
            return FakeHttp(response)
        with patch("run_agent_calibration10_v2.urlopen", side_effect=urlopen_fake):
            message, usage = inference([{"role": "user", "content": "inspect"}])
        self.assertNotIn("format", captured)
        self.assertEqual(captured["model"], MODEL)
        self.assertEqual(len(captured["tools"]), 5)
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "inspect_source")
        self.assertEqual(usage["eval_count"], 9)

    def test_03_native_inspection_line_number_accepted(self):
        action, mode, reason = canonical_action(
            native("inspect_source", {"line": 69}), fake_task())
        self.assertEqual((mode, reason), ("native", "ok"))
        self.assertEqual(action, {
            "name": "inspect_source", "arguments": {"line": 69},
        })

    def test_04_native_exact_edit_arguments_accepted_as_stringified_json(self):
        action, mode, reason = canonical_action(
            native("apply_edit", '{"old":"sort_keys=False","new":"sort_keys=True"}'),
            fake_task())
        self.assertEqual(reason, "ok")
        self.assertEqual(action["arguments"]["new"], "sort_keys=True")

    def test_05_more_than_one_tool_call_is_rejected_before_execution(self):
        message = native("inspect_source", {"line": 1})
        message["tool_calls"].append(native("apply_edit", {
            "old": "bad", "new": "good"})["tool_calls"][0])
        action, mode, reason = canonical_action(message, fake_task())
        self.assertIsNone(action)
        self.assertEqual(reason, "multiple-tool-calls")

    def test_06_shell_or_extra_tool_fields_never_execute(self):
        for message in (
            native("shell", {"command": "curl example.com"}),
            native("inspect_source", {"line": 1, "path": "../../private"}),
            native("run_visible_tests", {"command": "bash -c whoami"}),
        ):
            action, _, reason = canonical_action(message, fake_task())
            self.assertIsNone(action, reason)

    def test_07_json_fallback_accepts_exact_file_alias_only(self):
        task = fake_task()
        good = {"action": "inspect", "file": task["source_file"], "line": 1}
        action, mode, reason = canonical_action({"content": json.dumps(good)}, task)
        self.assertEqual((mode, reason), ("json-fallback", "ok"))
        self.assertEqual(action["name"], "inspect_source")
        for path in ("../../.github/secrets", "source.py/../hidden", "other.py"):
            bad = dict(good, file=path)
            action, _, why = canonical_action({"content": json.dumps(bad)}, task)
            self.assertIsNone(action, why)

    def test_08_withheld_target_body_is_masked_in_visible_test_reads(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "source.py").write_text("answer = 0\n")
            (d / "tests.py").write_text(
                "def test_visible():\n    assert 1 == 1\n\n"
                "def test_private_regression():\n"
                "    assert answer == 42 # SECRET_CANARY\n")
            sanitized = visible_test_source(d, fake_task())
            self.assertIn("def test_visible", sanitized)
            self.assertNotIn("SECRET_CANARY", sanitized)
            result, done = execute_tool({
                "name": "inspect_visible_tests", "arguments": {"line": 1}
            }, task=fake_task(), checkout=d,
                state={"edits": 0, "tests": 0})
            self.assertNotIn("SECRET_CANARY", result)
            self.assertFalse(done)

    def test_09_known_cache_key_canary_fix_applies_via_real_tool_boundary(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "source.py").write_text(
                'encoded = json.dumps(payload, sort_keys=False)\n')
            task = fake_task()
            state = {"edits": 0, "tests": 0}
            result, done = execute_tool({
                "name": "apply_edit", "arguments": {
                    "old": "sort_keys=False", "new": "sort_keys=True",
                }
            }, task=task, checkout=d, state=state)
            self.assertIn("Applied", result)
            self.assertFalse(done)
            self.assertEqual(state["edits"], 1)
            self.assertIn("sort_keys=True", (d / "source.py").read_text())
            self.assertIn("1: encoded", source_preview(
                (d / "source.py").read_text(), 1))
            # A second identical edit is not a no-op rewarded as a fix.
            response, _ = execute_tool({
                "name": "apply_edit", "arguments": {
                    "old": "sort_keys=False", "new": "sort_keys=True",
                }
            }, task=task, checkout=d, state=state)
            self.assertTrue(response.startswith("INVALID"))

    def test_10_unrelated_ll37_cache_key_and_other_unmatched_tasks_abstain(self):
        modules = list(REVIEWED_HINTS)
        self.assertEqual(len(modules), 10)
        rows = [{} for _ in range(100)]
        for i, (index, name) in enumerate(zip(INDICES, modules)):
            rows[index] = {
                "source_file": "src/" + name,
                "test_file": "tests/test_" + name,
                "test_case": "test_unique_" + str(index),
                "category": "lesson-memory" if i < 5 else "execution-service",
                "mutation": {"kind": ["boolean-literal", "comparison",
                                       "arithmetic", "boolean-operator"][i % 4]},
            }
        fake = {
            "schema": "agent-os-ckr4-100-qualification/v1",
            "status": "qualified", "source_sha": "a" * 40,
            "model_calls": 0, "tasks": rows,
        }
        result = select(fake, "a" * 40)
        self.assertEqual(len(result["tasks"]), 10)
        self.assertEqual(result["tasks"][0]["public_hint_id"], None)
        self.assertIn("unrelated", result["tasks"][0]["hint_review_reason"])
        self.assertEqual(result["abstention_count"], 5)
        self.assertEqual(
            [row["public_hint_id"] for row in result["tasks"]],
            [REVIEWED_HINTS[name][0] for name in modules],
        )


if __name__ == "__main__":
    unittest.main()
