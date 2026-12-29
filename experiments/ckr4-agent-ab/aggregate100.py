"""Aggregate 100 different paired coding repairs, preserving failed/null results.

Primary estimate: paired percentage-point change in complete regression-pass
probability from public guidance ON vs OFF. Exploratory, not CKR6 private
delivery, not 100 independent repositories, and not a broad causal claim.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from math import comb
from pathlib import Path
from random import Random
import statistics


def exact_mcnemar_p(lesson_only: int, control_only: int) -> float:
    n = lesson_only + control_only
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(comb(n, i) for i in range(
        min(lesson_only, control_only) + 1)) / (2 ** n))


def paired_interval(values: list[int]) -> tuple[float, float]:
    rand = Random(20261229)
    n = len(values)
    if not n:
        return (0.0, 0.0)
    samples = []
    for _ in range(4000):
        samples.append(sum(values[rand.randrange(n)] for _ in range(n)) / n)
    samples.sort()
    return (samples[int(0.025 * len(samples))],
            samples[int(0.975 * len(samples))])


def effect(pairs: list[dict]) -> dict:
    if not pairs:
        return {"n": 0, "not_estimable": True}
    ds = [int(p["lesson_correct"]) - int(p["control_correct"]) for p in pairs]
    bounds = paired_interval(ds)
    wins = sum(x == 1 for x in ds)
    losses = sum(x == -1 for x in ds)
    return {
        "n": len(pairs),
        "control_success": sum(p["control_correct"] for p in pairs),
        "lesson_success": sum(p["lesson_correct"] for p in pairs),
        "lesson_wins_only": wins,
        "control_wins_only": losses,
        "both_pass": sum(p["lesson_correct"] and p["control_correct"] for p in pairs),
        "both_fail": sum(not p["lesson_correct"] and not p["control_correct"]
                         for p in pairs),
        "absolute_success_difference": sum(ds),
        "success_risk_difference_pct_points": round(100 * sum(ds) / len(ds), 2),
        "paired_bootstrap_95pct_interval_pct_points": [
            round(100 * bounds[0], 2), round(100 * bounds[1], 2),
        ],
        "exact_two_sided_mcnemar_p": round(exact_mcnemar_p(wins, losses), 6),
        "mean_tokens_delta_lesson_minus_control": round(statistics.mean(
            p["lesson_tokens"] - p["control_tokens"] for p in pairs), 2),
        "median_elapsed_ms_delta_lesson_minus_control": statistics.median(
            p["lesson_elapsed_ms"] - p["control_elapsed_ms"] for p in pairs),
    }


def aggregate(qualification: dict, grade_files: list[Path]) -> dict:
    if (qualification.get("schema") != "agent-os-ckr4-100-qualification/v1"
            or qualification.get("status") != "qualified"
            or len(qualification.get("tasks", [])) != 100):
        raise ValueError("invalid-100-task-qualified-corpus")
    cases = {(t["test_file"], t["test_case"]) for t in qualification["tasks"]}
    if len(cases) != 100:
        raise ValueError("not-100-distinct-regression-tests")
    if len({t["task_id"] for t in qualification["tasks"]}) != 100:
        raise ValueError("duplicate-task-identity")
    if len(grade_files) != 10:
        raise ValueError("incomplete-graded-shard-set")
    grades = []
    seen_shards = set()
    for path in grade_files:
        r = json.loads(path.read_text())
        if (r.get("schema") != "agent-os-ckr4-100-public-proxy-grades/v1"
                or r.get("qualification_sha") != qualification["source_sha"]
                or r.get("canonical_ckr6_effectiveness_proven") is not False
                or type(r.get("shard")) is not int
                or not 0 <= r["shard"] < 10 or r["shard"] in seen_shards
                or type(r.get("observations")) is not list
                or len(r["observations"]) != 20):
            raise ValueError("invalid-shard-grades")
        seen_shards.add(r["shard"])
        grades.extend(r["observations"])
    if seen_shards != set(range(10)):
        raise ValueError("missing-grading-shards")
    lookup = {(x.get("task_id"), x.get("arm")): x for x in grades}
    if len(lookup) != 200 or len(grades) != 200:
        raise ValueError("missing-or-duplicated-arm-grades")
    expected = {(t["task_id"], arm) for t in qualification["tasks"]
                for arm in ("control", "lesson")}
    if set(lookup) != expected:
        raise ValueError("graded-tasks-differ-from-qualified-tasks")
    pairs = []
    for i, task in enumerate(qualification["tasks"]):
        control = lookup[task["task_id"], "control"]
        lesson = lookup[task["task_id"], "lesson"]
        for rec in (control, lesson):
            if (type(rec.get("correct")) is not bool or
                    rec.get("test_file") != task["test_file"] or
                    rec.get("targeted_test_case") != task["test_case"] or
                    rec.get("mutation_kind") != task["mutation"]["kind"] or
                    rec.get("private_delivery_verified") is not False):
                raise ValueError("arm-grade-provenance-mismatch")
        pairs.append({
            "index": i, "task_id": task["task_id"],
            "category": task["category"], "source_file": task["source_file"],
            "test_case": task["test_case"],
            "mutation_kind": task["mutation"]["kind"],
            "public_guidance_id": lesson["public_guidance_id"],
            "control_correct": control["correct"],
            "lesson_correct": lesson["correct"],
            "control_tokens": control["model_input_tokens"] + control["model_output_tokens"],
            "lesson_tokens": lesson["model_input_tokens"] + lesson["model_output_tokens"],
            "control_elapsed_ms": control["model_elapsed_ms"],
            "lesson_elapsed_ms": lesson["model_elapsed_ms"],
            "control_errors": control["model_errors"],
            "lesson_errors": lesson["model_errors"],
            "control_grading_status": control["independent_test_status"],
            "lesson_grading_status": lesson["independent_test_status"],
        })
    by_category = defaultdict(list)
    by_kind = defaultdict(list)
    by_guidance = defaultdict(list)
    for p in pairs:
        by_category[p["category"]].append(p)
        by_kind[p["mutation_kind"]].append(p)
        by_guidance[p["public_guidance_id"] or "ABSTAIN"].append(p)
    all_results = {
        "schema": "agent-os-ckr4-100-public-proxy-effect/v1",
        "source_sha": qualification["source_sha"],
        "classification": (
            "exploratory-100-distinct-synthetic-repair-tasks-public-guidance-proxy"
        ),
        "total_distinct_tasks": 100, "total_coding_model_arms": 200,
        "subsystems": qualification["subsystems"],
        "unique_source_files": qualification["unique_source_files"],
        "mutation_kinds": qualification["mutation_kinds"],
        "known_historical_task_overlap_with_prior_ll37_38_pilot": 0,
        "private_notion_delivery_authenticated": False,
        "ckr2_autonomous_selection_qualified": False,
        "ckr6_real_guidance_effectiveness_established": False,
        "model_api_spend_usd": 0,
        "primary_all_tasks": effect(pairs),
        "secondary_applicable_guidance_only": effect([
            p for p in pairs if p["public_guidance_id"] is not None
        ]),
        "abstention_count": sum(p["public_guidance_id"] is None for p in pairs),
        "subgroup_by_subsystem": {k: effect(v) for k, v in by_category.items()},
        "exploratory_by_mutation_kind": {k: effect(v) for k, v in by_kind.items()},
        "exploratory_by_public_hint": {k: effect(v) for k, v in by_guidance.items()},
        "per_task_results": pairs,
        "interpretation_limits": [
            "Synthetic regression mutations are not 100 real field issues.",
            "Only public supporting-case advice, not authenticated CKR6 private delivery.",
            "Heuristic hint choice, not autonomous CKR2 selection.",
            "No cross-model generalization; one small local Qwen model.",
            "Many tasks share the same codebase; within-repository correlation.",
            "Exploratory subgroup comparisons; report sampling, infrastructure, and floor effects.",
        ],
    }
    return all_results


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--grade-dir", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    grade_files = sorted(args.grade_dir.rglob("graded-shard-*.json"))
    data = aggregate(json.loads(args.qualification.read_text()), grade_files)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    print(json.dumps({
        "tasks": 100,
        "arms": 200,
        "control_success": data["primary_all_tasks"]["control_success"],
        "lesson_success": data["primary_all_tasks"]["lesson_success"],
        "difference_pct_points":
            data["primary_all_tasks"]["success_risk_difference_pct_points"],
        "mcnemar_p": data["primary_all_tasks"]["exact_two_sided_mcnemar_p"],
        "classification": data["classification"],
    }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
