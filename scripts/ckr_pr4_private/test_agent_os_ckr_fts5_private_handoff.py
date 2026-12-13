"""Synthetic, isolated checks for the operator-only private FTS5 handoff.

These tests never use a Notion credential or claim approved capture/relevance.
"""
import importlib.util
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
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.query = {"page_size": 100, "filter": {"and": [{"property": "Status"}]}}

    def test_complete_two_page_capture_is_private_and_receipted(self):
        calls = []

        def read(q):
            calls.append(q)
            if len(calls) == 1:
                return {"results": [{"last_edited_time": "2026-12-10T00:00:00Z"}],
                        "has_more": True, "next_cursor": "second"}
            return {"results": [{"last_edited_time": "2026-12-12T00:00:00Z"}],
                    "has_more": False, "next_cursor": None}

        out = self.root / "snap"
        summary = subject._write_capture(self.query, read, out,
                                         max_pages=32, page_size=100, row_limit=3200)
        receipt = json.loads((out / "receipt.json").read_text())
        self.assertEqual((summary["rows"], summary["pages"]), (2, 2))
        self.assertTrue(receipt["complete"])
        self.assertEqual(receipt["query"], self.query)
        self.assertEqual(receipt["selector_commit"], subject.PINNED_MERGE)
        self.assertEqual(receipt["source_revision_watermark"], "2026-12-12T00:00:00Z")
        self.assertEqual(calls[1]["start_cursor"], "second")
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o700)
        for name in ("page_000.json", "page_001.json", "receipt.json"):
            self.assertEqual(os.stat(out / name).st_mode & 0o777, 0o600)

    def test_missing_cursor_fails_without_completeness_receipt(self):
        out = self.root / "snap"
        with self.assertRaisesRegex(subject.Refusal, "capture-pagination-invalid"):
            subject._write_capture(self.query, lambda _: {"results": [], "has_more": True},
                                   out, max_pages=2, page_size=100, row_limit=200)
        self.assertFalse((out / "receipt.json").exists())

    def test_repeated_cursor_refused(self):
        page = {"results": [], "has_more": True, "next_cursor": "same"}
        calls = 0

        def read(_):
            nonlocal calls
            calls += 1
            return page

        with self.assertRaisesRegex(subject.Refusal, "capture-pagination-invalid"):
            subject._write_capture(self.query, read, self.root / "snap",
                                   max_pages=3, page_size=100, row_limit=300)
        self.assertEqual(calls, 2)

    def test_oversized_row_page_fails_closed(self):
        with self.assertRaisesRegex(subject.Refusal, "capture-page-invalid-or-overbound"):
            subject._write_capture(self.query,
                                   lambda _: {"results": [{}] * 101, "has_more": False},
                                   self.root / "snap", max_pages=2, page_size=100, row_limit=200)

    def test_total_row_bound_is_enforced(self):
        pages = [
            {"results": [{}] * 100, "has_more": True, "next_cursor": "page2"},
            {"results": [{}] * 100, "has_more": False},
        ]
        with self.assertRaisesRegex(subject.Refusal, "capture-page-invalid-or-overbound"):
            subject._write_capture(self.query, lambda _: pages.pop(0), self.root / "snap",
                                   max_pages=2, page_size=100, row_limit=150)

    def test_incomplete_max_page_chain_refused(self):
        with self.assertRaisesRegex(subject.Refusal, "capture-incomplete-bound-exhausted"):
            subject._write_capture(self.query,
                                   lambda _: {"results": [{}], "has_more": True,
                                              "next_cursor": "next"},
                                   self.root / "snap", max_pages=1,
                                   page_size=100, row_limit=100)

    def test_parent_directory_must_be_private(self):
        world = self.root / "world"
        world.mkdir(mode=0o755)
        world.chmod(0o755)
        with self.assertRaisesRegex(subject.Refusal, "private-parent-not-owner-only"):
            subject._write_capture(self.query, lambda _: {"results": [], "has_more": False},
                                   world / "snap", max_pages=1, page_size=100, row_limit=100)

    def test_destination_symlink_refused(self):
        dest = self.root / "snap"
        dest.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(subject.Refusal, "private-path-symlink"):
            subject._write_capture(self.query, lambda _: {"results": [], "has_more": False},
                                   dest, max_pages=1, page_size=100, row_limit=100)

    def test_nonterminal_cursor_on_terminal_page_is_refused(self):
        with self.assertRaisesRegex(subject.Refusal, "capture-terminal-cursor-invalid"):
            subject._write_capture(self.query, lambda _: {"results": [], "has_more": False,
                                                          "next_cursor": "not-terminal"},
                                   self.root / "snap", max_pages=1,
                                   page_size=100, row_limit=100)

    def test_capture_never_auto_computes_approval_digest(self):
        subject._write_capture(self.query, lambda _: {"results": [], "has_more": False},
                               self.root / "snap", max_pages=1, page_size=100, row_limit=100)
        self.assertEqual(sorted(p.name for p in (self.root / "snap").iterdir()),
                         ["page_000.json", "receipt.json"])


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
