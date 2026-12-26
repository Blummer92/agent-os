"""Tests for the pure-local WSC5 single-issue execution orchestrator.

Every canonical input is built from the real published APIs (WSC4 approved
projection, IssuePlan current state, approval records, and the GEX validation
plan, evidence bundle, advisory evidence, and advisory render). Every adapter is
an in-memory fake: no network, no subprocess, no persistence, and no clock.
"""

from __future__ import annotations

import ast
import inspect
import sys
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCHEDULER_SRC = REPOSITORY_ROOT / "08_Tooling/workflow-scheduler/src"
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(SCHEDULER_SRC) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_SRC))

from scripts.agent_os_execution_capabilities import (  # noqa: E402
    CAPABILITY_EVIDENCE_SCHEMA_NAME,
    CAPABILITY_EVIDENCE_SCHEMA_VERSION,
    RepositoryEvidenceType,
    RepositoryIdentity,
    RepositoryStateEvidence,
    WorktreeState,
)
from scripts.agent_os_execution_capabilities.approved_projection import (  # noqa: E402
    GovernedProjectionEvidenceResult,
)
from scripts.agent_os_issue_acceptance import (  # noqa: E402
    ApprovalKind,
    ApprovalState,
    HandoffCohort,
    SchedulerPlanningHandoff,
    build_approval_candidate,
    build_approved_execution_projection,
    build_issueplan_current_state_evidence,
    compute_handoff_digest,
    evaluate_approval_applicability,
    record_approval_decision,
)
from scripts.agent_os_issue_acceptance.issueplan_scanner import (  # noqa: E402
    AdoptionClass,
    MetadataCandidate,
    ScanResult,
    SourceEnvelope,
)
from scripts.agent_os_remote_validation import (  # noqa: E402
    SuppliedCommandResult,
    evaluate_advisory_pre_pr_evidence,
    render_advisory_evidence,
)
from scripts.agent_os_remote_validation.evidence_bundle import (  # noqa: E402
    build_validation_evidence_bundle,
    validation_evidence_bundle_id,
)
from scripts.agent_os_remote_validation.models import ValidationPlan  # noqa: E402
from scripts.agent_os_remote_validation.selector import (  # noqa: E402
    compute_command_set_digest,
    validation_plan_id,
)
from workflow_scheduler.execution import single_issue_pilot as pilot_module  # noqa: E402
from workflow_scheduler.execution.single_issue_pilot import (  # noqa: E402
    STANDARD_EXECUTION_MODE,
    VALIDATION_ONLY_EXECUTION_MODE,
    PilotExecutionObservation,
    PilotExecutionRequest,
    PilotLeaseGrant,
    PilotLeaseReleaseObservation,
    PilotLeaseRequest,
    PilotLeaseTerminalRecord,
    PilotValidationObservation,
    PilotValidationRequest,
    SingleIssuePilotInput,
    SingleIssuePilotResult,
    WorkspaceCleanup,
    WorkspaceHandle,
    WorkspaceInspection,
    WorkspaceRequest,
    pilot_holder_identity,
    pilot_lease_identity,
    pilot_workspace_identity,
    run_single_issue_pilot,
    serialize_single_issue_pilot_result,
    single_issue_pilot_result_id,
)
from workflow_scheduler.planning import build_draft_task_proposals  # noqa: E402

ISSUE = 560
NODE_ID = f"issue-{ISSUE}"
REPOSITORY = "blummer92/agent-os"
BASE_BRANCH = "main"
BRANCH = "agent/560-wsc5-single-issue-pilot"
HEAD_SHA = "a" * 40
BASE_SHA = "b" * 40
EVALUATOR_SHA = "d" * 40
GRAPH_DIGEST = "1" * 64
PLANNING_DIGEST = "2" * 64
CONTRACT_DIGEST = "3" * 64
CREATED_AT = "2026-07-20T12:00:00Z"
APPROVED_AT = "2026-07-20T12:10:00Z"
PROJECTED_AT = "2026-07-20T12:20:00Z"
EXPIRES_AT = "2026-07-20T13:00:00Z"
INVOCATION_ID = "run-560"
WORKSPACE_REQUEST_ID = "workspace-560"
RUNNER_ID = "github-actions"
PULL_REQUEST = 561

TARGET_FILE = (
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/"
    "single_issue_pilot.py"
)
ALLOWED_FILES = (TARGET_FILE,)
FORBIDDEN_PATHS = (".github/workflows/**",)
REQUIRED_TESTS = (
    "python -m pytest 08_Tooling/workflow-scheduler/tests/test_single_issue_pilot.py -q",
)
CHANGED_PATHS = (TARGET_FILE,)


# --------------------------------------------------------------------------
# Canonical evidence fixtures (built once from the real published APIs)
# --------------------------------------------------------------------------


def _identity() -> RepositoryIdentity:
    return RepositoryIdentity(
        host="github.com",
        owner="blummer92",
        repository="agent-os",
        repository_id=1289370915,
        is_fork=False,
        default_branch="main",
    )


def _handoff() -> SchedulerPlanningHandoff:
    payload = {
        "contract_version": "0.2.0",
        "planning_result_version": "0.1.0",
        "evaluator_commit_sha": EVALUATOR_SHA,
        "repository": REPOSITORY,
        "base_branch": BASE_BRANCH,
        "evaluated_repository_sha": HEAD_SHA,
        "supplied_node_ids": [NODE_ID],
        "graph_digest": GRAPH_DIGEST,
        "planning_result_digest": PLANNING_DIGEST,
        "cohort_summaries": [
            {
                "node_ids": [NODE_ID],
                "classification": "parallel-candidate",
                "reason_codes": ["covered-no-deterministic-conflict"],
            }
        ],
        "planning_scope": "supplied-graph-only",
        "execution_authorized": False,
        "created_at": "2026-07-20T11:00:00Z",
        "handoff_digest": "0" * 64,
    }
    payload["handoff_digest"] = compute_handoff_digest(payload)
    return SchedulerPlanningHandoff(
        contract_version=payload["contract_version"],
        planning_result_version=payload["planning_result_version"],
        evaluator_commit_sha=payload["evaluator_commit_sha"],
        repository=payload["repository"],
        base_branch=payload["base_branch"],
        evaluated_repository_sha=payload["evaluated_repository_sha"],
        supplied_node_ids=tuple(payload["supplied_node_ids"]),
        graph_digest=payload["graph_digest"],
        planning_result_digest=payload["planning_result_digest"],
        cohort_summaries=tuple(
            HandoffCohort(**item) for item in payload["cohort_summaries"]
        ),
        created_at=payload["created_at"],
        handoff_digest=payload["handoff_digest"],
    )


def _issueplan(handoff: SchedulerPlanningHandoff, *, revision: str = "rev-1"):
    candidate = MetadataCandidate(
        1,
        "raw",
        {
            "profile_version": "issueplan-core/v1",
            "entity_id": NODE_ID,
            "revision": revision,
            "owner_agent": "Integration Manager",
            "required_files": [TARGET_FILE],
        },
    )
    scan = ScanResult(
        source_locator=f"github:Blummer92/agent-os#{ISSUE}",
        source_revision=revision,
        findings=(),
        adoption_class=AdoptionClass.STRICT_NATIVE,
        candidates=(candidate,),
        strict_valid=True,
        execution_authorized=False,
        evidence=("bounded=true",),
    )
    envelope = SourceEnvelope(
        source_locator=f"github:Blummer92/agent-os#{ISSUE}",
        source_revision=revision,
        content="issue body",
        retrieval_complete=True,
        pagination_complete=True,
        accessible=True,
        source_family="github-issue",
    )
    return build_issueplan_current_state_evidence(
        envelope,
        scan,
        observed_at="2026-07-20T11:30:00Z",
        freshness_boundary="main@3951c562",
        repository=handoff.repository,
        base_branch=handoff.base_branch,
        evaluated_repository_sha=handoff.evaluated_repository_sha,
        implementation_contract_fingerprint=CONTRACT_DIGEST,
        allowed_files=ALLOWED_FILES,
        forbidden_paths=FORBIDDEN_PATHS,
        required_tests=REQUIRED_TESTS,
        graph_reference=handoff.graph_digest,
        planning_result_reference=handoff.planning_result_digest,
        handoff_reference=handoff.handoff_digest,
        supplied_node_ids=handoff.supplied_node_ids,
    )


def _repository_state() -> RepositoryStateEvidence:
    return RepositoryStateEvidence(
        schema_name=CAPABILITY_EVIDENCE_SCHEMA_NAME,
        evidence_schema_version=CAPABILITY_EVIDENCE_SCHEMA_VERSION,
        producer_adapter="fixture-adapter",
        producer_adapter_version="1.0",
        correlation_id=NODE_ID,
        repository_identity=_identity(),
        base_ref=BASE_BRANCH,
        base_sha=BASE_SHA,
        head_ref=BRANCH,
        head_sha=HEAD_SHA,
        requested_ref=BRANCH,
        requested_sha=HEAD_SHA,
        observed_sha=HEAD_SHA,
        tested_sha=HEAD_SHA,
        pushed_sha=HEAD_SHA,
        proposed_pr_sha=HEAD_SHA,
        synthetic_merge_sha=None,
        external_build_sha=HEAD_SHA,
        evidence_type=RepositoryEvidenceType.BRANCH_HEAD,
        contract_fingerprint=CONTRACT_DIGEST,
        worktree_state=WorktreeState.CLEAN,
        worktree_reason_codes=(),
        observed_at="2026-07-20T11:45:00Z",
        freshness_boundary=f"workflow-run-{ISSUE}",
    )


def _canonical_inputs():
    handoff = _handoff()
    issueplan = _issueplan(handoff)
    repository_state = _repository_state()
    planning = build_draft_task_proposals(
        handoff, issueplan, repository_state, created_at=CREATED_AT
    )
    assert planning.status == "eligible"
    proposal = planning.proposals[0]

    candidate = build_approval_candidate(
        proposal,
        issueplan,
        repository_state,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id=f"request-{ISSUE}",
        decision_at=CREATED_AT,
        expires_at=EXPIRES_AT,
    )
    approval = record_approval_decision(
        candidate,
        state=ApprovalState.APPROVED,
        decision_id=f"decision-approve-{ISSUE}",
        authorizer_id="operator-2",
        decision_at=APPROVED_AT,
    )
    applicability = evaluate_approval_applicability(
        approval, proposal, issueplan, repository_state, evaluated_at=PROJECTED_AT
    )
    assert applicability.status == "applicable"

    projection_result = build_approved_execution_projection(
        proposal=proposal,
        approval_record=approval,
        approval_applicability=applicability,
        issueplan_current_state_evidence=issueplan,
        repository_state_evidence=repository_state,
        projected_at=PROJECTED_AT,
    )
    assert projection_result.status == "complete"
    projection = projection_result.projection
    assert projection is not None

    return {
        "handoff": handoff,
        "issueplan": issueplan,
        "repository_state": repository_state,
        "proposal": proposal,
        "approval": approval,
        "projection": projection,
    }


CANONICAL = _canonical_inputs()
PROJECTION = CANONICAL["projection"]
ISSUEPLAN = CANONICAL["issueplan"]
REPOSITORY_STATE = CANONICAL["repository_state"]
PROPOSAL = CANONICAL["proposal"]
APPROVAL = CANONICAL["approval"]


def _governed_projection() -> GovernedProjectionEvidenceResult:
    return GovernedProjectionEvidenceResult(
        status="accepted",
        schema_version="1.0",
        projection_id=PROJECTION.projection_id,
        proposal_id=PROJECTION.proposal_id,
        approval_id=PROJECTION.approval_id,
        repository_identity=_identity(),
        base_branch=BASE_BRANCH,
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        evaluated_sha=BASE_SHA,
        tested_sha=HEAD_SHA,
        repository_evidence_type=RepositoryEvidenceType.BRANCH_HEAD,
        repository_state_evidence_id=PROJECTION.repository_state_evidence_id,
        implementation_contract_fingerprint=CONTRACT_DIGEST,
        reason_codes=(),
        details=(),
    )


def _plan() -> ValidationPlan:
    commands = (REQUIRED_TESTS[0],)
    return ValidationPlan(
        selector_version="1.0.0",
        repository="Blummer92/agent-os",
        pull_request=PULL_REQUEST,
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        profile="focused",
        commands=commands,
        command_set_digest=compute_command_set_digest("1.0.0", commands),
        reason_codes=("profile.focused-package",),
        remote_build_required=True,
    )


def _command_results(plan: ValidationPlan) -> tuple[SuppliedCommandResult, ...]:
    return (
        SuppliedCommandResult(
            plan_id=validation_plan_id(plan),
            invocation_id=INVOCATION_ID,
            runner_id=RUNNER_ID,
            command_ordinal=0,
            command=plan.commands[0],
            source_head_sha=HEAD_SHA,
            tested_sha=HEAD_SHA,
            started_at="2026-07-24T15:00:01Z",
            completed_at="2026-07-24T15:00:02Z",
            status="passed",
            exit_code=0,
            diagnostic_summary="",
            diagnostic_truncated=False,
        ),
    )


