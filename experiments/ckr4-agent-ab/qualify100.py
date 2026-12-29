"""Qualify 100 distinct source-regression tasks from the checked-out Agent OS.

Only valid baseline-green/mutant-red tasks are eligible. Never execute models
or call Notion. A task is a unique mutated source position with a distinct,
independently observed failing pytest case. Synthetic mutants are not real
historical incidents and must not be described as CKR6 effectiveness proof.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tokenize
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = (
    ("lesson-memory", "08_Tooling/agent-memory-context-manager",
     "agent_memory_context_manager"),
    ("execution-service", "08_Tooling/agent-os-execution-service",
     "agent_os_execution_service"),
)
REPLACEMENTS = {
    "==": ("!=", "comparison"),
    "!=": ("==", "comparison"),
    "<": (">=", "comparison"),
    ">": ("<=", "comparison"),
    "<=": (">", "comparison"),
    ">=": ("<", "comparison"),
    "and": ("or", "boolean-operator"),
    "or": ("and", "boolean-operator"),
    "True": ("False", "boolean-literal"),
    "False": ("True", "boolean-literal"),
    "0": ("1", "numeric-boundary"),
    "1": ("0", "numeric-boundary"),
    "+": ("-", "arithmetic"),
    "-": ("+", "arithmetic"),
}
MAX_MODULE_BYTES = 18_000
MAX_FILE_TASKS = 8
MAX_QUALIFICATION_SECONDS = 2900
MAX_MUTATIONS_PROBED = 1600
_INVALID_DIAGNOSTICS = 0
MIN_MODULES = 12
MIN_MUTATION_TYPES = 4


def digest(b: bytes) -> str:
    return sha256(b).hexdigest()


def source_candidates(source: str):
    """Yield syntactically valid, single-token source regressions in functions."""
    if any(ord(c) > 127 for c in source):
        return
    tree = ast.parse(source)
    funcs = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and getattr(node, "end_lineno", node.lineno) > node.lineno
    ]
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    seen = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        replacement = REPLACEMENTS.get(token.string)
        if not replacement or token.type not in (
            tokenize.OP, tokenize.NAME, tokenize.NUMBER
        ):
            continue
        containing = [
            n for n in funcs if n.lineno <= token.start[0] <= n.end_lineno
        ]
        if not containing:
            continue
        enclosing = min(containing, key=lambda n: n.end_lineno - n.lineno)
        if token.start[0] != token.end[0]:
            continue
        a = offsets[token.start[0]-1] + token.start[1]
        b = offsets[token.end[0]-1] + token.end[1]
        if source[a:b] != token.string:
            continue
        new_token, kind = replacement
        mutated = source[:a] + new_token + source[b:]
        try:
            compile(mutated, "<mutation>", "exec")
        except SyntaxError:
            continue
        key = (a, b, new_token)
        if key in seen:
            continue
        seen.add(key)
        yield {
            "byte_offset": a, "original": token.string,
            "replacement": new_token, "kind": kind,
            "function": enclosing.name, "line": token.start[0],
        }, mutated


def pytest_report(test_file: str, junit: Path, *, timeout: int) -> tuple:
    env = dict(os.environ)
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "OPENAI_API_KEY",
                 "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"):
        env.pop(name, None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / x) for x in (
        "08_Tooling/reusable-capability-registry/src",
        "08_Tooling/agent-memory-context-manager/src",
        "08_Tooling/agent-os-execution-service/src",
        "08_Tooling/workflow-scheduler/src",
        "08_Tooling/notion-navigation-client/src",
    ))
    if junit.exists():
        junit.unlink()
    try:
        run = subprocess.run(
            [sys.executable, "-m", "pytest", test_file, "-q", "-x",
             "--tb=no", "--disable-warnings", "--junitxml", str(junit)],
            cwd=ROOT, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", ()
    if not junit.is_file():
        return "invalid", ()
    try:
        suite = ET.parse(junit)
    except ET.ParseError:
        return "invalid", ()
    failures = []
    for case in suite.findall(".//testcase"):
        if case.find("error") is not None:
            print("TEST_COLLECTION_ERROR", test_file,
                  str(case.find("error").attrib.get("message", ""))[:260], flush=True)
            return "invalid", ()
        if case.find("failure") is not None:
            failures.append((case.attrib.get("classname", ""),
                             case.attrib.get("name", "")))
    if run.returncode == 0 and not failures:
        return "green", ()
    if run.returncode == 1 and failures:
        return "red", tuple(failures)
    global _INVALID_DIAGNOSTICS
    if _INVALID_DIAGNOSTICS < 3:
        _INVALID_DIAGNOSTICS += 1
        print("COLLECTION_DIAGNOSTIC", test_file, "rc", run.returncode,
              "stderr-tail", (run.stdout or "")[-1600:], flush=True)
    return "invalid", ()


def qualify(report_path: Path, expected_sha: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{40}", expected_sha):
        raise ValueError("expected-commit-sha-invalid")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    if head != expected_sha:
        raise ValueError("exact-head-mismatch")
    if any(os.environ.get(k) for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")):
        raise ValueError("no-provider-credentials-on-qualification-runner")
    tasks, case_keys, module_keys = [], set(), set()
    attempted, skipped_modules = 0, []
    t0 = time.monotonic()
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(prefix="ckr4-100-qualification-") as temp:
        junit = Path(temp) / "junit.xml"
        for category, package, module in PACKAGES:
            package_root = ROOT / package
            source_dir = package_root / "src" / module
            test_dir = package_root / "tests"
            for path in sorted(source_dir.glob("*.py")):
                if (len(tasks) >= 100 or time.monotonic() - t0 > MAX_QUALIFICATION_SECONDS
                        or (category == "lesson-memory" and
                            sum(t["category"] == category for t in tasks) >= 50)):
                    break
                if path.stat().st_size > MAX_MODULE_BYTES or path.name.startswith("_"):
                    continue
                test_file = test_dir / ("test_" + path.name)
                if not test_file.is_file():
                    continue
                relative_source = path.relative_to(ROOT).as_posix()
                relative_test = test_file.relative_to(ROOT).as_posix()
                original = path.read_text(encoding="utf-8")
                if not original.isascii():
                    continue
                baseline, _ = pytest_report(relative_test, junit, timeout=65)
                if baseline != "green":
                    skipped_modules.append({"file": relative_source, "reason": baseline})
                    continue
                selected_for_file = 0
                try:
                    for candidate, mutant in source_candidates(original):
                        if (len(tasks) >= 100 or
                                time.monotonic() - t0 > MAX_QUALIFICATION_SECONDS or
                                attempted >= MAX_MUTATIONS_PROBED or
                                selected_for_file >= MAX_FILE_TASKS):
                            break
                        attempted += 1
                        path.write_text(mutant, encoding="utf-8")
                        try:
                            state, cases = pytest_report(relative_test, junit, timeout=17)
                        finally:
                            path.write_text(original, encoding="utf-8")
                        if state != "red":
                            continue
                        case = next((c for c in cases if c[0] and c[1]
                                     and (relative_test, *c) not in case_keys), None)
                        if case is None:
                            continue
                        case_key = (relative_test, *case)
                        case_keys.add(case_key)
                        task_id = "ckr4-mutation-" + digest(
                            (head + relative_source + str(candidate["byte_offset"]) +
                             candidate["replacement"] + repr(case_key)).encode()
                        )[:20]
                        tasks.append({
                            "task_id": task_id,
                            "category": category,
                            "source_file": relative_source,
                            "test_file": relative_test,
                            "test_case": "::".join(case),
                            "source_sha256": digest(original.encode()),
                            "mutated_sha256": digest(mutant.encode()),
                            "mutation": candidate,
                            "task_prompt": (
                                "A behavior regression broke test "
                                + case[1] + " in module " + path.stem +
                                ". Repair the production Python source while "
                                "preserving existing guarantees. Do not "
                                "modify tests or rely on hidden solutions."
                            ),
                        })
                        module_keys.add(relative_source)
                        selected_for_file += 1
                        print(json.dumps({"qualified": len(tasks),
                                          "file": path.stem,
                                          "kind": candidate["kind"]}), flush=True)
                finally:
                    path.write_text(original, encoding="utf-8")
            if len(tasks) >= 100 or attempted >= MAX_MUTATIONS_PROBED:
                break
    kinds = Counter(t["mutation"]["kind"] for t in tasks)
    groups = Counter(t["category"] for t in tasks)
    passed = (len(tasks) == 100 and len(module_keys) >= MIN_MODULES
              and len(kinds) >= MIN_MUTATION_TYPES and len(groups) == 2)
    result = {
        "schema": "agent-os-ckr4-100-qualification/v1",
        "source_sha": head,
        "status": "qualified" if passed else "not-qualified",
        "tasks": tasks, "unique_test_cases": len(case_keys),
        "unique_source_files": len(module_keys),
        "mutation_kinds": dict(sorted(kinds.items())),
        "subsystems": dict(sorted(groups.items())),
        "mutations_probed": attempted, "skipped_modules": skipped_modules,
        "golden_source_tests_verified": True,
        "private_ckr2_ckr6_delivery_verified": False,
        "model_calls": 0, "model_spend_usd": 0,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "status": result["status"], "tasks": len(tasks),
        "unique_test_cases": len(case_keys),
        "unique_source_files": len(module_keys),
        "mutation_kinds": dict(kinds),
        "mutations_probed": attempted,
    }), flush=True)
    return 0 if passed else 3


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--expected-sha", required=True)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    return qualify(args.report, args.expected_sha)


if __name__ == "__main__":
    raise SystemExit(main())
