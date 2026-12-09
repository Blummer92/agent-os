"""Disposable cross-PR QA: #4277 route replay + #4282 storage + #4283 publication.

This file is deliberately scoped to the QA-only integration branch, not to
the production PRs. It exercises installed source, not copied helper excerpts.
"""
from __future__ import annotations

import multiprocessing
import os

import pytest

from agent_os_execution_service.handoff_store import (
    append_executor_handoff,
    load_executor_handoff,
)
from agent_os_execution_service.route_decision_store import (
    append_route_decision,
    load_route_decision,
)
from scripts.agent_os_execution_checkpoint.invocation_descriptor import (
    load_invocation_descriptor,
)
from scripts.agent_os_execution_checkpoint.store import (
    CheckpointStoreCapacityExceeded,
    CheckpointStoreIntegrityConflict,
)
from test_route_decision_store import _decision
from test_3606_pre_pr_authorization_operation import (
    _publisher_case,
    _publish,
    _resolve,
)


def _write_decision_child(root, decision, started, results):
    import agent_os_execution_service.route_decision_store as store

    store.MAX_ROUTE_DECISIONS = 1
    if not started.wait(timeout=12):
        results.put("start-timeout")
        return
    try:
        append_route_decision(root, decision)
    except CheckpointStoreCapacityExceeded:
        results.put("capacity")
    except Exception as exc:
        results.put("unexpected:" + repr(exc))
    else:
        results.put("success")


def _crash_before_hardlink_child(root, decision):
    import scripts.agent_os_execution_checkpoint.store as store

    def terminate_before_publication(*args, **kwargs):
        os._exit(53)

    store.os.link = terminate_before_publication
    append_route_decision(root, decision)
    os._exit(99)


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX flock and fork")
def test_real_multiprocess_last_slot_enforces_single_record(tmp_path):
    ctx = multiprocessing.get_context("fork")
    started = ctx.Event()
    results = ctx.Queue()
    values = (
        _decision(requested_operation="qa-cross-process-one"),
        _decision(requested_operation="qa-cross-process-two"),
    )
    workers = [
        ctx.Process(target=_write_decision_child, args=(tmp_path, value, started, results))
        for value in values
    ]
    try:
        for worker in workers:
            worker.start()
        started.set()
        for worker in workers:
            worker.join(timeout=25)
            assert not worker.is_alive(), "storage admission deadlocked"
            assert worker.exitcode == 0
        assert sorted(results.get(timeout=5) for _ in workers) == ["capacity", "success"]
        assert len(list((tmp_path / "route-decisions").glob("*.json"))) == 1
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX fork")
def test_crash_between_temp_fsync_and_link_allows_safe_retry(tmp_path):
    ctx = multiprocessing.get_context("fork")
    decision = _decision(requested_operation="qa-crash-recovery")
    worker = ctx.Process(target=_crash_before_hardlink_child, args=(tmp_path, decision))
    try:
        worker.start()
        worker.join(timeout=25)
        assert not worker.is_alive(), "crash injector deadlocked"
        assert worker.exitcode == 53
        directory = tmp_path / "route-decisions"
        assert list(directory.glob(".tmp-*.json")), "crash injection did not reach temp publication"
        assert not list(directory.glob("[!.]*.json")), "partially written record was published"
        published = append_route_decision(tmp_path, decision)
        assert published.already_present is False
        assert load_route_decision(tmp_path, decision.decision_id) == decision
    finally:
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=5)


def test_production_publication_to_durable_route_handoff_to_current_reacquisition(
    tmp_path, monkeypatch
):
    """Real publication + authorization recheck, with preexisting host fixture seams.

    _publisher_case mocks unavailable live host/remote evidence and the final
    governed-handoff publisher; all route/handoff durable stores and the
    current-authorization resolver used below are real installed sources.
    """
    case = _publisher_case(tmp_path, monkeypatch, records=({},))
    handoff = _publish(case)
    published = case.published[0]
    decision = published["route_decision"]

    persisted_route = append_route_decision(case.configuration.checkpoint_store_root, decision)
    persisted_handoff = append_executor_handoff(case.configuration.checkpoint_store_root, handoff)
    loaded_route = load_route_decision(case.configuration.checkpoint_store_root, decision.decision_id)
    loaded_handoff = load_executor_handoff(case.configuration.checkpoint_store_root, handoff.handoff_id)

    assert loaded_handoff == handoff
    assert loaded_handoff.route_decision_id == loaded_route.decision_id
    assert persisted_route.already_present is False
    assert persisted_handoff.already_present is False

    descriptor = load_invocation_descriptor(
        case.configuration.checkpoint_store_root, handoff.handoff_id
    )
    current, sources = _resolve(
        monkeypatch, case, route=loaded_route, handoff=loaded_handoff,
        descriptor=descriptor, transport=case.transport,
    )
    assert current.handoff == loaded_handoff
    assert current.authorization.authorization_id == descriptor.authorization_id
    assert len(sources.pilot_calls) == 1
    assert len(case.transport.authorization_reads) == 2

    persisted_route.path.write_bytes(b'{"tampered":true}')
    with pytest.raises(CheckpointStoreIntegrityConflict):
        load_route_decision(case.configuration.checkpoint_store_root, decision.decision_id)
