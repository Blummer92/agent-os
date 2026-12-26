"""Exact-head positive/negative mutation campaigns for consolidated PRs #3648/#4126.

Run in GitHub Actions only. This script prepares an isolated workspace, tracks
changed function coverage, and fails closed on every non-killed mutation result.
"""
from __future__ import annotations

import argparse
import ast
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess

from mutmut_campaign import (
    IMPORT_GUARD,
    _target_patterns,
    classify_results,
    verify_baselines,
)

COACH = "08_Tooling/instructional-materials-coach"
SVC = "08_Tooling/agent-os-execution-service"
ROOT_TESTS = {
    3648: [
        "tests/test_current_curriculum_state.py",
        "tests/test_instructional_workflow_contract_integration.py",
        "tests/test_visual_asset_candidates.py",
    ],
    4126: [
        "tests/test_2049_release_evidence_strictness.py",
        "tests/test_2149_release_lifecycle_admission.py",
        "tests/test_release_wrapper_contract.py",
    ],
}
SOURCE_PREFIXES = {
    3648: (COACH + "/src/instructional_materials_coach/", "src/instructional_workflow_contracts/"),
    4126: (SVC + "/src/agent_os_execution_service/", 
           "scripts/agent_os_mission_reliability/",
           "scripts/agent_os_candidate_packet/",
           "scripts/agent_os_execution_checkpoint/",
           "scripts/agent_os_issue_acceptance/",
           "scripts/agent_os_remote_validation/"),
}
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)


def _mirror(source: str) -> tuple[str, str]:
    if source.startswith("src/"):
        suffix = source[4:]
    elif "/src/" in source:
        suffix = source.split("/src/", 1)[1]
    elif source.startswith("scripts/"):
        suffix = source
    else:
        raise ValueError("unsupported mutation source " + source)
    if not suffix.endswith(".py"):
        raise ValueError("not Python: " + source)
    return suffix[:-3].replace("/", "."), "src/" + suffix


def _diff_ranges(path: str, base: str, head: str) -> list[tuple[int, int]]:
    p = subprocess.run(["git", "-C", os.environ["GITHUB_WORKSPACE"], "diff",
                        "--no-ext-diff", "--unified=0", base, head, "--", path],
                       text=True, capture_output=True, check=True)
    ranges = []
    for m in _HUNK.finditer(p.stdout):
        n = int(m.group(2) or "1")
        if n:
            start = int(m.group(1))
            ranges.append((start, start + n - 1))
    return ranges


def _changed_functions(content: str, ranges: list[tuple[int, int]]) -> list[str]:
    tree = ast.parse(content)
    candidates = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    candidates.append((node.name + "." + child.name, child))
    return sorted(set(name for name, node in candidates if any(
        node.lineno <= end and node.end_lineno >= start for start, end in ranges
    )))


