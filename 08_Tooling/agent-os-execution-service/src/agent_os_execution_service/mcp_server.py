"""MCP protocol binding for the bounded Agent OS ChatGPT facade (#1966 / #1988 / #2363 / #2487 / #2331 / #2523 / #2528 / #2607 / #2612)."""

from __future__ import annotations

import asyncio
import os
from dataclasses import asdict
from datetime import datetime
from functools import partial

from mcp.server import MCPServer

from instructional_workflow_contracts import ValidationStatus, validate_request_interpretation
from instructional_workflow_contracts.request_interpretation import (
    RequestInterpretation,
    bind_current_image_reference,
)

from scripts.agent_os_execution_interface.continuation_driver import completion_continuation_payload
from scripts.agent_os_execution_interface.investigation_completion_admission import evaluate_investigation_completion_admission
from scripts.agent_os_issue_acceptance.primary_pr_creation_admission import (
    ActivePrimaryPr,
    BatchIssuePrimaryPrEvidence,
    evaluate_batch_primary_pr_packaging,
    evaluate_primary_pr_creation_admission,
    evaluate_primary_pr_text_admission,
)
from scripts.agent_os_issue_acceptance.lifecycle_mutation_guard import (
    IssueClosureAdmission,
    LifecycleMutationAuthorization,
    LifecycleStateSnapshot,
    evaluate_lifecycle_mutation,
)
from scripts.agent_os_issue_acceptance.closure_admission_actions import (
    HOST_DISPATCH_CONTRACT as CLOSURE_HOST_DISPATCH_CONTRACT,
    POST_CLOSE_RECONCILIATION_CONTRACT,
    ClosureAcceptanceEvidence,
    IssueClosureRequest,
    evaluate_issue_closure,
    verify_closure_admission_receipt,
)
from scripts.agent_os_issue_acceptance.lifecycle_mutation_authorization import (
    LifecycleOwnerDecision,
)
from scripts.agent_os_issue_labels.ready_admission_actions import (
    PullRequestReadySnapshot,
    verify_ready_admission_receipt,
)
from scripts.agent_os_issue_labels.ready_for_review_admission import (
    evaluate_provisional_ready_reconciliation,
    evaluate_ready_for_review_admission,
)
from scripts.agent_os_github_target_guard import (
    GitHubTargetEvidence,
    GitHubTargetKind,
    check_operation_compatibility,
)

from .bulk_repair_facade import classify_bulk_repair_continuation
from .connected_issue_creation_facade import plan_connected_issue_creation_for_host
from .work_reconciliation_facade import reconcile_proposed_work_for_host
from .governed_mutation_seams_facade import (
    evaluate_issue_comment_mutation_boundary_for_host,
    project_lane_post_pr_issue_reconciliation_for_host,
)
from scripts.agent_os_issue_labels.connected_issue_creation import (
    DuplicateCandidateEvidence,
    DuplicateComparisonOutcome,
)
from .issue_batch_completion import classify_issue_batch_completion, require_distinct_lane_issues
from .issue_start_lesson_preflight import activate_issue_start_lesson_preflight
from agent_memory_context_manager.structural_context import parse_structural_findings
from .lesson_reader_composition import resolve_lesson_read_route
from .mcp_facade import (
    activate_agent_os_failed_repair,
    admit_agent_os_failed_repair,
    classify_agent_os_continuation,
    classify_agent_os_mission_completion,
    plan_agent_os_continuation,
)
from .ckr6_github_bridge import (
    COMMAND_PREFIX,
    MAX_COMMENT_BYTES,
    _command_payload,
    parse_envelope,
    ckr6_result_admits_boundary,
    select_ckr6_result_comment,
)
from .ckr6_github_reader import (
    ALLOWED_REPOSITORY,
    GitHubIssueCommentReadUnavailable,
    get_github_issue_comment_reader,
)
from scripts.agent_os_issue_acceptance.zero_job_validation_recovery import ZeroJobAdmissionEvidence
from agent_os_execution_service.failed_repair_admission import DiagnosticSurfaceEvidence
from scripts.agent_os_issue_acceptance.validation_failure_classifier import ValidationFailureEvidence
from agent_os_execution_service.validation_supersession import ValidationSupersessionEvidence
from workflow_scheduler.execution.recovery_progress import RecoverySemanticEvidence

mcp = MCPServer("Agent OS")


class GitHubTargetRefused(ValueError):
    """Fail-closed signal from the GitHub target-identity entry guard.

    Raised before any other tool logic when an issue_number/pr_number path
    cannot construct canonical target evidence: ambiguous or missing target,
    a non-positive or non-integer number, a malformed repository, or a target
    kind incompatible with the requested operation (e.g. an issue target
    routed into a pull-request operation). Carries a stable reason_code; never
    grants authority and never manufactures target state.
    """

    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code
        self.detail = detail


# Operation -> permitted target kinds, mirroring
# scripts.agent_os_github_target_guard._OPERATION_KINDS for the
# repository-agnostic tool paths that cannot bind a canonical URL.
# Parity is pinned by tests/test_mcp_github_target_guard.py.
_GITHUB_TARGET_OPERATION_KINDS: dict[str, tuple[GitHubTargetKind, ...]] = {
    "read-issue": (GitHubTargetKind.ISSUE,),
    "update-issue": (GitHubTargetKind.ISSUE,),
    "read-pull-request": (GitHubTargetKind.PULL_REQUEST,),
    "review-pull-request": (GitHubTargetKind.PULL_REQUEST,),
    "merge-pull-request": (GitHubTargetKind.PULL_REQUEST,),
}


def _github_target_entry_guard(
    *,
    repository: str | None,
    issue_number: int | None = None,
    pr_number: int | None = None,
    operation: str,
) -> GitHubTargetEvidence | None:
    """Construct canonical GitHub target evidence at the MCP boundary.

    Every MCP tool path taking issue_number or pr_number invokes this guard
    before any other logic. The declared kind comes from the parameter name
    (issue_number -> issue, pr_number -> pull-request); a kind incompatible
    with the requested operation fails closed instead of being coerced.

    Returns the constructed GitHubTargetEvidence when a repository is
    supplied; repository-agnostic tools still get the number/kind/operation
    checks and receive None. Raises GitHubTargetRefused (fail-closed) on any
    mismatch. Performs no I/O and grants no authority.
    """
    if (issue_number is None) == (pr_number is None):
        raise GitHubTargetRefused(
            "github-target-ambiguous-or-missing",
            "exactly one of issue_number or pr_number is required",
        )
    kind = (
        GitHubTargetKind.ISSUE if issue_number is not None else GitHubTargetKind.PULL_REQUEST
    )
    number = issue_number if issue_number is not None else pr_number
    if type(number) is not int or number < 1:
        raise GitHubTargetRefused(
            "github-target-number-invalid",
            "issue_number/pr_number must be a positive built-in integer",
        )
    if repository is None:
        allowed = _GITHUB_TARGET_OPERATION_KINDS.get(operation)
        if allowed is None or kind not in allowed:
            raise GitHubTargetRefused(
                "github-target-kind-incompatible",
                f"target kind {kind.value} is not compatible with operation {operation}",
            )
        return None
    try:
        target = GitHubTargetEvidence(
            repository=repository,
            number=number,
            kind=kind,
            canonical_url=(
                "https://github.com/"
                f"{repository}/"
                f"{'pull' if kind is GitHubTargetKind.PULL_REQUEST else 'issues'}/"
                f"{number}"
            ),
        )
    except (TypeError, ValueError) as exc:
        raise GitHubTargetRefused("github-target-identity-invalid", str(exc)) from exc
    compatibility = check_operation_compatibility(target, operation)
    if not compatibility.compatible:
        raise GitHubTargetRefused(
            "github-target-kind-incompatible", compatibility.reason
        )
    return target


def _lesson_route(lesson_rows: list[dict[str, object]] | None):
    if lesson_rows is not None:
        return (lambda _query: {"results": lesson_rows, "has_more": False, "next_cursor": None}, "diagnostic-override", "diagnostic-lesson-rows", False)
    route = resolve_lesson_read_route()
    return (route.execute_read, route.status.value, route.reason_code, route.canonical_source_unavailable)


def _with_lesson_route(result: dict[str, object], route_status: str, reason_code: str, canonical_source_unavailable: bool) -> dict[str, object]:
    return {**result, "lesson_read_route_status": route_status, "lesson_read_route_reason_code": reason_code, "canonical_lessons_source_unavailable": canonical_source_unavailable}


def _deferred_lesson_read():
    """Resolve the provider route only when CKR6 actually performs a read."""
    state: dict[str, object] = {
        "resolved": False,
        "execute_read": None,
        "status": "not-needed",
        "reason_code": "lesson-retrieval-not-required",
        "canonical_source_unavailable": False,
    }

    def execute_read(query):
        if not state["resolved"]:
            reader, status, reason_code, source_unavailable = _lesson_route(None)
            state.update(
                resolved=True,
                execute_read=reader,
                status=status,
                reason_code=reason_code,
                canonical_source_unavailable=source_unavailable,
            )
        reader = state["execute_read"]
        if reader is None:
            raise RuntimeError("lesson read route unavailable on current execution surface")
        return reader(query)

    return execute_read, state


@mcp.tool()
def bind_agent_os_request_interpretation_tool(request: dict[str, object]) -> dict[str, object]:
    """Bind an event/intake request and current image reference before dispatch."""
    result = validate_request_interpretation(request)
    record = result.record
    image_reference_admitted = True
    image_reference_details: tuple[str, ...] = ()
    if record is not None:
        try:
            image_binding = bind_current_image_reference(
                RequestInterpretation(record=record)
            )
            image_reference_admitted = (
                not image_binding.required or image_binding.bound
            )
            image_reference_details = image_binding.reason_codes
        except (TypeError, ValueError):
            image_reference_admitted = False
            image_reference_details = ("image-reference.missing",)
    return {
        "status": result.status.value,
        "record_id": record.record_id if record is not None else None,
        "record_fingerprint": record.fingerprint if record is not None else None,
        "raw_input_digest": record.to_dict()["raw_input_digest"] if record is not None else None,
        "reason_codes": list(result.reason_codes),
        "details": [*result.details, *image_reference_details],
        "dispatch_admitted": (
            result.status is ValidationStatus.VALID and image_reference_admitted
        ),
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }

