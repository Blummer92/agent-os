"""Deterministically shard execution-service test files for parallel CI legs.

Every test_*.py file under the suite directory is assigned to exactly one
shard by greedy duration balancing (heaviest file first, least-loaded shard,
path tie-break), so the union of shards is the complete suite and the
assignment is a pure function of the checked-out tree. Prints the shard's
files one per line; an empty shard is an error, never a silent skip.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Measured per-file suite seconds (CI run 50692247808, max of baseline and
# candidate). Weights affect balance only: every file is assigned to exactly
# one shard regardless, so stale weights can unbalance legs but can never
# drop coverage. Unlisted files are light (<5s measured); default 0.2.
FILE_WEIGHTS = {
    "test_ckr6_production_connection": 61,
    "test_ckr6_focused_mutation_replay": 28,
    "test_ckr6_provider_delivery_receipt": 26,
    "test_ckr6_lesson_delivery_dispatch": 26,
    "test_ckr6_provider_production": 22,
    # Former 19-second suite, split into six provisional shard weights.
    "test_ckr6_autonomy_lifecycle": 2,
    "test_ckr6_autonomy_authorization": 5,
    "test_ckr6_autonomy_producer": 3,
    "test_ckr6_autonomy_recovery": 4,
    "test_ckr6_autonomy_scheduler": 4,
    "test_ckr6_autonomy_completion": 1,
    "test_host_packaging": 18,
    "test_ckr6_assignment_learning_replay": 17,
    "test_executor_route_retirement": 16,
    "test_scheduler_coding_worker_process_crash": 13,
    "test_registry_decoupled_host_runtime": 12,
    "test_ckr6_direct_gate": 10,
    "test_ckr6_production_gateway": 10,
    "test_ckr6_delivery_canary": 10,
    "test_production_publication_packaging": 9,
    "test_coding_worker_sandbox": 7,
    "test_ckr6_production_e2e": 6,
}
DEFAULT_WEIGHT = 0.2


def _weight(path: Path) -> float:
    return FILE_WEIGHTS.get(path.stem, DEFAULT_WEIGHT)


def shard_files(suite_dir: Path, shard_index: int, shard_count: int) -> list[Path]:
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise ValueError("invalid-shard-coordinates")
    files = sorted(suite_dir.rglob("test_*.py"))
    if not files:
        raise ValueError("no-test-files")
    loads = [0] * shard_count
    assigned: list[list[Path]] = [[] for _ in range(shard_count)]
    for path in sorted(files, key=lambda p: (-_weight(p), str(p))):
        target = min(range(shard_count), key=lambda i: (loads[i], i))
        assigned[target].append(path)
        loads[target] += _weight(path)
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
