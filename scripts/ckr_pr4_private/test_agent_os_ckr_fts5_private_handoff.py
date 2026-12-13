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
    """The canonical adapter owns the cursor; this utility observes pages."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.root.chmod(0o700)
        self.query = {"page_size": 100, "filter": {"and": [{"property": "Status"}]}}
        self.calls = []

    @staticmethod
    def pages():
        return [
            {"results": [{"last_edited_time": "2026-12-10T00:00:00Z"}],
             "has_more": True, "next_cursor": "opaque-token"},
            {"results": [{"last_edited_time": "2026-12-12T00:00:00Z"}],
             "has_more": False, "next_cursor": None},
        ]

    def invoke(self, pages=None, *, output=None, max_pages=20, page_size=100,
               max_results=2000, response_more=None):
        pages = self.pages() if pages is None else pages
        output = output or self.root / "snapshot"
        calls = self.calls

        class FakeOriginalAdapter:
            def __init__(self):
                self.index = 0

            def _post_query_data_source(self, *args, **kwargs):
                value = pages[self.index]
                self.index += 1
                return value

        def canonical_route(*, adapter):
            calls.append(("bound-original-adapter", adapter))

            def execute_read(query):
                calls.append(("read", query))
                rows = []
                last = None
                for _ in range(min(max_pages, len(pages))):
                    last = adapter._post_query_data_source()
                    rows.extend(last.get("results", []))
                    if not last.get("has_more"):
                        break
                return {"results": rows, "has_more": (
                    last.get("has_more") if response_more is None else response_more),
                    "next_cursor": last.get("next_cursor")}

            return SimpleNamespace(execute_read=execute_read)

        return subject._capture_with_existing_adapter(
            output, self.query, FakeOriginalAdapter, canonical_route,
            max_pages=max_pages, page_size=page_size, max_results=max_results)

    def test_existing_adapter_object_owns_pagination(self):
        info = self.invoke()
        self.assertEqual((info["rows"], info["pages"]), (2, 2))
        self.assertEqual(info["source_revision_watermark"], "2026-12-12T00:00:00Z")
        self.assertEqual(len([x for x in self.calls if x[0] == "read"]), 1)
        self.assertEqual(self.calls[1][1]["max_pages"], 20)
        self.assertEqual(self.calls[1][1]["max_results"], 2000)
        self.assertEqual(self.calls[1][1]["filter"], self.query["filter"])
        output = self.root / "snapshot"
        receipt = json.loads((output / "receipt.json").read_text())
        self.assertEqual(receipt["selector_commit"], subject.PINNED_MERGE)
        self.assertEqual(receipt["query"], self.query)
        self.assertEqual([x["file"] for x in receipt["pages"]], ["page_000.json", "page_001.json"])
        self.assertTrue(receipt["complete"])
        self.assertEqual(receipt["total_rows"], 2)
        for entry in receipt["pages"]:
            self.assertEqual(sha256((output / entry["file"]).read_bytes()).hexdigest(), entry["sha256"])
        self.assertEqual(os.stat(output).st_mode & 0o777, 0o700)
        for name in ("receipt.json", "page_000.json", "page_001.json"):
            self.assertEqual(os.stat(output / name).st_mode & 0o777, 0o600)

    def test_incomplete_original_adapter_result_refused_without_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "capture-incomplete"):
            self.invoke(response_more=True)
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_pagination_ceiling_refuses_instead_of_adding_second_cursor(self):
        with self.assertRaisesRegex(subject.Refusal, "capture-incomplete"):
            self.invoke(max_pages=1)
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_over_adapter_budget_refused(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-adapter-bounds-invalid"):
            self.invoke(max_pages=21)
        self.assertFalse((self.root / "snapshot").exists())

    def test_terminal_page_with_cursor_refused(self):
        pages = self.pages()
        pages[1]["next_cursor"] = "dangling"
        with self.assertRaisesRegex(subject.Refusal, "capture-terminal-page-invalid"):
            self.invoke(pages)
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_malformed_has_more_refused(self):
        pages = self.pages()
        pages[1]["has_more"] = "false"
        with self.assertRaisesRegex(subject.Refusal, "capture-provider-page-invalid-or-overbound"):
            self.invoke(pages)
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_oversized_page_refused(self):
        pages = [{"results": [{}] * 101, "has_more": False, "next_cursor": None}]
        with self.assertRaisesRegex(subject.Refusal, "capture-provider-page-invalid-or-overbound"):
            self.invoke(pages)

    def test_non_mapping_row_refused(self):
        pages = [{"results": [1], "has_more": False, "next_cursor": None}]
        with self.assertRaisesRegex(subject.Refusal, "capture-provider-page-invalid-or-overbound"):
            self.invoke(pages)

    def test_absent_canonical_route_refused(self):
        class NoopAdapter:
            pass
        def missing(*, adapter):
            return SimpleNamespace(execute_read=None)
        with self.assertRaisesRegex(subject.Refusal, "canonical-reader-unavailable"):
            subject._capture_with_existing_adapter(
                self.root / "snapshot", self.query, NoopAdapter, missing,
                max_pages=20, page_size=100, max_results=2000)

    def test_private_parent_required_before_original_execution(self):
        public = self.root / "world"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        with self.assertRaisesRegex(subject.Refusal, "private-parent-not-owner-only"):
            self.invoke(output=public / "snapshot")

    def test_existing_or_symlink_destination_refused(self):
        target = self.root / "snapshot"
        target.mkdir()
        with self.assertRaises(FileExistsError):
            self.invoke(output=target)
        target.rmdir()
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(subject.Refusal, "private-path-symlink"):
            self.invoke(output=target)

    def test_no_self_issued_approval_digest(self):
        self.invoke()
        self.assertFalse((self.root / "snapshot/approved_receipt_sha256").exists())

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