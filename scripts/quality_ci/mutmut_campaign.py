"""Exact-head, isolated mutmut 3.10 campaigns for scoped CKR6 behaviors.

Runs are advisory. Mutant survivors are not evidence of safe code deletion.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

SERVICE = "08_Tooling/agent-os-execution-service"
PACKAGE = "agent_os_execution_service"
LANES = {
    "positive": {
        "module": PACKAGE + ".ckr6_card_evidence",
        "source": "src/" + PACKAGE + "/ckr6_card_evidence.py",
        "tests": [SERVICE + "/tests/test_ckr6_card_visual.py"],
        "functions": ["_original_notion_link"],
        "intent": "valid verified source references render correctly",
    },
    "negative": {
        "module": PACKAGE + ".ckr6_gate_revalidate",
        "source": "src/" + PACKAGE + "/ckr6_gate_revalidate.py",
        "tests": [SERVICE + "/tests/test_ckr6_gate_revalidate.py"],
        "functions": ["triggered", "select_run"],
        "intent": "untrusted and mismatched trigger or run evidence is refused",
    },
}


def patterns(config: dict) -> list[str]:
    return [f"{config['module']}.x_{name}__mutmut_*" for name in config["functions"]]


def classify_results(lines: list[str], targets: list[str]) -> tuple[dict, list[str]]:
    states = Counter()
    matched = set()
    findings = []
    seen = set()
    for line in lines:
        mutant, sep, status = line.strip().partition(": ")
        if not sep or "__mutmut_" not in mutant:
            continue
        if not any(fnmatchcase(mutant, pattern) for pattern in targets):
            continue
        if mutant in seen:
            raise ValueError("Campaign incomplete: duplicate target result")
        seen.add(mutant)
        if status not in {"killed", "survived"}:
            raise ValueError("Campaign incomplete: target results include an unverified state")
        matched.add(mutant.rsplit("__mutmut_", 1)[0])
        states[status] += 1
        if status == "survived":
            findings.append(mutant)
    missing = [p for p in targets if p.removesuffix("__mutmut_*") not in matched]
    if missing:
        raise ValueError(f"No mutants generated for configured targets: {missing}")
    if not states["killed"]:
        raise ValueError("Campaign has no real killed target mutant")
    return dict(states), findings


def inventory(path: Path) -> list[tuple[str, str, str]]:
    root = ET.parse(path).getroot()
    cases = []
    for case in root.iter("testcase"):
        status = ("skip" if case.find("skipped") is not None else
                  "fail" if case.find("failure") is not None else
                  "error" if case.find("error") is not None else "pass")
        cases.append((case.get("classname") or "", case.get("name") or "", status))
    return sorted(cases)


def verify_baselines(directory: Path) -> int:
    original = inventory(directory / "canonical.xml")
    isolated = inventory(directory / "isolated.xml")
    if not original or not any(status == "pass" for _, _, status in original):
        raise ValueError("No executing canonical tests")
    if original != isolated:
        raise ValueError("Canonical and isolated test identities/results differ")
    if any(status != "pass" for _, _, status in original):
        raise ValueError("Baseline did not pass cleanly")
    return len(original)


IMPORT_GUARD = '''"""Fail closed if CI tests the installed, unmutated module."""
import importlib
import os
from pathlib import Path
import pytest


def pytest_sessionstart(session):
    module = importlib.import_module(os.environ["QA_MUTMUT_MODULE"])
    expected = Path(os.environ["SCRATCH"]) / "mutants" / os.environ["QA_MUTMUT_SOURCE"]
    functions = os.environ["QA_MUTMUT_FUNCTIONS"].split(",")
    if Path(module.__file__).resolve() != expected.resolve():
        raise pytest.UsageError("Uninstrumented module shadowed mutation source")
    if not all(hasattr(module, "x_" + fn + "__mutmut_orig") for fn in functions):
        raise pytest.UsageError("Missing instrumented mutmut function trampolines")
'''


def prepare(lane: str, scratch: Path, evidence: Path) -> None:
    config = LANES[lane]
    scratch = scratch.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    if not (scratch / config["source"]).is_file():
        raise ValueError("Missing mirrored source: " + config["source"])
    for test in config["tests"]:
        if not (scratch / test).is_file():
            raise ValueError("Missing canonical test: " + test)
    project = scratch / "pyproject.toml"
    contents = project.read_text(encoding="utf-8")
    if "[tool.mutmut]" in contents:
        raise ValueError("Refusing to override existing mutmut config")
    extras = sorted(item.name for item in scratch.iterdir() if item.name != "src")
    contents += "\n[tool.mutmut]\n"
    contents += 'source_paths = ["src/"]\n'
    contents += "also_copy = " + json.dumps(extras) + "\n"
    contents += "only_mutate = " + json.dumps([config["source"]]) + "\n"
    contents += "pytest_add_cli_args_test_selection = " + json.dumps(config["tests"]) + "\n"
    contents += 'pytest_add_cli_args = ["-q", "-p", "qa_mutation_import_guard"]\n'
    contents += 'mutants_dir = "mutants"\n'
    project.write_text(contents, encoding="utf-8")
    (scratch / "src/qa_mutation_import_guard.py").write_text(IMPORT_GUARD, encoding="utf-8")
    for name, text in {
        "mutmut-pyproject.toml": contents,
        "selection.json": json.dumps(config, indent=2, sort_keys=True),
        "targets.txt": "\n".join(patterns(config)) + "\n",
        "tests.txt": "\n".join(config["tests"]) + "\n",
    }.items():
        (evidence / name).write_text(text, encoding="utf-8")


def report(directory: Path) -> None:
    config = json.loads((directory / "selection.json").read_text())
    output = subprocess.run(["mutmut", "results", "--all", "true"],
                            capture_output=True, text=True, check=True, timeout=60)
    (directory / "results.txt").write_text(output.stdout, encoding="utf-8")
    counts, findings = classify_results(output.stdout.splitlines(), patterns(config))
    subprocess.run(["mutmut", "export-cicd-stats"], check=True, timeout=60)
    stats = Path("mutants/mutmut-cicd-stats.json")
    if stats.is_file():
        (directory / "all-generated-stats.json").write_bytes(stats.read_bytes())
    result = {
        "head": os.environ.get("EXPECTED_HEAD"),
        "lane": os.environ.get("LANE"),
        "module": config["module"],
        "intent": config["intent"],
        "reported_target_results": sum(counts.values()),
        "states": counts,
        "findings": findings,
    }
    (directory / "summary.json").write_text(json.dumps(result, sort_keys=True, indent=2))
    with (directory / "finding-diffs.txt").open("w", encoding="utf-8") as stream:
        for name in findings[:25]:
            try:
                delta = subprocess.run(["mutmut", "show", name], capture_output=True,
                                       text=True, check=True, timeout=10)
                stream.write("=== " + name + " ===\n" + delta.stdout[:2500] + "\n")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                stream.write("=== " + name + " ===\nDiff unavailable\n")
    location = os.environ.get("GITHUB_STEP_SUMMARY")
    if location:
        with Path(location).open("a", encoding="utf-8") as summary:
            summary.write(f"### {result['lane']} mutation campaign ({str(result['head'])[:12]})\n\n")
            summary.write(f"Target results: {result['reported_target_results']}; tool-reported kills: {counts.get('killed', 0)}; ")
            summary.write(f"survived: {counts.get('survived', 0)}.\n\n")
            summary.write("Mutmut may count a pytest internal error as a kill. These counts do not prove assertion-only kills.\n\n")
    print(json.dumps({k: v for k, v in result.items() if k != "findings"}, sort_keys=True))


def main() -> None:
    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(dest="command", required=True)
    first = commands.add_parser("prepare")
    first.add_argument("--lane", choices=sorted(LANES), required=True)
    first.add_argument("--scratch", type=Path, required=True)
    first.add_argument("--evidence", type=Path, required=True)
    for name in ("verify-baselines", "report"):
        commands.add_parser(name).add_argument("--evidence", type=Path, required=True)
    args = cli.parse_args()
    if args.command == "prepare":
        prepare(args.lane, args.scratch, args.evidence)
    elif args.command == "verify-baselines":
        print(f"Verified {verify_baselines(args.evidence)} canonical/isolated test cases")
    else:
        report(args.evidence)


if __name__ == "__main__":
    main()
