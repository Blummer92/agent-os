from __future__ import annotations

import pytest

from agent_os_execution_service.executor_routing import (
    ExecutorCapability,
    build_executor_handoff,
    select_executor_route,
)
from agent_os_execution_service.handoff_store import (
    AppendExecutorHandoffOutcome,
    ExecutorHandoffNotFound,
    append_executor_handoff,
    load_executor_handoff,
)
from agent_os_execution_service.governed_resume_restart_capsule import load_restart_capsule
from agent_os_execution_service.runtime_execution_request import load_runtime_execution_request
from scripts.agent_os_execution_checkpoint.invocation_descriptor import load_invocation_descriptor
from scripts.agent_os_execution_checkpoint.store import CheckpointStoreIntegrityConflict

BASE = {
    "repository": "Blummer92/agent-os",
    "issue_or_handoff_identity": "issue:1304",
    "requested_operation": "implement-recoverable-artifacts",
    "governed_runner_available": True,
    "external_fallback_available": False,
    "external_fallback_explicitly_permitted": False,
    "created_at": "2026-08-20T14:00:00Z",
    "expires_at": "2026-08-20T15:00:00Z",
    "invalidation_conditions": ("repository-head-changed",),
    "execution_service_request_fingerprint_or_none": "execution-request:" + "1" * 6,
    "operating_mode_decision_id_or_none": "operating-mode:current",
    "executable_lane_selection_id_or_none": "lane-selection:current",
    "environment_profile_id_or_none": "environment-profile:current",
    "environment_health_evidence_id_or_none": "environment-health:current",
    "workflow_runtime_identity_or_none": "workflow-runtime:current",
}


def _runner_decision(**overrides: object):
    payload = dict(BASE)
    payload.update(
        required_capabilities=(ExecutorCapability.CHECKOUT,),
        governed_runner_capabilities=(ExecutorCapability.CHECKOUT,),
    )
    payload.update(overrides)
    return select_executor_route(**payload)


def _handoff(decision_value=None, **overrides: object):
    decision_value = decision_value or _runner_decision()
    payload: dict[str, object] = {
        "source_ref_or_none": "refs/heads/agent/1304-recoverable-artifacts",
        "source_sha_or_none": "a" * 40,
        "allowed_paths": ("08_Tooling/agent-os-execution-service",),
        "forbidden_paths": (".github/workflows",),
        "required_return_evidence": ("exact-head-sha", "test-results"),
        "stop_conditions": ("excluded-surface-entered", "scope-expanded"),
    }
    payload.update(overrides)
    return build_executor_handoff(decision_value, **payload)


def test_append_and_load_round_trip_recomputes_identity(tmp_path) -> None:
    value = _handoff()
    outcome = append_executor_handoff(tmp_path, value)
    assert type(outcome) is AppendExecutorHandoffOutcome
    assert outcome.handoff_id == value.handoff_id
    assert outcome.already_present is False
    assert outcome.path == tmp_path / "executor-handoffs" / f"{value.handoff_id.split(':', 1)[1]}.json"

    loaded = load_executor_handoff(tmp_path, value.handoff_id)
    assert loaded == value
    assert loaded.handoff_id == value.handoff_id
    assert loaded.route_decision_id == value.route_decision_id


def test_repeated_append_of_identical_handoff_is_idempotent(tmp_path) -> None:
    value = _handoff()
    first = append_executor_handoff(tmp_path, value)
    second = append_executor_handoff(tmp_path, value)
    assert first.already_present is False
    assert second.already_present is True
    assert first.path == second.path


def test_load_missing_handoff_fails_closed(tmp_path) -> None:
    missing_id = "executor-handoff:" + "0" * 64
    with pytest.raises(ExecutorHandoffNotFound):
        load_executor_handoff(tmp_path, missing_id)


def test_tampered_persisted_bytes_are_rejected_on_load(tmp_path) -> None:
    value = _handoff()
    outcome = append_executor_handoff(tmp_path, value)
    outcome.path.write_bytes(b'{"tampered": true}')
    with pytest.raises(CheckpointStoreIntegrityConflict):
        load_executor_handoff(tmp_path, value.handoff_id)


@pytest.mark.parametrize(
    ("handoff_id", "descriptor_error", "descriptor_message"),
    [
        (None, TypeError, "handoff_id must be non-empty control-free exact text"),
        ("", TypeError, "handoff_id must be non-empty control-free exact text"),
        ("executor-handoff:" + "a" * 64 + "\n", TypeError, "handoff_id must be non-empty control-free exact text"),
        ("executor-handoff:" + "a" * 100, ValueError, "handoff_id exceeds its bounded byte length"),
        ("executor-handoff:" + "A" * 64, ValueError, "handoff_id must be a canonical executor-handoff identity"),
        ("executor-handoff:" + "a" * 63, ValueError, "handoff_id must be a canonical executor-handoff identity"),
        ("other-handoff:" + "a" * 64, ValueError, "handoff_id must be a canonical executor-handoff identity"),
    ],
)
def test_store_loaders_keep_their_malformed_handoff_errors(
    tmp_path, handoff_id, descriptor_error, descriptor_message,
) -> None:
    for load, message in (
        (load_executor_handoff, "handoff_id must be the canonical executor-handoff:<64-lowercase-hex> identity"),
        (load_restart_capsule, "handoff_id must be executor-handoff:<64-lowercase-hex>"),
        (load_runtime_execution_request, "handoff_id must be executor-handoff:<64-lowercase-hex>"),
    ):
        with pytest.raises(TypeError) as error:
            load(tmp_path, handoff_id)
        assert str(error.value) == message
    with pytest.raises(descriptor_error) as error:
        load_invocation_descriptor(tmp_path, handoff_id)
    assert str(error.value) == descriptor_message
    assert not list(tmp_path.iterdir())


