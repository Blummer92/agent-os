"""Exact-commit Python source inventory and local, non-enforcing coverage report check."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from agent_os_ci_branch_coverage import _measure, load_scope
from agent_os_ci_source_inventory import discover as discover_sources

_COMMIT = re.compile(r"[0-9a-f]{40}")


def _owner(path: str) -> tuple[str, str, str] | None:
    """Return reporting unit, path relative to its runner, and role."""
    parts = path.split("/")
    if len(parts) >= 4 and parts[0] == "08_Tooling" and parts[2] == "src":
        return parts[1], "/".join(parts[2:]), "package"
    if len(parts) >= 3 and parts[0] == "08_Tooling":
        return f"tool:{parts[1]}", "/".join(parts[2:]), "standalone-tooling"
    if len(parts) >= 2 and parts[0] == "src":
        return f"root:{parts[1] if len(parts) >= 3 else 'src'}", path, "package"
    if len(parts) >= 2 and parts[0] == "scripts":
        return "root:scripts", path, "scripts"
    return None


def discover(root: Path, head: str) -> dict:
    if not _COMMIT.fullmatch(head):
        raise ValueError("invalid pinned commit")
    shared = discover_sources(root)
    if shared.head_sha != head:
        raise ValueError("source HEAD does not match pinned commit")
    required = load_scope()
    suites: dict = {}
    unclassified = []
    excluded = []
    for source in shared.files:
        path = source.path
        if source.language != "python":
            continue
        if source.profile != "production":
            excluded.append({"path": path, "reason": source.reason})
            if source.profile == "review":
                unclassified.append(path)
            continue
        if not path.endswith(".py"):
            excluded.append({"path": path, "reason": "coverage-pilot-only-executable-py"})
            continue
        owner = _owner(path)
        if not owner:
            unclassified.append(path)
            continue
        suite, relative, role = owner
        if suite in required and not relative.startswith(f"src/{required[suite]}/"):
            # The current required policy covers a package prefix, not an
            # arbitrary new Python package added in the same project.
            suite = f"{suite}:outside-required-package"
        item = suites.setdefault(suite, {"role": role, "required_80_percent_floor": suite in required,
                                         "expected": {}, "tracked": {}})
        item["expected"][relative] = source.blob
        item["tracked"][relative] = path
    if not suites:
        raise ValueError("no tracked Python production inputs")
    return {"schema": "agent-os-ci-branch-coverage-inventory/1", "head_sha": head,
            "tree_sha": shared.tree_sha,
            "source_policy": "agent-os-ci-source-policy/1",
            "included_source_files": sum(len(v["expected"]) for v in suites.values()),
            "required_source_files": sum(len(v["expected"]) for v in suites.values()
                                         if v["required_80_percent_floor"]),
            "suites": suites, "excluded": sorted(excluded, key=lambda row: row["path"]),
            "unclassified": sorted(unclassified), "policy": "advisory-inventory-not-a-coverage-result"}


def check_report(inventory: dict, suite: str, path: Path) -> dict:
    """Check the report bytes; does not attest the test command or producer."""
    if inventory["unclassified"]:
        raise ValueError("unclassified Python sources: review inventory before interpreting advisory coverage")
    unit = inventory["suites"][suite]
    result = _measure(path, set(unit["expected"]), floor=None)
    result.update(head_sha=inventory["head_sha"], suite=suite, origin="local-analysis-not-hosted-attested",
                  required_floor_changed=False)
    if result["status"] == "pass":
        result["status"] = "measured"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--head", required=True)
    parser.add_argument("--suite")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--allow-unclassified", action="store_true",
                        help="Publish an incomplete inventory, never accept a report for it")
    args = parser.parse_args()
    if bool(args.suite) != bool(args.report):
        parser.error("--suite and --report are required together")
    try:
        inventory = discover(args.root, args.head)
        if args.suite:
            outcome = check_report(inventory, args.suite, args.report)
            print(json.dumps(outcome, sort_keys=True))
            return 0 if outcome["status"] == "measured" else 1
        print(json.dumps(inventory, sort_keys=True))
        return 0 if not inventory["unclassified"] or args.allow_unclassified else 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"coverage inventory/refusal: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
