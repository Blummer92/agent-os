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

    def test_aliased_path_refused(self):
        with self.assertRaises(ValueError):
            preflight.checked_relpath("08_Tooling/agent-memory-context-manager//test.py")

    def test_duplicate_case_across_baseline_and_control_refused(self):
        d = copy.deepcopy(self.data)
        row = d["tasks"][0]
        row["passing_controls"] = row["baseline_assertions"]
        self.check_bad(d)

    def test_overbudget_refused(self):
        d = copy.deepcopy(self.data)
        d["tasks"] = [copy.deepcopy(d["tasks"][0]) for _ in range(4)]
        self.check_bad(d)


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.row = preflight.load_manifest()["tasks"][0]
        self.red = {
            "pytest_exit_code": 1,
            "timed_out": False,
            "cases": {
                **dict.fromkeys(self.row["baseline_assertions"], "assertion-failed"),
                **dict.fromkeys(self.row["passing_controls"], "passed"),
            },
        }

    def test_exact_red_and_green_qualify_in_their_own_phase(self):
        self.assertTrue(preflight.matches_frozen_cases(self.row, self.red, repaired=False))
        green = {**self.red, "pytest_exit_code": 0, "cases": dict.fromkeys(self.red["cases"], "passed")}
        self.assertTrue(preflight.matches_frozen_cases(self.row, green, repaired=True))
        self.assertFalse(preflight.matches_frozen_cases(self.row, self.red, repaired=True))
        self.assertFalse(preflight.matches_frozen_cases(self.row, green, repaired=False))

    def test_missing_skipped_or_non_assertion_case_cannot_qualify(self):
        candidate = self.row["baseline_assertions"][0]
        for status in (None, "invalid", "passed"):
            with self.subTest(status=status):
                observed = copy.deepcopy(self.red)
                if status is None:
                    del observed["cases"][candidate]
                else:
                    observed["cases"][candidate] = status
                self.assertFalse(preflight.matches_frozen_cases(self.row, observed, repaired=False))

    def test_control_regression_or_extra_case_cannot_qualify(self):
        for name in (*self.row["passing_controls"], "test_unplanned"):
            with self.subTest(name=name):
                observed = copy.deepcopy(self.red)
                observed["cases"][name] = "assertion-failed"
                self.assertFalse(preflight.matches_frozen_cases(self.row, observed, repaired=False))

    def test_timeout_and_collection_error_cannot_qualify(self):
        for observed in ({**self.red, "timed_out": True}, {**self.red, "pytest_exit_code": 2}):
            self.assertFalse(preflight.matches_frozen_cases(self.row, observed, repaired=False))


if __name__ == "__main__":
    unittest.main()
