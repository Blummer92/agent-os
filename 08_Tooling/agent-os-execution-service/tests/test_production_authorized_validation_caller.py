"""Bounded caller coverage for Issue #1929."""
from __future__ import annotations

import inspect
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
