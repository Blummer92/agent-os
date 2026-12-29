"""No-cost CKR4 C/D plan and untrusted-grade contract. Never dispatches models.

A green contract result is not a provider receipt, independent grader receipt,
or measured lesson effectiveness. These boundaries stay blocked until qualified.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
SEED = re.compile(r"[0-9a-f]{32}\Z")
ROOT = Path(__file__).resolve().parents[2]
TASKS = Path(__file__).with_name("tasks.json")
GRADE_FIELDS = frozenset({
    "task_id", "arm", "run_id", "isolation_id", "baseline_sha",
    "test_origin_sha", "fixture_sha256", "cases", "exit_code", "timed_out",
})


def _ishex(value: object, pattern: re.Pattern[str]) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _ids(task: str, arm: str, sha: str, seed: str) -> tuple[str, str]:
    digest = sha256(f"{sha}:{seed}:{task}:{arm}".encode("ascii")).hexdigest()
    return "ckr4-" + digest[:20], "isolation-" + digest[20:40]


def make_plan(manifest_bytes: bytes, qualification: dict, seed: str) -> dict:
    """Bind two historical red/green tasks to counterbalanced *unrun* arms."""
    from preflight import load_manifest
    from tempfile import TemporaryDirectory

    if not _ishex(seed, SEED):
        raise ValueError("seed-must-be-128-bit-hex")
    if type(manifest_bytes) is not bytes or len(manifest_bytes) > 128 * 1024:
        raise ValueError("manifest-invalid")
    # Canonical schema validation belongs to Gate A. No duplicate selector.
    with TemporaryDirectory() as directory:
        temporary = Path(directory) / "tasks.json"
        temporary.write_bytes(manifest_bytes)
        manifest = load_manifest(temporary)
    if type(qualification) is not dict or qualification.get("schema_version") != 2 or qualification.get("phase") != "preflight-only":
        raise ValueError("unqualified-gate-a-report")
    tested_sha = qualification.get("tested_sha")
    if not _ishex(tested_sha, HEX40):
        raise ValueError("invalid-tested-source")
    if qualification.get("task_manifest_sha256") != sha256(manifest_bytes).hexdigest():
        raise ValueError("qualification-manifest-mismatch")
    if (qualification.get("model_calls") != 0 or qualification.get("provider_receipts") != 0
            or qualification.get("matched_pairs") != 0 or qualification.get("lesson_delivery_verified") is not False):
        raise ValueError("qualification-not-offline")
    reported = qualification.get("tasks")
    if type(reported) is not list or len(reported) != len(manifest["tasks"]):
        raise ValueError("qualification-task-count-mismatch")
    checks = {}
    for entry in reported:
        if type(entry) is not dict or type(entry.get("task_id")) is not str or entry["task_id"] in checks:
            raise ValueError("qualification-duplicate-task")
        if entry.get("qualifies_red") is not True or entry.get("qualifies_reference_green") is not True:
            raise ValueError("qualification-not-red-green")
        if not _ishex(entry.get("fixture_sha256"), HEX64):
            raise ValueError("qualification-fixture-missing")
        checks[entry["task_id"]] = entry
    schedule = []
    for i, task in enumerate(manifest["tasks"]):
        check = checks.get(task["id"])
        if (check is None or check.get("baseline_sha") != task["baseline_sha"]
                or check.get("hidden_test_origin_sha") != manifest["task_origin_sha"]):
            raise ValueError("qualification-task-identity-mismatch")
        # Alternating first arm ensures balance for the two frozen tasks.
        first = (int(seed[:2], 16) + i) % 2
        order = ("control", "lesson") if first == 0 else ("lesson", "control")
        arms = []
        for arm in order:
            run_id, isolation_id = _ids(task["id"], arm, tested_sha, seed)
            arms.append({
                "arm": arm, "run_id": run_id, "isolation_id": isolation_id,
                "task_id": task["id"], "baseline_sha": task["baseline_sha"],
                "guidance_policy": "none" if arm == "control" else "verified-before-coding",
            })
        schedule.append({
            "task_id": task["id"], "baseline_sha": task["baseline_sha"],
            "test_origin_sha": manifest["task_origin_sha"],
            "fixture_sha256": check["fixture_sha256"],
            "cases": sorted(task["baseline_assertions"] + task["passing_controls"]),
            "arms": arms,
        })
    return {
        "schema": "agent-os-ckr4-gate-cd-plan/v1",
        "status": "blocked-pending-secure-transport-and-spend-authorization",
        "qualification_sha": tested_sha,
        "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "counterbalance_seed": seed,
        "api_spending_authorized": False,
        "execution_enabled": False,
        "model_calls": 0,
        "matched_pairs": 0,
        "independent_grading_verified": False,
        "lesson_effectiveness_measured": False,
        "tasks": schedule,
    }


def provisional_grades(plan: dict, task_id: str, reports: list[dict]) -> dict:
    """Summarize claimed held-out outcomes; never emit a verified impact score."""
    if (type(plan) is not dict or plan.get("schema") != "agent-os-ckr4-gate-cd-plan/v1"
            or plan.get("execution_enabled") is not False):
        raise ValueError("unqualified-plan")
    tasks = [t for t in plan["tasks"] if t.get("task_id") == task_id]
    if len(tasks) != 1 or type(reports) is not list or len(reports) != 2:
        raise ValueError("pair-identity-invalid")
    task = tasks[0]
    arms = {a["arm"]: a for a in task["arms"]}
    seen = {}
    for report in reports:
        if type(report) is not dict or set(report) != GRADE_FIELDS:
            raise ValueError("grade-fields-invalid")
        arm = report.get("arm")
        if arm not in ("control", "lesson") or arm in seen:
            raise ValueError("grade-arm-invalid")
        expected = arms[arm]
        for field, value in (
            ("task_id", task_id), ("run_id", expected["run_id"]),
            ("isolation_id", expected["isolation_id"]),
            ("baseline_sha", task["baseline_sha"]),
            ("test_origin_sha", task["test_origin_sha"]),
            ("fixture_sha256", task["fixture_sha256"]),
        ):
            if report.get(field) != value:
                raise ValueError("grade-identity-mismatch")
        cases = report["cases"]
        if (type(cases) is not dict or set(cases) != set(task["cases"])
                or any(type(value) is not str or value not in ("passed", "assertion-failed", "invalid")
                       for value in cases.values())
                or type(report["timed_out"]) is not bool
                or (report["exit_code"] is not None and (type(report["exit_code"]) is not int
                    or report["exit_code"] not in range(0, 6)))):
            raise ValueError("grade-cases-invalid")
        claimed_correct = (report["timed_out"] is False and report["exit_code"] == 0
                           and all(value == "passed" for value in cases.values()))
        seen[arm] = {"claimed_correct": claimed_correct, "failed_cases": sum(
            value != "passed" for value in cases.values())}
    return {
        "task_id": task_id,
        "classification": "untrusted-grade-observations-only",
        "claimed_results": seen,
        "independent_grading_verified": False,
        "provider_delivery_verified": False,
        "lesson_effectiveness_measured": False,
        "impact_comparator_invoked": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--offline", action="store_true", required=True)
    ap.add_argument("--qualification", type=Path, required=True)
    ap.add_argument("--expected-sha", required=True)
    ap.add_argument("--seed", required=True, help="128-bit hex seed, recorded for reproducibility")
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    source = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                            text=True, capture_output=True, check=False)
    if source.returncode or source.stdout.strip() != args.expected_sha or not _ishex(args.expected_sha, HEX40):
        ap.error("exact-commit-mismatch")
    raw = args.qualification.read_bytes()
    if len(raw) > 1024 * 1024:
        ap.error("qualification-too-large")
    plan = make_plan(TASKS.read_bytes(), json.loads(raw), args.seed)
    if plan["qualification_sha"] != args.expected_sha:
        ap.error("qualification-commit-mismatch")
    args.report.write_text(json.dumps(plan, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": plan["status"], "tasks": len(plan["tasks"]),
                      "model_calls": 0, "matched_pairs": 0}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