def prepare(pr: int, lane: str, scratch: Path, evidence: Path, base: str, head: str) -> None:
    scratch = scratch.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    diff = subprocess.run(["git", "-C", os.environ["GITHUB_WORKSPACE"], "diff",
                           "--name-only", "--diff-filter=ACMR", base, head],
                          text=True, capture_output=True, check=True)
    candidates = sorted(path for path in diff.stdout.splitlines() if path.endswith(".py")
                        and path.startswith(SOURCE_PREFIXES[pr])
                        and not path.endswith("/__init__.py"))
    if not candidates:
        raise ValueError("no production Python scope found")
    # A deterministic, disjoint partition covers the full changed-function set.
    # Split by source path; every selected function in each file stays together.
    positive = [p for idx, p in enumerate(candidates) if idx % 2 == 0]
    negative = [p for idx, p in enumerate(candidates) if idx % 2 == 1]
    chosen = positive if lane == "positive" else negative
    targets = {}
    structural = []
    for source in chosen:
        module, target = _mirror(source)
        if not (scratch / target).is_file():
            raise ValueError("isolated mirror missing: " + target)
        fns = _changed_functions((scratch / source).read_text(), _diff_ranges(source, base, head))
        if fns:
            targets[module] = fns
        else:
            structural.append(source)
    if not targets:
        raise ValueError("no changed Python functions in lane " + lane)
    if pr == 3648:
        coach_tests = sorted(str(path.relative_to(scratch)) for path in
                             (scratch / COACH / "tests").glob("test_*.py")
                             if any(token in path.name for token in
                                    ("3257", "3258", "3386", "3389", "3566", "cli",
                                     "visual", "image", "generation", "teacher_reference")))
        tests = coach_tests + ROOT_TESTS[pr]
    else:
        tests = (
            sorted(str(path.relative_to(scratch)) for sub in (
                "agent_os_mission_reliability", "agent_os_candidate_packet",
                "agent_os_execution_checkpoint", "agent_os_issue_acceptance",
                "agent_os_remote_validation"
            ) for path in (scratch / "tests" / sub).glob("test_*.py"))
            + sorted(str(path.relative_to(scratch)) for path in
                     (scratch / SVC / "tests").glob("test_*.py")
                     if any(token in path.name for token in
                            ("candidate_approval_provenance", "pre_publication_evidence",
                             "fresh_pre_validation", "host_ingress",
                             "post_approval_custody")))
            + ROOT_TESTS[pr]
        )
    tests = list(dict.fromkeys(tests))
    if not tests or any(not (scratch / test).is_file() for test in tests):
        raise ValueError("tests missing from isolated checkout")
    project = scratch / "pyproject.toml"
    old = project.read_text()
    if "[tool.mutmut]" in old:
        raise ValueError("refusing to replace existing mutation config")
    chosen_mirrors = [_mirror(p)[1] for p in chosen if _mirror(p)[0] in targets]
    also_copy = sorted(item.name for item in scratch.iterdir() if item.name != "src") + ["qa_mutation_import_guard.py"]
    project.write_text(old + "\n[tool.mutmut]\n" +
        'source_paths = ["src/"]\n' +
        "only_mutate = " + json.dumps(chosen_mirrors) + "\n" +
        "also_copy = " + json.dumps(also_copy) + "\n" +
        "pytest_add_cli_args_test_selection = " + json.dumps(tests) + "\n" +
        'pytest_add_cli_args = ["-q", "-p", "qa_mutation_import_guard"]\n' +
        'mutants_dir = "mutants"\n' +
        'process_isolation = "forkserver"\n' +
        'forkserver_warmup = "none"\n' +
        'max_stack_depth = 20\n' +
        'debug = true\n')
    guard = IMPORT_GUARD
    if pr == 4126:
        anchor = "    for module_name, functions in targets.items():"
        patch = (
            '    import scripts\n'
            '    from pathlib import Path as _P\n'
            '    root = str(_P(os.environ["SCRATCH"]) / "mutants" / "src" / "scripts")\n'
            '    scripts.__path__ = [root] + [p for p in scripts.__path__ if p != root]\n'
        )
        if anchor not in guard:
            raise ValueError("mutation import guard signature changed")
        guard = guard.replace(anchor, patch + anchor, 1)
    # Install the mutated mirror before test conftests import editable packages.
    # Preserve the exact-module and function-instrumentation checks below.
    # Initial conftest loads can prepend editable package paths *after* the
    # early hook. At sessionstart, but before collection, enforce the exact
    # instrumented package graph and discard earlier uninstrumented imports.
    # This runs in mutation workers only, never in production or clean tests.
    original_start = '    targets = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])'
    guarded_start = (
        "    import sys\n"
        "    mutant_src = (Path(os.environ['SCRATCH']) / 'mutants' / 'src').resolve()\n"
        "    if not mutant_src.is_dir():\n"
        "        raise pytest.UsageError('mutmut instrumented source absent')\n"
        "    sys.path[:] = [str(mutant_src)] + [p for p in sys.path if Path(p or '.').resolve() != mutant_src]\n"
        "    importlib.invalidate_caches()\n"
        + original_start + "\n"
        "    target_roots = {name.partition('.')[0] for name in targets}\n"
        "    for loaded_name in tuple(sys.modules):\n"
        "        if not any(loaded_name == root or loaded_name.startswith(root + '.') for root in target_roots):\n"
        "            continue\n"
        "        loaded = sys.modules[loaded_name]\n"
        "        location = getattr(loaded, '__file__', None)\n"
        "        if not location or not Path(location).resolve().is_relative_to(mutant_src):\n"
        "            sys.modules.pop(loaded_name, None)\n"
    )
    if guard.count(original_start) != 1:
        raise ValueError("mutmut session guard entrypoint changed")
    guard = guard.replace(original_start, guarded_start, 1)
    guard = guard.replace(
        "def pytest_sessionstart(session):",
        "def pytest_load_initial_conftests(early_config, parser, args):\n"
        "    import sys\n"
        "    mutated = (Path(os.environ['SCRATCH']) / 'mutants' / 'src').resolve()\n"
        "    if not mutated.is_dir():\n"
        "        raise pytest.UsageError('Mutation source tree missing')\n"
        "    sys.path[:] = [str(mutated)] + [p for p in sys.path if Path(p).resolve() != mutated]\n"
        "\n"
        "def pytest_sessionstart(session):",
        1,
    )
    guard = guard.replace(
        "\ndef pytest_sessionstart(session):",
        "\n@pytest.hookimpl(trylast=True)\ndef pytest_sessionstart(session):",
        1,
    )
    (scratch / "qa_mutation_import_guard.py").write_text(guard)
    selection = {"pr": pr, "lane": lane, "head": head, "base": base,
                 "candidates": candidates, "selected_sources": chosen,
                 "structural_only": structural, "targets": targets, "tests": tests}
    (evidence / "selection.json").write_text(json.dumps(selection, indent=2, sort_keys=True))
    (evidence / "targets.txt").write_text("\n".join(_target_patterns(targets)) + "\n")
    (evidence / "tests.txt").write_text("\n".join(tests) + "\n")
    (evidence / "source-sha.txt").write_text(head + "\n")
    print(json.dumps({"pr": pr, "lane": lane, "targets": sum(map(len, targets.values())),
                      "modules": len(targets), "structural_only": structural}))


