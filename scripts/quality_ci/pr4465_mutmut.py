"""PR4465 mutation cohort using the existing CKR6 lesson-writer isolation harness."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

from scripts.quality_ci import ckr6_pr4401_mutmut as shared

PKG = "scripts.agent_os_notion_lessons_write"
TARGETS = {
    "positive": {
        PKG + ".sanitize_receipt": ["_enum", "_bounded_id", "_bounded_int", "_env_int", "sanitize"],
        PKG + ".reconcile": ["_outcome", "_valid", "_revision"],
        PKG + ".runner": ["_save_receipt"],
    },
    "negative": {
        PKG + ".sanitize_receipt": ["_read", "main"],
        PKG + ".reconcile": ["reconcile"],
        PKG + ".runner": ["_bounded_reason", "_unverified", "main"],
    },
}
FILES = {
    PKG + ".sanitize_receipt": "sanitize_receipt.py",
    PKG + ".reconcile": "reconcile.py",
    PKG + ".runner": "runner.py",
}


def verify_scope(scratch: Path) -> None:
    actual = {(module, name) for targets in TARGETS.values()
              for module, names in targets.items() for name in names}
    counted = sum(len(names) for targets in TARGETS.values() for names in targets.values())
    if len(actual) != counted:
        raise ValueError("Polarity lanes overlap")
    expected = set()
    for module, file in FILES.items():
        source = scratch / "scripts/agent_os_notion_lessons_write" / file
        tree = ast.parse(source.read_text(encoding="utf-8"))
        expected.update((module, node.name) for node in tree.body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
    if actual != expected:
        raise ValueError(f"Unaccounted source functions: missing={sorted(expected-actual)} extra={sorted(actual-expected)}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["prepare", "baselines", "report"])
    p.add_argument("--scratch", type=Path)
    p.add_argument("--evidence", type=Path, required=True)
    p.add_argument("--head")
    p.add_argument("--lane", choices=["positive", "negative"])
    a = p.parse_args()
    for lane in TARGETS:
        shared.CAMPAIGNS[(lane, "writer")] = {
            "targets": TARGETS[lane],
            "tests": ["test_sanitize_receipt.py", f"test_pr4465_mutation_{lane}.py"],
        }
    if a.cmd == "prepare":
        if not a.scratch or not a.head or not a.lane:
            p.error("prepare needs scratch, head, lane")
        verify_scope(a.scratch)
        shared.prepare(a.lane, "writer", a.scratch, a.evidence, a.head)
        (a.evidence / "scope.json").write_text(json.dumps({
            "head": a.head, "lane": a.lane, "mutmut": "3.10.0",
            "complete_source_functions": [
                f"{module}.{fn}" for t in TARGETS.values()
                for module, names in t.items() for fn in names
            ],
            "selected_targets": TARGETS[a.lane],
        }, indent=2) + "\n", encoding="utf-8")
    elif a.cmd == "baselines":
        shared.baselines(a.evidence)
        summary = json.loads((a.evidence / "baseline-count.json").read_text())
        if summary.get("skipped", 0):
            raise ValueError("Baseline has skipped cases")
    else:
        if not a.scratch:
            p.error("report requires scratch")
        try:
            shared.report(a.scratch, a.evidence)
        finally:
            result_file = a.evidence / "results.txt"
            if result_file.is_file():
                raw = {}
                for line in result_file.read_text().splitlines():
                    key, sep, state = line.strip().partition(": ")
                    if not sep or "__mutmut_" not in key:
                        continue
                    if key in raw:
                        raise ValueError("Duplicate reported mutant " + key)
                    raw[key] = state.strip()
                (a.evidence / "all-mutants.json").write_text(
                    json.dumps(raw, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


if __name__ == "__main__":
    main()
