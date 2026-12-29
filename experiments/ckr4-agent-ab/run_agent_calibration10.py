"""Bounded iterative coding agent for CKR4's 10-task, three-arm calibration.

Real local Qwen 3.5 9B inference, source inspection, exact edits, visible
test execution and feedback. Model cannot execute arbitrary commands or read
the withheld target regression. The separate grader owns final outcomes.
No private Notion lesson data, authenticated CKR2 selection, CKR6 delivery,
network-capable tools, external credentials, or paid model API calls.
"""
from __future__ import annotations

import argparse
import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen

from qualify100 import ROOT

MODEL = "qwen3.5:9b"
MAX_STEPS = 8
MAX_EDITS = 3
MAX_TEST_RUNS = 3
MAX_ARM_SECONDS = 1800
ARM_ORDERS = (
    ("control", "irrelevant", "relevant"),
    ("irrelevant", "relevant", "control"),
    ("relevant", "control", "irrelevant"),
)
PUBLIC_GUIDANCE = {
    "LL-37": (
        "Public LL-37 supporting case: When retrieved or enriched coding "
        "knowledge is used, preserve source provenance, authority class, "
        "freshness, access constraints, and revision history. Guidance does "
        "not create execution or publication authority."
    ),
    "LL-38": (
        "Public LL-38 supporting case: Stale or conflicting secondary "
        "guidance must fail closed rather than being silently reconciled. "
        "Check compatibility against the current authoritative source; "
        "compatible distinct evidence may be consolidated."
    ),
}
IRRELEVANT_PLACEBO = (
    "Unrelated classroom-layout reminder: when assembling printed student "
    "worksheets, check page margins, header alignment, photocopy contrast, "
    "and the placement of classroom material labels before printing."
)


def sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def run_command(*argv: str, cwd: Path = ROOT, timeout: int = 70,
                env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, env=env,
                          capture_output=True, text=True, check=False, timeout=timeout)


def assert_clean_environment() -> None:
    for secret in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN",
                   "GH_TOKEN", "NOTION_TOKEN", "HF_TOKEN"):
        if os.environ.get(secret):
            raise ValueError("provider-or-host-credential-present:" + secret)


def assert_model() -> str:
    found = run_command("ollama", "list")
    if found.returncode:
        raise RuntimeError("ollama-unavailable")
    for line in found.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == MODEL:
            return parts[1]  # model digest prefix from locally pinned download
    raise RuntimeError("exact-model-tag-not-present")


def model_action(messages: list[dict], seed: int) -> tuple[dict, dict]:
    request = {
        "model": MODEL, "messages": messages, "stream": False,
        "think": False,  # Top-level per Ollama API: preserve output budget.
        "format": "json", "keep_alive": "10m",
        "options": {
            "num_ctx": 8192, "num_predict": 1100,
            "temperature": 0, "seed": seed, "num_thread": 4,
        },
    }
    http = Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(request).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urlopen(http, timeout=420) as response:
        payload = json.loads(response.read(2 * 1024 * 1024))
    message = payload.get("message")
    if type(message) is not dict or not isinstance(message.get("content"), str):
        raise ValueError("model-response-invalid")
    action = json.loads(message["content"])
    if type(action) is not dict:
        raise ValueError("model-action-not-object")
    return action, payload


def visible_test_source(worktree: Path, task: dict) -> str:
    path = worktree / task["test_file"]
    text = path.read_text(encoding="utf-8")
    hidden_name = task["test_case"].split("::")[-1].split("[", 1)[0]
    tree = ast.parse(text)
    lines = text.splitlines()
    found = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == hidden_name:
            first = min([node.lineno] + [d.lineno for d in node.decorator_list])
            for i in range(first - 1, node.end_lineno):
                lines[i] = "# withheld independent grading case"
            found = True
    if not found:
        raise ValueError("hidden-test-isolation-not-proven")
    return "\n".join(lines)


