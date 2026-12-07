"""Pure-local pre-PR validation packet preparation for AOS-AUTO1E (#754).

This stage consumes only the already-complete #753 approval/projection result and
explicit candidate/runtime evidence. It reuses the canonical candidate-bound
pre-PR validation subject and selector introduced by #1030. It never runs a
command, invokes a Scheduler lifecycle, or creates execution authority.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, TYPE_CHECKING

from agent_os_execution_service.models import (
    MAX_INSPECTED_BYTE_COUNT,
    MAX_INSPECTED_FILE_COUNT,
    parse_canonical_utc,
)
from workflow_scheduler.execution.runtime_configuration import MAX_OUTPUT_BYTES, _directory

from scripts.agent_os_execution_capabilities import (
    RepositoryIdentity,
    RepositoryStateEvidence,
    RequiredEnvironmentSpec,
)
from scripts.agent_os_remote_validation import (
    PrePrValidationPlan,
    PrePrValidationSubject,
    load_rule_map,
    pre_pr_validation_plan_id,
    pre_pr_validation_subject_id,
    select_pre_pr_validation_plan,
    serialize_pre_pr_validation_plan,
)
from scripts.agent_os_execution_checkpoint.identity import canonical_content_id
from scripts.agent_os_issue_acceptance.approved_execution_projection import (
    ApprovedExecutionProjection,
    serialize_approved_execution_projection,
)
from scripts.agent_os_remote_validation.models import (
    PRE_PR_PER_COMMAND_TIMEOUT_SECONDS,
    PRE_PR_TOTAL_VALIDATION_TIMEOUT_SECONDS,
    _bounded_text,
    _validate_command_identities,
    _validate_identifier,
    _validate_path,
    _validate_ref,
    _validate_sha40,
    paths_overlap,
)
from scripts.agent_os_remote_validation.selector import deserialize_pre_pr_validation_plan

from .approval_stage import (
    ApprovalProjectionStageResult,
    ApprovalProjectionStageStatus,
)
from .stage_models import STAGE_SCHEMA_VERSION, require_exact_keys

if TYPE_CHECKING:
    from .pre_validation_stage import PreValidationCandidateInputs


class ValidationStageDisposition(str, Enum):
    """GO: canonical plan; NO_GO: refused approval; BLOCKED: missing or invalid
    evidence; NEEDS_DECISION: the upstream human approval decision is pending.
    """
    GO = "GO"
    NO_GO = "NO-GO"
    BLOCKED = "BLOCKED"
    NEEDS_DECISION = "NEEDS-DECISION"


@dataclass(frozen=True, slots=True, kw_only=True)
class CandidateRuntimeInputs:
    """Explicit candidate/runtime evidence; no field grants execution authority.

    Runtime-only values are carried here so ``execution_packet_stage`` can bind
    the canonical execution-service request and #1032 runtime-configuration
    seam without asking a caller to copy identities between intermediate
    objects. The evidence IDs are prior immutable evidence references; this
    stage never manufactures validation outcomes.
    """

    repository_identity: RepositoryIdentity
    repository_state_evidence: RepositoryStateEvidence
    issue_number: int
    invocation_id: str
    candidate_branch: str
    candidate_sha: str
    tested_sha: str
    evaluator_sha: str
    expected_changed_paths: tuple[str, ...]
    required_tests: tuple[str, ...]
    created_at: str
    expires_at: str
    evaluated_at: str
    repository_root: str
    workspace_parent: str
    validation_bundle_id: str
    advisory_result_id: str
    advisory_render_id: str
    request_revision: int = 1
    canonical_owner: str = "integration-manager"
    requesting_actor: str = "github-service-agent"
    inspected_file_count_limit: int = MAX_INSPECTED_FILE_COUNT
    inspected_byte_limit: int = MAX_INSPECTED_BYTE_COUNT
    per_command_timeout_seconds: int = PRE_PR_PER_COMMAND_TIMEOUT_SECONDS
    total_timeout_seconds: int = PRE_PR_TOTAL_VALIDATION_TIMEOUT_SECONDS
    max_output_bytes: int = MAX_OUTPUT_BYTES
    runtime_capability_available: bool = True
    execution_authorization_present: bool = False
    required_environment_spec: RequiredEnvironmentSpec | None = None
    execution_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    automatic_retry: Literal[False] = field(default=False, init=False)
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        _validate_candidate_facts(self)
        if type(self.request_revision) is not int or self.request_revision <= 0:
            raise TypeError("request_revision must be a positive exact integer")
        for name in ("canonical_owner", "requesting_actor"):
            _validate_identifier(name, getattr(self, name))
        created = parse_canonical_utc(self.created_at)
        expires = parse_canonical_utc(self.expires_at)
        parse_canonical_utc(self.evaluated_at)
        if expires <= created:
            raise ValueError("runtime-input-expiry-not-after-creation")
        for name in ("repository_root", "workspace_parent"):
            value = getattr(self, name)
            if type(value) is not str:
                raise TypeError(f"{name} must be exact text")
            _directory(value, name, require_exists=False)
        for name, prefix in (
            ("validation_bundle_id", "validation-evidence-bundle"),
            ("advisory_result_id", "advisory-evidence"),
            ("advisory_render_id", "advisory-render"),
        ):
            canonical_content_id(getattr(self, name), prefix, name)
        for name, ceiling in (
            ("inspected_file_count_limit", MAX_INSPECTED_FILE_COUNT),
            ("inspected_byte_limit", MAX_INSPECTED_BYTE_COUNT),
            ("per_command_timeout_seconds", PRE_PR_PER_COMMAND_TIMEOUT_SECONDS),
            ("total_timeout_seconds", PRE_PR_TOTAL_VALIDATION_TIMEOUT_SECONDS),
            ("max_output_bytes", MAX_OUTPUT_BYTES),
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise TypeError(f"{name} must be a positive exact integer")
            if value > ceiling:
                raise ValueError(f"{name} exceeds its canonical ceiling")
        if self.per_command_timeout_seconds > self.total_timeout_seconds:
            raise ValueError("per-command-timeout-exceeds-total-timeout")
        if type(self.runtime_capability_available) is not bool:
            raise TypeError("runtime_capability_available must be exact bool")
        if type(self.execution_authorization_present) is not bool:
            raise TypeError("execution_authorization_present must be exact bool")
        if (
            self.required_environment_spec is not None
            and type(self.required_environment_spec) is not RequiredEnvironmentSpec
        ):
            raise TypeError(
                "required_environment_spec must be exact RequiredEnvironmentSpec or None"
            )
        if (
            self.required_environment_spec is not None
            and self.required_environment_spec.required_validation_command_ids
            != self.required_tests
        ):
            raise ValueError(
                "required_environment_spec validation commands must match required_tests"
            )


def _validate_candidate_facts(self: CandidateRuntimeInputs | PreValidationCandidateInputs) -> None:
    if type(self.repository_identity) is not RepositoryIdentity:
        raise TypeError("repository_identity must be exact RepositoryIdentity")
    if type(self.repository_state_evidence) is not RepositoryStateEvidence:
        raise TypeError("repository_state_evidence must be exact RepositoryStateEvidence")
    if self.repository_state_evidence.repository_identity != self.repository_identity:
        raise ValueError("repository_state_evidence identity must match repository_identity")
    if type(self.issue_number) is not int or self.issue_number <= 0:
        raise TypeError("issue_number must be a positive exact integer")
    _validate_identifier("invocation_id", self.invocation_id)
    _validate_ref("candidate_branch", self.candidate_branch)
    for name in ("candidate_sha", "tested_sha", "evaluator_sha"):
        _validate_sha40(name, getattr(self, name))
    if type(self.expected_changed_paths) is not tuple:
        raise TypeError("expected_changed_paths must be an exact tuple")
    for path in self.expected_changed_paths:
        _validate_path(path)
    _validate_command_identities(self.required_tests)
    for name in ("expected_changed_paths", "required_tests"):
        value = getattr(self, name)
        if value != tuple(sorted(set(value))):
            raise ValueError(f"{name} must be sorted and unique")


@dataclass(frozen=True, slots=True, kw_only=True)
class ValidationStageResult:
    disposition: ValidationStageDisposition
    subject: PrePrValidationSubject | None
    validation_plan: PrePrValidationPlan | None
    subject_id: str | None
    validation_plan_id: str | None
    repository: str | None
    issue_number: int | None
    invocation_id: str | None
    base_sha: str | None
    source_sha: str | None
    tested_sha: str | None
    evaluator_sha: str | None
    candidate_sha: str | None
    reason_codes: tuple[str, ...] = field(default_factory=tuple)
    execution_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    automatic_retry: Literal[False] = field(default=False, init=False)
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.disposition) is not ValidationStageDisposition:
            raise TypeError("disposition must be ValidationStageDisposition")
        if type(self.reason_codes) is not tuple or not all(
            _bounded_text(code) and code == code.strip() for code in self.reason_codes
        ):
            raise ValueError("reason_codes must be an exact tuple of non-empty bounded strings")
        if self.reason_codes != tuple(sorted(set(self.reason_codes))):
            raise ValueError("reason_codes must be sorted and unique")
        if self.disposition is not ValidationStageDisposition.GO:
            if not self.reason_codes:
                raise ValueError("non-GO validation results require a reason code")
            if any(getattr(self, name) is not None for name in (
                "subject", "validation_plan", "subject_id", "validation_plan_id",
                "repository", "issue_number", "invocation_id", "base_sha",
                "source_sha", "tested_sha", "evaluator_sha", "candidate_sha",
            )):
                raise ValueError("non-GO validation results cannot carry partial canonical objects")
            return
        subject, plan = self.subject, self.validation_plan
        if type(subject) is not PrePrValidationSubject or type(plan) is not PrePrValidationPlan:
            raise ValueError("GO requires canonical subject and validation plan")
        if plan.subject != subject:
            raise ValueError("validation-plan-subject-mismatch")
        _validate_sha40("evaluator_sha", self.evaluator_sha)
        for name, expected in (
            ("subject_id", pre_pr_validation_subject_id(subject)),
            ("validation_plan_id", pre_pr_validation_plan_id(plan)),
            ("repository", subject.repository),
            ("issue_number", subject.issue_number),
            ("invocation_id", subject.invocation_id),
            ("base_sha", subject.base_sha),
            ("source_sha", subject.expected_source_sha),
            ("tested_sha", subject.tested_sha),
            ("candidate_sha", subject.expected_source_sha),
        ):
            observed = getattr(self, name)
            if type(observed) is not type(expected) or observed != expected:
                raise ValueError(f"{name} does not match canonical validation evidence")


_VALIDATION_STAGE_RESULT_PAYLOAD_KEYS = frozenset(
    {
        "schema_version",
        "disposition",
        "validation_plan",
        "subject_id",
        "validation_plan_id",
        "evaluator_sha",
        "reason_codes",
        "execution_authorized",
        "merge_authorized",
        "automatic_retry",
        "side_effects_performed",
    }
)


def validation_stage_result_to_dict(result: ValidationStageResult) -> dict[str, Any]:
    """Serialize one canonical ValidationStageResult.

    ``subject`` and the redundant scalar fields (``repository``,
    ``issue_number``, ``invocation_id``, ``base_sha``, ``source_sha``,
    ``tested_sha``, ``candidate_sha``) are not carried as independent payload
    fields: every one of them is always read straight off ``validation_plan``'s
    own carried subject, so ``validation_stage_result_from_dict`` rebuilds
    them from that single canonical object rather than trusting duplicated
    copies. ``validation_plan`` is delegated whole to the canonical
    ``PrePrValidationPlan`` transport, which already embeds its subject.
    """
    if type(result) is not ValidationStageResult:
        raise TypeError("result must be a ValidationStageResult")
    payload = {
        "schema_version": STAGE_SCHEMA_VERSION,
        "disposition": result.disposition.value,
        "validation_plan": (
            None
            if result.validation_plan is None
            else serialize_pre_pr_validation_plan(result.validation_plan)
        ),
        "subject_id": result.subject_id,
        "validation_plan_id": result.validation_plan_id,
        "evaluator_sha": result.evaluator_sha,
        "reason_codes": list(result.reason_codes),
        "execution_authorized": False,
        "merge_authorized": False,
        "automatic_retry": False,
        "side_effects_performed": False,
    }
    if validation_stage_result_from_dict(payload) != result:
        raise ValueError("result has noncanonical validation stage fields")
    return payload


def validation_stage_result_from_dict(payload: Mapping[str, Any]) -> ValidationStageResult:
    """Reconstruct one canonical ValidationStageResult, failing closed on drift.

    ``subject_id`` and ``validation_plan_id`` are re-derived from the
    reconstructed plan and its own carried subject and compared against the
    carried identities: a payload whose identity strings no longer match its
    own canonical objects is rejected rather than trusted.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("validation stage result must be a mapping")
    if payload.get("schema_version") != STAGE_SCHEMA_VERSION:
        raise ValueError("unsupported stage schema_version")
    require_exact_keys(
        payload, _VALIDATION_STAGE_RESULT_PAYLOAD_KEYS, "validation stage result"
    )
    for name in (
        "execution_authorized",
        "merge_authorized",
        "automatic_retry",
        "side_effects_performed",
    ):
        if payload[name] is not False:
            raise ValueError(f"{name} must be false")

    disposition = ValidationStageDisposition(payload["disposition"])
    plan_payload = payload["validation_plan"]
    subject_id_payload = payload["subject_id"]
    plan_id_payload = payload["validation_plan_id"]
    evaluator_sha = payload["evaluator_sha"]

    reason_codes = payload["reason_codes"]
    if type(reason_codes) is not list:
        raise ValueError("reason_codes must be a list of strings")

    if disposition is ValidationStageDisposition.GO:
        if (
            plan_payload is None
            or subject_id_payload is None
            or plan_id_payload is None
            or evaluator_sha is None
        ):
            raise ValueError(
                "GO disposition requires the canonical validation plan and identities"
            )
        plan = deserialize_pre_pr_validation_plan(plan_payload)
        subject = plan.subject
        return ValidationStageResult(
            disposition=disposition,
            subject=subject,
            validation_plan=plan,
            subject_id=subject_id_payload,
            validation_plan_id=plan_id_payload,
            repository=subject.repository,
            issue_number=subject.issue_number,
            invocation_id=subject.invocation_id,
            base_sha=subject.base_sha,
            source_sha=subject.expected_source_sha,
            tested_sha=subject.tested_sha,
            evaluator_sha=evaluator_sha,
            candidate_sha=subject.expected_source_sha,
            reason_codes=tuple(reason_codes),
        )

    if (
        plan_payload is not None
        or subject_id_payload is not None
        or plan_id_payload is not None
        or evaluator_sha is not None
    ):
        raise ValueError(
            "non-GO validation results must not carry canonical objects or identities"
        )
    return ValidationStageResult(
        disposition=disposition,
        subject=None,
        validation_plan=None,
        subject_id=None,
        validation_plan_id=None,
        repository=None,
        issue_number=None,
        invocation_id=None,
        base_sha=None,
        source_sha=None,
        tested_sha=None,
        evaluator_sha=None,
        candidate_sha=None,
        reason_codes=tuple(reason_codes),
    )


