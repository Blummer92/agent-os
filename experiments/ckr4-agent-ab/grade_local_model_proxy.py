"""Fresh-job withheld regression grading for *real* local-model patch artifacts.

No model calls or private guidance access. Only published historical test
cases are scored. This never proves canonical CKR2/CKR6 lesson effectiveness.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from preflight import ROOT, load_manifest


def run(args: list[str], *, cwd: Path, env: dict | None = None,
        timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                          text=True, check=False, timeout=timeout)


def grade_one(row: dict, original_sha: str, archive: Path,
              record: dict, fixture: bytes) -> dict:
    task_id, arm = row["id"], record["arm"]
    pair = task_id + "-" + arm
    patch_file = archive / (pair + ".patch")
    patch_bytes = patch_file.read_bytes()
    if sha256(patch_bytes).hexdigest() != record["patch_sha256"]:
        raise ValueError("patch-digest-mismatch")
    if (record.get("task_id") != task_id
            or record.get("baseline_sha") != row["baseline_sha"]
            or type(record.get("model_calls")) is not int
            or not 1 <= record["model_calls"] <= 3):
        raise ValueError("model-run-identity-invalid")

    with TemporaryDirectory(prefix="ckr4-independent-grade-") as temp:
        folder = Path(temp)
        dest = folder / "checkout"
        add = run(["git", "worktree", "add", "--detach", str(dest),
                   row["baseline_sha"]], cwd=ROOT)
        if add.returncode:
            raise ValueError("grader-clean-checkout-failed")
        try:
            if patch_bytes.strip():
                paths = run(["git", "apply", "--numstat", str(patch_file)], cwd=dest)
                if paths.returncode or len(paths.stdout.splitlines()) != 1:
                    raise ValueError("invalid-patch-paths")
                fields = paths.stdout.strip().split("\t")
                if len(fields) != 3 or fields[2] != row["allowed_source"]:
                    raise ValueError("patch-outside-allowlist")
                applied = run(["git", "apply", "--check", str(patch_file)], cwd=dest)
                if applied.returncode:
                    raise ValueError("patch-does-not-apply")
                applied = run(["git", "apply", str(patch_file)], cwd=dest)
                if applied.returncode:
                    raise ValueError("patch-application-failed")
            modified = (dest / row["allowed_source"]).read_bytes()
            if sha256(modified).hexdigest() != record["source_after_sha256"]:
                raise ValueError("source-after-digest-mismatch")
            fixture_path = dest / row["hidden_test"]
            if fixture_path.exists():
                raise ValueError("withheld-test-already-in-baseline")
            fixture_path.parent.mkdir(parents=True, exist_ok=True)
            fixture_path.write_bytes(fixture)
            report = folder / "observations.json"
            env = dict(os.environ)
            for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "OPENAI_API_KEY",
                         "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"):
                env.pop(name, None)
            env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
            env["PYTHONPATH"] = os.pathsep.join(str(dest / sub) for sub in (
                "08_Tooling/agent-memory-context-manager/src",
                "08_Tooling/reusable-capability-registry/src",
            ))
            invocation = (
                "import runpy,sys; "
                "f=runpy.run_path(sys.argv[1])['_run_pytest']; "
                "sys.exit(f(sys.argv[2],__import__('pathlib').Path(sys.argv[3])))"
            )
            try:
                outcome = run([sys.executable, "-c", invocation,
                               str(Path(__file__).with_name("preflight.py")),
                               str(fixture_path), str(report)], cwd=dest,
                              env=env, timeout=240)
                cases = json.loads(report.read_text()) if report.is_file() else {}
                timed_out = False
            except subprocess.TimeoutExpired:
                cases = {}
                outcome = None
                timed_out = True
            expected_names = set(row["baseline_assertions"] + row["passing_controls"])
            correct = (not timed_out and outcome.returncode == 0
                       and set(cases) == expected_names
                       and all(x == "passed" for x in cases.values()))
            return {
                "task_id": task_id, "arm": arm, "run_model_calls": record["model_calls"],
                "patch_sha256": record["patch_sha256"],
                "independent_test_origin_sha": original_sha,
                "fixture_sha256": sha256(fixture).hexdigest(),
                "correct": bool(correct),
                "pytest_exit_code": outcome.returncode if outcome else None,
                "timed_out": timed_out,
                "cases": cases,
                "model_input_tokens": record["prompt_eval_count"],
                "model_output_tokens": record["eval_count"],
                "elapsed_ms": record["elapsed_ms"],
                "edits": record["edits"],
                "invalid_actions": record["invalid_actions"],
            }
        finally:
            clean = run(["git", "worktree", "remove", "--force", str(dest)], cwd=ROOT)
            if clean.returncode:
                raise ValueError("grader-checkout-cleanup-failed")


def main() -> int:
    archive = Path(sys.argv[1]).resolve()
    reportfile = Path(sys.argv[2]).resolve()
    manifest = load_manifest()
    report = json.loads((archive / "model-runs.json").read_text())
    if (report.get("schema") != "agent-os-ckr4-live-public-proxy/v1"
            or report.get("manifest_sha256") != sha256(
                (Path(__file__).with_name("tasks.json")).read_bytes()).hexdigest()
            or report.get("canonical_lesson_effectiveness_measured") is not False
            or report.get("model") != "qwen2.5-coder:3b"):
        raise ValueError("model-run-report-identity-invalid")
    rows = report["runs"]
    if type(rows) is not list or len(rows) != 4:
        raise ValueError("expected-four-model-runs")
    keys = [(r.get("task_id"), r.get("arm")) for r in rows]
    expected = {(t["id"], arm) for t in manifest["tasks"] for arm in ("control", "lesson")}
    if set(keys) != expected or len(set(keys)) != 4:
        raise ValueError("arm-pair-identity-mismatch")
    graded = []
    for task in manifest["tasks"]:
        exact_fixture = run(["git", "show", f"{manifest['task_origin_sha']}:{task['hidden_test']}"],
                            cwd=ROOT)
        if exact_fixture.returncode:
            raise ValueError("withheld-origin-test-unavailable")
        raw_fixture = exact_fixture.stdout.encode("utf-8")
        if not raw_fixture:
            raise ValueError("empty-withheld-fixture")
        for arm in ("control", "lesson"):
            rec = next(r for r in rows if (r["task_id"], r["arm"]) == (task["id"], arm))
            graded.append(grade_one(task, manifest["task_origin_sha"],
                                    archive, rec, raw_fixture))
    pairs = []
    for row in manifest["tasks"]:
        control = next(g for g in graded if g["task_id"] == row["id"] and g["arm"] == "control")
        lesson = next(g for g in graded if g["task_id"] == row["id"] and g["arm"] == "lesson")
        pairs.append({
            "task_id": row["id"],
            "control_correct": control["correct"], "lesson_correct": lesson["correct"],
            "difference_in_correct": int(lesson["correct"]) - int(control["correct"]),
            "difference_in_tokens": (lesson["model_input_tokens"] + lesson["model_output_tokens"]
                                      - control["model_input_tokens"] - control["model_output_tokens"]),
            "difference_in_elapsed_ms": lesson["elapsed_ms"] - control["elapsed_ms"],
        })
    result = {
        "schema": "agent-os-ckr4-live-public-proxy-grade/v1",
        "classification": "exploratory-historical-public-guidance-proxy-not-canonical-lessons",
        "model": report["model"], "model_digest": report["model_digest"],
        "historical_pairs": len(pairs),
        "control_successes": sum(x["control_correct"] for x in pairs),
        "lesson_proxy_successes": sum(x["lesson_correct"] for x in pairs),
        "success_difference": sum(x["difference_in_correct"] for x in pairs),
        "canonical_guidance_verified": False,
        "ckr2_selection_verified": False,
        "causal_generalization_supported": False,
        "pairs": pairs, "independent_frozen_test_results": graded,
    }
    reportfile.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({key: result[key] for key in (
        "historical_pairs", "control_successes", "lesson_proxy_successes",
        "success_difference", "classification"
    )}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
