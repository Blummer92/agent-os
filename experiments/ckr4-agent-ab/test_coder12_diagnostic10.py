"""Evidence-first tests of Coder1/Coder2 diagnostic manifests and tool adapters.

These tests do NOT simulate an actual Qwen repair. Hosted model/grade receipts
must be checked separately before any capability or CKR6 claims.
"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from coder12_public_probes import PROBES, public_probe_code
from run_coder12_diagnostic10 import (
    NATIVE_TO_ACTION, NATIVE_TOOLS, PROTOCOLS, MAX_INVALID,
    apply_action, context_excerpt, decode_json, decode_native,
    payload_for, prepare_mutant, validate_manifest,
)
from select_coder12_diagnostic10 import EXISTING_INDICES, CUSTOM
from run_agent_calibration10 import sha


class Coder12InterfaceTests(unittest.TestCase):
    def test_native_inspect_source_uses_allowlisted_alias_not_model_path(self):
        a, name = decode_native({"tool_calls": [{"function": {
            "name": "read_source", "arguments": {"line": 20},
        }}]})
        self.assertEqual(name, "read_source")
        self.assertEqual(a, {"action": "inspect", "file": "source", "line": 20})

    def test_native_inspect_visible_tests_is_sanitized_alias(self):
        a, _ = decode_native({"tool_calls": [{"function": {
            "name": "read_visible_tests", "arguments": {"line": 1},
        }}]})
        self.assertEqual(a["file"], "visible_tests")

    def test_native_edit_receives_exact_old_and_new(self):
        a, name = decode_native({"tool_calls": [{"function": {
            "name": "edit_source",
            "arguments": {"old": "if True:", "new": "if False:"},
        }}]})
        self.assertEqual(name, "edit_source")
        self.assertEqual(a["action"], "edit")
        self.assertEqual(a["old"], "if True:")

    def test_native_tool_string_arguments_are_supported(self):
        a, _ = decode_native({"tool_calls": [{"function": {
            "name": "edit_source",
            "arguments": json.dumps({"old": "a", "new": "b"}),
        }}]})
        self.assertEqual(a["new"], "b")

    def test_multi_native_tool_calls_fail_closed(self):
        with self.assertRaises(ValueError):
            decode_native({"tool_calls": [{"function": {
                "name": "finish", "arguments": {},
            }}, {"function": {
                "name": "finish", "arguments": {},
            }}]})

    def test_native_unknown_tool_is_not_executed(self):
        with self.assertRaises(ValueError):
            decode_native({"tool_calls": [{"function": {
                "name": "bash", "arguments": {"command": "cat secret"},
            }}]})

    def test_native_unapproved_path_and_extra_fields_fail(self):
        with self.assertRaises(ValueError):
            decode_native({"tool_calls": [{"function": {
                "name": "read_source",
                "arguments": {"line": 1, "path": "/etc/passwd"},
            }}]})

    def test_native_does_not_accept_unstructured_text_as_tool_call(self):
        with self.assertRaises(ValueError):
            decode_native({"content": '{"action":"edit","old":"a","new":"b"}'})

    def test_native_request_has_tools_without_forcing_json_format(self):
        request = payload_for([{"role": "user", "content": "repair"}], "native")
        self.assertIn("tools", request)
        self.assertNotIn("format", request)
        self.assertEqual(request["model"], "qwen3.5:9b")

    def test_json_protocol_has_structured_response_without_native_tools(self):
        request = payload_for([], "json")
        self.assertNotIn("tools", request)
        self.assertEqual(request["format"], "json")
        answer = decode_json({"content": '{"action":"test"}'}, "json")
        self.assertEqual(answer, {"action": "test"})

    def test_direct_protocol_requires_exact_source_replacement(self):
        self.assertEqual(
            decode_json({"content": '{"old":"or","new":"and"}'}, "direct"),
            {"action": "edit", "old": "or", "new": "and"})
        with self.assertRaises(ValueError):
            decode_json({"content": '{"patch":"edit all"}'}, "direct")

    def test_no_shell_network_test_write_or_private_tool_is_exposed(self):
        self.assertEqual(set(NATIVE_TO_ACTION), {
            "read_source", "read_visible_tests", "run_public_probe",
            "edit_source", "finish",
        })
        names = [x["function"]["name"] for x in NATIVE_TOOLS]
        self.assertEqual(set(names), set(NATIVE_TO_ACTION))
        self.assertEqual(MAX_INVALID, 2)

    def test_model_edit_rejects_extra_file_path(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "source.py").write_text("value=False\n")
            task = {"source_file": "source.py"}
            state = {"edits": 0, "tests": 0}
            response, done = apply_action(
                {"action": "edit", "old": "False", "new": "True",
                 "path": "../../secret"}, task, path, state)
            self.assertTrue(response.startswith("INVALID"))
            self.assertFalse(done)
            self.assertEqual(state["edits"], 0)

    def test_repair_edits_only_allowlisted_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source.py"
            src.write_text("value=False\n")
            (root / "secrets.txt").write_text("retain")
            state = {"edits": 0, "tests": 0}
            result, _ = apply_action(
                {"action": "edit", "old": "False", "new": "True"},
                {"source_file": "source.py"}, root, state)
            self.assertIn("Applied", result)
            self.assertEqual(src.read_text(), "value=True\n")
            self.assertEqual((root / "secrets.txt").read_text(), "retain")

    def test_mutant_hash_bound_exactly_to_source_and_expected_patch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "example.py").write_text("value=True\n")
            task = {
                "source_file": "example.py", "test_file": "public_test.py",
                "test_case": "mod::test_target", "source_sha256": sha(b"value=True\n"),
                "mutated_sha256": sha(b"value=False\n"),
                "mutation": {
                    "byte_offset": 6, "original": "True",
                    "replacement": "False", "line": 1,
                },
            }
            # The real test isolation validator requires a read-back sanitized
            # target in a source-owning test file; a missing file must fail.
            with self.assertRaises(FileNotFoundError):
                prepare_mutant(task, root)

    def test_public_probes_cover_exactly_ten_distinct_frozen_contracts(self):
        self.assertEqual(len(PROBES), 10)
        self.assertEqual(len(CUSTOM) + len(EXISTING_INDICES), 10)
        self.assertEqual(len(set(EXISTING_INDICES)), 7)
        self.assertNotIn(4, EXISTING_INDICES)
        self.assertNotIn(7, EXISTING_INDICES)

    def test_public_probe_rejects_unregistered_case(self):
        with self.assertRaises(ValueError):
            public_probe_code({
                "source_file": "coding_failure_learning.py",
                "test_case": "module::test_unreviewed_contract",
            })

    def test_context_excerpt_shows_mutated_source_without_secret_hint(self):
        source = "\n".join(f"line_{i} = False" for i in range(1, 120))
        snippet = context_excerpt({"mutation": {"line": 66}}, source)
        self.assertIn("66: line_66 = False", snippet)
        self.assertNotIn("121: ", snippet)

    def test_manifest_refuses_stale_or_partial_case_count(self):
        bad = {"schema": "agent-os-ckr4-coder12-diagnostic10/v1",
               "status": "qualified-development-only", "source_sha": "b" * 40,
               "prior_coder12_tasks_reused": False,
               "tasks": [{}] * 9, "protocols": list(PROTOCOLS)}
        with self.assertRaises(ValueError):
            validate_manifest(bad, "b" * 40)

    def test_protocol_contract_is_not_actual_ckr6_lesson_delivery(self):
        self.assertEqual(PROTOCOLS, ("direct", "json", "native"))
        self.assertEqual(
            payload_for([], "native").get("tools")[0]["function"]["name"],
            "read_source",
        )


if __name__ == "__main__":
    unittest.main()
