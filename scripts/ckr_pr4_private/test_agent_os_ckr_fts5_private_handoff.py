"""Synthetic controls: the CKR11 orchestrator, not this script, owns cursors."""
import ast
import importlib.util
import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
import sys
import types
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location(
    "private_handoff", HERE / "agent_os_ckr_fts5_private_handoff.py"
)
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


class ImportBoundaryTests(unittest.TestCase):
    def test_private_script_uses_composition_not_direct_scheduler_import(self):
        """The focused suite must catch the #4322 packaging regression."""
        tree = ast.parse(Path(subject.__file__).read_text(encoding="utf-8"))
        direct = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                direct.extend(
                    alias.name for alias in node.names
                    if alias.name == "workflow_scheduler"
                    or alias.name.startswith("workflow_scheduler.")
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                module = node.module or ""
                if module == "workflow_scheduler" or module.startswith("workflow_scheduler."):
                    direct.append(module)
        self.assertEqual(direct, [])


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
               state="sufficient", count=None, incomplete=None, provider_evidence=None):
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
            canonical_orchestrator, max_pages=max_pages,
            provider_evidence=provider_evidence)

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

    def test_provider_status_evidence_recorded_in_receipt(self):
        statuses = ["complete", "not-reported"]
        self.invoke(provider_evidence=statuses)
        receipt = json.loads((self.root / "snapshot/receipt.json").read_text())
        self.assertEqual(receipt["provider_completion_evidence"], {
            "pages_checked": 2, "reported_complete": 1, "not_reported": 1,
        })

    def test_missing_provider_check_cannot_publish_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(provider_evidence=["complete"])
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_noncomplete_provider_check_cannot_publish_receipt(self):
        with self.assertRaisesRegex(subject.Refusal, "canonical-snapshot-incomplete"):
            self.invoke(provider_evidence=["complete", "partial"])
        self.assertFalse((self.root / "snapshot/receipt.json").exists())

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
        for child in run.call_args_list:
            argv = child.args[0]
            self.assertEqual(argv[:2], [sys.executable, str(Path(subject.__file__).resolve())])
            self.assertIn("_evaluate-pinned", argv)
            self.assertEqual(argv[argv.index("--checkout") + 1], str(self.root))
            self.assertEqual(child.kwargs["cwd"], self.root)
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


class ProviderCompletionTests(unittest.TestCase):
    """The provider status is checked before Notion's page projection drops it."""

    def setUp(self):
        class FakeNotionAdapter:
            def __init__(self):
                self.page = {}
            def _post_query_data_source(self, *args, **kwargs):
                return self.page

        self.adapter = subject._provider_complete_adapter(FakeNotionAdapter, ValueError)

    def test_explicit_complete_can_be_projected(self):
        self.adapter.page = {"results": [], "has_more": False, "next_cursor": None,
                             "request_status": {"type": "complete"}}
        page = self.adapter._post_query_data_source("source", {})
        # Canonical route projects request_status away. The guard already ran.
        projected = {key: page[key] for key in ("results", "has_more", "next_cursor")}
        self.assertNotIn("request_status", projected)
        self.assertEqual(self.adapter.provider_status_evidence, ["complete"])

    def test_non_complete_status_refuses_even_with_terminal_cursor(self):
        for status in ({"type": "partial"}, {"type": "processing"}, None, {}, "complete"):
            self.adapter.page = {"results": [], "has_more": False, "next_cursor": None,
                                 "request_status": status}
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "incomplete"):
                self.adapter._post_query_data_source("source", {})
        self.assertEqual(self.adapter.provider_status_evidence, [])

    def test_optional_absent_status_is_recorded_honestly(self):
        self.adapter.page = {"results": [], "has_more": False, "next_cursor": None}
        self.adapter._post_query_data_source("source", {})
        self.assertEqual(self.adapter.provider_status_evidence, ["not-reported"])

    def test_provider_malformed_response_refused(self):
        self.adapter.page = []
        with self.assertRaisesRegex(ValueError, "malformed"):
            self.adapter._post_query_data_source("source", {})
        self.assertEqual(self.adapter.provider_status_evidence, [])


