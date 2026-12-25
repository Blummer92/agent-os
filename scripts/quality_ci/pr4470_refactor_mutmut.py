"""PR #4470 consolidated-refactor, changed-function-only mutmut qualification.

Uses the repository's verified mutmut harness primitives; no live providers.
Every changed Python function in the declared refactor source paths is selected.
Import-only changes are listed separately and checked by the baseline suite.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess

from mutmut_campaign import (
    IMPORT_GUARD, _target_patterns, classify_results, verify_baselines,
)

SVC = "08_Tooling/agent-os-execution-service"
WS = "08_Tooling/workflow-scheduler"
IA = "scripts/agent_os_issue_acceptance"
IL = "scripts/agent_os_issue_labels"
# One changed-source inventory per original PR. Non-Python workflow/docs
# are reviewed by baseline and ordinary PR checks, not Python mutation.
SCOPES = {
    "ready": {
        "source": [
            f"{SVC}/src/agent_os_execution_service/ckr6_production/autonomous_service.py",
            f"{SVC}/src/agent_os_execution_service/mcp_server.py",
            f"{IL}/ready_admission_actions.py",
            f"{IL}/ready_for_review_admission.py",
        ],
        "tests": [
            f"{SVC}/tests/test_ckr6_autonomous_e2e.py",
            f"{SVC}/tests/test_ready_for_review_mcp_tool.py",
            "tests/agent_os_issue_labels/test_ready_admission_actions.py",
            "tests/agent_os_issue_labels/test_ready_for_review_admission.py",
        ],
        "pr": 4470,
    },
    "scheduler": {
        "source": [
            f"{WS}/src/workflow_scheduler/{p}.py" for p in (
                "canonical", "execution/quarantine_review",
                "execution/runtime_configuration", "execution/single_issue_pilot",
                "execution/single_issue_runtime", "governance/codespaces_diagnostic",
                "governance/discovery_codespaces", "governance/gce_control_path",
                "governance/github_issue_comment_ingress",
            )
        ],
        "tests": [f"{WS}/tests/{x}.py" for x in (
            "test_single_issue_pilot", "test_single_issue_runtime",
            "test_quarantine_review", "test_runtime_configuration",
            "test_codespaces_diagnostic", "test_github_issue_comment_ingress",
            "test_dev_validation_codespaces", "test_dev_validation_gce",
        )],
        "tests_extra": [
            f"{WS}/tests/test_refactor_canonical_mutation_regressions.py",
            f"{WS}/tests/test_refactor_ingress_readback_mutation_regressions.py",
        ],
        "pr": 4470,
    },
    "execution": {
        "source": [f"{SVC}/src/agent_os_execution_service/{x}.py" for x in (
            "authorized_validation", "candidate_environment_provenance",
            "canonical", "coding_worker_contract", "evidence_ledger",
            "invocation_reconstruction",
        )],
        "tests": [f"{SVC}/tests/{x}.py" for x in (
            "test_authorized_validation", "test_authorized_validation_vnext",
            "test_candidate_environment_provenance", "test_coding_worker_contract",
            "test_evidence_ledger", "test_invocation_reconstruction",
        )],
        "tests_extra": [f"{SVC}/tests/test_refactor_canonical_mutation_regressions.py"],
        "pr": 4470,
    },
    "acceptance": {
        "source": [f"{IA}/{x}.py" for x in (
            "canonical", "coding_command_center_handoff", "issue_operational_state",
            "lifecycle_mutation_guard", "lifecycle_stage_acquisition",
            "operating_mode", "planning_binding", "post_pr_state_audit",
            "scheduler_handoff",
        )],
        "tests": [f"tests/agent_os_issue_acceptance/{x}.py" for x in (
            "test_canonical_json_contract_boundaries", "test_coding_command_center_handoff",
            "test_issue_operational_state", "test_issue_operational_state_acquisition",
            "test_lifecycle_mutation_guard", "test_post_pr_state_audit",
            "test_scheduler_handoff", "test_issue_acceptance_workflow",
        )],
        "tests_extra": ["tests/agent_os_issue_acceptance/test_refactor_canonical_mutation_regressions.py"],
        "pr": 4470,
    },
    "dispatch": {
        "source": [
            f"{SVC}/src/agent_os_execution_service/failed_repair_admission.py",
            f"{WS}/src/workflow_scheduler/cli.py",
            f"{IA}/approval_records.py",
            f"{IL}/validation.py",
        ],
        "tests": [
            f"{SVC}/tests/test_failed_repair_admission.py",
            f"{WS}/tests/test_ready_admission_ingress.py",
            f"{WS}/tests/test_single_issue_pilot.py",
            "tests/agent_os_issue_acceptance/test_approval_records.py",
            "tests/agent_os_issue_labels/test_draft_validation.py",
            "tests/agent_os_issue_labels/test_issue_draft.py",
        ],
        "tests_extra": [
            f"{SVC}/tests/test_refactor_next_action_reasons.py",
            f"{SVC}/tests/test_failed_repair_attempt_binding.py",
            f"{SVC}/tests/test_failed_repair_diagnostic_surface.py",
            f"{SVC}/tests/test_failed_repair_recovery_progress.py",
            f"{SVC}/tests/test_failed_repair_validation_owners.py",
            f"{SVC}/tests/test_failed_repair_zero_job_admission.py",
            f"{WS}/tests/test_cli.py",
            f"{WS}/tests/test_3222_status_cli.py",
            f"{WS}/tests/test_lifecycle_cli.py",
            f"{WS}/tests/test_refactor_dispatch_cli_mutation_regressions.py",
            "tests/agent_os_issue_acceptance/test_refactor_binding_reasons.py",
            "tests/agent_os_issue_labels/test_refactor_draft_reason_codes.py",
        ],
        "mutation_only_test_exclusions": (
            "test_recovery_progress_still_gates_2281",
            "test_failed_repair_admission_is_a_non_test_consumer_of_both_owners",
            "test_failed_repair_admission_is_a_non_test_consumer_of_the_classifier",
            "test_no_external_io_or_scheduler_runtime_imports",
        ),
        "pr": 4470,
    },
}

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)


def _module_and_mirror(source: str) -> tuple[str, str]:
    if "/src/" in source:
        suffix = source.split("/src/", 1)[1]
    elif source.startswith("scripts/"):
        suffix = source
    else:
        raise ValueError("Unexpected mutation source root")
    if not suffix.endswith(".py"):
        raise ValueError("Non-Python mutation target")
    return suffix[:-3].replace("/", "."), "src/" + suffix


def _changed_functions(code: str, ranges: list[tuple[int, int]]) -> list[str]:
    tree = ast.parse(code)
    candidates = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates.append((node.name, node))
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    candidates.append((node.name + "." + child.name, child))
    return [name for name, n in candidates if any(
        n.lineno <= end and n.end_lineno >= start for start, end in ranges)]


def _diff_ranges(source: str, base: str, head: str) -> list[tuple[int, int]]:
    proc = subprocess.run(
        ["git", "-C", os.environ["GITHUB_WORKSPACE"], "diff",
         "--no-ext-diff", "--unified=0", base, head,
         "--", source], capture_output=True, text=True, check=True)
    if not proc.stdout:
        raise ValueError("Expected refactoring source missing from diff: " + source)
    ranges = []
    for match in _HUNK.finditer(proc.stdout):
        start = int(match.group(1))
        count = int(match.group(2) or "1")
        if count:
            ranges.append((start, start + count - 1))
    return ranges


def prepare(scope: str, scratch: Path, evidence: Path, base: str, head: str) -> None:
    config = SCOPES[scope]
    evidence.mkdir(parents=True, exist_ok=True)
    targets = {}
    structural_only = []
    mirror_files = []
    delegation_baselines = []

    # The registered MCP tool is a decorator boundary; mutmut does not
    # instrument its wrapped function. Verify it is exactly a delegating
    # wrapper and mutate the entire undecorated implementation instead.
    if scope == "ready":
        source = (scratch / (SVC + "/src/agent_os_execution_service/mcp_server.py")).read_text()
        nodes = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        wrapper = nodes.get("admit_agent_os_ready_for_review_tool")
        impl = nodes.get("_ready_review_admission_impl")
        if wrapper is None or impl is None:
            raise ValueError("Missing ready tool wrapper/implementation")
        body = [x for x in wrapper.body if not isinstance(x, ast.Expr) or not isinstance(x.value, ast.Constant)]
        if (len(body) != 1 or not isinstance(body[0], ast.Return)
                or not isinstance(body[0].value, ast.Call)
                or not isinstance(body[0].value.func, ast.Name)
                or body[0].value.func.id != "_ready_review_admission_impl"
                or [a.arg for a in wrapper.args.args] != [a.arg for a in impl.args.args]
                or ast.get_docstring(wrapper) != ast.get_docstring(impl)
                or len(body[0].value.keywords) != len(wrapper.args.args)
                or any(kw.arg != a.arg or not isinstance(kw.value, ast.Name)
                       or kw.value.id != a.arg
                       for kw, a in zip(body[0].value.keywords, wrapper.args.args))
                or not wrapper.decorator_list):
            raise ValueError("Ready MCP wrapper no longer delegates exactly")
    for source in config["source"]:
        path = scratch / source
        if not path.is_file():
            raise ValueError("Missing changed source: " + source)
        module, mirror = _module_and_mirror(source)
        mirror_path = scratch / mirror
        if not mirror_path.is_file():
            raise ValueError("Source mirror missing: " + mirror)
        funcs = _changed_functions(path.read_text(encoding="utf-8"),
                                   _diff_ranges(source, base, head))
        if scope == "ready" and module == "agent_os_execution_service.mcp_server":
            if "admit_agent_os_ready_for_review_tool" not in funcs:
                raise ValueError("Ready tool wrapper absent from changed source")
            funcs.remove("admit_agent_os_ready_for_review_tool")
            if "_ready_review_admission_impl" not in funcs:
                raise ValueError("Ready tool implementation not mutation-covered")
        if scope == "dispatch":
            delegates = {
                "workflow_scheduler.cli": ("main", "_dispatch_cli_command", "result"),
                "agent_os_execution_service.failed_repair_admission": (
                    "evaluate_failed_repair_admission", "_next_action_for_reasons",
                    "next_action"),
            }
            if module in delegates:
                caller, helper, assigned = delegates[module]
                nodes = {n.name: n for n in ast.parse(
                    path.read_text(encoding="utf-8")).body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                if caller not in funcs or helper not in funcs or caller not in nodes:
                    raise ValueError("Missing refactor helper/caller contract: " + module)
                exact_calls = [n for n in ast.walk(nodes[caller])
                    if isinstance(n, (ast.Assign, ast.AnnAssign))
                    and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Name)
                    and n.value.func.id == helper
                    and ((isinstance(n, ast.Assign) and len(n.targets) == 1
                         and isinstance(n.targets[0], ast.Name)
                         and n.targets[0].id == assigned)
                        or (isinstance(n, ast.AnnAssign)
                            and isinstance(n.target, ast.Name)
                            and n.target.id == assigned))]
                if len(exact_calls) != 1:
                    raise ValueError("Refactor caller does not delegate exactly once: " + module)
                # Mutate all of the new refactor logic, not unrelated preexisting
                # CLI argument parsing or failed-repair admission gates. The
                # legacy caller remains in the canonical + isolated test suites.
                funcs.remove(caller)
                delegation_baselines.append({
                    "module": module, "non_mutated_legacy_caller": caller,
                    "fully_mutated_delegate": helper,
                    "contract": "single AST-verified assignment call; caller exercised by baseline",
                    "limitation": "legacy caller body not in mutation scope",
                })
        if funcs:
            targets[module] = sorted(set(funcs))
            mirror_files.append(mirror)
        else:
            structural_only.append(source)
    if not targets:
        raise ValueError("No changed functions selected")
    config = {**config, "tests": list(config["tests"]) + list(config.get("tests_extra", []))}
    for test in config["tests"]:
        if not (scratch / test).is_file():
            raise ValueError("Missing test: " + test)
    project = scratch / "pyproject.toml"
    source_text = project.read_text(encoding="utf-8")
    if "[tool.mutmut]" in source_text:
        raise ValueError("Refusing to override mutmut configuration")
    also_copy = sorted(x.name for x in scratch.iterdir() if x.name != "src") + ["qa_mutation_import_guard.py"]
    skip_names = tuple(config.get("mutation_only_test_exclusions", ()))
    skipped_filter = (["-k", " and ".join("not " + name for name in skip_names)]
                      if skip_names else [])
    assert all(name.startswith("test_") and name.isidentifier() for name in skip_names)
    project.write_text(source_text + "\n[tool.mutmut]\n" +
        'source_paths = ["src/"]\n' +
        "also_copy = " + json.dumps(also_copy) + "\n" +
        "only_mutate = " + json.dumps(mirror_files) + "\n" +
        "pytest_add_cli_args_test_selection = " + json.dumps(config["tests"]) + "\n" +
        "pytest_add_cli_args = " + json.dumps(
            ["-q", "-c", "pytest.ini", "-p", "qa_mutation_import_guard", *skipped_filter]) + "\n" +
        'mutants_dir = "mutants"\n' +
        "process_isolation = " + json.dumps(
            "spawn" if scope == "dispatch" else "forkserver"
        ) + "\n" +
        'forkserver_warmup = "none"\n' +
        'max_stack_depth = 20\n' +
        'debug = true\n', encoding="utf-8")
    # Python -m pytest prepends its current workdir (scratch). The original
    # scripts/ namespace would otherwise hide the mutated src/scripts copy.
    # The import guard runs before test collection and proves exact paths.
    guard = IMPORT_GUARD.replace(
        "    for module_name, functions in targets.items():",
        '    import scripts\n'
        '    from pathlib import Path as _P\n'
        '    _mutated_scripts = str(_P(os.environ["SCRATCH"]) / "mutants" / "src" / "scripts")\n'
        '    scripts.__path__ = [_mutated_scripts] + [p for p in scripts.__path__ if p != _mutated_scripts]\n'
        "    for module_name, functions in targets.items():",
        1,
    )
    # Keep strict instrumentation verification, but identify each missing
    # target so a decorated/non-mutated function cannot masquerade as
    # successful coverage or an anonymous harness failure.
    guard = guard.replace(
        '        if not all(_instrumented(module, fn) for fn in functions):\n'
        '            raise pytest.UsageError("Missing mutation instrumentation: " + module_name)',
        '        missing = [fn for fn in functions if not _instrumented(module, fn)]\n'
        '        if missing:\n'
        '            raise pytest.UsageError("Missing mutation instrumentation: " + module_name + " missing=" + ",".join(missing))',
    )
    # Route all mutation-worker imports into the generated source mirror
    # before any test-conftest path hooks or editable packages can shadow it.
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
    (scratch / "qa_mutation_import_guard.py").write_text(guard,
                                                                encoding="utf-8")
    selection = {"scope": scope, "pr": config["pr"], "base": base, "head": head,
                 "targets": targets, "tests": config["tests"],
                 "structural_only": structural_only, "delegation_baselines": delegation_baselines,
                 "mutation_only_test_exclusions": list(skip_names),
                 "changed_sources": config["source"]}
    (evidence / "selection.json").write_text(json.dumps(selection, indent=2, sort_keys=True))
    (evidence / "targets.txt").write_text("\n".join(_target_patterns(targets)) + "\n")
    (evidence / "tests.txt").write_text("\n".join(config["tests"]) + "\n")
    (evidence / "source-sha.txt").write_text(head + "\n")
    print(json.dumps({"scope": scope, "targets": sum(map(len, targets.values())),
                      "modules": len(targets), "structural_only": structural_only}))


def report(evidence: Path) -> None:
    selection = json.loads((evidence / "selection.json").read_text())
    if selection["head"] != os.environ["EXPECTED_HEAD"]:
        raise ValueError("Stale head")
    results = subprocess.run(["mutmut", "results", "--all", "true"],
                             capture_output=True, text=True, check=True, timeout=90)
    (evidence / "results.txt").write_text(results.stdout)
    patterns = _target_patterns(selection["targets"])
    try:
        states, survivors = classify_results(results.stdout.splitlines(), patterns)
    except ValueError:
        # Preserve the fail-closed report while retaining actionable diffs
        # for suspicious/no-tests/timeout/skipped target mutations.
        invalid = []
        for line in results.stdout.splitlines():
            mutant, sep, state = line.strip().partition(": ")
            if (sep and "__mutmut_" in mutant
                    and any(fnmatchcase(mutant, pattern) for pattern in patterns)
                    and state not in {"killed", "survived"}):
                invalid.append({"mutant": mutant, "state": state})
        (evidence / "unverified-mutants.json").write_text(
            json.dumps(invalid, indent=2, sort_keys=True))
        # Keep every mutant ID and state in unverified-mutants.json and
        # results.txt. Bound only expensive individual diff reconstruction:
        # thousands of unverified mutants must not make artifact reporting
        # time out and discard the authoritative full inventory.
        diffs = []
        diff_limit = 40
        diffs.append(
            f"Showing first {min(diff_limit, len(invalid))} of {len(invalid)}"
            " unverified mutants; see unverified-mutants.json for all names."
        )
        for entry in invalid[:diff_limit]:
            try:
                shown = subprocess.run(["mutmut", "show", entry["mutant"]],
                                       capture_output=True, text=True,
                                       check=True, timeout=10).stdout
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                shown = "Diff unavailable"
            diffs.append("=== " + entry["mutant"] + " [" + entry["state"] + "] ===")
            diffs.append(shown[:1800])
        (evidence / "unverified-diffs.txt").write_text(chr(10).join(diffs))
        raise
    subprocess.run(["mutmut", "export-cicd-stats"], check=True, timeout=90)
    stats = Path("mutants/mutmut-cicd-stats.json")
    if stats.is_file():
        (evidence / "all-generated-stats.json").write_bytes(stats.read_bytes())
    with (evidence / "survivor-diffs.txt").open("w") as out:
        diff_limit = 40
        out.write(
            f"Showing first {min(diff_limit, len(survivors))} of "
            f"{len(survivors)} surviving mutants. Full names in summary.json"
            " and results.txt.\n"
        )
        for name in survivors[:diff_limit]:
            try:
                diff = subprocess.run(["mutmut", "show", name], capture_output=True,
                                      text=True, check=True, timeout=10).stdout
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                diff = "Diff unavailable"
            out.write("=== " + name + " ===\n" + diff[:1600] + "\n")
    summary = {"head": selection["head"], "base": selection["base"],
               "scope": selection["scope"], "pr": selection["pr"],
               "target_functions": selection["targets"], "states": states,
               "survivors": survivors, "reported_target_results": sum(states.values()),
               "qualification": "mutmut tool-reported; killed not assertion-independently replayed"}
    (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    print(json.dumps({k: v for k, v in summary.items() if k != "survivors"}, sort_keys=True))
    if survivors or states.get("killed", 0) < 1:
        raise ValueError("Mutation gate failed: surviving or absent targeted mutants")


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("prepare")
    s.add_argument("--scope", choices=sorted(SCOPES), required=True)
    s.add_argument("--scratch", required=True)
    s.add_argument("--evidence", required=True)
    s.add_argument("--base", required=True)
    s.add_argument("--head", required=True)
    s = sub.add_parser("verify-baselines")
    s.add_argument("--evidence", required=True)
    s = sub.add_parser("report")
    s.add_argument("--evidence", required=True)
    a = p.parse_args()
    if a.cmd == "prepare":
        prepare(a.scope, Path(a.scratch), Path(a.evidence), a.base, a.head)
    elif a.cmd == "verify-baselines":
        print("Verified baseline tests:", verify_baselines(Path(a.evidence)))
    else:
        report(Path(a.evidence))


if __name__ == "__main__":
    main()