def _gex_expectations(plan: ValidationPlan) -> dict[str, object]:
    return {
        "expected_repository": _identity(),
        "expected_pull_request": PULL_REQUEST,
        "expected_base_branch": BASE_BRANCH,
        "expected_base_sha": BASE_SHA,
        "expected_source_head_sha": HEAD_SHA,
        "expected_tested_sha": HEAD_SHA,
        "expected_repository_evidence_type": RepositoryEvidenceType.BRANCH_HEAD,
        "expected_projection_id": PROJECTION.projection_id,
        "expected_proposal_id": PROJECTION.proposal_id,
        "expected_approval_id": PROJECTION.approval_id,
        "expected_repository_state_evidence_id": (
            PROJECTION.repository_state_evidence_id
        ),
        "expected_implementation_contract_fingerprint": CONTRACT_DIGEST,
        "expected_selector_version": plan.selector_version,
        "expected_profile": plan.profile,
        "expected_command_set_digest": plan.command_set_digest,
        "expected_plan_id": validation_plan_id(plan),
        "runner_id": RUNNER_ID,
        "invocation_id": INVOCATION_ID,
        "started_at": "2026-07-24T15:00:00Z",
        "completed_at": "2026-07-24T15:01:00Z",
    }


def _gex_evidence():
    governed = _governed_projection()
    plan = _plan()
    results = _command_results(plan)
    expectations = _gex_expectations(plan)
    bundle = build_validation_evidence_bundle(
        governed, plan, results, **expectations
    )
    assert bundle.status == "passed"
    advisory = evaluate_advisory_pre_pr_evidence(
        governed,
        plan,
        results,
        current_base_sha=BASE_SHA,
        current_source_head_sha=HEAD_SHA,
        **expectations,
    )
    assert advisory.status == "passed"
    render = render_advisory_evidence(advisory)
    return plan, bundle, advisory, render


PLAN, BUNDLE, ADVISORY, RENDER = _gex_evidence()


def _pilot_input(**changes) -> SingleIssuePilotInput:
    values: dict[str, object] = {
        "issue_numbers": (ISSUE,),
        "requested_concurrency": 1,
        "repository": REPOSITORY,
        "base_branch": BASE_BRANCH,
        "base_sha": BASE_SHA,
        "source_head_sha": HEAD_SHA,
        "tested_sha": HEAD_SHA,
        "branch": BRANCH,
        "invocation_id": INVOCATION_ID,
        "workspace_request_id": WORKSPACE_REQUEST_ID,
        "projection": PROJECTION,
        "expected_projection_id": PROJECTION.projection_id,
        "expected_proposal_id": PROJECTION.proposal_id,
        "expected_approval_id": PROJECTION.approval_id,
        "expected_issueplan_evidence": ISSUEPLAN,
        "current_issueplan_evidence": ISSUEPLAN,
        "approval_record": APPROVAL,
        "current_proposal": PROPOSAL,
        "repository_state_evidence": REPOSITORY_STATE,
        "evaluated_at": PROJECTED_AT,
        "validation_plan": PLAN,
        "expected_plan_id": validation_plan_id(PLAN),
        "evidence_bundle": BUNDLE,
        "expected_bundle_id": validation_evidence_bundle_id(BUNDLE),
        "advisory_result": ADVISORY,
        "expected_advisory_result_id": ADVISORY.result_id,
        "advisory_render": RENDER,
        "expected_advisory_render_id": RENDER.render_id,
        "allowed_files": ALLOWED_FILES,
        "forbidden_paths": FORBIDDEN_PATHS,
        "required_tests": REQUIRED_TESTS,
    }
    values.update(changes)
    return SingleIssuePilotInput(**values)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# In-memory adapters
# --------------------------------------------------------------------------


class FakeLease:
    """In-memory lease adapter recording every acquisition and release."""

    def __init__(
        self,
        *,
        grant: PilotLeaseGrant | None = None,
        acquire_error: Exception | None = None,
        release: PilotLeaseReleaseObservation | object | None = None,
        release_error: Exception | None = None,
        single_use: bool = False,
    ) -> None:
        self._grant = grant
        self._acquire_error = acquire_error
        self._release = release
        self._release_error = release_error
        self._single_use = single_use
        self._held = False
        self.acquire_calls: list[PilotLeaseRequest] = []
        self.release_calls: list[PilotLeaseGrant] = []
        self.terminal_record_calls: list[tuple[PilotLeaseGrant, str]] = []
        self.last_grant: PilotLeaseGrant | None = None

    def acquire(self, request: PilotLeaseRequest):
        self.acquire_calls.append(request)
        if self._acquire_error is not None:
            raise self._acquire_error
        if self._single_use and self._held:
            return PilotLeaseGrant(
                acquired=False,
                lease_identity=pilot_lease_identity(request),
                holder_identity=pilot_holder_identity(request),
                generation=0,
                reason="lease already held by another invocation",
            )
        self._held = True
        grant = self._grant
        if grant is None:
            grant = PilotLeaseGrant(
                acquired=True,
                lease_identity=pilot_lease_identity(request),
                holder_identity=pilot_holder_identity(request),
                generation=1,
            )
        self.last_grant = grant
        return grant

    def release(self, grant: PilotLeaseGrant):
        self.release_calls.append(grant)
        if self._release_error is not None:
            raise self._release_error
        if self._release is not None:
            return self._release
        return PilotLeaseReleaseObservation(
            released=True,
            lease_identity=grant.lease_identity,
            holder_identity=grant.holder_identity,
            generation=grant.generation,
        )

    def record_terminal_disposition(self, grant: PilotLeaseGrant, disposition: str):
        self.terminal_record_calls.append((grant, disposition))
        return PilotLeaseTerminalRecord(
            recorded=True,
            lease_identity=grant.lease_identity,
            holder_identity=grant.holder_identity,
            generation=grant.generation,
        )


def _inspection(**changes) -> WorkspaceInspection:
    values: dict[str, object] = {
        "resolved": True,
        "repository": REPOSITORY,
        "branch": BRANCH,
        "expected_revision": HEAD_SHA,
        "actual_revision": HEAD_SHA,
        "clean": True,
        "detached": False,
        "reused": False,
        "locked": False,
        "locked_expected": False,
        "missing": False,
        "prunable": False,
    }
    values.update(changes)
    return WorkspaceInspection(**values)  # type: ignore[arg-type]


class FakeWorkspace:
    """In-memory workspace adapter with explicit, independently observable state."""

    def __init__(
        self,
        *,
        handle: WorkspaceHandle | None = None,
        create_error: Exception | None = None,
        inspection: WorkspaceInspection | object | None = None,
        inspect_error: Exception | None = None,
        cleanup: WorkspaceCleanup | object | None = None,
        cleanup_error: Exception | None = None,
    ) -> None:
        self._handle = handle
        self._create_error = create_error
        self._inspection = inspection
        self._inspect_error = inspect_error
        self._cleanup = cleanup
        self._cleanup_error = cleanup_error
        self.create_calls: list[WorkspaceRequest] = []
        self.inspect_calls: list[WorkspaceHandle] = []
        self.cleanup_calls: list[WorkspaceHandle] = []

    def create(self, request: WorkspaceRequest):
        self.create_calls.append(request)
        if self._create_error is not None:
            raise self._create_error
        if self._handle is not None:
            return self._handle
        return WorkspaceHandle(
            created=True, workspace_identity=pilot_workspace_identity(request)
        )

    def inspect(self, handle: WorkspaceHandle):
        self.inspect_calls.append(handle)
        if self._inspect_error is not None:
            raise self._inspect_error
        if self._inspection is not None:
            return self._inspection
        return _inspection()

    def cleanup(self, handle: WorkspaceHandle):
        self.cleanup_calls.append(handle)
        if self._cleanup_error is not None:
            raise self._cleanup_error
        if self._cleanup is not None:
            return self._cleanup
        return WorkspaceCleanup(filesystem_removed=True, metadata_removed=True)


class FakeExecutor:
    """In-memory executor adapter that reports one bounded observation."""

    def __init__(
        self,
        *,
        observation: PilotExecutionObservation | object | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._observation = observation
        self._error = error
        self.calls: list[PilotExecutionRequest] = []

    def run(self, request: PilotExecutionRequest):
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        if self._observation is not None:
            return self._observation
        return PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            termination_confirmed=True,
            changed_paths=CHANGED_PATHS,
        )


def _validation_observation(**kwargs):
    values = {
        "started": True,
        "termination_confirmed": True,
        "possible_partial_effects": False,
    }
    values.update(kwargs)
    return PilotValidationObservation(**values)


class FakeValidator:
    """In-memory validation adapter running the required tests once."""

    def __init__(
        self,
        *,
        observation: PilotValidationObservation | object | None = None,
        error: Exception | None = None,
    ) -> None:
        self._observation = observation
        self._error = error
        self.calls: list[PilotValidationRequest] = []

    def validate(self, request: PilotValidationRequest):
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        if self._observation is not None:
            return self._observation
        return _validation_observation(
            attempted=True, passed=True, completed_tests=REQUIRED_TESTS
        )


def never_cancelled(checkpoint: str) -> bool:
    return False


def cancel_at(*checkpoints: str):
    wanted = frozenset(checkpoints)
    seen: list[str] = []

    def probe(checkpoint: str) -> bool:
        seen.append(checkpoint)
        return checkpoint in wanted

    probe.seen = seen  # type: ignore[attr-defined]
    return probe


def _run(pilot_input=None, **adapters) -> SingleIssuePilotResult:
    return run_single_issue_pilot(
        pilot_input if pilot_input is not None else _pilot_input(),
        lease=adapters.pop("lease", None) or FakeLease(),
        workspace=adapters.pop("workspace", None) or FakeWorkspace(),
        executor=adapters.pop("executor", None) or FakeExecutor(),
        validator=adapters.pop("validator", None) or FakeValidator(),
        cancelled=adapters.pop("cancelled", None) or never_cancelled,
    )


# --------------------------------------------------------------------------
# Success path
# --------------------------------------------------------------------------


def test_valid_single_issue_executes_exactly_once_and_completes() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    executor = FakeExecutor()
    validator = FakeValidator()

    result = _run(lease=lease, workspace=workspace, executor=executor, validator=validator)

    assert result.status == "completed"
    assert result.primary_status == "completed"
    assert result.issue_numbers == (ISSUE,)
    assert len(lease.acquire_calls) == 1
    assert len(lease.release_calls) == 1
    assert len(workspace.create_calls) == 1
    assert len(workspace.cleanup_calls) == 1
    assert len(executor.calls) == 1
    assert len(validator.calls) == 1
    assert result.executor_dispatch_attempts == 1
    assert result.validation_attempts == 1
    assert result.changed_paths == CHANGED_PATHS
    assert result.completed_tests == REQUIRED_TESTS
    assert result.reason_codes == ()
    assert result.primary_error is None


@pytest.mark.parametrize("uncertain_kind", ["missing-termination", "partial-effects", "exception"])
def test_claim_bound_external_reconciliation_retains_workspace_and_lease(uncertain_kind) -> None:
    """Never clean away the original worker's independent recovery evidence."""

    class ClaimBoundExecutor(FakeExecutor):
        requires_durable_external_reconciliation = True

    workspace = FakeWorkspace()
    lease = FakeLease()
    if uncertain_kind == "exception":
        executor = ClaimBoundExecutor(error=RuntimeError("acknowledgment lost"))
    else:
        executor = ClaimBoundExecutor(
            observation=PilotExecutionObservation(
                outcome="failed",
                started=True,
                termination_confirmed=uncertain_kind == "partial-effects",
                possible_partial_effects=uncertain_kind == "partial-effects",
            )
        )
    result = _run(workspace=workspace, lease=lease, executor=executor)
    assert result.status == "quarantined"
    assert result.workspace_cleanup_attempts == 0
    assert result.lease_release_attempts == 0
    assert workspace.cleanup_calls == []
    assert lease.release_calls == []
    assert "workspace.reconciliation-pending" in result.reason_codes
    assert "lease.release-withheld-unproven-termination" in result.reason_codes


def test_claim_bound_external_success_still_finalizes_normally() -> None:
    class ClaimBoundExecutor(FakeExecutor):
        requires_durable_external_reconciliation = True

    workspace = FakeWorkspace()
    lease = FakeLease()
    result = _run(workspace=workspace, lease=lease, executor=ClaimBoundExecutor())
    assert result.status == "completed"
    assert result.workspace_cleanup_attempts == 1
    assert result.lease_release_attempts == 1
    assert len(workspace.cleanup_calls) == len(lease.release_calls) == 1


def test_completed_result_carries_every_canonical_identity() -> None:
    result = _run()

    assert result.projection_id == PROJECTION.projection_id
    assert result.proposal_id == PROJECTION.proposal_id
    assert result.approval_id == PROJECTION.approval_id
    assert result.approval_revision == PROJECTION.approval_revision
    assert result.issueplan_evidence_id == ISSUEPLAN.evidence_id
    assert result.plan_id == validation_plan_id(PLAN)
    assert result.bundle_id == validation_evidence_bundle_id(BUNDLE)
    assert result.advisory_result_id == ADVISORY.result_id
    assert result.advisory_render_id == RENDER.render_id
    assert result.base_sha == BASE_SHA
    assert result.source_head_sha == HEAD_SHA
    assert result.tested_sha == HEAD_SHA
    assert result.lease_identity is not None
    assert result.lease_holder_identity is not None
    assert result.lease_generation == 1
    assert result.workspace_identity is not None


