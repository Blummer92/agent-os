"""Offline negative tests; no GitHub, Notion, or model credentials required."""
from __future__ import annotations

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).with_name("preflight.py")
spec = importlib.util.spec_from_file_location("ckr4_pilot_preflight", SRC)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.data = preflight.load_manifest()

    def check_bad(self, changed):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "manifest.json"
            p.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                preflight.load_manifest(p)

    def test_two_frozen_tasks(self):
        self.assertEqual(len(self.data["tasks"]), 2)
        self.assertEqual({r["id"] for r in self.data["tasks"]},
                         {"ll37-source-revision", "ll38-conflicting-evidence"})

    def test_extra_field_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"][0]["secret"] = "input"
        self.check_bad(d)

    def test_duplicate_task_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"][1]["id"] = d["tasks"][0]["id"]
        self.check_bad(d)

    def test_wrong_baseline_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"][0]["baseline_sha"] = "main"
        self.check_bad(d)

    def test_tampered_hidden_test_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"][0]["hidden_test"] = "../../private/data.py"
        self.check_bad(d)

    def test_unknown_manifest_keys_refused(self):
        d = copy.deepcopy(self.data)
        d["mutable"] = True
        self.check_bad(d)

    def test_absolute_paths_refused(self):
        with self.assertRaises(ValueError):
            preflight.checked_relpath("/etc/passwd")

    def test_overbudget_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"] = [copy.deepcopy(d["tasks"][0]) for _ in range(4)]
        self.check_bad(d)


if __name__ == "__main__":
    unittest.main()
