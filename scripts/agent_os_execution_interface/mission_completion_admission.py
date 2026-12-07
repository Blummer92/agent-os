from __future__ import annotations

import re
from dataclasses import dataclass, field

from scripts.agent_os_issue_acceptance.satisfaction_snapshot import validate_satisfaction_snapshot
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

_DRAFT_ONLY = re.compile(r"(?im)^assignment_goal:[ \t]*draft-pr-delivery[ \t]*$")
_QA_OPTIONAL = re.compile(r"(?im)^independent_qa:[ \t]*not-required[ \t]*$")
_QA_REQUIRED = re.compile(r"(?im)^independent_qa:[ \t]*required[ \t]*$")
_ENGINEERING = re.compile(r"(?im)^assignment_goal:[ \t]*engineering-verified[ \t]*$")


LIVE_CONSUMER_OBSERVATION = "live-consumer-observation"


@dataclass(frozen=True, slots=True)
class MissionCompletionAdmission:
    repository: str
    issue_number: int
    branch_exists: bool
    implementation_commit_count: int
    draft_pr_exists: bool
    canonical_pr_readback_verified: bool
    capable_route_available: bool
    subordinate_writes_only: bool
    live_consumer_required: bool
    live_consumer_requirement_source: str | None
    live_consumer_reachability_proven: bool
    live_consumer_identity: str | None
    live_consumer_evidence_source: str | None
    live_consumer_evidence_current: bool
    live_consumer_evidence_kind: str | None
    successor_issue_number: int | None
    successor_current: bool
    successor_owns_residual_live_acceptance: bool
    completion_admissible: bool
    reason_codes: tuple[str, ...]
    next_action: str
    #: Digest binding the ``canonical_pr_readback_verified`` claim to the
    #: canonical readback observation the caller already reacquired. Carried
    #: for provenance; a True claim without a binding fails closed.
    canonical_pr_readback_binding: str | None
    #: Digest binding the ``live_consumer_reachability_proven`` claim to the
    #: live observation the caller already reacquired. Carried for provenance;
    #: a True claim without a binding fails closed.
    live_consumer_observation_binding: str | None
    github_writes_authorized: bool = field(default=False, init=False)
    merge_authorized: bool = field(default=False, init=False)
    issue_closure_authorized: bool = field(default=False, init=False)
    workflow_authorized: bool = field(default=False, init=False)
    production_authorized: bool = field(default=False, init=False)
    external_system_write_authorized: bool = field(default=False, init=False)
    assignment_goal: str = "engineering-verified"
    unresolved_criteria: tuple[str, ...] = ()


