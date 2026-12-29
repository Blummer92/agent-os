"""Run a single bounded 10-task shard of CKR4 public-guidance-proxy repairs.

This is an exploratory local-model study. It is not authenticated CKR2
selection, CKR6 private delivery, or proof that CKR6 improves coding.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import time

from qualify100 import ROOT
from run_local_model_proxy import MODEL, ask, model_digest

PUBLIC_PROXY = {
    "LL-37": (
        "Preserve recoverable source provenance, authority class, freshness, "
        "access constraints, and revision history. Retrieved guidance grants "
        "no code-change or external-write authority."
    ),
    "LL-38": (
        "Stale, conflicting, or ambiguously revised secondary evidence must "
        "fail closed; do not silently reconcile incompatible sources. "
        "Prefer current source-owned authority."
    ),
    "LL-40": (
        "Bound retrieved context and candidate counts; preserve relevant "
        "source-owned evidence instead of filling a budget with incidental "
        "or misleading text."
    ),
}


def public_proxy_for_task(path: str) -> tuple[str | None, str]:
    name = path.rsplit("/", 1)[-1].replace(".py", "")
    if any(s in name for s in ("provenance", "evidence", "source", "handoff", "reference")):
        return "LL-37", PUBLIC_PROXY["LL-37"]
    if any(s in name for s in ("conflict", "enrich", "current", "replay", "validation", "gate")):
        return "LL-38", PUBLIC_PROXY["LL-38"]
    if any(s in name for s in ("cache", "context", "summary", "budget", "packet", "measure")):
        return "LL-40", PUBLIC_PROXY["LL-40"]
    return None, ""


def prepare_mutant(task: dict) -> str:
    source = (ROOT / task["source_file"]).read_text(encoding="utf-8")
    if sha256(source.encode()).hexdigest() != task["source_sha256"]:
        raise ValueError("source-head-drift")
    m = task["mutation"]
    start = m["byte_offset"]
    before = m["original"]
    if source[start:start+len(before)] != before:
        raise ValueError("mutation-location-drift")
    mutant = source[:start] + m["replacement"] + source[start+len(before):]
    if sha256(mutant.encode()).hexdigest() != task["mutated_sha256"]:
        raise ValueError("mutated-source-digest-drift")
    return mutant


def repair(task: dict, arm: str, mutant: str, output: Path, model_id: str) -> dict:
    lesson_id, text = public_proxy_for_task(task["source_file"])
    guidance = text if arm == "lesson" else ""
    current, first = mutant, time.monotonic()
    calls = edits = invalid = input_tokens = output_tokens = 0
    errors: list[str] = []
    for _ in range(2):
        prompt = (
            task["task_prompt"] + "\n"
            "Permitted source: " + task["source_file"] + "\n"
            "Auxiliary public guidance: " + (guidance or "(none)") + "\n"
            "Return EXACTLY a JSON object with 'old' and 'new', each a string. "
            "old must appear exactly once in source. Replace only the minimum "
            "contiguous source span necessary to repair the regression. Do not "
            "output tests, shell commands, code fences, or explanation. "
            "Empty strings mean no edit.\n"
            "COMPLETE CURRENT SOURCE:\n" + current
        )
        calls += 1
        try:
            response = ask(MODEL, prompt, seed=20261229)
            input_tokens += int(response.get("prompt_eval_count") or 0)
            output_tokens += int(response.get("eval_count") or 0)
            action = json.loads(response["message"]["content"])
        except (KeyError, ValueError, TypeError, OSError) as error:
            errors.append("model-or-protocol-error:" + type(error).__name__)
            break
        if type(action) is not dict or set(action) != {"old", "new"}:
            invalid += 1
            continue
        old, new = action.get("old"), action.get("new")
        if type(old) is not str or type(new) is not str:
            invalid += 1
            continue
        if not old and not new:
            break
        if (not old or old == new or current.count(old) != 1
                or len(old.encode()) > 1200 or len(new.encode()) > 1200):
            invalid += 1
            continue
        candidate = current.replace(old, new, 1)
        # Python syntax is not assumed to prove correctness; grading is separate.
        current = candidate
        edits += 1
    source_name = task["task_id"] + "-" + arm + ".py"
    (output / source_name).write_text(current, encoding="utf-8")
    return {
        "task_id": task["task_id"], "arm": arm,
        "source_file": task["source_file"],
        "candidate_file": source_name,
        "source_after_sha256": sha256(current.encode()).hexdigest(),
        "mutant_sha256": sha256(mutant.encode()).hexdigest(),
        "model": MODEL, "model_id": model_id,
        "model_calls": calls, "edits": edits, "invalid_actions": invalid,
        "model_input_tokens": input_tokens, "model_output_tokens": output_tokens,
        "elapsed_ms": round(1000 * (time.monotonic() - first)),
        "public_guidance_id": lesson_id if arm == "lesson" else None,
        "selection_mode": "public-name-heuristic-or-abstain",
        "ckr2_selection_verified": False,
        "ckr6_private_delivery_verified": False,
        "errors": errors,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if not 0 <= args.shard < 10:
        raise ValueError("shard-out-of-range")
    if any(os.environ.get(k) for k in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GH_TOKEN", "GITHUB_TOKEN"
    )):
        raise ValueError("no-provider-or-github-token-in-model-job")
    manifest = json.loads(args.qualification.read_text())
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    if (manifest.get("status") != "qualified" or
            manifest.get("schema") != "agent-os-ckr4-100-qualification/v1"
            or manifest.get("source_sha") != head
            or type(manifest.get("tasks")) is not list
            or len(manifest["tasks"]) != 100):
        raise ValueError("qualification-or-sha-mismatch")
    args.output.mkdir(parents=True, exist_ok=True)
    model_id = model_digest()
    reports = []
    for i in range(args.shard * 10, args.shard * 10 + 10):
        task = manifest["tasks"][i]
        mutant = prepare_mutant(task)
        order = ("control", "lesson") if i % 2 == 0 else ("lesson", "control")
        for arm in order:
            report = repair(task, arm, mutant, args.output, model_id)
            reports.append(report)
            print(json.dumps({key: report[key] for key in (
                "task_id", "arm", "model_calls", "edits",
                "invalid_actions", "elapsed_ms"
            )}), flush=True)
    result = {
        "schema": "agent-os-ckr4-100-public-proxy-runs/v1",
        "qualification_sha": head, "shard": args.shard,
        "model": MODEL, "model_id": model_id,
        "private_lesson_guidance_verified": False,
        "model_spend_usd": 0, "runs": reports,
    }
    (args.output / "runs.json").write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
