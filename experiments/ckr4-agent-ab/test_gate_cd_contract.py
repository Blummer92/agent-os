"""Offline-only C/D contract negatives; no provider, lesson source, or spending."""
from __future__ import annotations

import copy
from hashlib import sha256
import json
import unittest

from gate_cd_contract import make_plan, provisional_grades


class GateCDContractTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "schema_version": 2, "source_repository": "Blummer92/agent-os",
            "task_origin_sha": "a" * 40,
            "tasks": [
                {
                    "id": "synthetic-" + str(i),
                    "baseline_sha": "b" * 40,
                    "hidden_test": "08_Tooling/agent-memory-context-manager/tests/test_one.py",
                    "allowed_source": "08_Tooling/agent-memory-context-manager/src/p.py",
                    "task": "Repair regression while preserving all source-owned authority constraints.",
                    "baseline_assertions": ["test_red"],
                    "passing_controls": ["test_control"],
                }
                for i in (1, 2)
            ],
        }
        self.manifest_bytes = json.dumps(self.manifest).encode()
        self.qual = {
            "schema_version": 2,
            "phase": "preflight-only",
            "tested_sha": "c" * 40,
            "task_manifest_sha256": sha256(self.manifest_bytes).hexdigest(),
            "model_calls": 0,
            "provider_receipts": 0,
            "matched_pairs": 0,
            "lesson_delivery_verified": False,
            "tasks": [
                {
                    "task_id": task["id"],
                    "baseline_sha": task["baseline_sha"],
                    "hidden_test_origin_sha": "a" * 40,
                    "fixture_sha256": sha256(task["id"].encode()).hexdigest(),
                    "qualifies_red": True,
                    "qualifies_reference_green": True,
                }
                for task in self.manifest["tasks"]
            ],
        }
        self.seed = "a1" * 16
        self.plan = self.make_plan()

    def make_plan(self):
        return make_plan(self.manifest_bytes, self.qual, self.seed)

    def grades(self):
        task = self.plan["tasks"][0]
        return [
            {
                "task_id": task["task_id"],
                "arm": arm["arm"],
                "run_id": arm["run_id"],
                "isolation_id": arm["isolation_id"],
                "baseline_sha": task["baseline_sha"],
                "test_origin_sha": task["test_origin_sha"],
                "fixture_sha256": task["fixture_sha256"],
                "cases": dict.fromkeys(task["cases"], "passed"),
                "exit_code": 0,
                "timed_out": False,
            }
            for arm in task["arms"]
        ]

    def test_counterbalanced_distinct_and_deterministic(self):
        orders = [tuple(a["arm"] for a in task["arms"]) for task in self.plan["tasks"]]
        self.assertEqual(orders, [("lesson", "control"), ("control", "lesson")])
        runs = [a["run_id"] for task in self.plan["tasks"] for a in task["arms"]]
        isolations = [a["isolation_id"] for task in self.plan["tasks"] for a in task["arms"]]
        self.assertEqual(len(set(runs)), 4)
        self.assertEqual(len(set(isolations)), 4)
        self.assertEqual(self.make_plan(), self.plan)

    def test_not_an_experiment_or_spend_authorization(self):
        self.assertEqual(self.plan["model_calls"], 0)
        self.assertEqual(self.plan["matched_pairs"], 0)
        for field in ("api_spending_authorized", "execution_enabled",
                      "independent_grading_verified", "lesson_effectiveness_measured"):
            self.assertIs(self.plan[field], False)

    def test_tampered_qualification_refused(self):
        for key, value in (
            ("tested_sha", "main"),
            ("task_manifest_sha256", "f" * 64),
            ("matched_pairs", 1),
            ("provider_receipts", 1),
            ("lesson_delivery_verified", True),
        ):
            with self.subTest(key=key):
                altered = copy.deepcopy(self.qual)
                altered[key] = value
                with self.assertRaises(ValueError):
                    make_plan(self.manifest_bytes, altered, self.seed)

    def test_unqualified_or_identity_swapped_task_refused(self):
        for key, value in (
            ("qualifies_red", False),
            ("qualifies_reference_green", False),
            ("baseline_sha", "d" * 40),
            ("fixture_sha256", "oops"),
            ("hidden_test_origin_sha", "a" * 39 + "b"),
        ):
            with self.subTest(key=key):
                altered = copy.deepcopy(self.qual)
                altered["tasks"][0][key] = value
                with self.assertRaises(ValueError):
                    make_plan(self.manifest_bytes, altered, self.seed)
        altered = copy.deepcopy(self.qual)
        altered["tasks"][1] = copy.deepcopy(altered["tasks"][0])
        with self.assertRaises(ValueError):
            make_plan(self.manifest_bytes, altered, self.seed)

    def test_bad_counterbalance_seed_refused(self):
        for seed in ("", "00", "G" * 32, "00" * 40):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                make_plan(self.manifest_bytes, self.qual, seed)

    def test_claimed_grades_never_certify_effectiveness(self):
        result = provisional_grades(self.plan, "synthetic-1", self.grades())
        self.assertEqual(result["classification"], "untrusted-grade-observations-only")
        self.assertIs(result["independent_grading_verified"], False)
        self.assertIs(result["provider_delivery_verified"], False)
        self.assertIs(result["lesson_effectiveness_measured"], False)
        self.assertIs(result["impact_comparator_invoked"], False)
        self.assertTrue(result["claimed_results"]["lesson"]["claimed_correct"])

    def test_worker_supplied_claims_and_spoofed_ids_refused(self):
        for key, value in (
            ("correct", True),
            ("secret", "private guidance"),
            ("run_id", "other-run"),
            ("fixture_sha256", "0" * 64),
            ("test_origin_sha", "a" * 39 + "b"),
        ):
            with self.subTest(key=key):
                reports = self.grades()
                reports[0][key] = value
                with self.assertRaises(ValueError):
                    provisional_grades(self.plan, "synthetic-1", reports)

    def test_missing_extra_invalid_and_duplicate_cases_refused(self):
        reports = self.grades()
        del reports[0]["cases"]["test_red"]
        with self.assertRaises(ValueError):
            provisional_grades(self.plan, "synthetic-1", reports)
        reports = self.grades()
        reports[0]["cases"]["test_extra"] = "passed"
        with self.assertRaises(ValueError):
            provisional_grades(self.plan, "synthetic-1", reports)
        reports = self.grades()
        reports[0]["exit_code"] = True
        with self.assertRaises(ValueError):
            provisional_grades(self.plan, "synthetic-1", reports)
        reports = self.grades()
        reports[1]["arm"] = reports[0]["arm"]
        with self.assertRaises(ValueError):
            provisional_grades(self.plan, "synthetic-1", reports)

    def test_failure_and_timeout_are_not_success(self):
        reports = self.grades()
        reports[0]["exit_code"] = 1
        reports[0]["cases"]["test_red"] = "assertion-failed"
        reports[1]["timed_out"] = True
        result = provisional_grades(self.plan, "synthetic-1", reports)
        self.assertFalse(result["claimed_results"][reports[0]["arm"]]["claimed_correct"])
        self.assertFalse(result["claimed_results"][reports[1]["arm"]]["claimed_correct"])


if __name__ == "__main__":
    unittest.main()
