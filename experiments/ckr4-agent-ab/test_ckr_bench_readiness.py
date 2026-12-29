"""Contract tests for the public (non-secret) CKR-Bench audit."""
from __future__ import annotations
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "ckr_bench_readiness", HERE / "ckr_bench_readiness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
SHA = "6be0f670900cb84aeb73e4d087f93bfb967e7cd6"
NOW = datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc)


def sample():
    return json.loads((HERE / "CKR_BENCH_READINESS_DRAFT.json").read_text())


class ReadinessTest(unittest.TestCase):
    def check(self, manifest):
        return mod.inspect_readiness(manifest, source_sha=SHA, now=NOW)

    def test_default_draft_fails_closed_without_model_invocation(self):
        report = self.check(sample())
        self.assertEqual(report["status"], "BLOCKED_CANONICAL_CKR_TRIAL")
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["verified_canonical_lesson_deliveries"], 0)
        self.assertIn("ten-new-qualified-tasks-required", report["reason_codes"])
        self.assertIn("preregistration-not-frozen", report["reason_codes"])

    def test_spoofed_public_receipts_cannot_authorize_private_delivery(self):
        manifest = sample()
        manifest["preregistration_status"] = "FROZEN"
        manifest["ckr"]["private_delivery_attestation"] = {"verified": True}
        manifest["ckr"]["retrieval_provenance_receipts"] = ["self-attested"]
        manifest["ckr"]["verified_model_exposure_receipts"] = ["self-attested"]
        manifest["model"]["digest"] = "a" * 64
        reasons = self.check(manifest)["reason_codes"]
        self.assertIn("protected-owner-host-must-independently-attest-outside-public-ci", reasons)

    def test_never_admit_private_lesson_text_to_public_manifest(self):
        manifest = sample()
        manifest["tasks"] = [{"lesson_text": "DO NOT PUBLISH"}]
        self.assertIn("private-lesson-or-credential-field-in-public-manifest",
                      self.check(manifest)["reason_codes"])

    def test_reject_duplicate_task_ids(self):
        manifest = sample()
        manifest["tasks"] = [{"task_id": "duplicated"} for _ in range(10)]
        self.assertIn("duplicate-task-identities", self.check(manifest)["reason_codes"])

    def test_reject_missing_placebo(self):
        manifest = sample()
        manifest["arms"] = ["no_lesson", "authenticated_applicable_ckr"]
        self.assertIn("arms-not-identical-three-way-comparison",
                      self.check(manifest)["reason_codes"])

    def test_original_deadline_never_resets(self):
        manifest = sample()
        later = datetime(2026, 12, 29, 17, 49, 17, tzinfo=timezone.utc)
        report = mod.inspect_readiness(manifest, source_sha=SHA, now=later)
        self.assertIn("campaign-dispatch-deadline-expired", report["reason_codes"])

    def test_model_digest_unknown_is_a_blocker(self):
        self.assertIn("model-digest-not-pinned", self.check(sample())["reason_codes"])


if __name__ == "__main__":
    unittest.main()
