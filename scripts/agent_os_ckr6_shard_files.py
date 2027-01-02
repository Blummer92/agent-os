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

# Measured from 16 full-suite JUnit reports (8 baseline + 8 candidate)
# in PR #4573 GitHub Actions run 53212079112, exact SHAs:
# baseline c189f91b36ff63a48dab28f3859f613fa66110b0
# candidate cb5c7fe6e3d2085077dcf57a0b4bc720d33b901f
# Values are max(sum(testcase.time)) per file across revisions, seconds,
# rounded to 0.1. They are deterministic scheduling weights, not elapsed
# wall-clock promises. The old 0.2s fallback severely underestimated
# test_ckr6_installed_assignment (125.3s of JUnit work on baseline).
# Every test file is still assigned exactly once; unlisted files use 0.2.
FILE_WEIGHTS = {
    # Measured by domain from exact-head JUnit run 53212079112; old file now a
    # fixture-only compatibility shim. Cases execute in seven independent legs.
    "test_ckr6_production_worker": 10.0,
    "test_ckr6_production_publication": 59.0,
    "test_ckr6_production_qa": 28.0,
    "test_ckr6_production_lesson_selection": 45.0,
    "test_ckr6_production_lesson_worker": 41.0,
    "test_ckr6_production_connection_runtime": 7.1,
    "test_ckr6_production_repair": 2.0,
    "test_ckr6_installed_assignment": 125.3,
    "test_ckr6_focused_mutation_replay": 40.8,
    "test_ckr6_provider_delivery_receipt": 34.0,
    "test_ckr6_repair_chain": 25.1,
    # Run 53213756735 candidate JUnit measurements for the split families.
    "test_ckr6_autonomy_lifecycle": 1.1,
    "test_ckr6_autonomy_recovery": 1.6,
    "test_ckr6_repair_publication": 22.6,
    "test_ckr6_provider_production": 22.3,
    "test_ckr6_lesson_delivery_dispatch": 21.3,
    "test_executor_route_retirement": 20.6,
    "test_host_packaging": 18.3,
    "test_scheduler_coding_worker_process_crash": 17.9,
    "test_ckr6_assignment_learning_replay": 16.2,
    "test_coding_worker_sandbox": 12.4,
    "test_registry_decoupled_host_runtime": 11.9,
    "test_production_publication_packaging": 11.0,
    # Historical 10.9-second suite split in two; provisional equal weights.
    "test_ckr6_actions_hosted_writer": 5.5,
    "test_ckr6_actions_hosted_writer_repair_contracts": 5.4,
    "test_coding_worker_prompt_capacity": 10.9,
    "test_ckr6_production_gateway": 10.4,
    "test_ckr6_delivery_canary": 8.5,
    "test_ckr6_reviewed_lesson_publication": 8.3,
    "test_ckr6_direct_gate": 7.8,
    "test_ckr2_challenge_kill_pub": 7.8,
    "test_ckr6_production_e2e": 7.5,
    "test_ckr6_trusted_host": 6.8,
    "test_ckr6_autonomy_scheduler": 7.7,
    "test_ckr6_debugging_reentry": 5.7,
    "test_ckr6_protected_state": 4.8,
    "test_ckr6_production_journal": 4.6,
    "test_ckr6_autonomy_authorization": 5.4,
    "test_ckr6_model_gateway": 4.6,
    "test_ckr6_autonomy_producer": 4.5,
    "test_host_ingress": 4.3,
    "test_coding_worker_lesson_host": 4.3,
    "test_ckr6_ci_failure_source": 4.2,
    "test_ckr6_receiving_boundary": 4.1,
    "test_ckr6_production_http": 4.1,
    "test_execution_composition": 3.5,
    "test_mcp_server": 3.1,
    "test_ckr6_autonomy_completion": 3.7,
    "test_ckr6_host_preflight": 2.7,
    "test_3333_gate2_production_controller": 2.5,
}
DEFAULT_WEIGHT = 0.2


# The candidate sharder also sees the unsplit baseline tree. The legacy
# weights use JUnit from run 53213756735 (connection) and 53212079112 (autonomy).
def _weight(path: Path) -> float:
    if path.stem == "test_ckr6_production_connection":
        return 3.0 if path.with_name("test_ckr6_production_connection_runtime.py").is_file() else 123.6
    if path.stem == "test_ckr6_autonomous_e2e":
        return DEFAULT_WEIGHT if path.with_name("test_ckr6_autonomy_lifecycle.py").is_file() else 23.3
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