def test_result_carries_no_false_authority_and_never_retries() -> None:
    result = _run()

    assert result.authoritative is False
    assert result.implementation_authorized is False
    assert result.execution_authorized is False
    assert result.publication_authorized is False
    assert result.merge_authorized is False
    assert result.attestation_verified is False
    assert result.side_effects_authorized is False
    assert result.retry_attempted is False


def test_result_is_immutable_deterministic_and_tamper_evident() -> None:
    first = _run()
    second = _run()

    assert first.result_id == second.result_id
    assert serialize_single_issue_pilot_result(first) == (
        serialize_single_issue_pilot_result(second)
    )
    assert single_issue_pilot_result_id(first) == first.result_id
    with pytest.raises(FrozenInstanceError):
        first.status = "failed"  # type: ignore[misc]
    with pytest.raises(ValueError, match="result ID mismatch"):
        serialize_single_issue_pilot_result(replace(first, details=("tampered",)))
    with pytest.raises(TypeError):
        serialize_single_issue_pilot_result({})  # type: ignore[arg-type]


def test_entry_point_rejects_unsupported_input_type() -> None:
    with pytest.raises(TypeError):
        run_single_issue_pilot(
            {},  # type: ignore[arg-type]
            lease=FakeLease(),
            workspace=FakeWorkspace(),
            executor=FakeExecutor(),
            validator=FakeValidator(),
            cancelled=never_cancelled,
        )


def test_completed_invariant_cannot_be_forged() -> None:
    result = _run()
    with pytest.raises(ValueError, match="success invariant"):
        replace(result, validation_passed=False)


# --------------------------------------------------------------------------
# Input validation
# --------------------------------------------------------------------------


def test_zero_issues_is_blocked() -> None:
    result = _run(_pilot_input(issue_numbers=()))
    assert result.status == "blocked"
    assert "input.no-issue" in result.reason_codes


def test_multiple_issues_are_blocked() -> None:
    result = _run(_pilot_input(issue_numbers=(ISSUE, ISSUE + 1)))
    assert result.status == "blocked"
    assert "input.multiple-issues" in result.reason_codes


def test_ambiguous_issue_input_needs_decision() -> None:
    result = _run(_pilot_input(issue_numbers=(0,)))
    assert result.status == "needs-decision"
    assert "input.ambiguous" in result.reason_codes


def test_concurrency_above_one_is_blocked() -> None:
    result = _run(_pilot_input(requested_concurrency=2))
    assert result.status == "blocked"
    assert "input.concurrency-unsupported" in result.reason_codes


def test_missing_identity_needs_decision() -> None:
    result = _run(_pilot_input(invocation_id="   "))
    assert result.status == "needs-decision"
    assert "input.identity-missing" in result.reason_codes


def test_unsupported_schema_version_needs_decision() -> None:
    result = _run(_pilot_input(schema_version="9.9"))
    assert result.status == "needs-decision"
    assert "contract.unsupported" in result.reason_codes


def test_no_adapter_is_touched_before_input_validation_passes() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    executor = FakeExecutor()
    _run(
        _pilot_input(issue_numbers=()),
        lease=lease,
        workspace=workspace,
        executor=executor,
    )
    assert lease.acquire_calls == []
    assert workspace.create_calls == []
    assert executor.calls == []


# --------------------------------------------------------------------------
# Canonical evidence revalidation
# --------------------------------------------------------------------------


def test_stale_projection_is_stale() -> None:
    result = _run(_pilot_input(source_head_sha="c" * 40))
    assert result.status == "stale"
    assert "projection.stale" in result.reason_codes


def test_tested_sha_mismatch_is_stale() -> None:
    result = _run(_pilot_input(tested_sha="e" * 40))
    assert result.status == "stale"
    assert "projection.stale" in result.reason_codes


def test_repository_mismatch_is_blocked() -> None:
    result = _run(_pilot_input(repository="blummer92/other"))
    assert result.status == "blocked"
    assert "projection.rejected" in result.reason_codes


def test_base_branch_mismatch_is_blocked() -> None:
    result = _run(_pilot_input(base_branch="release"))
    assert result.status == "blocked"
    assert "projection.rejected" in result.reason_codes


def test_unsupported_projection_type_is_blocked() -> None:
    result = _run(_pilot_input(projection=object()))
    assert result.status == "blocked"
    assert "projection.rejected" in result.reason_codes


def test_projection_identity_mismatch_needs_decision() -> None:
    result = _run(
        _pilot_input(expected_projection_id="approved-execution-projection:" + "0" * 64)
    )
    assert result.status == "needs-decision"
    assert "projection.needs-decision" in result.reason_codes


def test_stale_issueplan_current_state_is_stale() -> None:
    handoff = CANONICAL["handoff"]
    result = _run(
        _pilot_input(current_issueplan_evidence=_issueplan(handoff, revision="rev-2"))
    )
    assert result.status == "stale"
    assert "issueplan.stale" in result.reason_codes


def test_unsupported_issueplan_evidence_needs_decision() -> None:
    result = _run(_pilot_input(current_issueplan_evidence=object()))
    assert result.status == "needs-decision"
    assert "issueplan.needs-decision" in result.reason_codes


def test_absent_approval_record_is_blocked() -> None:
    result = _run(_pilot_input(approval_record=None))
    assert result.status == "blocked"
    assert "approval.blocked" in result.reason_codes


def test_invalidated_approval_is_not_applicable() -> None:
    result = _run(
        _pilot_input(invalidation_events=("contract.allowlist-changed",))
    )
    assert result.status in {"blocked", "stale"}
    assert any(code.startswith("approval.") for code in result.reason_codes)


def test_unsupported_approval_record_needs_decision() -> None:
    result = _run(_pilot_input(approval_record=object()))
    assert result.status == "needs-decision"
    assert "approval.invalid" in result.reason_codes


@pytest.mark.parametrize(
    ("field_name", "value", "reason"),
    [
        ("expected_plan_id", "validation-plan:" + "0" * 64, "evidence.plan-mismatch"),
        (
            "expected_bundle_id",
            "validation-evidence-bundle:" + "0" * 64,
            "evidence.bundle-mismatch",
        ),
        (
            "expected_advisory_result_id",
            "advisory-evidence:" + "0" * 64,
            "evidence.advisory-mismatch",
        ),
        (
            "expected_advisory_render_id",
            "advisory-render:" + "0" * 64,
            "evidence.render-mismatch",
        ),
    ],
    ids=["plan","bundle","advisory-result","advisory-render"],
)
def test_gex_evidence_identity_mismatches_are_blocked(
    field_name: str, value: str, reason: str
) -> None:
    result = _run(_pilot_input(**{field_name: value}))
    assert result.status == "blocked"
    assert reason in result.reason_codes


def test_unsupported_gex_evidence_type_needs_decision() -> None:
    result = _run(_pilot_input(validation_plan=object()))
    assert result.status == "needs-decision"
    assert "evidence.unsupported" in result.reason_codes


# --------------------------------------------------------------------------
# Repository identity across the canonical evidence chain
# --------------------------------------------------------------------------


def _other_identity() -> RepositoryIdentity:
    return RepositoryIdentity(
        host="github.com",
        owner="blummer92",
        repository="other",
        repository_id=1289370915,
        is_fork=False,
        default_branch="main",
    )


def _wrong_repository_evidence() -> dict[str, object]:
    """Build an internally canonical GEX chain for a different repository.

    Every canonical ID is recomputed from the real APIs and every object agrees
    with the others, so the chain passes identity verification and binding
    verification. Only a repository cross-check can stop it. A partially wrong
    chain is not built here because the canonical bundle builder already
    rejects a plan whose repository disagrees with the evidence identity.
    """
    identity = _other_identity()
    governed = replace(_governed_projection(), repository_identity=identity)
    plan = replace(_plan(), repository="Blummer92/other")
    results = _command_results(plan)
    expectations = _gex_expectations(plan)
    expectations["expected_repository"] = identity
    bundle = build_validation_evidence_bundle(governed, plan, results, **expectations)
    assert bundle.status == "passed"
    advisory = evaluate_advisory_pre_pr_evidence(
        governed,
        plan,
        results,
        current_base_sha=BASE_SHA,
        current_source_head_sha=HEAD_SHA,
        **expectations,
    )
    assert advisory.status == "passed"
    render = render_advisory_evidence(advisory)
    return {
        "validation_plan": plan,
        "expected_plan_id": validation_plan_id(plan),
        "evidence_bundle": bundle,
        "expected_bundle_id": validation_evidence_bundle_id(bundle),
        "advisory_result": advisory,
        "expected_advisory_result_id": advisory.result_id,
        "advisory_render": render,
        "expected_advisory_render_id": render.render_id,
    }


def _cross_check_state(**changes) -> "pilot_module._PilotState":
    """Return a state positioned at the identity cross-check step."""
    state = pilot_module._PilotState(pilot_input=_pilot_input(**changes))
    state.projection = PROJECTION
    return state


def test_canonical_evidence_for_another_repository_is_blocked() -> None:
    evidence = _wrong_repository_evidence()
    # The plan, the bundle and the advisory are each internally canonical and
    # each describes a different repository than the pilot was authorized for.
    assert evidence["validation_plan"].repository == "Blummer92/other"
    assert evidence["evidence_bundle"].repository_identity.repository == "other"
    assert evidence["advisory_result"].repository_identity.repository == "other"

    result = _run(_pilot_input(**evidence))
    assert result.status == "blocked"
    assert "identity.repository-mismatch" in result.reason_codes
    assert "cross-check:plan-repository" in result.details


@pytest.mark.parametrize(
    ("source", "changes"),
    [
        (
            "plan-repository",
            {"validation_plan": replace(PLAN, repository="Blummer92/other")},
        ),
        (
            "bundle-repository",
            {"evidence_bundle": replace(BUNDLE, repository_identity=_other_identity())},
        ),
        (
            "advisory-repository",
            {"advisory_result": replace(ADVISORY, repository_identity=_other_identity())},
        ),
    ],
)
def test_each_gex_evidence_source_is_repository_checked(
    source: str, changes: dict[str, object]
) -> None:
    # Each GEX object is checked on its own, so a mismatch in any one of them
    # fails closed even when the others agree with the pilot repository. The
    # cross-check runs after canonical-ID verification, so these states are
    # driven directly rather than through a whole run.
    state = _cross_check_state(**changes)
    with pytest.raises(pilot_module._PilotStop):
        pilot_module._cross_check_identities(state)
    assert state.primary_status == "blocked"
    assert "identity.repository-mismatch" in state.reason_codes
    assert f"cross-check:{source}" in state.details


def test_matching_repository_identities_pass_the_cross_check() -> None:
    state = _cross_check_state()
    pilot_module._cross_check_identities(state)
    assert state.primary_status == "completed"
    assert state.reason_codes == set()
    assert state.details == []


def test_repository_normalization_accepts_identity_and_string_forms() -> None:
    normalize = pilot_module._normalized_repository
    assert normalize(_identity()) == REPOSITORY
    assert normalize("Blummer92/Agent-OS") == REPOSITORY
    assert normalize("  blummer92/agent-os  ") == REPOSITORY
    assert normalize(_other_identity()) != REPOSITORY


# --------------------------------------------------------------------------
# Identity cross-check
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field_name", "value", "reason"),
    [
        ("base_sha", "f" * 40, "identity.base-sha-mismatch"),
        ("issue_numbers", (ISSUE + 1,), "identity.issue-mismatch"),
        ("invocation_id", "run-other", "identity.invocation-mismatch"),
        ("allowed_files", ("docs/other.md",), "identity.allowed-files-mismatch"),
        ("forbidden_paths", ("secrets/**",), "identity.forbidden-paths-mismatch"),
        ("required_tests", ("pytest -q",), "identity.required-tests-mismatch"),
    ],
)
def test_identity_cross_check_rejects_drift(
    field_name: str, value: object, reason: str
) -> None:
    result = _run(_pilot_input(**{field_name: value}))
    assert result.status == "blocked"
    assert reason in result.reason_codes


# --------------------------------------------------------------------------
# Cancellation checkpoints
# --------------------------------------------------------------------------


def test_cancellation_before_lease_denies_safely() -> None:
    lease = FakeLease()
    result = _run(cancelled=cancel_at("pre-lease"), lease=lease)
    assert result.status == "cancelled"
    assert result.phase == "pre-lease-cancellation"
    assert lease.acquire_calls == []
    assert result.cancellation_requested is True


def test_cancellation_after_lease_releases_the_lease() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    result = _run(cancelled=cancel_at("post-lease"), lease=lease, workspace=workspace)
    assert result.status == "cancelled"
    assert result.phase == "post-lease-cancellation"
    assert len(lease.acquire_calls) == 1
    assert len(lease.release_calls) == 1
    assert workspace.create_calls == []
    assert result.lease_released is True


def test_cancellation_after_workspace_cleans_up_and_releases() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    executor = FakeExecutor()
    result = _run(
        cancelled=cancel_at("post-workspace"),
        lease=lease,
        workspace=workspace,
        executor=executor,
    )
    assert result.status == "cancelled"
    assert executor.calls == []
    assert len(workspace.cleanup_calls) == 1
    assert len(lease.release_calls) == 1


def test_cancellation_before_executor_never_dispatches() -> None:
    executor = FakeExecutor()
    result = _run(cancelled=cancel_at("pre-executor"), executor=executor)
    assert result.status == "cancelled"
    assert result.phase == "pre-execution-cancellation"
    assert executor.calls == []
    assert result.executor_called is False