class DefaultTransportCaptureTests(unittest.TestCase):
    """Exercise the actual HTTP decoder, adapter, read composition, and CKR11."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.root.chmod(0o700)

    def _run(self, response):
        import io
        import urllib.request
        from agent_memory_context_manager.coding_knowledge_selection import (
            CodingKnowledgeRequest, RetrievalEscalation,
        )
        from agent_memory_context_manager import lesson_retrieval_orchestrator as orchestrator
        from agent_os_execution_service import lesson_reader_composition as composition

        request = CodingKnowledgeRequest(
            task_reference="issue:#4318",
            ecosystem_hints=("python",),
            capability_keywords=("testing",),
            target_path_hints=(),
            canonical_rule_refs=(),
            known_knowledge_refs=(),
            specialized_knowledge_required=True,
        )
        query = orchestrator.build_escalation_query(
            request, RetrievalEscalation.WORKSPACE_SEARCH,
        )
        calls = []
        responses = response if isinstance(response, list) else [response]

        def synthetic_http(request_object, *, timeout):
            self.assertEqual(request_object.get_method(), "POST")
            self.assertIn("/data_sources/synthetic-source/query", request_object.full_url)
            payload = json.loads(request_object.data)
            self.assertEqual(payload["page_size"], 100)
            if calls:
                self.assertEqual(payload.get("start_cursor"), "synthetic-cursor")
            else:
                self.assertNotIn("start_cursor", payload)
            index = len(calls)
            self.assertLess(index, len(responses), "Unexpected extra provider read")
            calls.append(request_object.full_url)
            page = responses[index]
            return io.BytesIO(page if isinstance(page, bytes)
                              else json.dumps(page).encode("utf-8"))

        adapter = subject._provider_complete_adapter(
            composition.NotionReadOnlyAdapter, composition.NotionReadOnlyAdapterError,
        )
        # The actual adapter's *default* HTTP transport is exercised; only
        # urllib's final network boundary is replaced by an offline response.
        with patch("urllib.request.urlopen", synthetic_http):
            route = composition.resolve_lesson_read_route(
                data_source_id="synthetic-source", adapter=adapter,
            )
            self.assertIsNotNone(route.execute_read)
            try:
                outcome = subject._capture_with_canonical_retrieval(
                    self.root / "snapshot", request, query, route.execute_read,
                    orchestrator.orchestrate_lesson_retrieval,
                    max_pages=orchestrator.SNAPSHOT_MAX_PAGES,
                    provider_evidence=adapter.provider_status_evidence,
                )
            except subject.Refusal as error:
                return None, str(error), calls, adapter.provider_status_evidence
            return outcome, None, calls, adapter.provider_status_evidence

    def test_default_http_terminal_partial_provider_status_cannot_write_receipt(self):
        secret = "synthetic-private-notion-provider-text"
        for status in ({"type": "partial"}, {"type": "processing"}, None):
            with self.subTest(status=status):
                # Each case gets a fresh output path because incomplete
                # captures deliberately leave their private directory behind.
                with tempfile.TemporaryDirectory() as temp:
                    self.root = Path(temp)
                    self.root.chmod(0o700)
                    outcome, reason, calls, evidence = self._run({
                        "results": [], "has_more": False, "next_cursor": None,
                        "request_status": status, "request_id": secret,
                    })
                    self.assertIsNone(outcome)
                    self.assertEqual(reason, "canonical-snapshot-incomplete")
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(evidence, [])
                    self.assertFalse((self.root / "snapshot/receipt.json").exists())
                    self.assertFalse((self.root / "snapshot/page_000.json").exists())
                    self.assertNotIn(secret, reason)

    def test_default_http_late_partial_status_refuses_entire_snapshot(self):
        outcome, reason, calls, evidence = self._run([
            {"results": [], "has_more": True, "next_cursor": "synthetic-cursor",
             "request_status": {"type": "complete"}},
            {"results": [], "has_more": False, "next_cursor": None,
             "request_status": {"type": "partial"}},
        ])
        self.assertIsNone(outcome)
        self.assertEqual(reason, "canonical-snapshot-incomplete")
        self.assertEqual(len(calls), 2)
        self.assertEqual(evidence, ["complete"])
        self.assertFalse((self.root / "snapshot/receipt.json").exists())
        self.assertFalse((self.root / "snapshot/page_000.json").exists())

    def test_default_http_malformed_pagination_fails_closed(self):
        for bad in (
            {"results": [], "next_cursor": None},
            {"results": [], "has_more": "false", "next_cursor": None},
            {"results": [], "has_more": True},
        ):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as temp:
                self.root = Path(temp)
                self.root.chmod(0o700)
                outcome, reason, calls, evidence = self._run(bad)
                self.assertIsNone(outcome)
                self.assertEqual(reason, "canonical-snapshot-incomplete")
                self.assertEqual(len(calls), 1)
                self.assertEqual(evidence, ["not-reported"])
                self.assertFalse((self.root / "snapshot/receipt.json").exists())

    def test_default_http_invalid_json_never_writes_receipt(self):
        outcome, reason, calls, evidence = self._run(b"not-json-private-provider-data")
        self.assertIsNone(outcome)
        self.assertEqual(reason, "canonical-snapshot-incomplete")
        self.assertEqual(len(calls), 1)
        self.assertEqual(evidence, [])
        self.assertFalse((self.root / "snapshot/receipt.json").exists())
        self.assertNotIn("private-provider-data", reason)

    def test_default_http_complete_provider_status_creates_bounded_private_receipt(self):
        outcome, reason, calls, evidence = self._run({
            "results": [], "has_more": False, "next_cursor": None,
            "request_status": {"type": "complete"},
        })
        self.assertIsNone(reason)
        self.assertEqual((outcome["pages"], outcome["rows"]), (1, 0))
        self.assertEqual(len(calls), 1)
        self.assertEqual(evidence, ["complete"])
        receipt = json.loads((self.root / "snapshot/receipt.json").read_text())
        self.assertEqual(receipt["provider_completion_evidence"], {
            "pages_checked": 1, "reported_complete": 1, "not_reported": 0,
        })
        self.assertEqual(receipt["complete"], True)
        self.assertEqual(os.stat(self.root / "snapshot/receipt.json").st_mode & 0o777, 0o600)

    def test_default_http_absent_optional_status_is_not_positive_provider_evidence(self):
        outcome, reason, calls, evidence = self._run({
            "results": [], "has_more": False, "next_cursor": None,
        })
        self.assertIsNone(reason)
        self.assertEqual(len(calls), 1)
        self.assertEqual(outcome["pages"], 1)
        self.assertEqual(evidence, ["not-reported"])
        receipt = json.loads((self.root / "snapshot/receipt.json").read_text())
        self.assertEqual(receipt["provider_completion_evidence"], {
            "pages_checked": 1, "reported_complete": 0, "not_reported": 1,
        })


class PinnedWorkerTests(unittest.TestCase):
    def test_internal_worker_checks_checkout_before_imports(self):
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp)
            proc = subprocess.run([
                sys.executable, str(Path(subject.__file__).resolve()),
                "--checkout", str(checkout), "--request", str(checkout / "absent.json"),
                "_evaluate-pinned", "--snapshot", str(checkout),
                "--approved-receipt-sha256", "a" * 64,
            ], capture_output=True, check=False)
            self.assertEqual(proc.returncode, 2)
            response = json.loads(proc.stdout)
            self.assertEqual(response["status"], "blocked")
            self.assertIn(response["reason"], {
                "pinned-checkout-unverifiable", "pinned-checkout-mismatch",
            })

    def test_worker_checks_all_evaluator_module_origins(self):
        manager = types.ModuleType("agent_memory_context_manager")
        fake_modules = {}
        for name in ("lesson_fts5_replay", "lesson_fts5_shadow",
                     "lesson_retrieval_orchestrator", "lesson_activation_bridge",
                     "coding_knowledge_selection", "lesson_preflight"):
            module = types.ModuleType(f"agent_memory_context_manager.{name}")
            module.__file__ = f"/tmp/not-the-pinned-checkout/{name}.py"
            setattr(manager, name, module)
            fake_modules[module.__name__] = module
        fake_modules["agent_memory_context_manager"] = manager
        args = SimpleNamespace(request=Path("request.json"), snapshot=Path("snapshot"),
                               approved_receipt_sha256="a" * 64)
        with patch.dict(sys.modules, fake_modules):
            with self.assertRaisesRegex(subject.Refusal, "unpinned-runtime-import"):
                subject._evaluate_pinned(args, Path("/tmp/expected-checkout"))


class RequestBytesTests(unittest.TestCase):
    def test_original_public_request_is_pinned_including_one_trailing_lf(self):
        public_envelope = {
            "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 4318,
            "task_reference": "PR #4318 exact head ca10b3f454319104c0a85c49d263c9f623b090af; linked issue #4310. Post-#4320-merge live read-only CKR6 assessment for the existing lesson-card repair: independently assess source URL identity, applicability rationale, and changed-code anchors. No coding dispatch, merge, flag change, or Notion write.",
            "target_path_hints": [
                "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_card_evidence.py",
                "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py",
            ],
            "capability_keywords": [
                "Notion source URL identity validation", "CKR6 card applicability evidence",
                "read-only PR issue linkage",
            ],
            "canonical_rule_refs": ["https://github.com/Blummer92/agent-os/issues/4310"],
        }
        compact_json = json.dumps(public_envelope, separators=(",", ":"), ensure_ascii=False)
        self.assertNotEqual(sha256(compact_json.encode()).hexdigest(), subject.REQUEST_SHA256)
        self.assertEqual(sha256((compact_json + "\n").encode()).hexdigest(), subject.REQUEST_SHA256)


if __name__ == "__main__":
    unittest.main()