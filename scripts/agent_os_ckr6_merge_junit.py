"""Merge sharded pytest JUnit reports into one exact-ID report.

Fail-closed: every shard must exist, parse, and contribute at least one
testcase; a duplicate classname::name identity across shards is an error,
never silently deduplicated. The merged report feeds the unchanged
agent_os_ckr6_compare_junit.py exact failed-ID comparison.
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def merge(shard_paths: list[str], output: str) -> int:
    if not shard_paths:
        raise ValueError("no-shards")
    seen: set[str] = set()
    cases: list[ET.Element] = []
    for shard_path in shard_paths:
        root = ET.parse(shard_path).getroot()
        shard_cases = list(root.iter("testcase"))
        if not shard_cases:
            raise ValueError(f"empty-shard:{shard_path}")
        for case in shard_cases:
            identity = str(case.get("classname", "")) + "::" + str(case.get("name", ""))
            if identity in seen or identity == "::":
                raise ValueError(f"duplicate-test-identity:{identity}")
            seen.add(identity)
            cases.append(case)
    suites = ET.Element("testsuites")
    suite = ET.SubElement(suites, "testsuite", {"name": "ckr6-merged-shards",
                                                "tests": str(len(cases))})
    for case in cases:
        suite.append(case)
    ET.ElementTree(suites).write(output, encoding="utf-8", xml_declaration=True)
    return len(cases)


def main() -> int:
    if len(sys.argv) < 3:
        raise SystemExit("usage: merge_junit.py output.xml shard1.xml [shard2.xml ...]")
    count = merge(sys.argv[2:], sys.argv[1])
    print(f"merged {count} testcases from {len(sys.argv) - 2} shards")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
