"""QA-only mutation replay: prove last-slot capacity tests detect a removed lock.

Never import this from production. This runs only in the disposable QA branch.
"""
from __future__ import annotations

import contextlib
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, "08_Tooling/agent-os-execution-service/tests")

import scripts.agent_os_execution_checkpoint.store as checkpoint_store
from test_4282_installed_process_qa import _decision, _write


def compete(root: Path):
    ctx = multiprocessing.get_context("fork")
    go = ctx.Event()
    replies = ctx.Queue()
    values = (
        _decision(requested_operation="lock-mutation-qa-a"),
        _decision(requested_operation="lock-mutation-qa-b"),
    )
    children = [ctx.Process(target=_write, args=(root, d, go, replies)) for d in values]
    try:
        for child in children:
            child.start()
        go.set()
        for child in children:
            child.join(timeout=20)
            if child.is_alive() or child.exitcode != 0:
                raise AssertionError(f"worker did not terminate cleanly: {child.exitcode}")
        outcomes = sorted(replies.get(timeout=5) for _ in children)
        count = len(list((root / "route-decisions").glob("*.json")))
        return outcomes, count
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join(timeout=5)


def assert_capacity(outcomes, count):
    assert outcomes == ["capacity", "success"], (outcomes, count)
    assert count == 1, (outcomes, count)


def main():
    if os.name != "posix":
        raise RuntimeError("POSIX subprocess locking is required")
    with tempfile.TemporaryDirectory() as location:
        root = Path(location)
        locked_outcomes, locked_count = compete(root / "control")
        assert_capacity(locked_outcomes, locked_count)
        print(f"CONTROL PASS: outcomes={locked_outcomes} records={locked_count}", flush=True)

        # Mutation: skip the only serialization boundary, but still create the
        # directory. This isolates removal of the lock from missing-directory errors.
        original_footprint = checkpoint_store._existing_records_footprint
        ctx = multiprocessing.get_context("fork")
        two_readers = ctx.Barrier(2, timeout=10)

        def synchronized_footprint(directory):
            count, total_bytes = original_footprint(directory)
            two_readers.wait()
            return count, total_bytes

        @contextlib.contextmanager
        def unlocked(directory):
            checkpoint_store._ensure_dir(directory)
            yield

        checkpoint_store._issue_write_lock = unlocked
        checkpoint_store._existing_records_footprint = synchronized_footprint
        mutated_outcomes, mutated_count = compete(root / "mutated")
        try:
            assert_capacity(mutated_outcomes, mutated_count)
        except AssertionError:
            assert mutated_outcomes == ["success", "success"], mutated_outcomes
            assert mutated_count == 2, mutated_count
            print(
                f"MUTANT KILLED: lock removed => outcomes={mutated_outcomes}, "
                f"records={mutated_count} with one-record limit",
                flush=True,
            )
            return
        raise AssertionError("SURVIVING MUTANT: test did not detect removed lock")


if __name__ == "__main__":
    main()
