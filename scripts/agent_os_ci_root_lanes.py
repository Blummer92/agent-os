#!/usr/bin/env python3
"""Suite lane planner and evidence merger for ``scripts/validate-all.sh``.

The root and execution-service pytest suites are each one single-threaded
process and dominate the aggregate critical path. ``validate-all.sh`` can run
either as several plain ``pytest`` processes ("lanes"), each over a disjoint
set of whole test modules, and then publish exactly the evidence a single
process would have produced:

* ``plan``  chooses the lane count from the machine, splits the suite's test
  modules into disjoint lanes with the repository's own
  ``root_shadow.partition``, and writes one ``lane-K.paths`` file per lane
  (paths relative to the suite directory, the lane working directory). A lane
  count of 1 means "run the ordinary single process". The root suite balances
  lanes with its historical weights file; every other suite passes
  ``--no-weights`` and partitions by test count only, so root weights and the
  root slow-file bias can never leak into another suite's plan.
* ``merge`` concatenates the lane JUnit files into the suite's one JUnit file and
  prints one combined pytest session-summary line (the sum of the lane summaries)
  so the existing subtest-receipt extractor sees a single summary.

Nothing here decides pass or fail. The suite still has to pass the unchanged
independent completeness check, which compares the merged JUnit against the
runner-owned reference collection of the *whole* ``tests`` tree. A module missing
from every lane, or executed in two lanes, therefore cannot produce a green
result: the first is a missing test id, the second a duplicate id (``merge``
refuses it outright). ``merge`` fails closed on any lane whose JUnit or summary
is missing or unparseable.

Exit codes: 0 success; 2 invalid input or unusable evidence.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.agent_os_ci_junit_subtest_receipt import _SEGMENT_RES, _SUMMARY_RE  # noqa: E402
from scripts.ci_perf.root_shadow import partition  # noqa: E402

MAX_LANES = 4
# A lane process measured at most ~0.4 GiB resident; budget a full GiB per lane.
MEMORY_PER_LANE_MIB = 1024
# Below this many modules the process start-up cost is not worth splitting.
DEFAULT_MIN_MODULES = 64
DEFAULT_WEIGHTS = Path(__file__).resolve().parent / "ci_perf" / "root_lane_weights.json"
# pytest's default norecursedirs (see agent_os_ci_test_completeness._NORECURSE_DEFAULT).
_SKIP_DIRS = {"build", "dist", "CVS", "_darcs", "{arch}", "venv", "node_modules"}
_TEST_DEF = re.compile(r"^\s*(?:async\s+)?def test_", re.MULTILINE)


class LaneError(ValueError):
    """Unusable lane evidence; the caller must not publish a merged result."""


def cpu_count() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def available_memory_mib() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def suite_test_modules(suite_dir: Path) -> list[str]:
    """Suite-relative POSIX paths of the ``tests`` modules pytest would collect.

    Only ``test_*.py``: the repository ``pytest.ini`` sets
    ``python_files = test_*.py`` and the laned suites have no pytest inifile
    of their own, so ``*_test.py`` modules are not collected by the reference
    collection either. Explicitly laning one would publish test ids the
    reference never collected; if the config ever widens, the unchanged
    completeness check fails closed on the omission instead.
    """
    modules: list[str] = []
    base = suite_dir / "tests"
    for current, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d not in _SKIP_DIRS and not d.endswith(".egg")
            and d != "__pycache__"
        )
        for name in sorted(filenames):
            if name.startswith("test_") and name.endswith(".py"):
                modules.append((Path(current) / name).relative_to(suite_dir).as_posix())
    return sorted(modules)


def root_test_modules(repo: Path) -> list[str]:
    """Repo-relative POSIX paths of the root ``tests`` modules pytest would collect."""
    return suite_test_modules(repo)


def choose_lane_count(requested: str, modules: int, min_modules: int) -> int:
    """An explicit count is honoured (bounded by the module count); ``auto`` is
    conservative: it needs at least three CPUs, enough memory and enough modules."""
    if requested != "auto":
        return max(1, min(int(requested), MAX_LANES, modules))
    cpus = cpu_count()
    if cpus < 3 or modules < max(min_modules, MAX_LANES):
        return 1
    lanes = min(MAX_LANES, cpus)
    memory = available_memory_mib()
    if memory is not None:
        lanes = min(lanes, max(1, memory // MEMORY_PER_LANE_MIB))
    return lanes


def read_weights(path: Path | None) -> dict[str, int]:
    """Historical per-module seconds (balance only: never affects what runs)."""
    if path is None or not path.is_file():
        return {}
    try:
        modules = json.loads(path.read_text(encoding="utf-8"))["modules"]
        return {k: max(1, int(float(v) * 1000)) for k, v in modules.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def plan(
    repo: Path, requested: str, min_modules: int, weights: Path | None, out: Path,
    *, count_only: bool = False,
) -> int:
    modules = suite_test_modules(repo)
    lanes = choose_lane_count(requested, len(modules), min_modules)
    if lanes <= 1:
        return 1
    counts = Counter({
        m: max(1, len(_TEST_DEF.findall((repo / m).read_text(encoding="utf-8", errors="replace"))))
        for m in modules
    })
    split = partition(counts, None if count_only else read_weights(weights) or None,
                      count_only=count_only, lanes=lanes)
    flat = [m for lane in split for m in lane]
    if sorted(flat) != modules or len(set(flat)) != len(flat) or not all(split):
        raise LaneError("lane plan is not a disjoint cover of the suite test modules")
    out.mkdir(parents=True, exist_ok=True)
    for index, lane in enumerate(split):
        (out / f"lane-{index}.paths").write_text("\n".join(lane) + "\n", encoding="utf-8")
    return lanes


def _suite(path: Path) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise LaneError(f"lane JUnit unreadable: {path.name}") from exc
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if len(suites) != 1:
        raise LaneError(f"lane JUnit must hold exactly one testsuite: {path.name}")
    return suites[0]


def _count(suite: ET.Element, attribute: str, path: Path) -> int:
    try:
        return int(suite.attrib[attribute])
    except (KeyError, ValueError) as exc:
        raise LaneError(f"lane JUnit has no integer {attribute!r}: {path.name}") from exc


def merge_junit(directory: Path, lanes: int, output: Path) -> None:
    merged = ET.Element("testsuite", {"name": "pytest"})
    totals = Counter()
    seen: set[tuple[str, str]] = set()
    wall = 0.0
    timestamps: list[str] = []
    for index in range(lanes):
        path = directory / f"lane-{index}.xml"
        suite = _suite(path)
        for attribute in ("tests", "failures", "errors", "skipped"):
            totals[attribute] += _count(suite, attribute, path)
        wall = max(wall, float(suite.attrib.get("time", "0")))
        timestamps.append(suite.attrib.get("timestamp", ""))
        merged.attrib.setdefault("hostname", suite.attrib.get("hostname", ""))
        for case in suite.findall("testcase"):
            key = (case.get("classname", ""), case.get("name", ""))
            if key in seen:
                raise LaneError(f"test id appears in two lanes: {key[0]}::{key[1]}")
            seen.add(key)
            merged.append(case)
    merged.attrib.update({k: str(v) for k, v in totals.items()})
    merged.attrib["time"] = f"{wall:.3f}"
    if all(timestamps):
        merged.attrib["timestamp"] = min(timestamps)
    wrapper = ET.Element("testsuites", {"name": "pytest tests"})
    wrapper.append(merged)
    temporary = output.with_name(output.name + ".merge-tmp")
    ET.ElementTree(wrapper).write(temporary, encoding="utf-8", xml_declaration=True)
    os.replace(temporary, output)


def lane_summary(text: str, label: str) -> tuple[Counter, float]:
    """Counts and seconds of a lane's final pytest session-summary line."""
    last: re.Match[str] | None = None
    for line in text.splitlines():
        match = _SUMMARY_RE.match(line.strip())
        if match:
            last = match
    if last is None:
        raise LaneError(f"{label}: no pytest session summary")
    counts: Counter = Counter()
    for segment in last.group(1).split(", "):
        for key, pattern in _SEGMENT_RES.items():
            hit = pattern.match(segment.strip())
            if hit:
                counts[key] += int(hit.group(1))
                break
        else:
            raise LaneError(f"{label}: unrecognised summary segment {segment!r}")
    seconds = re.search(r"\s+in\s+([0-9]+\.[0-9]+)s", last.group(0))
    return counts, float(seconds.group(1)) if seconds else 0.0


