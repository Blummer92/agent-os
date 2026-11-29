"""Family C checker controls; native observation requires the exact pinned wheel."""
import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HARNESS = Path(__file__).resolve().parents[1] / "scripts/ast-grep-qualification/run_qualification.py"
SPEC = importlib.util.spec_from_file_location("phaseb_c_harness", HARNESS)
qual = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qual)
PAIRS = {p["id"]: p for p in qual._DEFECT_PAIRS if p["family"] == "C"}
KINDS = {"kind_by_pattern": {"def": "function_definition", "call": "call"}}


class FixtureNode:
    """Minimal native-shape double, not a substitute for native execution."""
    def __init__(self, kind, source, bounds, children=(), name=None):
        self._kind, self.source, self.bounds = kind, source, bounds
        self._children, self._name = tuple(children), name
        self._parent = None
        for child in self._children:
            child._parent = self

    def kind(self):
        return self._kind

    def children(self):
        return self._children

    def parent(self):
        return self._parent

    def field(self, name):
        return self._name if name == "name" else None

    def range(self):
        l0, c0, l1, c1 = self.bounds
        return SimpleNamespace(start=SimpleNamespace(line=l0, column=c0),
                               end=SimpleNamespace(line=l1, column=c1))

    def text(self):
        lines = self.source.splitlines(keepends=True)
        l0, c0, l1, c1 = self.bounds
        if l0 == l1:
            return lines[l0][c0:c1]
        return lines[l0][c0:] + "".join(lines[l0 + 1:l1]) + lines[l1][:c1]


def double_for(source):
    lines = source.splitlines()
    identifier = FixtureNode("identifier", source, (0, 1, 0, len(lines[0])))
    decor = FixtureNode("decorator", source, (0, 0, 0, len(lines[0])), (identifier,))
    symbol = FixtureNode("identifier", source, (1, 4, 1, 17))
    function = FixtureNode("function_definition", source, (1, 0, 2, len(lines[2])),
                           (symbol,), symbol)
    wrapper = FixtureNode("decorated_definition", source, (0, 0, 2, len(lines[2])),
                          (decor, function))
    return wrapper, function, decor


def checker_inputs(pair, evidence=qual._p2_c_node_evidence):
    actual = qual.changed_lines(pair["before"], pair["after"])
    changed = {"base": actual["base_changed_lines"], "head": actual["head_changed_lines"],
               "status": actual["status"]}
    findings = [{"side": side,
                 "decorated_evidence": evidence(pair[side], double_for(pair[side])[0])}
                for side in ("before", "after")]
    return findings, changed


class FamilyCEngineDouble(qual.Engine):
    """Observe convention routing and ledger wiring without claiming engine evidence."""
    def parse(self, source, language):
        self.record_invocation(operation="test-double-parse", native_operation="test-double",
                               language=language)
        wrapper, function, _ = double_for(source)
        return SimpleNamespace(find_all=lambda **kwargs: (
            [] if kwargs.get("kind") == "call" else
            [wrapper] if (kwargs.get("kind") == "decorated_definition" or
                          kwargs.get("pattern", "").startswith("@")) else [function]))


def run_family_c(engine):
    with patch.object(qual, "_DEFECT_PAIRS", list(PAIRS.values())):
        rows, junit, _, _ = qual.phase2_defect(engine, None, lambda: False, KINDS)
    return ({(row.get("pair_id"), row["convention"]): row["status"]
             for row in rows if row.get("family") == "C"}, junit)


def expected_family_c_statuses():
    return {(pair, mode): "observed-pass" for pair in PAIRS
            for mode in ("kind", "pattern", "derivation")}


