"""PR4465 mutation cohort using the existing CKR6 lesson-writer isolation harness.

Remediation of QA findings C-1/C-2/C-3/C-5/C-6/C-7. The shared harness
(ckr6_pr4401_mutmut) is NOT modified; this wrapper owns:

- C-1: EXPECTED_MUTANTS inventory cross-checked exactly against both
  `mutmut results --all true` and mutants/**/*.py.meta exit_code_by_key.
  Subset, __mutmut_orig-only, extra, duplicate, garbage lines fail.
  Equivalent exemptions (EXEMPTIONS) bind lane+function+meta source_span+
  normalized `mutmut show` diff sha256; stale/duplicate/unlisted fail.
- C-2: prepare validates --head 40-hex; baselines/report re-derive
  targets/tests from TARGETS/LANE_TESTS and require selection.json,
  scope.json, source-sha.txt, base-sha.txt (required; workflow writes it
  before prepare) to agree exactly.
- C-3: verify_scope pins top-level functions plus nested functions, classes,
  module lambdas, lambdas in functions, module assignment names. scope.json
  uses top_level_source_functions + scope_exclusions.
- C-5: baselines bound to EXPECTED_BASELINE_TESTCASES, duplicate identities
  rejected, every testcase must pass.
- C-6: other-lane mutants allowed only as "not checked" and must exactly
  match meta; foreign keys fail; all-mutants.json written on failure paths.
- C-7: prepare installs a second guard (scratch src/pr4465_guard.py):
  empty targets fail, loaded package modules must be under mutants/src.

EXPECTED_MUTANTS, EXEMPTIONS, and EXPECTED_BASELINE_TESTCASES are bound
to the remediation candidate; update them only with a fresh campaign.
Mint exemptions via `diff-hash`.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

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
LANE_TESTS = {
    lane: ["test_sanitize_receipt.py", f"test_pr4465_mutation_{lane}.py",
           "test_pr4465_mutmut_harness.py"]
    for lane in TARGETS
}

# --- Expected inventory / exemptions / baselines (C-1/C-5) -----------------
# Generated counts at the remediation candidate (mutmut 3.10.0); any
# drift in generated inventory fails the report (C-1).
EXPECTED_MUTANTS = {
    "positive": {
        PKG + ".sanitize_receipt._enum": 6,
        PKG + ".sanitize_receipt._bounded_id": 6,
        PKG + ".sanitize_receipt._bounded_int": 6,
        PKG + ".sanitize_receipt._env_int": 11,
        PKG + ".sanitize_receipt.sanitize": 509,
        PKG + ".reconcile._outcome": 23,
        PKG + ".reconcile._valid": 5,
        PKG + ".reconcile._revision": 17,
        PKG + ".runner._save_receipt": 52,
    },
    "negative": {
        PKG + ".sanitize_receipt._read": 27,
        PKG + ".sanitize_receipt.main": 71,
        PKG + ".reconcile.reconcile": 424,
        PKG + ".runner._bounded_reason": 14,
        PKG + ".runner._unverified": 27,
        PKG + ".runner.main": 513,
    },
}
# Entries: {"lane", "function" (module.function), "source_span" [4 ints from
# .meta], "diff_sha256" (normalized mutmut show diff, see diff_sha256),
# "proof" (non-empty equivalence proof)}. Equivalent != killed: exempted
# mutants are counted separately and a stale/unlisted survivor fails.
EXEMPTIONS: tuple = (
    {
        "lane": "negative",
        "function": PKG + ".runner.main",
        "source_span": [85, 4, 85, 25],
        "diff_sha256":
            "6f5ef971c5c1e33f352ad5c561a6f88d79bb3eaf5bb0f9c36db05408890f94d1",
        "proof": (
            "approved_draft sentinel initializer (None -> ''): the name is "
            "assigned from approved_lesson() before any read on the execute "
            "path, and the only other read (verification kwargs) is reached "
            "only after execute() returned a persisted/unchanged candidate, "
            "which requires that assignment to have completed. In admit "
            "phase and on every pre-assignment failure path the value is "
            "never read, so no observable behavior differs."
        ),
    },
)
# Lane baseline testcase counts at the remediation candidate.
EXPECTED_BASELINE_TESTCASES = {"positive": 455, "negative": 518}
# --- end expected inventory ------------------------------------------------

EXPECTED_NESTED_FUNCTIONS = {PKG + ".runner.main": ["live_client"]}
EXPECTED_CLASSES: dict = {}
EXPECTED_MODULE_LAMBDAS: dict = {}
EXPECTED_LAMBDAS_IN_FUNCTIONS = {PKG + ".runner.main": 1}
EXPECTED_MODULE_ASSIGNMENTS = {
    PKG + ".sanitize_receipt": [
        "REASONS", "RECOVERY_REASONS", "STAGES", "STATES", "VERIFY_REASONS",
        "VERIFY_STATES", "_DIGITS", "_HEAD_SHA", "_LESSON_ID",
        "_PR_LESSON_REQUEST_ID", "_REQUEST_ID",
    ],
    PKG + ".reconcile": [
        "CLASSIFICATIONS", "_COMPLETE_EVIDENCE", "_FINGERPRINT", "_LESSON_ID",
        "_MAX_PAGES", "_REVISION",
    ],
    PKG + ".runner": [],
}
SCOPE_EXCLUSIONS = [
    "nested functions are mutated only as part of their enclosing top-level "
    "function; their inventory is pinned by EXPECTED_NESTED_FUNCTIONS",
    "class methods: none exist in the three mutated files "
    "(EXPECTED_CLASSES is empty and enforced)",
    "lambdas are mutated only as part of their enclosing function; counts "
    "are pinned by EXPECTED_LAMBDAS_IN_FUNCTIONS / EXPECTED_MODULE_LAMBDAS",
    "module-level constants are not mutated; assignment names are pinned by "
    "EXPECTED_MODULE_ASSIGNMENTS and values are covered by behavioral tests",
    "modules other than sanitize_receipt/reconcile/runner are not mutated",
]

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(
    r"(?P<module>[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)"
    r"\.x_(?P<function>[A-Za-z_]\w*)__mutmut_(?P<index>\d+|orig)")
_TERMINAL = {"killed", "survived"}


class ReportValidationError(ValueError):
    """ValueError carrying the evidence summary dict for summary.json."""

    def __init__(self, message: str, summary: dict):
        super().__init__(message)
        self.summary = summary


def _label(module: str, function: str) -> str:
    return f"{module}.{function}"


def _lane_labels(lane: str) -> set:
    return {_label(m, f) for m, names in TARGETS[lane].items() for f in names}


def _other_lane(lane: str) -> str:
    return "negative" if lane == "positive" else "positive"


def expected_selection_tests(lane: str) -> list:
    return [shared.TEST_ROOT + name for name in LANE_TESTS[lane]]


def register_campaigns() -> None:
    for lane in TARGETS:
        shared.CAMPAIGNS[(lane, "writer")] = {
            "targets": TARGETS[lane], "tests": list(LANE_TESTS[lane])}


def _top_level_functions() -> list:
    return [_label(m, f) for targets in TARGETS.values()
            for m, names in targets.items() for f in names]


def _scope_inventory() -> dict:
    return {
        "nested_functions": EXPECTED_NESTED_FUNCTIONS,
        "classes": EXPECTED_CLASSES,
        "module_lambdas": EXPECTED_MODULE_LAMBDAS,
        "lambdas_in_functions": EXPECTED_LAMBDAS_IN_FUNCTIONS,
        "module_assignments": EXPECTED_MODULE_ASSIGNMENTS,
    }


def _assignment_names(node) -> list:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [sub.id for target in targets for sub in ast.walk(target)
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store)]


def _module_lambdas(tree) -> int:
    count, stack = 0, [(tree, False)]
    while stack:
        node, in_function = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            in_function = True
        elif isinstance(node, ast.Lambda) and not in_function:
            count += 1
        stack.extend((c, in_function) for c in ast.iter_child_nodes(node))
    return count


def verify_scope(scratch: Path) -> None:
    actual = {(module, name) for targets in TARGETS.values()
              for module, names in targets.items() for name in names}
    counted = sum(len(names) for targets in TARGETS.values() for names in targets.values())
    if len(actual) != counted:
        raise ValueError("Polarity lanes overlap")
    expected, nested, classes = set(), {}, {}
    module_lambdas, lambdas_in, assignments = {}, {}, {}
    for module, file in FILES.items():
        source = scratch / "scripts/agent_os_notion_lessons_write" / file
        tree = ast.parse(source.read_text(encoding="utf-8"))
        expected.update((module, node.name) for node in tree.body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
        found_classes = sorted(n.name for n in ast.walk(tree)
                               if isinstance(n, ast.ClassDef))
        if found_classes:
            classes[module] = found_classes
        if _module_lambdas(tree):
            module_lambdas[module] = _module_lambdas(tree)
        assignments[module] = sorted(
            name for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for name in _assignment_names(node))
        for top in tree.body:
            if not isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            inner = [n.name for n in ast.walk(top)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and n is not top]
            if inner:
                nested[_label(module, top.name)] = inner
            lam = sum(isinstance(n, ast.Lambda) for n in ast.walk(top))
            if lam:
                lambdas_in[_label(module, top.name)] = lam
    if actual != expected:
        raise ValueError(
            f"Unaccounted source functions: missing={sorted(expected - actual)} "
            f"extra={sorted(actual - expected)}")
    computed = {"nested_functions": nested, "classes": classes,
                "module_lambdas": module_lambdas,
                "lambdas_in_functions": lambdas_in,
                "module_assignments": assignments}
    pinned = _scope_inventory()
    if computed != pinned:
        raise ValueError(
            "Scope inventory drift (update EXPECTED_* pins deliberately): "
            + "; ".join(f"{k}: computed={computed[k]} pinned={pinned[k]}"
                        for k in computed if computed[k] != pinned[k]))


def _require_hex40(value, what: str) -> str:
    if not isinstance(value, str) or not _HEX40.fullmatch(value.strip()):
        raise ValueError(f"{what} is not a 40-hex sha: {value!r}")
    return value.strip()


def validate_binding(selection, scope, source_sha, base_sha) -> str:
    """Validate selection/scope/source/base agreement; return the lane."""
    if not isinstance(selection, dict):
        raise ValueError("selection.json is not an object")
    lane = selection.get("lane")
    if lane not in TARGETS:
        raise ValueError(f"selection lane not in TARGETS: {lane!r}")
    if selection.get("surface") != "writer":
        raise ValueError(f"selection surface is not writer: {selection.get('surface')!r}")
    head = _require_hex40(selection.get("head"), "selection head")
    if selection.get("targets") != TARGETS[lane]:
        raise ValueError("selection targets do not equal TARGETS[lane] "
                         "(forged or reduced scope)")
    if selection.get("tests") != expected_selection_tests(lane):
        raise ValueError("selection tests do not equal the expected lane test list")
    if not isinstance(scope, dict):
        raise ValueError("scope.json is not an object")
    if scope.get("head") != head or scope.get("lane") != lane:
        raise ValueError("scope.json head/lane do not match selection.json")
    if scope.get("mutmut") != "3.10.0":
        raise ValueError(f"scope.json mutmut pin mismatch: {scope.get('mutmut')!r}")
    if scope.get("top_level_source_functions") != _top_level_functions():
        raise ValueError("scope.json top_level_source_functions mismatch")
    if scope.get("selected_targets") != TARGETS[lane]:
        raise ValueError("scope.json selected_targets do not equal TARGETS[lane]")
    if scope.get("scope_exclusions") != SCOPE_EXCLUSIONS:
        raise ValueError("scope.json scope_exclusions mismatch")
    if scope.get("scope_inventory") != _scope_inventory():
        raise ValueError("scope.json scope_inventory mismatch")
    if _require_hex40(source_sha, "source-sha.txt") != head:
        raise ValueError("source-sha.txt does not equal selection head")
    _require_hex40(base_sha, "base-sha.txt")
    return lane


def _read_text(path: Path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _read_json(path: Path):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _load_binding(evidence: Path):
    return (_read_json(evidence / "selection.json"),
            _read_json(evidence / "scope.json"),
            _read_text(evidence / "source-sha.txt"),
            _read_text(evidence / "base-sha.txt"))


def normalize_diff(show_text: str) -> str:
    """Normalize `mutmut show` output for exemption hashing: drop only the
    known header lines (``=== <key> [<state>] ===`` and ``# <key>: <state>``),
    strip trailing whitespace/blank lines, keep the unified-diff body
    verbatim (including comment context lines), end with one newline."""
    lines = [line.rstrip() for line in show_text.splitlines()
             if not re.fullmatch(r"=== \S+ \[[a-z ]+\] ===", line.strip())
             and not re.fullmatch(r"# \S+__mutmut_\d+: [a-z ]+", line.strip())]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def diff_sha256(show_text: str) -> str:
    """Coordinator helper: exemption hash for a `mutmut show <key>` output."""
    return hashlib.sha256(normalize_diff(show_text).encode("utf-8")).hexdigest()


def parse_results(results_text: str):
    """Parse `mutmut results --all true` -> ({key: state}, errors)."""
    results, errors = {}, []
    for raw in results_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        key, sep, state = line.partition(": ")
        match = _KEY.fullmatch(key) if sep else None
        if match is None or not state.strip():
            errors.append(f"garbage results line: {line[:160]!r}")
        elif match.group("index") == "orig":
            errors.append(f"__mutmut_orig line is not a mutant: {key}")
        elif key in results:
            errors.append(f"duplicate reported mutant: {key}")
        else:
            results[key] = state.strip()
    return results, errors


def _key_label(key: str):
    match = _KEY.fullmatch(key)
    if match is None or match.group("index") == "orig":
        return None
    return _label(match.group("module"), match.group("function"))


def load_meta(scratch: Path) -> dict:
    """Merge scratch/mutants/**/*.py.meta -> {key: {exit_code, source_span}}."""
    meta_files = sorted((scratch / "mutants").glob("**/*.py.meta"))
    if not meta_files:
        raise ValueError("No mutants/**/*.py.meta files; campaign not executed")
    meta = {}
    for path in meta_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        exit_codes, spans = data.get("exit_code_by_key"), data.get("source_span_by_key")
        if not isinstance(exit_codes, dict) or not isinstance(spans, dict):
            raise ValueError(f"Malformed meta file: {path}")
        for key, exit_code in exit_codes.items():
            if key in meta:
                raise ValueError(f"Duplicate meta key across files: {key}")
            meta[key] = {"exit_code": exit_code, "source_span": spans.get(key)}
    return meta


def _bounded(keys, limit=10):
    keys = sorted(keys)
    return keys[:limit] + ([f"... and {len(keys) - limit} more"]
                           if len(keys) > limit else [])


def _validate_exemption_entries(exemptions, errors) -> list:
    entries, seen = [], set()
    for entry in exemptions or ():
        if not isinstance(entry, dict) or set(entry) != {
                "lane", "function", "source_span", "diff_sha256", "proof"}:
            errors.append(f"malformed exemption entry: {entry!r:.200}")
            continue
        lane, function = entry["lane"], entry["function"]
        span, digest, proof = entry["source_span"], entry["diff_sha256"], entry["proof"]
        if lane not in TARGETS or function not in _lane_labels(
                lane if lane in TARGETS else "positive"):
            errors.append(f"exemption for unknown lane/function: {lane!r} {function!r}")
        elif (not isinstance(span, (list, tuple)) or len(span) != 4
              or not all(type(v) is int for v in span)):
            errors.append(f"exemption source_span is not [int]x4: {entry!r:.200}")
        elif not isinstance(digest, str) or not _HEX64.fullmatch(digest):
            errors.append(f"exemption diff_sha256 is not 64-hex: {entry!r:.200}")
        elif not isinstance(proof, str) or not proof.strip():
            errors.append(f"exemption proof is empty: {entry!r:.200}")
        elif (lane, function, tuple(span), digest) in seen:
            errors.append(f"duplicate exemption entry: {lane} {function} {span}")
        else:
            seen.add((lane, function, tuple(span), digest))
            entries.append({**entry, "source_span": list(span)})
    return entries


def validate_report(results_text, meta, selection, scope, source_sha, base_sha,
                    diff_provider=None, expected_mutants=None,
                    exemptions=None, extra_errors=()) -> dict:
    """Pure report core. Returns summary; raises ReportValidationError.

    meta: {key: {"exit_code": ..., "source_span": [..]}} (see load_meta).
    diff_provider: callable(key) -> `mutmut show` text (exemptions only).
    expected_mutants/exemptions default to module constants (test-injectable).
    """
    if expected_mutants is None:
        expected_mutants = EXPECTED_MUTANTS
    if exemptions is None:
        exemptions = EXEMPTIONS
    errors, lane = list(extra_errors), None
    try:
        lane = validate_binding(selection, scope, source_sha, base_sha)
    except ValueError as exc:
        errors.append(str(exc))
        if isinstance(selection, dict) and selection.get("lane") in TARGETS:
            lane = selection["lane"]
    results, parse_errors = parse_results(results_text or "")
    errors.extend(parse_errors)
    meta = meta or {}
    summary = {
        "head": selection.get("head") if isinstance(selection, dict) else None,
        "lane": lane,
        "surface": selection.get("surface") if isinstance(selection, dict) else None,
        "base_sha": base_sha.strip() if isinstance(base_sha, str) else None,
        "counts": {}, "total": 0, "missing_target_functions": [],
        "non_killed": [], "non_killed_count": 0, "unexempted_non_killed": [],
        "exempted": [], "exempted_count": 0, "inventory": {},
        "exemptions": {}, "errors": errors, "complete": False, "passed": False,
    }
    if lane is None:
        raise ReportValidationError("; ".join(errors) or "unbound evidence", summary)

    target_labels, other_labels = _lane_labels(lane), _lane_labels(_other_lane(lane))

    def classify(keys):
        target, other, foreign = set(), set(), set()
        for key in keys:
            label = _key_label(key)
            (target if label in target_labels else
             other if label in other_labels else foreign).add(key)
        return target, other, foreign

    res_target, res_other, res_foreign = classify(results)
    meta_target, meta_other, meta_foreign = classify(meta)
    if res_foreign or meta_foreign:
        errors.append("foreign mutant keys (neither lane): "
                      f"results={_bounded(res_foreign)} meta={_bounded(meta_foreign)}")
    if res_target != meta_target:
        errors.append("target results keys != meta target keys: "
                      f"missing_from_results={_bounded(meta_target - res_target)} "
                      f"extra_in_results={_bounded(res_target - meta_target)}")
    if res_other != meta_other:
        errors.append("other-lane results keys != meta other-lane keys: "
                      f"missing_from_results={_bounded(meta_other - res_other)} "
                      f"extra_in_results={_bounded(res_other - meta_other)}")
    errors += [f"other-lane mutant not 'not checked': {k}: {results[k]}"
               for k in sorted(res_other) if results[k] != "not checked"]
    errors += [f"other-lane meta exit_code is not null: {k}"
               for k in sorted(meta_other) if meta[k].get("exit_code") is not None]

    expected = expected_mutants.get(lane) if isinstance(expected_mutants, dict) else None
    if not isinstance(expected, dict) or set(expected) != target_labels:
        errors.append("EXPECTED_MUTANTS[lane] keys do not equal lane target functions")
        expected = expected if isinstance(expected, dict) else {}
    actual_meta = Counter(_key_label(k) for k in meta_target)
    actual_results = Counter(_key_label(k) for k in res_target)
    for label in sorted(target_labels):
        if actual_meta[label] != expected.get(label):
            errors.append(f"meta mutant count for {label}: "
                          f"{actual_meta[label]} != expected {expected.get(label)}")
        if actual_results[label] != expected.get(label):
            errors.append(f"results mutant count for {label}: "
                          f"{actual_results[label]} != expected {expected.get(label)}")
    # Index-set pin: mutmut indices are contiguous 1..N per function, so a
    # renamed/substituted index or a deleted other-lane cohort fails even
    # when counts agree.
    other_expected = (expected_mutants.get(_other_lane(lane))
                      if isinstance(expected_mutants, dict) else None)
    if not isinstance(other_expected, dict) or set(other_expected) != other_labels:
        errors.append("EXPECTED_MUTANTS[other lane] keys do not equal "
                      "other-lane target functions")
        other_expected = other_expected if isinstance(other_expected, dict) else {}
    for labels, exp, keys in ((target_labels, expected, meta_target),
                              (other_labels, other_expected, meta_other)):
        for label in sorted(labels):
            indices = sorted(int(k.rsplit("__mutmut_", 1)[1]) for k in keys
                             if _key_label(k) == label)
            if indices != list(range(1, (exp.get(label) or 0) + 1)):
                errors.append(f"mutant index set for {label} is not "
                              f"contiguous 1..{exp.get(label)}: {indices[:5]}...")
    missing = sorted(label for label in target_labels if not actual_meta[label])

    counts = Counter(results[k] for k in res_target)
    non_killed = sorted((k, results[k]) for k in res_target if results[k] != "killed")
    errors += [f"nonterminal/unknown target mutant state: {k}: {s}"
               for k, s in non_killed if s not in _TERMINAL]
    for key in sorted(res_target):
        state, exit_code = results[key], meta.get(key, {}).get("exit_code")
        if state == "killed" and (type(exit_code) is not int or exit_code == 0):
            errors.append(f"killed mutant meta exit_code inconsistent: {key}: {exit_code!r}")
        if state == "survived" and (type(exit_code) is not int or exit_code != 0):
            errors.append(f"survived mutant meta exit_code inconsistent: {key}: {exit_code!r}")
        span = meta.get(key, {}).get("source_span")
        if (not isinstance(span, (list, tuple)) or len(span) != 4
                or not all(type(v) is int for v in span)):
            errors.append(f"target mutant meta source_span malformed: {key}: {span!r}")

    entries = _validate_exemption_entries(exemptions, errors)
    lane_entries = [e for e in entries if e["lane"] == lane]
    hash_cache = {}

    def survivor_hash(key):
        if key not in hash_cache:
            if diff_provider is None:
                raise ValueError(f"no diff provider to verify exemption for {key}")
            hash_cache[key] = diff_sha256(diff_provider(key))
        return hash_cache[key]

    exempted, matched = [], set()
    for key, state in non_killed:
        if state != "survived":
            continue
        span = list(meta.get(key, {}).get("source_span") or [])
        candidates = [e for e in lane_entries
                      if e["function"] == _key_label(key) and e["source_span"] == span]
        hash_matches = []
        for entry in candidates:
            try:
                if survivor_hash(key) == entry["diff_sha256"]:
                    hash_matches.append(entry)
            except Exception as exc:
                errors.append(f"exemption diff unavailable for {key}: {exc}")
        if len(hash_matches) == 1 and id(hash_matches[0]) in matched:
            errors.append(f"exemption entry reused for multiple survivors: {key}")
        elif len(hash_matches) == 1:
            exempted.append(key)
            matched.add(id(hash_matches[0]))
        elif len(hash_matches) > 1:
            errors.append(f"multiple exemptions match survived mutant: {key}")
        elif candidates:
            errors.append(f"survived mutant exemption hash mismatch (unlisted): {key}")
        else:
            errors.append(f"unlisted survived mutant: {key}")
    stale = [e for e in lane_entries if id(e) not in matched]
    errors += ["stale exemption (matches no survived mutant; killed, missing, "
               f"or hash-mismatched): {e['function']} span={e['source_span']} "
               f"sha={e['diff_sha256'][:12]}..." for e in stale]
    unexempted = [[k, s] for k, s in non_killed if k not in set(exempted)]

    inventory_exact = (res_target == meta_target and res_other == meta_other
                       and not res_foreign and not meta_foreign
                       and not parse_errors and not missing
                       and all(actual_meta[l] == expected.get(l)
                               and actual_results[l] == expected.get(l)
                               for l in target_labels))
    summary.update({
        "counts": dict(counts), "total": len(res_target),
        "missing_target_functions": missing,
        "non_killed": [[k, s] for k, s in non_killed],
        "non_killed_count": len(non_killed),
        "unexempted_non_killed": unexempted,
        "exempted": sorted(exempted), "exempted_count": len(exempted),
        "inventory": {
            "expected": dict(sorted(expected.items())),
            "expected_total": sum(v for v in expected.values() if type(v) is int),
            "actual_meta": dict(sorted(actual_meta.items())),
            "actual_results": dict(sorted(actual_results.items())),
            "meta_target_total": len(meta_target),
            "results_target_total": len(res_target),
            "other_lane_total": len(meta_other),
            "foreign_total": len(meta_foreign | res_foreign),
        },
        "exemptions": {
            "declared_for_lane": len(lane_entries),
            "exempted": sorted(exempted),
            "stale": [{"function": e["function"], "source_span": e["source_span"],
                       "diff_sha256": e["diff_sha256"]} for e in stale],
        },
        "errors": errors,
        "complete": bool(inventory_exact and counts and set(counts) <= _TERMINAL
                         and not any("selection" in e or "scope.json" in e
                                     or "sha.txt" in e for e in errors)),
    })
    summary["passed"] = bool(summary["complete"] and not unexempted and not errors)
    if errors or unexempted:
        raise ReportValidationError(
            "; ".join(errors) or f"{len(unexempted)} unexempted non-killed mutants",
            summary)
    return summary


def parse_junit(xml_text: str) -> list:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"JUnit XML unparseable: {exc}") from exc
    return [(row.get("classname") or "", row.get("name") or "",
             "error" if row.find("error") is not None else
             "fail" if row.find("failure") is not None else
             "skip" if row.find("skipped") is not None else "pass")
            for row in root.iter("testcase")]


def validate_baselines(canonical_xml, isolated_xml, selection, scope,
                       source_sha, base_sha, expected_count=None) -> dict:
    lane = validate_binding(selection, scope, source_sha, base_sha)
    if expected_count is None:
        expected_count = EXPECTED_BASELINE_TESTCASES[lane]
    inventories = {}
    for name, xml in (("canonical", canonical_xml), ("isolated", isolated_xml)):
        rows = parse_junit(xml or "")
        duplicates = [i for i, n in Counter((c, n) for c, n, _ in rows).items() if n > 1]
        if duplicates:
            raise ValueError(f"{name} baseline has duplicate testcase identities: "
                             f"{_bounded([f'{c}::{n}' for c, n in duplicates])}")
        if len(rows) != expected_count:
            raise ValueError(f"{name} baseline testcase count {len(rows)} "
                             f"!= expected {expected_count}")
        bad = [(c, n, v) for c, n, v in rows if v != "pass"]
        if bad:
            raise ValueError(f"{name} baseline has non-passing testcases: {bad[:10]}")
        inventories[name] = sorted(rows)
    if inventories["canonical"] != inventories["isolated"]:
        raise ValueError("Canonical and isolated baseline identities differ")
    return {"lane": lane, "head": selection["head"], "base_sha": base_sha.strip(),
            "testcases": expected_count, "passed": expected_count, "skipped": 0}


GUARD_4465 = '''"""PR4465 guard: empty targets fail; loaded package modules must be the
instrumented mutants/src copies (supplements the shared CKR6 guard)."""
import importlib
import json
import os
from pathlib import Path
import sys

import pytest

PKG = "scripts.agent_os_notion_lessons_write"
_checked = set()


def _targets():
    raw = os.environ.get("QA_MUTMUT_TARGETS_JSON")
    if not raw:
        raise pytest.UsageError("QA_MUTMUT_TARGETS_JSON missing or empty")
    try:
        targets = json.loads(raw)
    except ValueError as exc:
        raise pytest.UsageError("QA_MUTMUT_TARGETS_JSON unparseable: " + str(exc))
    if not isinstance(targets, dict) or not targets:
        raise pytest.UsageError("Mutation targets empty; refusing to pass")
    for module_name, functions in targets.items():
        if not isinstance(functions, list) or not functions:
            raise pytest.UsageError("Mutation targets empty for " + str(module_name))
    return targets


def _package_root():
    scratch = os.environ.get("SCRATCH")
    if not scratch:
        raise pytest.UsageError("SCRATCH env missing")
    return Path(scratch) / "mutants" / "src" / Path(*PKG.split("."))


def _check_loaded(modules, root):
    for name, module in list(modules.items()):
        if name != PKG and not name.startswith(PKG + "."):
            continue
        file = getattr(module, "__file__", None)
        if file is None:
            raise pytest.UsageError(
                "Mutation bypass: " + name + " has no __file__")
        marker = (name, str(file))
        if marker in _checked:
            continue
        if root.resolve() not in Path(file).resolve().parents:
            raise pytest.UsageError(
                "Mutation bypass: " + name + " loaded " + str(file))
        _checked.add(marker)


def _check_targets(targets, root):
    src_root = root.parents[1]
    for module_name, functions in targets.items():
        module = importlib.import_module(module_name)
        expected = src_root / (module_name.replace(".", "/") + ".py")
        if Path(module.__file__).resolve() != expected.resolve():
            raise pytest.UsageError(
                "Mutation bypass: " + module_name + " loaded " + str(module.__file__))
        for function in functions:
            if not hasattr(module, "x_" + function + "__mutmut_orig"):
                raise pytest.UsageError(
                    "Mutation trampoline missing: " + module_name + "." + function)


def pytest_sessionstart(session):
    targets = _targets()
    root = _package_root()
    _check_targets(targets, root)
    _check_loaded(sys.modules, root)


def pytest_collection_finish(session):
    _targets()
    _check_loaded(sys.modules, _package_root())


def pytest_runtest_setup(item):
    _check_loaded(sys.modules, _package_root())


def pytest_runtest_teardown(item):
    _check_loaded(sys.modules, _package_root())


def pytest_sessionfinish(session, exitstatus):
    _check_loaded(sys.modules, _package_root())
'''


def install_guard(scratch: Path) -> None:
    """Write pr4465_guard.py into scratch/src and add it to mutmut settings."""
    guard = scratch / "src" / "pr4465_guard.py"
    guard.parent.mkdir(parents=True, exist_ok=True)
    guard.write_text(GUARD_4465, encoding="utf-8")
    pyproject = scratch / "pyproject.toml"
    lines = pyproject.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.startswith("pytest_add_cli_args = "):
            args = json.loads(line.split("=", 1)[1].strip())
            if "pr4465_guard" not in args:
                args += ["-p", "pr4465_guard"]
                lines[index] = "pytest_add_cli_args = " + json.dumps(args)
            pyproject.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return
    raise ValueError("pytest_add_cli_args not found in scratch pyproject.toml; "
                     "refusing to prepare without the PR4465 guard")


def _prepare(scratch: Path, evidence: Path, head: str, lane: str) -> None:
    _require_hex40(head, "--head")
    if lane not in TARGETS:
        raise ValueError(f"lane not in TARGETS: {lane!r}")
    verify_scope(scratch)
    register_campaigns()
    shared.prepare(lane, "writer", scratch, evidence, head)
    install_guard(scratch)
    (evidence / "scope.json").write_text(json.dumps({
        "head": head, "lane": lane, "mutmut": "3.10.0",
        "top_level_source_functions": _top_level_functions(),
        "selected_targets": TARGETS[lane],
        "scope_exclusions": SCOPE_EXCLUSIONS,
        "scope_inventory": _scope_inventory(),
    }, indent=2) + "\n", encoding="utf-8")


def _baselines(evidence: Path) -> None:
    shared.baselines(evidence)
    selection, scope, source_sha, base_sha = _load_binding(evidence)
    summary = validate_baselines(
        _read_text(evidence / "canonical.xml"),
        _read_text(evidence / "isolated.xml"),
        selection, scope, source_sha, base_sha)
    (evidence / "baseline-count.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def _report(scratch: Path, evidence: Path) -> None:
    evidence.mkdir(parents=True, exist_ok=True)
    selection, scope, source_sha, base_sha = _load_binding(evidence)
    extra_errors = []
    if not (scratch / "mutants").is_dir():
        extra_errors.append("No mutmut mutants directory; campaign not executed")
    proc = subprocess.run(["mutmut", "results", "--all", "true"],
                          cwd=scratch, text=True, capture_output=True)
    results_text = proc.stdout or ""
    if proc.returncode:
        extra_errors.append(f"mutmut results exited {proc.returncode}: "
                            f"{(proc.stderr or '')[:500]}")
    (evidence / "results.txt").write_text(results_text, encoding="utf-8")
    parsed, _ = parse_results(results_text)
    (evidence / "all-mutants.json").write_text(
        json.dumps(parsed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        meta = load_meta(scratch)
    except Exception as exc:
        meta = {}
        extra_errors.append(f"meta inventory unavailable: {exc}")
    diff_cache = {}

    def diff_provider(key):
        if key not in diff_cache:
            shown = subprocess.run(["mutmut", "show", key], cwd=scratch,
                                   capture_output=True, text=True, timeout=12)
            if shown.returncode:
                raise ValueError(f"mutmut show exited {shown.returncode}")
            diff_cache[key] = shown.stdout
        return diff_cache[key]

    failure = None
    try:
        summary = validate_report(results_text, meta, selection, scope,
                                  source_sha, base_sha,
                                  diff_provider=diff_provider,
                                  extra_errors=extra_errors)
    except ReportValidationError as exc:
        summary, failure = exc.summary, exc
    (evidence / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    exempted = set(summary.get("exempted") or [])
    with (evidence / "non-killed-diffs.txt").open("w", encoding="utf-8") as stream:
        for key, state in summary.get("non_killed") or []:
            mark = " [exempted-equivalent]" if key in exempted else ""
            stream.write(f"=== {key} [{state}]{mark} ===\n")
            try:
                stream.write(diff_provider(key)[:2500] + "\n")
            except Exception as exc:
                stream.write(f"Diff unavailable ({exc})\n")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        counts = summary.get("counts") or {}
        with Path(step_summary).open("a", encoding="utf-8") as stream:
            stream.write(
                f"### PR4465 {summary.get('lane')} / writer\n\n"
                f"Exact head: {summary.get('head')}\n\n"
                f"Mutants: {summary.get('total')}, killed: {counts.get('killed', 0)}, "
                f"survived: {counts.get('survived', 0)}, "
                f"exempted: {summary.get('exempted_count', 0)}, "
                f"passed: {summary.get('passed')}\n\n"
                "Evidence: summary.json, all-mutants.json, results.txt, "
                "non-killed-diffs.txt\n")
    if failure is not None:
        raise failure


def _diff_hash(scratch: Path, key: str) -> None:
    """Coordinator helper: print exemption entry fields for one mutant."""
    label = _key_label(key)
    if label is None:
        raise ValueError(f"not a mutant key: {key}")
    meta = load_meta(scratch)
    if key not in meta:
        raise ValueError(f"mutant key not in meta inventory: {key}")
    shown = subprocess.run(["mutmut", "show", key], cwd=scratch,
                           capture_output=True, text=True, timeout=12)
    if shown.returncode:
        raise ValueError(f"mutmut show exited {shown.returncode}: {shown.stderr[:500]}")
    lane = next((name for name in TARGETS if label in _lane_labels(name)), None)
    print(json.dumps({
        "lane": lane, "function": label,
        "source_span": meta[key]["source_span"],
        "diff_sha256": diff_sha256(shown.stdout),
        "proof": "<reviewer proof of equivalence>",
    }, indent=2))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["prepare", "baselines", "report", "diff-hash"])
    p.add_argument("--scratch", type=Path)
    p.add_argument("--evidence", type=Path)
    p.add_argument("--head")
    p.add_argument("--lane", choices=["positive", "negative"])
    p.add_argument("--key")
    a = p.parse_args()
    if a.cmd == "prepare":
        if not a.scratch or not a.head or not a.lane or not a.evidence:
            p.error("prepare needs scratch, head, lane, evidence")
        _prepare(a.scratch, a.evidence, a.head, a.lane)
    elif a.cmd == "baselines":
        if not a.evidence:
            p.error("baselines needs evidence")
        _baselines(a.evidence)
    elif a.cmd == "diff-hash":
        if not a.scratch or not a.key:
            p.error("diff-hash needs scratch and key")
        _diff_hash(a.scratch, a.key)
    else:
        if not a.scratch or not a.evidence:
            p.error("report requires scratch and evidence")
        _report(a.scratch, a.evidence)


if __name__ == "__main__":
    main()