@mcp.tool()
def reconcile_agent_os_proposed_work_tool(evidence: dict[str, object]) -> dict[str, object]:
    """Run #3308 on host-acquired complete current evidence; never mutate."""
    return reconcile_proposed_work_for_host(evidence)


@mcp.tool()
def plan_connected_issue_creation_tool(
    repository: str,
    issue_body: str,
    duplicate_review_disposition: str | None = None,
    canonical_issue_number: int | None = None,
    distinct_repair_seam: bool = False,
    candidate_evidence: list[dict[str, object]] | None = None,
    candidate_enumeration_complete: bool = False,
    reconciliation_evidence: dict[str, object] | None = None,
) -> dict[str, object]:
    """Project connected-issue admission, optionally gated by live #3308 evidence."""
    if canonical_issue_number is not None:
        _github_target_entry_guard(
            repository=repository,
            issue_number=canonical_issue_number,
            operation="read-issue",
        )
    for _candidate_item in candidate_evidence or ():
        _github_target_entry_guard(
            repository=repository,
            issue_number=_candidate_item["issue_number"],
            operation="read-issue",
        )
    inspected = tuple(
        DuplicateCandidateEvidence(
            issue_number=item["issue_number"],
            state=item["state"],
            objective_evidence=item["objective_evidence"],
            causal_seam_evidence=item["causal_seam_evidence"],
            acceptance_evidence=item["acceptance_evidence"],
            boundary_evidence=item["boundary_evidence"],
            comparison_outcome=item.get("comparison_outcome")
            or DuplicateComparisonOutcome.UNRESOLVED,
        )
        for item in (candidate_evidence or [])
    )
    triage = (
        reconcile_proposed_work_for_host(reconciliation_evidence)
        if reconciliation_evidence is not None else None
    )
    if triage is not None and triage["disposition"] != "candidate-new-work":
        return {
            "repository": repository,
            "create_allowed": False,
            "next_operation": "manual-review-work-reconciliation-required",
            "work_reconciliation": triage,
            "reason_codes": triage["reason_codes"],
            "implementation_authorized": False,
            "github_writes_authorized": False,
            "merge_authorized": False,
            "closure_authorized": False,
            "external_write_authorized": False,
            "side_effects_performed": False,
        }
    result = plan_connected_issue_creation_for_host(
        repository=repository,
        issue_body=issue_body,
        duplicate_review_disposition=duplicate_review_disposition,
        canonical_issue_number=canonical_issue_number,
        distinct_repair_seam=distinct_repair_seam,
        candidate_evidence=inspected,
        candidate_enumeration_complete=candidate_enumeration_complete,
    )
    if triage is not None:
        result["work_reconciliation"] = triage
    return result

@mcp.tool()
def plan_agent_os_continuation_tool(repository: str, issue_number: int, canonical_handoff_id: str | None = None) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    from .production_host_composition import read_production_handoff_descriptor

    return dict(
        plan_agent_os_continuation(
            repository=repository,
            issue_number=issue_number,
            canonical_handoff_id=canonical_handoff_id,
            read_handoff_descriptor=read_production_handoff_descriptor,
        )
    )


@mcp.tool()
def admit_agent_os_primary_pr_creation_tool(issue_number: int, pull_request_title: str, pull_request_body: str, issue_open: bool, evidence_current: bool, active_primary_prs: list[dict[str, object]], changed_files: int, in_scope_changed_files: int, branch_exists: bool = False, canonical_no_diff_permitted: bool = False) -> dict[str, object]:
    """Classify create/reuse/conflict immediately before Draft PR materialization.

    Pass the exact title and body that will be sent to GitHub: creation is
    admitted only when that text links this one issue (#3722).
    """
    _github_target_entry_guard(
        repository=None, issue_number=issue_number, operation="read-issue"
    )
    claims = tuple(
        ActivePrimaryPr(
            pull_request_number=item["pull_request_number"],
            branch=item["branch"],
            head_sha=item["head_sha"],
        )
        for item in active_primary_prs
    )
    result = evaluate_primary_pr_creation_admission(
        issue_number=issue_number,
        issue_open=issue_open,
        evidence_current=evidence_current,
        active_primary_prs=claims,
        changed_files=changed_files,
        in_scope_changed_files=in_scope_changed_files,
        branch_exists=branch_exists,
        canonical_no_diff_permitted=canonical_no_diff_permitted,
        proposed_title=pull_request_title,
        proposed_body=pull_request_body,
    )
    return {
        "action": result.action.value,
        "creation_admitted": result.creation_admitted,
        "existing_pull_request_number": result.existing_pull_request_number,
        "reason_codes": list(result.reason_codes),
        "safe_alternative": result.safe_alternative,
        "github_writes_authorized": result.github_writes_authorized,
    }


@mcp.tool()
def admit_agent_os_primary_pr_edit_tool(issue_number: int, pull_request_title: str, pull_request_body: str) -> dict[str, object]:
    """Admit the exact title/body proposed for a PR edit before publishing it.

    Run this before any title/body edit: negated closing wording is refused
    with a safe alternative, because GitHub would act on it at merge (#3722).
    """
    _github_target_entry_guard(
        repository=None, issue_number=issue_number, operation="read-issue"
    )
    result = evaluate_primary_pr_text_admission(
        issue_number=issue_number,
        proposed_title=pull_request_title,
        proposed_body=pull_request_body,
    )
    return {
        "admitted": result.admitted,
        "reason_codes": list(result.reason_codes),
        "safe_alternative": result.safe_alternative,
        "github_writes_authorized": result.github_writes_authorized,
    }


@mcp.tool()
def admit_agent_os_batch_pr_packaging_tool(issue_evidence: list[dict[str, object]], evidence_current: bool) -> dict[str, object]:
    """Preserve independent primary-PR lineage across one batch (#2447)."""
    for _batch_item in issue_evidence:
        _github_target_entry_guard(
            repository=None,
            issue_number=_batch_item["issue_number"],
            operation="read-issue",
        )
    evidence = tuple(
        BatchIssuePrimaryPrEvidence(
            issue_number=item["issue_number"],
            issue_open=item["issue_open"],
            objective_ref=item["objective_ref"],
            changed_files=item["changed_files"],
            in_scope_changed_files=item["in_scope_changed_files"],
            branch_exists=item.get("branch_exists", False),
            canonical_no_diff_permitted=item.get("canonical_no_diff_permitted", False),
            proposed_title=item.get("proposed_title"),
            proposed_body=item.get("proposed_body"),
            active_primary_prs=tuple(
                ActivePrimaryPr(
                    pull_request_number=claim["pull_request_number"],
                    branch=claim["branch"],
                    head_sha=claim["head_sha"],
                )
                for claim in item.get("active_primary_prs", ())
            ),
        )
        for item in issue_evidence
    )
    result = evaluate_batch_primary_pr_packaging(issue_evidence=evidence, evidence_current=evidence_current)
    return {
        "packaging_admitted": result.packaging_admitted,
        "issue_numbers": list(result.issue_numbers),
        "per_issue": [
            {
                "issue_number": number,
                "action": admission.action.value,
                "creation_admitted": admission.creation_admitted,
                "existing_pull_request_number": admission.existing_pull_request_number,
                "reason_codes": list(admission.reason_codes),
                "safe_alternative": admission.safe_alternative,
            }
            for number, admission in result.per_issue_admissions
        ],
        "reason_codes": list(result.reason_codes),
        "github_writes_authorized": result.github_writes_authorized,
    }


@mcp.tool()
def activate_agent_os_issue_start_lessons_tool(repository: str, issue_number: int, task_reference: str, ecosystem_hints: tuple[str, ...] = (), language_hints: tuple[str, ...] = (), library_hints: tuple[str, ...] = (), capability_keywords: tuple[str, ...] = (), target_path_hints: tuple[str, ...] = (), canonical_rule_refs: tuple[str, ...] = (), known_knowledge_refs: tuple[str, ...] = (), specialized_knowledge_required: bool | None = None, structural_findings: list[dict[str, object]] | None = None) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    # Strict parse first: malformed structural context raises ValueError
    # before any retrieval, exactly like the lesson_rows precedent below.
    # Only verified findings (support "verified") ever reach the request.
    parsed_findings = (
        parse_structural_findings(structural_findings)
        if structural_findings is not None
        else ()
    )
    execute_read, route_state = _deferred_lesson_read()
    result = activate_issue_start_lesson_preflight(repository=repository, issue_number=issue_number, task_reference=task_reference, ecosystem_hints=ecosystem_hints, language_hints=language_hints, library_hints=library_hints, capability_keywords=capability_keywords, target_path_hints=target_path_hints, canonical_rule_refs=canonical_rule_refs, known_knowledge_refs=known_knowledge_refs, specialized_knowledge_required=specialized_knowledge_required, structural_findings=parsed_findings, execute_read=execute_read)
    return _with_lesson_route(
        result,
        str(route_state["status"]),
        str(route_state["reason_code"]),
        bool(route_state["canonical_source_unavailable"]),
    )


@mcp.tool()
def activate_agent_os_failed_repair_tool(repository: str, issue_number: int, attempt_id: str, failed_hypothesis: str, result_summary: str, task_reference: str, ecosystem_hints: tuple[str, ...] = (), language_hints: tuple[str, ...] = (), library_hints: tuple[str, ...] = (), capability_keywords: tuple[str, ...] = (), target_path_hints: tuple[str, ...] = (), canonical_rule_refs: tuple[str, ...] = (), known_knowledge_refs: tuple[str, ...] = (), specialized_knowledge_required: bool | None = None, repair_context: str = "failed-pr-repair") -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    execute_read, route_status, reason_code, source_unavailable = _lesson_route(None)
    result = activate_agent_os_failed_repair(repository=repository, issue_number=issue_number, attempt_id=attempt_id, failed_hypothesis=failed_hypothesis, result_summary=result_summary, task_reference=task_reference, ecosystem_hints=ecosystem_hints, language_hints=language_hints, library_hints=library_hints, capability_keywords=capability_keywords, target_path_hints=target_path_hints, canonical_rule_refs=canonical_rule_refs, known_knowledge_refs=known_knowledge_refs, specialized_knowledge_required=specialized_knowledge_required, execute_read=execute_read, repair_context=repair_context)
    return _with_lesson_route(result, route_status, reason_code, source_unavailable)


