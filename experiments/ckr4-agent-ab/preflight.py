"""Offline qualification of historical, developmental CKR4 coding tasks.

NO model call, NO private lesson access and NO billing. This validates that
withheld regressions are genuinely red on the frozen pre-fix source. A red test
is necessary but is not evidence of a useful lesson or a ready agent host.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
ROOT = Path(__file__).resolve().parents[2]
TASKS = Path(__file__).with_name("tasks.json")
FIELDS = frozenset({"id", "baseline_sha", "hidden_test", "allowed_source", "task"})


def checked_relpath(raw: object) -> str:
    if type(raw) is not str or not raw or len(raw) > 240 or "\\" in raw:
        raise ValueError("invalid bounded relative path")
    p = Path(raw)
    if p.is_absolute() or any(x in ("..", ".") for x in p.parts):
        raise ValueError("unsafe relative path")
    if not raw.startswith("08_Tooling/agent-memory-context-manager/"):
        raise ValueError("source outside qualifying package")
    return raw


def load_manifest(filename: Path = TASKS) -> dict:
    data = json.loads(filename.read_text(encoding="utf-8"))
    if type(data) is not dict or set(data) != {"schema_version", "source_repository", "task_origin_sha", "tasks"}:
        raise ValueError("unexpected manifest schema")
    if data["schema_version"] != 1 or data["source_repository"] != "Blummer92/agent-os":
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
    return data


def run_checked(args: list[str], *, cwd: Path, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def qualify_task(row: dict, origin: str, root: Path = ROOT) -> dict:
    # Provenance guard: a later PR cannot edit withheld test fixtures unnoticed.
    p = row["hidden_test"]
    unchanged = run_checked(["git", "diff", "--quiet", origin, "HEAD", "--", p], cwd=root)
    if unchanged.returncode != 0:
        raise ValueError("hidden-test-origin-mismatch")
    if not (root / p).is_file():
        raise ValueError("hidden-test-missing")
    if run_checked(["git", "cat-file", "-e", row["baseline_sha"] + "^{commit}"], cwd=root).returncode:
        raise ValueError("baseline-unavailable")
    with tempfile.TemporaryDirectory(prefix="ckr4-red-") as d:
        dest = Path(d) / "repo"
        add = run_checked(["git", "worktree", "add", "--detach", str(dest), row["baseline_sha"]], cwd=root, timeout=120)
        if add.returncode:
            raise RuntimeError("isolated-baseline-checkout-failed")
        try:
            if not (dest / row["allowed_source"]).is_file():
                raise ValueError("baseline-target-missing")
            target = dest / p
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / p, target)
            env = dict(os.environ)
            extra = [
                str(dest / "08_Tooling/agent-memory-context-manager/src"),
                str(dest / "08_Tooling/reusable-capability-registry/src"),
            ]
            env["PYTHONPATH"] = os.pathsep.join(extra)
            out = run_checked([sys.executable, "-m", "pytest", "-q", p], cwd=dest, env=env, timeout=180)
            # Exit 1 + positive *assertion failures* required. Collection errors,
            # missing dependencies and import crashes never qualify a red task.
            txt = out.stdout + "\n" + out.stderr
            valid_red = (
                out.returncode == 1
                and re.search(r"\b[1-9]\d* failed\b", txt) is not None
                and "ERROR collecting" not in txt
                and "ImportError" not in txt
                and "ModuleNotFoundError" not in txt
            )
            return {"task_id": row["id"], "baseline_sha": row["baseline_sha"],
                    "hidden_test_origin_sha": origin, "qualifies_red": valid_red,
                    "pytest_exit_code": out.returncode,
                    "explanation": "assertion-failing-before-fix" if valid_red else "baseline-not-qualified"}
        finally:
            removed = run_checked(["git", "worktree", "remove", "--force", str(dest)], cwd=root, timeout=120)
            if removed.returncode:
                raise RuntimeError("isolated-checkout-cleanup-failed")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", required=True)
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    plan = load_manifest()
    observations = [qualify_task(r, plan["task_origin_sha"]) for r in plan["tasks"]]
    report = {"schema_version": 1, "phase": "preflight-only", "model_calls": 0,
              "provider_receipts": 0, "lesson_delivery_verified": False,
              "matched_pairs": 0, "tasks": observations}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"qualified": sum(r["qualifies_red"] for r in observations),
                      "total": len(observations), "status": "offline-only"}, sort_keys=True))
    return 0 if all(r["qualifies_red"] for r in observations) else 1


if __name__ == "__main__":
    raise SystemExit(main())
