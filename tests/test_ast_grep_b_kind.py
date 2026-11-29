"""Regression and mutation controls for native kind result interpretation."""
from copy import deepcopy
import hashlib
import importlib.util
from pathlib import Path
import unittest


HARNESS = Path(__file__).resolve().parents[1] / "scripts/ast-grep-qualification/run_qualification.py"
SPEC = importlib.util.spec_from_file_location("astgrep_b_kind_harness", HARNESS)
assert SPEC and SPEC.loader
harness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harness)

# Independent anchors for the hosted fixture results: line, byte column, text.
CALLS = {
    "B-P": ((3, 15, b"pretty()"), (3, 15, b"plain()")),
    "B-N1": ((2, 11, b"pretty()"), (2, 11, b"plain()")),
    "B-N2": ((3, 15, b"pretty()"), (3, 15, b"pretty()")),
}


def call_records(pair):
    result = {}
    for side, (line, start, content) in zip(("before", "after"), CALLS[pair["id"]]):
        source_line = pair[side].encode().splitlines()[line - 1]
        span = {
            "line_start": line,
            "line_end": line,
            "start_column": start,
            "end_column": start + len(content),
            "span_sha256": hashlib.sha256(source_line).hexdigest(),
            "matched_text": content.decode(),
            "matched_text_truncated": False,
        }
        result[side] = {
            "call": {"kind": "call", "attempt": {"status": "observed-pass", "finding_count": 1},
                     "spans": [span]},
            # Deliberately omit def evidence: B-kind must not certify ownership.
        }
    return result


def changed_for(pair):
    changed = harness.changed_lines(pair["before"], pair["after"])
    return {"base": changed["base_changed_lines"], "head": changed["head_changed_lines"]}


class DefectBKindTests(unittest.TestCase):
    def test_native_call_results_match_both_sides_of_all_three_frozen_pairs(self):
        for pair in harness._DEFECT_PAIRS:
            if pair["family"] == "B":
                with self.subTest(pair=pair["id"]):
                    self.assertEqual(harness._p2_b_kind_call_check(
                        pair, call_records(pair), changed_for(pair)), ("observed-pass", None))

    def test_false_positives_in_call_kind_evidence_are_rejected(self):
        pair = next(p for p in harness._DEFECT_PAIRS if p["id"] == "B-P")
        mutations = {
            "wrong-line": {"line_start": 2},
            "wrong-endline": {"line_end": 4},
            "wrong-column": {"start_column": 14},
            "wide-column": {"end_column": 999},
            "different-call": {"matched_text": "pretty()"},
            "forged-digest": {"span_sha256": "a" * 64},
            "truncated": {"matched_text_truncated": True},
        }
        for name, fault in mutations.items():
            records = call_records(pair)
            # Only contaminate before or after on each iteration. One good side
            # must not hide a failure on the other.
            for side in ("before", "after"):
                with self.subTest(mutation=name, side=side):
                    copy = deepcopy(records)
                    copy[side]["call"]["spans"][0].update(fault if name != "different-call"
                         else {"matched_text": "plain()" if side == "before" else "pretty()"})
                    status, reason = harness._p2_b_kind_call_check(pair, copy, changed_for(pair))
                    self.assertEqual(status, "observed-fail")
                    self.assertIn(side, reason)

    def test_incomplete_kind_evidence_cannot_pass(self):
        pair = next(p for p in harness._DEFECT_PAIRS if p["id"] == "B-N1")
        records = call_records(pair)
        records["after"] = {"def": {"spans": [{"line_start": 2}]}}
        self.assertEqual(harness._p2_b_kind_call_check(pair, records, changed_for(pair))[0], "unobserved")
        records = call_records(pair)
        records["before"]["call"]["attempt"]["status"] = "unsupported"
        self.assertEqual(harness._p2_b_kind_call_check(pair, records, changed_for(pair))[0], "unsupported")
        for mutation in ({"finding_count": 0}, {"finding_count": 2}, {"truncated": True}):
            with self.subTest(mutation=mutation):
                records = call_records(pair)
                after = records["after"]["call"]
                after["attempt"].update(mutation)
                self.assertEqual(harness._p2_b_kind_call_check(pair, records, changed_for(pair))[0], "observed-fail")
        records = call_records(pair)
        records["after"]["call"]["spans"] = []
        self.assertEqual(harness._p2_b_kind_call_check(pair, records, changed_for(pair))[0], "observed-fail")

    def test_unchanged_call_control_rejects_changed_line_misattribution(self):
        pair = next(p for p in harness._DEFECT_PAIRS if p["id"] == "B-N2")
        for faults in ({"base": [3], "head": [4]}, {"base": [4], "head": [3]},
                       {"base": [4], "head": [4, 5]}):
            with self.subTest(changed=faults):
                self.assertEqual(harness._p2_b_kind_call_check(pair, call_records(pair), faults),
                                 ("observed-fail", "frozen unchanged call or changed line not established"))


if __name__ == "__main__":
    unittest.main()
