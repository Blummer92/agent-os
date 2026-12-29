"""Fail-closed validation of all 10 public positive/negative probes before Qwen.

All original tests are still graded independently. Public probes are
development evidence and must be baseline-green, mutant-red and distinct
from the target hidden case (the exact target test is not invoked here).
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from coder12_public_probes import run_public_probe
from qualify100 import ROOT
from run_coder12_diagnostic10 import validate_manifest


def verify_probe(task: dict) -> dict:
    path = ROOT / task["source_file"]
    original = path.read_text(encoding="utf-8")
    if sha256(original.encode()).hexdigest() != task["source_sha256"]:
        raise ValueError("source-mismatch")
    mutation = task["mutation"]
    index = mutation["byte_offset"]
    old, new = mutation["original"], mutation["replacement"]
    if original[index:index + len(old)] != old:
        raise ValueError("mutation-anchor-mismatch")
    mutant = original[:index] + new + original[index + len(old):]
    if sha256(mutant.encode()).hexdigest() != task["mutated_sha256"]:
        raise ValueError("mutant-mismatch")
    green, baseline_detail = run_public_probe(task, ROOT)
    if green != "green":
        raise ValueError("public-baseline-not-green:" + task["task_id"]
                         + ":" + baseline_detail[-300:])
    try:
        path.write_text(mutant, encoding="utf-8")
        red, mutant_detail = run_public_probe(task, ROOT)
    finally:
        path.write_text(original, encoding="utf-8")
    if red != "red":
        raise ValueError("public-mutant-not-red:" + task["task_id"]
                         + ":" + red + ":" + mutant_detail[-400:])
    return {
        "task_id": task["task_id"], "target_case": task["test_case"],
        "source_file": task["source_file"], "baseline": green,
        "mutant": red,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    a = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    manifest = json.loads(a.manifest.read_text())
    validate_manifest(manifest, head)
    observations = [verify_probe(task) for task in manifest["tasks"]]
    if len(observations) != 10:
        raise ValueError("not-10-probed-tasks")
    result = {
        "schema": "agent-os-ckr4-coder12-public-probe-qualification/v1",
        "source_sha": head, "qualified": len(observations),
        "all_baseline_green": True, "all_mutant_red": True,
        "hidden_tests_not_run_as_public_probes": True,
        "private_ckr2_ckr6_verified": False, "model_calls": 0,
        "tasks": observations,
    }
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"status": "qualified", "public_cases": 10,
                      "baseline_green": 10, "mutant_red": 10}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
