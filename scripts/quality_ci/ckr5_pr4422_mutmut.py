"""PR #4422 isolated mutmut adapter, reusing the canonical shared CI helpers.

Only the newly added read-only QA-v2 assignment bridge is mutated. The existing
QA-v2 signer, reader, store, and the separate Tabs 1-3 are NOT mutation targets.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

from scripts.quality_ci.mutmut_campaign import (
    IMPORT_GUARD, classify_results, verify_baselines,
)

MODULE = "scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback"
FUNCTION = "resolve_verified_qa_for_pr"
TEST = "tests/test_agent_os_qa_v2_hosted_readback.py"
TARGETS = {MODULE: [FUNCTION]}
PATTERNS = [f"{MODULE}.x_{FUNCTION}__mutmut_*"]
SOURCE = Path("src/scripts/agent_os_notion_lessons_write/qa_v2_assignment_readback.py")


def prepare(scratch: Path, evidence: Path, head: str, lane: str) -> None:
    scratch = scratch.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    if lane not in {"positive", "negative"} or len(head) != 40:
        raise ValueError("unqualified lane or head")
    source = scratch / "scripts/agent_os_notion_lessons_write"
    target = scratch / "src/scripts/agent_os_notion_lessons_write"
    if not source.is_dir() or target.exists() or not (source / SOURCE.name).is_file():
        raise ValueError("missing checked-out adapter")
    target.parent.mkdir(parents=True)
    shutil.copytree(source, target)
    # Remove the original package so Python cannot silently import the
    # uninstrumented original instead of the mutated package under src/.
    # Other script packages remain in the scratch archive unchanged.
    shutil.rmtree(source)
    project = scratch / "pyproject.toml"
    if "[tool.mutmut]" in project.read_text():
        raise ValueError("refusing another mutation tool configuration")
    extras = sorted(item.name for item in scratch.iterdir() if item.name != "src")
    config = {
        "source_paths": ["src/"],
        "also_copy": extras,
        "only_mutate": [str(SOURCE)],
        "pytest_add_cli_args_test_selection": [TEST],
        "pytest_add_cli_args": ["-q", "-p", "qa_mutation_import_guard"],
        "mutants_dir": "mutants",
    }
    with project.open("a", encoding="utf-8") as out:
        out.write("\n[tool.mutmut]\n")
        for key, value in config.items():
            out.write(f"{key} = {json.dumps(value)}\n")
    (scratch / "src/qa_mutation_import_guard.py").write_text(IMPORT_GUARD)
    (evidence / "targets.txt").write_text("\n".join(PATTERNS) + "\n")
    (evidence / "tests.txt").write_text(TEST + "\n")
    (evidence / "selection.json").write_text(json.dumps({
        "head": head, "lane": lane, "targets": TARGETS, "source": str(SOURCE),
        "tests": [TEST], "mutmut": "3.10.0", "mutation_scope": "new PR4422 adapter only",
    }, indent=2) + "\n")


def report(scratch: Path, evidence: Path) -> None:
    selection = json.loads((evidence / "selection.json").read_text())
    result = subprocess.run(
        ["mutmut", "results", "--all", "true"],
        cwd=scratch, capture_output=True, text=True, timeout=90, check=True,
    )
    (evidence / "results.txt").write_text(result.stdout)
    counts, survivors = classify_results(result.stdout.splitlines(), PATTERNS)
    data = {
        "head": selection["head"], "lane": selection["lane"],
        "target": MODULE + "." + FUNCTION,
        "counts": counts, "generated": sum(counts.values()),
        "survivors": survivors,
        "zero_survivors": len(survivors) == 0,
        "all_targets_generated": sum(counts.values()) > 0,
        "baseline_tests": verify_baselines(evidence),
    }
    (evidence / "summary.json").write_text(json.dumps(data, indent=2) + "\n")
    with (evidence / "survivor-diffs.txt").open("w") as out:
        for name in survivors:
            out.write("=== " + name + " ===\n")
            try:
                shown = subprocess.run(["mutmut", "show", name], cwd=scratch,
                     capture_output=True, text=True, timeout=15, check=False)
                out.write(shown.stdout[:5000] if shown.returncode == 0 else
                          "DIFF_UNAVAILABLE: " + shown.stderr[:500] + "\n")
            except subprocess.TimeoutExpired:
                out.write("DIFF_TIMEOUT\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"### PR #4422 {selection['lane']} scoped mutmut\n\n")
            f.write(f"Head: \\u0060{selection['head']}\\u0060; generated {data['generated']}; ")
            f.write(f"killed {counts.get('killed', 0)}; survived {len(survivors)}.\n")
            f.write("Mutmut kills may include non-assertion errors; runtime deployment unverified.\n")
    if survivors:
        raise ValueError(f"{len(survivors)} surviving target mutants; inspect full artifact")


def main() -> None:
    parser = argparse.ArgumentParser()
    command = parser.add_subparsers(dest="action", required=True)
    for key in ("prepare", "baselines", "report"):
        sub = command.add_parser(key)
        sub.add_argument("--evidence", type=Path, required=True)
        if key != "baselines":
            sub.add_argument("--scratch", type=Path, required=True)
        if key == "prepare":
            sub.add_argument("--head", required=True)
            sub.add_argument("--lane", choices=("positive", "negative"), required=True)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.scratch, args.evidence, args.head, args.lane)
    elif args.action == "baselines":
        print(f"Identical clean isolated baselines: {verify_baselines(args.evidence)} cases")
    else:
        report(args.scratch, args.evidence)


if __name__ == "__main__":
    main()
