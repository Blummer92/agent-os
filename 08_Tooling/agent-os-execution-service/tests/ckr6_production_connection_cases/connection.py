"""Connection installation, bound ports and publication configuration.

Collected through test_ckr6_production_connection_runtime.py.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _protected_coding_fixture,
    _terminal_lines,
    _qa_reader_with,
    _qa_attest_ports,
    _delivery,
    _selection,
    _expected,
    _settled,
    _lesson_evidence,
    _install_connection_subject,
)


def test_a_connection_needs_its_exact_typed_parts(connected):
    run = connected()
    for changes in ({"workspace": object()}, {"output_journal": object()}, {"lesson_reader": lambda _: ()},
                    {"scheduler_claim": {**run.claim, "request_id": "other"}},
                    {"worker_request": object()}):
        with pytest.raises(ConnectionInvalid):
            run.connection(**changes)


def test_a_missing_publication_binding_is_a_configuration_error(connected):
    run = connected()
    run.code_at_a()
    run.load_result_publication = lambda _service: object()
    module = Path(protected_host._HOST_BINDINGS_FILE)
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-bindings-invalid")
    module.write_text("pass\n")
    # Changed bindings identity fails closed; the new file is never executed.
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-unavailable")
    module.chmod(0o666)
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-unavailable")
    assert run.git.writes == []


def test_the_git_client_never_retries_a_write_by_itself():
    client = git_objects("token").client
    assert client.requester._Requester__retry is None
    with pytest.raises(ConnectionInvalid):
        git_objects("")


def test_qa_dispatch_with_pr_modified_workflow_file_never_reaches_signer(connected):
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    run.qa["workflow_tampered"] = True
    assert run.deliver_signed_qa()[0] == 1
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    assert run.staged() == {}


def test_a_previously_signed_qa_record_is_refused_if_pr_workflow_later_changes(connected):
    """The CKR5 reader must recheck workflow provenance, not just stored HMAC.

    A valid signed record is accepted while the live workflow matches the
    protected main copy. After PR source drift, the exact same record cannot
    be reused as an independently verified lesson finding.
    """
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The real completion path re-installs its independently authenticated
    # reader after the signer has durably recorded this exact QA event.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    # QA is bound to the original owner-approved assignment, not the
    # Scheduler child claim used to launch a coding worker.
    task_id = run.world.host.assignment(REPO, PR).task_id
    before = run.read_qa(task_id)
    assert before is not None and before.qa_verdict == "pass"

    # No record, grant or HMAC changes; only the PR-selected workflow differs.
    run.qa["workflow_tampered"] = True
    assert run.read_qa(task_id) is None
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    # A later untrusted source does not mutate the already-staged event.
    assert len(run.staged()) == 1


def test_a_previously_signed_qa_record_is_refused_without_proven_dispatch(connected):
    """A signed record from a different event topology is not reusable."""
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The real completion path re-installs its independently authenticated
    # reader after the signer has durably recorded this exact QA event.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    # QA is bound to the original owner-approved assignment, not the
    # Scheduler child claim used to launch a coding worker.
    task_id = run.world.host.assignment(REPO, PR).task_id
    assert run.read_qa(task_id) is not None

    run.qa["run"]["event"] = "pull_request_target"
    assert run.read_qa(task_id) is None
    # A later untrusted source does not mutate the already-staged event.
    assert len(run.staged()) == 1


def test_repair_connection_installs_existing_ci_callback_without_normal_launch(monkeypatch):
    """The protected REPAIR assignment must reach the original CI host callback.

    This is a local composition test, not an owner approval or a real Claude
    launch. The autonomous head-success callback may never run a REPAIR task.
    """
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production import autonomous_service

    conn = _install_connection_subject(CodingWorkerOperation.REPAIR)
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost
    from agent_os_execution_service.ckr6_production.factory import ProductionCkr6Service
    # Only the host's type and existing protected runner port are relevant
    # to this install-level test. No worker is launched and no authorization
    # is synthesized.
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = lambda *_: "pass"
    current = {}
    installed = {}
    woken = []
    fake_callback = lambda *_: woken.append(True) or True

    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    monkeypatch.setattr(continuation, "scheduler_claim_guard",
                        lambda **_: lambda *_: True)
    monkeypatch.setattr(continuation, "AssignmentCompletion",
                        lambda **_: object())
    monkeypatch.setattr(autonomous_service, "bind_ci_debugging_callback",
                        lambda value, **_: (current.update(host=value) or fake_callback))
    monkeypatch.setattr(continuation, "run_verified_head_coding_stage",
                        lambda **_: pytest.fail("repair must not launch on green head"))
    service = SimpleNamespace(install_continuation=lambda **kwargs: installed.update(kwargs))
    host._service = object.__new__(ProductionCkr6Service)
    conn.install(
        service, trusted_coder_host=host,
        read_verified_qa=lambda *_: None, read_transport=object(),
        git_reader=object(), audit_log=object(),
    )
    assert current["host"] is host
    # The callback only ever wakes the host for the run the owner confirmed:
    # with no confirmed attempt, or no live repair task, nothing is posted.
    conn._repository = SimpleNamespace(get_task=lambda _: None)
    assert installed["on_verified_ci_failure"](object(), 4374, "9001") is False and woken == []
    assert installed["on_verified_head"](SimpleNamespace(head_sha="a" * 40)) is False


def test_implementation_connection_retains_original_head_callback(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation

    lesson_tasks = []
    conn = _install_connection_subject(
        CodingWorkerOperation.IMPLEMENT,
        worker=SimpleNamespace(
            trusted_scheduler_ports=lambda _, *, lesson_task: lesson_tasks.append(lesson_task) or {}),
    )
    installed = {}
    invoked = []
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    monkeypatch.setattr(continuation, "scheduler_claim_guard",
                        lambda **_: lambda *_: True)
    monkeypatch.setattr(continuation, "AssignmentCompletion", lambda **_: object())
    monkeypatch.setattr(continuation, "run_verified_head_coding_stage",
                        lambda **kwargs: (invoked.append(kwargs) or SimpleNamespace(status="pass")))
    service = SimpleNamespace(install_continuation=lambda **kwargs: installed.update(kwargs))
    conn.install(
        service, trusted_coder_host=object(), read_verified_qa=lambda *_: None,
        read_transport=object(), git_reader=object(), audit_log=object(),
    )
    assert installed["on_verified_ci_failure"] is None
    assert installed["on_verified_head"](SimpleNamespace(head_sha="a" * 40)) is True
    assert len(invoked) == 1 and callable(lesson_tasks[0])


def test_repair_connection_refuses_missing_owner_installed_runner(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost

    conn = _install_connection_subject(CodingWorkerOperation.REPAIR)
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = None
    with pytest.raises(ConnectionInvalid, match="ckr6-repair-runner-not-installed"):
        conn.install(
            SimpleNamespace(install_continuation=lambda **_: pytest.fail("cannot install")),
            trusted_coder_host=host, read_verified_qa=lambda *_: None,
            read_transport=object(), git_reader=object(), audit_log=object(),
        )


def test_repair_connection_rejects_coder_host_for_other_service(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost

    conn = _install_connection_subject(CodingWorkerOperation.REPAIR)
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = lambda *_: "pass"
    host._service = object()
    with pytest.raises(ConnectionInvalid, match="ckr6-repair-host-service-mismatch"):
        conn.install(
            SimpleNamespace(install_continuation=lambda **_: pytest.fail("cannot install")),
            trusted_coder_host=host, read_verified_qa=lambda *_: None,
            read_transport=object(), git_reader=object(), audit_log=object(),
        )


def test_repair_publish_command_composes_independent_failure_reader(monkeypatch):
    """A new publisher process uses the verified head, not the coder's cache."""
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production import ci_failure_source
    from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from _scheduler_coding_worker_fixtures import worker_request
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    request = replace(worker_request(), operation=CodingWorkerOperation.REPAIR,
                      normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
                      request_id="")
    owner_metadata = TrustedTaskMetadata(
        task_id=request.task_id, repository=request.repository,
        linked_issue_numbers=(4267,), task_reference="Original owner-approved repair task",
    )
    reads = []
    sentinel = object()
    def verified(self, service, *, pr_number, task_metadata):
        reads.append(("verify", service, pr_number, task_metadata, self._transport))
        return lambda _: sentinel

    monkeypatch.setattr(ci_failure_source.TrustedCIFailureSource,
                        "bind_publisher_reader", verified)
    published = []
    conn = SimpleNamespace(_request=request, _claim={"pr_number": 4374},
                           repair_metadata=lambda _service: owner_metadata)
    def publish(service, **kwargs):
        published.append((service, kwargs))
        assert kwargs["read_verified_failed_attempt"]("ci-9001-attempt-1") is sentinel
        return "result-published"
    conn.publish = publish
    owner_grant = lambda: None
    monkeypatch.setattr(protected_host, "_load_protected_host",
                        lambda: SimpleNamespace(
                            load_result_publication=lambda _: ResultPublication(
                                conn, owner_grant)))
    monkeypatch.setattr(cli, "_read_transport", lambda _env: object())
    monkeypatch.setattr(cli, "git_objects", lambda token: ("git", token))
    service = object.__new__(Ckr6AutonomyService)
    service._transport = object()
    assert cli._publish_result({"AGENT_OS_CKR6_PUBLISH_TOKEN": "separate-token"}, service) == 0
    assert reads == [("verify", service, 4374, owner_metadata, service._transport)]
    assert len(published) == 1
    assert published[0][1]["current_publish_grant"] is owner_grant


