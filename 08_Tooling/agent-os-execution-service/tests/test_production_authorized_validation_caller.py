"""Bounded caller coverage for Issue #1929."""
from __future__ import annotations

import inspect

import pytest
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
EXEC_SERVICE_SRC = REPOSITORY_ROOT / "08_Tooling/agent-os-execution-service/src"
SCHEDULER_SRC = REPOSITORY_ROOT / "08_Tooling/workflow-scheduler/src"
for path in (REPOSITORY_ROOT, EXEC_SERVICE_SRC, SCHEDULER_SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from agent_os_execution_service import production_authorized_validation_caller as caller  # noqa: E402


def test_caller_reuses_existing_owners_and_delegates_once() -> None:
    source = inspect.getsource(caller.run_production_authorized_validation)
    assert source.count("run_production_authorized_validation_with_source_capture(") == 1
    assert "reconstruct_authorized_validation_lifecycle_request(payload)" in source
    assert "pilot_reconstruction_evidence(request)" in source
    assert "reacquire_execution_authorization(" in source
    assert "prepare_current_candidate_approval(" in source
    assert "runtime.verify(pilot)" in source


def test_caller_requires_vnext_and_current_authorization_before_delegation() -> None:
    source = inspect.getsource(caller.run_production_authorized_validation)
    assert "AUTHORIZED_VALIDATION_VNEXT_SCHEMA_VERSION" in source
    assert "ExecutionAuthorizationSourceStatus.CURRENT" in source
    assert "expected_authorization_id=request.execution_authorization.authorization_id" in source
    assert "authorization.evidence != request.execution_authorization" in source


def test_caller_adds_no_new_execution_or_persistence_system() -> None:
    source = inspect.getsource(caller)
    forbidden = (
        "subprocess.run(",
        "sqlite3",
        "requests.",
        "urllib",
        "publish_authorized_validation_handoff(",
        "append_pre_publication_evidence(",
        "acquire_lease",
        "release_lease",
        "Scheduler(",
    )
    for token in forbidden:
        assert token not in source


def test_complete_pilot_input_is_not_serialized_or_persisted() -> None:
    source = inspect.getsource(caller)
    assert "serialize_single_issue" not in source
    assert "persist_single_issue" not in source
    assert "json.dump" not in source
    assert "json.dumps" not in source


def test_all_host_entrypoints_share_candidate_preparation() -> None:
    from agent_os_execution_service import production_handoff_publication as publication
    from agent_os_execution_service import first_publication_host_observation as observation

    assert caller.prepare_current_candidate_packet is publication.prepare_current_candidate_packet
    assert publication._prepare_current_candidate_packet is publication.prepare_current_candidate_packet
    assert observation.prepare_current_candidate_packet is publication.prepare_current_candidate_packet
    assert inspect.getsource(publication.prepare_current_candidate_packet).count("prepare_candidate_packet(") == 1
    assert "prepare_current_candidate_approval(" in inspect.getsource(observation.activate_first_publication_from_host)
    assert "prepare_current_candidate_approval(" in inspect.getsource(caller.run_production_authorized_validation)
    assert inspect.getsource(publication.prepare_current_candidate_approval).count("prepare_current_candidate_packet(") == 1


def test_shared_candidate_rebuild_forwards_exact_canonical_inputs(monkeypatch) -> None:
    from types import SimpleNamespace
    from agent_os_execution_service import production_handoff_publication as publication

    packet = SimpleNamespace(
        repository="Blummer92/agent-os", issue_number=3690,
        base_branch="main", invocation_id="invocation", evaluator_sha="a" * 40,
        external_build_sha="b" * 40,
    )
    issue_reader = object()
    repository_reader = object()
    observation = SimpleNamespace(base_sha="c" * 40)
    dependency = object()
    captured = {}

    def fake_dependencies(**kwargs):
        assert kwargs == {
            "issue_reader": issue_reader,
            "repository": packet.repository,
            "issue_number": packet.issue_number,
            "observed_at": "2026-12-07T05:00:00Z",
        }
        return dependency

    def fake_prepare(**kwargs):
        captured.update(kwargs)
        return "prepared"

    monkeypatch.setattr(publication, "post_approval_dependency_identity_evidence", fake_dependencies)
    monkeypatch.setattr(publication, "prepare_candidate_packet", fake_prepare)
    result = publication.prepare_current_candidate_packet(
        packet=packet, issue_reader=issue_reader, repository_reader=repository_reader,
        observation=observation, now="2026-12-07T05:00:00Z",
    )
    assert result == "prepared"
    assert captured == {
        "repository": packet.repository,
        "issue_number": packet.issue_number,
        "issue_reader": issue_reader,
        "repository_reader": repository_reader,
        "observed_at": "2026-12-07T05:00:00Z",
        "base_branch": packet.base_branch,
        "evaluated_repository_sha": observation.base_sha,
        "invocation_id": packet.invocation_id,
        "evaluator_sha": packet.evaluator_sha,
        "dependency_identity_evidence": dependency,
        "repository_observation": observation,
        "requested_phase": publication.CandidatePacketPhase.APPROVAL_READY,
        "external_build_sha": packet.external_build_sha,
        "compiler_evaluated_at": "2026-12-07T05:00:00Z",
    }


@pytest.mark.parametrize("entrypoint", ("publication", "validation", "first-publication"))
def test_public_caller_uses_canonical_approval_and_fails_closed(monkeypatch, entrypoint):
    """Executable caller mutants cannot bypass the shared current-evidence seam."""
    from pathlib import Path
    from types import SimpleNamespace as NS

    import pytest
    from agent_os_execution_service import production_handoff_publication as publication
    from agent_os_execution_service import first_publication_host_observation as first

    config = publication.ProductionHostConfiguration(
        checkpoint_store_root=Path("/tmp/ckr6-test-checkpoint"),
        repository_root=Path("/tmp/ckr6-test-repo"),
        workspace_parent=Path("/tmp/ckr6-test-workspace"),
        lease_directory=Path("/tmp/ckr6-test-lease"),
        delegated_parent_cgroup=None,
        repository_host="github.com",
    )
    packet = NS(
        repository="Blummer92/agent-os", issue_number=3690,
        invocation_id="invocation", candidate_sha="a" * 40, tested_sha="b" * 40,
    )
    observed = object()
    calls = []

    class Sentinel(ValueError):
        pass

    def current_approval(**kwargs):
        calls.append(kwargs)
        raise Sentinel("injected current-candidate rejection")

    def unexpected(*args, **kwargs):
        pytest.fail("downstream operation ran after a rejected candidate")

    if entrypoint == "validation":
        runtime = NS(
            required_environment_spec=object(), validation_plan_id="plan",
            validation_bundle_id="bundle", advisory_result_id="advisory",
            advisory_render_id="render", branch="branch",
            workspace_request_id="workspace",
        )
        request = NS(
            schema_version=caller.AUTHORIZED_VALIDATION_VNEXT_SCHEMA_VERSION,
            candidate_packet=packet,
            execution_packet_stage=NS(runtime_configuration=runtime),
            approval_stage=NS(decision_revision=object()),
        )
        monkeypatch.setattr(caller, "reconstruct_authorized_validation_lifecycle_request", lambda _: request)
        monkeypatch.setattr(caller, "pilot_reconstruction_evidence", lambda _: (object(), ()))
        monkeypatch.setattr(caller, "serialize_validation_evidence_bundle", lambda _: "{}")
        monkeypatch.setattr(caller, "_rebuild_advisory", lambda *a: object())
        monkeypatch.setattr(caller, "LiveRepositoryEvidenceReader", lambda **kw: object())
        monkeypatch.setattr(caller, "_repository_observation", lambda **kw: observed)
        monkeypatch.setattr(caller, "LiveIssueReader", lambda x: object())
        monkeypatch.setattr(caller, "prepare_current_candidate_approval", current_approval)
        monkeypatch.setattr(caller, "run_production_authorized_validation_with_source_capture", unexpected)
        with pytest.raises(caller.ProductionAuthorizedValidationCallerError) as exc:
            caller.run_production_authorized_validation(
                object(), cancelled=lambda *a: False, configuration=config,
                evaluated_at="2026-12-08T00:00:00Z", transport=object(),
                run_verifier=lambda *a: "",
            )
    elif entrypoint == "publication":
        capsule = NS(
            candidate_packet=packet, checkpoint_id="checkpoint",
            required_environment_spec=NS(required_environment_id="environment"),
            validation_bundle_json="{}", validation_plan_id="plan",
        )
        route = NS(
            selected_route=publication.ExecutorRoute.CHATGPT_GOVERNED_RUNNER,
            requested_operation=publication.PRE_PR_DEVELOPER_LOOP_OPERATION,
            repository=packet.repository,
            issue_or_handoff_identity=f"issue:{packet.issue_number}",
            checkpoint_id_or_none="checkpoint",
            resume_plan_id_or_none="plan",
            authorization_id_or_none="authorization",
            environment_health_evidence_id_or_none="health",
        )
        checkpoint = NS(
            checkpoint_id="checkpoint", repository=packet.repository,
            issue_number=packet.issue_number, invocation_id=packet.invocation_id,
            source_sha=packet.candidate_sha, tested_sha=packet.tested_sha,
        )
        readiness = NS(
            required_environment_id="environment", source_sha=packet.candidate_sha,
            is_current=lambda now: True, environment_health_evidence_id="health",
        )
        monkeypatch.setattr(publication, "load_pre_publication_evidence", lambda *a: capsule)
        monkeypatch.setattr(publication, "load_route_decision", lambda *a: route)
        monkeypatch.setattr(publication, "load_checkpoint_by_id", lambda *a: checkpoint)
        monkeypatch.setattr(publication, "load_resume_plan", lambda *a: object())
        monkeypatch.setattr(publication, "load_dependency_readiness", lambda *a: readiness)
        monkeypatch.setattr(publication, "_bundle_payload", lambda *a: {})
        monkeypatch.setattr(publication, "_rebuild_advisory", lambda *a: object())
        monkeypatch.setattr(publication, "LiveRepositoryEvidenceReader", lambda **kw: object())
        monkeypatch.setattr(publication, "_repository_observation", lambda **kw: observed)
        monkeypatch.setattr(publication, "LiveIssueReader", lambda x: object())
        monkeypatch.setattr(publication, "prepare_current_candidate_approval", current_approval)
        monkeypatch.setattr(publication, "publish_authorized_validation_handoff", unexpected)
        identity = publication.ProductionHandoffPublicationIdentity(
            capsule_id="pre-publication-evidence:" + "a" * 64,
            route_decision_id="executor-route-decision:" + "b" * 64,
            dependency_readiness_id="dependency-readiness:" + "c" * 64,
        )
        with pytest.raises(publication.ProductionHandoffPublicationError) as exc:
            publication.publish_production_handoff(
                identity, configuration=config, evaluated_at="2026-12-08T00:00:00Z",
                transport=object(), run_verifier=lambda *a: "",
            )
    else:
        capsule = NS(
            candidate_packet=packet, validation_bundle_json="{}",
            required_environment_spec=NS(required_environment_id="environment"),
            validation_plan_id="plan",
        )
        transport = NS(get_issue=lambda *a: NS(item={"state": "open", "body": ""}))
        monkeypatch.setattr(first, "load_source_pre_publication_evidence", lambda *a: capsule)
        monkeypatch.setattr(first, "_select_dependency_readiness", lambda *a, **kw: object())
        monkeypatch.setattr(first, "_bundle_payload", lambda *a: {})
        monkeypatch.setattr(first, "_rebuild_advisory", lambda *a: object())
        monkeypatch.setattr(first, "LiveRepositoryEvidenceReader", lambda **kw: object())
        monkeypatch.setattr(first, "_repository_observation", lambda **kw: observed)
        monkeypatch.setattr(first, "LiveIssueReader", lambda x: object())
        monkeypatch.setattr(first, "prepare_current_candidate_approval", current_approval)
        monkeypatch.setattr(first, "activate_first_publication_source", unexpected)
        identity = first.FirstPublicationActivationIdentity(
            source_capsule_id="pre-publication-evidence:" + "a" * 64,
        )
        with pytest.raises(first.FirstPublicationHostObservationError) as exc:
            first.activate_first_publication_from_host(
                identity, configuration=config, evaluated_at="2026-12-08T00:00:00Z",
                transport=transport, run_verifier=lambda *a: "",
            )

    assert len(calls) == 1
    assert calls[0]["packet"] is packet
    assert calls[0]["observation"] is observed
    assert calls[0]["now"] == "2026-12-08T00:00:00Z"
    assert isinstance(exc.value.__cause__, Sentinel)


def test_current_approval_uses_exact_canonical_preparation_and_blocks_error(monkeypatch):
    import pytest
    from agent_os_execution_service import production_handoff_publication as publication

    packet, capsule, reader, repository_reader, observation = (object() for _ in range(5))
    prepared = object()
    calls = []

    def prepare(**kwargs):
        calls.append(("prepare", kwargs))
        return prepared

    def rebuild(*args):
        calls.append(("rebuild", args))
        return ("approval", "proposal", "plan", "state")

    monkeypatch.setattr(publication, "prepare_current_candidate_packet", prepare)
    monkeypatch.setattr(publication, "_rebuild_approval", rebuild)
    result = publication.prepare_current_candidate_approval(
        packet=packet, capsule=capsule, issue_reader=reader,
        repository_reader=repository_reader, observation=observation, now="now",
        approval_rebuilder=rebuild,
    )
    assert result == ("approval", "proposal", "plan", "state")
    assert calls == [
        ("prepare", {
            "packet": packet, "issue_reader": reader,
            "repository_reader": repository_reader,
            "observation": observation, "now": "now",
        }),
        ("rebuild", (prepared, packet, capsule, "now", observation)),
    ]
    monkeypatch.setattr(publication, "prepare_current_candidate_packet", lambda **kw: (_ for _ in ()).throw(ValueError("stale")))
    calls.clear()
    with pytest.raises(ValueError, match="stale"):
        publication.prepare_current_candidate_approval(
            packet=packet, capsule=capsule, issue_reader=reader,
            repository_reader=repository_reader, observation=observation, now="now",
            approval_rebuilder=rebuild,
        )
    assert not calls


@pytest.mark.parametrize(("complete", "fingerprint", "command_id", "admitted"), [
    (True, "fingerprint", "command", True),
    (False, "fingerprint", "command", False),
    (True, None, "command", False),
    (True, "fingerprint", None, False),
])
def test_preauthorization_completion_gate_preserves_rejection(
    complete, fingerprint, command_id, admitted,
):
    from types import SimpleNamespace
    import pytest
    from agent_os_execution_service import production_handoff_publication as publication

    stage = SimpleNamespace(
        packet_complete=complete, request_fingerprint=fingerprint,
        command_plan_id=command_id,
    )
    if admitted:
        assert publication.require_complete_preauthorization(
            stage, publication.ProductionHandoffPublicationError
        ) is None
    else:
        with pytest.raises(publication.ProductionHandoffPublicationError, match="execution-packet-incomplete"):
            publication.require_complete_preauthorization(
                stage, publication.ProductionHandoffPublicationError
            )


@pytest.mark.parametrize("entrypoint", ("publication", "validation", "first-publication"))
def test_shared_host_runtime_inputs_keep_entrypoint_error_and_factory_order(entrypoint):
    from types import SimpleNamespace
    from agent_os_execution_service.production_host_bootstrap import (
        ProductionHostConfiguration,
        resolve_host_runtime_inputs,
    )
    from agent_os_execution_service.production_handoff_publication import ProductionHandoffPublicationError
    from agent_os_execution_service.production_authorized_validation_caller import ProductionAuthorizedValidationCallerError
    from agent_os_execution_service.first_publication_host_observation import FirstPublicationHostObservationError

    errors = {
        "publication": ProductionHandoffPublicationError,
        "validation": ProductionAuthorizedValidationCallerError,
        "first-publication": FirstPublicationHostObservationError,
    }
    error_type = errors[entrypoint]
    config = ProductionHostConfiguration(
        checkpoint_store_root=Path("/tmp/test-checkpoint"),
        repository_root=Path("/tmp/test-repository"),
        workspace_parent=Path("/tmp/test-workspace"),
        lease_directory=Path("/tmp/test-lease"),
        delegated_parent_cgroup=None,
        repository_host="github.com",
    )
    calls = []
    transport = object()
    verifier = object()

    def factory(label, value):
        def build():
            calls.append(label)
            return value
        return build

    values = dict(
        configuration=None,
        evaluated_at=None,
        transport=None,
        run_verifier=None,
        error_type=error_type,
        configuration_loader=factory("config", config),
        clock=factory("clock", "2026-12-09T17:00:00Z"),
        transport_factory=factory("transport", transport),
        verifier_factory=factory("verifier", verifier),
    )
    assert resolve_host_runtime_inputs(**values) == (
        config, "2026-12-09T17:00:00Z", transport, verifier
    )
    assert calls == ["config", "clock", "transport", "verifier"]
    calls.clear()
    assert resolve_host_runtime_inputs(
        **{**values, "configuration": config, "evaluated_at": "2026-12-09T17:00:00Z",
           "transport": transport, "run_verifier": verifier}
    ) == (config, "2026-12-09T17:00:00Z", transport, verifier)
    assert calls == []
    calls.clear()
    with pytest.raises(error_type, match="host-configuration-malformed"):
        resolve_host_runtime_inputs(
            **{**values, "configuration": object()}
        )
    assert calls == []
    with pytest.raises((TypeError, ValueError)):
        resolve_host_runtime_inputs(
            **{**values, "evaluated_at": "invalid-date"}
        )
    assert calls == ["config"]
