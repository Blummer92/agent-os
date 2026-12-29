"""Descriptive Coder1/Coder2 interface diagnostics; NEVER CKR6 efficacy."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import mean, median

PROTOCOLS = ("direct", "json", "native")


def summarize(manifest: dict, graded: list[dict]) -> dict:
    if (manifest.get("schema") != "agent-os-ckr4-coder12-diagnostic10/v1"
            or manifest.get("status") != "qualified-development-only"
            or len(manifest.get("tasks", [])) != 10
            or len(graded) != 10
            or {x.get("task_index") for x in graded} != set(range(10))):
        raise ValueError("incomplete-calibration-grading")
    rows = []
    digests = set()
    for report in graded:
        task = manifest["tasks"][report["task_index"]]
        if (report.get("source_sha") != manifest["source_sha"]
                or report.get("task_id") != task["task_id"]
                or report.get("auth_ckr2_ckr6_effectiveness") is not False):
            raise ValueError("cross-task-or-head-grade")
        digests.add(report.get("model_id"))
        data = report.get("protocol_results")
        if (not isinstance(data, list) or len(data) != 3
                or {x.get("protocol") for x in data} != set(PROTOCOLS)):
            raise ValueError("missing-independent-protocol-score")
        rows.append({
            "task_index": report["task_index"],
            "task_id": task["task_id"], "module": task["source_file"].split("/")[-1],
            "category": task["category"], "kind": task["mutation"]["kind"],
            "scores": {
                x["protocol"]: {
                    "correct": x["correct"],
                    "status": x["independent_test_status"],
                    "edits": x["model_calls"] if False else x.get("steps") and sum(
                        y["action"] == "edit" and y.get("accepted", False)
                        for y in x["steps"]) or 0,
                    "invalid_actions": x["model_invalid_actions"],
                    "model_calls": x["model_calls"],
                    "input_tokens": x["model_input_tokens"],
                    "output_tokens": x["model_output_tokens"],
                    "elapsed_ms": x["model_elapsed_ms"],
                    "public_probe_after": x["public_probe_after"],
                    "visible_probe_calls": x["visible_probe_runs"],
                    "errors": x["model_errors"],
                } for x in data
            },
        })
    if len(digests) != 1 or None in digests:
        raise ValueError("unmatched-model-digest")
    rows.sort(key=lambda x: x["task_index"])
    metrics = {}
    for protocol in PROTOCOLS:
        x = [row["scores"][protocol] for row in rows]
        metrics[protocol] = {
            "n": len(x), "independently_correct": sum(t["correct"] for t in x),
            "final_public_probe_passes": sum(
                t["public_probe_after"] == "green" for t in x),
            "attempts_with_edits": sum(t["edits"] > 0 for t in x),
            "visible_probe_calls": sum(t["visible_probe_calls"] for t in x),
            "invalid_actions": sum(t["invalid_actions"] for t in x),
            "protocol_or_model_errors": sum(bool(t["errors"]) for t in x),
            "non_green_independent_statuses": dict(Counter(
                t["status"] for t in x if not t["correct"])),
            "total_model_calls": sum(t["model_calls"] for t in x),
            "mean_total_tokens": round(mean(
                t["input_tokens"] + t["output_tokens"] for t in x)),
            "median_elapsed_seconds": round(
                median(t["elapsed_ms"] for t in x) / 1000, 2),
        }
    comparisons = {}
    for alternative in ("native", "json"):
        pairs = [(row["scores"][alternative]["correct"],
                  row["scores"]["direct"]["correct"]) for row in rows]
        comparisons[alternative + "_vs_direct"] = {
            "alternative_only_success": sum(a and not b for a, b in pairs),
            "direct_only_success": sum(b and not a for a, b in pairs),
            "both_success": sum(a and b for a, b in pairs),
            "neither_success": sum(not a and not b for a, b in pairs),
        }
    return {
        "schema": "agent-os-ckr4-coder12-diagnostic10-summary/v1",
        "source_sha": manifest["source_sha"], "model": "qwen3.5:9b",
        "model_id": next(iter(digests)),
        "ten_distinct_source_regressions": True,
        "total_model_attempts": 30,
        "protocol_metrics": metrics, "paired_protocol_comparisons": comparisons,
        "per_task": rows,
        "lesson_effectiveness_measured": False,
        "ckr2_autonomous_selection_verified": False,
        "ckr6_private_delivery_verified": False,
        "meaning": (
            "Diagnostic comparisons use one model and different interaction "
            "interfaces, not randomized CKR6 treatments. Native and JSON "
            "allow more calls than direct patch; time/token differences are "
            "descriptive and not resource-budget-controlled causal estimates."
        ),
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--graded-dir", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    a = p.parse_args()
    files = sorted(a.graded_dir.rglob("graded-task-*.json"))
    report = summarize(
        json.loads(a.manifest.read_text()),
        [json.loads(f.read_text()) for f in files],
    )
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report["protocol_metrics"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
