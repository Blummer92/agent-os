"""PR4417 scoped, read-only mutation campaign. All mutations run in scratch."""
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
MODULE = PKG + ".qa_finding_handoff"
READINESS = PKG + ".qa_readiness"
TEST_ROOT = "tests/agent_os_notion_lessons_write/"
TESTS = [TEST_ROOT + "test_qa_finding_handoff.py", TEST_ROOT + "test_qa_readiness.py"]
TARGETS = {
    "positive": {MODULE: ["_positive", "evaluate_read_only_finding"]},
    "negative": {MODULE: ["_shape"], READINESS: ["inspect_completed_run"]},
}
GUARD = """import importlib
import json
import os
from pathlib import Path
import pytest

def pytest_sessionstart(session):
    modules = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])
    for name, functions in modules.items():
        obj = importlib.import_module(name)
        expected = Path(os.environ["SCRATCH"]) / "mutants" / "src" / (name.replace(".", "/") + ".py")
        if Path(obj.__file__).resolve() != expected.resolve():
            raise pytest.UsageError("unmutated module import: " + name)
        for fn in functions:
            if not hasattr(obj, "x_" + fn + "__mutmut_orig"):
                raise pytest.UsageError("missing mutation trampoline: " + name + "." + fn)
"""


def patterns(targets):
    return [name + ".x_" + fn + "__mutmut_*"
            for name, funcs in targets.items() for fn in funcs]


def prepare(lane, scratch, evidence, head):
    other = "negative" if lane == "positive" else "positive"
    assert not set((n, f) for n, fs in TARGETS[lane].items() for f in fs) & set(
        (n, f) for n, fs in TARGETS[other].items() for f in fs
    ), "overlapping functions between polarity lanes"
    source = scratch / "scripts" / "agent_os_notion_lessons_write"
    target = scratch / "src" / "scripts" / "agent_os_notion_lessons_write"
    if not source.is_dir() or target.exists():
        raise ValueError("expected pristine exact-head checkout")
    target.parent.mkdir(parents=True)
    shutil.copytree(source, target)
    manifest = (source / "auto_publish_ids.json").read_bytes()
    shutil.rmtree(source)
    source.mkdir()
    (source / "auto_publish_ids.json").write_bytes(manifest)
    (scratch / "src" / "ckr5_4417_guard.py").write_text(GUARD)
    selection = dict(lane=lane, head=head, targets=TARGETS[lane], tests=TESTS)
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "selection.json").write_text(json.dumps(selection, indent=2) + "\n")
    (evidence / "source-sha.txt").write_text(head + "\n")
    (evidence / "tests.txt").write_text("\n".join(TESTS) + "\n")
    (evidence / "targets.txt").write_text("\n".join(patterns(TARGETS[lane])) + "\n")
    extras = sorted(p.name for p in scratch.iterdir() if p.name != "src")
    cfg = {
        "source_paths": ["src/"],
        "also_copy": extras,
        "only_mutate": ["src/" + name.replace(".", "/") + ".py" for name in TARGETS[lane]],
        "pytest_add_cli_args_test_selection": TESTS,
        "pytest_add_cli_args": ["-q", "-p", "ckr5_4417_guard"],
        "mutants_dir": "mutants",
    }
    with (scratch / "pyproject.toml").open("a") as f:
        f.write("\n[tool.mutmut]\n")
        for name, value in cfg.items():
            f.write(name + " = " + json.dumps(value) + "\n")


def inventory(path):
    rows = []
    for case in ET.parse(path).iter("testcase"):
        verdict = ("error" if case.find("error") is not None else
                   "fail" if case.find("failure") is not None else
                   "skip" if case.find("skipped") is not None else "pass")
        rows.append((case.get("classname") or "", case.get("name") or "", verdict))
    return sorted(rows)


def baselines(evidence):
    canonical = inventory(evidence / "canonical.xml")
    isolated = inventory(evidence / "isolated.xml")
    if not canonical or canonical != isolated or any(row[2] != "pass" for row in canonical):
        raise ValueError("missing, failing or mismatched canonical/isolated baseline")
    (evidence / "baseline.json").write_text(json.dumps({"passed": len(canonical)}) + "\n")


def report(scratch, evidence):
    if not (scratch / "mutants").is_dir():
        raise ValueError("missing mutmut instrumented tree")
    config = json.loads((evidence / "selection.json").read_text())
    output = subprocess.run(
        ["mutmut", "results", "--all", "true"], cwd=scratch,
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout
    (evidence / "results.txt").write_text(output)
    expected = patterns(config["targets"])
    found = set()
    seen = set()
    states = Counter()
    survivors = []
    for line in output.splitlines():
        name, sep, state = line.strip().partition(": ")
        if not sep or not any(fnmatchcase(name, p) for p in expected):
            continue
        if name in seen:
            raise ValueError("duplicate mutant result")
        seen.add(name)
        found.add(name.rsplit("__mutmut_", 1)[0])
        states[state.strip()] += 1
        if state.strip() != "killed":
            survivors.append((name, state.strip()))
    missing = [p for p in expected if p.removesuffix("__mutmut_*") not in found]
    evidence_status = {
        "head": config["head"], "lane": config["lane"],
        "counts": dict(states), "total": sum(states.values()),
        "missing_functions": missing, "non_killed": survivors,
        "complete": not missing and states["killed"] > 0 and set(states) <= {"killed", "survived"},
        "passed": not missing and states["killed"] > 0 and not survivors and set(states) == {"killed"},
    }
    (evidence / "summary.json").write_text(json.dumps(evidence_status, indent=2) + "\n")
    with (evidence / "survivor-diffs.txt").open("w") as f:
        for name, state in survivors:
            f.write("=== " + name + " [" + state + "] ===\n")
            try:
                diff = subprocess.run(["mutmut", "show", name], cwd=scratch,
                    capture_output=True, text=True, timeout=12)
                f.write(diff.stdout[:2500] if diff.returncode == 0 else "Diff unavailable\n")
            except subprocess.TimeoutExpired:
                f.write("Diff timed out\n")
    if not evidence_status["complete"] or survivors:
        raise ValueError("mutants survived or campaign incomplete; inspect artifacts")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "baselines", "report"):
        q = sub.add_parser(name)
        q.add_argument("--evidence", type=Path, required=True)
        if name != "baselines":
            q.add_argument("--scratch", type=Path, required=True)
        if name == "prepare":
            q.add_argument("--lane", choices=("positive", "negative"), required=True)
            q.add_argument("--head", required=True)
    args = parser.parse_args()
    if args.cmd == "prepare":
        prepare(args.lane, args.scratch, args.evidence, args.head)
    elif args.cmd == "baselines":
        baselines(args.evidence)
    else:
        report(args.scratch, args.evidence)


if __name__ == "__main__":
    main()