@mcp.tool()
def admit_agent_os_failed_repair_tool(activation_result: dict[str, object], check_state: str, required_check_configuration_state: str, review_state: str, branch_freshness: str, mergeability: str, failed_repair_attempt_id: str, *, current: RecoverySemanticEvidence | None = None, prior: RecoverySemanticEvidence | None = None, prior_transition_fingerprint: str | None = None, zero_job: ZeroJobAdmissionEvidence | None = None, diagnostics: DiagnosticSurfaceEvidence | None = None, validation_head: ValidationSupersessionEvidence | None = None, validation_failure: ValidationFailureEvidence | None = None) -> dict[str, object]:
    return admit_agent_os_failed_repair(activation_result=activation_result, failed_repair_attempt_id=failed_repair_attempt_id, check_state=check_state, required_check_configuration_state=required_check_configuration_state, review_state=review_state, branch_freshness=branch_freshness, mergeability=mergeability, current=current, prior=prior, prior_transition_fingerprint=prior_transition_fingerprint, zero_job=zero_job, diagnostics=diagnostics, validation_head=validation_head, validation_failure=validation_failure)


def _parse_ckr6_timestamp(value: object, name: str) -> None:
    """Require an ISO-8601 timestamp carrying a UTC offset, else raise ValueError."""
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{name} must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must carry a UTC offset")


def _ckr6_result_decision(
    *,
    repository: str,
    issue_number: int,
    operation: str,
    request_comment_id: int,
    attempt_id: str | None,
    admits: bool,
    status: str,
    reason_codes: list[str],
    selected_lesson_ids: list[str],
    substantial_hypothesis_admissible: bool,
    mutation_admissible: bool,
    host_read_path_available: bool,
    selected_lessons: list[dict[str, object]] | None = None,
    handoff_projection: dict[str, list[str]] | None = None,
    pending: bool = False,
) -> dict[str, object]:
    """Project one CKR6 boundary decision. All authority flags are literal False.

    ``True`` here means only "this consumed result admits its own CKR6
    boundary"; it grants no execution, GitHub write, merge, closure, or
    side-effect authority.

    The canonical ``agent_os_continuation`` payload (#3485) keeps a pending
    result distinct from a blocked one: pending is a non-terminal
    intermediate state whose next dispatch rechecks the same request, an
    admitted result continues the already-authorized parent mission, and
    every other refusal is blocked. None of these is mission completion,
    so ``terminal`` is always False here.
    """
    if admits:
        continuation = completion_continuation_payload(
            terminal=False, blocked=False,
            next_action="continue-authorized-mission",
            reason_codes=tuple(reason_codes),
        )
    elif pending:
        continuation = completion_continuation_payload(
            terminal=False, blocked=False,
            next_action="recheck-ckr6-result",
            reason_codes=tuple(reason_codes),
        )
    else:
        continuation = completion_continuation_payload(
            terminal=False, blocked=True, next_action="",
            reason_codes=tuple(reason_codes),
        )
    return {
        "repository": repository,
        "issue_number": issue_number,
        "operation": operation,
        "request_comment_id": request_comment_id,
        "attempt_id": attempt_id,
        "ckr6_admits_boundary": admits,
        "status": status,
        "reason_codes": list(reason_codes),
        "selected_lesson_ids": list(selected_lesson_ids),
        # The existing CKR2 projection and #3418 identity/revision fields.
        # Empty on STOP: blocked results never leak an apparently usable lesson.
        "selected_lessons": list(selected_lessons or []),
        "handoff_projection": dict(handoff_projection or {
            "known_facts": [], "prior_decisions": [],
            "allowed_inspect_first": [], "stop_conditions": [],
        }),
        "source_authority": "advisory-only",
        "substantial_hypothesis_admissible": substantial_hypothesis_admissible,
        "mutation_admissible": mutation_admissible,
        "host_read_path_available": host_read_path_available,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
        "agent_os_continuation": continuation,
    }


def _ckr6_stop(
    *,
    repository: str,
    issue_number: int,
    operation: str,
    request_comment_id: int,
    attempt_id: str | None,
    reason_code: str,
    host_read_path_available: bool,
    pending: bool = False,
) -> dict[str, object]:
    """STOP decision for a read/selection failure: one named reason code, no admit.

    ``pending`` is set only when the trusted request exists and its result
    simply has not returned yet (#3485): that state rechecks the same
    request within the caller's existing finite poll bound instead of
    ending the mission. It never admits anything by itself.
    """
    return _ckr6_result_decision(
        repository=repository,
        issue_number=issue_number,
        operation=operation,
        request_comment_id=request_comment_id,
        attempt_id=attempt_id,
        admits=False,
        status="manual-review",
        reason_codes=[reason_code],
        selected_lesson_ids=[],
        substantial_hypothesis_admissible=False,
        mutation_admissible=False,
        host_read_path_available=host_read_path_available,
        pending=pending,
    )



# The canonical CKR2 handoff already has this four-key vocabulary. Do not
# invent a second context-packet schema or return raw Notion provider records.
_CKR6_HANDOFF_FIELDS = frozenset({
    "known_facts", "prior_decisions", "allowed_inspect_first", "stop_conditions",
})
_CKR6_SELECTED_PROVENANCE_FIELDS = frozenset({
    "lesson_id", "source_revision", "selection_reason_codes",
})


def _verified_ckr6_lesson_handoff(
    consumed: dict[str, object],
) -> tuple[list[dict[str, object]], dict[str, list[str]]]:
    """Project canonical lesson context only after trusted R07 consumption.

    The R07 adapter authenticates the result before this function is called.
    This adds a narrow structural binding so a status='sufficient' result
    cannot admit a host that lacks the selected lessons' exact revisions or
    the usable context projection. Any inconsistency is a STOP, not an empty
    but supposedly successful handoff.
    """
    projection = consumed.get("handoff_projection")
    if not isinstance(projection, dict) or set(projection) != _CKR6_HANDOFF_FIELDS:
        raise ValueError("CKR6 handoff projection missing or malformed")
    clean_projection: dict[str, list[str]] = {}
    for key in _CKR6_HANDOFF_FIELDS:
        values = projection[key]
        if (
            type(values) is not list or len(values) > 32
            or any(type(item) is not str or len(item) > 2048 for item in values)
        ):
            raise ValueError("CKR6 handoff projection contains invalid values")
        clean_projection[key] = list(values)

    selected = consumed.get("selected_lesson_ids")
    provenance = consumed.get("selected_lessons")
    if type(selected) is not list or type(provenance) is not list:
        raise ValueError("CKR6 selected lesson provenance unavailable")
    if len(selected) > 5 or len(provenance) > 5:
        raise ValueError("CKR6 lesson handoff exceeds selection bound")
    clean_provenance: list[dict[str, object]] = []
    for record in provenance:
        if (
            not isinstance(record, dict)
            or set(record).difference({"guidance_sha256"}) != _CKR6_SELECTED_PROVENANCE_FIELDS
        ):
            raise ValueError("CKR6 lesson provenance fields invalid")
        if "guidance_sha256" in record:
            digest = record["guidance_sha256"]
            if (
                type(digest) is not str or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest)
            ):
                raise ValueError("CKR6 lesson guidance digest invalid")
        # This legacy handoff does not verify or forward runtime guidance.
        lesson_id = record.get("lesson_id")
        revision = record.get("source_revision")
        reasons = record.get("selection_reason_codes")
        if (
            type(lesson_id) is not str or not lesson_id.strip()
            or type(revision) is not str or not revision.strip() or len(revision) > 128
            or type(reasons) is not list or len(reasons) > 16
            or any(type(reason) is not str or len(reason) > 128 for reason in reasons)
        ):
            raise ValueError("CKR6 lesson provenance values invalid")
        clean_provenance.append({
            "lesson_id": lesson_id,
            "source_revision": revision,
            "selection_reason_codes": list(reasons),
        })
    selected_ids = [record["lesson_id"] for record in clean_provenance]
    if selected_ids != selected or len(set(selected_ids)) != len(selected_ids):
        raise ValueError("CKR6 lesson IDs do not bind to selected revisions")
    if consumed.get("status") == "sufficient" and not selected_ids:
        raise ValueError("CKR6 sufficient result lacks lesson revisions")
    if consumed.get("status") == "sufficient" and not clean_projection["known_facts"]:
        raise ValueError("CKR6 sufficient result lacks usable handoff context")
    return clean_provenance, clean_projection