class FamilyCCheckerTests(unittest.TestCase):
    def test_frozen_positive_and_both_negative_controls(self):
        for case_id, pair in PAIRS.items():
            with self.subTest(case_id=case_id):
                findings, changed = checker_inputs(pair)
                proof = qual._p2_c_frozen_check(pair["frozen"], findings, changed)
                self.assertTrue(proof["passed"], proof)
                self.assertEqual(changed["base"], pair["frozen"]["changed_lines"])
                self.assertEqual(changed["head"], pair["frozen"]["changed_lines"])
                self.assertEqual([(s["line_start"], s["line_end"]) for s in proof["citations"]],
                                 [(1, 3), (1, 3)])

    def test_alone_either_side_or_duplicate_evidence_refuses(self):
        pair = PAIRS["C-P"]
        rows, changed = checker_inputs(pair)
        for broken in (rows[:1], rows[1:], [*rows, rows[0]]):
            with self.subTest(broken=broken):
                self.assertFalse(qual._p2_c_frozen_check(pair["frozen"], broken, changed)["passed"])

    def test_bare_definition_and_unrelated_parent_refuse(self):
        source = PAIRS["C-P"]["before"]
        wrapper, function, decor = double_for(source)
        self.assertIn("error", qual._p2_c_node_evidence(source, function))
        self.assertEqual(qual._p2_c_parent_evidence(source, function),
                         qual._p2_c_node_evidence(source, wrapper))
        wrong_definition = FixtureNode("function_definition", source, (1, 4, 2, 14))
        wrong_definition._parent = wrapper
        self.assertIn("error", qual._p2_c_parent_evidence(source, wrong_definition))
        wrapper._children = (function,)
        self.assertIn("error", qual._p2_c_node_evidence(source, wrapper))
        self.assertEqual(decor.kind(), "decorator")

    def test_same_decorator_when_change_expected_and_changed_when_stable_refuse(self):
        for case_id in ("C-P", "C-N1"):
            pair = PAIRS[case_id]
            findings, changed = checker_inputs(pair)
            before, after = [x["decorated_evidence"] for x in findings]
            if pair["frozen"]["decorator_changed"]:
                after["decorators"] = copy.deepcopy(before["decorators"])
            else:
                after["decorators"][0]["node_sha256"] = "incorrect"
            proof = qual._p2_c_frozen_check(pair["frozen"], findings, changed)
            self.assertFalse(proof["checks"]["decorator_changed"])
            self.assertFalse(proof["passed"])

    def test_union_of_side_changes_does_not_authorize_citation(self):
        pair = PAIRS["C-N2"]
        rows, changed = checker_inputs(pair)
        changed["base"], changed["head"] = [1], [3]
        proof = qual._p2_c_frozen_check(pair["frozen"], rows, changed)
        self.assertFalse(proof["checks"]["changed_lines"])
        self.assertFalse(proof["passed"])

    def test_native_text_range_disagreement_refuses(self):
        source = PAIRS["C-P"]["before"]
        wrapper, _, decor = double_for(source)
        with patch.object(decor, "text", return_value="@wrong"):
            self.assertIn("error", qual._p2_c_node_evidence(source, wrapper))

    def test_exact_decorator_name_span_unchanged(self):
        pair = PAIRS["C-P"]
        rows, changed = checker_inputs(pair)
        rows[1]["decorated_evidence"]["decorator_names"][0]["start_column"] = 0
        proof = qual._p2_c_frozen_check(pair["frozen"], rows, changed)
        self.assertFalse(proof["checks"]["decorator_name_span"])
        self.assertFalse(proof["passed"])

    def test_conventions_route_independent_proof_paths_and_preserve_test_ids(self):
        engine = FamilyCEngineDouble()
        observed, junit = run_family_c(engine)
        self.assertEqual(observed, expected_family_c_statuses())
        self.assertEqual({case["name"] for case in junit},
                         {"defect-c-lineno-check"} | {
                             f"defect-{pair}-{mode}" for pair, mode in observed})
        self.assertEqual(qual.verify_invocation_ledger(engine.ledger, engine.invocations)["status"],
                         "observed-pass")

    def test_parent_evidence_loss_does_not_borrow_another_conventions_success(self):
        with patch.object(qual, "_p2_c_parent_evidence", return_value={"error": "mutated"}):
            observed, _ = run_family_c(FamilyCEngineDouble())
        expected = expected_family_c_statuses()
        expected.update({(pair, "derivation"): "observed-fail" for pair in PAIRS})
        self.assertEqual(observed, expected)


class FamilyCNativeTests(unittest.TestCase):
    def test_exact_pinned_engine_all_nine_family_c_conventions(self):
        engine = qual.Engine()
        try:
            engine.verify()
        except qual.EngineBlocked as exc:
            self.skipTest(str(exc))
        observed, junit = run_family_c(engine)
        self.assertEqual(observed, expected_family_c_statuses())
        self.assertEqual(len(junit), 10)
        self.assertEqual(qual.verify_invocation_ledger(engine.ledger, engine.invocations)["status"],
                         "observed-pass")


if __name__ == "__main__":
    unittest.main()
