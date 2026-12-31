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


def _host(*, changed_paths=(), reader=None, writer=None, challenge_sink=None, challenge_mode="off"):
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

    def write_receipt(bound, result, *evidence):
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
        lesson_challenge_review_sink=challenge_sink,
        lesson_challenge_mode=challenge_mode,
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
        stdin_delivered=True,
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
    assert observed[0][1]["stdin_bytes"] == host.invocation.native_invocation.prompt.encode()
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
    ("timeout_observed", True),
    ("cancellation_requested", True),
    ("possible_partial_effects", True),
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
    from workflow_scheduler.execution.posix_process_adapter import MAX_STDIN_BYTES

    with pytest.raises(ValueError, match=r"bounded byte length: \d+ bytes, limit 262144"):
        ProtectedClaudeCodingWorkerHost(
            request=worker_request(),
            workflow_id="workflow-4267",
            expected_owner="system",
            implementation_packet={"objective": "x" * MAX_STDIN_BYTES},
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


def test_host_receipt_reconciles_after_sqlite_restart_without_second_launch(
    tmp_path, monkeypatch,
):
    """Crash after durable receipt but before Scheduler settlement: no relaunch."""
    import sqlite3

    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import ApprovalDecision, ApprovalRequest, TaskStatus
    from workflow_scheduler.repository import SQLiteRepository
    from _scheduler_coding_worker_fixtures import authorize_launch, running_parent, task_for

    request = worker_request()
    receipts = {}
    launches = []
    workspace_paths = []
    host = ProtectedClaudeCodingWorkerHost(
        request=request,
        workflow_id="workflow-4267",
        expected_owner="system",
        implementation_packet={"objective": "bounded change"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233",
        authenticated=True,
        working_directory="/workspace/agent-os",
        receipt_writer=lambda bound, result: receipts.__setitem__(bound.request_id, result),
        receipt_reader=lambda bound: receipts.get(bound.request_id),
        workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
            repository=bound.repository,
            base_sha=bound.base_sha,
            workspace_identity=bound.workspace_identity,
            changed_paths=tuple(workspace_paths),
        ),
    )
    result = verified_result(request)
    def native_run(*args, **kwargs):
        launches.append(request.request_id)
        workspace_paths.extend(result.files_changed)
        return _process_result()
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.run_bounded_posix_process",
        native_run,
    )
    monkeypatch.setattr(
        "agent_os_execution_service.coding_worker_claude_scheduler_host.normalize_claude_coding_worker_result",
        lambda **kwargs: result,
    )
    db = str(tmp_path / "restart.sqlite")
    first = SQLiteRepository(db)
    try:
        first.create_task(task_for(request, status=TaskStatus.DRAFT, lease_lock=None))
        running_parent(first)
        first.create_approval_request(ApprovalRequest(
            id="host-restart-approved", task_id=request.task_id,
            requested_by="system", decision=ApprovalDecision.APPROVED,
        ))
        original = host._invoke
        def receipt_then_lost_ack(bound):
            # Protected dispatch authorizes immediately before provider I/O;
            # settlement requires that committed decision (QA #4437 Q-01).
            authorize_launch(first, bound)
            original(bound)
            raise RuntimeError("lost Scheduler acknowledgment after receipt")
        host.adapter._invoke = receipt_then_lost_ack
        initial = Executor(host.adapter, first, AuditLogger(first)).execute(
            first.get_task(request.task_id)
        )
        assert initial.status == "blocked"
        assert initial.blockers == ["external_execution_outcome_uncertain"]
        assert launches == [request.request_id]
        assert receipts[request.request_id] == result
    finally:
        first.close()

    with sqlite3.connect(db) as connection:
        claim_token = connection.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?",
            (request.task_id,),
        ).fetchone()[0]
    assert claim_token
    second = SQLiteRepository(db)
    try:
        assert second.try_claim_execution(request.task_id) is None
        assert host.reconcile(second, claim_token=claim_token) is True
        settled = second.get_task(request.task_id)
        assert settled.status is TaskStatus.COMPLETED
        assert settled.lease_lock is None
        assert settled.payload["result"]["independent_qa_verified"] is False
        assert host.reconcile(second, claim_token=claim_token) is False
        assert launches == [request.request_id]
    finally:
        second.close()