@mcp.tool()
def consume_agent_os_ckr6_result_tool(repository: str, issue_number: int, expected_operation: str, expected_request_comment_id: int, expected_request_created_at: str, expected_attempt_id: str | None = None) -> dict[str, object]:
    """Consume the trusted CKR6 result comment answering a pending request (#2425).

    Thin R07 adapter over ``select_ckr6_result_comment`` +
    ``ckr6_result_admits_boundary``. The comment records come only from the
    server-installed read-only GitHub issue-comment reader
    (``ckr6_github_reader``): this tool accepts NO comment body, record, or
    caller-asserted producer identity as an argument, so caller-pasted JSON
    can never establish provenance. The pending request comment itself is
    independently re-read from the same authenticated fetch — its GitHub
    ``created_at`` is the timing bound, and the caller-supplied timestamp
    is only cross-checked against it. Without an installed reader it returns
    ``HOST_READ_PATH_UNAVAILABLE`` STOP; forged, stale, mismatched, or
    ambiguous evidence also returns STOP, never an admit. The returned
    decision is execution-order only and grants no GitHub write, merge,
    closure, or side-effect authority.
    """
    # A syntactically valid but out-of-scope repository is a bounded STOP,
    # not a transport exception. Never reach the token-bearing reader.
    if repository != ALLOWED_REPOSITORY:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-repository-out-of-scope",
            host_read_path_available=False,
        )
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    if expected_operation not in ("issue-start", "failed-repair"):
        raise ValueError("expected_operation must be 'issue-start' or 'failed-repair'")
    if type(expected_request_comment_id) is not int or isinstance(expected_request_comment_id, bool) or expected_request_comment_id < 1:
        raise ValueError("expected_request_comment_id must be a positive integer")
    _parse_ckr6_timestamp(expected_request_created_at, "expected_request_created_at")
    if expected_operation == "failed-repair":
        if type(expected_attempt_id) is not str or not expected_attempt_id.strip():
            raise ValueError("failed-repair result requires expected_attempt_id")
    elif expected_attempt_id is not None:
        raise ValueError("expected_attempt_id must be None for issue-start")
    reader = get_github_issue_comment_reader()
    if reader is None:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="HOST_READ_PATH_UNAVAILABLE",
            host_read_path_available=False,
        )
    try:
        records = reader.read_issue_comments(repository, issue_number)
    except ValueError:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-repository-out-of-scope",
            host_read_path_available=False,
        )
    except GitHubIssueCommentReadUnavailable as exc:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code=exc.reason_code,
            host_read_path_available=False,
        )
    # Independently re-read the pending request comment from the same
    # authenticated fetch. The caller's expected_request_created_at is only
    # a cross-check: the timing bound used by select_ckr6_result_comment
    # comes from GitHub's own record, never from the caller alone. A
    # caller-supplied timestamp that disagrees with GitHub's record, or a
    # request comment absent from the issue, is STOP — never an admit.
    request_record = next(
        (
            record
            for record in records
            if isinstance(record, dict) and record.get("id") == expected_request_comment_id
        ),
        None,
    )
    if request_record is None:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-request-not-returned",
            host_read_path_available=True,
            pending=True,
        )
    # The GitHub timestamp is meaningful only for a real pending CKR6
    # request, not for an arbitrary comment with a matching id. Reuse the
    # canonical bridge parser rather than accepting caller-asserted identity.
    try:
        request_body = request_record.get("body")
        if type(request_body) is not str or len(request_body.encode("utf-8")) > MAX_COMMENT_BYTES:
            raise ValueError("invalid request body")
        if not request_body.startswith(COMMAND_PREFIX):
            raise ValueError("not a CKR6 command")
        payload = _command_payload(request_body[len(COMMAND_PREFIX):])
        if type(payload) is not dict:
            raise ValueError("request payload is not an object")
        envelope = parse_envelope(payload)
        if (envelope.repository != repository or envelope.issue_number != issue_number
                or envelope.operation != expected_operation
                or envelope.attempt_id != expected_attempt_id):
            raise ValueError("request envelope does not match pending request")
        if (request_record.get("issue_url") !=
                f"https://api.github.com/repos/{repository}/issues/{issue_number}"
                or request_record.get("html_url") !=
                f"https://github.com/{repository}/issues/{issue_number}#issuecomment-{expected_request_comment_id}"
                or request_record.get("updated_at") != request_record.get("created_at")):
            raise ValueError("request location or edit identity mismatch")
    except (ValueError, TypeError, UnicodeError):
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-request-identity-mismatch",
            host_read_path_available=True,
        )
    request_created_at = request_record.get("created_at")
    try:
        _parse_ckr6_timestamp(request_created_at, "request created_at")
        caller_created = datetime.fromisoformat(
            expected_request_created_at.replace("Z", "+00:00")
        )
        github_created = datetime.fromisoformat(
            str(request_created_at).replace("Z", "+00:00")
        )
    except ValueError:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-request-identity-mismatch",
            host_read_path_available=True,
        )
    if caller_created != github_created:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-request-identity-mismatch",
            host_read_path_available=True,
        )
    try:
        consumed = select_ckr6_result_comment(
            records,
            expected_request_comment_id=expected_request_comment_id,
            expected_request_created_at=str(request_created_at),
            expected_issue_number=issue_number,
            expected_repository=repository,
            expected_operation=expected_operation,
            expected_attempt_id=expected_attempt_id,
        )
    except ValueError as exc:
        message = str(exc)
        if message == "CKR6 result not returned for the pending request":
            reason_code = "ckr6-result-not-returned"
        elif message == "ambiguous CKR6 result for the pending request":
            reason_code = "ckr6-result-ambiguous"
        else:
            reason_code = message
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code=reason_code,
            host_read_path_available=True,
            pending=reason_code == "ckr6-result-not-returned",
        )
    except TypeError:
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="github-api-failure",
            host_read_path_available=True,
        )
    reason_codes = consumed.get("reason_codes")
    # The canonical continuation payload carries reason_codes as a strict
    # string list; a consumed result that cannot project strictly is
    # malformed evidence, never an admission.
    malformed_reasons = (
        type(reason_codes) is not list
        or len(reason_codes) > 32
        or any(type(code) is not str or not code or len(code) > 256
               for code in reason_codes)
    )
    if malformed_reasons:
        reason_codes = ["ckr6-result-malformed"]
    admits = not malformed_reasons and ckr6_result_admits_boundary(consumed)
    selected = consumed.get("selected_lesson_ids")
    # A consumed-but-not-admitted result is STOP, full stop: project it as
    # one. Echoing the payload's own status (e.g. "sufficient" for a
    # sufficient-with-empty-selection result the bridge refused) alongside
    # admits=False would let a host keying on status alone misread a refusal
    # as an admission. Only an admitted result keeps the payload's fields.
    if not admits:
        return _ckr6_result_decision(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            admits=False,
            status="manual-review",
            reason_codes=list(reason_codes) if isinstance(reason_codes, list) else [],
            selected_lesson_ids=[],
            substantial_hypothesis_admissible=False,
            mutation_admissible=False,
            host_read_path_available=True,
        )
    try:
        selected_lessons, handoff_projection = _verified_ckr6_lesson_handoff(consumed)
    except ValueError:
        # A trusted sufficient result without an intact advisory projection
        # cannot be used by the next agent. No partial/empty projection admit.
        return _ckr6_stop(
            repository=repository,
            issue_number=issue_number,
            operation=expected_operation,
            request_comment_id=expected_request_comment_id,
            attempt_id=expected_attempt_id,
            reason_code="ckr6-lesson-handoff-invalid",
            host_read_path_available=True,
        )
    return _ckr6_result_decision(
        repository=repository,
        issue_number=issue_number,
        operation=expected_operation,
        request_comment_id=expected_request_comment_id,
        attempt_id=expected_attempt_id,
        admits=True,
        status=str(consumed.get("status")),
        reason_codes=list(reason_codes) if isinstance(reason_codes, list) else [],
        selected_lesson_ids=list(selected) if isinstance(selected, list) else [],
        selected_lessons=selected_lessons,
        handoff_projection=handoff_projection,
        substantial_hypothesis_admissible=consumed.get("substantial_hypothesis_admissible") is True,
        mutation_admissible=consumed.get("mutation_admissible") is True,
        host_read_path_available=True,
    )


def _ready_review_closure_admissions(
    items: list[dict[str, object]] | None,
) -> tuple[IssueClosureAdmission, ...]:
    """Project canonical close-issue authorization evidence (#3157) for the Ready pre-step.

    Each evidence item carries the canonical authorization identity
    (repository, issue, authorizer, decision, observed revision). The admitted
    `IssueClosureAdmission` structs are derived through
    `evaluate_lifecycle_mutation`, so detected closing targets are compared
    against digest-bound authorization evidence, never caller-supplied target
    strings. Malformed or unverifiable items raise: the Ready pre-step fails
    closed instead of treating them as absent.
    """
    admissions: list[IssueClosureAdmission] = []
    for item in items or ():
        authorization = LifecycleMutationAuthorization(
            schema_version="1.0",
            repository=item["repository"],
            issue_number=item["issue_number"],
            pull_request_number=None,
            authorized_mutations=("close-issue",),
            expected_source_head=None,
            expected_base_head=None,
            expected_pr_state="none",
            expected_merged=False,
            expected_issue_state="open",
            expected_review_state="unknown",
            expected_unresolved_threads=0,
            expected_lifecycle_labels=(),
            observed_at_revision=item["observed_at_revision"],
            state="authorized",
            authorizer_id=item["authorizer_id"],
            decision_id=item["decision_id"],
        )
        snapshot = LifecycleStateSnapshot(
            repository=item["repository"],
            issue_number=item["issue_number"],
            pull_request_number=None,
            source_head=None,
            base_head=None,
            pr_state="none",
            merged=False,
            issue_state="open",
            review_state="unknown",
            unresolved_threads=0,
            lifecycle_labels=(),
            observed_revision=item["observed_at_revision"],
        )
        admission = evaluate_lifecycle_mutation(authorization, snapshot, "close-issue")
        if not admission.admitted:
            raise ValueError("closure authorization evidence did not verify as admitted")
        admissions.append(
            IssueClosureAdmission(authorization=authorization, admission=admission)
        )
    return tuple(admissions)


def _ready_review_projection_base(
    *,
    repository: str,
    pr_number: int,
    expected_head_sha: str,
    observed_head_sha: str,
    validation_head_sha: str,
    expected_body_revision: str | None,
    observed_body_revision: str | None,
    reason_codes: tuple[str, ...],
    next_action: str,
) -> dict[str, object]:
    """Canonical Ready projection shape with fail-closed initial values.

    Refusals return the base unchanged; canonical evaluator results update only
    the admission fields. Authorization fields remain fixed false in both.
    """
    return {
        "repository": repository,
        "pr_number": pr_number,
        "expected_head_sha": expected_head_sha,
        "observed_head_sha": observed_head_sha,
        "validation_head_sha": validation_head_sha,
        "expected_body_revision": expected_body_revision,
        "observed_body_revision": observed_body_revision,
        "transition_admissible": False,
        "provisional_ready": False,
        "rollback_to_draft_required": False,
        "reason_codes": list(reason_codes),
        "next_action": next_action,
        "authorized_closing_targets": [],
        "ready_for_review_authorized": False,
        "merge_authorized": False,
        "issue_closure_authorized": False,
        "workflow_authorized": False,
        "protected_setting_authorized": False,
        "production_authorized": False,
        "external_system_write_authorized": False,
    }


