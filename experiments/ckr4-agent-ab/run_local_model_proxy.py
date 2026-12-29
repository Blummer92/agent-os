"""Credential-free, actual local-model coding attempts for CKR4 historical tasks.

This is an exploratory PUBLIC-guidance proxy, not verified CKR2/CKR6 delivery.
The model gets task + baseline source, never hidden tests. It can edit only one
allowlisted source file using exact search/replace. Outputs contain no prompts.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request, urlopen

from preflight import ROOT, load_manifest

MODEL = "qwen2.5-coder:3b"
BASELINE_PREFIX = "ckr4-live-proxy-"
MAX_MODEL_CALLS_PER_ARM = 3
MAX_EDIT_BYTES = 4500

# Public existing source only: scripts/agent_os_notion_lessons_write/catalog.py,
# revisions v57-ll-037 and v57-ll-038 (2026-12-09). This is NOT the private
# canonical Notion guidance, and does NOT validate CKR2 autonomous selection.
PUBLIC_GUIDANCE = {
    "ll37-source-revision": (
        "LL-37 public supporting case: Apply when retrieved or enriched coding "
        "knowledge must preserve source provenance, authority class, freshness, "
        "access constraints, and revision history."
    ),
    "ll38-conflicting-evidence": (
        "LL-38 public supporting case: Apply when retrieved secondary guidance "
        "is stale or conflicts with another record during retrieval or lesson "
        "maintenance. Do not apply when bounded evidence proves compatibility."
    ),
}


def command(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False,
                          timeout=90)


def model_digest() -> str:
    show = command("ollama", "list")
    if show.returncode:
        raise RuntimeError("ollama-model-not-loaded")
    for line in show.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == MODEL:
            return fields[1]
    raise RuntimeError("pinned-model-tag-not-present")


def ask(model: str, prompt: str, seed: int) -> dict:
    payload = {
        "model": model, "stream": False, "format": "json",
        "messages": [
            {"role": "system", "content": (
                "You are a code repair agent. Return only valid JSON with exactly "
                "the keys old and new (both strings). old must be an exact "
                "contiguous substring of the provided source and new is the safe "
                "replacement. Make the smallest edit. No extra fields. If no "
                "edit is needed, return both strings empty. Do not output code "
                "fences, file paths, shell commands or prose."
            )},
            {"role": "user", "content": prompt},
        ],
        "options": {"num_ctx": 8192, "num_predict": 1200,
                    "temperature": 0, "seed": seed},
        "keep_alive": "10m",
    }
    request = Request("http://127.0.0.1:11434/api/chat",
                      data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=240) as response:
        return json.loads(response.read(2 * 1024 * 1024))


def run_arm(task: dict, arm: str, root: Path, output: Path,
            model_identity: str) -> dict:
    task_id = task["id"]
    identity = f"{task_id}-{arm}"
    checkout = output / ("workspace-" + identity)
    source_file = task["allowed_source"]
    start = time.monotonic()
    result = {
        "task_id": task_id, "arm": arm,
        "baseline_sha": task["baseline_sha"],
        "model_tag": MODEL, "model_digest": model_identity,
        "prompt_eval_count": 0, "eval_count": 0,
        "model_calls": 0, "edits": 0, "invalid_actions": 0,
        "errors": [], "guidance_source": (
            "public-catalog-supporting-cases-proxy" if arm == "lesson"
            else "none"
        ), "canonical_guidance_verified": False,
        "ckr2_selection_verified": False,
    }
    added = command("git", "worktree", "add", "--detach", str(checkout),
                    task["baseline_sha"], cwd=root)
    if added.returncode:
        raise RuntimeError("cannot-create-clean-baseline")
    try:
        path = checkout / source_file
        original = path.read_text(encoding="utf-8")
        result["source_before_sha256"] = sha256(original.encode()).hexdigest()
        public_hint = PUBLIC_GUIDANCE[task_id] if arm == "lesson" else ""
        for attempt in range(MAX_MODEL_CALLS_PER_ARM):
            current = path.read_text(encoding="utf-8")
            prompt = (
                f"Task: {task['task']}\n"
                f"Permitted file: {source_file}\n"
                f"Additional guidance: {public_hint if public_hint else '(none)'}\n"
                "Hidden regression tests are NOT available during repair. "
                "Implement behavior, not test-name checks. Do not change any "
                "file except the permitted Python source. "
                "Return a JSON exact-substring replacement, <=4500 UTF-8 bytes. "
                f"Prior valid edits in this session: {result['edits']}.\n"
                "CURRENT COMPLETE SOURCE:\n" + current
            )
            result["model_calls"] += 1
            try:
                response = ask(MODEL, prompt, seed=20261229)
                result["prompt_eval_count"] += int(response.get("prompt_eval_count") or 0)
                result["eval_count"] += int(response.get("eval_count") or 0)
                raw = response.get("message", {}).get("content", "")
                action = json.loads(raw)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                result["errors"].append("model-or-json-failure:" + type(exc).__name__)
                break
            if (type(action) is not dict or set(action) != {"old", "new"}
                    or any(type(action[k]) is not str for k in ("old", "new"))):
                result["invalid_actions"] += 1
                continue
            old, new = action["old"], action["new"]
            if not old and not new:
                break
            if (not old or old == new or current.count(old) != 1
                    or len(old.encode()) > MAX_EDIT_BYTES
                    or len(new.encode()) > MAX_EDIT_BYTES):
                result["invalid_actions"] += 1
                continue
            path.write_text(current.replace(old, new, 1), encoding="utf-8")
            result["edits"] += 1

        after = path.read_text(encoding="utf-8")
        result["source_after_sha256"] = sha256(after.encode()).hexdigest()
        patch = command("git", "diff", "--", source_file, cwd=checkout)
        if patch.returncode:
            raise RuntimeError("git-diff-failed")
        patch_file = output / (identity + ".patch")
        patch_file.write_text(patch.stdout, encoding="utf-8")
        result["patch_sha256"] = sha256(patch.stdout.encode()).hexdigest()
        result["changed"] = bool(patch.stdout.strip())
        result["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        return result
    finally:
        command("git", "worktree", "remove", "--force", str(checkout), cwd=root)


def main() -> int:
    if os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("provider-credentials-must-not-enter-untrusted-runner")
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest()
    if [t["id"] for t in manifest["tasks"]] != list(PUBLIC_GUIDANCE):
        raise SystemExit("unexpected-frozen-task-identities")
    digest = model_digest()
    runs = []
    for i, task in enumerate(manifest["tasks"]):
        # Counterbalance first-arm order across two frozen tasks.
        for arm in (("control", "lesson") if i == 0 else ("lesson", "control")):
            result = run_arm(task, arm, ROOT, output, digest)
            runs.append(result)
            print(json.dumps({k: result[k] for k in (
                "task_id", "arm", "changed", "model_calls", "edits",
                "invalid_actions", "elapsed_ms"
            )}), flush=True)
    report = {
        "schema": "agent-os-ckr4-live-public-proxy/v1",
        "classification": "real-local-coding-model-unverified-public-guidance-proxy",
        "preflight_sha": command("git", "rev-parse", "HEAD").stdout.strip(),
        "manifest_sha256": sha256(
            (Path(__file__).with_name("tasks.json")).read_bytes()).hexdigest(),
        "model": MODEL, "model_digest": digest,
        "canonical_lesson_effectiveness_measured": False,
        "runs": runs,
    }
    (output / "model-runs.json").write_text(
        json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
