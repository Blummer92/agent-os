"""Verify JUnit snapshot identity without running an analyzer or a hosted job."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET

_MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "scripts/ast-grep-qualification/run_qualification.py"
)
_SPEC = importlib.util.spec_from_file_location("ast_grep_qualification", _MODULE_PATH)
harness = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(harness)

_PACKAGE = "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager"
_PATHS = tuple(f"{_PACKAGE}/{p}" for p in ("coding_knowledge_selection.py", "lesson_activation_bridge.py"))


class SpanVerificationIdentityTest(unittest.TestCase):
    def run_span_verification(self, *, damage_second_head=False):
        with tempfile.TemporaryDirectory() as directory:
            snapshots = Path(directory)
            cases = []
            registry = []
            pair_changes = {}
            for path in _PATHS:
                before = "name = 1\n"
                after = "name = 2\n"
                pair_changes[(4114, path)] = harness.changed_lines(before, after)
                for side, source in (("base", before), ("head", after)):
                    raw = source.encode("utf-8")
                    filename = f"{side}-{Path(path).name}"
                    (snapshots / filename).write_bytes(raw)
                    if damage_second_head and path == _PATHS[-1] and side == "head":
                        (snapshots / filename).write_bytes(b"name = 3\n")
                    cases.append({"pr": 4114, "path": path, "side": side, "file": filename,
                                  "bytes": len(raw), "source": source, "blob_sha": harness.sha1_blob(raw),
                                  "source_sha256": harness.sha256_bytes(raw)})
                    registry.append({
                        "verification_case_id": f"snapshot-4114-{side}-{path}", "source_kind": "snapshot",
                        "finding": {"line_start": 1, "line_end": 1, "start_column": 0, "end_column": 4,
                                    "span_sha256": harness.span_sha256(source, 1, 1)},
                    })
            rows, junit_cases, summary = harness.phase2_span_verification(
                cases, pair_changes, snapshots, None, registry, [], None,
            )
            root = ET.fromstring(harness.junit_xml(junit_cases, {}, {}))
            return rows, junit_cases, summary, root

    def test_same_pr_distinct_paths_and_sides_keep_all_identities(self):
        rows, junit_cases, summary, root = self.run_span_verification()
        wanted = {
            f"span-verification-4114-{side}-{path}"
            for side in ("base", "head")
            for path in _PATHS
        }
        snapshot_ids = {row["verification_case_id"] for row in rows if "verification_case_id" in row}
        self.assertEqual(snapshot_ids, {
            f"snapshot-4114-{side}-{path}" for side in ("base", "head") for path in _PATHS
        })
        self.assertEqual({x.get("name") for x in root.findall("testcase")}, wanted)
        self.assertEqual(root.get("tests"), "4")
        self.assertEqual(root.get("failures"), "0")
        counts = harness.partition_junit_cases(junit_cases)["phase2_counts"]
        self.assertEqual(counts["total"], 4)
        self.assertEqual(counts["observed-pass"], 4)
        self.assertEqual(summary["findings_passed"], 4)

    def test_same_length_altered_blob_fails_only_its_own_junit_case(self):
        _, junit_cases, summary, root = self.run_span_verification(damage_second_head=True)
        cases = root.findall("testcase")
        failing = [x.get("name") for x in cases if x.find("failure") is not None]
        self.assertEqual(failing, [f"span-verification-4114-head-{_PATHS[-1]}"])
        self.assertEqual(root.get("tests"), "4")
        self.assertEqual(root.get("failures"), "1")
        counts = harness.partition_junit_cases(junit_cases)["phase2_counts"]
        self.assertEqual(counts["observed-fail"], 1)
        self.assertEqual(counts["observed-pass"], 3)
        self.assertEqual(summary["findings_failed"], 1)
        self.assertEqual(set(summary["provenance_mismatches"]), {f"snapshot-4114-head-{_PATHS[-1]}"})


if __name__ == "__main__":
    unittest.main()