def tool_result(action: dict, *, task: dict, checkout: Path,
                state: dict) -> tuple[str, bool]:
    command = action.get("action")
    source = checkout / task["source_file"]
    if command == "inspect":
        if set(action) - {"action", "file", "line"}:
            return "INVALID: only action,file,line allowed", False
        which = action.get("file", "source")
        if which not in ("source", "visible_tests"):
            return "INVALID: only source or sanitized visible_tests", False
        text = (source.read_text(encoding="utf-8") if which == "source"
                else visible_test_source(checkout, task))
        lines = text.splitlines()
        line = action.get("line", 1)
        if type(line) is not int or not 1 <= line <= len(lines):
            return "INVALID: line outside source", False
        segment = lines[line - 1:line + 94]
        return "\n".join(f"{line + i}: {s}" for i, s in enumerate(segment))[:9000], False

    if command == "edit":
        if set(action) != {"action", "old", "new"}:
            return "INVALID: edit requires action,old,new", False
        old, new = action["old"], action["new"]
        if (type(old) is not str or type(new) is not str or
                not old or old == new or
                len(old.encode("utf-8")) > 2000 or
                len(new.encode("utf-8")) > 2000 or
                state["edits"] >= MAX_EDITS):
            return "INVALID: unsafe/oversize edit or edit budget exceeded", False
        current = source.read_text(encoding="utf-8")
        if current.count(old) != 1:
            return "INVALID: old text must occur exactly once; reinspect", False
        candidate = current.replace(old, new, 1)
        if len(candidate.encode("utf-8")) > 32000:
            return "INVALID: source too large", False
        source.write_text(candidate, encoding="utf-8")
        state["edits"] += 1
        return "Applied one exact replacement; run visible tests or inspect.", False

    if command == "test":
        if set(action) - {"action"}:
            return "INVALID: test accepts only action", False
        if state["tests"] >= MAX_TEST_RUNS:
            return "TEST_LIMIT: no more visible test calls", False
        state["tests"] += 1
        hidden = task["test_case"].split("::")[-1].split("[", 1)[0]
        if not re.fullmatch(r"test_[a-zA-Z0-9_]+", hidden):
            raise ValueError("hidden-test-name-malformed")
        environment = dict(os.environ)
        environment.pop("PYTEST_ADDOPTS", None)
        environment.pop("PYTEST_PLUGINS", None)
        environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["PYTHONPATH"] = os.pathsep.join(str(checkout / p) for p in (
            "", "src",
            "08_Tooling/reusable-capability-registry/src",
            "08_Tooling/agent-memory-context-manager/src",
            "08_Tooling/agent-os-execution-service/src",
            "08_Tooling/workflow-scheduler/src",
        ))
        # Never run the independent target failure on a model worker.
        try:
            res = run_command(
                sys.executable, "-m", "pytest", task["test_file"],
                "-q", "--tb=short", "-x", "--disable-warnings",
                "-k", "not " + hidden,
                cwd=checkout, timeout=70, env=environment,
            )
            return ("Visible controls exit=" + str(res.returncode) + "\n"
                    + (res.stdout + "\n" + res.stderr)[-2400:]), False
        except subprocess.TimeoutExpired:
            return "Visible controls timed out after 70 seconds.", False

    if command == "finish":
        if set(action) - {"action"}:
            return "INVALID: finish accepts only action", False
        return "Finished.", True
    return "INVALID: choose inspect, edit, test or finish", False


