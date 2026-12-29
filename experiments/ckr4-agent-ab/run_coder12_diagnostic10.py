"""Compare native Ollama tools, JSON pseudo-tools, and direct patching.

Development protocol test, not CKR2/CKR6 lesson-effectiveness evidence.
Each local model arm receives the same source excerpt and requirement, a fixed
public failing probe, and a source-only edit sandbox. Independently graded
regressions remain on separate runners. Zero paid model APIs.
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

from coder12_public_probes import run_public_probe
from qualify100 import ROOT
from run_agent_calibration10 import (
    MODEL, assert_clean_environment, assert_model,
    run_command, sha, tool_result, visible_test_source,
)

PROTOCOLS = ("direct", "json", "native")
MAX_STEPS = 6
MAX_EDITS = 3
MAX_TESTS = 3
MAX_ARM_SECONDS = 900
MAX_INVALID = 2
CTX = 8192
OUTPUT_BUDGET = 1200
SEED = 20261229

# Exact, deliberately bounded capability set. Native tool arguments match
# our existing model-independent source-only action validator.
NATIVE_TOOLS = [
    {"type": "function", "function": {
        "name": "read_source",
        "description": "Inspect up to 95 lines of the already allowlisted production Python module.",
        "parameters": {"type": "object", "properties": {
            "line": {"type": "integer", "minimum": 1}},
            "required": ["line"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "read_visible_tests",
        "description": "Inspect sanitized visible tests. Independent hidden regression redacted.",
        "parameters": {"type": "object", "properties": {
            "line": {"type": "integer", "minimum": 1}},
            "required": ["line"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "run_public_probe",
        "description": "Run a fixed non-hidden behavioral regression and obtain PASS/FAIL feedback.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "edit_source",
        "description": "Edit only the source file by a unique exact old/new substring replacement.",
        "parameters": {"type": "object", "properties": {
            "old": {"type": "string"}, "new": {"type": "string"}},
            "required": ["old", "new"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "finish",
        "description": "Stop after editing and testing, or if you cannot solve the issue.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
]
NATIVE_TO_ACTION = {
    "read_source": "inspect", "read_visible_tests": "inspect",
    "run_public_probe": "test", "edit_source": "edit", "finish": "finish",
}


def payload_for(messages: list[dict], protocol: str) -> dict:
    if protocol not in PROTOCOLS:
        raise ValueError("unknown-protocol")
    payload = {
        "model": MODEL, "messages": messages, "stream": False,
        "think": False, "keep_alive": "10m",
        "options": {
            "num_ctx": CTX, "num_predict": OUTPUT_BUDGET,
            "temperature": 0, "seed": SEED, "num_thread": 4,
        },
    }
    if protocol == "native":
        payload["tools"] = NATIVE_TOOLS
    else:
        payload["format"] = "json"
    return payload


def ollama_chat(messages: list[dict], protocol: str) -> dict:
    request = Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload_for(messages, protocol)).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urlopen(request, timeout=380) as conn:
        response = json.loads(conn.read(2 * 1024 * 1024))
    if not isinstance(response.get("message"), dict):
        raise ValueError("missing-assistant-message")
    return response


def decode_native(message: dict) -> tuple[dict, str]:
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1:
        raise ValueError("native-exactly-one-tool-call-required")
    function = calls[0].get("function")
    if not isinstance(function, dict):
        raise ValueError("malformed-native-function")
    name = function.get("name")
    if name not in NATIVE_TO_ACTION:
        raise ValueError("unknown-native-tool")
    args = function.get("arguments", {})
    if isinstance(args, str):
        args = json.loads(args)
    if not isinstance(args, dict):
        raise ValueError("native-arguments-not-an-object")
    if any(k not in ("line", "old", "new") for k in args):
        raise ValueError("native-unexpected-arguments")
    action = {"action": NATIVE_TO_ACTION[name]}
    if name in ("read_source", "read_visible_tests"):
        action.update({"file": "source" if name == "read_source" else "visible_tests",
                       "line": args.get("line", 1)})
        if set(args) - {"line"}:
            raise ValueError("native-inspect-unexpected-fields")
    elif name == "edit_source":
        action.update(args)
        if set(args) != {"old", "new"}:
            raise ValueError("native-edit-required-fields")
    elif args:
        raise ValueError("native-unexpected-tool-arguments")
    return action, name


def decode_json(message: dict, protocol: str) -> dict:
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("json-answer-empty")
    obj = json.loads(content)
    if not isinstance(obj, dict):
        raise ValueError("json-answer-not-object")
    if protocol == "direct":
        if set(obj) != {"old", "new"}:
            raise ValueError("direct-exact-old-new-required")
        return {"action": "edit", **obj}
    if obj.get("action") not in ("inspect", "edit", "test", "finish"):
        raise ValueError("unknown-json-action")
    return obj


def context_excerpt(task: dict, mutant: str) -> str:
    lines = mutant.splitlines()
    line = task["mutation"]["line"]
    if not isinstance(line, int) or not 1 <= line <= len(lines):
        raise ValueError("qualified-mutation-line-outside-source")
    start = max(0, line - 36)
    end = min(len(lines), line + 44)
    return "\n".join(f"{i + 1}: {lines[i]}" for i in range(start, end))[:9400]


def validate_manifest(manifest: dict, head: str) -> None:
    if (manifest.get("schema") != "agent-os-ckr4-coder12-diagnostic10/v1"
            or manifest.get("source_sha") != head
            or manifest.get("status") != "qualified-development-only"
            or manifest.get("prior_coder12_tasks_reused") is not False
            or len(manifest.get("tasks", [])) != 10
            or manifest.get("protocols") != list(PROTOCOLS)
            or manifest.get("dev_cases_reclassified_from_90_case_future_pool")
                != [5, 6, 8, 9, 11, 13, 14]
            or manifest.get("untouched_100_case_future_pool_size") != 83
            or manifest.get("removed_from_confirmatory_pool") is not True):
        raise ValueError("diagnostic10-manifest-or-head-unqualified")


def prepare_mutant(task: dict, checkout: Path) -> tuple[Path, str]:
    source = checkout / task["source_file"]
    original = source.read_text(encoding="utf-8")
    if sha(original.encode()) != task["source_sha256"]:
        raise ValueError("source-before-digest-mismatch")
    mutation = task["mutation"]
    at, old, new = (mutation["byte_offset"], mutation["original"],
                    mutation["replacement"])
    if type(at) is not int or original[at:at + len(old)] != old:
        raise ValueError("source-mutation-offset-mismatch")
    mutant = original[:at] + new + original[at + len(old):]
    if sha(mutant.encode()) != task["mutated_sha256"]:
        raise ValueError("mutated-source-digest-mismatch")
    visible_test_source(checkout, task)  # must prove source-only read is sanitized
    source.write_text(mutant, encoding="utf-8")
    return source, mutant


def apply_action(action: dict, task: dict, checkout: Path,
                 state: dict) -> tuple[str, bool]:
    if action.get("action") == "test":
        if set(action) != {"action"}:
            return "INVALID: test takes no arguments", False
        if state["tests"] >= MAX_TESTS:
            return "TEST_LIMIT: maximum three public probes", False
        state["tests"] += 1
        status, detail = run_public_probe(task, checkout)
        if status == "invalid":
            raise RuntimeError("public-probe-runtime-invalid:" + detail[-300:])
        return f"PUBLIC_PROBE_{status.upper()}: {detail}", False
    # All other actions still pass through the existing safe allowlist.
    return tool_result(action, task=task, checkout=checkout, state=state)


def run_one(task: dict, protocol: str, out: Path,
            model_id: str, head: str) -> dict:
    identifier = task["task_id"] + "-" + protocol
    checkout = out / ("checkout-" + identifier)
    added = run_command("git", "worktree", "add", "--detach", str(checkout),
                        cwd=ROOT, timeout=90)
    if added.returncode:
        raise RuntimeError("cannot-create-bounded-worktree:" + added.stderr[-500:])
    started = time.monotonic()
    state = {"edits": 0, "tests": 0}
    calls, tokens_in, tokens_out, invalid = 0, 0, 0, 0
    steps, errors = [], []
    try:
        source, mutant = prepare_mutant(task, checkout)
        probe_before, detail_before = run_public_probe(task, checkout)
        if probe_before != "red":
            raise ValueError("missing-red-public-feedback:" + probe_before
                             + ":" + detail_before[-180:])
        intro = (
            f"Bug report: {task['task_prompt']}\n"
            f"Source file: {task['source_file']}\n"
            f"Relevant function: {task['mutation']['function']}\n"
            "Here is the current BROKEN implementation excerpt (line-numbered):\n"
            + context_excerpt(task, mutant)
            + "\nThe non-hidden behavioral probe FAILS on this starting source. "
            "Fix the implementation, not tests. The grader will run additional "
            "withheld pytest checks on another worker. A minimal source patch "
            "is preferable to more inspection. You have a limited step budget.\n"
        )
        system = (
            "You repair Python production code. You are in a narrow, disposable "
            "Git worktree. Edit only the allowlisted production source. No shell, "
            "network, new tests, hidden test access or other file edits. "
            "The relevant source excerpt is already in the task. "
            "Avoid repetitive inspection. Make a small semantic repair and "
            "run the public probe if tools are available."
        )
        if protocol == "direct":
            system += (' Return ONLY one JSON object with keys "old" and "new" '
                       'for a unique source-string replacement. No tools.')
        elif protocol == "json":
            system += (
                ' Return one JSON action object per turn: '
                '{"action":"inspect","file":"source","line":1}, '
                '{"action":"inspect","file":"visible_tests","line":1}, '
                '{"action":"edit","old":"exact","new":"replacement"}, '
                '{"action":"test"}, or {"action":"finish"}. '
                "The source excerpt was already supplied. Prefer edit now."
            )
        else:
            system += (
                " Use only the provided native function tools. "
                "Choose edit_source before repeated read_source."
            )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": intro},
        ]
        limit = 1 if protocol == "direct" else MAX_STEPS
        for step in range(limit):
            if time.monotonic() - started >= MAX_ARM_SECONDS:
                errors.append("arm-wall-time-limit")
                break
            calls += 1
            try:
                response = ollama_chat(messages, protocol)
                tokens_in += int(response.get("prompt_eval_count") or 0)
                tokens_out += int(response.get("eval_count") or 0)
                message = response["message"]
                if protocol == "native":
                    action, native_name = decode_native(message)
                else:
                    action = decode_json(message, protocol)
                    native_name = None
            except (OSError, ValueError, KeyError, TypeError) as exc:
                invalid += 1
                errors.append("protocol:" + type(exc).__name__ + ":" + str(exc)[:100])
                messages.append({"role": "user", "content":
                    "Your tool response was invalid. Use exactly one allowed "
                    "native function call or valid JSON action as instructed."})
                if protocol == "direct" or invalid >= MAX_INVALID:
                    break
                continue
            result, stop = apply_action(action, task, checkout, state)
            if result.startswith("INVALID"):
                invalid += 1
            steps.append({
                "step": step + 1, "action": action["action"],
                "native_function": native_name,
                "accepted": not result.startswith("INVALID"),
                "status": result.split("\n", 1)[0][:220],
            })
            if protocol == "native":
                messages.append({
                    "role": "assistant", "content": message.get("content", ""),
                    "tool_calls": message["tool_calls"],
                })
                messages.append({
                    "role": "tool", "tool_name": native_name,
                    "content": result[-2000:],
                })
            else:
                messages.append({"role": "assistant",
                                 "content": json.dumps(action)[:2500]})
                messages.append({"role": "user",
                                 "content": "Tool result:\n" + result[-2000:]})
            if stop or invalid >= MAX_INVALID:
                break
            if state["edits"] == 0 and step >= 3:
                errors.append("no-edits-within-first-four-steps")
                break
        probe_after, after_detail = run_public_probe(task, checkout)
        if probe_after == "invalid":
            errors.append("post-model-public-probe-invalid:" + after_detail[-300:])
        final = source.read_bytes()
        filename = identifier + ".py"
        (out / filename).write_bytes(final)
        return {
            "task_id": task["task_id"], "protocol": protocol, "arm": protocol,
            "source_file": task["source_file"], "candidate_file": filename,
            "source_after_sha256": sha(final),
            "mutant_sha256": task["mutated_sha256"],
            "model": MODEL, "model_id": model_id,
            "model_calls": calls, "model_input_tokens": tokens_in,
            "model_output_tokens": tokens_out,
            "edits": state["edits"], "visible_tests_run": state["tests"],
            "invalid_actions": invalid, "elapsed_ms": round(
                1000 * (time.monotonic() - started)),
            "public_probe_before": probe_before,
            "public_probe_after": probe_after,
            "steps": steps, "errors": errors,
            "public_guidance_id": None,
            "ckr6_private_delivery_verified": False,
            "ckr2_selection_verified": False,
            "protocol_version": "coder12-native-interface/v1",
        }
    finally:
        clean = run_command("git", "worktree", "remove", "--force",
                            str(checkout), cwd=ROOT, timeout=90)
        if clean.returncode:
            raise RuntimeError("isolated-worktree-cleanup-failed")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--task-index", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    assert_clean_environment()
    if not 0 <= a.task_index < 10:
        raise ValueError("index-outside-ten-task-pool")
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = json.loads(a.manifest.read_text())
    validate_manifest(manifest, head)
    task = manifest["tasks"][a.task_index]
    a.out.mkdir(parents=True, exist_ok=True)
    model_id = assert_model()
    protocols = PROTOCOLS[a.task_index % 3:] + PROTOCOLS[:a.task_index % 3]
    results = []
    for protocol in protocols:
        result = run_one(task, protocol, a.out, model_id, head)
        results.append(result)
        print(json.dumps({
            "task": a.task_index, "protocol": protocol,
            "calls": result["model_calls"], "edits": result["edits"],
            "public_before": result["public_probe_before"],
            "public_after": result["public_probe_after"],
            "invalid": result["invalid_actions"],
        }), flush=True)
    (a.out / "runs.json").write_text(json.dumps({
        "schema": "agent-os-ckr4-coder12-diagnostic10-runs/v1",
        "source_sha": head, "task_index": a.task_index,
        "model": MODEL, "model_id": model_id,
        "not_lesson_effectiveness": True,
        "protocols": results,
    }, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
