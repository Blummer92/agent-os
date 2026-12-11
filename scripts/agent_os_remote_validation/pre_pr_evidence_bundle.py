"""Additive PR-less evidence-bundle construction for #1985.

This module deliberately reuses ``ValidationEvidenceBundle`` and its canonical
content-addressed identity. It does not introduce a second evidence model and
it leaves the existing positive-PR v1.0 builder unchanged.
"""
from __future__ import annotations

from dataclasses import replace

from scripts.agent_os_execution_capabilities.approved_projection import (
    GOVERNED_PROJECTION_EVIDENCE_SCHEMA_VERSION,
    GovernedProjectionEvidenceResult,
)
from scripts.agent_os_execution_capabilities.models import (
    RepositoryEvidenceType,
    RepositoryIdentity,
)

from .evidence_bundle import (
    MAX_BUNDLE_SERIALIZED_BYTES,
    VALIDATION_EVIDENCE_BUNDLE_SCHEMA_NAME,
    VALIDATION_EVIDENCE_BUNDLE_SCHEMA_VERSION,
    SuppliedCommandResult,
    ValidationEvidenceBundle,
    _bundle_payload,
    _canonical_bytes,
    _bundle_authority,
    _bundle_id,
    _status_for,
    _validate_expectations,
    _validate_expected_projection,
    _timestamp,
    _validate_projection,
    _validate_results,
    _validate_wire_bundle,
    _reconstruct_repository_identity,
    _require_non_authorizing_bundle,
)
from .models import PrePrValidationPlan
from .selector import (
    compute_command_set_digest,
    deserialize_pre_pr_validation_plan,
    pre_pr_validation_plan_id,
    serialize_pre_pr_validation_plan,
)


def build_pre_pr_validation_evidence_bundle(
    governed_projection: GovernedProjectionEvidenceResult,
    validation_plan: PrePrValidationPlan,
    command_results: tuple[SuppliedCommandResult, ...],
    *,
    expected_repository: RepositoryIdentity,
    expected_repository_evidence_type: RepositoryEvidenceType,
    expected_proposal_id: str,
    expected_repository_state_evidence_id: str,
    runner_id: str,
    started_at: str,
    completed_at: str,
) -> ValidationEvidenceBundle:
    """Build the existing bundle type for one genuine PR-less validation plan."""
    if type(governed_projection) is not GovernedProjectionEvidenceResult:
        raise TypeError("governed_projection must be exact GovernedProjectionEvidenceResult")
    if type(validation_plan) is not PrePrValidationPlan:
        raise TypeError("validation_plan must be exact PrePrValidationPlan")
    if type(expected_repository) is not RepositoryIdentity:
        raise TypeError("expected_repository must be exact RepositoryIdentity")
    if type(expected_repository_evidence_type) is not RepositoryEvidenceType:
        raise TypeError("expected_repository_evidence_type must be exact RepositoryEvidenceType")
    if type(command_results) is not tuple:
        raise TypeError("command_results must be an exact tuple")
    for name, value in (
        ("expected_proposal_id", expected_proposal_id),
        ("expected_repository_state_evidence_id", expected_repository_state_evidence_id),
        ("runner_id", runner_id),
        ("started_at", started_at),
        ("completed_at", completed_at),
    ):
        if type(value) is not str or not value:
            raise TypeError(f"{name} must be non-empty exact text")

    subject = validation_plan.subject
    repository = f"{expected_repository.owner}/{expected_repository.repository}"
    if subject.repository.casefold() != repository.casefold():
        raise ValueError("pre-PR plan repository does not match expected repository")
    plan_id = pre_pr_validation_plan_id(validation_plan)
    command_digest = compute_command_set_digest(
        validation_plan.selector_version, validation_plan.commands
    )
    if command_digest != validation_plan.command_set_digest:
        raise ValueError("pre-PR plan command-set digest drift")

    expected: dict[str, object] = {
        "repository": expected_repository,
        "base_branch": subject.base_branch,
        "base_sha": subject.base_sha,
        "source_head_sha": subject.expected_source_sha,
        "tested_sha": subject.tested_sha,
        "repository_evidence_type": expected_repository_evidence_type,
        "projection_id": subject.projection_id,
        "proposal_id": expected_proposal_id,
        "approval_id": subject.approval_id,
        "repository_state_evidence_id": expected_repository_state_evidence_id,
        "implementation_contract_fingerprint": subject.implementation_contract_fingerprint,
        "selector_version": validation_plan.selector_version,
        "profile": validation_plan.profile,
        "command_set_digest": validation_plan.command_set_digest,
        "plan_id": plan_id,
        "runner_id": runner_id,
        "invocation_id": subject.invocation_id,
        "started_at": started_at,
        "completed_at": completed_at,
    }

    invalid: set[str] = set()
    incomplete: set[str] = set()
    details: set[str] = set()
    needs_decision: set[str] = set()
    _validate_expectations(expected, VALIDATION_EVIDENCE_BUNDLE_SCHEMA_VERSION, invalid)
    if governed_projection.status != "accepted":
        invalid.add("projection.not-accepted")
    _validate_projection(governed_projection, expected, invalid)
    bundle_start = _timestamp(started_at)
    bundle_end = _timestamp(completed_at)

    normalized = _validate_results(
        command_results,
        plan=validation_plan,
        expected=expected,
        bundle_start=bundle_start,
        bundle_end=bundle_end,
        invalid=invalid,
        incomplete=incomplete,
        details=details,
    )
    status, reasons = _status_for(
        invalid, needs_decision, incomplete, tuple(item.status for item in normalized)
    )
    preliminary = ValidationEvidenceBundle(
        schema_name=VALIDATION_EVIDENCE_BUNDLE_SCHEMA_NAME,
        schema_version=VALIDATION_EVIDENCE_BUNDLE_SCHEMA_VERSION,
        status=status,
        bundle_id="",
        repository_identity=expected_repository,
        pull_request=None,
        base_branch=subject.base_branch,
        base_sha=subject.base_sha,
        source_head_sha=subject.expected_source_sha,
        tested_sha=subject.tested_sha,
        repository_evidence_type=expected_repository_evidence_type,
        projection_id=subject.projection_id,
        proposal_id=expected_proposal_id,
        approval_id=subject.approval_id,
        repository_state_evidence_id=expected_repository_state_evidence_id,
        implementation_contract_fingerprint=subject.implementation_contract_fingerprint,
        selector_version=validation_plan.selector_version,
        profile=validation_plan.profile,
        command_set_digest=validation_plan.command_set_digest,
        plan_id=plan_id,
        runner_id=runner_id,
        invocation_id=subject.invocation_id,
        started_at=started_at,
        completed_at=completed_at,
        validation_plan=validation_plan,
        command_results=normalized,
        reason_codes=tuple(sorted(reasons)),
        details=tuple(sorted(details)),
    )
    return replace(preliminary, bundle_id=_bundle_id(_pre_pr_payload(preliminary, validation_plan)))