def test_append_rejects_non_exact_type(tmp_path) -> None:
    with pytest.raises(TypeError):
        append_executor_handoff(tmp_path, object())


def test_checkpointed_resume_handoff_round_trips_with_bound_identities(tmp_path) -> None:
    decision_value = _runner_decision(
        required_capabilities=(ExecutorCapability.CHECKPOINTED_RESUME,),
        governed_runner_capabilities=(ExecutorCapability.CHECKPOINTED_RESUME,),
        checkpoint_id_or_none="agent-os.execution-checkpoint:" + "c" * 64,
        resume_plan_id_or_none="agent-os.execution-checkpoint.resume-plan:" + "d" * 64,
    )
    value = _handoff(decision_value)
    append_executor_handoff(tmp_path, value)
    loaded = load_executor_handoff(tmp_path, value.handoff_id)
    assert loaded.checkpoint_id_or_none == value.checkpoint_id_or_none == decision_value.checkpoint_id_or_none
    assert loaded.resume_plan_id_or_none == value.resume_plan_id_or_none == decision_value.resume_plan_id_or_none


def test_handoff_store_capacity_and_idempotent_retry(tmp_path, monkeypatch) -> None:
    import agent_os_execution_service.handoff_store as store
    from scripts.agent_os_execution_checkpoint.store import CheckpointStoreCapacityExceeded

    monkeypatch.setattr(store, "MAX_EXECUTOR_HANDOFFS", 1)
    first = _handoff()
    second = _handoff(_runner_decision(requested_operation="different-operation"))
    original = append_executor_handoff(tmp_path, first)
    with pytest.raises(CheckpointStoreCapacityExceeded, match="at capacity"):
        append_executor_handoff(tmp_path, second)
    retry = append_executor_handoff(tmp_path, first)
    assert retry.already_present is True
    assert retry.path == original.path


def test_handoff_store_rejects_oversized_records_before_creating_directory(
    tmp_path, monkeypatch
) -> None:
    import agent_os_execution_service.handoff_store as store
    from scripts.agent_os_execution_checkpoint.store import CheckpointStoreCapacityExceeded

    monkeypatch.setattr(store, "MAX_EXECUTOR_HANDOFF_BYTES", 1)
    with pytest.raises(CheckpointStoreCapacityExceeded, match="per-record size bound"):
        append_executor_handoff(tmp_path, _handoff())
    assert not (tmp_path / "executor-handoffs").exists()


@pytest.mark.parametrize("payload", [b"not-json", b"\\xff", b"[]", b'{"tampered":true}'])
def test_handoff_store_rejects_corrupt_records(tmp_path, payload) -> None:
    value = _handoff()
    path = append_executor_handoff(tmp_path, value).path
    path.write_bytes(payload)
    with pytest.raises(CheckpointStoreIntegrityConflict):
        load_executor_handoff(tmp_path, value.handoff_id)


def test_handoff_store_rejects_symlinked_record(tmp_path) -> None:
    from scripts.agent_os_execution_checkpoint.store import CheckpointStoreUnavailable

    value = _handoff()
    path = append_executor_handoff(tmp_path, value).path
    path.unlink()
    path.symlink_to(tmp_path / "missing-target")
    with pytest.raises(CheckpointStoreUnavailable):
        load_executor_handoff(tmp_path, value.handoff_id)


def test_handoff_store_concurrent_distinct_appends_respect_capacity(tmp_path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    import agent_os_execution_service.handoff_store as store
    from scripts.agent_os_execution_checkpoint.store import CheckpointStoreCapacityExceeded

    monkeypatch.setattr(store, "MAX_EXECUTOR_HANDOFFS", 1)
    barrier = Barrier(2, timeout=10)
    handoffs = (
        _handoff(),
        _handoff(_runner_decision(requested_operation="other-operation")),
    )

    def attempt(handoff):
        barrier.wait()
        try:
            append_executor_handoff(tmp_path, handoff)
        except CheckpointStoreCapacityExceeded:
            return "capacity"
        return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = tuple(pool.map(attempt, handoffs))
    assert sorted(outcomes) == ["capacity", "ok"]
    assert len(list((tmp_path / "executor-handoffs").glob("*.json"))) == 1