def admit_agent_os_ready_for_review_tool(repository: str, pr_number: int, pr_lifecycle_state: str, expected_head_sha: str, observed_head_sha: str, validation_head_sha: str, validation_admission_mode: str, aggregate_status: str, focused_status: str, requested_changes: bool, blocking_unresolved: int, ready_for_review_authority_supplied: bool, pr_title: str, pr_body: str, closure_admissions: list[dict[str, object]] | None = None, expected_body_revision: str | None = None, observed_body_revision: str | None = None) -> dict[str, object]:
    """Project non-authorizing Draft -> Ready admissibility from caller-supplied evidence (#3279).

    This optional MCP tool does not independently read current GitHub PR evidence,
    issue an Actions transport receipt, or authorize the host Ready mutation.
    Its output is a projection, never proof of an applied transition.

    Binds the exact head SHA and the PR body revision: stale bindings are
    refused with named reason codes. GitHub-effective closing references in
    the PR title/body are detected with the single canonical parser consumed
    by `evaluate_ready_for_review_admission`; targets without canonical
    close-issue authorization refuse the transition
    (`unauthorized-closing-reference`).

    `validation_admission_mode` names the validation story the caller ran and
    belongs to the closed vocabulary exported by `ready_for_review_admission`
    (`FINAL_CANDIDATE_MODE` / `DRAFT_FOCUSED_MODE`); it is passed through
    verbatim. The server derives the effective mode from the authoritative
    aggregate evidence, so a successful exact-head authoritative aggregate
    proves final-candidate mode regardless of the label supplied (#3350), and
    an uninterpretable mode with any other aggregate state fails closed with
    `unknown-validation-admission-mode`. This projects admissibility only; it
    grants no merge, closure, workflow, protected-setting, production, or
    external-write authority.
    """
    _github_target_entry_guard(
        repository=repository, pr_number=pr_number, operation="review-pull-request"
    )
    project = partial(
        _ready_review_projection_base,
        repository=repository,
        pr_number=pr_number,
        expected_head_sha=expected_head_sha,
        observed_head_sha=observed_head_sha,
        validation_head_sha=validation_head_sha,
        expected_body_revision=expected_body_revision,
        observed_body_revision=observed_body_revision,
    )
    if expected_body_revision is not None and observed_body_revision != expected_body_revision:
        return project(
            reason_codes=("stale-body-revision",),
            next_action="reacquire-pr-body-revision",
        )
    try:
        admissions = _ready_review_closure_admissions(closure_admissions)
    except (KeyError, TypeError, ValueError):
        return project(
            reason_codes=("closure-authorization-evidence-invalid",),
            next_action="supply-canonical-closure-authorization-evidence",
        )
    result = evaluate_ready_for_review_admission(
        repository=repository,
        pr_number=pr_number,
        pr_lifecycle_state=pr_lifecycle_state,
        expected_head_sha=expected_head_sha,
        observed_head_sha=observed_head_sha,
        validation_head_sha=validation_head_sha,
        validation_admission_mode=validation_admission_mode,
        aggregate_status=aggregate_status,
        focused_status=focused_status,
        requested_changes=requested_changes,
        blocking_unresolved=blocking_unresolved,
        ready_for_review_authority_supplied=ready_for_review_authority_supplied,
        pr_title=pr_title,
        pr_body=pr_body,
        closure_admissions=admissions,
    )
    response = project(
        reason_codes=result.reason_codes,
        next_action=result.next_action,
    )
    # Result authority flags are dataclass-fixed false. Reuse the same
    # fail-closed wire shape for admitting and refusing projections.
    response.update({
        "transition_admissible": result.transition_admissible,
        "provisional_ready": result.provisional_ready,
        "rollback_to_draft_required": result.rollback_to_draft_required,
        "authorized_closing_targets": [
            admission.target
            for admission in admissions
            if admission.authorization.repository.lower() == repository.lower()
        ],
    })
    return response


# Register the tool after its undecorated function body for real mutant coverage.
admit_agent_os_ready_for_review_tool = mcp.tool()(admit_agent_os_ready_for_review_tool)


_READY_SNAPSHOT_FIELDS = frozenset({
    "repository", "pr_number", "state", "draft", "merged", "head_sha",
    "title", "body", "requested_changes", "blocking_unresolved",
    "focused_status", "aggregate_status", "validation_head_sha",
})


def _ready_snapshot(item: object) -> PullRequestReadySnapshot:
    """Reconstruct canonical Ready evidence from the host's fresh readback.

    Exact field set and exact built-in types; anything else raises and the
    verify tool fails closed. Semantic admission (statuses, lifecycle,
    closing references) is judged by the canonical recompute, not here.
    """
    if type(item) is not dict or set(item) != _READY_SNAPSHOT_FIELDS:
        raise ValueError("fresh_snapshot must carry exactly the Ready evidence fields")
    for field in ("repository", "state", "head_sha", "title", "body",
                  "focused_status", "aggregate_status", "validation_head_sha"):
        if type(item[field]) is not str:
            raise ValueError(f"fresh_snapshot.{field} must be a built-in string")
    for field in ("draft", "merged", "requested_changes"):
        if type(item[field]) is not bool:
            raise ValueError(f"fresh_snapshot.{field} must be a built-in bool")
    if type(item["pr_number"]) is not int or item["pr_number"] < 1:
        raise ValueError("fresh_snapshot.pr_number must be a positive built-in integer")
    if type(item["blocking_unresolved"]) is not int or item["blocking_unresolved"] < 0:
        raise ValueError("fresh_snapshot.blocking_unresolved must be a non-negative built-in integer")
    return PullRequestReadySnapshot(**item)


def verify_agent_os_ready_admission_receipt_tool(
    repository: str,
    pr_number: int,
    receipt: dict[str, object] | None,
    expected_trigger_id: str,
    current_head_sha: str,
    current_body: str | None,
    fresh_snapshot: dict[str, object],
    consumed_receipt_ids: list[str] | None = None,
) -> dict[str, object]:
    """Verify a Ready-admission receipt by closure-style recompute (#3446).

    The caller-bound host gate, the Ready analogue of
    `verify_agent_os_issue_closure_admission_tool`: it delegates to the
    canonical `verify_ready_admission_receipt`, which recomputes the
    expected receipt from `fresh_snapshot` — the PR evidence the host
    reacquired independently of the receipt (repository, PR, state,
    draft, merged, head, title, body, requested changes, blocking
    unresolved threads, focused/aggregate statuses, validation head) —
    bound to `expected_trigger_id`, `current_head_sha`, and
    `current_body`, and accepts only an exact match. The receipt id is an
    unkeyed hash a caller can recompute, so self-consistency alone proves
    nothing: a self-minted receipt whose statuses, reason codes, next
    action, or provisional/rollback flags the canonical evaluator would
    not emit from the fresh evidence fails closed
    (`receipt-recompute-mismatch`), as do missing/malformed/duplicate/
    identity/trigger-mismatched/stale/non-admitting receipts and fresh
    evidence that no longer admits (`receipt-evidence-not-admitting`).
    Residual: the gate binds receipt to evidence; it cannot authenticate
    the evidence or trigger id themselves, so the host must reacquire both
    independently and never copy them from the receipt, must pass every
    previously consumed receipt id in `consumed_receipt_ids` (omitting it
    disables the duplicate check), and must supply the receipt retrieved
    from the Actions artifact/log surface (#3446 host contract). This
    tool performs no GitHub write and grants no Ready, merge, closure,
    workflow, protected-setting, production, or external-write authority.
    Only after verified=True may the host perform the fixed dispatch
    contract: its native GitHub Mark Ready operation, followed by
    canonical readback of `draft=false`.
    """
    _github_target_entry_guard(
        repository=repository, pr_number=pr_number, operation="review-pull-request"
    )
    if consumed_receipt_ids is not None and (
        type(consumed_receipt_ids) is not list
        or any(type(item) is not str for item in consumed_receipt_ids)
    ):
        verified, reason_codes = False, ("consumed-receipt-ids-invalid",)
    else:
        try:
            snapshot = _ready_snapshot(fresh_snapshot)
        except (TypeError, ValueError):
            verified, reason_codes = False, ("receipt-evidence-invalid",)
        else:
            try:
                verified, reason_codes = verify_ready_admission_receipt(
                    receipt,
                    repository=repository,
                    pr_number=pr_number,
                    expected_trigger_id=expected_trigger_id,
                    current_head_sha=current_head_sha,
                    current_body=current_body,
                    fresh_snapshot=snapshot,
                    consumed_receipt_ids=frozenset(consumed_receipt_ids or ()),
                )
            except (TypeError, ValueError, AttributeError, RecursionError):
                verified, reason_codes = False, ("receipt-malformed",)
    receipt_id = receipt.get("receipt_id") if isinstance(receipt, dict) else None
    return {
        "repository": repository,
        "pr_number": pr_number,
        "admitted": verified,
        "verified": verified,
        "may_mark_ready": verified,
        "receipt_id": receipt_id if type(receipt_id) is str else None,
        "reason_codes": list(reason_codes),
        "next_action": (
            "host-mark-ready-then-canonical-readback"
            if verified
            else "do-not-mark-ready-reevaluate"
        ),
        "host_dispatch_contract": (
            {
                "host_operation": "mark_pull_request_ready_for_review",
                "readback": {"draft": False},
            }
            if verified
            else None
        ),
        "ready_performed": False,
        "ready_for_review_authorized": False,
        "merge_authorized": False,
        "issue_closure_authorized": False,
        "workflow_authorized": False,
        "protected_setting_authorized": False,
        "production_authorized": False,
        "external_system_write_authorized": False,
        "github_writes_authorized": False,
        "side_effects_performed": False,
    }