def serialize_pre_pr_validation_evidence_bundle(
    bundle: ValidationEvidenceBundle,
    validation_plan: PrePrValidationPlan | None = None,
) -> dict[str, object]:
    """Serialize a PR-less bundle while verifying plan and content identity."""
    if type(bundle) is not ValidationEvidenceBundle:
        raise TypeError("bundle must be exact ValidationEvidenceBundle")
    _require_non_authorizing_bundle(_bundle_authority(bundle))
    if bundle.pull_request is not None:
        raise ValueError("pre-PR validation evidence must not carry a pull request")
    plan = validation_plan if validation_plan is not None else bundle.validation_plan
    if type(plan) is not PrePrValidationPlan:
        raise TypeError("pre-PR bundle must carry an exact PrePrValidationPlan")
    if bundle.plan_id != pre_pr_validation_plan_id(plan):
        raise ValueError("pre-PR validation plan identity does not match bundle")
    payload = _pre_pr_payload(bundle, plan)
    expected = _bundle_id(payload)
    if bundle.bundle_id != expected:
        raise ValueError("validation evidence bundle ID mismatch")
    result = dict(payload)
    result["bundle_id"] = bundle.bundle_id
    if len(_canonical_bytes(result)) > MAX_BUNDLE_SERIALIZED_BYTES:
        raise ValueError("validation evidence bundle exceeds canonical size limit")
    return result


def pre_pr_validation_evidence_bundle_id(
    bundle: ValidationEvidenceBundle,
    validation_plan: PrePrValidationPlan | None = None,
) -> str:
    return str(
        serialize_pre_pr_validation_evidence_bundle(bundle, validation_plan)["bundle_id"]
    )


