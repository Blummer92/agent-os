"""Fresh-runner independent grading of 10 actual source-patch pairs.

The scorer uses the original, prequalified real test modules; those modules
are never sent in the model prompt. No private canonical lesson-effect claim.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

from qualify100 import ROOT, pytest_report

ALLOWED_PREFIXES = (
    "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/",
)


def verify_path(rel: str) -> Path:
    if (type(rel) is not str or
            (not any(rel.startswith(p) for p in ALLOWED_PREFIXES))
            or not rel.endswith(".py") or ".." in Path(rel).parts):
        raise ValueError("unauthorized-source-path")
    path = (ROOT / rel).resolve()
    if not path.is_relative_to(ROOT) or path.is_symlink():
        raise ValueError("unsafe-source-path")
    return path


def grade_task(task: dict, arm: str, metadata: dict, patch_dir: Path,
               work: Path) -> dict:
    source_path = verify_path(task["source_file"])
    original = source_path.read_text(encoding="utf-8")
    if sha256(original.encode()).hexdigest() != task["source_sha256"]:
        raise ValueError("baseline-source-identity-mismatch")
    mutation = task["mutation"]
    start, old = mutation["byte_offset"], mutation["original"]
    if original[start:start + len(old)] != old:
        raise ValueError("frozen-mutation-identity-mismatch")
    mutant = original[:start] + mutation["replacement"] + original[start + len(old):]
    if sha256(mutant.encode()).hexdigest() != task["mutated_sha256"]:
        raise ValueError("frozen-mutant-identity-mismatch")
    if (metadata.get("task_id") != task["task_id"] or
            metadata.get("arm") != arm or
            metadata.get("mutant_sha256") != task["mutated_sha256"] or
            metadata.get("source_file") != task["source_file"] or
            metadata.get("ckr6_private_delivery_verified") is not False):
        raise ValueError("run-report-identity-mismatch")
    expected_filename = task["task_id"] + "-" + arm + ".py"
    if metadata["candidate_file"] != expected_filename:
        raise ValueError("candidate-file-not-bound")
    candidate_path = patch_dir / expected_filename
    if candidate_path.is_symlink() or not candidate_path.is_file():
        raise ValueError("missing-or-linked-model-patch")
    raw = candidate_path.read_bytes()
    if len(raw) > 32_000 or sha256(raw).hexdigest() != metadata["source_after_sha256"]:
        raise ValueError("candidate-patch-size-or-digest")
    replacement = raw.decode("utf-8")
    # The candidate is untrusted model output, never entitled to write any
    # repository file other than the bound source under this ephemeral runner.
    starttime = __import__("time").monotonic()
    source_path.write_text(replacement, encoding="utf-8")
    try:
        status, failures = pytest_report(task["test_file"], work / "junit.xml", timeout=90)
    finally:
        source_path.write_text(original, encoding="utf-8")
    elapsed_ms = round(1000 * (__import__("time").monotonic() - starttime))
    correct = status == "green"
    return {
        "task_id": task["task_id"], "arm": arm,
        "category": task["category"],
        "source_file": task["source_file"],
        "test_file": task["test_file"], "targeted_test_case": task["test_case"],
        "mutation_kind": mutation["kind"],
        "independent_test_status": status,
        "correct": bool(correct),
        "failed_cases_count": len(failures),
        "grader_elapsed_ms": elapsed_ms,
        "model_calls": metadata["model_calls"],
        "model_input_tokens": metadata["model_input_tokens"],
        "model_output_tokens": metadata["model_output_tokens"],
        "model_elapsed_ms": metadata["elapsed_ms"],
        "model_invalid_actions": metadata["invalid_actions"],
        "model_errors": metadata["errors"],
        "public_guidance_id": metadata["public_guidance_id"],
        "private_delivery_verified": False,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if not 0 <= args.shard < 10:
        raise ValueError("shard-out-of-range")
    qual = json.loads(args.qualification.read_text())
    latest_head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                          cwd=ROOT, text=True).strip()
    if (qual.get("schema") != "agent-os-ckr4-100-qualification/v1"
            or qual.get("status") != "qualified"
            or qual.get("source_sha") != latest_head
            or len(qual.get("tasks", [])) != 100):
        raise ValueError("grader-qualification-not-exact-or-not-full")
    runs = json.loads((args.models / "runs.json").read_text())
    if (runs.get("schema") != "agent-os-ckr4-100-public-proxy-runs/v1"
            or runs.get("qualification_sha") != latest_head
            or runs.get("shard") != args.shard
            or runs.get("private_lesson_guidance_verified") is not False):
        raise ValueError("untrusted-model-report")
    entries = runs.get("runs")
    if type(entries) is not list or len(entries) != 20:
        raise ValueError("expected-twenty-matched-arm-records")
    key_list = [(x.get("task_id"), x.get("arm")) for x in entries]
    expected = {
        (task["task_id"], arm)
        for task in qual["tasks"][args.shard*10:args.shard*10+10]
        for arm in ("control", "lesson")
    }
    if set(key_list) != expected or len(set(key_list)) != 20:
        raise ValueError("shard-arms-missing-or-duplicated")
    by_key = {(x["task_id"], x["arm"]): x for x in entries}
    from tempfile import TemporaryDirectory
    out = []
    with TemporaryDirectory(prefix="ckr4-100-grading-") as tmp:
        for task in qual["tasks"][args.shard*10:args.shard*10+10]:
            for arm in ("control", "lesson"):
                result = grade_task(task, arm, by_key[(task["task_id"], arm)],
                                    args.models, Path(tmp))
                out.append(result)
                print(json.dumps({k:result[k] for k in (
                    "task_id", "arm", "correct", "independent_test_status"
                )}), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "schema": "agent-os-ckr4-100-public-proxy-grades/v1",
        "qualification_sha": latest_head, "shard": args.shard,
        "canonical_ckr6_effectiveness_proven": False,
        "observations": out,
    }
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
