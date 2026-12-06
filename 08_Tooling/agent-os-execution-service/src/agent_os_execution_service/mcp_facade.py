"""Bounded, non-authorizing ChatGPT MCP facade for Agent OS (#1966 / #1988).

This module is deliberately transport-neutral. It exposes finite tool contracts
that reuse existing Agent OS owners instead of creating a second router,
discovery index, repair model, Scheduler, lease, or write authority.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Callable, Literal, Mapping, Any, TypedDict

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_preflight import FailedRepairAttempt, RepairContext
from agent_memory_context_manager.repair_lesson_activation import activate_repair_retry_lessons
from agent_os_execution_service.execution_surface_availability import ExecutionSurfaceAvailabilityOutcome
from agent_os_execution_service.issue_start_lesson_preflight import selected_lesson_provenance
from agent_os_execution_service.failed_repair_admission import evaluate_failed_repair_admission
from scripts.agent_os_execution_interface.continuation_driver import (
    ContinuationDecision as DriverDecision,
    completion_continuation_payload,
    continuation_payload,
)
from scripts.agent_os_issue_acceptance.zero_job_validation_recovery import ZeroJobAdmissionEvidence
from agent_os_execution_service.failed_repair_admission import DiagnosticSurfaceEvidence
from scripts.agent_os_issue_acceptance.validation_failure_classifier import ValidationFailureEvidence
from agent_os_execution_service.validation_supersession import ValidationSupersessionEvidence
from workflow_scheduler.execution.recovery_progress import RecoverySemanticEvidence
from scripts.agent_os_execution_interface.mission_completion_admission import (
    evaluate_mission_completion_admission,
    validate_completion_repository,
)
from scripts.agent_os_issue_acceptance.satisfaction_snapshot import is_lowercase_hex_digest
from .executor_routing import ExecutorHandoff
from scripts.agent_os_execution_interface.post_selection_continuation import (
    ContinuationLineage,
    NonAbsorbedDomain,
    PostSelectionAttemptEvidence,
    PriorAttemptEffect,
    classify_post_selection_continuation,
)

_HANDOFF_PREFIX = "executor-handoff:"


class AgentOsContinuationPlan(TypedDict):
    status: Literal["agent-os-route", "needs-decision"]
    repository: str
    issue_number: int
    next_operation: Literal["discover-current-handoff", "resume-existing-handoff", "reconcile-currentness"]
    handoff_id: str | None
    ingress: str | None
    execution_authorized: Literal[False]
    github_writes_authorized: Literal[False]
    scheduler_invoked: Literal[False]
    side_effects_performed: Literal[False]
    agent_os_continuation: dict[str, object]


def _issue_number(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("issue_number must be a positive built-in integer")
    return value


def plan_agent_os_continuation(
    *,
    repository: str,
    issue_number: int,
    canonical_handoff_id: str | None = None,
    canonical_handoff: dict[str, object] | None = None,
) -> AgentOsContinuationPlan:
    """Use the existing content-bound handoff to reconcile an opaque ID."""
    repo = validate_completion_repository(repository)
    issue = _issue_number(issue_number)
    handoff_id = canonical_handoff_id
    reason = None
    operation: Literal["discover-current-handoff", "resume-existing-handoff", "reconcile-currentness"]
    if handoff_id is None:
        operation = "discover-current-handoff"
    else:
        operation = "reconcile-currentness"
        reason = _handoff_reconciliation_reason(repo, issue, handoff_id, canonical_handoff)
        if reason is None:
            operation = "resume-existing-handoff"
    if reason is not None:
        handoff_id = None
    return {
        "status": "needs-decision" if reason is not None else "agent-os-route",
        "repository": repo,
        "issue_number": issue,
        "next_operation": operation,
        "handoff_id": handoff_id,
        "ingress": f"/agent-os resume {handoff_id}" if handoff_id is not None else None,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "scheduler_invoked": False,
        "side_effects_performed": False,
        "agent_os_continuation": completion_continuation_payload(
            terminal=False, blocked=False, next_action=operation,
            reason_codes=(reason,) if reason is not None else (),
        ),
    }


def _handoff_reconciliation_reason(
    repository: str, issue: int, handoff_id: str, canonical_handoff: dict[str, object] | None
) -> str | None:
    if (
        type(handoff_id) is not str
        or not handoff_id.startswith(_HANDOFF_PREFIX)
        or not is_lowercase_hex_digest(handoff_id.removeprefix(_HANDOFF_PREFIX), 64)
    ):
        return "handoff-identity-invalid"
    if canonical_handoff is None:
        return "handoff-target-binding-not-proven"
    try:
        handoff = ExecutorHandoff.from_dict(canonical_handoff)
    except (TypeError, ValueError):
        return "handoff-evidence-invalid"
    if handoff.handoff_id != handoff_id:
        return "handoff-identity-mismatch"
    if (
        handoff.repository.casefold() != repository.casefold()
        or handoff.issue_or_handoff_identity != f"issue:{issue}"
    ):
        return "handoff-target-mismatch"
    return None


def activate_agent_os_failed_repair(*, repository: str, issue_number: int, attempt_id: str, failed_hypothesis: str, result_summary: str, task_reference: str, ecosystem_hints: tuple[str, ...] = (), language_hints: tuple[str, ...] = (), library_hints: tuple[str, ...] = (), capability_keywords: tuple[str, ...] = (), target_path_hints: tuple[str, ...] = (), canonical_rule_refs: tuple[str, ...] = (), known_knowledge_refs: tuple[str, ...] = (), specialized_knowledge_required: bool | None = None, execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None, repair_context: str = "failed-pr-repair") -> dict[str, object]:
    repo = validate_completion_repository(repository); issue = _issue_number(issue_number)
    if type(attempt_id) is not str or not attempt_id: raise ValueError("attempt_id must be non-empty exact text")
    try: context = RepairContext(repair_context)
    except ValueError as exc: raise ValueError("unsupported repair_context") from exc
    if context is RepairContext.NONE: raise ValueError("repair_context must identify a failed repair or CI diagnosis")
    request = CodingKnowledgeRequest(task_reference=task_reference, ecosystem_hints=ecosystem_hints, language_hints=language_hints, library_hints=library_hints, capability_keywords=capability_keywords, target_path_hints=target_path_hints, canonical_rule_refs=canonical_rule_refs, known_knowledge_refs=known_knowledge_refs, specialized_knowledge_required=specialized_knowledge_required)
    result = activate_repair_retry_lessons(request, FailedRepairAttempt(attempt_id, failed_hypothesis, result_summary), execute_read=execute_read, repair_context=context)
    return {"repository": repo, "issue_number": issue, "attempt_id": result.attempt.attempt_id, "retry_reentry_outcome": result.attempt.retry_reentry_outcome.value, "lesson_disposition": result.lesson_disposition.value, "lesson_retrieval_status": result.lesson_result.lesson_retrieval_status.value, "retrieval_diagnostics": dict(result.lesson_result.retrieval_diagnostics), "selection_reason_codes": list(result.lesson_result.selection_reason_codes[:5]), "candidate_count": result.lesson_result.candidate_count, "rejected_candidate_provenance": [dict(item) for item in result.lesson_result.rejected_candidate_provenance[:5]], "selected_lesson_ids": list(result.lesson_result.selected_lesson_ids), "selected_lessons": selected_lesson_provenance(result.lesson_result), "canonical_github_refs": list(result.lesson_result.canonical_github_refs), "mutation_admissible": result.boundary.mutation_admissible, "blocking_attempt_id": result.boundary.blocking_attempt_id, "reason_codes": list(result.boundary.reason_codes), "github_writes_authorized": False, "execution_authorized": False, "side_effects_performed": False}


def _required_attempt_id(value: object) -> str:
    """The current failed attempt the next mutation is for; missing or malformed fails closed.

    Mirrors the batch-continuation convention (``failed_repair_attempt_id`` must be
    a non-empty string and bind the exact attempt), so a stale activation for an
    earlier attempt can never be reused silently.
    """
    if type(value) is not str or not value.strip():
        raise ValueError("failed_repair_attempt_id must be non-empty exact text identifying the current failed attempt")
    return value


def admit_agent_os_failed_repair(*, activation_result: Mapping[str, object], failed_repair_attempt_id: str, check_state: str, required_check_configuration_state: str, review_state: str, branch_freshness: str, mergeability: str, current: RecoverySemanticEvidence | None = None, prior: RecoverySemanticEvidence | None = None, prior_transition_fingerprint: str | None = None, zero_job: ZeroJobAdmissionEvidence | None = None, diagnostics: DiagnosticSurfaceEvidence | None = None, validation_head: ValidationSupersessionEvidence | None = None, validation_failure: ValidationFailureEvidence | None = None) -> dict[str, object]:
    decision = evaluate_failed_repair_admission(activation_result=activation_result, failed_repair_attempt_id=_required_attempt_id(failed_repair_attempt_id), check_state=check_state, required_check_configuration_state=required_check_configuration_state, review_state=review_state, branch_freshness=branch_freshness, mergeability=mergeability, current=current, prior=prior, prior_transition_fingerprint=prior_transition_fingerprint, zero_job=zero_job, diagnostics=diagnostics, validation_head=validation_head, validation_failure=validation_failure)
    proceeds = decision.mutation_admissible or decision.bounded_continuation_admitted
    payload = asdict(decision); payload["reason_codes"] = list(decision.reason_codes); payload["agent_os_continuation"] = continuation_payload(DriverDecision(action=decision.next_action if proceeds else "", blocked=not proceeds, stalled=decision.recovery_stalled, reason_codes=decision.reason_codes)); return payload


def classify_agent_os_mission_completion(*, repository: str, issue_number: int, branch_exists: bool, implementation_commit_count: int, draft_pr_exists: bool, canonical_pr_readback_verified: bool, capable_route_available: bool, subordinate_writes_only: bool, implementation_pr_required: bool = False, live_consumer_required: bool = False, live_consumer_requirement_source: str | None = None, live_consumer_reachability_proven: bool = False, live_consumer_identity: str | None = None, live_consumer_evidence_source: str | None = None, live_consumer_evidence_current: bool = False, live_consumer_evidence_kind: str | None = None, successor_issue_number: int | None = None, successor_current: bool = False, successor_owns_residual_live_acceptance: bool = False, canonical_pr_readback_binding: str | None = None, live_consumer_observation_binding: str | None = None, assignment_goal: str = "engineering-verified", canonical_issue_body: str | None = None, satisfaction: dict[str, object] | None = None, current_issue_body_digest: str | None = None, current_pr_head_sha: str | None = None, satisfaction_head_sha: str | None = None, validation_status: str = "unknown", validation_head_sha: str | None = None, independent_qa_required: bool = True, independent_qa_status: str = "unknown", independent_qa_head_sha: str | None = None) -> dict[str, object]:
    decision = evaluate_mission_completion_admission(repository=validate_completion_repository(repository), issue_number=_issue_number(issue_number), branch_exists=branch_exists, implementation_commit_count=implementation_commit_count, draft_pr_exists=draft_pr_exists, canonical_pr_readback_verified=canonical_pr_readback_verified, capable_route_available=capable_route_available, subordinate_writes_only=subordinate_writes_only, implementation_pr_required=implementation_pr_required, live_consumer_required=live_consumer_required, live_consumer_requirement_source=live_consumer_requirement_source, live_consumer_reachability_proven=live_consumer_reachability_proven, live_consumer_identity=live_consumer_identity, live_consumer_evidence_source=live_consumer_evidence_source, live_consumer_evidence_current=live_consumer_evidence_current, live_consumer_evidence_kind=live_consumer_evidence_kind, successor_issue_number=successor_issue_number, successor_current=successor_current, successor_owns_residual_live_acceptance=successor_owns_residual_live_acceptance, canonical_pr_readback_binding=canonical_pr_readback_binding, live_consumer_observation_binding=live_consumer_observation_binding, assignment_goal=assignment_goal, canonical_issue_body=canonical_issue_body, satisfaction=satisfaction, current_issue_body_digest=current_issue_body_digest, current_pr_head_sha=current_pr_head_sha, satisfaction_head_sha=satisfaction_head_sha, validation_status=validation_status, validation_head_sha=validation_head_sha, independent_qa_required=independent_qa_required, independent_qa_status=independent_qa_status, independent_qa_head_sha=independent_qa_head_sha)
    payload = asdict(decision); payload["reason_codes"] = list(decision.reason_codes); payload["agent_os_continuation"] = completion_continuation_payload(terminal=decision.completion_admissible, blocked=(not decision.completion_admissible and not decision.capable_route_available), next_action=decision.next_action, reason_codes=decision.reason_codes); return payload

def classify_agent_os_continuation(*, repository: str, issue_number: int, operation_id: str, surface_outcome: str, approved_alternative_capability: str | None = None, branch: str | None = None, pull_request: int | None = None, checkpoint_id: str | None = None, lease_id: str | None = None, prior_effect: str = "none-proven", target_identity_reacquired: bool = False, requires_exact_blob_identity: bool = False, exact_blob_identity_reacquired: bool = False, runtime_surface_transition: bool = False, evidence_compatibility_confirmed: bool = False, active_foreign_lease: bool = False, equivalent_transition_repeated: bool = False, material_decision_required: bool = False, alternative_widens_authority: bool = False, non_absorbed_domain: str | None = None, prior_transition_issue_number: int | None = None) -> dict[str, object]:
    repo = validate_completion_repository(repository); issue = _issue_number(issue_number)
    if type(operation_id) is not str or not operation_id: raise ValueError("operation_id must be non-empty exact text")
    try: outcome = ExecutionSurfaceAvailabilityOutcome(surface_outcome); effect = PriorAttemptEffect(prior_effect); domain = None if non_absorbed_domain is None else NonAbsorbedDomain(non_absorbed_domain)
    except ValueError as exc: raise ValueError("unsupported finite Agent OS continuation value") from exc
    if prior_transition_issue_number is not None:
        prior_issue = _issue_number(prior_transition_issue_number)
        if prior_issue != issue and equivalent_transition_repeated is True:
            equivalent_transition_repeated = False
    decision = classify_post_selection_continuation(PostSelectionAttemptEvidence(operation_id=operation_id, lineage=ContinuationLineage(repository=repo, issue_number=issue, branch=branch, pull_request=pull_request, checkpoint_id=checkpoint_id, lease_id=lease_id), surface_outcome=outcome, approved_alternative_capability=approved_alternative_capability, alternative_widens_authority=alternative_widens_authority, prior_effect=effect, target_identity_reacquired=target_identity_reacquired, requires_exact_blob_identity=requires_exact_blob_identity, exact_blob_identity_reacquired=exact_blob_identity_reacquired, runtime_surface_transition=runtime_surface_transition, evidence_compatibility_confirmed=evidence_compatibility_confirmed, active_foreign_lease=active_foreign_lease, equivalent_transition_repeated=equivalent_transition_repeated, material_decision_required=material_decision_required, non_absorbed_domain=domain))
    payload = asdict(decision); payload["classification"] = decision.classification.value; payload["reason_codes"] = [item.value for item in decision.reason_codes]; payload["obligations"] = [item.value for item in decision.obligations]; payload["lineage"] = asdict(decision.lineage)
    # #3485 R1: project the #1237 decision into the canonical host payload like
    # every sibling completion site, so continuation consumers see one schema.
    # This classifier never admits mission completion (that is
    # classify_agent_os_mission_completion's domain), so terminal stays False;
    # blocked mirrors the decision's own blocker field, which the classifier
    # sets only when no capable authorized route exists.
    payload["agent_os_continuation"] = completion_continuation_payload(terminal=False, blocked=decision.blocker is not None, next_action="continue-with-approved-alternative" if decision.continue_automatically else "halt-no-capable-authorized-route" if decision.blocker is not None else "discharge-continuation-obligations", reason_codes=tuple(item.value for item in decision.reason_codes)); return payload
