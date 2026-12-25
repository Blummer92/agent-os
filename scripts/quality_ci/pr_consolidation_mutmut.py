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

from collections import Counter
import xml.etree.ElementTree as ET

def _target_patterns(targets: dict[str, list[str]]) -> list[str]:
    # Mutmut names top-level mutants "x_<fn>__mutmut_<n>" but method
    # mutants "xǁ<Class>ǁ<method>__mutmut_<n>" (verified in hosted
    # results artifacts, e.g. xǁAppliedEvidenceRecordǁas_dict).
    return [
        f"{module}.xǁ{name.replace('.', 'ǁ')}__mutmut_*"
        if "." in name else f"{module}.x_{name}__mutmut_*"
        for module, functions in targets.items()
        for name in functions
    ]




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
    # Method patterns ("...xǁClassǁmethod__mutmut_*") need no special
    # case: ǁ is not an fnmatch metacharacter, and stripping the
    # "__mutmut_*" suffix yields exactly the matched mutant prefix.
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




IMPORT_GUARD = '''"""Verify that tests import instrumented mutations, not the installed project."""
import importlib
import json
import os
from pathlib import Path
import pytest


def _instrumented(module, fn):
    if "." not in fn:
        return hasattr(module, "x_" + fn + "__mutmut_orig")
    # Method target "Class.method": mutmut names its mutants
    # xǁClassǁmethod__mutmut_<n>, but the __mutmut_orig trampoline may
    # live on the module under that full name or as an attribute of the
    # class itself. Accept either home (and the class-local spellings)
    # so the guard proves instrumentation without false-failing on
    # where mutmut chose to park the original; an uninstrumented module
    # has none of these names.
    cls_name, method = fn.split(".", 1)
    full = "xǁ" + cls_name + "ǁ" + method + "__mutmut_orig"
    if hasattr(module, full):
        return True
    cls = getattr(module, cls_name, None)
    return cls is not None and any(
        hasattr(cls, name)
        for name in (full, "xǁ" + method + "__mutmut_orig",
                     "x_" + method + "__mutmut_orig")
    )


# Diagnostic targets are baked in by prepare(): the workflow passes only
# the focused manifest via QA_MUTMUT_TARGETS_JSON, but diagnostic
# modules must prove instrumentation too, or their survivors could be
# an uninstrumented-import artifact instead of a coverage finding.
DIAGNOSTIC_TARGETS = {}


def pytest_sessionstart(session):
    targets = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])
    for module_name, functions in DIAGNOSTIC_TARGETS.items():
        targets[module_name] = sorted(
            set(targets.get(module_name, [])) | set(functions))
    for module_name, functions in targets.items():
        module = importlib.import_module(module_name)
        expected = Path(os.environ["SCRATCH"]) / "mutants" / (
            "src/" + module_name.replace(".", "/") + ".py")
        if Path(module.__file__).resolve() != expected.resolve():
            raise pytest.UsageError(
                "Uninstrumented mutation import: " + module_name
                + " actual=" + str(Path(module.__file__).resolve())
                + " expected=" + str(expected.resolve()))
        if not all(_instrumented(module, fn) for fn in functions):
            raise pytest.UsageError("Missing mutation instrumentation: " + module_name)
'''




COACH = "08_Tooling/instructional-materials-coach"
SVC = "08_Tooling/agent-os-execution-service"
ROOT_TESTS = {
    3648: [
        "tests/test_current_curriculum_state.py",
        "tests/test_instructional_workflow_contract_integration.py",
        # Existing dedicated contract suites were absent from the mutation
        # subprocess, accounting for most historical contract-layer survivors.
        "tests/test_material_requirement_contract.py",
        "tests/test_visual_needs_plan.py",
        "tests/test_visual_asset_compatibility_contract.py",
        "tests/test_cohesive_visual_plan.py",
        "tests/test_visual_gap_semantics_3248.py",
        "tests/test_visual_role_identity_3251.py",
        "tests/test_reusable_visual_identity.py",
        "tests/test_visual_asset_candidates.py",
    ],
    4126: [
        "tests/test_2049_release_evidence_strictness.py",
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
                             "fresh_pre_validation")))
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
    # The public-export git-blob identity test deliberately hashes unmutated
    # checked-in component bytes. It runs and must pass in BOTH canonical
    # and isolated clean baselines; mutmut rewrites the files it hashes during
    # instrumentation, so rerunning this non-behavioral checksum against the
    # mutant tree is a false failure unrelated to a mutant.
    # Exclude exactly that structural checksum in the mutation subprocess.
    # Every changed production function remains in the mutation scope.
    mutation_only_exclusions = (
        [
            "test_component_modules_and_exports_are_unchanged",
            # This checks raw AST imports against the *checked-in* module;
            # mutmut adds harness calls into its instrumented source copy.
            "test_no_duplicate_cw5a_mechanics_or_import_side_effects",
        ] if pr == 3648 else []
    )
    mutation_pytest_args = ["-q", "-p", "qa_mutation_import_guard"]
    if mutation_only_exclusions:
        mutation_pytest_args += ["-k", " and ".join(
            "not " + name for name in mutation_only_exclusions
        )]
    project.write_text(old + "\n[tool.mutmut]\n" +
        'source_paths = ["src/"]\n' +
        "only_mutate = " + json.dumps(chosen_mirrors) + "\n" +
        "also_copy = " + json.dumps(also_copy) + "\n" +
        "pytest_add_cli_args_test_selection = " + json.dumps(tests) + "\n" +
        "pytest_add_cli_args = " + json.dumps(mutation_pytest_args) + "\n" +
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
    # Apply after the early-conftest splice, so trylast decorates the
    # actual session guard rather than pytest_load_initial_conftests.
    guard = guard.replace(
        "\ndef pytest_sessionstart(session):",
        "\n@pytest.hookimpl(trylast=True)\ndef pytest_sessionstart(session):",
        1,
    )
    (scratch / "qa_mutation_import_guard.py").write_text(guard)
    selection = {"pr": pr, "lane": lane, "head": head, "base": base,
                 "candidates": candidates, "selected_sources": chosen,
                 "structural_only": structural, "targets": targets, "tests": tests,
                 "mutation_only_test_exclusions": mutation_only_exclusions}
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
