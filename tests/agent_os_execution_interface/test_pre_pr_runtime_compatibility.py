from __future__ import annotations

from dataclasses import replace

import pytest

from agent_os_execution_service.executor_routing import (
    ExecutorCapability,
    ExecutorRoute,
    ExecutorRouteReason,
    select_executor_route,
)
from scripts.agent_os_execution_capabilities.dependencies import (
    DependencyArtifactIdentity,
    DependencyCacheState,
    DependencyEcosystem,
    DependencyInstallMode,
    DependencyPreparationStatus,
    DependencyReadinessEvidence,
    ReproducibilityLevel,
    RequiredEnvironmentSpec,
)
from scripts.agent_os_execution_interface.pre_pr_runtime_compatibility import (
    project_pre_pr_runtime_capabilities,
)

SHA256 = "a" * 64
HEAD = "b" * 40
NOW = "2026-08-19T05:30:00Z"


def artifact(path: str) -> DependencyArtifactIdentity:
    return DependencyArtifactIdentity(relative_path=path, sha256=SHA256)


def spec(*, ecosystem: DependencyEcosystem = DependencyEcosystem.NODE_NPM) -> RequiredEnvironmentSpec:
    manifest = "package.json" if ecosystem is DependencyEcosystem.NODE_NPM else "requirements-dev.txt"
    return RequiredEnvironmentSpec(
        ecosystem=ecosystem,
        package_root=".",
        runtime_requirement=">=22.12 <25" if ecosystem is DependencyEcosystem.NODE_NPM else ">=3.11",
        dependency_manifest_identity=artifact(manifest),
        lock_or_constraints_identity=artifact("package-lock.json") if ecosystem is DependencyEcosystem.NODE_NPM else None,
        install_mode=DependencyInstallMode.NORMAL,
        approved_source_identity=(
            "registry.npmjs.org"
            if ecosystem is DependencyEcosystem.NODE_NPM
            else "pypi.org/simple"
        ),
        required_validation_command_ids=("focused-tests",),
    )


def readiness(
    environment: RequiredEnvironmentSpec,
    *,
    status: DependencyPreparationStatus = DependencyPreparationStatus.READY,
    execution_surface_id: str = "surface:runner",
    observed_at: str = "2026-08-19T05:00:00Z",
    expires_at: str = "2026-08-19T06:00:00Z",
) -> DependencyReadinessEvidence:
    return DependencyReadinessEvidence(
        execution_surface_id=execution_surface_id,
        workspace_identity="workspace:1278",
        source_sha=HEAD,
        required_environment_id=environment.required_environment_id,
        package_root=environment.package_root,
        ecosystem=environment.ecosystem,
        runtime_version="22.18.0" if environment.ecosystem is DependencyEcosystem.NODE_NPM else "3.12.1",
        package_manager_version="10.9.3" if environment.ecosystem is DependencyEcosystem.NODE_NPM else "24.0",
        declared_dependency_identity=SHA256,
        lock_or_constraints_identity=(
            environment.lock_or_constraints_identity.sha256
            if environment.lock_or_constraints_identity is not None else None
        ),
        install_mode=environment.install_mode,
        source_or_registry_identity=environment.approved_source_identity,
        cache_state=(
            DependencyCacheState.CURRENT_COMPLETE
            if status is DependencyPreparationStatus.READY
            else DependencyCacheState.INCOMPLETE
        ),
        preparation_status=status,
        resolved_dependency_identity=(
            "resolved:1278" if status is DependencyPreparationStatus.READY else None
        ),
        environment_health_evidence_id="sha256:" + "c" * 64,
        observed_at=observed_at,
        expires_at=expires_at,
        reproducibility_level=(
            ReproducibilityLevel.LOCKED if environment.lock_or_constraints_identity is not None
            else ReproducibilityLevel.RESOLVED
        ),
        reason_codes=() if status is DependencyPreparationStatus.READY else ("dependency.cache-incomplete",),
    )


