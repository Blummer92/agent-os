"""Produce non-authorizing exact-head JUnit evidence for GitHub Actions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET


def build_evidence(junit: Path, environ: dict[str, str]) -> dict[str, object]:
    expected = environ.get("EXPECTED_SHA", "")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if len(expected) != 40 or actual != expected:
        raise ValueError("missing or mismatched exact head")
    raw = junit.read_bytes()
    root = ET.fromstring(raw)
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root)
    else:
        raise ValueError("unsupported JUnit root")
    if not suites:
        raise ValueError("missing JUnit suites")
    counts = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for suite in suites:
        if suite.tag != "testsuite":
            raise ValueError("invalid suite")
        observed = dict.fromkeys(counts, 0)
        for case in suite:
            if case.tag != "testcase":
                continue
            observed["tests"] += 1
            for kind, element in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
                observed[kind] += int(case.find(element) is not None)
        for key in counts:
            value = suite.attrib.get(key, "")
            if not value.isascii() or not value.isdecimal():
                raise ValueError("invalid JUnit count")
            if int(value) != observed[key]:
                raise ValueError("JUnit summary conflicts with testcases")
            counts[key] += int(value)
    if counts["tests"] == 0 or counts["failures"] + counts["errors"] > counts["tests"]:
        raise ValueError("invalid test counts")
    code = environ.get("TEST_EXIT_CODE", "")
    if not code.isascii() or not code.isdecimal():
        raise ValueError("missing exit code")
    passed = int(code) == 0 and counts["failures"] == 0 and counts["errors"] == 0
    return {
        "schema": "agent-os-actions-qa-evidence/1",
        "repository": environ.get("REPOSITORY", ""),
        "head_sha": actual,
        "event": environ.get("EVENT_NAME", ""),
        "run_id": environ.get("RUN_ID", ""),
        "run_attempt": environ.get("RUN_ATTEMPT", ""),
        "runner_os": environ.get("RUNNER_OS", ""),
        "python": sys.version.split()[0],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "command": [
            "python", "-m", "pytest", "-q",
            "08_Tooling/workflow-scheduler/tests/test_executor_lease_contract.py",
            "08_Tooling/workflow-scheduler/tests/test_cli.py",
        ],
        "exit_code": int(code),
        "junit_sha256": hashlib.sha256(raw).hexdigest(),
        **counts,
        "status": "pass" if passed else "fail",
        "independent_qa_verified": False,
        "parent_acceptance_verified": False,
        "external_write_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--junit", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        evidence = build_evidence(args.junit, dict(os.environ))
        args.output.write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n")
    except (ValueError, OSError, ET.ParseError, subprocess.CalledProcessError) as exc:
        print(f"QA evidence refused: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0 if evidence["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
