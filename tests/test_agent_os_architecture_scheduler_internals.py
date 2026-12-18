"""LikeC4 Scheduler internals: exact-source links and non-authorizing views."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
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
        for edge in self.profile["verified_static_calls"]:
            self.assertIn(f"/blob/{self.sha}/", edge["url"])
            self.assertGreater(edge["source_line"], 0)
            self.assertEqual(edge["type"], "ast-call-name")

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

    def test_four_focused_views_are_compiled_into_existing_model(self):
        diagram = arch.generate_likec4({
            "head_sha": self.sha, "nodes": [], "edges": [],
            "scheduler_internals": self.profile,
        })
        for view in self.profile["views"]:
            self.assertIn(f"view {view} {{", diagram)
        self.assertIn("view index {", diagram)
        self.assertIn("internal_method_worker_claimed", diagram)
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