def test_cancellation_probe_failure_needs_decision() -> None:
    def broken(checkpoint: str) -> bool:
        raise RuntimeError("probe unavailable")

    result = _run(cancelled=broken)
    assert result.status == "needs-decision"
    assert "cancellation.requested" in result.reason_codes


# --------------------------------------------------------------------------
# Lease hardening
# --------------------------------------------------------------------------


def test_lease_identity_is_bound_to_every_governed_input() -> None:
    lease = FakeLease()
    _run(lease=lease)
    request = lease.acquire_calls[0]
    assert request.repository == REPOSITORY
    assert request.issue_number == ISSUE
    assert request.invocation_id == INVOCATION_ID
    assert request.branch == BRANCH
    assert request.workspace_request_id == WORKSPACE_REQUEST_ID
    assert request.projection_id == PROJECTION.projection_id
    assert request.approval_id == PROJECTION.approval_id
    assert request.source_head_sha == HEAD_SHA

    other = replace(request, source_head_sha="c" * 40)
    assert pilot_lease_identity(other) != pilot_lease_identity(request)
    assert pilot_holder_identity(other) == pilot_holder_identity(request)


def test_duplicate_invocation_cannot_take_the_held_lease() -> None:
    lease = FakeLease(single_use=True)
    first = _run(lease=lease)
    assert first.status == "completed"

    second = _run(lease=lease)
    assert second.status == "blocked"
    assert "lease.acquisition-failed" in second.reason_codes
    assert second.lease_acquired is False
    assert second.lease_release_attempts == 0


def test_lease_holder_drift_is_quarantined() -> None:
    request = PilotLeaseRequest(
        repository=REPOSITORY,
        issue_number=ISSUE,
        invocation_id=INVOCATION_ID,
        branch=BRANCH,
        workspace_request_id=WORKSPACE_REQUEST_ID,
        projection_id=PROJECTION.projection_id,
        approval_id=PROJECTION.approval_id,
        source_head_sha=HEAD_SHA,
    )
    lease = FakeLease(
        grant=PilotLeaseGrant(
            acquired=True,
            lease_identity=pilot_lease_identity(request),
            holder_identity="pilot-holder:" + "0" * 64,
            generation=1,
        )
    )
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert "lease.holder-drift" in result.reason_codes


def test_lease_identity_drift_is_quarantined() -> None:
    lease = FakeLease(
        grant=PilotLeaseGrant(
            acquired=True,
            lease_identity="pilot-lease:" + "0" * 64,
            holder_identity="pilot-holder:" + "0" * 64,
            generation=1,
        )
    )
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert "lease.identity-mismatch" in result.reason_codes


def test_lease_generation_drift_is_quarantined() -> None:
    request = PilotLeaseRequest(
        repository=REPOSITORY,
        issue_number=ISSUE,
        invocation_id=INVOCATION_ID,
        branch=BRANCH,
        workspace_request_id=WORKSPACE_REQUEST_ID,
        projection_id=PROJECTION.projection_id,
        approval_id=PROJECTION.approval_id,
        source_head_sha=HEAD_SHA,
    )
    lease = FakeLease(
        grant=PilotLeaseGrant(
            acquired=True,
            lease_identity=pilot_lease_identity(request),
            holder_identity=pilot_holder_identity(request),
            generation=0,
        )
    )
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert "lease.generation-drift" in result.reason_codes


def test_release_is_attempted_once_and_only_for_the_acquired_holder() -> None:
    lease = FakeLease()
    result = _run(lease=lease)
    assert len(lease.release_calls) == 1
    assert lease.release_calls[0] is lease.last_grant
    assert result.lease_release_attempts == 1


def test_release_failure_is_quarantined_and_keeps_the_primary_outcome() -> None:
    lease = FakeLease(release_error=RuntimeError("release unavailable"))
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert result.primary_status == "completed"
    assert "lease.release-failed" in result.reason_codes
    assert result.release_errors


def test_ambiguous_release_is_quarantined() -> None:
    lease = FakeLease()

    class AmbiguousLease(FakeLease):
        def release(self, grant):
            self.release_calls.append(grant)
            return PilotLeaseReleaseObservation(
                released=False,
                lease_identity=grant.lease_identity,
                holder_identity=grant.holder_identity,
                generation=grant.generation,
                ambiguous=True,
                reason="store unreachable",
            )

    lease = AmbiguousLease()
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert "lease.release-ambiguous" in result.reason_codes


def test_forced_release_is_never_a_successful_path() -> None:
    class ForcingLease(FakeLease):
        def release(self, grant):
            self.release_calls.append(grant)
            return PilotLeaseReleaseObservation(
                released=True,
                lease_identity=grant.lease_identity,
                holder_identity=grant.holder_identity,
                generation=grant.generation,
                forced=True,
            )

    result = _run(lease=ForcingLease())
    assert result.status == "quarantined"
    assert "lease.release-forced" in result.reason_codes
    assert result.lease_released is False


def test_release_generation_drift_is_quarantined() -> None:
    class DriftingLease(FakeLease):
        def release(self, grant):
            self.release_calls.append(grant)
            return PilotLeaseReleaseObservation(
                released=True,
                lease_identity=grant.lease_identity,
                holder_identity=grant.holder_identity,
                generation=grant.generation + 1,
            )

    result = _run(lease=DriftingLease())
    assert result.status == "quarantined"
    assert "lease.generation-drift" in result.reason_codes


# --------------------------------------------------------------------------
# Workspace hardening
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"clean": False}, "workspace.dirty"),
        ({"detached": True}, "workspace.detached"),
        ({"reused": True}, "workspace.reused"),
        ({"missing": True}, "workspace.missing"),
        ({"prunable": True}, "workspace.prunable"),
        ({"locked": True}, "workspace.locked"),
        ({"resolved": False}, "workspace.unresolved"),
        ({"actual_revision": "c" * 40}, "workspace.revision-mismatch"),
        ({"repository": "blummer92/other"}, "workspace.repository-mismatch"),
        ({"branch": "other"}, "workspace.branch-mismatch"),
    ],
)
def test_unsafe_workspace_states_are_rejected(
    changes: dict[str, object], reason: str
) -> None:
    executor = FakeExecutor()
    result = _run(
        workspace=FakeWorkspace(inspection=_inspection(**changes)), executor=executor
    )
    assert result.status == "blocked"
    assert reason in result.reason_codes
    assert executor.calls == []
    assert result.workspace_safe is False


def test_expected_lock_alone_does_not_reject_the_workspace() -> None:
    result = _run(
        workspace=FakeWorkspace(
            inspection=_inspection(locked=True, locked_expected=True)
        )
    )
    assert result.status == "completed"


def test_filesystem_cleanup_failure_is_quarantined() -> None:
    result = _run(
        workspace=FakeWorkspace(
            cleanup=WorkspaceCleanup(filesystem_removed=False, metadata_removed=True)
        )
    )
    assert result.status == "quarantined"
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes
    assert result.primary_status == "completed"


def test_metadata_cleanup_failure_is_quarantined() -> None:
    result = _run(
        workspace=FakeWorkspace(
            cleanup=WorkspaceCleanup(filesystem_removed=True, metadata_removed=False)
        )
    )
    assert result.status == "quarantined"
    assert "workspace.metadata-cleanup-failed" in result.reason_codes
    assert result.workspace_filesystem_cleaned is True
    assert result.workspace_metadata_cleaned is False


def test_path_absence_alone_is_not_cleanup_success() -> None:
    result = _run(
        workspace=FakeWorkspace(
            cleanup=WorkspaceCleanup(
                filesystem_removed=False, metadata_removed=False, path_absent=True
            )
        )
    )
    assert result.status == "quarantined"
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes
    assert "workspace.metadata-cleanup-failed" in result.reason_codes


def test_force_cleanup_is_forbidden_as_a_successful_path() -> None:
    result = _run(
        workspace=FakeWorkspace(
            cleanup=WorkspaceCleanup(
                filesystem_removed=True, metadata_removed=True, force_required=True
            )
        )
    )
    assert result.status == "quarantined"
    assert "workspace.force-cleanup-forbidden" in result.reason_codes
    assert result.workspace_filesystem_cleaned is False


def test_cleanup_is_attempted_exactly_once() -> None:
    workspace = FakeWorkspace(cleanup_error=OSError("device busy"))
    result = _run(workspace=workspace)
    assert len(workspace.cleanup_calls) == 1
    assert result.workspace_cleanup_attempts == 1
    assert result.status == "quarantined"


def test_cleanup_and_release_failures_both_preserve_the_primary_failure() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="failed",
            started=True,
            termination_confirmed=True,
            reason="implementation rejected",
        )
    )
    result = _run(
        executor=executor,
        workspace=FakeWorkspace(cleanup_error=OSError("device busy")),
        lease=FakeLease(release_error=RuntimeError("release unavailable")),
    )
    assert result.primary_status == "failed"
    assert result.status == "quarantined"
    assert result.primary_error == "implementation rejected"
    assert result.cleanup_errors
    assert result.release_errors


# --------------------------------------------------------------------------
# Executor hardening
# --------------------------------------------------------------------------


def test_executor_failure_with_confirmed_termination_fails() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="failed",
            started=True,
            termination_confirmed=True,
            reason="tests rejected the change",
        )
    )
    validator = FakeValidator()
    result = _run(executor=executor, validator=validator)
    assert result.status == "failed"
    assert "executor.failed" in result.reason_codes
    assert validator.calls == []
    assert result.lease_released is True


def test_executor_exception_is_quarantined_with_possible_partial_effects() -> None:
    result = _run(executor=FakeExecutor(error=RuntimeError("worker vanished")))
    assert result.status == "quarantined"
    assert "executor.exception" in result.reason_codes
    assert "executor.termination-unconfirmed" in result.reason_codes
    assert "executor.possible-partial-effects" in result.reason_codes
    assert result.possible_partial_effects is True


def test_executor_process_termination_propagates_after_exactly_once_teardown() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()

    with pytest.raises(KeyboardInterrupt):
        _run(
            lease=lease,
            workspace=workspace,
            executor=FakeExecutor(error=KeyboardInterrupt()),
        )

    # Process-level termination is never converted into a pilot result. The
    # workspace it left behind is still cleaned exactly once, but a descendant
    # of the interrupted executor may still be alive, so the lease is NOT
    # released: teardown may never make it newly available on that evidence.
    assert len(workspace.cleanup_calls) == 1
    assert lease.release_calls == []


def test_executor_system_exit_propagates_after_exactly_once_teardown() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()

    with pytest.raises(SystemExit):
        _run(
            lease=lease,
            workspace=workspace,
            executor=FakeExecutor(error=SystemExit("terminated")),
        )

    assert len(workspace.cleanup_calls) == 1
    assert lease.release_calls == []


def test_release_termination_preserves_cleanup_and_the_executor_termination() -> None:
    lease = FakeLease(release_error=SystemExit("release terminated"))
    workspace = FakeWorkspace()

    # The executor's KeyboardInterrupt is the original termination and reaches
    # the caller unchanged. Release is never even attempted here, so the
    # adapter's own SystemExit cannot fire and cannot replace it.
    with pytest.raises(KeyboardInterrupt):
        _run(
            lease=lease,
            workspace=workspace,
            executor=FakeExecutor(error=KeyboardInterrupt("lifecycle terminated")),
        )

    assert len(workspace.cleanup_calls) == 1
    assert lease.release_calls == []


def test_cancellation_during_execution_requires_confirmed_termination() -> None:
    confirmed = _run(
        executor=FakeExecutor(
            observation=PilotExecutionObservation(
                outcome="cancelled",
                started=True,
                cancellation_requested=True,
                termination_confirmed=True,
            )
        )
    )
    assert confirmed.status == "cancelled"

    unconfirmed = _run(
        executor=FakeExecutor(
            observation=PilotExecutionObservation(
                outcome="cancelled",
                started=True,
                cancellation_requested=True,
                termination_confirmed=False,
            )
        )
    )
    assert unconfirmed.status == "quarantined"
    assert "cancellation.unconfirmed" in unconfirmed.reason_codes


def test_suppressed_cancellation_reported_as_success_is_quarantined() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            cancellation_requested=True,
            termination_confirmed=True,
            changed_paths=CHANGED_PATHS,
        )
    )
    result = _run(executor=executor)
    assert result.status == "quarantined"
    assert "cancellation.unconfirmed" in result.reason_codes


def test_possible_partial_effects_always_quarantine() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            termination_confirmed=True,
            possible_partial_effects=True,
            changed_paths=CHANGED_PATHS,
        )
    )
    result = _run(executor=executor)
    assert result.status == "quarantined"
    assert "executor.possible-partial-effects" in result.reason_codes


def test_success_without_started_evidence_is_quarantined() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=False,
            termination_confirmed=True,
            changed_paths=CHANGED_PATHS,
        )
    )
    result = _run(executor=executor)
    assert result.status == "quarantined"
    assert "executor.termination-unconfirmed" in result.reason_codes


def test_unsupported_executor_observation_is_quarantined() -> None:
    result = _run(executor=FakeExecutor(observation=object()))
    assert result.status == "quarantined"
    assert "executor.termination-unconfirmed" in result.reason_codes