def evaluate_mission_completion_admission(
    *,
    repository: str,
    issue_number: int,
    branch_exists: bool,
    implementation_commit_count: int,
    draft_pr_exists: bool,
    canonical_pr_readback_verified: bool,
    capable_route_available: bool,
    subordinate_writes_only: bool,
    implementation_pr_required: bool = False,
    live_consumer_required: bool = False,
    live_consumer_requirement_source: str | None = None,
    live_consumer_reachability_proven: bool = False,
    live_consumer_identity: str | None = None,
    live_consumer_evidence_source: str | None = None,
    live_consumer_evidence_current: bool = False,
    live_consumer_evidence_kind: str | None = None,
    successor_issue_number: int | None = None,
    successor_current: bool = False,
    successor_owns_residual_live_acceptance: bool = False,
    canonical_pr_readback_binding: str | None = None,
    live_consumer_observation_binding: str | None = None,
    assignment_goal: str = "engineering-verified",
    canonical_issue_body: str | None = None,
    satisfaction: dict[str, object] | None = None,
    current_issue_body_digest: str | None = None,
    current_pr_head_sha: str | None = None,
    satisfaction_head_sha: str | None = None,
    validation_status: str = "unknown",
    validation_head_sha: str | None = None,
    independent_qa_required: bool = True,
    independent_qa_status: str = "unknown",
    independent_qa_head_sha: str | None = None,
) -> MissionCompletionAdmission:
    """Project whether bounded repository delivery may be represented as complete.

    The caller supplies already-reacquired canonical evidence. Repository delivery
    is sufficient only for explicit draft delivery. Engineering completion
    requires current criterion, validation, and independent QA evidence. When the issue contract itself
    requires a live host/runtime/connector consumer, a completion claim additionally
    needs current source-specific live observation tied to the exact consumer
    identity, unless the issue is only the repository child and current evidence
    proves a successor issue owns the residual live-acceptance obligation.

    Packaging, registration, fixtures, contracts, and unit tests are repository
    evidence only; they are never treated as live-consumer observation here.

    Narration is not evidence: a bare asserted boolean claims nothing. When
    ``canonical_pr_readback_verified`` is True the caller must also supply
    ``canonical_pr_readback_binding`` -- a digest string binding the claim to the
    canonical readback observation already reacquired -- and when
    ``live_consumer_reachability_proven`` is True the caller must also supply
    ``live_consumer_observation_binding``. A True claim without its binding fails
    closed as unproven. Bindings are verified for non-emptiness and shape only;
    this pure seam performs no reads and cannot re-verify the readback itself.

    This projection performs no reads or writes and grants no merge, closure,
    workflow, production, external-system, or GitHub-write authority.
    """
    _validate_identity(repository, issue_number)
    for name, value in (
        ("branch_exists", branch_exists),
        ("draft_pr_exists", draft_pr_exists),
        ("canonical_pr_readback_verified", canonical_pr_readback_verified),
        ("capable_route_available", capable_route_available),
        ("subordinate_writes_only", subordinate_writes_only),
        ("implementation_pr_required", implementation_pr_required),
        ("live_consumer_required", live_consumer_required),
        ("live_consumer_reachability_proven", live_consumer_reachability_proven),
        ("live_consumer_evidence_current", live_consumer_evidence_current),
        ("successor_current", successor_current),
        (
            "successor_owns_residual_live_acceptance",
            successor_owns_residual_live_acceptance,
        ),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be built-in bool")
    if type(implementation_commit_count) is not int or implementation_commit_count < 0:
        raise ValueError(
            "implementation_commit_count must be a non-negative built-in integer"
        )
    for name, value in (
        ("live_consumer_requirement_source", live_consumer_requirement_source),
        ("live_consumer_identity", live_consumer_identity),
        ("live_consumer_evidence_source", live_consumer_evidence_source),
        ("live_consumer_evidence_kind", live_consumer_evidence_kind),
        ("canonical_pr_readback_binding", canonical_pr_readback_binding),
        ("live_consumer_observation_binding", live_consumer_observation_binding),
    ):
        if value is not None and (type(value) is not str or not value.strip()):
            raise ValueError(f"{name} must be None or non-empty exact text")
    if successor_issue_number is not None and (
        type(successor_issue_number) is not int or successor_issue_number < 1
    ):
        raise ValueError(
            "successor_issue_number must be None or a positive built-in integer"
        )

    if type(assignment_goal) is not str or assignment_goal not in (
        "draft-pr-delivery", "engineering-verified"
    ):
        raise ValueError("assignment_goal must be draft-pr-delivery or engineering-verified")
    if type(independent_qa_required) is not bool:
        raise TypeError("independent_qa_required must be built-in bool")
    reasons: list[str] = []
    success_reasons: list[str] = []
    unresolved_criteria: tuple[str, ...] = ()
    # A digest supplied by the caller does not prove that the criterion
    # population is complete. The host must supply the original issue body
    # from its authenticated read, not from a caller-selected sublist.
    parsed, original, canonical_reasons = _read_canonical_criteria(
        canonical_issue_body, current_issue_body_digest
    )
    reasons.extend(canonical_reasons)
    if parsed and type(canonical_issue_body) is str:
        declared_goals = re.findall(r"(?im)^assignment_goal:[^\n]*$", canonical_issue_body)
        draft_only = len(declared_goals) == 1 and bool(_DRAFT_ONLY.fullmatch(declared_goals[0]))
        expected_goal = "draft-pr-delivery" if draft_only else "engineering-verified"
        if assignment_goal != expected_goal or (
            declared_goals and not draft_only
            and (len(declared_goals) != 1 or not _ENGINEERING.fullmatch(declared_goals[0]))
        ):
            reasons.append("assignment-goal-not-canonical")
        qa_declarations = re.findall(r"(?im)^independent_qa:[^\n]*$", canonical_issue_body)
        qa_optional = len(qa_declarations) == 1 and bool(_QA_OPTIONAL.fullmatch(qa_declarations[0]))
        if independent_qa_required != (not qa_optional) or (
            qa_declarations and not qa_optional
            and (len(qa_declarations) != 1 or not _QA_REQUIRED.fullmatch(qa_declarations[0]))
        ):
            reasons.append("assignment-qa-requirement-not-canonical")
        reasons.extend(
            _criteria_population_reasons(original, expected_goal == "engineering-verified")
        )
    if not branch_exists:
        reasons.append("implementation-branch-not-proven")
    if implementation_commit_count == 0:
        reasons.append("implementation-not-started")
    if not draft_pr_exists:
        reasons.append("draft-pr-not-proven")
    if (draft_pr_exists and not canonical_pr_readback_verified) or (
        canonical_pr_readback_verified
        and canonical_pr_readback_binding != f"readback-digest:canonical-pr:{issue_number}"
    ):
        reasons.append("canonical-pr-readback-not-proven")
    if subordinate_writes_only:
        reasons.append("subordinate-write-is-not-parent-completion")
    if implementation_pr_required and not draft_pr_exists:
        reasons.append("required-implementation-pr-not-proven")

    if live_consumer_required:
        # Requirement source identifies this issue; observation source is
        # provenance only and cannot replace an issue-bound observation.
        if live_consumer_requirement_source != f"issue-contract:#{issue_number}":
            reasons.append("required-live-consumer-contract-source-not-proven")

        direct_reasons: list[str] = []
        if not live_consumer_reachability_proven:
            direct_reasons.append("required-live-consumer-reachability-not-proven")
        else:
            if live_consumer_identity is None:
                direct_reasons.append("required-live-consumer-identity-not-proven")
            if live_consumer_observation_binding is None or (
                live_consumer_identity is not None
                and live_consumer_observation_binding
                != f"observation-digest:live-consumer:{live_consumer_identity}:{issue_number}"
            ):
                direct_reasons.append("required-live-consumer-reachability-not-proven")
            if live_consumer_evidence_source is None:
                direct_reasons.append("required-live-consumer-evidence-source-not-proven")
            if not live_consumer_evidence_current:
                direct_reasons.append("required-live-consumer-evidence-not-current")
            if live_consumer_evidence_kind != LIVE_CONSUMER_OBSERVATION:
                direct_reasons.append("required-live-consumer-evidence-not-live-observation")

        if successor_issue_number == issue_number:
            reasons.append("residual-live-successor-identity-not-proven")
        elif not direct_reasons:
            success_reasons.append("required-live-consumer-current-observation-proven")
        elif any((successor_issue_number is not None, successor_current,
                  successor_owns_residual_live_acceptance)):
            if successor_issue_number is None:
                reasons.append("residual-live-successor-identity-not-proven")
            if not successor_current:
                reasons.append("residual-live-successor-currentness-not-proven")
            if not successor_owns_residual_live_acceptance:
                reasons.append("residual-live-successor-ownership-not-proven")
            if successor_issue_number is not None and successor_current and successor_owns_residual_live_acceptance:
                success_reasons.append("residual-live-acceptance-owned-by-current-successor")
        else:
            reasons.extend(direct_reasons)

    # Reuse the strict #3680 criterion validator rather than accepting a
    # caller-asserted completion flag. All currentness inputs are readback
    # evidence supplied by the host, not authorization granted by this seam.
    if assignment_goal == "engineering-verified":
        snapshot_reasons, unresolved_criteria = reconcile_criterion_snapshot(
            satisfaction,
            repository=repository,
            issue_number=issue_number,
            current_issue_body_digest=current_issue_body_digest,
            original=original,
        )
        reasons.extend(snapshot_reasons)
        if not _sha(current_issue_body_digest, 64):
            reasons.append("current-issue-revision-not-proven")
        if not _sha(current_pr_head_sha, 40):
            reasons.append("current-pr-head-not-proven")
        if not _sha(satisfaction_head_sha, 40) or satisfaction_head_sha != current_pr_head_sha:
            reasons.append("assignment-criterion-pr-lineage-not-current")
        if validation_status != "passed":
            reasons.append("required-validation-not-passed")
        if not _sha(validation_head_sha, 40) or validation_head_sha != current_pr_head_sha:
            reasons.append("required-validation-head-not-current")
        if independent_qa_required:
            if independent_qa_status != "passed":
                reasons.append("independent-qa-not-passed")
            if not _sha(independent_qa_head_sha, 40) or independent_qa_head_sha != current_pr_head_sha:
                reasons.append("independent-qa-head-not-current")

    if not reasons:
        completion_admissible = True
        next_action = (
            "report-engineering-assignment-verified"
            if assignment_goal == "engineering-verified"
            else "report-canonically-verified-draft-pr-delivery"
        )
        reasons.extend(success_reasons)
        reasons.append("canonical-implementation-delivery-proven")
        if assignment_goal == "engineering-verified":
            reasons.append("engineering-assignment-verified")
    else:
        completion_admissible = False
        if any(
            reason.startswith("required-live-consumer-")
            or reason.startswith("residual-live-successor-")
            for reason in reasons
        ):
            next_action = "reconcile-live-consumer-or-successor-evidence"
        elif capable_route_available:
            if subordinate_writes_only:
                next_action = "continue-same-lineage-on-capable-implementation-route"
            elif draft_pr_exists and any(
                code.startswith(("canonical-assignment-", "assignment-goal-", "assignment-qa-"))
                for code in reasons
            ):
                next_action = "reacquire-current-acceptance-evidence"
            elif draft_pr_exists and "assignment-criteria-incomplete" in reasons:
                next_action = "reconcile-unresolved-assignment-criteria"
            elif draft_pr_exists and any(
                code.startswith(("assignment-criterion-", "current-issue-", "current-pr-head-"))
                for code in reasons
            ):
                next_action = "reacquire-current-acceptance-evidence"
            elif draft_pr_exists and any(code.startswith("required-validation-") for code in reasons):
                next_action = "repair-or-rerun-required-validation"
            elif draft_pr_exists and any(code.startswith("independent-qa-") for code in reasons):
                next_action = "repair-or-reconcile-independent-qa"
            else:
                next_action = "continue-same-lineage-on-capable-implementation-route"
        else:
            next_action = (
                "report-exact-patch-capability-blocker-without-completion-claim"
            )

    return MissionCompletionAdmission(
        repository=repository,
        issue_number=issue_number,
        branch_exists=branch_exists,
        implementation_commit_count=implementation_commit_count,
        draft_pr_exists=draft_pr_exists,
        canonical_pr_readback_verified=canonical_pr_readback_verified,
        capable_route_available=capable_route_available,
        subordinate_writes_only=subordinate_writes_only,
        live_consumer_required=live_consumer_required,
        live_consumer_requirement_source=live_consumer_requirement_source,
        live_consumer_reachability_proven=live_consumer_reachability_proven,
        live_consumer_identity=live_consumer_identity,
        live_consumer_evidence_source=live_consumer_evidence_source,
        live_consumer_evidence_current=live_consumer_evidence_current,
        live_consumer_evidence_kind=live_consumer_evidence_kind,
        successor_issue_number=successor_issue_number,
        successor_current=successor_current,
        successor_owns_residual_live_acceptance=(
            successor_owns_residual_live_acceptance
        ),
        completion_admissible=completion_admissible,
        reason_codes=tuple(reasons),
        next_action=next_action,
        canonical_pr_readback_binding=canonical_pr_readback_binding,
        live_consumer_observation_binding=live_consumer_observation_binding,
        assignment_goal=assignment_goal,
        unresolved_criteria=unresolved_criteria,
    )


@dataclass(frozen=True, slots=True)
class CanonicalCriterionEvidence:
    """Criterion evidence reconciled against the authenticated canonical issue."""

    reason_codes: tuple[str, ...]
    unresolved_criteria: tuple[str, ...]


def evaluate_canonical_criterion_evidence(
    *,
    repository: str,
    issue_number: int,
    canonical_issue_body: str | None,
    current_issue_body_digest: str | None,
    satisfaction: dict[str, object] | None,
) -> CanonicalCriterionEvidence:
    """Bind a criterion snapshot to the current canonical issue scope.

    This is the same parse, revision, population and identity reconciliation
    the engineering completion gate uses, exposed for paths that terminate
    without a PR. ``assignment-criteria-incomplete`` alone means the evidence
    is bound and complete in population but some criteria are not satisfied;
    every other reason code means the evidence is not bound to the current
    issue scope. Performs no reads and grants no authority.
    """
    _validate_identity(repository, issue_number)
    parsed, original, reasons = _read_canonical_criteria(
        canonical_issue_body, current_issue_body_digest
    )
    if parsed:
        reasons.extend(_criteria_population_reasons(original, True))
    snapshot_reasons, unresolved = reconcile_criterion_snapshot(
        satisfaction,
        repository=repository,
        issue_number=issue_number,
        current_issue_body_digest=current_issue_body_digest,
        original=original,
    )
    reasons.extend(snapshot_reasons)
    return CanonicalCriterionEvidence(tuple(reasons), unresolved)


def _read_canonical_criteria(canonical_issue_body, current_issue_body_digest):
    """Return (parsed, criteria-or-None, parse/revision reasons) for the canonical body."""
    if type(canonical_issue_body) is not str:
        return False, None, ["canonical-assignment-unavailable"]
    try:
        body_digest = issue_body_digest(canonical_issue_body)
        original = parse_criteria_section(canonical_issue_body)
    except (TypeError, ValueError):
        return False, None, ["canonical-assignment-malformed"]
    if not _sha(current_issue_body_digest, 64) or body_digest != current_issue_body_digest:
        return True, original, ["canonical-assignment-revision-mismatch"]
    return True, original, []


def _criteria_population_reasons(original, engineering: bool) -> list[str]:
    reasons = []
    if engineering and (not original or len(original) > 128):
        reasons.append("canonical-assignment-criteria-unavailable")
    if original is not None and any(not entry.parsable for entry in original):
        reasons.append("canonical-assignment-criteria-unparsable")
    return reasons


def reconcile_criterion_snapshot(
    satisfaction, *, repository, issue_number, current_issue_body_digest, original
) -> tuple[list[str], tuple[str, ...]]:
    """Reconcile a #3680 snapshot with the *entire* canonical criterion population."""
    reasons: list[str] = []
    unresolved_criteria: tuple[str, ...] = ()
    snapshot = None
    if satisfaction is None:
        reasons.append("assignment-criterion-evidence-missing")
    else:
        try:
            snapshot = validate_satisfaction_snapshot(satisfaction)
        except (TypeError, ValueError):
            reasons.append("assignment-criterion-evidence-invalid")
    if snapshot is not None:
        if snapshot.repository != repository or snapshot.issue_number != issue_number:
            reasons.append("assignment-criterion-issue-mismatch")
        if snapshot.issue_body_digest != current_issue_body_digest:
            reasons.append("assignment-criterion-issue-revision-stale")
        # Reconcile the *entire* original criterion population. A
        # self-consistent, one-item "complete" snapshot cannot erase the
        # second, unsupplied criterion from the canonical issue.
        if original:
            submitted = {item.index: item for item in snapshot.criteria}
            pending = []
            for entry in original:
                candidate = submitted.get(entry.index)
                if candidate is None or candidate.identity != entry.identity:
                    pending.append(f"{entry.index}:{entry.identity}:missing")
                elif candidate.disposition != "satisfied":
                    pending.append(
                        f"{entry.index}:{entry.identity}:{candidate.disposition}"
                    )
            if len(snapshot.criteria) != len(original):
                reasons.append("assignment-criterion-population-mismatch")
            if any(
                not 1 <= item.index <= len(original)
                or item.identity != original[item.index - 1].identity
                for item in snapshot.criteria
            ):
                reasons.append("assignment-criterion-identity-mismatch")
            unresolved_criteria = tuple(pending)
        else:
            unresolved_criteria = tuple(
                f"{item.index}:{item.identity}:{item.disposition}"
                for item in snapshot.unsatisfied_criteria
            )
        if not snapshot.complete or unresolved_criteria:
            reasons.append("assignment-criteria-incomplete")
    return reasons, unresolved_criteria


@dataclass(frozen=True, slots=True)
class ParallelMissionCompletionAdmission:
    lane_count: int
    terminal_lane_count: int
    completion_admissible: bool
    reason_codes: tuple[str, ...]
    next_actions: tuple[str, ...]
    github_writes_authorized: bool = field(default=False, init=False)
    merge_authorized: bool = field(default=False, init=False)
    issue_closure_authorized: bool = field(default=False, init=False)


def evaluate_parallel_mission_completion_admission(
    lanes: tuple[MissionCompletionAdmission, ...],
) -> ParallelMissionCompletionAdmission:
    """Require every finite lane to reach its own terminal disposition.

    This is a completion projection, not a parallel executor. A lane is terminal
    only when canonical delivery is proven or when its own current evidence says
    no capable implementation route exists. One blocked lane never converts an
    independently actionable sibling into completion.
    """
    if type(lanes) is not tuple or not lanes:
        raise ValueError("lanes must be a non-empty tuple")
    if any(type(lane) is not MissionCompletionAdmission for lane in lanes):
        raise TypeError("every lane must be an exact MissionCompletionAdmission")

    if len({lane.repository for lane in lanes}) != 1:
        raise ValueError("all lanes must belong to the same repository")
    if len({lane.issue_number for lane in lanes}) != len(lanes):
        raise ValueError("lane issue numbers must be unique")

    reasons: list[str] = []
    next_actions: list[str] = []
    terminal_count = 0
    for lane in lanes:
        if lane.completion_admissible:
            terminal_count += 1
            continue
        if not lane.capable_route_available:
            terminal_count += 1
            reasons.append(f"lane-{lane.issue_number}-terminal-capability-blocker")
            continue
        reasons.append(f"lane-{lane.issue_number}-nonterminal")
        next_actions.append(lane.next_action)

    complete = terminal_count == len(lanes)
    if complete:
        reasons.append("all-parallel-lanes-terminal")
    else:
        reasons.append("parallel-mission-has-actionable-lanes")

    return ParallelMissionCompletionAdmission(
        lane_count=len(lanes),
        terminal_lane_count=terminal_count,
        completion_admissible=complete,
        reason_codes=tuple(reasons),
        next_actions=tuple(next_actions),
    )


def _validate_identity(repository: str, issue_number: int) -> None:
    if (
        type(repository) is not str or repository.count("/") != 1
        or not all(repository.split("/")) or any(ch.isspace() for ch in repository)
    ):
        raise ValueError("repository must be non-empty owner/name text")
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive built-in integer")

def _sha(value: object, length: int) -> bool:
    return (
        type(value) is str
        and len(value) == length
        and all(ch in "0123456789abcdef" for ch in value)
    )