def test_repair_publish_command_refuses_untrusted_current_attempt_reader(monkeypatch):
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production import ci_failure_source
    from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from _scheduler_coding_worker_fixtures import worker_request

    request = replace(worker_request(), operation=CodingWorkerOperation.REPAIR,
                      normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
                      request_id="")
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
    owner_metadata = TrustedTaskMetadata(
        task_id=request.task_id, repository=request.repository,
        linked_issue_numbers=(4267,), task_reference="Original owner-approved repair task",
    )
    conn = SimpleNamespace(_request=request, _claim={"pr_number": 4374},
                           _metadata=owner_metadata,
                           publish=lambda *_a, **_k: pytest.fail("no publisher on reader error"))
    monkeypatch.setattr(protected_host, "_load_protected_host",
                        lambda: SimpleNamespace(
                            load_result_publication=lambda _: ResultPublication(
                                conn, lambda: None)))
    def unavailable(self, *args, **kwargs):
        raise ValueError("protected owner context unavailable")
    monkeypatch.setattr(ci_failure_source.TrustedCIFailureSource,
                        "bind_publisher_reader", unavailable)
    service = object.__new__(Ckr6AutonomyService)
    service._transport = object()
    with pytest.raises(cli.ConfigError, match="agent_os_ckr6_repair_publish-reader-unavailable"):
        cli._publish_result({"AGENT_OS_CKR6_PUBLISH_TOKEN": "separate-token"}, service)


__all__ = [
    "test_a_connection_needs_its_exact_typed_parts",
    "test_a_missing_publication_binding_is_a_configuration_error",
    "test_the_git_client_never_retries_a_write_by_itself",
    "test_qa_dispatch_with_pr_modified_workflow_file_never_reaches_signer",
    "test_a_previously_signed_qa_record_is_refused_if_pr_workflow_later_changes",
    "test_a_previously_signed_qa_record_is_refused_without_proven_dispatch",
    "test_repair_connection_installs_existing_ci_callback_without_normal_launch",
    "test_implementation_connection_retains_original_head_callback",
    "test_repair_connection_refuses_missing_owner_installed_runner",
    "test_repair_connection_rejects_coder_host_for_other_service",
    "test_repair_publish_command_composes_independent_failure_reader",
    "test_repair_publish_command_refuses_untrusted_current_attempt_reader",
]
