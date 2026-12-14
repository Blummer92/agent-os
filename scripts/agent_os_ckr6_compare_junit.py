"""Compare exact pytest JUnit identities for historical baseline vs candidate.

A historical failure is not a current regression; a novel error, missing
collected case, or fresh failure is. Does not mark baseline failures as fixed.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


# Exactly one independently observed parameter-contract migration (PR #4306).
# This mapping is not a wildcard: absent, renamed-to-something-else or failing
# replacements still block. Preserve exact JUnit identities for every other test.
REVIEWED_TEST_MIGRATIONS = {
    "08_Tooling.agent-os-execution-service.tests.test_ckr6_retrieval_diagnostics::"
    "test_incomplete_subreasons_are_finite_and_fail_closed[page-bound-page-bound-exceeded-5]":
    "08_Tooling.agent-os-execution-service.tests.test_ckr6_retrieval_diagnostics::"
    "test_incomplete_subreasons_are_finite_and_fail_closed[page-bound-page-bound-exceeded-32]",
}


def identities(path: str) -> tuple[set[str], set[str], dict[str, str]]:
    root = ET.parse(path).getroot()
    collected: set[str] = set()
    failed: set[str] = set()
    detail: dict[str, str] = {}
    for case in root.iter("testcase"):
        identity = str(case.get("classname", "")) + "::" + str(case.get("name", ""))
        if identity in collected or identity == "::":
            raise ValueError("ambiguous-test-identity")
        collected.add(identity)
        problems = [element for element in case if element.tag in ("failure", "error")]
        if problems:
            failed.add(identity)
            detail[identity] = ",".join(element.tag for element in problems)
    if not collected:
        raise ValueError("no-collected-tests")
    return collected, failed, detail


def compare(baseline: str, candidate: str) -> dict[str, object]:
    b_collected, b_failed, _ = identities(baseline)
    c_collected, c_failed, c_detail = identities(candidate)
    # A test that disappeared may represent lost coverage, not a fix.
    # Apply only the exact, reviewed 5 -> 32 page-contract migration if its
    # replacement exists AND passes. All other identities remain strict.
    missing = b_collected - c_collected
    migrations = []
    for previous, replacement in REVIEWED_TEST_MIGRATIONS.items():
        if previous in missing and replacement in c_collected and replacement not in c_failed:
            missing.remove(previous)
            migrations.append({"baseline_test_id": previous, "candidate_test_id": replacement})
    missing = sorted(missing)
    novel = sorted(c_failed - b_failed)
    common = sorted(c_failed & b_failed)
    resolved = sorted(b_failed - c_failed)
    return {
        "baseline_collected": len(b_collected),
        "candidate_collected": len(c_collected),
        "baseline_failures": sorted(b_failed),
        "candidate_failures": sorted(c_failed),
        "preexisting_failures": common,
        "resolved_failures": resolved,
        "new_failures": [{"test_id": item, "kind": c_detail[item]} for item in novel],
        "missing_baseline_tests": missing,
        "verified_test_migrations": migrations,
        "comparison_passed": not novel and not missing,
    }


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: compare_junit.py baseline.xml candidate.xml report.json")
    report = compare(sys.argv[1], sys.argv[2])
    Path(sys.argv[3]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: (len(v) if isinstance(v, list) else v)
                      for k, v in report.items() if k != "baseline_failures" and k != "candidate_failures"},
                     sort_keys=True))
    return 0 if report["comparison_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