def test_executor_is_dispatched_at_most_once_on_every_path() -> None:
    for executor in (
        FakeExecutor(),
        FakeExecutor(error=RuntimeError("worker vanished")),
        FakeExecutor(
            observation=PilotExecutionObservation(
                outcome="failed", started=True, termination_confirmed=True
            )
        ),
    ):
        result = _run(executor=executor)
        assert len(executor.calls) <= 1
        assert result.executor_dispatch_attempts <= 1


# --------------------------------------------------------------------------
# Changed-path containment
# --------------------------------------------------------------------------


def test_forbidden_path_write_is_quarantined() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            termination_confirmed=True,
            changed_paths=(".github/workflows/ci.yml",),
        )
    )
    validator = FakeValidator()
    result = _run(executor=executor, validator=validator)
    assert result.status == "quarantined"
    assert "changed-paths.forbidden" in result.reason_codes
    assert validator.calls == []


def test_out_of_allowlist_write_is_quarantined() -> None:
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            termination_confirmed=True,
            changed_paths=("README.md",),
        )
    )
    result = _run(executor=executor)
    assert result.status == "quarantined"
    assert "changed-paths.out-of-allowlist" in result.reason_codes


def test_changed_paths_are_rechecked_after_validation() -> None:
    validator = FakeValidator(
        observation=_validation_observation(
            attempted=True,
            passed=True,
            completed_tests=REQUIRED_TESTS,
            changed_paths=("README.md",),
        )
    )
    result = _run(validator=validator)
    assert result.status == "quarantined"
    assert result.phase == "post-validation-path-check"
    assert "changed-paths.out-of-allowlist" in result.reason_codes


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def test_validation_failure_is_failed() -> None:
    validator = FakeValidator(
        observation=_validation_observation(
            attempted=True, passed=False, reason="pytest reported failures"
        )
    )
    result = _run(validator=validator)
    assert result.status == "failed"
    assert "validation.failed" in result.reason_codes
    assert result.primary_error == "pytest reported failures"


def test_missing_required_test_is_failed() -> None:
    validator = FakeValidator(
        observation=_validation_observation(
            attempted=True, passed=True, completed_tests=()
        )
    )
    result = _run(validator=validator)
    assert result.status == "failed"
    assert "validation.required-tests-missing" in result.reason_codes


def test_validation_error_without_terminal_evidence_is_quarantined() -> None:
    result = _run(validator=FakeValidator(error=RuntimeError("runner unavailable")))
    assert result.status == "quarantined"
    assert "validation.error" in result.reason_codes


def test_unsupported_validation_observation_quarantines_without_terminal_evidence() -> None:
    result = _run(validator=FakeValidator(observation=object()))
    assert result.status == "quarantined"
    assert "validation.error" in result.reason_codes


def test_required_plus_extra_completed_tests_still_completes() -> None:
    result = _run(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True,
                passed=True,
                completed_tests=(*REQUIRED_TESTS, "python -m pytest tests/extra -q"),
            )
        )
    )
    # Completion proves every required test ran, not that nothing else did.
    assert result.status == "completed"
    assert set(REQUIRED_TESTS) <= set(result.completed_tests)


def test_duplicate_completed_tests_needs_decision() -> None:
    result = _run(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True,
                passed=True,
                completed_tests=(*REQUIRED_TESTS, REQUIRED_TESTS[0]),
            )
        )
    )
    assert result.status == "needs-decision"
    assert "validation.error" in result.reason_codes


def test_oversized_completed_tests_needs_decision() -> None:
    oversized = tuple(
        f"python -m pytest tests/case_{index} -q"
        for index in range(pilot_module.MAX_PILOT_TESTS + 1)
    )
    result = _run(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True, passed=True, completed_tests=(*REQUIRED_TESTS, *oversized)
            )
        )
    )
    # An unbounded observation becomes deterministic evidence rather than an
    # exception raised from result construction after teardown.
    assert result.status == "needs-decision"
    assert "validation.error" in result.reason_codes


def test_validation_runs_exactly_once_against_the_verified_plan() -> None:
    validator = FakeValidator()
    result = _run(validator=validator)
    assert len(validator.calls) == 1
    assert validator.calls[0].plan_id == validation_plan_id(PLAN)
    assert validator.calls[0].required_tests == REQUIRED_TESTS
    assert result.validation_attempts == 1


# --------------------------------------------------------------------------
# Unexpected-error finalization
# --------------------------------------------------------------------------


class _Boom(Exception):
    """An error type outside the handled adapter exception model."""


class _HardStop(BaseException):
    """Process-level termination, which must never be swallowed."""


def _ambiguous_lease() -> FakeLease:
    class AmbiguousLease(FakeLease):
        def release(self, grant):
            self.release_calls.append(grant)
            return PilotLeaseReleaseObservation(
                released=False,
                lease_identity=grant.lease_identity,
                holder_identity=grant.holder_identity,
                generation=grant.generation,
                ambiguous=True,
                reason="store unreachable",
            )

    return AmbiguousLease()


def test_unexpected_cancellation_probe_error_releases_the_lease_once() -> None:
    def probe(checkpoint: str) -> bool:
        if checkpoint == "post-lease":
            raise _Boom("probe exploded")
        return False

    lease = FakeLease()
    workspace = FakeWorkspace()
    result = _run(cancelled=probe, lease=lease, workspace=workspace)

    assert result.status == "quarantined"
    assert result.primary_status == "quarantined"
    assert "pilot.unexpected-error" in result.reason_codes
    assert result.primary_error is not None
    assert "_Boom: probe exploded" in result.primary_error
    assert len(lease.release_calls) == 1
    assert result.lease_release_attempts == 1
    # No workspace was ever created, so cleanup is not applicable.
    assert workspace.create_calls == []
    assert workspace.cleanup_calls == []
    assert result.workspace_cleanup_attempts == 0


def test_unexpected_workspace_inspection_error_cleans_up_and_releases_once() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace(inspect_error=_Boom("inspection exploded"))
    executor = FakeExecutor()

    result = _run(lease=lease, workspace=workspace, executor=executor)

    assert result.status == "quarantined"
    assert "pilot.unexpected-error" in result.reason_codes
    assert result.primary_error is not None
    assert "_Boom: inspection exploded" in result.primary_error
    assert len(workspace.cleanup_calls) == 1
    assert result.workspace_cleanup_attempts == 1
    assert len(lease.release_calls) == 1
    assert result.lease_release_attempts == 1
    assert executor.calls == []
    assert result.executor_called is False


def test_unexpected_validation_error_cleans_up_and_releases_once() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    executor = FakeExecutor()

    result = _run(
        lease=lease,
        workspace=workspace,
        executor=executor,
        validator=FakeValidator(error=_Boom("runner exploded")),
    )

    assert result.status == "quarantined"
    assert "pilot.unexpected-error" in result.reason_codes
    assert result.primary_error is not None
    assert "_Boom: runner exploded" in result.primary_error
    assert result.executor_called is True
    assert len(workspace.cleanup_calls) == 1
    assert result.workspace_cleanup_attempts == 1
    # The unexpected validator error proves nothing about the bounded command
    # it may already have started, so the validation lane stays unresolved and
    # the lease is withheld rather than released.
    assert lease.release_calls == []
    assert result.lease_release_attempts == 0
    assert result.lease_released is False
    assert "lease.release-withheld-unproven-termination" in result.reason_codes


def test_unexpected_teardown_errors_are_still_attempted_exactly_once() -> None:
    lease = FakeLease(release_error=_Boom("release exploded"))
    workspace = FakeWorkspace(
        inspect_error=_Boom("inspection exploded"),
        cleanup_error=_Boom("cleanup exploded"),
    )

    result = _run(lease=lease, workspace=workspace)

    assert result.status == "quarantined"
    assert len(workspace.cleanup_calls) == 1
    assert result.workspace_cleanup_attempts == 1
    assert len(lease.release_calls) == 1
    assert result.lease_release_attempts == 1
    # Teardown failures are recorded separately and never replace the primary
    # error that caused the run to abort.
    assert any("cleanup exploded" in entry for entry in result.cleanup_errors)
    assert any("release exploded" in entry for entry in result.release_errors)
    assert result.primary_error is not None
    assert "inspection exploded" in result.primary_error


def test_cleanup_process_termination_still_releases_the_lease() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace(cleanup_error=KeyboardInterrupt("cleanup terminated"))

    with pytest.raises(KeyboardInterrupt):
        _run(lease=lease, workspace=workspace)

    # Release is attempted independently of the cleanup outcome.
    assert len(workspace.cleanup_calls) == 1
    assert len(lease.release_calls) == 1


def test_release_process_termination_still_follows_cleanup() -> None:
    lease = FakeLease(release_error=KeyboardInterrupt("release terminated"))
    workspace = FakeWorkspace()

    with pytest.raises(KeyboardInterrupt):
        _run(lease=lease, workspace=workspace)

    assert len(workspace.cleanup_calls) == 1
    assert len(lease.release_calls) == 1


def test_dual_teardown_termination_attempts_both_and_raises_the_first() -> None:
    lease = FakeLease(release_error=SystemExit("release terminated"))
    workspace = FakeWorkspace(cleanup_error=KeyboardInterrupt("cleanup terminated"))

    with pytest.raises(KeyboardInterrupt):
        _run(lease=lease, workspace=workspace)

    assert len(workspace.cleanup_calls) == 1
    assert len(lease.release_calls) == 1


def test_lifecycle_termination_wins_over_a_teardown_termination() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace(cleanup_error=SystemExit("cleanup terminated"))

    # The executor's KeyboardInterrupt is the original termination and must
    # reach the caller unchanged, not be replaced by the teardown SystemExit.
    with pytest.raises(KeyboardInterrupt):
        _run(
            lease=lease,
            workspace=workspace,
            executor=FakeExecutor(error=KeyboardInterrupt("lifecycle terminated")),
        )

    assert len(workspace.cleanup_calls) == 1
    assert lease.release_calls == []


def test_process_level_termination_propagates_after_teardown() -> None:
    def probe(checkpoint: str) -> bool:
        if checkpoint == "post-workspace":
            raise _HardStop("terminated")
        return False

    lease = FakeLease()
    workspace = FakeWorkspace()

    with pytest.raises(_HardStop):
        _run(cancelled=probe, lease=lease, workspace=workspace)

    assert len(workspace.cleanup_calls) == 1
    assert len(lease.release_calls) == 1


# --------------------------------------------------------------------------
# Quarantine dominance
# --------------------------------------------------------------------------


def test_needs_decision_after_cleanup_failure_is_quarantined() -> None:
    workspace = FakeWorkspace(cleanup_error=OSError("device busy"))
    result = _run(
        validator=FakeValidator(observation=object()),
        workspace=workspace,
    )

    assert result.primary_status == "needs-decision"
    assert result.status == "quarantined"
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes
    assert result.cleanup_errors
    assert len(workspace.cleanup_calls) == 1


def test_needs_decision_after_ambiguous_release_is_quarantined() -> None:
    lease = _ambiguous_lease()
    result = _run(lease=lease)

    assert result.primary_status == "completed"
    assert result.status == "quarantined"
    assert "lease.release-ambiguous" in result.reason_codes
    assert result.release_errors
    assert len(lease.release_calls) == 1


def test_pre_resource_needs_decision_stays_needs_decision() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    result = _run(_pilot_input(schema_version="9.9"), lease=lease, workspace=workspace)

    assert result.primary_status == "needs-decision"
    assert result.status == "needs-decision"
    assert lease.acquire_calls == []
    assert workspace.create_calls == []
    assert result.lease_acquired is False
    assert result.workspace_created is False
    assert result.executor_called is False


def test_stale_preflight_stays_stale_when_no_resource_was_acquired() -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    result = _run(
        _pilot_input(source_head_sha="c" * 40), lease=lease, workspace=workspace
    )

    assert result.primary_status == "stale"
    assert result.status == "stale"
    assert lease.acquire_calls == []
    assert workspace.create_calls == []
    assert result.lease_acquired is False
    assert result.workspace_created is False


# --------------------------------------------------------------------------
# Module boundaries
# --------------------------------------------------------------------------


def _module_tree() -> ast.Module:
    return ast.parse(inspect.getsource(pilot_module))


def _imported_roots() -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(_module_tree()):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _imported_names() -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_module_tree()):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def test_module_has_no_io_network_persistence_or_clock_imports() -> None:
    assert _imported_roots().isdisjoint(
        {
            "asyncio",
            "boto3",
            "concurrent",
            "datetime",
            "github",
            "google",
            "http",
            "multiprocessing",
            "os",
            "pathlib",
            "queue",
            "requests",
            "shutil",
            "signal",
            "socket",
            "sqlalchemy",
            "sqlite3",
            "subprocess",
            "tempfile",
            "threading",
            "time",
            "urllib",
        }
    )


def test_module_never_imports_retry_manager_or_the_legacy_executor() -> None:
    names = _imported_names()
    assert not any("RetryManager" in name for name in names)
    assert not any(name.endswith("execution.executor") for name in names)
    assert not any("retry" in name.lower() for name in names)


def test_module_defines_no_queue_daemon_or_persistence_calls() -> None:
    banned_calls = {
        "Queue",
        "Thread",
        "Process",
        "connect",
        "daemon",
        "open",
        "sleep",
        "spawn",
        "urlopen",
    }
    called: set[str] = set()
    for node in ast.walk(_module_tree()):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Name):
            called.add(function.id)
        elif isinstance(function, ast.Attribute):
            called.add(function.attr)
    assert called.isdisjoint(banned_calls)