def report(evidence: Path) -> None:
    cfg = json.loads((evidence / "selection.json").read_text())
    if os.environ.get("EXPECTED_HEAD") != cfg["head"]:
        raise ValueError("exact-head mismatch")
    result = subprocess.run(["mutmut", "results", "--all", "true"], text=True,
                            capture_output=True, check=True, timeout=120)
    (evidence / "results.txt").write_text(result.stdout)
    patterns = _target_patterns(cfg["targets"])
    try:
        states, survivors = classify_results(result.stdout.splitlines(), patterns)
    except ValueError:
        anomalies = []
        for line in result.stdout.splitlines():
            name, sep, state = line.strip().partition(": ")
            if sep and "__mutmut_" in name and any(fnmatchcase(name, p) for p in patterns):
                if state not in {"killed", "survived"}:
                    anomalies.append({"name": name, "state": state})
        (evidence / "unverified-mutants.json").write_text(json.dumps(anomalies, indent=2))
        raise
    with (evidence / "survivor-diffs.txt").open("w") as out:
        for name in survivors:
            p = subprocess.run(["mutmut", "show", name], text=True,
                               capture_output=True, timeout=15)
            out.write("=== " + name + " ===\n" + p.stdout[:2500] + "\n")
    summary = {"head": cfg["head"], "pr": cfg["pr"], "lane": cfg["lane"],
               "states": states, "survivors": survivors,
               "scope": cfg["targets"],
               "qualification": "mutation tool results; independent kill replay still required"}
    (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    print(json.dumps({k:v for k,v in summary.items() if k != "survivors"}))
    if survivors or not states.get("killed", 0):
        raise ValueError("zero-survivor mutation gate did not pass")


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="action", required=True)
    a = sub.add_parser("prepare")
    a.add_argument("--pr", type=int, choices=[3648, 4126], required=True)
    a.add_argument("--lane", choices=["positive", "negative"], required=True)
    a.add_argument("--scratch", type=Path, required=True)
    a.add_argument("--evidence", type=Path, required=True)
    a.add_argument("--base", required=True)
    a.add_argument("--head", required=True)
    b = sub.add_parser("report")
    b.add_argument("--evidence", type=Path, required=True)
    c = sub.add_parser("verify-baselines")
    c.add_argument("--evidence", type=Path, required=True)
    args = p.parse_args()
    if args.action == "prepare":
        prepare(args.pr, args.lane, args.scratch, args.evidence, args.base, args.head)
    elif args.action == "report":
        report(args.evidence)
    else:
        print("Baseline test cases verified:", verify_baselines(args.evidence))


if __name__ == "__main__":
    main()
