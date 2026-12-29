"""Independent source-bound grading for one three-arm calibration task.

Must run as a fresh CI job without model transport. Tests are withheld from
the model's interface; this is not certified security isolation or CKR6 proof.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from grade100 import grade_task
from qualify100 import ROOT


def grade(manifest: dict, report: dict, patch_dir: Path) -> dict:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    if (manifest.get("schema") != "agent-os-ckr4-agent-calibration10/v1"
            or manifest.get("source_sha") != head
            or len(manifest.get("tasks", [])) != 10
            or report.get("schema") != "agent-os-ckr4-agent-calibration10-runs/v1"
            or report.get("source_sha") != head
            or report.get("model") != "qwen3.5:9b"
            or report.get("public_guidance_proxy_only") is not True):
        raise ValueError("source-or-method-identity-mismatch")
    index = report.get("task_index")
    if type(index) is not int or not 0 <= index < 10:
        raise ValueError("task-index-invalid")
    task = manifest["tasks"][index]
    runs = report.get("three_arms")
    if type(runs) is not list or len(runs) != 3:
        raise ValueError("not-three-agent-arms")
    by_arm = {}
    for record in runs:
        arm = record.get("arm")
        if arm not in ("control", "irrelevant", "relevant") or arm in by_arm:
            raise ValueError("duplicate-or-unknown-arm")
        if (record.get("task_id") != task["task_id"]
                or record.get("ckr2_selection_verified") is not False
                or record.get("ckr6_private_delivery_verified") is not False
                or record.get("condition") != arm
                or record.get("model_calls", 0) > 8
                or type(record.get("model_calls")) is not int):
            raise ValueError("untrusted-agent-metadata")
        by_arm[arm] = record
    if set(by_arm) != {"control", "irrelevant", "relevant"}:
        raise ValueError("incomplete-agent-arms")
    if (by_arm["control"].get("public_guidance_id") is not None
            or by_arm["irrelevant"].get("public_guidance_id") is not None
            or by_arm["relevant"].get("public_guidance_id") != task["public_hint_id"]):
        raise ValueError("guidance-condition-binding-mismatch")
    from tempfile import TemporaryDirectory
    outcomes = []
    with TemporaryDirectory(prefix="ckr4-calibration-grader-") as temp:
        for arm in ("control", "irrelevant", "relevant"):
            outcome = grade_task(task, arm, by_arm[arm], patch_dir, Path(temp))
            outcome["visible_tests_run"] = by_arm[arm]["visible_tests_run"]
            outcome["steps"] = len(by_arm[arm]["steps"])
            outcomes.append(outcome)
    return {
        "schema": "agent-os-ckr4-agent-calibration10-graded/v1",
        "source_sha": head, "task_index": index,
        "task_id": task["task_id"],
        "public_hint_id": task["public_hint_id"],
        "model": report["model"], "model_id": report["model_id"],
        "canonical_ckr6_delivery_verified": False,
        "conditions": outcomes,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--patch-dir", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    result = grade(json.loads(args.manifest.read_text()),
                   json.loads((args.patch_dir / "runs.json").read_text()),
                   args.patch_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "task": result["task_id"],
        "correct": {x["arm"]: x["correct"] for x in result["conditions"]},
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
