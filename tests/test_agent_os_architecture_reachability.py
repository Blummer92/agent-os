"""Scope-aware source graph projection regression tests (no live I/O)."""
from __future__ import annotations

import unittest

from scripts import agent_os_architecture_reachability as reachability


HEAD = "a" * 40
FILE = "src/example.py"


def node(identifier: str, kind: str = "function") -> dict:
    return {
        "id": identifier, "kind": kind, "label": identifier.rsplit(".", 1)[-1],
        "file": FILE, "line": 1,
        "url": f"https://github.com/Blummer92/agent-os/blob/{HEAD}/{FILE}#L1",
    }


def edge(source: str, target: str, kind: str, evidence_class: str = "source-defined") -> dict:
    return {
        "from": source, "to": target, "type": kind, "evidence_class": evidence_class,
        "url": f"https://github.com/Blummer92/agent-os/blob/{HEAD}/{FILE}#L1",
    }


def graph(extra_nodes=(), extra_edges=()) -> dict:
    return {
        "repository": "Blummer92/agent-os", "head_sha": HEAD,
        "scope": "CKR6 + one-hop", "nodes": [
            node("job::ci::run", "job"), node("pkg.main"), node("pkg.reached"),
            node("pkg.unreferenced"), *extra_nodes,
        ], "edges": [
            edge("job::ci::run", "pkg.main", "declares-entrypoint"),
            edge("pkg.main", "pkg.reached", "static-use"), *extra_edges,
        ],
    }


class TestReachability(unittest.TestCase):
    def test_exact_scope_and_entrypoint_semantics(self):
        report = reachability.analyze(graph())
        self.assertEqual(report["commit"], HEAD)
        self.assertEqual(report["counts"]["workflow_declared_entrypoints"], 1)
        self.assertEqual(report["counts"]["statically_reachable_from_workflow_entrypoints"], 2)
        self.assertEqual(report["counts"]["no_incoming_reference_candidates"], 1)
        candidate, = report["candidates"]
        self.assertEqual(candidate["symbol"], "pkg.unreferenced")
        self.assertFalse(candidate["safe_to_delete"])
        self.assertFalse(candidate["production_dead_code_verified"])
        self.assertEqual(report["status"], "advisory-only-no-deletion-authority")

    def test_python_protocol_not_mistaken_for_dead_code(self):
        report = reachability.analyze(graph(extra_nodes=[node("pkg.Host.__call__", "method")]))
        protocol = next(c for c in report["candidates"] if c["symbol"] == "pkg.Host.__call__")
        self.assertTrue(protocol["possible_implicit_protocol"])
        self.assertFalse(protocol["safe_to_delete"])

    def test_non_source_edges_do_not_forge_production_callers(self):
        report = reachability.analyze(graph(extra_edges=[
            edge("pkg.main", "pkg.unreferenced", "static-use", "runtime-verified"),
        ]))
        self.assertEqual(report["counts"]["no_incoming_reference_candidates"], 1)

    def test_external_declaration_is_not_a_workflow_root(self):
        report = reachability.analyze(graph(extra_edges=[
            edge("pkg.reached", "pkg.unreferenced", "declares-entrypoint"),
        ]))
        self.assertEqual(report["counts"]["workflow_declared_entrypoints"], 1)
        self.assertEqual(report["counts"]["no_incoming_reference_candidates"], 1)

    def test_a_caller_outside_the_focused_scope_is_still_a_reference(self):
        data = {**graph(), "referenced_outside_scope": ["pkg.unreferenced"]}
        self.assertEqual(reachability.analyze(data)["candidates"], [])

    def test_minimal_model_without_repository_identity_is_projected(self):
        data = graph()
        del data["repository"]
        self.assertEqual(reachability.analyze(data)["repository"], "unknown")

    def test_cycle_terminates_and_is_not_mistaken_for_unreferenced(self):
        report = reachability.analyze(graph(extra_nodes=[node("pkg.cycle")], extra_edges=[
            edge("pkg.reached", "pkg.cycle", "static-use"),
            edge("pkg.cycle", "pkg.reached", "static-use"),
        ]))
        self.assertEqual(report["counts"]["statically_reachable_from_workflow_entrypoints"], 3)
        self.assertEqual(report["counts"]["no_incoming_reference_candidates"], 1)

    def test_independent_likec4_view_never_invents_relationships(self):
        report = reachability.analyze(graph(extra_nodes=[node("pkg.Host.__post_init__", "method")]))
        declarations, shown = reachability.render_likec4(report)
        view = reachability.render_view(shown)
        self.assertEqual(len(shown), 2)
        self.assertTrue(any("#candidate" in line for line in declarations))
        self.assertTrue(any("NO SCOPED INCOMING REFERENCE" in line for line in declarations))
        self.assertFalse(any(" -> " in line for line in declarations + view))
        self.assertTrue(any("view unreferenced_candidates" in line for line in view))

    def test_duplicate_symbols_fail_closed(self):
        data = graph()
        data["nodes"].append(data["nodes"][0])
        with self.assertRaisesRegex(ValueError, "duplicate-symbol"):
            reachability.analyze(data)

    def test_bad_view_limit_fails(self):
        with self.assertRaisesRegex(ValueError, "view-limit-invalid"):
            reachability.review_subset(reachability.analyze(graph()), limit=100)


if __name__ == "__main__":
    unittest.main()
