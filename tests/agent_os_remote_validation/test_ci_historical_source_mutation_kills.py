"""Offline kill checks for ten historical CI false-green mutations.

The cases are taken from the committed CI negative-control ledger. The pristine
implementation must satisfy its historical oracle; a one-line source mutant
must violate the same oracle. No repository file is modified, no network or
GitHub write is performed, and mutant modules are not installed into sys.modules.

This is source-level mutation sensitivity, not proof of hosted check propagation.
Never merge deliberately faulty source-control PRs used for hosted replay.
"""
from __future__ import annotations

import json
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = json.loads(
    (ROOT / "tests/agent_os_remote_validation/fixtures/ci_negative_control_ledger.json")
    .read_text(encoding="utf-8")
)
CASES = {case["id"]: case for case in LEDGER["cases"]}


@dataclass(frozen=True)
class Mutation:
    id: str
    case: str
    issue: int
    source: str
    before: str
    after: str


AGG = "scripts/agent_os_aggregate_gate.py"
JUNIT = "scripts/agent_os_ci_junit_diff.py"
FOCUSED = "scripts/agent_os_ci_validation.py"

MUTATIONS = (
    Mutation("H01", "NC19-skipped-does-not-merge", 3869, AGG,
             'if validate_result == "success":\n        return True, _OPEN',
             'if validate_result in {"success", "skipped"}:\n        return True, _OPEN'),
    Mutation("H02", "NC19-explicit-deny-is-final", 3869, AGG,
             'if validate_authoritative == "false":\n        return False, ""',
             'if validate_authoritative == "false":\n        return True, pr_head_sha'),
    Mutation("H03", "NC19-validated-wrong-head", 3869, AGG,
             'if pr_draft != "false" or pr_head_sha != validate_head_sha:',
             'if pr_draft != "false":'),
    Mutation("H04", "ISSUE2589-failed-plan-vetoes-green-aggregate", 2589, AGG,
             'if plan_result in _PLAN_BLOCKING:\n        return (',
             'if plan_result == "cancelled":\n        return ('),
    Mutation("H05", "ISSUE2589-missing-frontend-vetoes-green", 2589, AGG,
             'if frontend_required or frontend_result in _PLAN_BLOCKING:',
             'if frontend_result in _PLAN_BLOCKING:'),
    Mutation("H06", "ISSUE2589-wrong-frontend-head-vetoes-green", 2589, AGG,
             'if frontend_required and tested_sha != expected_sha:',
             'if frontend_required and not tested_sha:'),
    Mutation("H07", "NC19-exit-zero-not-proof", 3869, AGG,
             'if aggregate_outcome == "success":\n            return TerminalStatus("success"',
             'if aggregate_outcome != "success":\n            return TerminalStatus("success"'),
    Mutation("H08", "NC09-counter-lie-veto", 3872, JUNIT,
             'if claimed != actual:\n                    raise ValueError("junit-outcome-count-mismatch")',
             'if claimed > actual:\n                    raise ValueError("junit-outcome-count-mismatch")'),
    Mutation("H09", "NC07-skipped-body-detected", 3901, JUNIT,
             'return {ident for ident, skipped in _testcases(xml) if skipped}',
             'return {ident for ident, skipped in _testcases(xml) if not skipped}'),
    Mutation("H10", "PR4108-all-skipped-veto", 3690, FOCUSED,
             'if junit_counts["tests"] <= junit_counts["skipped"]:',
             'if junit_counts["tests"] < junit_counts["skipped"]:'),
)


def _load_namespace(source: Path, override: str | None = None) -> dict[str, Any]:
    code = source.read_text(encoding="utf-8") if override is None else override
    scope: dict[str, Any] = {
        "__name__": f"_agent_os_mutation_probe_{source.stem}",
        "__package__": "scripts",
        "__file__": str(source),
    }
    exec(compile(code, str(source), "exec"), scope)
    return scope


def _oracle(case: dict, namespace: dict, tmp_path: Path) -> dict:
    inputs = case["input"]
    kind = case["kind"]
    if kind == "authority":
        authorized, head = namespace["resolve_terminal_authority"](**inputs)
        return {"authorized": authorized, "head": head}
    if kind == "gate":
        open_gate, _message = namespace["evaluate_aggregate_gate"](**inputs)
        return {"open": open_gate}
    if kind == "terminal":
        terminal = namespace["decide_terminal_status"](**inputs)
        return {"state": None if terminal is None else terminal.state}
    if kind == "junit":
        report = inputs["xml"].encode("utf-8")
        try:
            if inputs["operation"] == "skipped":
                return {"nodes": sorted(namespace["skipped_node_ids"](report))}
            result = namespace["junit_outcomes"](report)
            return {field: result[field] for field in case["expected"] if field in result}
        except ValueError:
            return {"error": "ValueError"}
    if kind == "focused-junit":
        report = tmp_path / "focus.xml"
        if inputs["xml"] is not None:
            report.write_text(inputs["xml"], encoding="utf-8")
        counts = namespace["_junit_counts"](report, check_cases=True)
        return {"reject": namespace["_pytest_evidence_error"](counts) is not None}
    raise AssertionError(f"unsupported historical oracle {kind}")


@pytest.mark.parametrize("mutation", MUTATIONS, ids=lambda mutation: mutation.id)
def test_historical_ci_source_mutation_is_killed(mutation: Mutation, tmp_path: Path) -> None:
    assert LEDGER["schema"] == "agent-os-ci-negative-ledger/1"
    case = CASES[mutation.case]
    assert case["source"] == f"https://github.com/Blummer92/agent-os/issues/{mutation.issue}"
    path = ROOT / mutation.source
    assert path.is_file() and path.is_relative_to(ROOT / "scripts")
    source = path.read_text(encoding="utf-8")
    assert source.count(mutation.before) >= 1, (
        f"{mutation.id}: original source seam changed; re-review the mutation"
    )
    assert mutation.after not in source, (
        f"{mutation.id}: candidate mutation already exists in production"
    )
    original = _load_namespace(path, source)
    assert _oracle(case, original, tmp_path) == case["expected"], (
        f"{mutation.id}: historical baseline oracle no longer passes"
    )
    mutant = source.replace(mutation.before, mutation.after, 1)
    changed = _load_namespace(path, mutant)
    observed = _oracle(case, changed, tmp_path)
    assert observed != case["expected"], (
        f"{mutation.id}: mutant SURVIVED; strengthen the historical regression"
    )


def test_mutation_campaign_uses_ten_distinct_ledger_cases() -> None:
    assert len(MUTATIONS) == 10
    assert len({mutation.id for mutation in MUTATIONS}) == 10
    assert len({mutation.case for mutation in MUTATIONS}) == 10
    assert {mutation.issue for mutation in MUTATIONS} >= {3869, 2589, 3872, 3901, 3690}

# NEVER-MERGE CI H09: select the existing remote-validation focused test lane.