# The equivalent explicit decorator application keeps the callable and registration
# identical while allowing mutmut to instrument its undecorated definition.
verify_agent_os_ready_admission_receipt_tool = mcp.tool()(verify_agent_os_ready_admission_receipt_tool)

def evaluate_agent_os_provisional_ready_reconciliation_tool(repository: str, pr_number: int, pr_lifecycle_state: str, expected_head_sha: str, observed_head_sha: str, validation_head_sha: str, aggregate_status: str) -> dict[str, object]:
    """Reconcile a provisional Ready against the aggregate outcome (#2852).

    Thin wrapper over the canonical
    `evaluate_provisional_ready_reconciliation`: exact-head aggregate
    success converges (retain Ready); failure, pending, or head drift
    requires converting the PR back to Draft. This tool performs no
    GitHub write and grants no merge, closure, workflow,
    protected-setting, production, or external-write authority; the host
    performs any rollback itself and readbacks the result.
    """
    _github_target_entry_guard(
        repository=repository, pr_number=pr_number, operation="review-pull-request"
    )
    try:
        result = evaluate_provisional_ready_reconciliation(
            repository=repository,
            pr_number=pr_number,
            pr_lifecycle_state=pr_lifecycle_state,
            expected_head_sha=expected_head_sha,
            observed_head_sha=observed_head_sha,
            validation_head_sha=validation_head_sha,
            aggregate_status=aggregate_status,
        )
    except ValueError:
        return {
            "repository": repository,
            "pr_number": pr_number,
            "expected_head_sha": expected_head_sha,
            "observed_head_sha": observed_head_sha,
            "validation_head_sha": validation_head_sha,
            "aggregate_status": aggregate_status,
            "ready_converged": False,
            "rollback_to_draft_required": True,
            "reason_codes": ["reconciliation-evidence-invalid"],
            "next_action": "convert-pull-request-back-to-draft",
            "ready_for_review_authorized": False,
            "merge_authorized": False,
            "issue_closure_authorized": False,
            "workflow_authorized": False,
            "protected_setting_authorized": False,
            "production_authorized": False,
            "external_system_write_authorized": False,
            "side_effects_performed": False,
        }
    return {
        "repository": result.repository,
        "pr_number": result.pr_number,
        "expected_head_sha": result.expected_head_sha,
        "observed_head_sha": result.observed_head_sha,
        "validation_head_sha": validation_head_sha,
        "aggregate_status": result.aggregate_status,
        "ready_converged": result.ready_converged,
        "rollback_to_draft_required": result.rollback_to_draft_required,
        "reason_codes": list(result.reason_codes),
        "next_action": result.next_action,
        "ready_for_review_authorized": False,
        "merge_authorized": result.merge_authorized,
        "issue_closure_authorized": result.issue_closure_authorized,
        "workflow_authorized": False,
        "protected_setting_authorized": False,
        "production_authorized": False,
        "external_system_write_authorized": False,
        "side_effects_performed": False,
    }


# Register the tool after its undecorated function body for real mutant coverage.
evaluate_agent_os_provisional_ready_reconciliation_tool = mcp.tool()(evaluate_agent_os_provisional_ready_reconciliation_tool)

def _completion_readback(reader, repository, issue_number, canonical_body, claims):
    from .host_github_read_transport import HostGitHubReadTransport

    if (
        type(reader) is not HostGitHubReadTransport
        or type(canonical_body) is not str
        or claims.get("assignment_goal", "engineering-verified") != "engineering-verified"
    ):
        return None
    return reader.get_engineering_completion(repository, issue_number, canonical_body, claims)


@mcp.tool()
def classify_agent_os_mission_completion_tool(repository: str, issue_number: int, branch_exists: bool, implementation_commit_count: int, draft_pr_exists: bool, canonical_pr_readback_verified: bool, capable_route_available: bool, subordinate_writes_only: bool, implementation_pr_required: bool = False, live_consumer_required: bool = False, live_consumer_requirement_source: str | None = None, live_consumer_reachability_proven: bool = False, live_consumer_identity: str | None = None, live_consumer_evidence_source: str | None = None, live_consumer_evidence_current: bool = False, live_consumer_evidence_kind: str | None = None, successor_issue_number: int | None = None, successor_current: bool = False, successor_owns_residual_live_acceptance: bool = False, canonical_pr_readback_binding: str | None = None, live_consumer_observation_binding: str | None = None, assignment_goal: str = "engineering-verified", satisfaction: dict[str, object] | None = None, current_issue_body_digest: str | None = None, current_pr_head_sha: str | None = None, satisfaction_head_sha: str | None = None, validation_status: str = "unknown", validation_head_sha: str | None = None, independent_qa_required: bool = True, independent_qa_status: str = "unknown", independent_qa_head_sha: str | None = None, pr_number: int | None = None) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    if pr_number is not None:
        _github_target_entry_guard(
            repository=repository, pr_number=pr_number, operation="read-pull-request"
        )
    # Never accept canonical assignment content from the MCP caller.
    # Reuse the production authenticated GitHub read transport.
    canonical_issue_body = None
    reader = None
    try:
        from .host_github_read_transport import build_host_github_read_transport_from_environment
        from .engineering_completion_readback import observed_issue_body
        reader = build_host_github_read_transport_from_environment()
        canonical_issue_body = observed_issue_body(reader.get_issue(repository, issue_number), issue_number)
    except (RuntimeError, ValueError, TypeError, OSError):
        pass
    # The caller selects a PR and offers claims; only the provider-owned
    # observations may establish passing outcomes.
    readback = _completion_readback(reader, repository, issue_number, canonical_issue_body, locals())
    validation_status = "passed" if readback is not None else "unknown"
    independent_qa_status = "passed" if readback is not None and readback.qa_passed else "unknown"
    if readback is not None:
        current_pr_head_sha = validation_head_sha = readback.head_sha
        independent_qa_head_sha = readback.head_sha if readback.qa_passed else None
    return classify_agent_os_mission_completion(repository=repository, issue_number=issue_number, canonical_issue_body=canonical_issue_body, branch_exists=branch_exists, implementation_commit_count=implementation_commit_count, draft_pr_exists=draft_pr_exists, canonical_pr_readback_verified=canonical_pr_readback_verified, capable_route_available=capable_route_available, subordinate_writes_only=subordinate_writes_only, implementation_pr_required=implementation_pr_required, live_consumer_required=live_consumer_required, live_consumer_requirement_source=live_consumer_requirement_source, live_consumer_reachability_proven=live_consumer_reachability_proven, live_consumer_identity=live_consumer_identity, live_consumer_evidence_source=live_consumer_evidence_source, live_consumer_evidence_current=live_consumer_evidence_current, live_consumer_evidence_kind=live_consumer_evidence_kind, successor_issue_number=successor_issue_number, successor_current=successor_current, successor_owns_residual_live_acceptance=successor_owns_residual_live_acceptance, canonical_pr_readback_binding=canonical_pr_readback_binding, live_consumer_observation_binding=live_consumer_observation_binding, assignment_goal=assignment_goal, satisfaction=satisfaction, current_issue_body_digest=current_issue_body_digest, current_pr_head_sha=current_pr_head_sha, satisfaction_head_sha=satisfaction_head_sha, validation_status=validation_status, validation_head_sha=validation_head_sha, independent_qa_required=independent_qa_required, independent_qa_status=independent_qa_status, independent_qa_head_sha=independent_qa_head_sha)


@mcp.tool()
def classify_agent_os_issue_batch_completion_tool(repository: str, issue_number: int, lane_evidence: list[dict[str, object]]) -> dict[str, object]:
    """Require PR-or-explicit-no-PR terminal proof for every selected issue lane."""
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    for _lane_item in lane_evidence:
        _github_target_entry_guard(
            repository=repository,
            issue_number=_lane_item.get("issue_number"),
            operation="read-issue",
        )
        if _lane_item.get("pr_number") is not None:
            _github_target_entry_guard(
                repository=repository, pr_number=_lane_item["pr_number"], operation="read-pull-request"
            )
    require_distinct_lane_issues(lane["issue_number"] for lane in lane_evidence)
    # Read the canonical body for every selected lane; no caller-provided
    # body or declared subset can establish assignment completeness.
    canonical_issue_bodies = {}
    reader = None
    try:
        from .host_github_read_transport import build_host_github_read_transport_from_environment
        from .engineering_completion_readback import observed_issue_body
        reader = build_host_github_read_transport_from_environment()
        for lane in lane_evidence:
            lane_number = lane.get("issue_number")
            if type(lane_number) is not int:
                continue
            body = observed_issue_body(reader.get_issue(repository, lane_number), lane_number)
            if body is not None:
                canonical_issue_bodies[lane_number] = body
    except (RuntimeError, ValueError, TypeError, OSError):
        pass
    # Each lane needs its own exact provider observation.
    safe_lanes = []
    for lane in lane_evidence:
        safe_lane = dict(lane)
        safe_lane["validation_status"] = "unknown"
        safe_lane["independent_qa_status"] = "unknown"
        lane_number = lane.get("issue_number")
        if type(lane_number) is int and lane.get("pr_required") == "yes":
            readback = _completion_readback(
                reader, repository, lane_number, canonical_issue_bodies.get(lane_number),
                {**lane, "implementation_pr_required": True},
            )
            if readback is not None:
                safe_lane["current_pr_head_sha"] = safe_lane["validation_head_sha"] = readback.head_sha
                safe_lane["validation_status"] = "passed"
                safe_lane["independent_qa_head_sha"] = readback.head_sha if readback.qa_passed else None
                safe_lane["independent_qa_status"] = "passed" if readback.qa_passed else "unknown"
        safe_lanes.append(safe_lane)
    return classify_issue_batch_completion(repository=repository, issue_number=issue_number, lane_evidence=safe_lanes, canonical_issue_bodies=canonical_issue_bodies)


