"""Qwen 3.5 coding-agent calibration v2: native tools, visible feedback, abstention.

Development replay of ten prequalified synthetic faults, not held-out CKR6
effectiveness. The model has no general shell, external-write credential,
arbitrary-file tool, hidden target-test source, or Notion lesson content.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.request import Request, urlopen

from run_agent_calibration10 import (
    ARM_ORDERS, IRRELEVANT_PLACEBO, MODEL, PUBLIC_GUIDANCE, ROOT,
    assert_clean_environment, assert_model, run_command, sha,
    tool_result, visible_test_source,
)

MAX_STEPS = 9
MAX_ARM_SECONDS = 1500
MAX_PROTOCOL_ERRORS = 3
MODEL_SEED = 20261229
TOOL_DEFS = (
    ("inspect_source", "Read a bounded numbered excerpt of the single authorized production source file.", {
        "line": {"type": "integer", "description": "First source line to inspect; 1-based."}}),
    ("inspect_visible_tests", "Read bounded snippets of sanitized original tests; hidden target test is redacted.", {
        "line": {"type": "integer", "description": "First visible-test line, 1-based."}}),
    ("apply_edit", "Apply one exact search/replace to only the permitted Python production source.", {
        "old": {"type": "string", "description": "Exact unique substring of the source to replace."},
        "new": {"type": "string", "description": "Replacement Python source."}}),
    ("run_visible_tests", "Run existing pytest controls excluding the withheld target regression.", {}),
    ("finish", "Stop editing; final patch will be independently graded.", {}),
)
NATIVE_TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object", "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }}
    for name, description, properties in TOOL_DEFS
]
KNOWN_NAMES = {entry[0] for entry in TOOL_DEFS}


def inference(messages: list[dict], *, seed: int = MODEL_SEED) -> tuple[dict, dict]:
    """Ollama native tools. NEVER set format='json' alongside tool calling."""
    request = {
        "model": MODEL, "messages": messages, "tools": NATIVE_TOOLS,
        "think": False, "stream": False, "keep_alive": "10m",
        "options": {"num_ctx": 8192, "num_predict": 1100, "temperature": 0,
                    "num_thread": 4, "seed": seed},
    }
    http = Request("http://127.0.0.1:11434/api/chat",
                   data=json.dumps(request).encode("utf-8"),
                   headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(http, timeout=420) as response:
        payload = json.loads(response.read(2 * 1024 * 1024))
    message = payload.get("message")
    if type(message) is not dict:
        raise ValueError("non-object-model-message")
    return message, payload


def canonical_action(message: dict, task: dict) -> tuple[dict | None, str, str]:
    """Normalize native structured tools or strictly bounded JSON fallback.

    Never grant path selection for a tool. Unsupported actions/paths are
    invalid; invalid JSON or multiple native calls never execute.
    """
    calls = message.get("tool_calls")
    mode = "native"
    if isinstance(calls, list) and calls:
        if len(calls) != 1:
            return None, mode, "multiple-tool-calls"
        fn = calls[0].get("function") if isinstance(calls[0], dict) else None
        if type(fn) is not dict:
            return None, mode, "malformed-native-function"
        name, args = fn.get("name"), fn.get("arguments")
        if type(args) is str:
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                return None, mode, "malformed-native-arguments"
    else:
        mode = "json-fallback"
        try:
            raw = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            return None, mode, "missing-tool-and-json-action"
        if type(raw) is not dict:
            return None, mode, "json-not-object"
        if "action" in raw:
            action = raw["action"]
            if action == "inspect":
                if set(raw) - {"action", "file", "line"}:
                    return None, mode, "unknown-json-keys"
                file_name = raw.get("file", "source")
                if file_name in ("source", task["source_file"]):
                    name = "inspect_source"
                elif file_name in ("visible_tests", task["test_file"]):
                    name = "inspect_visible_tests"
                else:
                    return None, mode, "unapproved-file-inspection"
                args = {"line": raw.get("line", 1)}
            elif action == "edit":
                if set(raw) != {"action", "old", "new"}:
                    return None, mode, "unknown-json-edit-fields"
                name, args = "apply_edit", {"old": raw["old"], "new": raw["new"]}
            elif action in ("test", "finish") and set(raw) == {"action"}:
                name = "run_visible_tests" if action == "test" else "finish"
                args = {}
            else:
                return None, mode, "unapproved-json-action"
        elif set(raw) == {"name", "arguments"}:
            name, args = raw["name"], raw["arguments"]
        else:
            return None, mode, "unknown-json-tool-shape"
    if type(name) is not str or name not in KNOWN_NAMES or type(args) is not dict:
        return None, mode, "unknown-tool-or-nonobject-arguments"
    expected = next(row for row in TOOL_DEFS if row[0] == name)[2]
    if set(args) != set(expected):
        return None, mode, "tool-argument-schema-mismatch"
    for k, prop in expected.items():
        if prop["type"] == "integer" and type(args[k]) is not int:
            return None, mode, "tool-integer-type-mismatch"
        if prop["type"] == "string" and type(args[k]) is not str:
            return None, mode, "tool-string-type-mismatch"
    return {"name": name, "arguments": args}, mode, "ok"


def execute_tool(call: dict, *, task: dict, checkout: Path,
                 state: dict) -> tuple[str, bool]:
    name = call["name"]
    args = call["arguments"]
    if name == "inspect_source":
        internal = {"action": "inspect", "file": "source", "line": args["line"]}
    elif name == "inspect_visible_tests":
        internal = {"action": "inspect", "file": "visible_tests", "line": args["line"]}
    elif name == "apply_edit":
        internal = {"action": "edit", "old": args["old"], "new": args["new"]}
    elif name == "run_visible_tests":
        internal = {"action": "test"}
    elif name == "finish":
        internal = {"action": "finish"}
    else:
        return "INVALID: unknown tool", False
    return tool_result(internal, task=task, checkout=checkout, state=state)


def source_preview(source: str, central_line: int) -> str:
    """Small developer-calibration-only hint; never use in blind eval."""
    lines = source.splitlines()
    start = max(0, central_line - 13)
    end = min(len(lines), central_line + 11)
    return "\n".join(f"{i+1}: {lines[i]}" for i in range(start, end))[:3600]


def execute(task: dict, arm: str, root: Path, outdir: Path,
            model_id: str) -> dict:
    identity = task["task_id"] + "-" + arm
    checkout = outdir / ("checkout-" + identity)
    add = run_command("git", "worktree", "add", "--detach", str(checkout),
                      cwd=root, timeout=120)
    if add.returncode:
        raise RuntimeError("fresh-worktree-failed:" + add.stderr[-250:])
    start = time.monotonic()
    state = {"edits": 0, "tests": 0}
    stats = {"calls": 0, "input": 0, "output": 0, "invalid": 0,
             "native": 0, "fallback": 0}
    steps: list[dict] = []
    errors: list[str] = []
    hint_id = task["public_hint_id"] if arm == "relevant" else None
    hint = (PUBLIC_GUIDANCE[hint_id] if hint_id
            else IRRELEVANT_PLACEBO if arm == "irrelevant"
            else "(no applicable auxiliary guidance)")
    try:
        source = checkout / task["source_file"]
        baseline = source.read_text(encoding="utf-8")
        if sha(baseline.encode()) != task["source_sha256"]:
            raise ValueError("source-sha-mismatch")
        m = task["mutation"]
        position, old = m["byte_offset"], m["original"]
        if baseline[position:position+len(old)] != old:
            raise ValueError("mutant-location-mismatch")
        mutant = baseline[:position] + m["replacement"] + baseline[position+len(old):]
        if sha(mutant.encode()) != task["mutated_sha256"]:
            raise ValueError("mutant-sha-mismatch")
        visible_test_source(checkout, task)  # Validate hiding before loading the model.
        source.write_text(mutant, encoding="utf-8")
        prompt = (
            "You are a Python coding agent repairing ONE regression in a disposable "
            "offline repository. You can call tools directly; do not write a JSON "
            "command as text if a native function tool is available. Allowed tools: "
            "inspect_source, inspect_visible_tests, apply_edit, run_visible_tests, "
            "finish. To inspect, pass a line number; NEVER pass a file path. You "
            "cannot change or see withheld test expectations, run arbitrary shell "
            "commands or access outside files. Try a minimal source edit, run visible "
            "controls, refine if necessary, and finish. You have a 9-step budget. "
            "Avoid repeatedly inspecting the same lines instead of attempting a repair."
        )
        task_prompt = (
            f"{task['task_prompt']}\n"
            f"Buggy production module: {task['source_file']}\n"
            f"Target regression name (body withheld): {task['test_case']}\n"
            f"Function: {m['function']}\n"
            f"Non-authorizing public supporting-case hint: {hint}\n"
            "Developer calibration preview of the suspected function region "
            "(the correct mutation token is NOT supplied):\n"
            + source_preview(mutant, m["line"]) +
            "\nPlease call apply_edit for a plausible minimal fix, then "
            "run_visible_tests. There is no automatic repair; you must issue the "
            "actual edit tool call to change the Python file."
        )
        core = [{"role": "system", "content": prompt},
                {"role": "user", "content": task_prompt}]
        dialogue: list[dict] = []
        for index in range(MAX_STEPS):
            if time.monotonic() - start >= MAX_ARM_SECONDS:
                errors.append("arm-time-budget-exceeded")
                break
            stats["calls"] += 1
            try:
                message, usage = inference(core + dialogue[-8:])
            except (OSError, ValueError, TypeError) as exc:
                errors.append("model-transport:" + type(exc).__name__)
                break
            stats["input"] += int(usage.get("prompt_eval_count") or 0)
            stats["output"] += int(usage.get("eval_count") or 0)
            action, mode, reason = canonical_action(message, task)
            if mode == "native":
                stats["native"] += 1
            else:
                stats["fallback"] += 1
            if action is None:
                stats["invalid"] += 1
                result, done = ("INVALID: " + reason), False
            else:
                result, done = execute_tool(action, task=task,
                                            checkout=checkout, state=state)
                if result.startswith("INVALID"):
                    stats["invalid"] += 1
            steps.append({
                "tool": action["name"] if action else None, "protocol": mode,
                "accepted": not result.startswith("INVALID"),
                "reason": reason if action is None else "ok",
                "status": result.splitlines()[0][:140],
            })
            # Preserve Ollama's native assistant/tool message exchange for
            # tool-conditioned follow-up. Fallbacks use plain user feedback.
            # Never persist full prompts or unbounded model text in artifacts.
            if mode == "native" and action is not None:
                dialogue.extend([
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "type": "function", "function": {
                            "name": action["name"],
                            "arguments": action["arguments"],
                        },
                    }]},
                    {"role": "tool", "tool_name": action["name"],
                     "content": result[-2800:]},
                ])
            else:
                dialogue.extend([
                    {"role": "assistant", "content": (
                        json.dumps(action, sort_keys=True)
                        if action else "(invalid tool call)")},
                    {"role": "user", "content": "Tool result: " + result[-2800:] +
                     "\nUse one native tool call next. If you have not edited, "
                     "attempt a minimal repair rather than rereading."},
                ])
            if done:
                break
            if stats["invalid"] >= MAX_PROTOCOL_ERRORS and state["edits"] == 0:
                errors.append("protocol-failure-stop")
                break
        final = source.read_bytes()
        filename = identity + ".py"
        (outdir / filename).write_bytes(final)
        return {
            "task_id": task["task_id"], "arm": arm, "condition": arm,
            "source_file": task["source_file"], "candidate_file": filename,
            "source_after_sha256": sha(final),
            "mutant_sha256": task["mutated_sha256"],
            "model": MODEL, "model_id": model_id,
            "model_calls": stats["calls"], "edits": state["edits"],
            "visible_tests_run": state["tests"],
            "invalid_actions": stats["invalid"],
            "model_input_tokens": stats["input"],
            "model_output_tokens": stats["output"],
            "native_tool_calls": stats["native"],
            "json_fallback_calls": stats["fallback"],
            "elapsed_ms": round(1000 * (time.monotonic() - start)),
            "public_guidance_id": hint_id,
            "ckr2_selection_verified": False,
            "ckr6_private_delivery_verified": False,
            "steps": steps, "errors": errors,
        }
    finally:
        removed = run_command("git", "worktree", "remove", "--force",
                              str(checkout), cwd=root, timeout=120)
        if removed.returncode:
            raise RuntimeError("fresh-worktree-cleanup-failed")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--task-index", type=int, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    assert_clean_environment()
    if type(args.task_index) is not int or not 0 <= args.task_index < 10:
        raise ValueError("task-index-out-of-range")
    manifest = json.loads(args.manifest.read_text())
    observed = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                       cwd=ROOT, text=True).strip()
    if (manifest.get("source_sha") != observed
            or manifest.get("status") != "calibration-only"
            or manifest.get("protocol_revision") != "native-ollama-tools-v2"
            or len(manifest.get("tasks", [])) != 10):
        raise ValueError("manifest-or-head-identity-mismatch")
    model_id = assert_model()
    args.output.mkdir(parents=True, exist_ok=True)
    reports = []
    task = manifest["tasks"][args.task_index]
    for arm in ARM_ORDERS[args.task_index % len(ARM_ORDERS)]:
        result = execute(task, arm, ROOT, args.output, model_id)
        reports.append(result)
        print(json.dumps({
            "index": args.task_index, "arm": arm,
            "calls": result["model_calls"],
            "edits": result["edits"],
            "tests": result["visible_tests_run"],
            "native_tools": result["native_tool_calls"],
            "invalid": result["invalid_actions"],
        }), flush=True)
    (args.output / "runs.json").write_text(json.dumps({
        "schema": "agent-os-ckr4-agent-calibration10-runs/v1",
        "source_sha": observed, "task_index": args.task_index,
        "model": MODEL, "model_id": model_id,
        "public_guidance_proxy_only": True,
        "protocol_revision": "native-ollama-tools-v2",
        "three_arms": reports,
    }, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
