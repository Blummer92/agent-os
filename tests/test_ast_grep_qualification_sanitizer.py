"""Exercise the real embedded upload guard, without running the analyzer."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/ast-grep-qualification.yml"
LEDGER = "invocation-ledger.jsonl"


class SanitizerTests(unittest.TestCase):
    def run_guard(self, evidence):
        step = WORKFLOW.read_text(encoding="utf-8").split(
            "- name: Sanitize evidence before upload\n", 1
        )[1].split("      # (iii) Upload ONLY.", 1)[0]
        script = textwrap.dedent(step.split("python3 - <<'PY'\n", 1)[1].rsplit("\n          PY", 1)[0])
        result = subprocess.run(
            [sys.executable, "-I", "-c", script],
            env={**os.environ, "EVIDENCE_DIR": str(evidence), "GH_TOKEN": "", "GITHUB_TOKEN": ""},
            capture_output=True, text=True, timeout=10, check=False,
        )
        receipt = json.loads((evidence / "sanitization-scan.json").read_text())
        return result, receipt

    def test_normal_ledger_is_scanned_and_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            for name, data in ((LEDGER, '{"schema":"invocation-ledger-v1","contribution":1}\n'),
                               ("qualification-manifest.json", "{}")):
                (evidence / name).write_text(data, encoding="utf-8")
            result, receipt = self.run_guard(evidence)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(receipt["status"], "observed-pass")
            self.assertIn(LEDGER, receipt["scanned_files"])

    def test_credential_like_ledger_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            (evidence / LEDGER).write_text(json.dumps({"detail": "ghp_" + "a" * 30}), encoding="utf-8")
            result, receipt = self.run_guard(evidence)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(receipt["status"], "blocked")
            self.assertEqual(receipt["credential_pattern_hits"], [LEDGER])
            self.assertEqual(receipt["unexpected_files"], [])

    def test_unapproved_filenames_still_block(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            for name in ("raw-snapshot.py", "other-ledger.jsonl"):
                (evidence / name).write_text("fixture input", encoding="utf-8")
            result, receipt = self.run_guard(evidence)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(receipt["status"], "blocked")
            self.assertEqual(receipt["unexpected_files"], ["other-ledger.jsonl", "raw-snapshot.py"])

    def test_link_or_directory_under_ledger_name_is_not_allowed(self):
        for kind in ("symlink", "directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / "evidence"
                evidence.mkdir()
                if kind == "symlink":
                    target = Path(directory) / "external"
                    target.write_text("fixture input", encoding="utf-8")
                    (evidence / LEDGER).symlink_to(target)
                else:
                    (evidence / LEDGER).mkdir()
                result, receipt = self.run_guard(evidence)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(receipt["status"], "blocked")
                self.assertEqual(receipt["unexpected_files"], [LEDGER])

    def test_upload_stays_conditional_on_sanitization_only(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        upload = workflow.split("- name: Upload qualification evidence\n", 1)[1]
        self.assertIn("if: ${{ always() && steps.sanitize-evidence.outcome == 'success' }}", upload)


if __name__ == "__main__":
    unittest.main()
