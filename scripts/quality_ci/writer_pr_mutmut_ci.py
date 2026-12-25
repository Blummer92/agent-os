"""Read-only, head-bound mutmut campaigns for PR #4401's lesson catalog and writer.

This harness makes no Notion calls. It instruments *copied* source in a disposable
GitHub Actions workspace; it will not report a pass on an uninstrumented import,
a mismatched test inventory, an incomplete mutant run, or surviving mutants.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fnmatch import fnmatchcase
import json
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

PKG = "scripts.agent_os_notion_lessons_write"
CATALOG = PKG + ".catalog"
WRITER = PKG + ".writer"

TEST_ROOT = "tests/agent_os_notion_lessons_write/"

TEST_ROOT = ""
FRESH_INTERPRETER_ONLY = []
CAMPAIGNS = {
    ("positive", "writer"): {
        "targets": {
            "scripts.agent_os_notion_read_request.binding_verification": [
                "_reviewed_inspection_requests", "_verified_lessons_learned_source",
                "verify_reviewed_lesson_revision"],
            WRITER: ["_check_schema"],
        },
        "tests": ["tests/agent_os_notion_read_request/test_binding_verification.py", "tests/agent_os_notion_lessons_write/test_writer.py"],
    },
    ("negative", "writer"): {
        "targets": {
            "scripts.agent_os_notion_read_request.binding_verification": [
                "_read_transport", "_verification_request_spec",
                "admit_binding_verification_request", "main"],
        },
        "tests": ["tests/agent_os_notion_read_request/test_binding_verification.py", "tests/agent_os_notion_lessons_write/test_writer.py"],
    },
}

GUARD = '''"""Mutmut test-time proof that selected code is instrumented."""
import importlib
import json
import os
from pathlib import Path
import pytest


def pytest_sessionstart(session):
    targets = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])
    root = Path(os.environ["SCRATCH"]) / "mutants" / "src"
    for module_name, functions in targets.items():
        module = importlib.import_module(module_name)
        expected = root / (module_name.replace(".", "/") + ".py")
        if Path(module.__file__).resolve() != expected.resolve():
            raise pytest.UsageError(
                "Mutation bypass: " + module_name + " loaded " + str(module.__file__)
            )
        for function in functions:
            if not hasattr(module, "x_" + function + "__mutmut_orig"):
                raise pytest.UsageError(
                    "Mutation trampoline missing: " + module_name + "." + function
                )
'''


def _paths(targets: dict[str, list[str]]) -> list[str]:
    return ["src/" + module.replace(".", "/") + ".py" for module in targets]


def _patterns(targets: dict[str, list[str]]) -> list[str]:
    return [
        module + ".x_" + function + "__mutmut_*"
        for module, functions in targets.items() for function in functions
    ]


def prepare(lane: str, surface: str, scratch: Path, evidence: Path, head: str):
    config = CAMPAIGNS[(lane, surface)]
    # Partition each function once across polarity lanes. Duplicate mutants
    # waste hosted capacity without providing independent evidence.
    other_lane = "negative" if lane == "positive" else "positive"
    other_targets = CAMPAIGNS[(other_lane, surface)]["targets"]
    duplicates = {
        (module, function)
        for module, functions in config["targets"].items()
        for function in functions
        if function in other_targets.get(module, ())
    }
    if duplicates:
        raise ValueError(f"Overlapping polarity targets: {sorted(duplicates)}")
    source = scratch / "scripts" / "agent_os_notion_lessons_write"
    target = scratch / "src" / "scripts" / "agent_os_notion_lessons_write"
    if not source.is_dir() or target.exists():
        raise ValueError("Fresh, complete exact-head archive required")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    # Keep the one canonical relative-path JSON fixture that the unmodified
    # test suite reads; move all executable package files out of this path.
    # An __init__.py in scratch/scripts would hide the instrumented src copy.
    # Keep non-code relative-path fixtures in place, but remove source shadows.
    for source_file in source.rglob("*.py"):
        source_file.unlink()
    assert not list(source.rglob("*.py")), "Scratch source shadow was not removed"
    read_source = scratch / "scripts" / "agent_os_notion_read_request"
    read_target = scratch / "src" / "scripts" / "agent_os_notion_read_request"
    if not read_source.is_dir() or read_target.exists():
        raise ValueError("Fresh Notion read package required")
    shutil.copytree(read_source, read_target)
    for source_file in read_source.rglob("*.py"):
        source_file.unlink()
    assert not list(read_source.rglob("*.py")), "Notion read shadow remains"

    guard = scratch / "src" / "writer_pr_mutmut_guard.py"
    guard.write_text(GUARD, encoding="utf-8")
    extras = sorted(p.name for p in scratch.iterdir() if p.name != "src")
    settings = {
        "source_paths": ["src/"],
        "also_copy": extras,
        "only_mutate": _paths(config["targets"]),
        "pytest_add_cli_args_test_selection": [
            TEST_ROOT + name for name in dict.fromkeys(config["tests"])
        ] + [
            "--deselect=" + TEST_ROOT + node for node in FRESH_INTERPRETER_ONLY
            if node.split("::")[0] in config["tests"]
        ],
        "pytest_add_cli_args": ["-q", "-p", "writer_pr_mutmut_guard"],
        "mutants_dir": "mutants",
    }
    with (scratch / "pyproject.toml").open("a", encoding="utf-8") as f:
        f.write("\n[tool.mutmut]\n")
        for key, value in settings.items():
            f.write(key + " = " + json.dumps(value, ensure_ascii=True) + "\n")
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "selection.json").write_text(
        json.dumps({"head": head, "lane": lane, "surface": surface,
                    "targets": config["targets"], "tests": settings[
                        "pytest_add_cli_args_test_selection"]}, indent=2) + "\n",
        encoding="utf-8",
    )
    (evidence / "targets.txt").write_text(
        "\n".join(_patterns(config["targets"])) + "\n", encoding="utf-8"
    )
    (evidence / "tests.txt").write_text(
        "\n".join(settings["pytest_add_cli_args_test_selection"]) + "\n",
        encoding="utf-8",
    )
    (evidence / "source-sha.txt").write_text(head + "\n", encoding="utf-8")


def _inventory(path: Path) -> list[tuple[str, str, str]]:
    tree = ET.parse(path)
    out = []
    for row in tree.iter("testcase"):
        verdict = ("error" if row.find("error") is not None else
                   "fail" if row.find("failure") is not None else
                   "skip" if row.find("skipped") is not None else "pass")
        out.append((row.get("classname") or "", row.get("name") or "", verdict))
    return sorted(out)


def baselines(evidence: Path):
    original = _inventory(evidence / "canonical.xml")
    isolated = _inventory(evidence / "isolated.xml")
    if not original or not any(status == "pass" for _, _, status in original):
        raise ValueError("Missing executing canonical baseline")
    if original != isolated or any(status not in ("pass", "skip")
                                    for _, _, status in original):
        raise ValueError("Canonical and isolated pytest identities/outcomes differ")
    if not any(status == "pass" for _, _, status in isolated):
        raise ValueError("Isolated baseline did not execute tests")
    (evidence / "baseline-count.json").write_text(
        json.dumps({"testcases": len(original),
                    "passed": sum(x[2] == "pass" for x in original),
                    "skipped": sum(x[2] == "skip" for x in original)},
                   indent=2) + "\n",
        encoding="utf-8",
    )


def report(scratch: Path, evidence: Path):
    if not (scratch / "mutants").is_dir():
        raise ValueError("No mutmut mutants directory; campaign not executed")
    config = json.loads((evidence / "selection.json").read_text())
    targets = _patterns(config["targets"])
    p = subprocess.run(["mutmut", "results", "--all", "true"],
                       cwd=scratch, text=True, capture_output=True, check=True)
    (evidence / "results.txt").write_text(p.stdout, encoding="utf-8")
    counts = Counter()
    selected = []
    distinct = set()
    found = set()
    for line in p.stdout.splitlines():
        # mutmut 3.10 indents result lines. Unstripped names otherwise
        # produce a false zero-mutant report even after thousands ran.
        key, sep, state = line.strip().partition(": ")
        if not sep or not any(fnmatchcase(key, pattern) for pattern in targets):
            continue
        if key in distinct:
            raise ValueError("Repeated mutant result: " + key)
        distinct.add(key)
        found.add(key.rsplit("__mutmut_", 1)[0])
        state = state.strip()
        counts[state] += 1
        if state != "killed":
            selected.append((key, state))
    missing = [name for name in targets
               if name.removesuffix("__mutmut_*") not in found]
    summary = {
        "head": config["head"], "lane": config["lane"],
        "surface": config["surface"], "counts": dict(counts),
        "total": sum(counts.values()), "missing_target_functions": missing,
        "non_killed": selected,
        "non_killed_count": len(selected),
        "complete": not missing and bool(counts["killed"])
                    and set(counts) <= {"killed", "survived"},
        "passed": not missing and bool(counts["killed"])
                  and not selected and set(counts) == {"killed"},
    }
    (evidence / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    # Preserve a bounded mutmut diff for every residual, rather than only
    # the first 100. Missing diffs are explicit unverified evidence.
    with (evidence / "non-killed-diffs.txt").open("w", encoding="utf-8") as stream:
        for name, state in selected:
            stream.write(f"=== {name} [{state}] ===\n")
            try:
                shown = subprocess.run(
                    ["mutmut", "show", name], cwd=scratch, capture_output=True,
                    text=True, timeout=12,
                )
                if shown.returncode:
                    stream.write(f"Diff unavailable (exit {shown.returncode})\n")
                else:
                    stream.write(shown.stdout[:2500] + "\n")
            except subprocess.TimeoutExpired:
                stream.write("Diff unavailable (12s timeout)\n")
    with Path(__import__("os").environ.get("GITHUB_STEP_SUMMARY", "/dev/null")).open("a") as f:
        f.write(
            "### Writer PR #3736 " + config["lane"] + " / " + config["surface"] + "\n\n"
            + "Exact head: " + config["head"] + "\n\n"
            + "Mutants: " + str(summary["total"]) + ", killed: "
            + str(counts["killed"]) + ", survived: " + str(counts["survived"])
            + ", unresolved: " + str(summary["total"] - counts["killed"] - counts["survived"])
            + "\n\n" + "Evidence: summary.json, results.txt, baseline JUnit and mutation.log\n"
        )
    if not summary["complete"]:
        raise ValueError("Mutation coverage incomplete or nonterminal states detected")
    if selected:
        raise ValueError(str(len(selected)) + " target mutants survived; review artifacts")


def main():
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="cmd", required=True)
    for action in ("prepare", "baselines", "report"):
        cmd = subs.add_parser(action)
        cmd.add_argument("--evidence", required=True, type=Path)
        if action != "baselines":
            cmd.add_argument("--scratch", required=True, type=Path)
        if action == "prepare":
            cmd.add_argument("--lane", choices=("positive", "negative"), required=True)
            cmd.add_argument("--surface", choices=("qualification", "writer"), required=True)
            cmd.add_argument("--head", required=True)
    args = parser.parse_args()
    if args.cmd == "prepare":
        prepare(args.lane, args.surface, args.scratch, args.evidence, args.head)
    elif args.cmd == "baselines":
        baselines(args.evidence)
    else:
        report(args.scratch, args.evidence)


if __name__ == "__main__":
    main()