def test_module_reuses_only_canonical_upstream_apis() -> None:
    roots = _imported_roots()
    assert roots <= {
        "__future__",
        # workflow_scheduler.canonical: single owner of canonical JSON bytes
        # and semantic digests (exact-dedup consolidation, #1729).
        "canonical",
        "dataclasses",
        "hashlib",
        "json",
        "scripts",
        "typing",
        "workflow_scheduler",
    }


# --------------------------------------------------------------------------
# Additive validation-only execution mode (#707)
# --------------------------------------------------------------------------


def _validation_only_input(**changes) -> SingleIssuePilotInput:
    values: dict[str, object] = {"execution_mode": VALIDATION_ONLY_EXECUTION_MODE}
    values.update(changes)
    return _pilot_input(**values)


def _run_validation_only(pilot_input=None, **adapters) -> SingleIssuePilotResult:
    """Run the one canonical lifecycle in validation-only mode.

    No executor is supplied at all: the mode makes executor authority absent
    rather than substituting a no-op adapter for a real one.
    """
    return run_single_issue_pilot(
        pilot_input if pilot_input is not None else _validation_only_input(),
        lease=adapters.pop("lease", None) or FakeLease(),
        workspace=adapters.pop("workspace", None) or FakeWorkspace(),
        validator=adapters.pop("validator", None) or FakeValidator(),
        cancelled=adapters.pop("cancelled", None) or never_cancelled,
    )


def test_omitted_execution_mode_defaults_to_standard_behavior() -> None:
    supplied = _pilot_input()
    assert supplied.execution_mode == STANDARD_EXECUTION_MODE

    executor = FakeExecutor()
    result = _run(supplied, executor=executor)

    assert result.execution_mode == STANDARD_EXECUTION_MODE
    assert result.status == "completed"
    assert result.executor_dispatch_attempts == 1
    assert result.executor_called is True
    assert result.executor_started is True
    assert result.termination_confirmed is True
    assert len(executor.calls) == 1


def test_validation_only_completes_without_dispatching_any_executor() -> None:
    lease, workspace, validator = FakeLease(), FakeWorkspace(), FakeValidator()

    result = _run_validation_only(lease=lease, workspace=workspace, validator=validator)

    assert result.status == "completed"
    assert result.primary_status == "completed"
    assert result.execution_mode == VALIDATION_ONLY_EXECUTION_MODE
    assert result.executor_dispatch_attempts == 0
    assert result.executor_called is False
    assert result.executor_started is False
    assert result.validation_attempts == 1
    assert result.validation_attempted is True
    assert result.validation_passed is True
    assert result.possible_partial_effects is False
    assert result.completed_tests == REQUIRED_TESTS
    assert result.reason_codes == ()
    assert result.primary_error is None
    assert len(lease.acquire_calls) == 1
    assert len(lease.release_calls) == 1
    assert len(workspace.create_calls) == 1
    assert len(workspace.inspect_calls) == 1
    assert len(workspace.cleanup_calls) == 1
    assert len(validator.calls) == 1


def test_validation_only_never_claims_executor_termination_confirmation() -> None:
    result = _run_validation_only()

    assert result.termination_confirmed is False
    # A completed validation-only result may not be rewritten into one that
    # claims a confirmed process termination that never happened.
    with pytest.raises(ValueError, match="success invariant"):
        replace(result, termination_confirmed=True)


@pytest.mark.parametrize(
    "forged",
    [
        {"executor_called": True},
        {"executor_started": True},
        {"executor_dispatch_attempts": 1},
    ],
)
def test_validation_only_completion_cannot_forge_executor_evidence(forged) -> None:
    result = _run_validation_only()
    with pytest.raises(ValueError, match="success invariant"):
        replace(result, **forged)


@pytest.mark.parametrize(
    "forged",
    [
        {"executor_called": False},
        {"executor_started": False},
        {"executor_dispatch_attempts": 0},
        {"termination_confirmed": False},
    ],
)
def test_standard_completion_still_requires_executor_evidence(forged) -> None:
    result = _run()
    with pytest.raises(ValueError, match="success invariant"):
        replace(result, **forged)


def test_validation_only_runs_the_bound_validation_exactly_once() -> None:
    validator = FakeValidator()
    result = _run_validation_only(validator=validator)

    assert len(validator.calls) == 1
    assert validator.calls[0].plan_id == validation_plan_id(PLAN)
    assert validator.calls[0].required_tests == REQUIRED_TESTS
    assert result.validation_attempts == 1


def test_validation_only_refuses_a_supplied_executor() -> None:
    executor = FakeExecutor()
    with pytest.raises(TypeError, match="validation-only"):
        run_single_issue_pilot(
            _validation_only_input(),
            lease=FakeLease(),
            workspace=FakeWorkspace(),
            executor=executor,
            validator=FakeValidator(),
            cancelled=never_cancelled,
        )
    assert executor.calls == []


def test_standard_mode_still_requires_a_supplied_executor() -> None:
    lease, workspace, validator = FakeLease(), FakeWorkspace(), FakeValidator()
    with pytest.raises(TypeError, match="standard mode"):
        run_single_issue_pilot(
            _pilot_input(),
            lease=lease,
            workspace=workspace,
            validator=validator,
            cancelled=never_cancelled,
        )
    assert lease.acquire_calls == []
    assert workspace.create_calls == []
    assert validator.calls == []


def test_unsupported_execution_mode_is_rejected_at_input_construction() -> None:
    with pytest.raises(ValueError, match="execution mode"):
        _pilot_input(execution_mode="dry-run")


def test_drifted_execution_mode_needs_decision_before_any_adapter() -> None:
    supplied = _pilot_input()
    object.__setattr__(supplied, "execution_mode", "dry-run")
    lease, workspace, validator = FakeLease(), FakeWorkspace(), FakeValidator()
    executor = FakeExecutor()

    result = _run(
        supplied,
        lease=lease,
        workspace=workspace,
        executor=executor,
        validator=validator,
    )

    assert result.status == "needs-decision"
    assert "contract.unsupported" in result.reason_codes
    assert result.phase == "input-validation"
    assert lease.acquire_calls == []
    assert workspace.create_calls == []
    assert executor.calls == []
    assert validator.calls == []


@pytest.mark.parametrize(
    "checkpoint", ["pre-lease", "post-lease", "post-workspace", "pre-executor"]
)
def test_validation_only_preserves_every_cancellation_checkpoint(checkpoint) -> None:
    lease, workspace, validator = FakeLease(), FakeWorkspace(), FakeValidator()
    result = _run_validation_only(
        lease=lease,
        workspace=workspace,
        validator=validator,
        cancelled=cancel_at(checkpoint),
    )

    assert result.status == "cancelled"
    assert result.cancellation_requested is True
    assert result.executor_dispatch_attempts == 0
    assert validator.calls == []
    if checkpoint == "pre-lease":
        assert lease.acquire_calls == []
        assert workspace.create_calls == []
    else:
        assert len(lease.acquire_calls) == 1
        assert len(lease.release_calls) == 1


def test_validation_only_cancellation_during_validation_is_preserved() -> None:
    validator = FakeValidator(
        observation=_validation_observation(
            attempted=True, passed=False, reason="cancelled during validation"
        )
    )
    lease = FakeLease()
    result = _run_validation_only(lease=lease, validator=validator)

    assert result.status == "failed"
    assert "validation.failed" in result.reason_codes
    assert result.executor_dispatch_attempts == 0
    assert len(lease.release_calls) == 1


def test_validation_only_validation_failure_stays_explicit() -> None:
    result = _run_validation_only(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True, passed=False, reason="required tests failed"
            )
        )
    )
    assert result.status == "failed"
    assert result.primary_error == "required tests failed"
    assert result.validation_attempts == 1


def test_validation_only_missing_required_test_is_failed() -> None:
    result = _run_validation_only(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True, passed=True, completed_tests=()
            )
        )
    )
    assert result.status == "failed"
    assert "validation.required-tests-missing" in result.reason_codes


def test_validation_only_validation_error_without_terminal_evidence_is_quarantined() -> None:
    result = _run_validation_only(validator=FakeValidator(error=RuntimeError("boom")))
    assert result.status == "quarantined"
    assert "validation.error" in result.reason_codes


def test_validation_only_unsupported_observation_quarantines_without_terminal_evidence() -> None:
    result = _run_validation_only(validator=FakeValidator(observation=object()))
    assert result.status == "quarantined"
    assert "validation.error" in result.reason_codes


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ((".github/workflows/ci.yml",), "changed-paths.forbidden"),
        (("src/unapproved.py",), "changed-paths.out-of-allowlist"),
    ],
)
def test_validation_only_still_contains_changed_paths_after_validation(
    changed, reason
) -> None:
    result = _run_validation_only(
        validator=FakeValidator(
            observation=_validation_observation(
                attempted=True,
                passed=True,
                completed_tests=REQUIRED_TESTS,
                changed_paths=changed,
            )
        )
    )
    assert result.status == "quarantined"
    assert reason in result.reason_codes
    assert result.phase == "post-validation-path-check"
    assert result.executor_dispatch_attempts == 0


def test_validation_only_workspace_rejection_blocks_before_validation() -> None:
    validator = FakeValidator()
    result = _run_validation_only(
        workspace=FakeWorkspace(inspection=_inspection(clean=False)),
        validator=validator,
    )
    assert result.status == "blocked"
    assert "workspace.dirty" in result.reason_codes
    assert validator.calls == []


def test_validation_only_cleanup_failure_is_quarantined() -> None:
    result = _run_validation_only(
        workspace=FakeWorkspace(
            cleanup=WorkspaceCleanup(filesystem_removed=False, metadata_removed=True)
        )
    )
    assert result.status == "quarantined"
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes
    assert result.workspace_cleanup_attempts == 1


def test_validation_only_release_failure_is_quarantined() -> None:
    result = _run_validation_only(lease=FakeLease(release_error=RuntimeError("no")))
    assert result.status == "quarantined"
    assert result.lease_release_attempts == 1
    assert result.release_errors


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_validation_only_process_termination_propagates_after_teardown(
    error_type,
) -> None:
    lease, workspace = FakeLease(), FakeWorkspace()

    class TerminatingValidator(FakeValidator):
        def validate(self, request):
            self.calls.append(request)
            raise error_type("process control")

    with pytest.raises(error_type):
        _run_validation_only(
            lease=lease, workspace=workspace, validator=TerminatingValidator()
        )

    # Validation-only mode dispatches no executor, but the validation adapter
    # may still have started a bounded subprocess before process control took
    # the call away. ``executor_called is False`` is therefore NOT proof that
    # no governed worker is alive, and the lease must not become available.
    assert len(workspace.cleanup_calls) == 1
    assert lease.release_calls == []


def test_validation_only_result_identity_is_deterministic_and_mode_bound() -> None:
    first = _run_validation_only()
    second = _run_validation_only()
    standard = _run()

    assert first.result_id == second.result_id
    assert single_issue_pilot_result_id(first) == first.result_id
    serialized = serialize_single_issue_pilot_result(first)
    assert serialized["execution_mode"] == VALIDATION_ONLY_EXECUTION_MODE
    assert serialized["executor_dispatch_attempts"] == 0
    assert serialized["executor_called"] is False
    assert serialized["executor_started"] is False
    # The mode is part of the canonical identity, so the two modes can never
    # share a result ID.
    assert first.result_id != standard.result_id
    # Re-labelling a completed validation-only result as standard cannot even
    # be constructed: it would claim executor evidence that does not exist.
    with pytest.raises(ValueError, match="success invariant"):
        replace(first, execution_mode=STANDARD_EXECUTION_MODE)
    # On a non-completed result the mode is still bound into the identity, so
    # re-labelling it is detected as tampering.
    failed = _run_validation_only(
        validator=FakeValidator(
            observation=_validation_observation(attempted=True, passed=False)
        )
    )
    with pytest.raises(ValueError, match="result ID mismatch"):
        serialize_single_issue_pilot_result(
            replace(failed, execution_mode=STANDARD_EXECUTION_MODE)
        )


def test_validation_only_carries_no_false_authority_and_never_retries() -> None:
    result = _run_validation_only()

    assert result.authoritative is False
    assert result.execution_authorized is False
    assert result.merge_authorized is False
    assert result.side_effects_authorized is False
    assert result.retry_attempted is False


def test_no_no_op_executor_or_second_lifecycle_exists() -> None:
    source = inspect.getsource(pilot_module)
    for forbidden_token in ("NoOpExecutor", "NullExecutor", "_drive_validation"):
        assert forbidden_token not in source
    # One lifecycle driver and one executor-dispatch step, for both modes.
    assert source.count("def _drive_lifecycle(") == 1
    assert source.count("def _dispatch_executor(") == 1
    assert source.count("_dispatch_executor(state, executor)") == 1
    assert source.count("def _run_validation(") == 1
    assert source.count("_run_validation(state, validator)") == 1


# --------------------------------------------------------------------------
# AOS-VALTERM1 (#1205): explicit validation-process termination evidence,
# at the pilot's own consumption boundary. #1205 does not implement the
# #1202 lease-release fence -- these tests prove the evidence is correctly
# wired all the way to PilotValidationObservation, ready for a future #1202
# refresh to consume, without changing this contract further.
# --------------------------------------------------------------------------