def execute(task: dict, arm: str, index: int, root: Path,
            output: Path, model_id: str) -> dict:
    identifier = task["task_id"] + "-" + arm
    checkout = output / ("checkout-" + identifier)
    add = run_command("git", "worktree", "add", "--detach", str(checkout),
                      cwd=root, timeout=120)
    if add.returncode:
        raise RuntimeError("cannot-create-fresh-arm-worktree:" + add.stderr[-300:])
    started = time.monotonic()
    state = {"edits": 0, "tests": 0}
    count, input_tokens, output_tokens, invalid = 0, 0, 0, 0
    errors: list[str] = []
    steps: list[dict] = []
    guidance_id = task.get("public_hint_id") if arm == "relevant" else None
    hint = (PUBLIC_GUIDANCE[guidance_id] if guidance_id is not None
            else IRRELEVANT_PLACEBO if arm == "irrelevant"
            else "(no auxiliary guidance)")
    try:
        source = checkout / task["source_file"]
        original = source.read_text(encoding="utf-8")
        if sha(original.encode()) != task["source_sha256"]:
            raise ValueError("baseline-source-identity-mismatch")
        mutation = task["mutation"]
        i, token = mutation["byte_offset"], mutation["original"]
        if original[i:i + len(token)] != token:
            raise ValueError("mutated-location-does-not-match-source")
        mutant = original[:i] + mutation["replacement"] + original[i + len(token):]
        if sha(mutant.encode()) != task["mutated_sha256"]:
            raise ValueError("mutant-digest-mismatch")
        # Validate that hidden grader test can be redacted before any model call.
        visible_test_source(checkout, task)
        source.write_text(mutant, encoding="utf-8")
        system = (
            "You are an autonomous Python bug-repair agent working in a disposable "
            "offline repository checkout. You may inspect source, inspect a sanitized "
            "visible test file, run existing visible tests, and make bounded source "
            "edits. Hidden independent grading assertions are not available. "
            "Your outputs MUST be a single JSON object describing exactly one tool "
            "call: {\"action\":\"inspect\",\"file\":\"source\",\"line\":1}, "
            "{\"action\":\"inspect\",\"file\":\"visible_tests\",\"line\":1}, "
            "{\"action\":\"test\"}, {\"action\":\"edit\",\"old\":\"exact old text\","
            "\"new\":\"replacement text\"}, or {\"action\":\"finish\"}. "
            "Never ask to execute arbitrary shell commands, access the network, "
            "write tests, inspect hidden tests or edit additional files. "
            "Prefer inspecting the buggy function, applying a minimal edit and "
            "running visible tests. If uncertain, state nothing except an action."
        )
        intro = (
            f"Task: {task['task_prompt']}\n"
            f"Allowed source: {task['source_file']}\n"
            f"Visible test file (target regression masked): {task['test_file']}\n"
            f"Guidance (non-authorizing): {hint}\n"
            "Important: A hidden independent regression failed on the original "
            "mutant. Existing visible controls may pass even if it remains broken. "
            "Repair the behavior without seeing the withheld test source. "
            "Start by inspecting code around the suspected implementation.\n"
            f"Candidate function: {task['mutation']['function']}\n"
        )
        core = [
            {"role": "system", "content": system},
            {"role": "user", "content": intro},
        ]
        dialogue: list[dict] = []
        for iteration in range(MAX_STEPS):
            if time.monotonic() - started >= MAX_ARM_SECONDS:
                errors.append("arm-wall-clock-budget-exceeded")
                break
            count += 1
            try:
                response, stats = model_action(core + dialogue[-8:],
                                               seed=20261229)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append("model-or-protocol:" + type(exc).__name__)
                break
            input_tokens += int(stats.get("prompt_eval_count") or 0)
            output_tokens += int(stats.get("eval_count") or 0)
            result, stop = tool_result(response, task=task, checkout=checkout,
                                       state=state)
            if result.startswith("INVALID"):
                invalid += 1
            steps.append({
                "action": response.get("action"), "accepted": not result.startswith("INVALID"),
                "tool_status": result.splitlines()[0][:160],
            })
            # Do not publish full model prompts, retrieved snippets or private texts.
            dialogue.extend([
                {"role": "assistant", "content": json.dumps(response)[:3300]},
                {"role": "user", "content": "Tool result:\n" + result[-2800:]},
            ])
            if stop:
                break
        final = source.read_bytes()
        filename = identifier + ".py"
        (output / filename).write_bytes(final)
        rec = {
            "task_id": task["task_id"], "arm": arm,
            "source_file": task["source_file"],
            "candidate_file": filename,
            "source_after_sha256": sha(final),
            "mutant_sha256": task["mutated_sha256"],
            "model": MODEL, "model_id": model_id,
            "model_calls": count,
            "edits": state["edits"], "visible_tests_run": state["tests"],
            "invalid_actions": invalid,
            "model_input_tokens": input_tokens,
            "model_output_tokens": output_tokens,
            "elapsed_ms": round(1000 * (time.monotonic() - started)),
            "public_guidance_id": guidance_id,
            "condition": arm,
            "ckr2_selection_verified": False,
            "ckr6_private_delivery_verified": False,
            "errors": errors, "steps": steps,
        }
        return rec
    finally:
        removed = run_command("git", "worktree", "remove", "--force",
                              str(checkout), cwd=root, timeout=120)
        if removed.returncode:
            raise RuntimeError("worktree-cleanup-failed")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--task-index", type=int, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    assert_clean_environment()
    if not 0 <= args.task_index < 10:
        raise ValueError("invalid-calibration-task-index")
    manifest = json.loads(args.manifest.read_text())
    head = run_command("git", "rev-parse", "HEAD").stdout.strip()
    if (manifest.get("schema") != "agent-os-ckr4-agent-calibration10/v1"
            or manifest.get("status") != "calibration-only"
            or manifest.get("source_sha") != head
            or len(manifest.get("tasks", [])) != 10):
        raise ValueError("unqualified-manifest-or-source")
    model_id = assert_model()
    args.output.mkdir(parents=True, exist_ok=True)
    recs = []
    for arm in ARM_ORDERS[args.task_index % 3]:
        report = execute(manifest["tasks"][args.task_index], arm,
                         args.task_index, ROOT, args.output, model_id)
        recs.append(report)
        print(json.dumps({
            "task": report["task_id"], "arm": arm,
            "calls": report["model_calls"], "edits": report["edits"],
            "visible_tests_run": report["visible_tests_run"],
            "output_tokens": report["model_output_tokens"],
        }), flush=True)
    (args.output / "runs.json").write_text(
        json.dumps({
            "schema": "agent-os-ckr4-agent-calibration10-runs/v1",
            "source_sha": head,
            "task_index": args.task_index,
            "model": MODEL, "model_id": model_id,
            "public_guidance_proxy_only": True,
            "three_arms": recs,
        }, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
