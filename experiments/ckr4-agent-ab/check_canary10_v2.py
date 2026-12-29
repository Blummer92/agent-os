"""Fail-closed operational canary for the reworked Qwen3.5 tool agent.

One real, source-bound development repair must succeed before dispatching
the other nine test problems. This is NOT a claim of lesson effectiveness.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def check(manifest: dict, model: dict, grade: dict) -> dict:
    if (manifest.get("protocol_revision") != "native-ollama-tools-v2"
            or manifest.get("source_sha") != model.get("source_sha")
            or manifest.get("source_sha") != grade.get("source_sha")
            or grade.get("task_index") != 0
            or model.get("task_index") != 0
            or len(manifest.get("tasks", [])) != 10
            or len(model.get("three_arms", [])) != 3
            or len(grade.get("conditions", [])) != 3):
        raise ValueError("canary-evidence-not-source-bound")
    task = manifest["tasks"][0]
    if (task["source_file"].rsplit("/", 1)[-1] != "cache_key.py"
            or task.get("public_hint_id") is not None
            or task["task_id"] != grade["task_id"]):
        raise ValueError("canary-task-or-applicability-drift")
    arms = {x["arm"]: x for x in model["three_arms"]}
    outcomes = {x["arm"]: x for x in grade["conditions"]}
    if set(arms) != {"control", "irrelevant", "relevant"} or set(outcomes) != set(arms):
        raise ValueError("not-three-independent-arms")
    control = arms["control"]
    score = outcomes["control"]
    passed = (
        score["correct"] is True
        and score["independent_test_status"] == "green"
        and control["model"] == "qwen3.5:9b"
        and control["source_after_sha256"] != control["mutant_sha256"]
        and control["edits"] >= 1
        and control["visible_tests_run"] >= 1
        and control["native_tool_calls"] >= 1
        and control["invalid_actions"] <= 2
        and not control["errors"]
    )
    return {
        "schema": "agent-os-ckr4-agent-canary10-v2/v1",
        "source_sha": manifest["source_sha"],
        "task_id": task["task_id"],
        "passed": bool(passed),
        "control_grade": score["independent_test_status"],
        "control_correct": score["correct"],
        "control_edits": control["edits"],
        "control_visible_tests": control["visible_tests_run"],
        "control_native_tools": control["native_tool_calls"],
        "control_invalid_actions": control["invalid_actions"],
        "hint_applicability": "abstain",
        "private_ckr6_delivery_verified": False,
        "interpretation": (
            "This operational gate proves only that this agent can make one "
            "correct development fix with real tool use; it does not establish "
            "CKR6 lesson benefits or unseen-task generalization."
        ),
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--model", type=Path, required=True)
    p.add_argument("--graded", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    a = p.parse_args()
    result = check(
        json.loads(a.manifest.read_text()),
        json.loads(a.model.read_text()),
        json.loads(a.graded.read_text()),
    )
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "canary_pass": result["passed"],
        "grade": result["control_grade"],
        "edits": result["control_edits"],
        "visible_tests": result["control_visible_tests"],
        "native_calls": result["control_native_tools"],
    }, sort_keys=True))
    return 0 if result["passed"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