def test_valterm1_standard_mode_distinguishes_executor_from_validation_evidence() -> None:
    """#1205-9: executor and validation termination proof never collide."""
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded",
            started=True,
            termination_confirmed=True,
            changed_paths=CHANGED_PATHS,
        )
    )
    validation_observation = _validation_observation(
        attempted=True,
        passed=True,
        started=True,
        termination_confirmed=False,
        possible_partial_effects=True,
        completed_tests=REQUIRED_TESTS,
    )
    validator = FakeValidator(observation=validation_observation)

    result = _run(executor=executor, validator=validator)

    assert result.status == "quarantined"
    # The executor lane's own #759-backed termination proof is unaffected by
    # the validation lane's separate, weaker evidence.
    assert result.termination_confirmed is True
    # The validation lane's evidence lives on the observation the validator
    # actually returned, independent of the executor lane.
    assert len(validator.calls) == 1
    assert validation_observation.termination_confirmed is False
    assert validation_observation.possible_partial_effects is True


def test_valterm1_validation_only_call_return_is_not_terminal_proof() -> None:
    """#1205-8: the pilot completing is not proof every dispatched validation
    command confirmed termination -- ``executor_called is False`` in this
    mode makes that distinction more important, not less."""
    validation_observation = _validation_observation(
        attempted=True,
        passed=True,
        started=True,
        termination_confirmed=False,
        possible_partial_effects=True,
        completed_tests=REQUIRED_TESTS,
    )
    validator = FakeValidator(observation=validation_observation)

    result = _run_validation_only(validator=validator)

    # #1205 carries the evidence; it does not yet gate pilot status on it --
    # that policy belongs to #1202. Call-return-based status alone still
    # reads as ordinary success here.
    assert result.status == "quarantined"
    assert result.executor_called is False
    # The explicit evidence the validator actually returned says otherwise: a
    # future consumer reading it directly, instead of inferring safety from
    # status == "completed", would correctly treat this as unresolved.
    assert len(validator.calls) == 1
    assert validation_observation.termination_confirmed is False
    assert validation_observation.possible_partial_effects is True


def test_valterm1_forward_compatible_explicit_evidence_replaces_call_return() -> None:
    """#1205-18: a hypothetical future consumer can switch from "the call
    returned" to reading ``termination_confirmed`` directly, with no further
    change to this contract -- proving forward compatibility for #1202's
    eventual refresh away from ``validation_control_returned``."""
    for termination_confirmed, possible_partial_effects in ((True, False), (False, True)):
        observation = _validation_observation(
            attempted=True,
            passed=True,
            started=True,
            termination_confirmed=termination_confirmed,
            possible_partial_effects=possible_partial_effects,
            completed_tests=REQUIRED_TESTS,
        )
        validator = FakeValidator(observation=observation)

        result = _run_validation_only(validator=validator)

        # Call-return-based signal is identical in both scenarios...
        expected_status = "completed" if termination_confirmed and not possible_partial_effects else "quarantined"
        assert result.status == expected_status
        call_return_based_verdict = result.status == "completed"
        # ...but the explicit evidence correctly distinguishes them.
        explicit_evidence_based_verdict = observation.termination_confirmed
        assert explicit_evidence_based_verdict is termination_confirmed
        if not termination_confirmed:
            assert call_return_based_verdict == explicit_evidence_based_verdict


def test_valterm1_pilot_validation_observation_defaults_are_conservative() -> None:
    """A future/unaware ``ValidationAdapter`` that omits the new fields is
    read as unresolved, never as silently proven terminal."""
    bare = PilotValidationObservation(attempted=True, passed=True)
    assert bare.started is False
    assert bare.termination_confirmed is False
    assert bare.possible_partial_effects is False


def test_valterm1_field_names_match_executor_lane_vocabulary() -> None:
    """PilotValidationObservation reuses PilotExecutionObservation's own
    #759 vocabulary rather than inventing a parallel one."""
    executor_fields = set(PilotExecutionObservation.__dataclass_fields__)
    validation_fields = set(PilotValidationObservation.__dataclass_fields__)
    shared = {"started", "termination_confirmed", "possible_partial_effects"}
    assert shared <= executor_fields
    assert shared <= validation_fields
# AOS-LEASE1 (#1202): unresolved-termination lease fencing
#
# The lease may become newly available only when nothing was ever dispatched
# or when every dispatched lane proved terminal. These tests prove both the
# permitted and the withheld side, and that neither mode can be short-circuited
# by ``executor_called``.
# --------------------------------------------------------------------------


WITHHELD_CODE = "lease.release-withheld-unproven-termination"


def test_lease1_ordinary_contained_run_still_releases_exactly_once() -> None:
    """#1202-1: acquire -> terminal execution -> cleanup -> exact release."""
    lease = FakeLease()
    workspace = FakeWorkspace()

    result = _run(lease=lease, workspace=workspace)

    assert result.status == "completed"
    assert result.termination_confirmed is True
    assert result.validation_attempts == 1
    assert len(lease.release_calls) == 1
    assert result.lease_release_attempts == 1
    assert result.lease_released is True
    assert WITHHELD_CODE not in result.reason_codes
    # The release is the exact acquired identity, not a broadened one.
    released = lease.release_calls[0]
    assert released.lease_identity == result.lease_identity
    assert released.holder_identity == result.lease_holder_identity
    assert released.generation == result.lease_generation


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit])
def test_lease1_contained_process_control_with_live_descendant_withholds_lease(
    error_type,
) -> None:
    """#1202-5/6: process control past a started executor never frees the lease."""
    lease = FakeLease()
    workspace = FakeWorkspace()

    # Process-control exceptions must still propagate unchanged: they are never
    # converted into an ordinary result status just to simplify teardown.
    with pytest.raises(error_type):
        _run(
            lease=lease,
            workspace=workspace,
            executor=FakeExecutor(error=error_type("descendant still alive")),
        )

    assert lease.release_calls == []
    assert lease.acquire_calls  # exact active ownership is retained, not undone
    assert len(workspace.cleanup_calls) == 1


def test_lease1_unconfirmed_termination_cannot_report_release_or_availability() -> None:
    """#1202-8: unresolved termination + generic finalization is never a release."""
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="succeeded", started=True, termination_confirmed=False
        )
    )
    lease = FakeLease()

    result = _run(lease=lease, executor=executor)

    assert result.status == "quarantined"
    assert result.termination_confirmed is False
    assert lease.release_calls == []
    assert result.lease_released is False
    assert result.lease_release_attempts == 0
    assert WITHHELD_CODE in result.reason_codes
    assert "lease-release:withheld:termination-unresolved" in result.release_errors


def test_lease1_hard_stop_before_any_dispatch_still_releases_exactly() -> None:
    """#1202-7: nothing was dispatched, so no governed worker can exist."""

    def probe(checkpoint: str) -> bool:
        if checkpoint == "pre-executor":
            raise _HardStop("terminated before dispatch")
        return False

    lease = FakeLease()
    executor = FakeExecutor()
    validator = FakeValidator()

    with pytest.raises(_HardStop):
        _run(cancelled=probe, lease=lease, executor=executor, validator=validator)

    assert executor.calls == []
    assert validator.calls == []
    assert len(lease.release_calls) == 1


def test_lease1_pre_executor_cancellation_still_releases_exactly() -> None:
    lease = FakeLease()
    executor = FakeExecutor()

    result = _run(cancelled=cancel_at("pre-executor"), lease=lease, executor=executor)

    assert executor.calls == []
    assert result.executor_dispatch_attempts == 0
    assert result.validation_attempts == 0
    assert len(lease.release_calls) == 1
    assert result.lease_released is True


def test_lease1_validation_only_success_still_releases_exactly_once() -> None:
    """Validation-only mode keeps its ordinary release; the fence is not broad."""
    lease = FakeLease()

    result = _run_validation_only(lease=lease)

    assert result.status == "completed"
    assert result.executor_called is False
    assert result.validation_attempts == 1
    assert len(lease.release_calls) == 1
    assert result.lease_released is True


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_lease1_validation_only_process_control_withholds_despite_no_executor(
    error_type,
) -> None:
    """#1202: ``executor_called is False`` is not proof that nothing is alive.

    Validation-only mode dispatches no executor, but the validation adapter can
    still start a bounded subprocess. A process-control exception taken during
    that call leaves the validation lane unresolved, so the lease is withheld
    even though every executor field is false.
    """
    lease = FakeLease()

    class TerminatingValidator(FakeValidator):
        def validate(self, request):
            self.calls.append(request)
            raise error_type("process control during validation")

    validator = TerminatingValidator()
    with pytest.raises(error_type):
        _run_validation_only(lease=lease, validator=validator)

    assert len(validator.calls) == 1
    assert lease.release_calls == []


def test_lease1_standard_mode_validation_lane_is_fenced_independently() -> None:
    """A terminal executor does not excuse an unresolved validation lane."""
    lease = FakeLease()
    executor = FakeExecutor()

    class TerminatingValidator(FakeValidator):
        def validate(self, request):
            self.calls.append(request)
            raise KeyboardInterrupt("process control during validation")

    with pytest.raises(KeyboardInterrupt):
        _run(lease=lease, executor=executor, validator=TerminatingValidator())

    # The executor lane proved terminal; the validation lane did not.
    assert len(executor.calls) == 1
    assert lease.release_calls == []


def test_lease1_expected_validation_adapter_error_without_terminal_evidence_withholds() -> None:
    """An adapter exception cannot fabricate validation-process termination proof."""
    lease = FakeLease()

    result = _run(lease=lease, validator=FakeValidator(error=ValueError("bad plan")))

    assert result.status == "quarantined"
    assert lease.release_calls == []
    assert result.lease_released is False
    assert WITHHELD_CODE in result.reason_codes


def test_lease1_withheld_release_keeps_quarantine_dominant() -> None:
    """#1202-22: workspace/process uncertainty keeps quarantine dominant."""
    lease = FakeLease()
    workspace = FakeWorkspace(
        cleanup=WorkspaceCleanup(filesystem_removed=False, metadata_removed=False)
    )
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="failed", started=True, termination_confirmed=False
        )
    )

    result = _run(lease=lease, workspace=workspace, executor=executor)

    assert result.status == "quarantined"
    assert result.lease_released is False
    assert WITHHELD_CODE in result.reason_codes
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes


def test_lease1_fence_uses_explicit_lane_predicates_not_one_broad_flag() -> None:
    """The fence must not collapse into a single ``executor_called`` shortcut."""
    source = inspect.getsource(pilot_module)
    assert source.count("def _release_permitted(") == 1
    assert source.count("def _termination_proven(") == 1
    assert source.count("def _execution_started(") == 1
    assert "if not _release_permitted(state):" in source
    # Both dispatch lanes are consulted; neither is inferred from the other.
    assert "state.executor_dispatch_attempts and not state.termination_confirmed" in source
    assert "state.validation_started is None" in source


def test_lease1_no_takeover_expiry_or_retry_surface_was_introduced() -> None:
    source = inspect.getsource(pilot_module)
    for forbidden_token in (
        "force_release",
        "takeover",
        "steal",
        "heartbeat",
        "ttl",
        "expire",
        "automatic_retry",
    ):
        assert forbidden_token not in source.lower()


def test_lease1_validation_only_unexpected_error_withholds_and_quarantines() -> None:
    """The one non-hard-stop path that leaves the validation lane unresolved."""
    lease = FakeLease()

    result = _run_validation_only(
        lease=lease, validator=FakeValidator(error=_Boom("runner exploded"))
    )

    assert result.status == "quarantined"
    assert result.executor_called is False
    assert result.validation_attempts == 1
    assert lease.release_calls == []
    assert result.lease_released is False
    assert result.lease_release_attempts == 0
    assert WITHHELD_CODE in result.reason_codes


def test_lease1_withheld_release_always_forces_quarantine_precedence() -> None:
    """A withheld release is recorded as a release error, so quarantine wins."""
    result = _run(
        executor=FakeExecutor(
            observation=PilotExecutionObservation(
                outcome="succeeded", started=True, termination_confirmed=False
            )
        )
    )

    assert result.release_errors
    assert result.status == "quarantined"

    # The recorded release error alone is enough to make quarantine dominate,
    # independently of the executor and partial-effect signals: a withheld
    # release can never be downgraded to needs-decision or stale.
    state = pilot_module._PilotState(pilot_input=_pilot_input())
    state.release_errors.append("lease-release:withheld:termination-unresolved")
    state.quarantined = True
    state.primary_status = "needs-decision"

    assert pilot_module._side_effects_were_possible(state) is True
    assert pilot_module._final_status(state) == "quarantined"


# --------------------------------------------------------------------------
# Durable terminal disposition (#3333 once-only after restart)
# --------------------------------------------------------------------------


def test_completed_pilot_records_terminal_disposition_before_release() -> None:
    lease = FakeLease()
    result = _run(lease=lease)

    assert result.status == "completed"
    assert len(lease.terminal_record_calls) == 1
    grant, disposition = lease.terminal_record_calls[0]
    assert grant.lease_identity == result.lease_identity
    assert disposition == "completed"
    assert len(lease.release_calls) == 1


