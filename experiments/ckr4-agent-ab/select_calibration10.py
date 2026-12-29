"""Freeze a *development-only* 10-task calibration from the verified 100-case corpus.

No model is run here. The remaining 90 cases are not part of calibration
and must not be used to tune prompts or decisions for the confirmatory study.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from qualify100 import ROOT

INDICES = (0, 4, 7, 17, 25, 62, 64, 67, 78, 87)
# Preregistered thematic public supporting-case hints, NOT CKR2 selection.
PUBLIC_HINTS = (
    "LL-37", "LL-38", "LL-38", "LL-38", "LL-37",
    "LL-37", None, "LL-37", "LL-37", "LL-37",
)


def select(report: dict, expected_head: str) -> dict:
    if (report.get("schema") != "agent-os-ckr4-100-qualification/v1"
            or report.get("status") != "qualified"
            or report.get("source_sha") != expected_head
            or len(report.get("tasks", [])) != 100
            or report.get("model_calls") != 0):
        raise ValueError("unqualified-source-corpus")
    tasks = [dict(report["tasks"][i]) for i in INDICES]
    if (len({t["source_file"] for t in tasks}) != 10
            or len({(t["test_file"], t["test_case"]) for t in tasks}) != 10
            or {t["category"] for t in tasks} != {
                "lesson-memory", "execution-service"}
            or sum(t["category"] == "lesson-memory" for t in tasks) != 5
            or len({t["mutation"]["kind"] for t in tasks}) < 4):
        raise ValueError("insufficient-calibration-variety")
    for task, hint in zip(tasks, PUBLIC_HINTS):
        task["public_hint_id"] = hint
        task["calibration_only"] = True
    return {
        "schema": "agent-os-ckr4-agent-calibration10/v1",
        "source_sha": expected_head,
        "status": "calibration-only",
        "tasks": tasks,
        "excluded_future_evaluation_cases": 90,
        "conditions": ["control", "irrelevant", "relevant"],
        "selection_is_ckr2_verified": False,
        "delivery_is_ckr6_verified": False,
        "model_api_spending_authorized": False,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--expected-sha", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    observed_head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if observed_head != a.expected_sha:
        raise SystemExit("exact-head-mismatch")
    selected = select(json.loads(a.qualification.read_text()), a.expected_sha)
    a.output.write_text(json.dumps(selected, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "calibration_tasks": len(selected["tasks"]),
        "remaining_untouched": selected["excluded_future_evaluation_cases"],
        "source_modules": len({t["source_file"] for t in selected["tasks"]}),
        "eligible_public_hints": sum(t["public_hint_id"] is not None
                                     for t in selected["tasks"]),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
