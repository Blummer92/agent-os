"""Descriptive calibration: ten distinct tasks, three independently graded arms.

No statistical CKR6 claim may originate from this 10-task development pilot.
A separate frozen evaluation corpus and authenticated delivery are mandatory.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from random import Random
import statistics

CONDITIONS = ("control", "irrelevant", "relevant")


def interval(values: list[int]) -> tuple[float, float]:
    if not values:
        return (0., 0.)
    rng = Random(20261229)
    n = len(values)
    samples = [sum(values[rng.randrange(n)] for _ in range(n)) / n
               for _ in range(3000)]
    samples.sort()
    return (samples[int(.025 * len(samples))],
            samples[int(.975 * len(samples))])


def aggregate(manifest: dict, graded: list[dict]) -> dict:
    if (manifest.get("schema") != "agent-os-ckr4-agent-calibration10/v1"
            or manifest.get("status") != "calibration-only"
            or len(manifest.get("tasks", [])) != 10
            or len(graded) != 10):
        raise ValueError("incomplete-calibration-manifest")
    if {x.get("task_index") for x in graded} != set(range(10)):
        raise ValueError("duplicate-or-missing-grades")
    model_ids = {x.get("model_id") for x in graded}
    if len(model_ids) != 1:
        raise ValueError("different-model-digests")
    rows = []
    for row in graded:
        task = manifest["tasks"][row["task_index"]]
        if (row.get("source_sha") != manifest["source_sha"]
                or row.get("task_id") != task["task_id"]
                or row.get("public_hint_id") != task["public_hint_id"]
                or row.get("canonical_ckr6_delivery_verified") is not False):
            raise ValueError("unbound-grade-or-authority-claim")
        d = {o["arm"]: o for o in row["conditions"]}
        if set(d) != set(CONDITIONS) or len(row["conditions"]) != 3:
            raise ValueError("invalid-condition-set")
        if any(type(o["correct"]) is not bool for o in d.values()):
            raise ValueError("grade-not-boolean")
        rows.append({
            "task_index": row["task_index"],
            "task_id": task["task_id"],
            "category": task["category"],
            "module": task["source_file"].split("/")[-1],
            "kind": task["mutation"]["kind"],
            "hint_id": task["public_hint_id"],
            "correct": {arm: d[arm]["correct"] for arm in CONDITIONS},
            "test_status": {arm: d[arm]["independent_test_status"]
                            for arm in CONDITIONS},
            "input_tokens": {arm: d[arm]["model_input_tokens"]
                             for arm in CONDITIONS},
            "output_tokens": {arm: d[arm]["model_output_tokens"]
                              for arm in CONDITIONS},
            "elapsed_ms": {arm: d[arm]["model_elapsed_ms"]
                            for arm in CONDITIONS},
            "visible_tests": {arm: d[arm]["visible_tests_run"]
                              for arm in CONDITIONS},
            "errors": {arm: d[arm]["model_errors"] for arm in CONDITIONS},
        })
    rows.sort(key=lambda x: x["task_index"])
    successes = {arm: sum(row["correct"][arm] for row in rows)
                 for arm in CONDITIONS}
    paired = {}
    for arm in ("irrelevant", "relevant"):
        eligible = [r for r in rows if arm != "relevant" or r["hint_id"] is not None]
        diffs = [int(r["correct"][arm]) - int(r["correct"]["control"])
                 for r in eligible]
        ci = interval(diffs)
        paired[arm] = {
            "n": len(eligible),
            "wins_over_control": sum(d == 1 for d in diffs),
            "losses_to_control": sum(d == -1 for d in diffs),
            "net_repair_difference": sum(diffs),
            "success_delta_pct_points": round(100 * sum(diffs) / len(diffs), 1),
            "bootstrap_95pct_interval_pct_points": [
                round(100 * ci[0], 1), round(100 * ci[1], 1)],
            "mean_token_delta": round(statistics.mean(
                (r["input_tokens"][arm] + r["output_tokens"][arm]) -
                (r["input_tokens"]["control"] + r["output_tokens"]["control"])
                for r in eligible), 1),
            "median_elapsed_delta_ms": statistics.median(
                r["elapsed_ms"][arm] - r["elapsed_ms"]["control"]
                for r in eligible),
        }
    invalid = sum(r["test_status"][arm] in ("invalid", "timeout")
                  for r in rows for arm in CONDITIONS)
    # Operational gate, not an effect-size or efficacy threshold.
    adequately_calibrated = (
        2 <= successes["control"] <= 8
        and invalid <= 3
        and all(r["input_tokens"][arm] > 0 for r in rows for arm in CONDITIONS)
        and all(r["visible_tests"][arm] >= 1 for r in rows for arm in CONDITIONS)
    )
    return {
        "schema": "agent-os-ckr4-agent-calibration10-summary/v1",
        "source_sha": manifest["source_sha"],
        "model": "qwen3.5:9b", "model_id": next(iter(model_ids)),
        "tasks": 10, "arms": 30, "distinct_modules": 10,
        "successes": successes, "paired": paired,
        "invalid_grader_outcomes": invalid,
        "calibration_adequacy": (
            "pass-for-separate-holdout-review" if adequately_calibrated
            else "fail-or-inconclusive-redesign-required"),
        "eligible_hinted_tasks": sum(r["hint_id"] is not None for r in rows),
        "CKR2_autonomous_selection_verified": False,
        "CKR6_authenticated_delivery_verified": False,
        "CKR6_effectiveness_established": False,
        "public_guidance_proxy_only": True,
        "interpretation": (
            "Development-only calibration using synthetic regressions and public "
            "non-authoritative guidance; this report is not proof of CKR6 value. "
            "The 90 held-out cases remain unused by this pilot."
        ),
        "per_task": rows,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--grade-dir", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    files = sorted(args.grade_dir.rglob("graded-task-*.json"))
    output = aggregate(json.loads(args.manifest.read_text()),
                       [json.loads(f.read_text()) for f in files])
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(output, sort_keys=True, indent=2) + "\n")
    print(json.dumps({k: output[k] for k in (
        "tasks", "arms", "successes", "paired", "calibration_adequacy"
    )}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
