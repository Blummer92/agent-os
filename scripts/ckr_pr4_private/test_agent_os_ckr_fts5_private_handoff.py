"""Synthetic, isolated checks for the operator-only private FTS5 handoff.

These tests never use a Notion credential or claim approved capture/relevance.
"""
import importlib.util
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location(
    "private_handoff", HERE / "agent_os_ckr_fts5_private_handoff.py"
)
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


class CaptureTests(unittest.TestCase):
    """Test handoff/manifest, not a second pagination algorithm."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.checkout = self.root / "checkout"
        self.script = self.checkout / "08_Tooling/ckr6-4026-one-time/capture_snapshot.py"
        self.script.parent.mkdir(parents=True)
        self.script.write_text("# frozen original capture script\n")
        self.query = {"page_size": 100, "filter": {"and": [{"property": "Status"}]}}
        self.replay = SimpleNamespace(_read_pinned=self._read_pinned)

    def _read_pinned(self, path, digest, bound):
        if path.is_symlink() or not path.is_file():
            raise ValueError("snapshot symlink or missing")
        raw = path.read_bytes()
        if len(raw) > bound or (digest is not None and sha256(raw).hexdigest() != digest):
            raise ValueError("snapshot bound or digest")
        return json.loads(raw)

    def _pages(self):
        return [
            {"results": [{"last_edited_time": "2026-12-10T00:00:00Z"}],
             "has_more": True, "next_cursor": "second"},
            {"results": [{"last_edited_time": "2026-12-12T00:00:00Z"}],
             "has_more": False, "next_cursor": None},
        ]

    def _write_fixture(self, output, pages=None, *, query=None, complete=True):
        pages = self._pages() if pages is None else pages
        output.mkdir(mode=0o700)
        entries = []
        for i, page in enumerate(pages):
            raw = json.dumps(page, sort_keys=True, separators=(",", ":")).encode()
            file = output / f"page_{i:03d}.json"
            file.write_bytes(raw)
            file.chmod(0o600)
            entries.append({"file": file.name, "sha256": sha256(raw).hexdigest(),
                            "rows": len(page["results"]), "has_more": page["has_more"],
                            "next_cursor_present": bool(page.get("next_cursor"))})
        receipt = {"schema": "ckr500-canonical-snapshot/v1",
                   "selector_commit": "cd068fc9af0e9bdb5310fa1adaa798fcb2f934c5",
                   "captured_utc": "2026-12-13T16:00:00Z", "query": self.query if query is None else query,
                   "complete": complete, "total_rows": sum(x["rows"] for x in entries),
                   "pages": entries}
        file = output / "receipt.json"
        file.write_text(json.dumps(receipt))
        file.chmod(0o600)
        return receipt

    def _invoke(self, output=None, **overrides):
        return subject._invoke_original_cursor(
            self.checkout, self.root / "snapshot" if output is None else output,
            self.query, self.replay,
            max_pages=overrides.get("max_pages", 32),
            page_size=overrides.get("page_size", 100),
            row_limit=overrides.get("row_limit", 3200),
        )

    @patch.object(subject.subprocess, "run")
    def test_exact_original_script_invoked_only_once_and_receipt_preserved(self, run):
        out = self.root / "snapshot"
        original = self._write_fixture(out)
        # _invoke requires an absent destination: the mocked original creates it.
        import shutil
        shutil.rmtree(out)
        def invoke(cmd, **kwargs):
            self.assertEqual(cmd, [subject.sys.executable, str(self.script), str(out)])
            self.assertEqual(kwargs["cwd"], self.checkout)
            self.assertTrue(kwargs["capture_output"])
            self._write_fixture(out)
            return SimpleNamespace(returncode=0, stdout=b"private rows count", stderr=b"")
        run.side_effect = invoke
        result = self._invoke(out)
        self.assertEqual((result["rows"], result["pages"]), (2, 2))
        self.assertEqual(result["source_revision_watermark"], "2026-12-12T00:00:00Z")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(json.loads((out / "receipt.json").read_text()), original)
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)
        for name in ("receipt.json", "page_000.json", "page_001.json", "capture_provenance.json"):
            self.assertEqual(os.stat(out / name).st_mode & 0o777, 0o600)

    @patch.object(subject.subprocess, "run")
    def test_original_refusal_is_not_treated_as_complete(self, run):
        run.return_value = SimpleNamespace(returncode=3, stdout=b"anything", stderr=b"")
        with self.assertRaisesRegex(subject.Refusal, "original-capture-refused"):
            self._invoke()

    @patch.object(subject.subprocess, "run")
    def test_original_invocation_timeout_fails_closed(self, run):
        run.side_effect = subprocess.TimeoutExpired("capture", 600)
        with self.assertRaisesRegex(subject.Refusal, "original-capture-invocation-failed"):
            self._invoke()

    def test_query_binding_mismatch_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out, query={"page_size": 99})
        with self.assertRaisesRegex(subject.Refusal, "original-capture-receipt-or-query-invalid"):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_incomplete_receipt_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out, complete=False)
        with self.assertRaisesRegex(subject.Refusal, "original-capture-receipt-or-query-invalid"):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_bad_page_digest_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out)
        (out / "page_001.json").write_text("corrupt")
        with self.assertRaises(ValueError):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_terminal_page_with_cursor_refused(self):
        out = self.root / "snapshot"
        pages = self._pages()
        pages[-1]["next_cursor"] = "invalid"
        self._write_fixture(out, pages)
        with self.assertRaisesRegex(subject.Refusal, "original-capture-page-evidence-invalid"):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_missing_page_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out)
        (out / "page_001.json").unlink()
        with self.assertRaises(FileNotFoundError):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_page_size_bound_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out, [{"results": [{}] * 101, "has_more": False}])
        with self.assertRaisesRegex(subject.Refusal, "original-capture-page-evidence-invalid"):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=32, page_size=100, row_limit=3200)

    def test_page_count_bound_refused(self):
        out = self.root / "snapshot"
        self._write_fixture(out)
        with self.assertRaisesRegex(subject.Refusal, "original-capture-page-inventory-invalid"):
            subject._inspect_frozen_capture(out, self.query, self.replay,
                                            max_pages=1, page_size=100, row_limit=3200)

    def test_private_parent_required_before_original_execution(self):
        public = self.root / "world"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        with self.assertRaisesRegex(subject.Refusal, "private-parent-not-owner-only"):
            self._invoke(public / "snapshot")

    def test_existing_or_symlink_destination_refused(self):
        target = self.root / "snapshot"
        target.mkdir()
        with self.assertRaisesRegex(subject.Refusal, "capture-output-already-exists"):
            self._invoke(target)
        target.rmdir()
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(subject.Refusal, "private-path-symlink"):
            self._invoke(target)

    def test_no_self_issued_approval_digest(self):
        out = self.root / "snapshot"
        self._write_fixture(out)
        subject._inspect_frozen_capture(out, self.query, self.replay,
                                        max_pages=32, page_size=100, row_limit=3200)
        self.assertFalse((out / "approved_receipt_sha256").exists())



class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.snapshot = self.root / "snapshot"
        self.snapshot.mkdir(mode=0o700)
        self.digest = "a" * 64

    def _args(self):
        return SimpleNamespace(approved_receipt_sha256=self.digest,
                               snapshot=self.snapshot, request=self.root / "request.json",
                               output=self.root / "comparison")

    def test_missing_independent_digest_refuses_before_output(self):
        args = self._args()
        args.approved_receipt_sha256 = "missing"
        with self.assertRaisesRegex(subject.Refusal, "independent-receipt-pin-required"):
            subject.compare(args, self.root)
        self.assertFalse(args.output.exists())

    @patch.object(subject.subprocess, "run")
    def test_two_identical_scored_runs_are_saved_privately(self, run):
        report = {"mode": "offline-observation-only", "state": "scored",
                  "baseline_ids": ["LL-1"], "shadow_ids": ["LL-2"]}
        run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(report).encode())
        args = self._args()
        code = subject.compare(args, self.root)
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 2)
        summary = json.loads((args.output / "private-comparison.json").read_text())
        self.assertTrue(summary["deterministic"])
        self.assertEqual(summary["report"]["baseline_ids"], ["LL-1"])
        self.assertEqual(os.stat(args.output / "private-comparison.json").st_mode & 0o777, 0o600)

    @patch.object(subject.subprocess, "run")
    def test_different_second_rank_returns_failure(self, run):
        def message(lesson):
            return json.dumps({"mode": "offline-observation-only", "state": "scored",
                               "shadow_ids": [lesson]}).encode()
        run.side_effect = [SimpleNamespace(returncode=0, stdout=message("LL-1")),
                           SimpleNamespace(returncode=0, stdout=message("LL-2"))]
        self.assertEqual(subject.compare(self._args(), self.root), 3)

    @patch.object(subject.subprocess, "run")
    def test_evaluator_refusal_stops_without_second_run(self, run):
        run.return_value = SimpleNamespace(returncode=2,
                                           stdout=b'{"state":"unscorable"}')
        self.assertEqual(subject.compare(self._args(), self.root), 2)
        self.assertEqual(run.call_count, 1)
        self.assertFalse((self.root / "comparison/private-comparison.json").exists())

    @patch.object(subject.subprocess, "run")
    def test_pinned_checkout_mismatch_is_refused(self, run):
        run.return_value = SimpleNamespace(stdout="0" * 40)
        with self.assertRaisesRegex(subject.Refusal, "pinned-checkout-mismatch"):
            subject._check_checkout(self.root)


if __name__ == "__main__":
    unittest.main()