def route(projection, *, runner_caps=None, runner_available=True):
    capabilities = projection.required_capabilities if runner_caps is None else runner_caps
    return select_executor_route(
        repository="Blummer92/agent-os",
        issue_or_handoff_identity="issue:1278",
        requested_operation="pre-pr-developer-loop",
        required_capabilities=projection.required_capabilities,
        governed_runner_capabilities=capabilities,
        governed_runner_available=runner_available,
        external_fallback_available=False,
        external_fallback_explicitly_permitted=False,
        created_at="2026-08-19T05:30:00Z",
        expires_at="2026-08-19T06:30:00Z",
        invalidation_conditions=("environment-changed",),
        execution_service_request_fingerprint_or_none="execution-request:1278",
        validation_command_plan_id_or_none="command-plan:1278",
        operating_mode_decision_id_or_none="operating-mode:1278",
        executable_lane_selection_id_or_none="lane-selection:1278",
        environment_profile_id_or_none=(
            "environment-profile:1278" if runner_available else None
        ),
        environment_health_evidence_id_or_none=(
            projection.environment_health_evidence_id if runner_available else None
        ),
        workflow_runtime_identity_or_none=("workflow-runtime:1278" if runner_available else None),
        evidence_stale=projection.evidence_stale,
        evidence_contradictory=projection.evidence_contradictory,
    )


def test_ready_node_developer_loop_requires_governed_runtime_capabilities() -> None:
    environment = spec()
    projection = project_pre_pr_runtime_capabilities(
        required_environment=environment,
        dependency_readiness=readiness(environment),
        evaluated_at=NOW,
    )
    assert set(projection.required_capabilities) >= {
        ExecutorCapability.CHECKOUT,
        ExecutorCapability.ISOLATED_WORKTREE,
        ExecutorCapability.PROCESS_EXECUTION,
        ExecutorCapability.RUNTIME_INSPECTION,
        ExecutorCapability.TEST_EXECUTION,
        ExecutorCapability.EXACT_HEAD_VALIDATION,
    }
    assert route(projection).selected_route is ExecutorRoute.CHATGPT_GOVERNED_RUNNER


def test_1280_connector_read_write_is_not_runtime_compatibility() -> None:
    environment = spec()
    projection = project_pre_pr_runtime_capabilities(
        required_environment=environment,
        dependency_readiness=readiness(environment),
        evaluated_at=NOW,
    )
    result = route(projection, runner_caps=())
    assert result.selected_route is ExecutorRoute.HUMAN_DECISION_REQUIRED
    assert ExecutorRouteReason.GOVERNED_RUNNER_MISSING_REQUIRED_CAPABILITY in result.route_reasons
    assert ExecutorRouteReason.NO_CAPABLE_APPROVED_ROUTE in result.route_reasons
    assert result.selected_route is not ExecutorRoute.CHATGPT_CONNECTOR_NATIVE


def test_preparation_required_adds_dependency_installation_capability() -> None:
    environment = spec()
    projection = project_pre_pr_runtime_capabilities(
        required_environment=environment,
        dependency_readiness=readiness(
            environment, status=DependencyPreparationStatus.PREPARATION_REQUIRED
        ),
        evaluated_at=NOW,
    )
    assert ExecutorCapability.DEPENDENCY_INSTALLATION in projection.required_capabilities
    assert projection.dependency_preparation_status is DependencyPreparationStatus.PREPARATION_REQUIRED


def test_stale_readiness_fails_closed_without_usable_capabilities() -> None:
    environment = spec()
    with pytest.raises(ValueError, match=r"^dependency\.environment-stale$"):
        project_pre_pr_runtime_capabilities(
            required_environment=environment,
            dependency_readiness=readiness(
                environment,
                observed_at="2026-08-19T03:00:00Z",
                expires_at="2026-08-19T04:00:00Z",
            ),
            evaluated_at=NOW,
        )


def test_python_capable_runner_uses_same_projection_without_new_route() -> None:
    environment = spec(ecosystem=DependencyEcosystem.PYTHON_PIP)
    projection = project_pre_pr_runtime_capabilities(
        required_environment=environment,
        dependency_readiness=readiness(environment),
        evaluated_at=NOW,
    )
    assert route(projection).selected_route is ExecutorRoute.CHATGPT_GOVERNED_RUNNER