_ORDER = ("errors", "failed", "passed", "skipped", "xfailed", "xpassed", "subtests_passed",
          "warnings", "deselected")


def _segment(key: str, count: int) -> str:
    if key == "subtests_passed":
        return f"{count} subtests passed"
    if key in ("errors", "warnings"):
        return f"{count} {key[:-1] if count == 1 else key}"
    return f"{count} {key}"


def combined_summary(directory: Path, lanes: int) -> str:
    total: Counter = Counter()
    wall = 0.0
    for index in range(lanes):
        text = (directory / f"lane-{index}.out").read_text(encoding="utf-8", errors="replace")
        counts, seconds = lane_summary(text, f"lane {index}")
        total.update(counts)
        wall = max(wall, seconds)
    parts = [_segment(key, total[key]) for key in _ORDER if total[key]]
    return f"=== {', '.join(parts) or '0 passed'} in {wall:.2f}s ==="


def merge(directory: Path, lanes: int, junit_out: Path) -> str:
    summary = combined_summary(directory, lanes)
    merge_junit(directory, lanes, junit_out)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan")
    plan_parser.add_argument("--repo-root", type=Path, default=Path("."))
    plan_parser.add_argument("--lanes", default="auto", help="'auto' or a lane count")
    plan_parser.add_argument("--min-modules", type=int, default=DEFAULT_MIN_MODULES)
    plan_parser.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    plan_parser.add_argument("--no-weights", action="store_true",
                             help="partition by test count only (non-root suites)")
    plan_parser.add_argument("--out", type=Path, required=True)
    merge_parser = commands.add_parser("merge")
    merge_parser.add_argument("--dir", type=Path, required=True)
    merge_parser.add_argument("--lanes", type=int, required=True)
    merge_parser.add_argument("--junit-out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            if args.lanes != "auto" and not re.fullmatch(r"[1-9][0-9]?", args.lanes):
                raise LaneError("--lanes must be 'auto' or a positive integer")
            print(f"lanes={plan(args.repo_root, args.lanes, args.min_modules, args.weights, args.out, count_only=args.no_weights)}")
        else:
            if args.lanes < 2:
                raise LaneError("merge needs at least two lanes")
            print(merge(args.dir, args.lanes, args.junit_out))
    except (LaneError, OSError) as exc:
        print(f"suite lanes: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