def reconstruct_pre_pr_validation_evidence_bundle(
    payload: object, *, expected_projection: GovernedProjectionEvidenceResult | None = None
) -> ValidationEvidenceBundle:
    """Reconstruct one canonical PR-less bundle without inventing PR identity."""
    payload = _validate_wire_bundle(payload)
    if payload["pull_request"] is not None:
        raise ValueError("pre-PR bundle pull_request must be null")
    plan = deserialize_pre_pr_validation_plan(payload["validation_plan"])
    if payload["plan_id"] != pre_pr_validation_plan_id(plan):
        raise ValueError("plan.plan-id-mismatch: pre-PR validation plan identity does not match bundle")
    repository = _reconstruct_repository_identity(payload["repository_identity"])
    if repository is None:
        raise ValueError("bundle.repository")
    try:
        evidence_type = RepositoryEvidenceType(payload.get("repository_evidence_type"))
    except (TypeError, ValueError) as exc:
        raise ValueError("repository_evidence_type is invalid") from exc

    _validate_expected_projection(payload, repository, evidence_type, expected_projection)
    raw_results = payload.get("command_results")
    if type(raw_results) is not list:
        raise ValueError("command_results must be a list")
    supplied: list[SuppliedCommandResult] = []
    for item in raw_results:
        if type(item) is not dict:
            raise ValueError("command_result must be an exact object")
        supplied.append(
            SuppliedCommandResult(
                plan_id=item.get("plan_id"),
                invocation_id=item.get("invocation_id"),
                runner_id=item.get("runner_id"),
                command_ordinal=item.get("command_ordinal"),
                command=item.get("command"),
                source_head_sha=item.get("source_head_sha"),
                tested_sha=item.get("tested_sha"),
                started_at=item.get("started_at"),
                completed_at=item.get("completed_at"),
                status=item.get("status"),
                exit_code=item.get("exit_code"),
                diagnostic_summary=item.get("diagnostic_summary"),
                diagnostic_truncated=item.get("diagnostic_truncated"),
            )
        )

    rebuilt = build_pre_pr_validation_evidence_bundle(
        _projection_from_plan_payload(payload, plan, repository, evidence_type),
        plan,
        tuple(supplied),
        expected_repository=repository,
        expected_repository_evidence_type=evidence_type,
        expected_proposal_id=str(payload.get("proposal_id")),
        expected_repository_state_evidence_id=str(payload.get("repository_state_evidence_id")),
        runner_id=str(payload.get("runner_id")),
        started_at=str(payload.get("started_at")),
        completed_at=str(payload.get("completed_at")),
    )
    if (rebuilt.status != payload["status"]
        or list(rebuilt.reason_codes) != payload["reason_codes"]
        or list(rebuilt.details) != payload["details"]):
        reasons = (*rebuilt.reason_codes, *rebuilt.details)
        raise ValueError("bundle.verdict-mismatch:" + ",".join(reasons))
    serialized = serialize_pre_pr_validation_evidence_bundle(rebuilt)
    if serialized != payload:
        raise ValueError("pre-PR validation evidence bundle is noncanonical")
    return rebuilt


def _projection_from_plan_payload(
    payload: dict[str, object],
    plan: PrePrValidationPlan,
    repository: RepositoryIdentity,
    evidence_type: RepositoryEvidenceType,
) -> GovernedProjectionEvidenceResult:
    subject = plan.subject
    return GovernedProjectionEvidenceResult(
        status="accepted",
        schema_version=GOVERNED_PROJECTION_EVIDENCE_SCHEMA_VERSION,
        projection_id=subject.projection_id,
        proposal_id=str(payload.get("proposal_id")),
        approval_id=subject.approval_id,
        repository_identity=repository,
        base_branch=subject.base_branch,
        base_sha=subject.base_sha,
        head_sha=subject.expected_source_sha,
        evaluated_sha=subject.base_sha,
        tested_sha=subject.tested_sha,
        repository_evidence_type=evidence_type,
        repository_state_evidence_id=str(payload.get("repository_state_evidence_id")),
        implementation_contract_fingerprint=subject.implementation_contract_fingerprint,
        reason_codes=(),
        details=(),
    )


def _pre_pr_payload(
    bundle: ValidationEvidenceBundle,
    validation_plan: PrePrValidationPlan,
) -> dict[str, object]:
    payload = _bundle_payload(replace(bundle, validation_plan=None))
    payload["pull_request"] = None
    payload["validation_plan"] = serialize_pre_pr_validation_plan(validation_plan)
    return payload


__all__ = [
    "build_pre_pr_validation_evidence_bundle",
    "pre_pr_validation_evidence_bundle_id",
    "reconstruct_pre_pr_validation_evidence_bundle",
    "serialize_pre_pr_validation_evidence_bundle",
]
