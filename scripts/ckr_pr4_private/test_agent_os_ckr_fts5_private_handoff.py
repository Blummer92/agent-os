"""Synthetic controls: the CKR11 orchestrator, not this script, owns cursors."""
import importlib.util
import json
import os
from hashlib import sha256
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
        self.root.chmod(0o700)
        self.request = object()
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

    def invoke(self, *, pages=None, queries=None, output=None, max_pages=32,
               state="sufficient", count=None, incomplete=None):
        pages = self.pages() if pages is None else pages
        queries = ([self.query, {**self.query, "start_cursor": "opaque-token"}]
                   if queries is None else queries)
        output = self.root / "snapshot" if output is None else output
        self.assertEqual(len(pages), len(queries))

        def reader(query):
            self.calls.append(("provider", query))
            return pages[len([x for x in self.calls if x[0] == "provider"]) - 1]

        def canonical_orchestrator(request, *, execute_read):
            self.assertIs(request, self.request)
            self.calls.append(("orchestrator", None))
            for query in queries:
                execute_read(query)
            diagnostics = {"read_count": len(queries) if count is None else count}
            if incomplete is not None:
                diagnostics["incomplete_reason_code"] = incomplete
            return SimpleNamespace(lesson_retrieval_status=SimpleNamespace(value=state),
                                   retrieval_diagnostics=diagnostics)

        return subject._capture_with_canonical_retrieval(
            output, self.request, self.query, reader,
            canonical_orchestrator, max_pages=max_pages)

    def test_canonical_orchestrator_owns_cursor_and_original_pages_persist(self):
        info = self.invoke()
        self.assertEqual((info["rows"], info["pages"]), (2, 2))
        self.assertEqual(info["source_revision_watermark"], "2026-12-12T00:00:00Z")
        self.assertEqual([entry[0] for entry in self.calls],
                         ["orchestrator", "provider", "provider"])
        self.assertEqual(self.calls[2][1]["start_cursor"], "opaque-token")
        receipt = json.loads((self.root / "snapshot/receipt.json").read_text())
        self.assertEqual(receipt["selector_commit"], subject.PINNED_MERGE)
        self.assertEqual(receipt["query"], self.query)
        self.assertEqual([x["file"] for x in receipt["pages"]],
                         ["page_000.json", "page_001.json"])
        self.assertTrue(receipt["complete"])
        for entry in receipt["pages"]:
            raw = (self.root / "snapshot" / entry["file"]).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), entry["sha256"])
        self.assertEqual(os.stat(self.root / "snapshot").st_mode & 0o777, 0o700)
        for name in ("receipt.json", "page_000.json", "page_001.json"):
            self.assertEqual(os.stat(self.root / "snapshot" / name).st_mode & 0o777, 0o600)

    def test_more_than_twenty_pages_uses_ckr11_budget_not_adapter_aggregate_bound(self):
        pages = [{"results": [{"last_edited_time": "2026-12-10T00:00:00Z"}],
                  "has_more": i < 21, "next_cursor": f"next-{i}" if i < 21 else None}
                 for i in range(22)]
        queries = [self.query] + [{**self.query, "start_cursor": f"next-{i}"}
                                  for i in range(21)]
        info = self.invoke(pages=pages, queries=queries)
        self.assertEqual(info["pages"], 22)
        self.assertEqual(info["rows"], 22)

    def test_over_orchestrator_page_bound_refused_before_receipt(self):
        pages = [{"results": [{}], "has_more": True, "next_cursor": f"next-{i}"}
                 for i in range(33)]
        queries = [self.query] + [{**self.query, "start_cursor": f"next-{i}"}
                                  for i in range(32)]
        with self.assertRaisesRegex(subject.Refusal, "capture-page-or-count-overbound"):
            self.invoke(pages=pages, queries=queries)
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_canonical_fallback_cannot_publish_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(state="unavailable-safe-fallback")
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_no_page_cannot_publish_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(pages=[], queries=[])

    def test_missing_completed_provider_page_cannot_publish_receipt(self):
        pages = self.pages()
        pages[-1]["has_more"] = True
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(pages=pages)

    def test_orchestrator_reports_incomplete_cannot_publish_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(incomplete="repeated-cursor")

    def test_dispatch_count_mismatch_refused(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(count=1)

    def test_noncanonical_query_never_dispatches_provider(self):
        query = {**self.query, "filter": {"and": []}}
        with self.assertRaisesRegex(subject.Refusal, "capture-noncanonical-query"):
            self.invoke(queries=[query], pages=[self.pages()[0]])
        self.assertEqual([x[0] for x in self.calls], ["orchestrator"])

    def test_malformed_page_refused_before_receipt(self):
        pages = [None]
        with self.assertRaisesRegex(subject.Refusal, "capture-page-invalid"):
            self.invoke(queries=[self.query], pages=pages)

    def test_private_parent_must_be_owner_only(self):
        public = self.root / "world"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        with self.assertRaisesRegex(subject.Refusal, "private-parent-not-owner-only"):
            self.invoke(output=public / "snapshot")

    def test_existing_or_symlink_destination_refused(self):
        path = self.root / "snapshot"
        path.mkdir()
        with self.assertRaises(FileExistsError):
            self.invoke(output=path)
        path.rmdir()
        path.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(subject.Refusal, "private-path-symlink"):
            self.invoke(output=path)

    def test_no_self_issued_digest(self):
        self.invoke()
        self.assertFalse((self.root / "snapshot/approved_receipt_sha256").exists())

    def test_completed_unmatched_request_may_be_insufficient(self):
        info = self.invoke(state="insufficient")
        self.assertEqual(info["pages"], 2)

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