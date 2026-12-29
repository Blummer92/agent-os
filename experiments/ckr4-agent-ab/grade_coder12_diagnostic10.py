"""Independent complete-regression grading for Coder 1/2 protocol diagnostics.

This executes in a fresh runner with no Ollama, Notion or model credentials.
It never accepts the model's public-probe success as final correctness.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from grade100 import grade_task
from qualify100 import ROOT
from run_coder12_diagnostic10 import PROTOCOLS, MODEL, validate_manifest


def grade(manifest: dict, session: dict, patch_dir: Path) -> dict:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                  cwd=ROOT, text=True).strip()
    validate_manifest(manifest, sha)
    index = session.get("task_index")
    if (type(index) is not int or not 0 <= index < 10
            or session.get("schema") != "agent-os-ckr4-coder12-diagnostic10-runs/v1"
            or session.get("source_sha") != sha
            or session.get("model") != MODEL
            or session.get("not_lesson_effectiveness") is not True):
        raise ValueError("untrusted-protocol-run-metadata")
    task = manifest["tasks"][index]
    entries = session.get("protocols")
    if not isinstance(entries, list) or len(entries) != len(PROTOCOLS):
        raise ValueError("missing-protocol-run")
    if {x.get("protocol") for x in entries} != set(PROTOCOLS):
        raise ValueError("duplicate-or-missing-protocol")
    if len({x.get("protocol") for x in entries}) != 3:
        raise ValueError("duplicate-protocol-run")
    results = []
    with TemporaryDirectory(prefix="ckr4-coder12-grade-") as tmp:
        for protocol in PROTOCOLS:
            rec = next(x for x in entries if x["protocol"] == protocol)
            if (rec.get("task_id") != task["task_id"]
                    or rec.get("arm") != protocol
                    or rec.get("source_file") != task["source_file"]
                    or rec.get("model") != MODEL
                    or rec.get("model_id") != session.get("model_id")
                    or rec.get("ckr2_selection_verified") is not False
                    or rec.get("ckr6_private_delivery_verified") is not False
                    or rec.get("public_guidance_id") is not None
                    or rec.get("protocol_version") != "coder12-native-interface/v1"
                    or rec.get("public_probe_before") != "red"
                    or type(rec.get("model_calls")) is not int
                    or rec["model_calls"] not in range(1, 7)
                    or type(rec.get("edits")) is not int
                    or rec["edits"] not in range(4)):
                raise ValueError("invalid-agent-evidence:" + protocol)
            result = grade_task(task, protocol, rec, patch_dir, Path(tmp))
            result.update({
                "protocol": protocol, "public_probe_before": rec["public_probe_before"],
                "public_probe_after": rec["public_probe_after"],
                "visible_probe_runs": rec["visible_tests_run"],
                "steps": rec["steps"],
            })
            results.append(result)
            print(json.dumps({
                "task": index, "protocol": protocol,
                "correct": result["correct"],
                "independent_test_status": result["independent_test_status"],
                "public_probe_after": rec["public_probe_after"],
            }), flush=True)
    return {
        "schema": "agent-os-ckr4-coder12-diagnostic10-grades/v1",
        "source_sha": sha, "task_index": index, "task_id": task["task_id"],
        "model": MODEL, "model_id": session["model_id"],
        "auth_ckr2_ckr6_effectiveness": False,
        "protocol_results": results,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--model-dir", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    result = grade(json.loads(a.manifest.read_text()),
                   json.loads((a.model_dir / "runs.json").read_text()),
                   a.model_dir)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
