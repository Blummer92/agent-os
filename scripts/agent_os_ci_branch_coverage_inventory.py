"""Exact-commit Python source inventory and local, non-enforcing coverage report check."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

from agent_os_ci_branch_coverage import load_scope_with_digest, measure_report
from agent_os_ci_source_inventory import _POLICY_VERSION, discover as discover_sources

_COMMIT = re.compile(r"[0-9a-f]{40}")
_RUNNER = Path(__file__).with_name("validate-all.sh")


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


def _validated_path(source) -> str:
    path = source.path
    if (
        type(path) is not str
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or any(ord(char) < 32 or 127 <= ord(char) <= 159 or 0xD800 <= ord(char) <= 0xDFFF
               for char in path)
        or type(source.blob) is not str
        or not _COMMIT.fullmatch(source.blob)
    ):
        raise ValueError(f"invalid inventory path or blob: {path!r}")
    return PurePosixPath(path).as_posix()


def discover(root: Path, head: str) -> dict:
    if type(head) is not str or not _COMMIT.fullmatch(head):
        raise ValueError("invalid pinned commit")
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("coverage inventory checkout root unavailable") from exc
    shared = discover_sources(root)
    if shared.head_sha != head:
        raise ValueError("source HEAD does not match pinned commit")
    if type(shared.tree_sha) is not str or not _COMMIT.fullmatch(shared.tree_sha):
        raise ValueError("invalid inventory tree")
    required, scope_digest = load_scope_with_digest()
    runner_digest = hashlib.sha256(_RUNNER.read_bytes()).hexdigest()
    suites: dict = {}
    unclassified = []
    excluded = []
    seen: set[str] = set()
    for source in shared.files:
        path = _validated_path(source)
        if path in seen:
            raise ValueError(f"duplicate inventory path: {path!r}")
        seen.add(path)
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
        associated = suite in required
        if associated:
            prefix = f"src/{required[suite]}"
            if relative == f"{prefix}.py":
                # A module layout belongs to this policy family, but the real
                # required runner still measures only the package directory.
                suite = f"{suite}:required-module-file"
            elif not relative.startswith(f"{prefix}/"):
                suite = f"{suite}:outside-required-package"
                associated = False
        item = suites.setdefault(suite, {
            "role": role, "required_scope_association": associated,
            "required_80_percent_floor": suite in required, "expected": {}, "tracked": {},
        })
        if item["role"] != role or item["required_scope_association"] != associated:
            raise ValueError(f"conflicting suite roles: {suite!r}")
        if relative in item["expected"]:
            raise ValueError(f"duplicate runner-relative coverage path: {suite!r}: {relative!r}")
        item["expected"][relative] = source.blob
        item["tracked"][relative] = path
    if not suites:
        raise ValueError("no tracked Python production inputs")
    return {"schema": "agent-os-ci-branch-coverage-inventory/1", "head_sha": head,
            "tree_sha": shared.tree_sha, "source_policy": _POLICY_VERSION,
            "runner_sha256": runner_digest, "coverage_scope_sha256": scope_digest,
            "included_source_files": sum(len(v["expected"]) for v in suites.values()),
            "required_source_files": sum(len(v["expected"]) for v in suites.values()
                                         if v["required_80_percent_floor"]),
            "excluded_source_files": len(excluded), "unclassified_source_files": len(unclassified),
            "suites": dict(sorted(suites.items())), "excluded": sorted(excluded, key=lambda row: row["path"]),
            "unclassified": sorted(unclassified), "policy": "advisory-inventory-not-a-coverage-result"}


def check_report(inventory: dict, suite: str, path: Path) -> dict:
    """Check report contents without applying the required suite floor."""
    if inventory["unclassified"]:
        raise ValueError("unclassified Python sources: review inventory before interpreting advisory coverage")
    if type(suite) is not str or not suite.strip() or suite.strip() != suite:
        raise ValueError("invalid coverage suite identifier")
    try:
        unit = inventory["suites"][suite]
    except KeyError as exc:
        raise ValueError(f"unknown coverage suite: {suite!r}") from exc
    result = measure_report(path, set(unit["expected"]), floor=None)
    result.update(head_sha=inventory["head_sha"], suite=suite, origin="local-analysis-not-hosted-attested",
                  required_80_percent_floor=unit["required_80_percent_floor"],
                  required_scope_association=unit["required_scope_association"],
                  runner_sha256=inventory["runner_sha256"], coverage_scope_sha256=inventory["coverage_scope_sha256"],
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
    if (args.suite is None) != (args.report is None):
        parser.error("--suite and --report are required together")
    if args.suite is not None and args.allow_unclassified:
        parser.error("--allow-unclassified only applies when printing inventory")
    try:
        inventory = discover(args.root, args.head)
        if args.suite is not None:
            outcome = check_report(inventory, args.suite, args.report)
            print(json.dumps(outcome, sort_keys=True))
            return 0 if outcome["status"] == "measured" else 1
        print(json.dumps(inventory, sort_keys=True))
        return 0 if not inventory["unclassified"] or args.allow_unclassified else 1
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"coverage inventory/refusal: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
