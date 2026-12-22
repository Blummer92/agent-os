"""Exact-head, non-authorizing tests for the existing map's storage choice view."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts import agent_os_architecture_live as live
from scripts import agent_os_architecture_snapshot as snapshot
from scripts import agent_os_architecture_storage_choices as storage

SHA = "a" * 40


def fixture_source(path: str) -> str:
    if path.endswith("sqlite_repository.py"):
        return (
            "class SQLiteRepository:\n"
            "    def try_claim_execution(self): pass\n"
            "    def reserve_coding_worker_launch(self): pass\n"
            "    def read_unconfirmed_coding_worker_claim(self): pass\n"
            "    def settle_unconfirmed_execution(self): pass\n"
        )
    if path.endswith("execution/executor.py"):
        return "class Executor:\n    def execute(self): pass\n"
    if path.endswith("ckr6_scheduler_dispatch.py"):
        return "def require_protected_scheduler_store(): pass\n"
    if path.endswith("agent-os-actions-qa-runner.yml"):
        return "jobs:\n  test:\n    runs-on: ubuntu-latest\n"
    if path.endswith("agent-os-ckr6-prewrite.yml"):
        return "jobs:\n  claim-bound-coding:\n    runs-on: [self-hosted, agent-os-ckr6-protected]\n"
    raise FileNotFoundError(path)


class StorageChoiceContract(unittest.TestCase):
    def test_source_links_are_exact_head_and_options_never_claim_runtime(self):
        profile = storage.build(head=SHA, read_committed=fixture_source)
        self.assertEqual(len(storage.ANCHORS), profile["source_defined_count"])
        self.assertEqual(len(profile["choices"]), 3)
        self.assertEqual({r["id"] for r in profile["choices"]},
                         {"persistent_sqlite", "managed_database", "github_native"})
        for row in profile["anchors"]:
            self.assertEqual(row["status"], "source-defined")
            self.assertTrue(row["url"].startswith(
                f"https://github.com/Blummer92/agent-os/blob/{SHA}/"))
            self.assertRegex(row["url"], r"#L[1-9][0-9]*$")
        for field in ("runtime_verified", "deployed_host_verified",
                      "managed_backend_verified", "github_native_claim_verified",
                      "cross_runner_claim_verified", "execution_authorized",
                      "production_activated"):
            self.assertIs(profile[field], False)
        expected = {k: v for k, v in profile.items() if k != "evidence_sha256"}
        digest = sha256(json.dumps(
            expected, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        self.assertEqual(profile["evidence_sha256"], digest)

    def test_missing_symbol_does_not_receive_invented_link(self):
        def missing(path):
            if path.endswith("sqlite_repository.py"):
                return "class DifferentRepository: pass\n"
            return fixture_source(path)
        result = storage.build(head=SHA, read_committed=missing)
        for row in result["anchors"]:
            if row["file"].endswith("sqlite_repository.py"):
                self.assertEqual(row["status"], "not-in-source")
                self.assertIsNone(row["url"])
        self.assertFalse(result["cross_runner_claim_verified"])

    def test_unavailable_source_is_not_treated_as_runtime_absence(self):
        def unavailable(_):
            raise OSError("GitHub source unavailable")
        result = storage.build(head=SHA, read_committed=unavailable)
        self.assertEqual(result["source_defined_count"], 0)
        self.assertTrue(all(a["status"] == "not-in-source" for a in result["anchors"]))
        self.assertFalse(result["execution_authorized"])

    def test_wrong_commit_or_repository_refused(self):
        for bad_sha in ("not-a-sha", "b" * 39, "A" * 40):
            with self.assertRaises(ValueError):
                storage.build(head=bad_sha, read_committed=fixture_source)
        with self.assertRaises(ValueError):
            storage.build(head=SHA, read_committed=fixture_source, repo="other/repo")

    def test_existing_likec4_model_includes_dedicated_view(self):
        profile = storage.build(head=SHA, read_committed=fixture_source)
        model = {"head_sha": SHA, "nodes": [], "edges": [],
                 "scheduler_storage_decision": profile}
        dsl = live.generate_likec4(model)
        self.assertIn("view index {", dsl)
        self.assertIn("view scheduler_state_options {", dsl)
        self.assertIn("include storage_option_managed_database", dsl)
        self.assertIn("include storage_option_github_native", dsl)
        self.assertIn("include storage_claim", dsl)
        self.assertIn("#candidate", dsl)
        self.assertIn("#source_defined", dsl)
        self.assertIn(f"/blob/{SHA}/", dsl)
        self.assertNotIn("runtime-verified", dsl)

    def test_snapshot_query_reuses_same_evidence_not_another_scanner(self):
        profile = storage.build(head=SHA, read_committed=fixture_source)
        model = {
            "head_sha": SHA, "repository": live.REPO, "nodes": [], "edges": [],
            "scheduler_storage_decision": profile,
        }
        projection = snapshot.build_query(model)
        self.assertEqual(projection["query/paths/scheduler-state-options.json"], profile)
        listed = {row["name"]: row for row in projection["query/index.json"]["paths"]}
        self.assertEqual(listed["scheduler-state-options"]["file"],
                         "query/paths/scheduler-state-options.json")
        self.assertEqual(projection["query/index.json"]["commit"], SHA)
        model["scheduler_storage_decision"] = dict(profile, execution_authorized=True)
        with self.assertRaises(snapshot.SnapshotInvalid):
            snapshot.build_query(model)

    def test_real_repository_symbols_are_in_committed_source(self):
        # Uses the same git show exact-HEAD reader as the production generator.
        root = Path(__file__).resolve().parents[1]
        head = live.git_head(root)
        profile = storage.build(
            head=head,
            read_committed=lambda p: live.committed_source(root, head, p),
        )
        needed = {"store", "claim", "launch_reservation", "recovery", "settlement"}
        found = {row["id"] for row in profile["anchors"]
                 if row["status"] == "source-defined"}
        self.assertTrue(needed <= found, f"missing canonical claim anchors: {needed-found}")
        self.assertFalse(profile["execution_authorized"])


if __name__ == "__main__":
    unittest.main()