@mcp.tool()
def classify_agent_os_investigation_completion_tool(repository: str, issue_number: int, material_branch_states: tuple[str, ...], executable_next_action_available: bool, subordinate_write_performed: bool) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    decision = evaluate_investigation_completion_admission(repository=repository, issue_number=issue_number, material_branch_states=material_branch_states, executable_next_action_available=executable_next_action_available, subordinate_write_performed=subordinate_write_performed)
    payload = asdict(decision); payload["reason_codes"] = list(decision.reason_codes); payload["agent_os_continuation"] = completion_continuation_payload(terminal=decision.completion_admissible, blocked=(not decision.completion_admissible and not decision.executable_next_action_available), next_action=decision.next_action, reason_codes=decision.reason_codes); return payload


@mcp.tool()
def classify_agent_os_continuation_tool(repository: str, issue_number: int, operation_id: str, surface_outcome: str, approved_alternative_capability: str | None = None, branch: str | None = None, pull_request: int | None = None, checkpoint_id: str | None = None, lease_id: str | None = None, prior_effect: str = "none-proven", target_identity_reacquired: bool = False, requires_exact_blob_identity: bool = False, exact_blob_identity_reacquired: bool = False, runtime_surface_transition: bool = False, evidence_compatibility_confirmed: bool = False, active_foreign_lease: bool = False, equivalent_transition_repeated: bool = False, material_decision_required: bool = False, alternative_widens_authority: bool = False, non_absorbed_domain: str | None = None) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    if pull_request is not None:
        _github_target_entry_guard(
            repository=repository, pr_number=pull_request, operation="read-pull-request"
        )
    return classify_agent_os_continuation(repository=repository, issue_number=issue_number, operation_id=operation_id, surface_outcome=surface_outcome, approved_alternative_capability=approved_alternative_capability, branch=branch, pull_request=pull_request, checkpoint_id=checkpoint_id, lease_id=lease_id, prior_effect=prior_effect, target_identity_reacquired=target_identity_reacquired, requires_exact_blob_identity=requires_exact_blob_identity, exact_blob_identity_reacquired=exact_blob_identity_reacquired, runtime_surface_transition=runtime_surface_transition, evidence_compatibility_confirmed=evidence_compatibility_confirmed, active_foreign_lease=active_foreign_lease, equivalent_transition_repeated=equivalent_transition_repeated, material_decision_required=material_decision_required, alternative_widens_authority=alternative_widens_authority, non_absorbed_domain=non_absorbed_domain)


@mcp.tool()
def classify_agent_os_bulk_repair_continuation_tool(repository: str, issue_number: int, requested_pull_requests: list[int], candidate_evidence: list[dict[str, object]], parent_authorization_current: bool = True) -> dict[str, object]:
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    for _requested_pr in requested_pull_requests:
        _github_target_entry_guard(
            repository=repository, pr_number=_requested_pr, operation="read-pull-request"
        )
    for _repair_candidate in candidate_evidence:
        if _repair_candidate.get("pull_request_number") is not None:
            _github_target_entry_guard(
                repository=repository,
                pr_number=_repair_candidate.get("pull_request_number"),
                operation="read-pull-request",
            )
    return classify_bulk_repair_continuation(repository=repository, issue_number=issue_number, requested_pull_requests=requested_pull_requests, candidate_evidence=candidate_evidence, parent_authorization_current=parent_authorization_current)


@mcp.tool()
def admit_agent_os_issue_comment_mutation_tool(
    phase: str,
    issue_number: int,
    evidence_kind: str = "defect",
    target_open: bool = False,
    state_current: bool = False,
    open_owner_issue_number: int | None = None,
    historical_lineage_issue_number: int | None = None,
    intended_body: str | None = None,
    provider_reported_success: bool | None = None,
    readback_complete: bool = False,
    comments: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Run the issue-comment write boundary: pre-write verify-open guard (#2741) or post-write canonical readback (#2785). Never performs the write."""
    _github_target_entry_guard(
        repository=None, issue_number=issue_number, operation="update-issue"
    )
    if open_owner_issue_number is not None:
        _github_target_entry_guard(
            repository=None, issue_number=open_owner_issue_number, operation="read-issue"
        )
    if historical_lineage_issue_number is not None:
        _github_target_entry_guard(
            repository=None,
            issue_number=historical_lineage_issue_number,
            operation="read-issue",
        )
    return evaluate_issue_comment_mutation_boundary_for_host(
        phase=phase,
        issue_number=issue_number,
        evidence_kind=evidence_kind,
        target_open=target_open,
        state_current=state_current,
        open_owner_issue_number=open_owner_issue_number,
        historical_lineage_issue_number=historical_lineage_issue_number,
        intended_body=intended_body,
        provider_reported_success=provider_reported_success,
        readback_complete=readback_complete,
        comments=tuple(comments or ()),
    )


@mcp.tool()
def project_agent_os_lane_post_pr_issue_reconciliation_tool(
    phase: str,
    issue_number: int,
    issue_open: bool = False,
    lifecycle_labels: tuple[str, ...] = (),
    linked_pull_request_number: int = 0,
    pr_state: str = "draft",
    pr_head_sha: str = "",
    pr_readback_current: bool = False,
    closure_authorized: bool = False,
    evidence_current: bool = False,
    plan: dict[str, object] | None = None,
    repository: str | None = None,
    state_reason: str | None = None,
) -> dict[str, object]:
    """Project the Safe Implementation Lane post-PR issue disposition (#2791) or prove it from the canonical post-mutation readback. Never grants merge/Ready authority.

    `repository` and `state_reason` (#3690 ADV-5) carry the canonical issue identity and closure reason: a closed issue is reconciled only when closed as `completed` with no stale Ready label, and a readback naming a repository other than the plan's never proves reconciliation.
    """
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="read-issue"
    )
    if linked_pull_request_number:
        _github_target_entry_guard(
            repository=None,
            pr_number=linked_pull_request_number,
            operation="read-pull-request",
        )
    return project_lane_post_pr_issue_reconciliation_for_host(
        phase=phase,
        issue_number=issue_number,
        issue_open=issue_open,
        lifecycle_labels=tuple(lifecycle_labels),
        linked_pull_request_number=linked_pull_request_number,
        pr_state=pr_state,
        pr_head_sha=pr_head_sha,
        pr_readback_current=pr_readback_current,
        closure_authorized=closure_authorized,
        evidence_current=evidence_current,
        plan=plan,
        repository=repository,
        state_reason=state_reason,
    )


def _closure_snapshot(item: dict[str, object]) -> LifecycleStateSnapshot:
    """Reconstruct the canonical lifecycle snapshot from host-supplied evidence.

    The dataclass validates its own content digest; malformed or inconsistent
    items raise and the closure tools fail closed.
    """
    return LifecycleStateSnapshot(
        repository=item["repository"],
        issue_number=item["issue_number"],
        pull_request_number=item.get("pull_request_number"),
        source_head=item.get("source_head"),
        base_head=item.get("base_head"),
        pr_state=item["pr_state"],
        merged=item["merged"],
        issue_state=item["issue_state"],
        review_state=item["review_state"],
        unresolved_threads=item["unresolved_threads"],
        lifecycle_labels=tuple(item["lifecycle_labels"]),
        observed_revision=item["observed_revision"],
    )


def _closure_acceptance(item: dict[str, object]) -> ClosureAcceptanceEvidence:
    return ClosureAcceptanceEvidence(
        verdict=item["verdict"],
        evidence_id=item["evidence_id"],
        evaluator_id=item["evaluator_id"],
        issue_number=item.get("issue_number"),
        validated_head_sha=item.get("validated_head_sha"),
    )


def _closure_authorization(item: dict[str, object]) -> LifecycleMutationAuthorization:
    """Reconstruct the canonical lifecycle authorization (to_dict shape).

    The dataclass recomputes its content-bound authorization id and revision;
    a tampered or synthetic authorization raises and the verify tool fails
    closed.
    """
    return LifecycleMutationAuthorization(
        schema_version=item["schema_version"],
        repository=item["repository"],
        issue_number=item["issue_number"],
        pull_request_number=item.get("pull_request_number"),
        authorized_mutations=tuple(item["authorized_mutations"]),
        expected_source_head=item.get("expected_source_head"),
        expected_base_head=item.get("expected_base_head"),
        expected_pr_state=item["expected_pr_state"],
        expected_merged=item["expected_merged"],
        expected_issue_state=item["expected_issue_state"],
        expected_review_state=item["expected_review_state"],
        expected_unresolved_threads=item["expected_unresolved_threads"],
        expected_lifecycle_labels=tuple(item["expected_lifecycle_labels"]),
        observed_at_revision=item["observed_at_revision"],
        state=item["state"],
        authorizer_id=item["authorizer_id"],
        decision_id=item["decision_id"],
        authorization_id=item.get("authorization_id", ""),
        authorization_revision=item.get("authorization_revision", ""),
    )


def _refused_closure_projection(
    *,
    repository: str,
    issue_number: int,
    reason_codes: tuple[str, ...],
    next_action: str,
) -> dict[str, object]:
    """Fail-closed closure projection: no admission, no verification, no write."""
    return {
        "repository": repository,
        "issue_number": issue_number,
        "admitted": False,
        "verified": False,
        "reason_codes": list(reason_codes),
        "next_action": next_action,
        "host_dispatch_contract": None,
        "post_close_reconciliation_contract": None,
        "closure_performed": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "execution_authorized": False,
        "side_effects_performed": False,
    }


@mcp.tool()
def admit_agent_os_issue_closure_tool(
    repository: str,
    issue_number: int,
    owner_decision: dict[str, object],
    acceptance: dict[str, object],
    snapshot: dict[str, object],
    satisfaction: dict[str, object] | None = None,
    current_issue_body_digest: str | None = None,
) -> dict[str, object]:
    """Evaluate governed issue-closure admission for one issue (#3489).

    Builds the single content-bound, non-performing closure receipt through
    the canonical `evaluate_issue_closure`: the recorded owner decision must
    authorize exactly the close-issue mutation for this issue, the acceptance
    evidence must be an independent pass (evaluator != authorizer), and
    admission is bound to the exact issue and the snapshot's observed
    revision. The receipt is returned verbatim — its exact shape is what
    `verify_agent_os_issue_closure_admission_tool` later consumes. This tool
    performs no GitHub write and grants no closure authority by itself.
    """
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="update-issue"
    )
    try:
        decision = LifecycleOwnerDecision(
            repository=owner_decision["repository"],
            issue_number=owner_decision["issue_number"],
            requested_mutations=tuple(owner_decision["requested_mutations"]),
            authorizer_id=owner_decision["authorizer_id"],
            decision_id=owner_decision["decision_id"],
            decision_recorded=owner_decision["decision_recorded"],
            pull_request_number=owner_decision.get("pull_request_number"),
        )
        evidence = _closure_acceptance(acceptance)
        snap = _closure_snapshot(snapshot)
        request = IssueClosureRequest(
            decision=decision, acceptance=evidence, satisfaction=satisfaction
        )
    except (KeyError, TypeError, ValueError):
        return _refused_closure_projection(
            repository=repository,
            issue_number=issue_number,
            reason_codes=("closure-evidence-invalid",),
            next_action="supply-canonical-closure-evidence",
        )
    if (
        decision.repository != repository
        or decision.issue_number != issue_number
        or snap.repository != repository
        or snap.issue_number != issue_number
    ):
        return _refused_closure_projection(
            repository=repository,
            issue_number=issue_number,
            reason_codes=("closure-target-binding-mismatch",),
            next_action="reacquire-issue-and-reevaluate",
        )
    return evaluate_issue_closure(
        request, snap, current_issue_body_digest=current_issue_body_digest
    )


