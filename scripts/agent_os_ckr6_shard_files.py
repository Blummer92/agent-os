"""Deterministically shard execution-service test files for parallel CI legs.

Every test_*.py file under the suite directory is assigned to exactly one
shard by greedy size balancing (largest file first, least-loaded shard,
path tie-break), so the union of shards is the complete suite and the
assignment is a pure function of the checked-out tree. Prints the shard's
files one per line; an empty shard is an error, never a silent skip.
"""
from __future__ import annotations

import sys
from pathlib import Path


def shard_files(suite_dir: Path, shard_index: int, shard_count: int) -> list[Path]:
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise ValueError("invalid-shard-coordinates")
    files = sorted(suite_dir.rglob("test_*.py"))
    if not files:
        raise ValueError("no-test-files")
    loads = [0] * shard_count
    assigned: list[list[Path]] = [[] for _ in range(shard_count)]
    for path in sorted(files, key=lambda p: (-p.stat().st_size, str(p))):
        target = min(range(shard_count), key=lambda i: (loads[i], i))
        assigned[target].append(path)
        loads[target] += path.stat().st_size
    selected = sorted(assigned[shard_index])
    if not selected:
        raise ValueError("empty-shard")
    return selected


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: shard_files.py suite_dir shard_index shard_count")
    for path in shard_files(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
