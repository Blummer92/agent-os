"""Regression controls for the YAML P1 assertion, independent of native installation."""
import copy
import hashlib
import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ast-grep-qualification/run_qualification.py"
SPEC = importlib.util.spec_from_file_location("ast_grep_qualification_yaml_subject", SCRIPT)
assert SPEC and SPEC.loader
HARNESS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HARNESS)


def fact(*path, value, line, span=None):
    span_digest = hashlib.sha256((value if span is None else span).encode()).hexdigest()
    return {"path": list(path), "key": path[-1], "key_line": line, "value": value,
            "pair_span": {"span_sha256": span_digest}}


class PinnedYamlP1(unittest.TestCase):
    def setUp(self):
        # Two list entries intentionally share a coarse flow descendant path.
        # The recorded native root span, not a first-wins descendant map,
        # proves that their containing focused_rules subtree is unchanged.
        common = [
            fact('"focused_rules"', line=8, value="<sequence>", span="[a, b]"),
            fact('"focused_rules"', '"name"', line=8, value='"a"'),
            fact('"focused_rules"', '"name"', line=9, value='"b"'),
        ]
        self.before = [fact('"aggregate_paths"', line=6, value='["a"]'), *common]
        self.after = [fact('"aggregate_paths"', line=6, value='["a","b"]'), *copy.deepcopy(common)]

    def check(self, status):
        result = HARNESS._p2_yaml_pinned_p1_check(self.before, self.after, 6)
        self.assertEqual(result["frozen_check"], status)
        return result

    def test_quoted_native_key_compares_by_content_without_rewriting_facts(self):
        original = copy.deepcopy((self.before, self.after))
        result = self.check("observed-pass")
        self.assertEqual(result["diff"], [{"path": ["aggregate_paths"],
                                          "before": '["a"]', "after": '["a","b"]'}])
        self.assertEqual((self.before, self.after), original)

    def test_unchanged_value_is_not_a_change(self):
        self.after = copy.deepcopy(self.before)
        self.after[0]["path"] = ["aggregate_paths"]
        self.check("observed-fail")

    def test_wrong_head_line_does_not_pass(self):
        self.after[0]["key_line"] = 7
        self.check("observed-fail")

    def test_same_leaf_at_nested_scope_does_not_pass(self):
        self.after[0]["path"] = ['"other"', '"aggregate_paths"']
        self.check("observed-fail")

    def test_duplicate_root_alias_does_not_pass(self):
        self.after.append(fact("aggregate_paths", line=7, value='["elsewhere"]'))
        result = self.check("observed-fail")
        self.assertEqual(result["duplicate_paths"]["after"], [["aggregate_paths"]])

    def test_extra_top_level_change_does_not_pass(self):
        self.after.append(fact('"unexpected"', line=7, value='"yes"'))
        self.check("observed-fail")

    def test_changed_focused_rules_with_same_root_shape_does_not_pass(self):
        self.after[1]["pair_span"] = fact("irrelevant", line=8, value="irrelevant",
                                         span="[a, c]")["pair_span"]
        self.after[3]["value"] = '"c"'
        result = self.check("observed-fail")
        self.assertEqual(result["changed_outside_root_spans"], [["focused_rules"]])

    def test_escaped_lookalike_is_not_silently_decoded(self):
        self.after[0]["path"] = [r'"\u0061ggregate_paths"']
        self.check("observed-fail")


if __name__ == "__main__":
    unittest.main()