def test_guided_claude_launcher_composes_exact_prompt_without_running_provider(monkeypatch):
    """A host launcher is an inert builder until the Scheduler validates it."""
    from agent_os_execution_service.ckr6_scheduler_dispatch import GuidanceCarriage
    from agent_os_execution_service.ckr_guidance_delivery import (
        ResolvedGuidance, advisory_context, guidance_identity_sha256,
        verify_launch_guidance,
    )
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    import hashlib

    host, _, _ = _host()
    g = ResolvedGuidance(
        "LL-1", "2026-12-01T00:00:00.000Z",
        "Always inspect the durable claim before launch.",
        "Never retry an uncertain provider dispatch.",
        guidance_digest("LL-1", "2026-12-01T00:00:00.000Z",
                        "Always inspect the durable claim before launch.",
                        "Never retry an uncertain provider dispatch."),
    )
    advisory = advisory_context((g,))
    carriage = GuidanceCarriage(
        "sufficient", (g,),
        guidance_identity_sha256([(g.lesson_id, g.source_revision, g.digest)]),
        hashlib.sha256(advisory.encode()).hexdigest(), advisory,
    )
    invocations = []
    monkeypatch.setattr(host, "_invoke_native", lambda request, native:
                        invocations.append(native) or verified_result(request, files_changed=()))
    prompt, run = host.guided_launcher(host.request, carriage)
    assert verify_launch_guidance(prompt, (g,), carriage.context_sha256) is None
    assert "LL-1" in prompt
    assert invocations == []
    assert run() == verified_result(host.request, files_changed=())
    assert len(invocations) == 1
    assert invocations[0].prompt == prompt


def test_guided_claude_launcher_rejects_unbound_request_or_guidance():
    from agent_os_execution_service.ckr6_scheduler_dispatch import GuidanceCarriage
    host, _, _ = _host()
    with pytest.raises(ValueError, match="guided-Claude-launch-unbound"):
        host.guided_launcher(host.request, GuidanceCarriage("not-needed"))
    with pytest.raises(ValueError, match="guided-Claude-launch-unbound"):
        host.guided_launcher(worker_request(), GuidanceCarriage("sufficient"))


def test_host_exposes_only_existing_verified_scheduler_ports():
    from agent_os_execution_service.lesson_reader_composition import SelectedLessonRowReader
    host, _, _ = _host()
    with pytest.raises(TypeError, match="canonical-selected-lesson-reader-required"):
        host.trusted_scheduler_ports(lambda _: [], lesson_task=lambda: None)
    reader = SelectedLessonRowReader(lambda query: {"results": [], "has_more": False, "next_cursor": None})
    ports = host.trusted_scheduler_ports(reader, lesson_task=lambda: None)
    assert set(ports) == {
        "provider_invoke", "verify_result", "read_result", "guidance_reader", "guided_launcher",
    }
    assert ports["guidance_reader"] is reader
    assert ports["guided_launcher"].func == host.guided_launcher  # always lesson-bound (F-01)


def test_guided_repair_launcher_binds_verified_ci_facts_and_lesson_to_claude_prompt():
    from dataclasses import replace
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production.debugging import VerifiedDebuggingFailure
    from agent_os_execution_service.ckr6_scheduler_dispatch import GuidanceCarriage
    from agent_os_execution_service.ckr_guidance_delivery import (
        ResolvedGuidance, advisory_context, verify_launch_guidance,
    )
    from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

    old, _, _ = _host()
    repair = replace(
        old.request, operation=CodingWorkerOperation.REPAIR,
        normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
        request_id="",
    )
    receipts = {}
    host = ProtectedClaudeCodingWorkerHost(
        request=repair, workflow_id="workflow-4267", expected_owner="system",
        implementation_packet={"objective": "repair existing failed CI"},
        packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233", authenticated=True,
        working_directory="/workspace/agent-os",
        receipt_writer=lambda bound, result: receipts.update({bound.request_id: result}),
        receipt_reader=lambda bound: receipts.get(bound.request_id),
        workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
            repository=bound.repository, base_sha=bound.base_sha,
            workspace_identity=bound.workspace_identity, changed_paths=(),
        ),
    )
    failure = VerifiedDebuggingFailure(
        task_id="task-1", repository=repair.repository,
        issue_number=4267, task_reference="Authorized CI repair",
        pr_number=4374, head_sha=repair.base_sha,
        attempt_id="ci-9001-attempt-1",
        failed_hypothesis="The tests pass on this commit",
        result_summary="Run 9001 failed: regression test",
    )
    guidance = (ResolvedGuidance(
        lesson_id="lesson-1", source_revision="rev-1",
        what_to_do_next_time="Reproduce red before editing",
        guardrail="Do not change unrelated files",
        digest=guidance_digest("lesson-1", "rev-1",
                               "Reproduce red before editing", "Do not change unrelated files"),
    ),)
    context = advisory_context(guidance)
    carriage = GuidanceCarriage(
        status="sufficient", guidance=guidance, context=context,
        context_sha256=sha256_text(context),
    )
    prompt, runner = host.guided_launcher(repair, carriage, failure=failure)
    assert callable(runner)
    assert verify_launch_guidance(prompt, guidance, carriage.context_sha256) is None
    assert "verified_ci_failure" in prompt
    assert failure.attempt_id in prompt
    assert failure.result_summary in prompt
    assert "Reproduce red before editing" in prompt

    # An unrelated request fails the common exact-host identity guard first.
    with pytest.raises(ValueError, match="guided-Claude-launch-unbound"):
        host.guided_launcher(old.request, carriage, failure=failure)
    with pytest.raises(ValueError, match="guided-Claude-repair-unbound"):
        host.guided_launcher(repair, carriage, failure=replace(failure, attempt_id="ci-other"))


