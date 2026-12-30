"""Pure-local pre-PR validation packet preparation for AOS-AUTO1E (#754).

This stage consumes only the already-complete #753 approval/projection result and
explicit candidate/runtime evidence. It reuses the canonical candidate-bound
pre-PR validation subject and selector introduced by #1030. It never runs a
command, invokes a Scheduler lifecycle, or creates execution authority.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

from scripts.agent_os_execution_capabilities import (
    RepositoryIdentity,
    RepositoryStateEvidence,
    RequiredEnvironmentSpec,
)
from workflow_scheduler.governance.dev_validation_profiles import (
    validation_command_identities_bind,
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
from scripts.agent_os_remote_validation.selector import deserialize_pre_pr_validation_plan
from scripts.agent_os_remote_validation.models import paths_overlap
from scripts.agent_os_issue_acceptance.approved_execution_projection import ApprovedExecutionProjection

from .approval_stage import (
    ApprovalProjectionStageResult,
    ApprovalProjectionStageStatus,
)
from .stage_models import STAGE_SCHEMA_VERSION, require_exact_keys

if TYPE_CHECKING:
    from .pre_validation_stage import PreValidationCandidateInputs

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


class ValidationStageDisposition(str, Enum):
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
    inspected_file_count_limit: int = 10_000
    inspected_byte_limit: int = 50_000_000
    per_command_timeout_seconds: int = 30
    total_timeout_seconds: int = 300
    max_output_bytes: int = 65_536
    runtime_capability_available: bool = True
    execution_authorization_present: bool = False
    required_environment_spec: RequiredEnvironmentSpec | None = None
    execution_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    automatic_retry: Literal[False] = field(default=False, init=False)
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.repository_identity) is not RepositoryIdentity:
            raise TypeError("repository_identity must be exact RepositoryIdentity")
        if type(self.repository_state_evidence) is not RepositoryStateEvidence:
            raise TypeError("repository_state_evidence must be exact RepositoryStateEvidence")
        if self.repository_state_evidence.repository_identity != self.repository_identity:
            raise ValueError("repository_state_evidence identity must match repository_identity")
        if type(self.issue_number) is not int or self.issue_number <= 0:
            raise TypeError("issue_number must be a positive exact integer")
        if type(self.request_revision) is not int or self.request_revision <= 0:
            raise TypeError("request_revision must be a positive exact integer")
        for name in (
            "invocation_id",
            "candidate_branch",
            "created_at",
            "expires_at",
            "evaluated_at",
            "repository_root",
            "workspace_parent",
            "validation_bundle_id",
            "advisory_result_id",
            "advisory_render_id",
            "canonical_owner",
            "requesting_actor",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value:
                raise TypeError(f"{name} must be non-empty exact text")
        for name in ("candidate_sha", "tested_sha", "evaluator_sha"):
            value = getattr(self, name)
            if type(value) is not str or not _SHA40_RE.fullmatch(value):
                raise ValueError(f"{name} must be a full lowercase commit SHA")
        for name in ("expected_changed_paths", "required_tests"):
            value = getattr(self, name)
            if type(value) is not tuple or not all(type(item) is str and item for item in value):
                raise TypeError(f"{name} must be an exact tuple of non-empty strings")
            if value != tuple(sorted(set(value))):
                raise ValueError(f"{name} must be sorted and unique")
        for name in (
            "inspected_file_count_limit",
            "inspected_byte_limit",
            "per_command_timeout_seconds",
            "total_timeout_seconds",
            "max_output_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise TypeError(f"{name} must be a positive exact integer")
        if self.per_command_timeout_seconds > 30:
            raise ValueError("per-command timeout exceeds canonical 30-second ceiling")
        if self.total_timeout_seconds > 300:
            raise ValueError("total timeout exceeds canonical 300-second ceiling")
        if self.max_output_bytes > 65_536:
            raise ValueError("max_output_bytes exceeds canonical runtime ceiling")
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
        if self.required_environment_spec is not None and not (
            validation_command_identities_bind(
                self.required_environment_spec.required_validation_command_ids,
                self.required_tests,
            )
        ):
            raise ValueError(
                "required_environment_spec validation commands must match required_tests"
            )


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
        object.__setattr__(self, "reason_codes", tuple(sorted(set(self.reason_codes))))
        if self.disposition is ValidationStageDisposition.GO:
            if type(self.subject) is not PrePrValidationSubject or type(self.validation_plan) is not PrePrValidationPlan:
                raise ValueError("GO requires canonical subject and validation plan")
            if not self.subject_id or not self.validation_plan_id:
                raise ValueError("GO requires subject and plan identities")
        elif self.subject is not None or self.validation_plan is not None:
            raise ValueError("non-GO validation results cannot carry partial canonical objects")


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
    if not isinstance(result, ValidationStageResult):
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
    if not isinstance(reason_codes, list) or not all(
        isinstance(item, str) for item in reason_codes
    ):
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
        if type(evaluator_sha) is not str or not evaluator_sha:
            raise ValueError("evaluator_sha must be non-empty text")
        plan = deserialize_pre_pr_validation_plan(plan_payload)
        subject = plan.subject
        subject_id = pre_pr_validation_subject_id(subject)
        plan_id = pre_pr_validation_plan_id(plan)
        if subject_id != subject_id_payload:
            raise ValueError("subject_id does not match the canonical validation subject")
        if plan_id != plan_id_payload:
            raise ValueError("validation_plan_id does not match the canonical validation plan")
        return ValidationStageResult(
            disposition=disposition,
            subject=subject,
            validation_plan=plan,
            subject_id=subject_id,
            validation_plan_id=plan_id,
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

    return _prepare_bound_validation(approval_projection_stage_result, candidate_runtime_inputs)


def _prepare_bound_validation(
    upstream: ApprovalProjectionStageResult,
    inputs: CandidateRuntimeInputs | PreValidationCandidateInputs,
    *,
    first_run: bool = False,
) -> ValidationStageResult:
    """Bind approved facts once for the runtime and the first-run stage."""
    identity = inputs.repository_identity
    slug = f"{identity.owner}/{identity.repository}"
    state = inputs.repository_state_evidence
    base_facts: dict[str, Any] = dict(
        repository=slug, issue_number=inputs.issue_number, invocation_id=inputs.invocation_id,
        source_sha=inputs.candidate_sha, tested_sha=inputs.tested_sha,
        evaluator_sha=inputs.evaluator_sha, candidate_sha=inputs.candidate_sha,
    )

    def blocked(reason: str) -> ValidationStageResult:
        return _blocked(reason, **base_facts) if first_run else _blocked(reason)

    if upstream.status is not ApprovalProjectionStageStatus.COMPLETE:
        return blocked("upstream-projection-not-complete")
    projection = upstream.projection
    if type(projection) is not ApprovedExecutionProjection or projection.complete is not True:
        return blocked("upstream-projection-missing")
    if any(getattr(projection, name) is not False for name in (
        "authoritative", "execution_authorized", "side_effects_performed",
    )):
        return blocked("upstream-projection-authority")
    for name in ("approval_id", "projection_id", "implementation_contract_fingerprint",
                 "proposal_id", "repository_state_evidence_id"):
        value = getattr(projection, name)
        if type(value) is not str or not value.strip():
            return blocked(name.replace("_", "-") + "-missing")
    if type(projection.approval_revision_number) is not int or projection.approval_revision_number < 2:
        return blocked("approval-revision-invalid")
    if type(projection.repository) is not str or projection.repository.casefold() != slug.casefold():
        return blocked("repository-binding-mismatch")
    if not all(type(items) is tuple and all(type(item) is str and item for item in items)
               for items in (projection.allowed_files, projection.forbidden_paths)):
        return blocked("projection-paths-invalid")
    if type(projection.required_tests) is not tuple or not all(
        type(item) is str and item for item in projection.required_tests
    ):
        return blocked("projection-required-tests-invalid")
    if first_run and not inputs.expected_changed_paths:
        return blocked("expected-changed-paths-missing")
    if first_run and not inputs.required_tests:
        return blocked("required-tests-missing")
    if inputs.tested_sha != projection.tested_repository_sha:
        return blocked("tested-sha-mismatch")
    if inputs.evaluator_sha != projection.evaluator_commit_sha:
        return blocked("evaluator-sha-mismatch")
    if tuple(sorted(set(projection.required_tests))) != inputs.required_tests:
        return blocked("required-tests-mismatch")
    if state.tested_sha != inputs.tested_sha:
        return blocked("repository-evidence-tested-sha-mismatch")
    if first_run and state.evidence_id != projection.repository_state_evidence_id:
        return blocked("repository-state-evidence-id-mismatch")
    if first_run and state.head_ref in (inputs.candidate_branch, "refs/heads/" + inputs.candidate_branch):
        if inputs.candidate_sha != state.head_sha:
            return blocked("candidate-head-sha-mismatch")
    if any(paths_overlap(path, fence)
           for path in inputs.expected_changed_paths for fence in projection.forbidden_paths):
        return blocked("expected-changed-paths-forbidden")
    if any(path not in projection.allowed_files for path in inputs.expected_changed_paths):
        return blocked("expected-changed-paths-outside-allowlist")

    try:
        rules = load_rule_map()
    except OSError:
        return blocked("validation-rule-map-unavailable")
    except ValueError:
        return blocked("validation-rule-map-invalid")
    repository = rules.get("repository")
    if type(repository) is not str or repository.casefold() != slug.casefold():
        return blocked("validation-rule-repository-mismatch")
    try:
        subject = PrePrValidationSubject(
            repository=repository, issue_number=inputs.issue_number,
            invocation_id=inputs.invocation_id, base_branch=projection.base_branch,
            base_sha=projection.evaluated_repository_sha, branch=inputs.candidate_branch,
            expected_source_sha=inputs.candidate_sha, tested_sha=inputs.tested_sha,
            allowed_files=projection.allowed_files, forbidden_paths=projection.forbidden_paths,
            required_command_identities=inputs.required_tests,
            approval_id=projection.approval_id, approval_revision=projection.approval_revision_number,
            projection_id=projection.projection_id,
            implementation_contract_fingerprint=projection.implementation_contract_fingerprint,
            expected_changed_paths=inputs.expected_changed_paths,
            execution_mode="validation-only", candidate_bound=True,
        )
        subject_id = pre_pr_validation_subject_id(subject)
    except (TypeError, ValueError):
        return blocked("validation-subject-invalid")
    try:
        plan = select_pre_pr_validation_plan(subject, rules)
        plan_id = pre_pr_validation_plan_id(plan)
    except (TypeError, ValueError):
        return blocked("validation-plan-invalid")

    return ValidationStageResult(
        disposition=ValidationStageDisposition.GO, subject=subject, validation_plan=plan,
        subject_id=subject_id, validation_plan_id=plan_id,
        base_sha=subject.base_sha, **(base_facts | {"repository": repository}),
    )


def _blocked(
    reason: str, *, repository: str | None = None, issue_number: int | None = None,
    invocation_id: str | None = None, source_sha: str | None = None,
    tested_sha: str | None = None, evaluator_sha: str | None = None,
    candidate_sha: str | None = None,
) -> ValidationStageResult:
    return ValidationStageResult(
        disposition=ValidationStageDisposition.BLOCKED, subject=None, validation_plan=None,
        subject_id=None, validation_plan_id=None, repository=repository, issue_number=issue_number,
        invocation_id=invocation_id, base_sha=None, source_sha=source_sha, tested_sha=tested_sha,
        evaluator_sha=evaluator_sha, candidate_sha=candidate_sha, reason_codes=(reason,),
    )
