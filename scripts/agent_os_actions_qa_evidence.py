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
    with junit.open("rb") as stream:
        raw = stream.read(8 * 1024 * 1024 + 1)
    counts = _junit_counts(raw)
    code = environ.get("TEST_EXIT_CODE", "")
    if not code.isascii() or not code.isdecimal():
        raise ValueError("missing exit code")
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
        "status": _test_status(int(code), counts),
        "independent_qa_verified": False,
        "parent_acceptance_verified": False,
        "external_write_authorized": False,
    }


def _test_status(code: int, counts: dict[str, int]) -> str:
    if code or counts["failures"] or counts["errors"] or counts["skipped"] >= counts["tests"]:
        return "fail"
    return "pass"


def _junit_counts(raw: bytes) -> dict[str, int]:
    if len(raw) > 8 * 1024 * 1024 or b"<!DOCTYPE" in raw.upper():
        raise ValueError("JUnit size or declaration refused")
    root = ET.fromstring(raw.decode("utf-8"))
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
            if sum(case.find(tag) is not None for tag in ("failure", "error", "skipped")) > 1:
                raise ValueError("conflicting testcase outcomes")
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
    return counts


def verify_readback(
    manifest: dict[str, object],
    junit: bytes,
    *,
    repository: str,
    head_sha: str,
    run_id: int,
    run_attempt: int,
    event: str,
    conclusion: str,
) -> str:
    """Cross-check fetched evidence against independently read run metadata.

    This does not fetch/authenticate the provider record, authorize settlement,
    or establish independent QA. Callers must establish provenance separately.
    """
    if (
        not repository
        or len(head_sha) != 40
        or any(char not in "0123456789abcdef" for char in head_sha)
        or type(run_id) is not int
        or run_id < 1
        or type(run_attempt) is not int
        or run_attempt < 1
        or event not in {"pull_request", "workflow_dispatch"}
        or conclusion not in {"success", "failure"}
    ):
        raise ValueError("unsupported run metadata")
    expected = {
        "schema": "agent-os-actions-qa-evidence/1",
        "repository": repository,
        "head_sha": head_sha,
        "run_id": str(run_id),
        "run_attempt": str(run_attempt),
        "event": event,
        "junit_sha256": hashlib.sha256(junit).hexdigest(),
    }
    if any(manifest.get(key) != value for key, value in expected.items()):
        raise ValueError("artifact does not match provider run")
    for key in ("independent_qa_verified", "parent_acceptance_verified", "external_write_authorized"):
        if manifest.get(key) is not False:
            raise ValueError("artifact asserts authority")
    counts = _junit_counts(junit)
    if any(type(manifest.get(k)) is not int or manifest[k] != v for k, v in counts.items()):
        raise ValueError("artifact counts do not match JUnit")
    code = manifest.get("exit_code")
    if type(code) is not int or not 0 <= code <= 255:
        raise ValueError("invalid artifact exit code")
    status = _test_status(code, counts)
    if manifest.get("status") != status or (conclusion == "success") != (status == "pass"):
        raise ValueError("artifact does not match provider conclusion")
    return status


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