# CKR2 challenge QA: the ordinary Claude scheduling host was dropping the
# assessment's review-only lesson proposals after the subprocess returned.
# The new owner-installed sink is optional, private and cannot grant a write.
def test_lesson_challenge_review_requires_an_explicit_owner_port():
    with pytest.raises(ValueError, match="lesson-challenge-review-sink-required"):
        _host(challenge_mode="request-review")
    with pytest.raises(ValueError, match="lesson-challenge-review-mode-required"):
        _host(challenge_sink=lambda *_: None)
    with pytest.raises(ValueError, match="lesson-challenge-mode-unsupported"):
        _host(challenge_mode="automatic-notion-write")


@pytest.mark.parametrize("refuse", (False, True))
def test_verified_challenge_is_delivered_only_to_private_owner_sink(monkeypatch, refuse):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from agent_os_execution_service import coding_worker_claude_scheduler_host as owner

    received = []
    host, receipts, calls = _host(
        challenge_mode="request-review",
        challenge_sink=lambda request, proposals: (calls.append("review"), received.append((request, proposals))),
    )
    class Session:
        session_id = "session-received"
        challenge_proposals = ({
            "lesson_id": "LL-43",
            "source_revision": "2026-12-29T12:00:00.000Z",
            "packet_id": "a" * 64, "source_head_sha": "b" * 40,
            "concern": "Net lines cannot prove a shared guard is useless.",
            "proposed_guidance": "Compare drift risk and validation contracts.",
            "reason_code": "overly-restrictive",
            "task_evidence_refs": ["task_reference"],
            "lesson_evidence_refs": ["use_when[0]"],
            "review_required": True, "notion_write_authorized": False,
        },)

        def verify_stream(self, stdout, *, model, version):
            if refuse:
                from agent_os_execution_service.coding_worker_lesson_session import LessonSessionRefused
                raise LessonSessionRefused("required-agent-lesson-not-relevant")
            return b'{"result":"{}","is_error":false}', {
                "schema": "agent-os/lesson-session/v1", "outcome": "sufficient",
            }

    monkeypatch.setattr(owner, "lesson_endpoint", lambda *_: nullcontext())
    monkeypatch.setattr(owner, "run_bounded_posix_process",
                        lambda *_a, **_k: _process_result())
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: verified_result(host.request, files_changed=()))
    monkeypatch.setattr(owner, "refused_admission_result",
                        lambda **_k: verified_result(host.request, files_changed=()))
    launch = SimpleNamespace(model="claude-test", socket_path="/tmp/not-used")
    result = host._invoke_native(host.request, host.invocation.native_invocation, launch, Session())
    assert result is not None
    assert calls.count("write") == 1
    assert calls.index("review") < calls.index("write")
    assert len(received) == 1
    assert received[0][0] is host.request
    assert received[0][1][0]["lesson_id"] == "LL-43"
    assert received[0][1][0]["notion_write_authorized"] is False


def test_unavailable_private_lesson_review_sink_holds_the_claim(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from agent_os_execution_service import coding_worker_claude_scheduler_host as owner

    def unavailable(*_):
        raise ConnectionError("private queue unavailable")

    host, receipts, calls = _host(challenge_mode="request-review", challenge_sink=unavailable)
    class Session:
        session_id = "s"
        challenge_proposals = ({"lesson_id": "LL-43"},)
        def verify_stream(self, *_a, **_k):
            return b'{"result":"{}","is_error":false}', {"schema": "agent-os/lesson-session/v1"}
    monkeypatch.setattr(owner, "lesson_endpoint", lambda *_: nullcontext())
    monkeypatch.setattr(owner, "run_bounded_posix_process",
                        lambda *_a, **_k: _process_result())
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: verified_result(host.request, files_changed=()))
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="lesson-review-handoff-unconfirmed"):
        host._invoke_native(host.request, host.invocation.native_invocation,
                            SimpleNamespace(model="claude-test", socket_path="/tmp/not-used"), Session())
    # No durable receipt may exist unless the configured challenge handoff
    # succeeded; otherwise read-only Scheduler recovery would settle the
    # worker and permanently discard the unreviewed model critique.
    assert calls.count("write") == 0
    assert receipts == {}


