"""Offline qualification of historical, developmental CKR4 coding tasks.

NO model call, NO private lesson access and NO billing. This validates that
withheld regressions are genuinely red on the frozen pre-fix source. A red test
is necessary but is not evidence of a useful lesson or a ready agent host.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
ROOT = Path(__file__).resolve().parents[2]
TASKS = Path(__file__).with_name("tasks.json")
FIELDS = frozenset({
    "id", "baseline_sha", "hidden_test", "allowed_source", "task",
    "baseline_assertions", "passing_controls",
})


def checked_relpath(raw: object) -> str:
    if type(raw) is not str or not raw or len(raw) > 240 or "\\" in raw:
        raise ValueError("invalid bounded relative path")
    p = Path(raw)
    if p.is_absolute() or p.as_posix() != raw or ".." in p.parts:
        raise ValueError("unsafe relative path")
    if not raw.startswith("08_Tooling/agent-memory-context-manager/"):
        raise ValueError("source outside qualifying package")
    return raw


def load_manifest(filename: Path = TASKS) -> dict:
    data = json.loads(filename.read_text(encoding="utf-8"))
    if type(data) is not dict or set(data) != {"schema_version", "source_repository", "task_origin_sha", "tasks"}:
        raise ValueError("unexpected manifest schema")
    if type(data["schema_version"]) is not int or data["schema_version"] != 2 or data["source_repository"] != "Blummer92/agent-os":
        raise ValueError("unexpected experiment identity")
    if type(data["task_origin_sha"]) is not str or not _SHA.fullmatch(data["task_origin_sha"]):
        raise ValueError("invalid hidden-test origin")
    rows = data["tasks"]
    if type(rows) is not list or not 1 <= len(rows) <= 3:
        raise ValueError("task budget invalid")
    ids = set()
    for row in rows:
        if type(row) is not dict or set(row) != FIELDS:
            raise ValueError("task fields differ")
        if type(row["id"]) is not str or not _ID.fullmatch(row["id"]) or row["id"] in ids:
            raise ValueError("duplicated or invalid task")
        ids.add(row["id"])
        if type(row["baseline_sha"]) is not str or not _SHA.fullmatch(row["baseline_sha"]):
            raise ValueError("invalid baseline")
        for key in ("hidden_test", "allowed_source"):
            checked_relpath(row[key])
        if not row["hidden_test"].endswith(".py") or not row["allowed_source"].endswith(".py"):
            raise ValueError("invalid file type")
        if type(row["task"]) is not str or not 60 <= len(row["task"]) <= 800:
            raise ValueError("invalid bounded task")
        names = []
        for key in ("baseline_assertions", "passing_controls"):
            cases = row[key]
            if type(cases) is not list or not 1 <= len(cases) <= 20 or any(
                type(case) is not str or re.fullmatch(r"test_[a-z0-9_]{1,150}", case) is None
                for case in cases
            ):
                raise ValueError("invalid frozen regression cases")
            names.extend(cases)
        if len(set(names)) != len(names):
            raise ValueError("duplicate frozen regression case")
    return data


def run_checked(args: list[str], *, cwd: Path, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def _run_pytest(fixture: str, report: Path) -> int:
    """Record the outcome and exception type of each frozen test in the child."""
    import pytest

    cases = {}

    class Observe:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            outcome = yield
            result = outcome.get_result()
            if result.when == "call":
                if result.passed:
                    cases[item.name] = "passed"
                elif result.failed and call.excinfo and call.excinfo.errisinstance(AssertionError):
                    cases[item.name] = "assertion-failed"
                else:
                    cases[item.name] = "invalid"
            elif not result.passed:
                cases[item.name] = "invalid"

    code = pytest.main(["-q", "-c", os.devnull, "--noconftest", "-p", "no:cacheprovider",
                        fixture], plugins=[Observe()])
    report.write_text(json.dumps(cases), encoding="utf-8")
    return int(code)


def _observe_fixture(row: dict, revision: str, fixture_bytes: bytes, root: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="ckr4-regression-") as temp:
        dest = Path(temp) / "repo"
        report = Path(temp) / "cases.json"
        add = run_checked(["git", "worktree", "add", "--detach", str(dest), revision],
                          cwd=root, timeout=120)
        if add.returncode:
            raise RuntimeError("isolated-regression-checkout-failed")
        try:
            head = run_checked(["git", "rev-parse", "HEAD"], cwd=dest)
            if head.returncode or head.stdout.strip() != revision:
                raise ValueError("regression-source-mismatch")
            if not (dest / row["allowed_source"]).is_file():
                raise ValueError("regression-target-missing")
            target = dest / row["hidden_test"]
            if revision == row["baseline_sha"] and target.exists():
                raise ValueError("withheld-test-present-in-baseline")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_bytes(fixture_bytes)
            elif target.read_bytes() != fixture_bytes:
                raise ValueError("checked-out-test-origin-mismatch")
            env = dict(os.environ)
            env.pop("PYTEST_ADDOPTS", None)
            env.pop("PYTEST_PLUGINS", None)
            env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
            env["PYTHONPATH"] = os.pathsep.join(str(dest / path) for path in (
                "08_Tooling/agent-memory-context-manager/src",
                "08_Tooling/reusable-capability-registry/src",
            ))
            try:
                out = run_checked([sys.executable, "-c",
                                   "import runpy, sys; "
                                   "observe = runpy.run_path(sys.argv[1])['_run_pytest']; "
                                   "sys.exit(observe(sys.argv[2], __import__('pathlib').Path(sys.argv[3])))",
                                   str(Path(__file__).resolve()), str(target), str(report)],
                                  cwd=dest, env=env, timeout=180)
            except subprocess.TimeoutExpired:
                return {"pytest_exit_code": None, "cases": {}, "timed_out": True}
            cases = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
            return {"pytest_exit_code": out.returncode, "cases": cases, "timed_out": False}
        finally:
            removed = run_checked(["git", "worktree", "remove", "--force", str(dest)], cwd=root, timeout=120)
            if removed.returncode:
                raise RuntimeError("isolated-checkout-cleanup-failed")


def matches_frozen_cases(row: dict, observation: dict, *, repaired: bool) -> bool:
    expected = dict.fromkeys(row["passing_controls"], "passed")
    expected.update(dict.fromkeys(row["baseline_assertions"], "passed" if repaired else "assertion-failed"))
    return (not observation["timed_out"] and observation["pytest_exit_code"] == (0 if repaired else 1)
            and observation["cases"] == expected)


def qualify_task(row: dict, origin: str, root: Path = ROOT) -> dict:
    fixture = row["hidden_test"]
    unchanged = run_checked(["git", "diff", "--quiet", origin, "HEAD", "--", fixture], cwd=root)
    if unchanged.returncode:
        raise ValueError("hidden-test-origin-mismatch")
    source = subprocess.run(["git", "show", f"{origin}:{fixture}"], cwd=root,
                            capture_output=True, timeout=60, check=False)
    if source.returncode or not source.stdout:
        raise ValueError("hidden-test-missing")
    baseline = _observe_fixture(row, row["baseline_sha"], source.stdout, root)
    repaired = _observe_fixture(row, origin, source.stdout, root)
    return {
        "task_id": row["id"],
        "baseline_sha": row["baseline_sha"],
        "hidden_test_origin_sha": origin,
        "fixture_sha256": hashlib.sha256(source.stdout).hexdigest(),
        "qualifies_red": matches_frozen_cases(row, baseline, repaired=False),
        "qualifies_reference_green": matches_frozen_cases(row, repaired, repaired=True),
        "baseline": baseline,
        "repaired_reference": repaired,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--expected-sha")
    args = ap.parse_args()
    head = run_checked(["git", "rev-parse", "HEAD"], cwd=ROOT)
    tested_sha = head.stdout.strip()
    if head.returncode or not _SHA.fullmatch(tested_sha):
        ap.error("cannot verify checkout SHA")
    if args.expected_sha is not None and args.expected_sha != tested_sha:
        ap.error("checkout SHA differs from expected SHA")
    plan = load_manifest()
    observations = [qualify_task(r, plan["task_origin_sha"]) for r in plan["tasks"]]
    report = {"schema_version": 2, "phase": "preflight-only", "tested_sha": tested_sha,
              "task_manifest_sha256": hashlib.sha256(TASKS.read_bytes()).hexdigest(), "model_calls": 0,
              "provider_receipts": 0, "lesson_delivery_verified": False,
              "matched_pairs": 0, "tasks": observations}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    qualified = sum(row["qualifies_red"] and row["qualifies_reference_green"] for row in observations)
    print(json.dumps({"qualified": qualified,
                      "total": len(observations), "status": "offline-only"}, sort_keys=True))
    return 0 if qualified == len(observations) else 1


if __name__ == "__main__":
    raise SystemExit(main())