def test_failed_terminal_recording_withholds_release_and_quarantines() -> None:
    class _RefusingLease(FakeLease):
        def record_terminal_disposition(self, grant, disposition):
            return PilotLeaseTerminalRecord(
                recorded=False,
                lease_identity=grant.lease_identity,
                holder_identity=grant.holder_identity,
                generation=grant.generation,
                reason="store unavailable",
            )

    lease = _RefusingLease()
    result = _run(lease=lease)

    assert result.lease_released is False
    assert len(lease.release_calls) == 0
    assert "lease.terminal-record-failed" in result.reason_codes
    assert "lease.release-withheld-missing-terminal-record" in result.reason_codes
    assert result.status != "completed"
def test_long_cleanup_error_preserves_primary_outcome_and_independent_release():
    workspace = FakeWorkspace(cleanup_error=OSError("long cleanup failure " * 1000))
    lease = FakeLease()
    result = _run(workspace=workspace, lease=lease)

    assert result.status == "quarantined"
    assert result.primary_status == "completed"  # execution/validation succeeded
    assert result.workspace_cleanup_attempts == len(workspace.cleanup_calls) == 1
    assert result.lease_release_attempts == len(lease.release_calls) == 1
    assert result.lease_released
    assert "workspace.filesystem-cleanup-failed" in result.reason_codes
    assert result.cleanup_errors and len(result.cleanup_errors[0]) <= 4096


def test_validation_only_partial_effects_without_start_proof_are_quarantined():
    observation = _validation_observation(
        attempted=True,
        passed=True,
        started=False,
        termination_confirmed=False,
        possible_partial_effects=True,
        completed_tests=REQUIRED_TESTS,
    )
    lease, workspace = FakeLease(), FakeWorkspace()
    validator = FakeValidator(observation=observation)
    result = _run_validation_only(validator=validator, lease=lease, workspace=workspace)

    assert result.status == "quarantined"
    assert result.validation_attempts == len(validator.calls) == 1
    assert result.workspace_cleanup_attempts == len(workspace.cleanup_calls) == 1
    assert result.executor_dispatch_attempts == 0
    assert not result.executor_called
    assert not result.executor_started
    assert not result.termination_confirmed
    assert result.lease_release_attempts == 0
    assert not lease.release_calls
    assert "lease.release-withheld-unproven-termination" in result.reason_codes


@pytest.mark.parametrize("field", ["filesystem_removed", "metadata_removed"])
def test_cleanup_truthy_string_is_not_cleanup_proof(field):
    from dataclasses import replace

    cleanup = replace(WorkspaceCleanup(filesystem_removed=True, metadata_removed=True), **{field: "false"})
    workspace = FakeWorkspace(cleanup=cleanup)
    lease = FakeLease()
    result = _run(workspace=workspace, lease=lease)
    assert result.status == "quarantined"
    assert result.workspace_cleanup_attempts == len(workspace.cleanup_calls) == 1
    assert result.lease_release_attempts == len(lease.release_calls) == 1


@pytest.mark.parametrize("oversized", [False, True])
def test_release_observation_requires_boolean_proof_and_bounded_diagnostics(oversized):
    class Lease(FakeLease):
        def release(self, grant):
            from dataclasses import replace

            valid = super().release(grant)
            if oversized:
                return replace(valid, released=False, ambiguous=True, reason="ambiguous " * 1500)
            return replace(valid, released="false")

    lease = Lease()
    result = _run(lease=lease)
    assert result.status == "quarantined"
    assert not result.lease_released
    assert result.lease_release_attempts == len(lease.release_calls) == 1
    assert result.release_errors and len(result.release_errors[0]) <= 4096


def test_long_cleanup_observation_preserves_quarantine_and_release():
    cleanup = WorkspaceCleanup(filesystem_removed=False, metadata_removed=False, reason="cleanup " * 1500)
    lease = FakeLease()
    result = _run(workspace=FakeWorkspace(cleanup=cleanup), lease=lease)
    assert result.status == "quarantined"
    assert result.lease_released
    assert result.cleanup_errors and all(len(error) <= 4096 for error in result.cleanup_errors)


@pytest.mark.parametrize("field", ["attempted", "passed", "termination_confirmed"])
def test_validation_truthy_string_is_not_validation_proof(field):
    from dataclasses import replace

    observation = _validation_observation(
        attempted=True, passed=True, started=True, termination_confirmed=True,
        completed_tests=REQUIRED_TESTS,
    )
    validator = FakeValidator(observation=replace(observation, **{field: "false"}))
    lease = FakeLease()
    result = _run_validation_only(validator=validator, lease=lease)
    assert result.status == "quarantined"
    assert result.validation_attempts == 1
    assert result.lease_release_attempts == 0
    assert not result.executor_called and not result.termination_confirmed


def test_validation_partial_effects_are_not_dropped_from_receipt():
    validator = FakeValidator(observation=_validation_observation(
        attempted=True, passed=True, started=False, possible_partial_effects=True,
        completed_tests=REQUIRED_TESTS,
    ))
    result = _run_validation_only(validator=validator)
    assert result.status == "quarantined"
    assert result.possible_partial_effects


@pytest.mark.parametrize("change", [
    {"acquired": "false"},
    {"lease_identity": "pilot-lease:" + "0" * 64},
    {"generation": False},
])
def test_unbound_lease_grant_never_dispatches_or_releases(change):
    from dataclasses import replace

    class Lease(FakeLease):
        def acquire(self, request):
            return replace(super().acquire(request), **change)

    lease, workspace, executor = Lease(), FakeWorkspace(), FakeExecutor()
    result = _run(lease=lease, workspace=workspace, executor=executor)
    assert result.status == "quarantined"
    assert result.lease_acquire_attempts == 1
    assert not result.lease_acquired
    assert result.lease_release_attempts == 0
    assert not lease.release_calls
    assert not workspace.create_calls and not executor.calls


@pytest.mark.parametrize("change", [
    {"created": "false"},
    {"workspace_identity": "pilot-workspace:" + "0" * 64},
])
def test_unbound_workspace_never_dispatches_or_deletes(change):
    from dataclasses import replace

    class Workspace(FakeWorkspace):
        def create(self, request):
            return replace(super().create(request), **change)

    workspace, executor = Workspace(), FakeExecutor()
    result = _run(workspace=workspace, executor=executor)
    assert result.status == "quarantined"
    assert result.workspace_create_attempts == 1
    assert not result.workspace_created
    assert not workspace.cleanup_calls and not executor.calls
    assert result.lease_released  # independently bound lease, no worker dispatched


@pytest.mark.parametrize("field", ["resolved", "clean"])
def test_nonboolean_workspace_inspection_prevents_dispatch(field):
    workspace = FakeWorkspace(inspection=_inspection(**{field: "false"}))
    executor = FakeExecutor()
    result = _run(workspace=workspace, executor=executor)
    assert result.status == "quarantined"
    assert not result.workspace_safe and not executor.calls
    assert result.workspace_cleanup_attempts == len(workspace.cleanup_calls) == 1


def test_boolean_release_generation_does_not_count_as_generation_one():
    from dataclasses import replace

    class Lease(FakeLease):
        def release(self, grant):
            return replace(super().release(grant), generation=True)

    result = _run(lease=Lease())
    assert result.status == "quarantined"
    assert not result.lease_released


# DESLOP cluster 7ca40728b812c6d5: keep identical acquisition
# preflight behavior even though the lease and workspace remain separate owners.
@pytest.mark.parametrize(
    ("kind", "observation", "primary_status", "detail", "expected_error"),
    (
        ("lease", object(), "needs-decision", "lease-acquire:unsupported-observation", None),
        (
            "lease",
            PilotLeaseGrant(acquired=1, lease_identity="invalid", holder_identity="invalid", generation=1),
            "quarantined", "lease-acquire:unproven-acquisition", None,
        ),
        (
            "lease",
            PilotLeaseGrant(acquired=False, lease_identity="unused", holder_identity="unused", generation=0),
            "blocked", "lease-acquire:not-acquired", "lease not acquired",
        ),
        ("workspace", object(), "needs-decision", "workspace-create:unsupported-observation", None),
        (
            "workspace", WorkspaceHandle(created=1, workspace_identity="invalid"),
            "quarantined", "workspace-create:unproven-creation", None,
        ),
        (
            "workspace", WorkspaceHandle(created=False, workspace_identity="pilot-workspace:" + "0" * 64),
            "blocked", "workspace-create:not-created", "workspace not created",
        ),
    ),
    ids=["lease-unsupported","lease-unproven","lease-not-acquired","workspace-unsupported","workspace-unproven","workspace-not-created"],
)
def test_shared_resource_preflight_keeps_distinct_governed_outcomes(
    kind: str, observation: object, primary_status: str, detail: str,
    expected_error: str | None,
) -> None:
    lease = FakeLease(grant=observation) if kind == "lease" else FakeLease()
    workspace = FakeWorkspace(handle=observation) if kind == "workspace" else FakeWorkspace()
    executor = FakeExecutor()
    result = _run(lease=lease, workspace=workspace, executor=executor)

    assert result.primary_status == result.status == primary_status
    assert detail in result.details
    assert result.primary_error == expected_error
    assert len(lease.acquire_calls) == 1
    assert len(workspace.create_calls) == (0 if kind == "lease" else 1)
    assert executor.calls == []
    assert result.executor_dispatch_attempts == 0
    assert result.lease_release_attempts == (0 if kind == "lease" else 1)
    assert result.workspace_cleanup_attempts == 0
    assert workspace.cleanup_calls == []


@pytest.mark.parametrize(
    ("kind", "exc"),
    (
        ("lease", RuntimeError("lease store unavailable")),
        ("lease", OSError("lease read unavailable")),
        ("workspace", RuntimeError("workspace cannot create")),
        ("workspace", OSError("workspace disk unavailable")),
    ),
)
def test_shared_acquisition_catches_only_expected_adapter_failures(
    kind: str, exc: Exception
) -> None:
    lease = FakeLease(acquire_error=exc) if kind == "lease" else FakeLease()
    workspace = FakeWorkspace(create_error=exc) if kind == "workspace" else FakeWorkspace()
    result = _run(lease=lease, workspace=workspace)
    assert result.primary_status == result.status == "blocked"
    assert len(lease.acquire_calls) == 1
    assert result.reason_codes == (
        ("lease.acquisition-failed",) if kind == "lease"
        else ("workspace.creation-failed",)
    )
    assert result.primary_error == str(exc)
    assert result.executor_dispatch_attempts == 0
    assert result.lease_release_attempts == (0 if kind == "lease" else 1)


# DESLOP cluster 93b6869efee6f7fb: the three negative executor outcomes
# share the fence but must keep their exact status/reason/error contracts.
@pytest.mark.parametrize(
    (
        "outcome", "confirmed", "primary", "required_reason",
        "detail", "expected_error", "released",
    ),
    (
        (
            "timed-out", False, "quarantined", "executor.timeout",
            "executor-run:timed-out:termination-unconfirmed",
            "timeout without confirmed termination", False,
        ),
        (
            "timed-out", True, "timed-out", "executor.timeout",
            "executor-run:timed-out:termination-confirmed",
            "timeout with confirmed termination", True,
        ),
        (
            "cancelled", False, "quarantined", "cancellation.unconfirmed",
            "executor-run:cancelled:termination-unconfirmed",
            "cancellation without confirmed termination", False,
        ),
        (
            "cancelled", True, "cancelled", "cancellation.requested",
            "executor-run:cancelled:termination-confirmed", None, True,
        ),
        (
            "failed", False, "quarantined", "executor.failed",
            "executor-run:failed:termination-unconfirmed",
            "failure without confirmed termination", False,
        ),
        (
            "failed", True, "failed", "executor.failed",
            "executor-run:failed", "executor reported failure", True,
        ),
    ),
    ids=["timeout-unconfirmed","timeout-confirmed","cancel-unconfirmed","cancel-confirmed","failed-unconfirmed","failed-confirmed"],
)
def test_terminal_outcome_fence_preserves_failure_and_lease_semantics(
    outcome: str, confirmed: bool, primary: str, required_reason: str,
    detail: str, expected_error: str | None, released: bool,
) -> None:
    lease = FakeLease()
    workspace = FakeWorkspace()
    validator = FakeValidator()
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome=outcome, started=True, termination_confirmed=confirmed,
        )
    )
    result = _run(
        lease=lease, workspace=workspace, executor=executor, validator=validator,
    )
    assert result.primary_status == result.status == primary
    assert required_reason in result.reason_codes
    assert detail in result.details
    assert result.primary_error == expected_error
    assert result.termination_confirmed is confirmed
    assert result.lease_released is released
    assert len(lease.release_calls) == (1 if released else 0)
    assert len(workspace.cleanup_calls) == 1
    assert result.executor_dispatch_attempts == 1
    assert validator.calls == []
    if outcome == "cancelled":
        assert result.cancellation_requested is True
    if not confirmed:
        assert "executor.termination-unconfirmed" in result.reason_codes
        assert "lease.release-withheld-unproven-termination" in result.reason_codes


def test_unrecognized_executor_outcome_still_fails_closed_without_retry() -> None:
    lease = FakeLease()
    executor = FakeExecutor(
        observation=PilotExecutionObservation(
            outcome="unexpected-outcome", started=True, termination_confirmed=False,
        )
    )
    result = _run(lease=lease, executor=executor)
    assert result.primary_status == "needs-decision"
    assert result.status == "quarantined"
    assert "executor.termination-unconfirmed" in result.reason_codes
    assert "executor-run:unsupported-outcome:unexpected-outcome" in result.details
    assert len(executor.calls) == 1
    assert lease.release_calls == []