def test_no_challenge_needs_no_private_review_and_can_save_receipt(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from agent_os_execution_service import coding_worker_claude_scheduler_host as owner

    queued = []
    host, receipts, calls = _host(
        challenge_mode="request-review",
        challenge_sink=lambda *args: queued.append(args),
    )
    class Session:
        session_id = "s"
        challenge_proposals = ()
        def verify_stream(self, *_a, **_k):
            return b'{"result":"{}","is_error":false}', {"schema": "agent-os/lesson-session/v1"}

    monkeypatch.setattr(owner, "lesson_endpoint", lambda *_: nullcontext())
    monkeypatch.setattr(owner, "run_bounded_posix_process",
                        lambda *_a, **_k: _process_result())
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: verified_result(host.request, files_changed=()))
    result = host._invoke_native(
        host.request, host.invocation.native_invocation,
        SimpleNamespace(model="claude-test", socket_path="/tmp/not-used"),
        Session(),
    )
    assert queued == []
    assert calls.count("write") == 1
    assert receipts[host.request.request_id] == result


def test_original_receipt_failure_does_not_repeat_an_already_queued_review(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from agent_os_execution_service import coding_worker_claude_scheduler_host as owner

    calls = []
    def sink(_request, proposals):
        calls.append("review")
        assert proposals[0]["lesson_id"] == "LL-43"

    host, receipts, _ = _host(
        challenge_mode="request-review", challenge_sink=sink,
        writer=lambda *args: (_ for _ in ()).throw(OSError("receipt disk failed")),
    )
    class Session:
        session_id = "s"
        challenge_proposals = ({"lesson_id": "LL-43"},)
        def verify_stream(self, *_a, **_k):
            return b'{"result":"{}","is_error":false}', {"schema": "agent-os/lesson-session/v1"}

    monkeypatch.setattr(owner, "lesson_endpoint", lambda *_: nullcontext())
    monkeypatch.setattr(owner, "run_bounded_posix_process",
                        lambda *_a, **_k: _process_result())
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: verified_result(host.request, files_changed=()))
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="coding-worker-receipt-unconfirmed"):
        host._invoke_native(
            host.request, host.invocation.native_invocation,
            SimpleNamespace(model="claude-test", socket_path="/tmp/not-used"),
            Session(),
        )
    # Review may already be durably queued; a subsequent owner-controlled
    # recovery must deduplicate by immutable request + lesson identity.
    assert calls == ["review"]
    assert receipts == {}


def test_native_receipt_is_durable_in_host_only_journal_and_conflicts_fail_closed(
    tmp_path, monkeypatch,
):
    """Exercise the real journal writer behind _invoke_native; never give it to the worker."""
    import os
    import re
    import stat
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
    from agent_os_execution_service.coding_worker_workspace import GitWorkspace, WorkerOutputReceipts
    from agent_os_execution_service import coding_worker_claude_scheduler_host as owner

    folder = tmp_path / "host-private-journal"
    folder.mkdir(mode=0o700)
    journal = FileTaskRequestJournal(str(folder), task_id="coding-worker-output")
    # No workspace files changed, so the host-owned receipt does not need
    # any Git file reads. Keep the exact required GitWorkspace type.
    host_workspace = object.__new__(GitWorkspace)
    # The protected host owns the real journal writer. It passes only the
    # serialized prompt and a sanitized process environment to the worker.
    receipts = WorkerOutputReceipts(journal, host_workspace)
    host, _, _ = _host(writer=receipts.write, reader=receipts.read)
    observed = verified_result(host.request, files_changed=(), result_sha_or_none=None)
    monkeypatch.setattr(owner, "run_bounded_posix_process",
                        lambda *_a, **_k: _process_result())
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: observed)

    result = host._invoke_native(host.request, host.invocation.native_invocation)
    slot = journal._worker_slot(host.request.request_id)
    path = folder / (slot + ".json")
    assert re.fullmatch(r"worker-[0-9a-f]{64}", slot)
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert path.stat().st_uid == os.geteuid()
    assert receipts.read(host.request) == result == observed
    assert journal.read_worker_output(host.request.request_id)["result"] == result.to_dict()

    # Lost writer acknowledgement must not duplicate or rewrite the entry.
    before = path.read_bytes()
    receipts.write(host.request, observed)
    assert path.read_bytes() == before

    changed = verified_result(host.request, files_changed=(),
                              result_sha_or_none=None, summary="different receipt")
    monkeypatch.setattr(owner, "normalize_claude_coding_worker_result",
                        lambda **_k: changed)
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="coding-worker-receipt-unconfirmed"):
        host._invoke_native(host.request, host.invocation.native_invocation)
    assert path.read_bytes() == before
    assert receipts.read(host.request) == observed
