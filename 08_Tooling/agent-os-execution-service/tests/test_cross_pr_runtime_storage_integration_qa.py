"""Regression: governed publication -> durable route/handoff -> current authorization.

Uses the real installed runtime and storage owners. Only remote host evidence
and final host publisher behavior are supplied by existing test fixtures.
Process-concurrency and crash-retry cases live in test_4282_installed_process_qa.py.
"""
from __future__ import annotations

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
from scripts.agent_os_execution_checkpoint.store import CheckpointStoreIntegrityConflict
from test_3606_pre_pr_authorization_operation import (
    _publisher_case,
    _publish,
    _resolve,
)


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
