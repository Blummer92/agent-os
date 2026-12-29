"""Read-only, fail-closed public CKR-Bench CI readiness audit.

This module deliberately cannot authenticate private CKR6 delivery. That
requires an owner-approved protected host outside a public pull_request job.
It cannot launch Qwen or claim an efficacy result.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

SCHEMA = "agent-os-ckr-bench/readiness-v1"
ARMS = ["no_lesson", "unrelated_placebo", "authenticated_applicable_ckr"]
SHA = re.compile(r"^[0-9a-f]{40}$")
HEX = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_KEYS = frozenset({
    "lesson_text", "private_notion_content", "what_to_do_next_time",
    "guardrail", "notion_token", "github_token", "api_key", "secret",
})


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return result if result.tzinfo is not None else None


def _has_forbidden_key(value):
    if isinstance(value, dict):
        return any(str(key).lower() in FORBIDDEN_KEYS or
                   _has_forbidden_key(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_forbidden_key(item) for item in value)
    return False


def inspect_readiness(manifest, *, source_sha, now=None):
    """Return only public, text-free structural observations; never dispatch."""
    if not isinstance(manifest, dict):
        raise ValueError("manifest-must-be-object")
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now-must-be-timezone-aware")
    reasons = []
    if _has_forbidden_key(manifest):
        reasons.append("private-lesson-or-credential-field-in-public-manifest")
    if manifest.get("schema") != SCHEMA:
        reasons.append("unknown-manifest-schema")
    if manifest.get("preregistration_status") != "FROZEN":
        reasons.append("preregistration-not-frozen")
    if not isinstance(source_sha, str) or SHA.fullmatch(source_sha) is None:
        reasons.append("source-sha-invalid")
    if manifest.get("source_control_commit") != source_sha:
        reasons.append("source-provenance-not-frozen")
    if manifest.get("arms") != ARMS:
        reasons.append("arms-not-identical-three-way-comparison")
    if manifest.get("task_target") != 10:
        reasons.append("target-must-be-ten")
    tasks = manifest.get("tasks", [])
    structurally_qualified = 0
    if not isinstance(tasks, list) or len(tasks) != 10:
        reasons.append("ten-new-qualified-tasks-required")
        tasks = [] if not isinstance(tasks, list) else tasks
    ids = []
    for task in tasks:
        if not isinstance(task, dict):
            reasons.append("malformed-task")
            continue
        ids.append(task.get("task_id"))
        required = ("task_id", "source_file", "test_case", "source_sha256",
                    "mutated_sha256", "baseline_green_receipt",
                    "mutant_red_receipt", "independent_reviewer_receipt",
                    "applicability_provenance_receipt", "prior_development_excluded")
        if any(not task.get(k) for k in required):
            reasons.append("task-source-or-independent-lesson-proof-missing")
            continue
        if not (isinstance(task["source_sha256"], str)
                and HEX.fullmatch(task["source_sha256"])
                and isinstance(task["mutated_sha256"], str)
                and HEX.fullmatch(task["mutated_sha256"])):
            reasons.append("task-source-hash-invalid")
            continue
        if task.get("prior_development_excluded") is not True:
            reasons.append("development-task-contamination")
            continue
        structurally_qualified += 1
    if len(ids) != len(set(str(v) for v in ids)):
        reasons.append("duplicate-task-identities")
    model = manifest.get("model", {})
    if not isinstance(model, dict):
        model = {}
    if (model.get("tag") != "qwen3.5:9b"
            or model.get("interface") != "direct"
            or model.get("temperature") != 0
            or model.get("max_model_requests_per_attempt") != 1):
        reasons.append("model-interface-or-budget-not-frozen")
    if not isinstance(model.get("digest"), str) or HEX.fullmatch(model["digest"]) is None:
        reasons.append("model-digest-not-pinned")
    execution = manifest.get("execution", {})
    if not isinstance(execution, dict):
        execution = {}
    if (execution.get("max_parallel_model_jobs") != 2
            or execution.get("model_api_spend_authorized") is not False):
        reasons.append("concurrency-or-cost-policy-invalid")
    beginning = _date(manifest.get("campaign_start_utc"))
    deadline = _date(manifest.get("dispatch_deadline_utc"))
    expiry = _date(manifest.get("outer_expiry_utc"))
    if not beginning or not deadline or not expiry or not beginning < deadline < expiry:
        reasons.append("campaign-dates-invalid")
    elif now >= deadline:
        reasons.append("campaign-dispatch-deadline-expired")
    ckr = manifest.get("ckr", {})
    if not isinstance(ckr, dict):
        ckr = {}
    if not ckr.get("retrieval_provenance_receipts"):
        reasons.append("ckr2-selection-receipts-missing")
    if not ckr.get("private_delivery_attestation"):
        reasons.append("ckr6-private-delivery-attestation-missing")
    if not ckr.get("verified_model_exposure_receipts"):
        reasons.append("qwen-model-exposure-receipts-missing")
    grading = manifest.get("grading", {})
    if not isinstance(grading, dict):
        grading = {}
    if (grading.get("independent_full_hidden_grader") is not True
            or grading.get("paired_analysis_required") is not True):
        reasons.append("independent-grading-contract-invalid")
    # A public PR checkout is an untrusted source. A JSON field or arbitrary
    # pasted receipt is NEVER proof that a private protected host is installed.
    # Even a structurally complete manifest cannot enable authenticated trial.
    reasons.append("protected-owner-host-must-independently-attest-outside-public-ci")
    return {
        "schema": "agent-os-ckr-bench/readiness-report-v1",
        "status": "BLOCKED_CANONICAL_CKR_TRIAL",
        "source_sha": source_sha,
        "structurally_qualified_task_declarations": structurally_qualified,
        "task_target": 10,
        "model_calls": 0,
        "paid_api_calls": 0,
        "verified_canonical_lesson_deliveries": 0,
        "independent_effectiveness_grades": 0,
        "reason_codes": sorted(set(reasons)),
        "source": "public-ci-only-no-private-handoff",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    args = parser.parse_args()
    report = inspect_readiness(json.loads(args.manifest.read_text(encoding="utf-8")),
                               source_sha=args.source_sha)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    print(json.dumps(report, sort_keys=True))
    # Audit job succeeds with an honest BLOCKED status; it is not trial success.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
