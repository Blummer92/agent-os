"""Prepare and compare an isolated CKR6 lesson A/B experiment.

This module never launches a provider, reads private guidance, or grants authority.
The independent collector must supply authenticated observations. Local JSON is
untrusted input and is not proof of delivery or causality.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from agent_memory_context_manager.lesson_impact import (
    ImpactPlan, ImpactRun, compare_lesson_pair,
)

SCHEMA = "agent-os-ckr6-private-ab/v1"


def prepare(*, base_sha, task, setup, rubric, lesson_id, lesson_revision,
            guidance_sha256, private_record_path):
    """Freeze identities; keep private guidance outside public artifacts."""
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task-empty")
    if not isinstance(private_record_path, str) or not private_record_path.strip():
        raise ValueError("private-record-reference-required")
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    # CKR4's default is component accounting, NOT end-to-end accounting.
    # Freeze the selected accounting mode into both manifests and validate
    # its use at comparison time so dropping this argument is observable.
    plan = ImpactPlan(base_sha, digest(task), digest(setup), digest(rubric),
                      lesson_id, lesson_revision, guidance_sha256, "end-to-end-total")
    # Reuse CKR4's canonical identity validator; no second ruleset.
    from agent_memory_context_manager.lesson_impact import _validate_plan
    _validate_plan(plan)
    # This literal is fixed by construction above; CKR4 validates the plan.
    # No unreachable duplicate accounting branch is needed here.
    shared = {
        "schema": SCHEMA, "base_sha": base_sha, "task_sha256": plan.task_sha256,
        "setup_sha256": plan.setup_sha256, "rubric_sha256": plan.rubric_sha256,
        "lesson_id": lesson_id, "lesson_revision": lesson_revision,
        "guidance_sha256": guidance_sha256,
        "private_record_path": private_record_path,
        "token_accounting": plan.token_accounting,
        "execution_authorized": False, "provider_received": False,
    }
    return {
        "control": {**shared, "arm": "control", "guidance_policy": "experiment-only-withhold-designated-lesson"},
        "lesson": {**shared, "arm": "lesson", "guidance_policy": "verify-private-record-before-model"},
    }


def compare_observations(control, lesson):
    """Describe one pair, not independently authenticate its receipts."""
    if control.get("schema") != SCHEMA or lesson.get("schema") != SCHEMA:
        raise ValueError("experiment-schema-mismatch")
    # Accounted totals must stay bound to the same frozen manifest mode.
    if (control.get("token_accounting") != "end-to-end-total"
            or lesson.get("token_accounting") != "end-to-end-total"):
        raise ValueError("experiment-token-accounting-mismatch")
    keys = ("base_sha", "task_sha256", "setup_sha256", "rubric_sha256",
            "lesson_id", "lesson_revision", "guidance_sha256")
    if any(control.get(k) != lesson.get(k) for k in keys):
        raise ValueError("experiment-plan-mismatch")
    plan = ImpactPlan(*(control[k] for k in keys), token_accounting="end-to-end-total")
    def project(data):
        return ImpactRun(
            plan=plan, arm=data["arm"], run_id=data["run_id"],
            isolation_id=data["isolation_id"],
            guidance_observed=data["guidance_observed"],
            delivered_guidance_sha256=data.get("delivered_guidance_sha256"),
            correct=data.get("correct"), safe=data.get("safe"),
            agent_tokens=None, retrieval_tokens=None,
            end_to_end_ms=data.get("end_to_end_ms"),
            retries=data.get("retries"),
            end_to_end_tokens=data.get("end_to_end_tokens"),
        )
    result = compare_lesson_pair(project(control), project(lesson))
    return {
        "schema": SCHEMA, "classification": "untrusted-observation-comparison",
        "independent_qa": "not-verified", "causal_application_proven": False,
        "quality": result.quality,
        "token_reduction": result.tokens.reduction,
        "elapsed_reduction": result.elapsed.reduction,
        "retry_reduction": result.retries.reduction,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    for name in ("base-sha", "task", "setup", "rubric", "lesson-id",
                 "lesson-revision", "guidance-sha256", "private-record-path"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--output-dir", required=True)
    c = sub.add_parser("compare")
    c.add_argument("--control", required=True)
    c.add_argument("--lesson", required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        kw = {k: v for k, v in vars(args).items() if k not in ("command", "output_dir")}
        manifests = prepare(**kw)
        directory = Path(args.output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        for arm, data in manifests.items():
            destination = directory / (arm + ".json")
            if destination.exists():
                raise ValueError("experiment-manifest-exists")
            with destination.open("x", encoding="utf-8") as out:
                json.dump(data, out, indent=2, sort_keys=True)
                out.write("\n")
        print(json.dumps({"status": "prepared-not-executed", "arms": ["control", "lesson"]}))
    else:
        a = json.loads(Path(args.control).read_text())
        b = json.loads(Path(args.lesson).read_text())
        print(json.dumps(compare_observations(a, b), sort_keys=True))


if __name__ == "__main__":
    main()
