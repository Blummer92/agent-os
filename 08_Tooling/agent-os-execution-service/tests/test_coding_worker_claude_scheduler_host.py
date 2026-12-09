"""Claim-bound Claude host composition: offline fault and readback tests."""
from __future__ import annotations

import pytest

from agent_os_execution_service.coding_worker_claude_scheduler_host import (
    CodingWorkerWorkspaceReadback,
    ProtectedClaudeCodingWorkerHost,
)
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.execution.posix_process_adapter import PosixProcessExecutionResult
from _scheduler_coding_worker_fixtures import worker_request, verified_result


def _host(*, changed_paths=(), reader=None, writer=None):
    request = worker_request()
    receipts = {}
    calls = []

    def read_workspace(bound):
        calls.append("workspace")
        return CodingWorkerWorkspaceReadback(
            repository=bound.repository,
            base_sha=bound.base_sha,
            workspace_identity=bound.workspace_identity,
            changed_paths=tuple(changed_paths),
        )

    def write_receipt(bound, result):
        calls.append("write")
        receipts[bound.request_id] = result

    def read_receipt(bound):
        calls.append("read")
        return receipts.get(bound.request_id)

    host = ProtectedClaudeCodingWorkerHost(
        request=request,
        workflow_id="workflow-4267",
        expected_owner="system",
        implementation_packet={"objective": "bounded implementation"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233",
        authenticated=True,
        working_directory="/workspace/agent-os",
        receipt_writer=writer or write_receipt,
        receipt_reader=reader or read_receipt,
        workspace_reader=read_workspace,
    )
    return host, receipts, calls


def _process_result(**changes):
    data = dict(
        started=True, timeout_observed=False, cancellation_requested=False,
        signal_dispatched=None, escalation_dispatched=False,
        child_exit_observed=True, communication_completed=True, return_code=0,
        stdout_text='{"result":"{}","is_error":false}', stdout_truncated=False,
        stderr_text="", stderr_truncated=False,
        termination_confirmed=True, possible_partial_effects=False,
    )
    data.update(changes)
    return PosixProcessExecutionResult(**data)


def test_host_reuses_existing_claim_bound_scheduler_adapter():
    host, _, _ = _host()
    assert host.adapter.requires_claim_bound_dispatch is True
    assert host.adapter.prearm_external_reconciliation is True
    assert host.adapter.execute(None)["status"] == "blocked"


def test_native_launch_only_after_clean_host_preflight(monkeypatch):
    host, receipts, calls = _host()
    expected = verified_result(host.request, files_changed=())
    observed = []

    def fake_run(argv, **kwargs):
        observed.append((argv, kwargs))
        return _process_result()

    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.run_bounded_posix_process",
        fake_run,
    )
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.normalize_claude_coding_worker_result",
        lambda **kwargs: expected,
    )
    actual = host._invoke(host.request)
    assert actual == expected
    assert receipts[host.request.request_id] == expected
    assert calls == ["workspace", "write"]
    assert len(observed) == 1
    assert observed[0][0] == host.invocation.native_invocation.argv
    assert observed[0][1]["cwd"] == "/workspace/agent-os"
    assert host._verify(host.request, actual) is True


def test_dirty_workspace_blocks_before_process(monkeypatch):
    host, receipts, _ = _host(changed_paths=("untracked.txt",))
    invoked = []
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.run_bounded_posix_process",
        lambda *args, **kwargs: invoked.append(True),
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        host._invoke(host.request)
    assert invoked == [] and receipts == {}


@pytest.mark.parametrize("field,value", [
    ("termination_confirmed", False),
    ("child_exit_observed", False),
    ("communication_completed", False),
    ("stdout_truncated", True),
    ("stderr_truncated", True),
    ("started", False),
])
def test_unconfirmed_process_cannot_settle_or_write_receipt(monkeypatch, field, value):
    host, receipts, _ = _host()
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.run_bounded_posix_process",
        lambda *args, **kwargs: _process_result(**{field: value}),
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        host._invoke(host.request)
    assert receipts == {}


def test_host_verification_rejects_provider_path_claim_without_workspace_proof():
    host, receipts, _ = _host()
    result = verified_result(host.request)
    receipts[host.request.request_id] = result
    assert host._verify(host.request, result) is False


def test_host_verification_rejects_missing_receipt():
    host, _, _ = _host()
    assert host._verify(host.request, verified_result(host.request, files_changed=())) is False


def test_receipt_write_failure_keeps_claim_uncertain(monkeypatch):
    host, _, _ = _host(writer=lambda *_: (_ for _ in ()).throw(OSError("disk failed")))
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.run_bounded_posix_process",
        lambda *args, **kwargs: _process_result(),
    )
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.normalize_claude_coding_worker_result",
        lambda **kwargs: verified_result(host.request, files_changed=()),
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        host._invoke(host.request)


def test_host_rejects_bad_timeout_and_missing_ports():
    with pytest.raises(ValueError, match="timeout_seconds"):
        ProtectedClaudeCodingWorkerHost(
            request=worker_request(), workflow_id="workflow-4267", expected_owner="system",
            implementation_packet={"objective": "test"}, packet_source_fingerprint="1"*64,
            source_identity_fingerprint="2"*64, executable_path="/usr/local/bin/claude",
            observed_version="2.1.233", authenticated=True, working_directory="/workspace/agent-os",
            receipt_writer=lambda *_: None, receipt_reader=lambda *_: None,
            workspace_reader=lambda *_: None, timeout_seconds=301,
        )


def test_oversized_claude_prompt_rejected_before_worker_claim():
    from workflow_scheduler.execution.posix_process_adapter import MAX_ARGUMENT_BYTES

    with pytest.raises(ValueError, match="bounded POSIX argv limits"):
        ProtectedClaudeCodingWorkerHost(
            request=worker_request(),
            workflow_id="workflow-4267",
            expected_owner="system",
            implementation_packet={"objective": "x" * MAX_ARGUMENT_BYTES},
            packet_source_fingerprint="1" * 64,
            source_identity_fingerprint="2" * 64,
            executable_path="/usr/local/bin/claude",
            observed_version="2.1.233",
            authenticated=True,
            working_directory="/workspace/agent-os",
            receipt_writer=lambda *_: None,
            receipt_reader=lambda *_: None,
            workspace_reader=lambda *_: None,
        )