@mcp.tool()
def verify_agent_os_issue_closure_admission_tool(
    repository: str,
    issue_number: int,
    receipt: dict[str, object],
    authorization: dict[str, object],
    fresh_snapshot: dict[str, object],
    acceptance: dict[str, object],
    current_issue_body_digest: str | None = None,
    satisfaction: dict[str, object] | None = None,
) -> dict[str, object]:
    """Verify a closure-admission receipt against a fresh snapshot (#3489).

    The caller-bound host gate, the closure analogue of the Ready admission
    receipt check: it recomputes the admission outside the receipt via
    `verify_closure_admission_receipt`. Returns verified=True only when the
    receipt is the exact, still-current admitted closure for this issue and
    revision — any drift, forgery, stale revision, changed labels/state,
    non-independent or non-pass acceptance, or a protected target fails
    closed. This tool performs no GitHub write. Only after verified=True
    may the host perform the fixed dispatch contract: its native GitHub
    issue-update operation (ChatGPT connector `update_issue`; GitHub MCP
    `issue_write`) with method=update, state=closed, state_reason=completed,
    followed by canonical readback of the exact repository, issue number,
    closed state, and completed reason, and then by the fixed post-close
    reconciliation contract (#3489 requirement 3): remove exactly
    ``status:ready`` only when the batch flagged it stale, post the
    deterministic evidence comment, and re-read to verify label absence
    and comment presence by receipt id. A reconciliation failure never
    reverses a verified closure and never stops the next batch item.

    `satisfaction` (#3690 ADV-6/ADV-7) is the satisfaction record the host
    reacquired independently of the receipt. The receipt id is an unkeyed
    hash a caller can recompute, so a receipt's own satisfaction block is
    never trusted: a receipt citing satisfaction verifies only with the
    matching trusted record, and a supplied record verifies only a receipt
    carrying exactly its block. `current_issue_body_digest` must then match
    that trusted record's digest; a digest without a trusted record fails
    closed. Both checks are owned by `verify_closure_admission_receipt`.
    """
    _github_target_entry_guard(
        repository=repository, issue_number=issue_number, operation="update-issue"
    )
    try:
        auth = _closure_authorization(authorization)
        snap = _closure_snapshot(fresh_snapshot)
        evidence = _closure_acceptance(acceptance)
    except (KeyError, TypeError, ValueError):
        return _refused_closure_projection(
            repository=repository,
            issue_number=issue_number,
            reason_codes=("closure-verification-evidence-invalid",),
            next_action="supply-canonical-closure-evidence",
        )
    if (
        auth.repository != repository
        or auth.issue_number != issue_number
        or snap.repository != repository
        or snap.issue_number != issue_number
    ):
        return _refused_closure_projection(
            repository=repository,
            issue_number=issue_number,
            reason_codes=("closure-target-binding-mismatch",),
            next_action="reacquire-issue-and-reevaluate",
        )
    # The canonical gate owns the trusted-satisfaction binding and the
    # body-digest currentness check; never turn missing or mismatched
    # evidence into a verified write.
    verified = verify_closure_admission_receipt(
        receipt,
        authorization=auth,
        fresh_snapshot=snap,
        acceptance=evidence,
        satisfaction=satisfaction,
        current_issue_body_digest=current_issue_body_digest,
    )
    return {
        "repository": repository,
        "issue_number": issue_number,
        "admitted": verified,
        "verified": verified,
        "receipt_id": receipt.get("receipt_id") if isinstance(receipt, dict) else None,
        "reason_codes": [] if verified else ["closure-admission-not-verified"],
        "next_action": (
            "host-close-issue-then-canonical-readback"
            if verified
            else "do-not-dispatch-closure-reevaluate"
        ),
        "host_dispatch_contract": (
            {
                **CLOSURE_HOST_DISPATCH_CONTRACT,
                "chatgpt_connector_tool": "update_issue",
            }
            if verified
            else None
        ),
        "post_close_reconciliation_contract": (
            dict(POST_CLOSE_RECONCILIATION_CONTRACT) if verified else None
        ),
        "closure_performed": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "execution_authorized": False,
        "side_effects_performed": False,
    }


# #3372: the ChatGPT publication profile is intentionally narrower than the
# complete repository-local MCP registration. SDK tool removal affects both
# tools/list and tools/call; UI-side tool toggles cannot enforce this boundary.
# #3489: the two closure admission tools join the owner-approved published
# surface; host attachment of the widened surface remains #3559 host work.
# SC-11 (owner decision 2026-12-22): the two Ready host-gate tools join the
# same published surface (5 -> 7) so the ChatGPT host can call the receipt
# verification and provisional reconciliation gates without executing repo
# code; both are read-only and grant no authority.
_CHATGPT_PUBLICATION_PROFILE = "chatgpt-governance"
_CHATGPT_PUBLICATION_TOOLS = frozenset(
    {
        "admit_agent_os_issue_comment_mutation_tool",
        "project_agent_os_lane_post_pr_issue_reconciliation_tool",
        "admit_agent_os_ready_for_review_tool",
        "verify_agent_os_ready_admission_receipt_tool",
        "evaluate_agent_os_provisional_ready_reconciliation_tool",
        "admit_agent_os_issue_closure_tool",
        "verify_agent_os_issue_closure_admission_tool",
    }
)

# #2425: one additional opt-in profile exposing exactly the CKR6 tools plus
# the thin R07 consumption wrapper. The seven-tool chatgpt-governance
# surface above is unchanged; the two profiles are disjoint and neither
# widens the other.
_CHATGPT_CKR6_OPT_IN_PROFILE = "chatgpt-ckr6-opt-in"
_CHATGPT_CKR6_OPT_IN_TOOLS = frozenset(
    {
        "activate_agent_os_issue_start_lessons_tool",
        "activate_agent_os_failed_repair_tool",
        "admit_agent_os_failed_repair_tool",
        "consume_agent_os_ckr6_result_tool",
    }
)

_MCP_PUBLICATION_PROFILES: dict[str, frozenset[str]] = {
    _CHATGPT_PUBLICATION_PROFILE: _CHATGPT_PUBLICATION_TOOLS,
    _CHATGPT_CKR6_OPT_IN_PROFILE: _CHATGPT_CKR6_OPT_IN_TOOLS,
    "ckr6-verified-guidance": frozenset({"retrieve_agent_os_verified_guidance_tool"}),
}


def _apply_publication_profile(server: MCPServer, profile: str) -> None:
    """Fail closed unless this server can expose exactly the profile's tools.

    Same list_tools/remove_tool pattern as the governance profile; the
    allowlist comes from ``_MCP_PUBLICATION_PROFILES``, never from caller
    input. Unknown profile names raise KeyError; ``main()`` guards first
    and refuses startup for them instead.
    """
    tools = _MCP_PUBLICATION_PROFILES[profile]
    registered = {tool.name for tool in asyncio.run(server.list_tools())}
    missing = tools - registered
    if missing:
        raise RuntimeError("Agent OS publication missing approved tools: " + ", ".join(sorted(missing)))
    for name in sorted(registered - tools):
        server.remove_tool(name)
    exposed = {tool.name for tool in asyncio.run(server.list_tools())}
    if exposed != tools:
        raise RuntimeError("Agent OS publication tool containment failed")


def _apply_chatgpt_publication_profile(server: MCPServer) -> None:
    """Fail closed unless this server can expose exactly the approved seven tools.

    Use the supported MCP SDK list_tools/remove_tool API, before listening.
    Existing in-process contracts and the normal local registration are unchanged.
    """
    _apply_publication_profile(server, _CHATGPT_PUBLICATION_PROFILE)


def main() -> None:
    profile = os.environ.get("AGENT_OS_MCP_TOOL_PROFILE")
    if profile is None:
        pass
    elif profile == "local-ast-grep":
        from .ast_grep_tool import TOOL, register_ast_grep_tool

        # Start a separate, single-tool instance. Other publication surfaces
        # and repository-local default registration remain byte-for-byte unchanged.
        local = MCPServer("Agent OS Structural Context")
        register_ast_grep_tool(local)
        if {tool.name for tool in asyncio.run(local.list_tools())} != {TOOL}:
            raise RuntimeError("Agent OS structural profile tool containment failed")
        local.run(transport="stdio")
        return
    elif profile == "ckr6-verified-guidance":
        from .ckr6_agent_guidance_mcp import register_verified_guidance_tool
        register_verified_guidance_tool(mcp)
        _apply_publication_profile(mcp, profile)
    elif profile in _MCP_PUBLICATION_PROFILES:
        _apply_publication_profile(mcp, profile)
    else:
        raise RuntimeError("Unrecognized AGENT_OS_MCP_TOOL_PROFILE; refusing MCP startup")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
