"""LikeC4 Scheduler internals: exact-source links and non-authorizing views."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import unittest

from scripts import agent_os_architecture_live as arch
from scripts import agent_os_architecture_snapshot as snap
from scripts import agent_os_architecture_scheduler_internals as detail


class SchedulerInternalsDiagram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.sha = arch.git_head(cls.root)
        cls.profile = detail.build(
            head=cls.sha,
            read_committed=lambda path: arch.committed_source(cls.root, cls.sha, path),
        )

    def test_curated_reference_shapes_are_distinct(self):
        self.assertTrue(all(len(edge) == 3 for edge in detail.CLASS_REFERENCES))
        self.assertTrue(all(len(edge) == 2 for edge in detail.REFERENCES))
        self.assertIn(("executor", "repository", "SQLiteRepository"), detail.CLASS_REFERENCES)

    def test_all_classes_and_critical_methods_resolve_against_real_commit(self):
        for collection in ("objects", "methods", "state_fields"):
            unresolved = [n["id"] for n in self.profile[collection] if n["status"] != "source-defined"]
            self.assertEqual(unresolved, [], f"{collection} unresolved: {unresolved}")
            for node in self.profile[collection]:
                self.assertIn(f"/blob/{self.sha}/", node["url"])
                self.assertTrue(node["url"].endswith(f"#L{node['line']}"))
                self.assertGreater(node["line"], 0)
                source = arch.committed_source(self.root, self.sha, node["file"])
                self.assertLessEqual(node["line"], len(source.splitlines()))

    def test_actual_method_call_edges_are_ast_confirmed(self):
        calls = {(e["from"], e["to"]) for e in self.profile["verified_static_calls"]}
        self.assertIn(("execute", "acquire"), calls)
        self.assertIn(("acquire", "claim"), calls)
        self.assertIn(("worker_claimed", "reserve"), calls)
        self.assertIn(("worker_reconcile", "settle"), calls)
        # Normal settlement and the missing CKR6 recovery controller both
        # exist in source; their links are not invented flow arrows.
        for edge in (
            ("run_claimed", "complete"),
            ("run_claimed", "fail"),
            ("complete", "settle_task"),
            ("fail", "settle_task"),
            ("settle_task", "persist"),
            ("persist", "update"),
            ("ckr_route", "claim_token"),
            ("claim_token", "recover"),
            ("ckr_route", "worker_reconcile"),
        ):
            self.assertIn(edge, calls)
        for edge in self.profile["verified_static_calls"]:
            self.assertIn(f"/blob/{self.sha}/", edge["url"])
            self.assertGreater(edge["source_line"], 0)
            self.assertEqual(edge["type"], "ast-call-name")
            self.assertTrue(edge["receiver"] or edge["to"] == "claim_token")
            with self.subTest(edge=(edge["from"], edge["to"])):
                source_file = next(m["file"] for m in self.profile["methods"]
                                   if m["id"] == edge["from"])
                source = arch.committed_source(self.root, self.sha, source_file)
                # The evidence link must identify a true receiver.method call
                # on the referenced line, not merely the same method name.
                line = source.splitlines()[edge["source_line"] - 1]
                target = next(m["symbol"].split(".")[-1] for m in self.profile["methods"]
                              if m["id"] == edge["to"])
                self.assertIn((edge["receiver"] + "." if edge["receiver"] else "") + target, line)

    def test_operational_views_have_no_isolated_methods(self):
        lines, views = detail.render(self.profile)
        graph = "\n".join(lines)
        edges = re.findall(
            r"^  (internal_[A-Za-z0-9_]+) -> (internal_[A-Za-z0-9_]+) ",
            graph, re.MULTILINE,
        )
        target_views = {
            "scheduler_method_calls": 7,
            "scheduler_normal_settlement": 6,
            "scheduler_interrupted_recovery": 5,
        }
        for view in views:
            title = view[0]
            key = title.split()[1]
            if key not in target_views:
                continue
            listed = {line.strip().split()[-1] for line in view
                      if line.strip().startswith("include ")}
            self.assertEqual(len(listed), target_views[key], key)
            self.assertEqual(len(listed), sum(1 for line in view
                             if line.strip().startswith("include ")), key)
            connected = {source for source, target in edges
                         if source in listed and target in listed}
            connected.update(target for source, target in edges
                             if source in listed and target in listed)
            self.assertEqual(listed, connected, (key, sorted(listed - connected)))
        dispatch = next(x for x in views if x[0].startswith("  view scheduler_method_calls "))
        settlement = next(x for x in views if x[0].startswith("  view scheduler_normal_settlement "))
        recovery = next(x for x in views if x[0].startswith("  view scheduler_interrupted_recovery "))
        for unwanted in ("internal_method_task_lease", "internal_method_task_release",
                         "internal_method_adapter_execute", "internal_method_recover",
                         "internal_method_settle", "internal_method_persist"):
            self.assertNotIn("    include " + unwanted, dispatch)
        self.assertIn("    include internal_method_persist", settlement)
        self.assertIn("    include internal_method_ckr_route", recovery)
        self.assertIn("    include internal_method_worker_reconcile", recovery)

    def test_exact_receiver_prevents_false_method_links(self):
        import ast
        node = ast.parse(
            "def call():\n"
            "    other.read_unconfirmed_coding_worker_claim()\n"
            "    repository.read_unconfirmed_coding_worker_claim()\n"
        ).body[0]
        self.assertEqual(
            detail._call_line(node, "SQLiteRepository.read_unconfirmed_coding_worker_claim",
                              "repository"), 3,
        )
        self.assertIsNone(
            detail._call_line(node, "SQLiteRepository.read_unconfirmed_coding_worker_claim",
                              "self.repository"),
        )
        self.assertIsNone(
            detail._call_line(node, "SQLiteRepository.settle_unconfirmed_execution",
                              "repository"),
        )

    def test_ckr_controller_is_source_defined_and_not_an_agent_receipt(self):
        item = next(x for x in self.profile["methods"] if x["id"] == "ckr_route")
        self.assertEqual(item["file"], detail.CKR)
        self.assertTrue(item["url"].startswith(f"https://github.com/{arch.REPO}/blob/{self.sha}/"))
        self.assertIs(self.profile["runtime_verified"], False)
        self.assertIs(self.profile["provider_delivery_verified"], False)

    def test_exact_source_db_readback_connects_four_task_fields(self):
        mappings = self.profile["db_to_task_mappings"]
        expected = {
            ("db_status", "task_status"),
            ("db_lease", "task_lease"),
            ("db_payload", "task_payload"),
            ("db_idempotency", "task_idempotency"),
        }
        self.assertEqual({(m["from"], m["to"]) for m in mappings}, expected)
        source = arch.committed_source(self.root, self.sha, detail.REPO).splitlines()
        for mapping in mappings:
            self.assertEqual(mapping["source_method"], "SQLiteRepository.get_task")
            self.assertEqual(mapping["type"], "verified-db-to-task-readback")
            self.assertTrue(mapping["url"].endswith(f'#L{mapping["source_line"]}'))
            self.assertIn(f'/blob/{self.sha}/', mapping["url"])
            self.assertGreater(mapping["source_line"], 0)
            self.assertLessEqual(mapping["source_line"], len(source))

    def test_refuse_unproven_task_row_mapping(self):
        import ast
        proven = ast.parse(
            'class SQLiteRepository:\n'
            '    def get_task(self):\n'
            '        return Task(status=TaskStatus(row["status"]))\n'
        )
        incorrect = ast.parse(
            'class SQLiteRepository:\n'
            '    def get_task(self):\n'
            '        return Task(status=TaskStatus(row["other"]))\n'
        )
        self.assertIsNotNone(detail._row_to_task_mapping(proven, "status"))
        self.assertIsNone(detail._row_to_task_mapping(incorrect, "status"))
        self.assertIsNone(detail._row_to_task_mapping(incorrect, "payload"))

    def test_state_views_are_connected_and_overview_has_no_method_spaghetti(self):
        elements, views = detail.render(self.profile)
        import re
        edges = re.findall(
            r"^  (internal_[A-Za-z0-9_]+) -> (internal_[A-Za-z0-9_]+) ",
            "\n".join(elements), re.MULTILINE,
        )
        by_name = {view[0].split()[1]: view for view in views}
        expected = {
            "scheduler_state_variables": 13,
            "scheduler_task_state": 8,
            "scheduler_db_claim_state": 7,
            "scheduler_worker_recovery_state": 8,
        }
        for view_name, count in expected.items():
            included = {
                line.strip().split()[-1] for line in by_name[view_name]
                if line.strip().startswith("include ")
            }
            self.assertEqual(len(included), count, view_name)
            linked = {a for a, b in edges if a in included and b in included}
            linked.update(b for a, b in edges if a in included and b in included)
            self.assertEqual(linked, included, (view_name, included - linked))
        overview = "\n".join(by_name["scheduler_state_variables"])
        self.assertNotIn("internal_method_", overview)
        self.assertIn("internal_object_task", overview)
        self.assertIn("internal_object_repository", overview)
        self.assertIn("internal_state_db_token", overview)
        self.assertIn("internal_state_task_payload", overview)

    def test_task_attribute_does_not_invent_task_claim_token(self):
        states = {n["id"]: n for n in self.profile["state_fields"]}
        self.assertEqual(states["db_token"]["file"], detail.REPO)
        self.assertEqual(states["db_status"]["file"], detail.REPO)
        self.assertEqual(states["task_status"]["file"], detail.TASK)
        self.assertNotEqual(states["db_status"]["line"], states["task_status"]["line"])
        self.assertEqual(states["external_state"]["file"], detail.REPO)
        self.assertEqual(states["db_token"]["symbol"], "execution_claim_token")
        self.assertFalse(any(n["symbol"] == "Task.execution_claim_token"
                             for n in self.profile["state_fields"]))
        refs = {(e["from"], e["to"]) for e in self.profile["static_state_references"]}
        self.assertIn(("claim", "db_token"), refs)
        self.assertIn(("claim", "db_status"), refs)
        self.assertIn(("recover", "db_idempotency"), refs)
        self.assertIn(("reserve", "external_state"), refs)
        self.assertIn(("settle", "db_token"), refs)

    def test_nine_focused_views_are_compiled_into_existing_model(self):
        diagram = arch.generate_likec4({
            "head_sha": self.sha, "nodes": [], "edges": [],
            "scheduler_internals": self.profile,
        })
        for view in self.profile["views"]:
            self.assertIn(f"view {view} {{", diagram)
        self.assertIn("view index {", diagram)
        self.assertIn("internal_method_worker_claimed", diagram)
        self.assertIn("view scheduler_normal_settlement {", diagram)
        self.assertIn("view scheduler_interrupted_recovery {", diagram)
        self.assertIn("internal_method_ckr_route", diagram)
        self.assertIn("internal_state_db_token", diagram)
        self.assertIn("internal_state_db_status", diagram)
        self.assertIn("internal_state_task_status", diagram)
        self.assertIn("internal_object_repository", diagram)
        self.assertIn("ILLUSTRATIVE order - not a runtime trace", diagram)
        self.assertIn(f"/blob/{self.sha}/", diagram)
        self.assertNotIn("provider-delivery-confirmed", diagram)

    def test_snapshot_bounded_query_and_authority_tampering_refusal(self):
        graph = {
            "head_sha": self.sha, "repository": arch.REPO,
            "nodes": [], "edges": [], "scheduler_internals": self.profile,
        }
        projected = snap.build_query(graph)
        self.assertEqual(projected["query/paths/scheduler-internals.json"], self.profile)
        index = projected["query/index.json"]
        self.assertTrue(any(row["name"] == "scheduler-internals" for row in index["paths"]))
        graph["scheduler_internals"] = dict(self.profile, execution_authorized=True)
        with self.assertRaises(snap.SnapshotInvalid):
            snap.build_query(graph)
        # Tampered transaction evidence cannot be sealed as a runtime grant.
        rows = [dict(x) for x in self.profile["transaction_boundaries"]]
        rows[0]["runtime_verified"] = True
        graph["scheduler_internals"] = dict(self.profile, transaction_boundaries=rows)
        with self.assertRaises(snap.SnapshotInvalid):
            snap.build_query(graph)
        bad_edges = [dict(x) for x in self.profile["transaction_sequence_edges"]]
        bad_edges[0]["type"] = "runtime-observed"
        graph["scheduler_internals"] = dict(
            self.profile, transaction_sequence_edges=bad_edges
        )
        with self.assertRaises(snap.SnapshotInvalid):
            snap.build_query(graph)

    def test_missing_source_is_explicit_and_never_gets_fake_permalink(self):
        bad = detail.build(head=self.sha, read_committed=lambda path: "")
        self.assertTrue(all(n["url"] is None for group in
                            ("objects", "methods", "state_fields") for n in bad[group]))
        self.assertEqual(bad["verified_static_calls"], [])
        self.assertEqual(bad["static_state_references"], [])
        self.assertIs(bad["runtime_verified"], False)
        self.assertIs(bad["execution_authorized"], False)

    def test_bad_source_sha_and_foreign_repo_refused(self):
        with self.assertRaises(ValueError):
            detail.build(head="f" * 39, read_committed=lambda path: "")
        with self.assertRaises(ValueError):
            detail.build(head=self.sha, read_committed=lambda path: "", repo="other/repo")

    def test_transaction_guard_evidence_and_exact_head_links(self):
        rows = self.profile["transaction_boundaries"]
        self.assertEqual({r["id"] for r in rows}, set(detail.TRANSACTIONS))
        self.assertEqual(self.profile["transaction_source_defined"], 9)
        self.assertEqual(len(self.profile["transaction_sequence_edges"]), 10)
        for row in rows:
            self.assertEqual(row["status"], "source-guard-verified", row["id"])
            self.assertEqual(row["evidence_class"], "source-defined-guard")
            self.assertTrue(row["url"].startswith(f"https://github.com/{arch.REPO}/blob/{self.sha}/"))
            self.assertTrue(row["url"].split("#")[-1].startswith("L"))
            self.assertEqual(row["guard_proof"]["sql_fragments_verified"], row["guard_sql"])
            self.assertEqual(row["guard_proof"]["method_calls_verified"], row["guard_calls"])
            self.assertIs(row["runtime_verified"], False)
            self.assertIs(row["execution_authorized"], False)
        writes = {row["id"] for row in rows if row["kind"] == "write"}
        self.assertEqual(writes, {"claim", "reservation", "guidance", "normal", "terminal"})
        self.assertEqual({row["id"] for row in rows if row["kind"] == "read"}, {"readback"})
        self.assertEqual(next(row for row in rows if row["id"] == "readback")["writes"], [])

    def test_transaction_guards_are_from_sql_calls_not_comments(self):
        source = arch.committed_source(self.root, self.sha, detail.REPO)
        self.assertIn("execution_claim_token IS NULL", source)
        # Alter only the actual SQL guard in a synthetic, nonexecuted copy.
        start = source.index("    def try_claim_execution(")
        end = source.index("    def update_claimed_task(", start)
        method = source[start:end]
        self.assertIn("execution_claim_token IS NULL", method)
        changed = (source[:start]
                   + method.replace("execution_claim_token IS NULL",
                                    "execution_claim_token IS NOT NULL", 1)
                   + source[end:])
        self.assertNotEqual(changed, source)
        profile = detail.build(
            head=self.sha,
            read_committed=lambda path: changed if path == detail.REPO
                             else arch.committed_source(self.root, self.sha, path),
        )
        by_id = {t["id"]: t for t in profile["transaction_boundaries"]}
        self.assertEqual(by_id["claim"]["status"], "unverified")
        self.assertIsNone(by_id["claim"]["url"])
        self.assertEqual(profile["transaction_source_defined"], 8)
        self.assertTrue(all("claim" not in (e["from"], e["to"])
                            for e in profile["transaction_sequence_edges"]))
        dsl = arch.generate_likec4({
            "head_sha": self.sha, "nodes": [], "edges": [],
            "scheduler_internals": profile,
        })
        self.assertNotIn('internal_tx_claim = transaction', dsl)

    def test_transaction_map_connected_and_no_fake_direct_calls(self):
        elements, views = detail.render(self.profile)
        edges = re.findall(
            r"^  (internal_tx_[A-Za-z0-9_]+) -> (internal_tx_[A-Za-z0-9_]+) ",
            "\n".join(elements), re.MULTILINE,
        )
        grouped = {view[0].split()[1]: view for view in views}
        for title, expected_count in (
            ("scheduler_transaction_ownership", 9),
            ("scheduler_transaction_claim", 5),
            ("scheduler_transaction_recovery", 4),
        ):
            self.assertIn(title, grouped)
            included = {v.strip().split()[-1] for v in grouped[title]
                        if v.strip().startswith("include ")}
            self.assertEqual(len(included), expected_count, title)
            connected = {a for a,b in edges if a in included and b in included}
            connected.update(b for a,b in edges if a in included and b in included)
            self.assertEqual(included, connected, title)
            self.assertTrue(all(v.startswith("internal_tx_") for v in included))
        code = "\n".join(elements)
        self.assertIn("SCENARIO: one winner proceeds under held claim", code)
        self.assertIn("SOURCE ONLY, NOT RUNTIME", code)
        self.assertIn("OPTIONAL: prompt identity recorded once", code)
        for edge in self.profile["transaction_sequence_edges"]:
            self.assertEqual(edge["type"], "illustrative-conditional-sequence")
            self.assertIs(edge["runtime_verified"], False)
            self.assertNotIn(edge["label"], ("AST call-name only", "runtime-verified"))

    def test_transaction_fencing_and_recovery_are_separate(self):
        by_id = {t["id"]: t for t in self.profile["transaction_boundaries"]}
        claim, reserved = by_id["claim"], by_id["reservation"]
        self.assertIn("tasks.execution_claim_token", claim["writes"])
        self.assertIn("tasks.payload", reserved["writes"])
        self.assertIn("execution_claim_token IS NULL", claim["guard_sql"])
        self.assertIn("BEGIN IMMEDIATE", reserved["guard_sql"])
        self.assertIn("json_extract(payload, '$.external_execution_state')",
                      reserved["guard_sql"])
        normal = by_id["normal"]
        recovery = by_id["terminal"]
        self.assertIn("AND retry_count <= ?", normal["guard_sql"])
        self.assertIn("audit event", recovery["writes"])
        self.assertIn("_insert_event", recovery["guard_calls"])
        self.assertIn("lease_lock = NULL, execution_claim_token = NULL",
                      recovery["guard_sql"])
        self.assertEqual(by_id["readback"]["writes"], [])

    def test_deterministic_digest_no_runtime_inference(self):
        record = self.profile
        raw = json.dumps({k: v for k, v in record.items() if k != "evidence_sha256"},
                         sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(record["evidence_sha256"], sha256(raw).hexdigest())
        for key in ("runtime_verified", "cross_runner_claim_verified",
                    "provider_delivery_verified", "execution_authorized"):
            self.assertIs(record[key], False)
        self.assertEqual(len(record["illustrative_claim_recovery"]), 7)
        self.assertEqual(len({s["id"] for s in record["illustrative_claim_recovery"]}), 7)


if __name__ == "__main__":
    unittest.main()
