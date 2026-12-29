"""Ten development tasks, with explicit public-hint eligibility review.

Replay only the ten calibration modules from PR #4525, never the reserved
90 evaluation cases. Relevance is conservative: an unrelated LL is worse
than an honest abstention. This is *not* authenticated CKR2 lesson selection.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from select_calibration10 import select as previous_select
from qualify100 import ROOT

REVIEWED_HINTS = {
    "cache_key.py": (None, "Deterministic JSON keys are unrelated to LL-37 provenance."),
    "ci_review_learning.py": ("LL-38", "Stale or conflicting evidence must fail closed."),
    "coding_failure_learning.py": (None, "Recurrence identity is not proven relevant to LL-37 or LL-38."),
    "decision_preflight.py": ("LL-38", "Stale versus current architecture evidence is relevant."),
    "lesson_enrichment.py": ("LL-37", "Source-owned revision and enrichment provenance are relevant."),
    "authorization.py": (None, "Timestamp validation has no established matching lesson."),
    "bulk_repair_facade.py": (None, "Continuation classification has no established matching lesson."),
    "candidate_environment_provenance.py": ("LL-37", "Source and structural provenance are relevant."),
    "ckr6_actions_receipt_guard.py": (None, "Admission policy is not equivalent to knowledge provenance."),
    "ckr6_agent_guidance_mcp.py": ("LL-37", "Guidance-source provenance and verification are relevant."),
}


def select(report: dict, head: str) -> dict:
    manifest = previous_select(report, head)
    modules = {t["source_file"].rsplit("/", 1)[-1] for t in manifest["tasks"]}
    if modules != set(REVIEWED_HINTS):
        raise ValueError("reviewed-task-module-drift")
    for task in manifest["tasks"]:
        hint, reason = REVIEWED_HINTS[task["source_file"].rsplit("/", 1)[-1]]
        task["public_hint_id"] = hint
        task["hint_review_reason"] = reason
        task["hint_selection_method"] = "manual_public_topic_review_not_ckr2"
    manifest["protocol_revision"] = "native-ollama-tools-v2"
    manifest["hint_review"] = "development-topic-review-not-independent-labeler"
    manifest["abstention_count"] = sum(t["public_hint_id"] is None for t in manifest["tasks"])
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qualification", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=ROOT, text=True).strip()
    if head != args.expected_sha:
        raise ValueError("exact-head-mismatch")
    result = select(json.loads(args.qualification.read_text()), head)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps({
        "tasks": len(result["tasks"]), "hinted": 10 - result["abstention_count"],
        "abstained": result["abstention_count"],
        "methods": result["protocol_revision"],
        "target0": result["tasks"][0]["source_file"].rsplit("/", 1)[-1],
        "target0_hint": result["tasks"][0]["public_hint_id"],
    }, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