def prepare_validation_stage(
    approval_projection_stage_result: ApprovalProjectionStageResult,
    candidate_runtime_inputs: CandidateRuntimeInputs,
) -> ValidationStageResult:
    """Construct the canonical candidate-bound subject and validation plan only."""

    if type(approval_projection_stage_result) is not ApprovalProjectionStageResult:
        raise TypeError("approval_projection_stage_result must be exact ApprovalProjectionStageResult")
    if type(candidate_runtime_inputs) is not CandidateRuntimeInputs:
        raise TypeError("candidate_runtime_inputs must be exact CandidateRuntimeInputs")

    return _prepare_candidate_validation(approval_projection_stage_result, candidate_runtime_inputs)


def _prepare_candidate_validation(
    upstream: ApprovalProjectionStageResult,
    candidate_runtime_inputs: CandidateRuntimeInputs | PreValidationCandidateInputs,
) -> ValidationStageResult:
    """Construct the same subject and plan before or after prior evidence exists."""
    if upstream.status is ApprovalProjectionStageStatus.NEEDS_DECISION:
        return _blocked("upstream-projection-not-complete", ValidationStageDisposition.NEEDS_DECISION)
    if upstream.status is ApprovalProjectionStageStatus.REJECTED:
        return _blocked("upstream-approval-rejected", ValidationStageDisposition.NO_GO)
    if upstream.status is not ApprovalProjectionStageStatus.COMPLETE:
        return _blocked("upstream-projection-not-complete")
    projection = upstream.projection
    if type(projection) is not ApprovedExecutionProjection:
        return _blocked("upstream-projection-missing")
    try:
        serialize_approved_execution_projection(projection)
    except (TypeError, ValueError):
        return _blocked("projection-identity-invalid")
    approval = upstream.decision_revision
    if approval is None or (
        projection.approval_id != approval.approval_id
        or projection.approval_revision != approval.approval_revision
        or projection.approval_revision_number != approval.revision_number
    ):
        return _blocked("projection-approval-binding-mismatch")

    repository = projection.repository
    base_branch = projection.base_branch
    base_sha = projection.evaluated_repository_sha
    tested_sha = projection.tested_repository_sha
    evaluator_sha = projection.evaluator_commit_sha
    allowed_files = projection.allowed_files
    forbidden_paths = projection.forbidden_paths
    required_tests = projection.required_tests

    identity_repository = (
        f"{candidate_runtime_inputs.repository_identity.owner}/"
        f"{candidate_runtime_inputs.repository_identity.repository}"
    )
    if type(repository) is not str or repository.casefold() != identity_repository.casefold():
        return _blocked("repository-binding-mismatch")
    if candidate_runtime_inputs.tested_sha != tested_sha:
        return _blocked("tested-sha-mismatch")
    if candidate_runtime_inputs.evaluator_sha != evaluator_sha:
        return _blocked("evaluator-sha-mismatch")
    if candidate_runtime_inputs.required_tests != required_tests:
        return _blocked("required-tests-mismatch")
    if candidate_runtime_inputs.repository_state_evidence.tested_sha != tested_sha:
        return _blocked("repository-evidence-tested-sha-mismatch")
    # The approval owner binds evaluated_repository_sha to the observed head
    # and requested revision, not the observation's separate Git base_sha.
    observed = candidate_runtime_inputs.repository_state_evidence
    if observed.head_sha != base_sha or observed.requested_sha != base_sha:
        return _blocked("repository-evidence-evaluated-sha-mismatch")
    if observed.base_ref != base_branch:
        return _blocked("repository-evidence-base-branch-mismatch")
    if observed.evidence_id != projection.repository_state_evidence_id:
        return _blocked("projection-repository-evidence-mismatch")
    if any(
        paths_overlap(path, forbidden)
        for path in candidate_runtime_inputs.expected_changed_paths
        for forbidden in forbidden_paths
    ):
        return _blocked("expected-changed-paths-forbidden")
    if any(path not in allowed_files for path in candidate_runtime_inputs.expected_changed_paths):
        return _blocked("expected-changed-paths-outside-allowlist")

    try:
        subject = PrePrValidationSubject(
            repository=repository,
            issue_number=candidate_runtime_inputs.issue_number,
            invocation_id=candidate_runtime_inputs.invocation_id,
            base_branch=base_branch,
            base_sha=base_sha,
            branch=candidate_runtime_inputs.candidate_branch,
            expected_source_sha=candidate_runtime_inputs.candidate_sha,
            tested_sha=candidate_runtime_inputs.tested_sha,
            allowed_files=allowed_files,
            forbidden_paths=forbidden_paths,
            required_command_identities=required_tests,
            approval_id=projection.approval_id,
            approval_revision=projection.approval_revision_number,
            projection_id=projection.projection_id,
            implementation_contract_fingerprint=projection.implementation_contract_fingerprint,
            expected_changed_paths=candidate_runtime_inputs.expected_changed_paths,
            execution_mode="validation-only",
            candidate_bound=True,
        )
    except (TypeError, ValueError):
        return _blocked("validation-subject-invalid")
    try:
        rules = load_rule_map()
    except (OSError, ValueError):
        return _blocked("validation-rule-map-unavailable")
    try:
        plan = select_pre_pr_validation_plan(subject, rules)
    except (TypeError, ValueError):
        return _blocked("validation-plan-selection-failed")
    if type(plan) is not PrePrValidationPlan or plan.subject != subject:
        return _blocked("validation-plan-subject-mismatch")

    return ValidationStageResult(
        disposition=ValidationStageDisposition.GO,
        subject=subject,
        validation_plan=plan,
        subject_id=pre_pr_validation_subject_id(subject),
        validation_plan_id=pre_pr_validation_plan_id(plan),
        repository=repository,
        issue_number=candidate_runtime_inputs.issue_number,
        invocation_id=candidate_runtime_inputs.invocation_id,
        base_sha=base_sha,
        source_sha=candidate_runtime_inputs.candidate_sha,
        tested_sha=candidate_runtime_inputs.tested_sha,
        evaluator_sha=candidate_runtime_inputs.evaluator_sha,
        candidate_sha=candidate_runtime_inputs.candidate_sha,
    )


def _blocked(
    reason: str, disposition: ValidationStageDisposition = ValidationStageDisposition.BLOCKED
) -> ValidationStageResult:
    return ValidationStageResult(
        disposition=disposition,
        subject=None,
        validation_plan=None,
        subject_id=None,
        validation_plan_id=None,
        repository=None,
        issue_number=None,
        invocation_id=None,
        base_sha=None,
        source_sha=None,
        tested_sha=None,
        evaluator_sha=None,
        candidate_sha=None,
        reason_codes=(reason,),
    )