def test_projection_creates_no_authority_or_side_effects() -> None:
    environment = spec()
    projection = project_pre_pr_runtime_capabilities(
        required_environment=environment,
        dependency_readiness=readiness(environment),
        evaluated_at=NOW,
    )
    assert projection.execution_authorized is False
    assert projection.github_writes_authorized is False
    assert projection.external_writes_authorized is False
    assert projection.merge_authorized is False
    assert projection.side_effects_performed is False


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("required_environment_id", "required-environment:" + "d" * 64, "dependency.required-environment-mismatch"),
        ("package_root", "other", "dependency.package-root-mismatch"),
        ("ecosystem", DependencyEcosystem.PYTHON_PIP, "dependency.ecosystem-mismatch"),
        ("install_mode", DependencyInstallMode.QUALIFICATION_ONLY, "dependency.install-mode-mismatch"),
        ("declared_dependency_identity", "f" * 64, "dependency.manifest-drift"),
        ("lock_or_constraints_identity", None, "dependency.lock-mismatch"),
        ("source_or_registry_identity", "other.invalid", "dependency.package-source-drift"),
        ("runtime_version", "22.11.99", "runtime.incompatible"),
        ("runtime_version", "25.0.0", "runtime.incompatible"),
    ],
)
def test_projection_refuses_single_readiness_binding_change(field, value, reason) -> None:
    environment = spec()
    valid = readiness(environment)
    assert project_pre_pr_runtime_capabilities(
        required_environment=environment, dependency_readiness=valid, evaluated_at=NOW,
    ).required_environment_id == environment.required_environment_id
    changed = replace(valid, dependency_readiness_evidence_id="", **{field: value})
    assert changed.dependency_readiness_evidence_id != valid.dependency_readiness_evidence_id
    with pytest.raises(ValueError) as refusal:
        project_pre_pr_runtime_capabilities(
            required_environment=environment, dependency_readiness=changed, evaluated_at=NOW,
        )
    assert str(refusal.value) == reason


@pytest.mark.parametrize(
    ("evaluation", "reason"),
    [
        ("2026-08-19T04:59:59Z", "dependency.readiness-observed-in-future"),
        ("2026-08-19T06:00:00Z", "dependency.environment-stale"),
        ("2026-08-19 05:30:00+00:00", "dependency.evaluation-time-not-canonical"),
    ],
)
def test_projection_refuses_noncurrent_or_noncanonical_evaluation(evaluation, reason) -> None:
    environment = spec()
    with pytest.raises(ValueError) as refusal:
        project_pre_pr_runtime_capabilities(
            required_environment=environment,
            dependency_readiness=readiness(environment),
            evaluated_at=evaluation,
        )
    assert str(refusal.value) == reason


@pytest.mark.parametrize(
    "status",
    [DependencyPreparationStatus.BLOCKED, DependencyPreparationStatus.FAILED, DependencyPreparationStatus.SOURCE_UPDATE_REQUIRED],
)
def test_projection_refuses_nonrunnable_preparation_status(status) -> None:
    environment = spec()
    with pytest.raises(ValueError) as refusal:
        project_pre_pr_runtime_capabilities(
            required_environment=environment,
            dependency_readiness=readiness(environment, status=status),
            evaluated_at=NOW,
        )
    assert str(refusal.value) == f"dependency.readiness-{status.value}"


@pytest.mark.parametrize(
    ("capability", "reason"),
    [
        (ExecutorCapability.GITHUB_API_WRITE, "dependency.non-validation-capability"),
        (ExecutorCapability.DEPENDENCY_INSTALLATION, "dependency.installation-capability-mismatch"),
    ],
)
def test_projection_does_not_inherit_wrong_capability(capability, reason) -> None:
    environment = spec()
    with pytest.raises(ValueError) as refusal:
        project_pre_pr_runtime_capabilities(
            required_environment=environment,
            dependency_readiness=readiness(environment),
            evaluated_at=NOW,
            base_required_capabilities=(capability,),
        )
    assert str(refusal.value) == reason


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"required_capabilities": ()}, "dependency.mandatory-runtime-capabilities-missing"),
        ({"required_environment_id": "required-environment:not-a-digest"}, "required_environment_id must be required-environment:<64-lowercase-hex>"),
        ({"evidence_stale": True}, "dependency.unusable-projection-capabilities"),
        ({"evidence_contradictory": True}, "dependency.unusable-projection-capabilities"),
        ({"dependency_preparation_status": DependencyPreparationStatus.BLOCKED}, "dependency.readiness-status-contradictory"),
        ({"dependency_preparation_status": DependencyPreparationStatus.PREPARATION_REQUIRED}, "dependency.installation-capability-mismatch"),
    ],
)
def test_direct_projection_enforces_its_redundant_fields(changes, reason) -> None:
    environment = spec()
    valid = project_pre_pr_runtime_capabilities(
        required_environment=environment, dependency_readiness=readiness(environment), evaluated_at=NOW,
    )
    with pytest.raises(ValueError) as refusal:
        replace(valid, **changes)
    assert str(refusal.value) == reason
