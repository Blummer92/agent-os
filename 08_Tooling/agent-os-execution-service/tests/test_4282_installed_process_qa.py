"""Independent installed-package #4282 process-level persistence tests."""
from __future__ import annotations

import multiprocessing
import os

import pytest

from agent_os_execution_service.route_decision_store import (
    append_route_decision, load_route_decision,
)
from scripts.agent_os_execution_checkpoint.store import (
    CheckpointStoreCapacityExceeded, CheckpointStoreIntegrityConflict,
)
from test_route_decision_store import _decision


def _write(root, decision, start, replies):
    import agent_os_execution_service.route_decision_store as store
    store.MAX_ROUTE_DECISIONS = 1
    if not start.wait(timeout=12):
        replies.put("timeout")
        return
    try:
        append_route_decision(root, decision)
    except CheckpointStoreCapacityExceeded:
        replies.put("capacity")
    except Exception as exc:
        replies.put("unexpected:" + repr(exc))
    else:
        replies.put("success")


def _crash_before_link(root, decision):
    import scripts.agent_os_execution_checkpoint.store as store

    def crash(*args, **kwargs):
        os._exit(53)

    store.os.link = crash
    append_route_decision(root, decision)
    os._exit(99)


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock required")
def test_distinct_processes_compete_for_last_slot(tmp_path):
    ctx = multiprocessing.get_context("fork")
    start, results = ctx.Event(), ctx.Queue()
    decisions = [_decision(requested_operation=f"isolated-qa-{i}") for i in range(2)]
    children = [ctx.Process(target=_write, args=(tmp_path, d, start, results)) for d in decisions]
    try:
        for p in children:
            p.start()
        start.set()
        for p in children:
            p.join(timeout=25)
            assert not p.is_alive()
            assert p.exitcode == 0
        assert sorted(results.get(timeout=5) for _ in children) == ["capacity", "success"]
        assert len(list((tmp_path / "route-decisions").glob("*.json"))) == 1
    finally:
        for p in children:
            if p.is_alive():
                p.terminate()
                p.join(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="POSIX fork required")
def test_identical_record_writers_are_idempotent_across_processes(tmp_path):
    ctx = multiprocessing.get_context("fork")
    start, results = ctx.Event(), ctx.Queue()
    decision = _decision(requested_operation="same-id-qa")
    children = [ctx.Process(target=_write, args=(tmp_path, decision, start, results)) for _ in range(2)]
    try:
        for p in children:
            p.start()
        start.set()
        for p in children:
            p.join(timeout=25)
            assert not p.is_alive()
            assert p.exitcode == 0
        assert sorted(results.get(timeout=5) for _ in children) == ["success", "success"]
        assert len(list((tmp_path / "route-decisions").glob("*.json"))) == 1
        assert load_route_decision(tmp_path, decision.decision_id) == decision
    finally:
        for p in children:
            if p.is_alive():
                p.terminate()
                p.join(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="POSIX fork required")
def test_crash_during_atomic_publication_recovers_without_false_record(tmp_path):
    ctx = multiprocessing.get_context("fork")
    decision = _decision(requested_operation="crash-qa")
    p = ctx.Process(target=_crash_before_link, args=(tmp_path, decision))
    try:
        p.start()
        p.join(timeout=25)
        assert not p.is_alive()
        assert p.exitcode == 53
        directory = tmp_path / "route-decisions"
        assert list(directory.glob(".tmp-*.json"))
        assert not list(directory.glob("[!.]*.json"))
        written = append_route_decision(tmp_path, decision)
        assert written.already_present is False
        assert load_route_decision(tmp_path, decision.decision_id) == decision
    finally:
        if p.is_alive():
            p.terminate()
            p.join(timeout=5)


def test_canonical_corruption_rejected_without_reinterpretation(tmp_path):
    value = _decision(requested_operation="corrupt-qa")
    record = append_route_decision(tmp_path, value)
    record.path.write_bytes(b"\xff")
    with pytest.raises(CheckpointStoreIntegrityConflict):
        load_route_decision(tmp_path, value.decision_id)
