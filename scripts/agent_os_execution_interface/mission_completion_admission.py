from __future__ import annotations

import re
from dataclasses import dataclass, field

from scripts.agent_os_issue_acceptance.criterion_preservation import (
    CriterionSectionEntry,
    parse_criteria_section,
)
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from scripts.agent_os_issue_acceptance.satisfaction_snapshot import (
    is_lowercase_hex_digest,
    validate_satisfaction_snapshot,
)

LIVE_CONSUMER_OBSERVATION = "live-consumer-observation"
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", re.ASCII)
_READBACK_UNPROVEN = "canonical-pr-readback-not-proven"
_LIVE_REACHABILITY_UNPROVEN = "required-live-consumer-reachability-not-proven"
_UNPARSABLE_CRITERIA = "canonical-assignment-criteria-unparsable"
_LIVE_REASON_PREFIXES = ("required-live-consumer-", "residual-live-successor-")
_MAX_CRITERIA = 128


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
    needs a current observation bound to the consumer and issue, or evidence
    that a current distinct successor owns the residual live acceptance.

    Packaging, registration, fixtures, contracts, and unit tests are repository
    evidence only; they are never treated as live-consumer observation here.

    Narration is not evidence: a bare asserted boolean claims nothing. When
    ``canonical_pr_readback_verified`` is True the caller must also supply
    ``canonical_pr_readback_binding`` -- a digest string binding the claim to the
    canonical readback observation already reacquired -- and when
    ``live_consumer_reachability_proven`` is True the caller must also supply
    ``live_consumer_observation_binding``. A True claim without its binding fails
    closed as unproven. Bindings are exact subject tokens. PR readback uses
    `readback-digest:canonical-pr:<issue>` and the live observation uses
    `observation-digest:live-consumer:<identity>:issue:<issue>`. The host
    still owns the underlying observations. The live requirement source must
    be `issue-contract:#<issue>` for the same issue. The observation source
    records provenance and its subject is established by the observation binding.

    This projection performs no reads or writes and grants no merge, closure,
    workflow, production, external-system, or GitHub-write authority.
    """
    validate_completion_repository(repository)
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive built-in integer")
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
    if successor_issue_number is not None and type(successor_issue_number) is not int:
        raise TypeError("successor_issue_number must be None or a built-in integer")

    if type(assignment_goal) is not str or assignment_goal not in (
        "draft-pr-delivery", "engineering-verified"
    ):
        raise ValueError("assignment_goal must be draft-pr-delivery or engineering-verified")
    if type(independent_qa_required) is not bool:
        raise TypeError("independent_qa_required must be built-in bool")
    canonical_digest, original, reasons = _canonical_assignment(
        canonical_issue_body, current_issue_body_digest, assignment_goal, independent_qa_required
    )
    success_reasons: list[str] = []
    unresolved_criteria: tuple[str, ...] = ()
    if not branch_exists:
        reasons.append("implementation-branch-not-proven")
    if implementation_commit_count == 0:
        reasons.append("implementation-not-started")
    if not draft_pr_exists:
        reasons.append("draft-pr-not-proven")
    if (draft_pr_exists or canonical_pr_readback_verified) and not (
        canonical_pr_readback_verified
        and _bound(canonical_pr_readback_binding, "readback-digest:canonical-pr", issue_number)
    ):
        reasons.append(_READBACK_UNPROVEN)
    if subordinate_writes_only:
        reasons.append("subordinate-write-is-not-parent-completion")
    if implementation_pr_required and not draft_pr_exists:
        reasons.append("required-implementation-pr-not-proven")

    if live_consumer_required:
        requirement_bound = _bound(live_consumer_requirement_source, "issue-contract", f"#{issue_number}")
        if not requirement_bound:
            reasons.append("required-live-consumer-contract-source-not-proven")

        direct_failures = _live_observation_failures(
            issue_number,
            live_consumer_reachability_proven,
            live_consumer_identity,
            live_consumer_evidence_source,
            live_consumer_evidence_current,
            live_consumer_evidence_kind,
            live_consumer_observation_binding,
        )
        if not direct_failures:
            if requirement_bound:
                success_reasons.append("required-live-consumer-current-observation-proven")
        elif successor_issue_number is not None or successor_current or successor_owns_residual_live_acceptance:
            successor_failures = _successor_failures(
                issue_number, successor_issue_number, successor_current, successor_owns_residual_live_acceptance
            )
            reasons.extend(successor_failures)
            if not successor_failures and requirement_bound:
                success_reasons.append("residual-live-acceptance-owned-by-current-successor")
        else:
            reasons.extend(direct_failures)

    if assignment_goal == "engineering-verified":
        criterion_failures, unresolved_criteria = _criterion_evidence(
            satisfaction, repository, issue_number, canonical_digest, original
        )
        reasons.extend(criterion_failures)
        current_head = current_pr_head_sha
        if not is_lowercase_hex_digest(current_head, 40):
            reasons.append("current-pr-head-not-proven")
            current_head = None
        if not _head_matches(satisfaction_head_sha, current_head):
            reasons.append("assignment-criterion-pr-lineage-not-current")
        if validation_status != "passed":
            reasons.append("required-validation-not-passed")
        if not _head_matches(validation_head_sha, current_head):
            reasons.append("required-validation-head-not-current")
        if independent_qa_required:
            if independent_qa_status != "passed":
                reasons.append("independent-qa-not-passed")
            if not _head_matches(independent_qa_head_sha, current_head):
                reasons.append("independent-qa-head-not-current")
    elif original and _UNPARSABLE_CRITERIA in reasons:
        unresolved_criteria = tuple(
            _criterion_label(entry.index, entry.identity, "manual-review")
            for entry in original if not entry.parsable
        )

    completion_admissible = not reasons
    next_action = _next_action(
        completion_admissible, capable_route_available, draft_pr_exists, assignment_goal, reasons
    )
    reasons.extend(success_reasons)
    if completion_admissible:
        reasons.append("canonical-implementation-delivery-proven")
        if assignment_goal == "engineering-verified":
            reasons.append("engineering-assignment-verified")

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


def _canonical_assignment(
    body: str | None, supplied_digest: str | None, assignment_goal: str, qa_required: bool
) -> tuple[str | None, tuple[CriterionSectionEntry, ...] | None, list[str]]:
    if type(body) is not str:
        return None, None, ["canonical-assignment-unavailable"]
    try:
        digest = issue_body_digest(body)
        criteria = parse_criteria_section(body)
    except (TypeError, ValueError):
        return None, None, ["canonical-assignment-body-invalid"]

    reasons: list[str] = []
    if not is_lowercase_hex_digest(supplied_digest, 64):
        reasons.append("current-issue-revision-not-proven")
    elif digest != supplied_digest:
        reasons.append("canonical-assignment-revision-mismatch")

    draft_only = _declares(body, "assignment_goal", "draft-pr-delivery")
    expected_goal = "draft-pr-delivery" if draft_only else "engineering-verified"
    if assignment_goal != expected_goal:
        reasons.append("assignment-goal-not-canonical")
    qa_optional = _declares(body, "independent_qa", "not-required")
    if qa_required == qa_optional:
        reasons.append("assignment-qa-requirement-not-canonical")

    if expected_goal == "engineering-verified" and (not criteria or len(criteria) > _MAX_CRITERIA):
        reasons.append("canonical-assignment-criteria-unavailable")
    elif criteria and any(not entry.parsable for entry in criteria):
        reasons.append(_UNPARSABLE_CRITERIA)
    return digest, criteria, reasons


def _declares(body: str, field_name: str, expected: str) -> bool:
    declarations = re.findall(rf"(?im)^{field_name}:([^\n]*)$", body)
    return len(declarations) == 1 and declarations[0].strip(" \t\r").casefold() == expected


def _criterion_label(index: int, identity: str, disposition: str) -> str:
    return f"{index}:{identity}:{disposition}"


def _criterion_evidence(
    satisfaction: object,
    repository: str,
    issue_number: int,
    digest: str | None,
    criteria: tuple[CriterionSectionEntry, ...] | None,
) -> tuple[list[str], tuple[str, ...]]:
    pending = tuple(
        _criterion_label(entry.index, entry.identity, "unverified" if entry.parsable else "manual-review")
        for entry in (criteria or ())[:_MAX_CRITERIA]
    )
    if not criteria or len(criteria) > _MAX_CRITERIA:
        pending += ("canonical-criteria-unavailable",)
    if satisfaction is None:
        return ["assignment-criterion-evidence-missing"], pending
    try:
        snapshot = validate_satisfaction_snapshot(satisfaction)
    except (TypeError, ValueError):
        return ["assignment-criterion-evidence-invalid"], pending

    reasons = []
    if snapshot.repository != repository or snapshot.issue_number != issue_number:
        reasons.append("assignment-criterion-issue-mismatch")
    if digest is not None and snapshot.issue_body_digest != digest:
        reasons.append("assignment-criterion-issue-revision-stale")
    if reasons:
        return reasons, pending
    if not criteria:
        unverified = tuple(
            _criterion_label(item.index, item.identity, "unverified") for item in snapshot.criteria[:_MAX_CRITERIA]
        )
        return [], unverified + pending
    if len(criteria) > _MAX_CRITERIA:
        return [], pending

    original = {entry.index: entry for entry in criteria}
    submitted = {item.index: item for item in snapshot.criteria}
    if len(submitted) != len(original):
        reasons.append("assignment-criterion-population-mismatch")
    foreign = submitted.keys() - original.keys()
    if foreign or any(
        item.identity != original[index].identity for index, item in submitted.items()
    ):
        reasons.append("assignment-criterion-identity-mismatch")

    unresolved = []
    for entry in criteria:
        item = submitted.get(entry.index)
        if not entry.parsable:
            disposition = "manual-review"
        elif item is None or item.identity != entry.identity:
            disposition = "missing"
        else:
            disposition = item.disposition
        if disposition != "satisfied":
            unresolved.append(_criterion_label(entry.index, entry.identity, disposition))
    unresolved.extend(
        _criterion_label(index, submitted[index].identity, "not-in-canonical-assignment")
        for index in sorted(foreign)[:_MAX_CRITERIA]
    )
    if not reasons and not snapshot.complete:
        reasons.append("assignment-criteria-incomplete")
    return reasons, tuple(unresolved)


def _head_matches(evidence_head: object, current_head: str | None) -> bool:
    # Missing current head has its own reason. Avoid reporting three stale heads
    # when their currentness cannot be compared.
    return is_lowercase_hex_digest(evidence_head, 40) and (
        current_head is None or evidence_head == current_head
    )


def _bound(value: str | None, namespace: str, subject: str | int) -> bool:
    return value == f"{namespace}:{subject}"


def _live_observation_failures(
    issue_number: int,
    reachable: bool,
    identity: str | None,
    source: str | None,
    current: bool,
    kind: str | None,
    binding: str | None,
) -> list[str]:
    if not reachable:
        return [_LIVE_REACHABILITY_UNPROVEN]
    reasons = []
    if binding is None or (
        identity is not None
        and not _bound(binding, "observation-digest:live-consumer", f"{identity}:issue:{issue_number}")
    ):
        reasons.append(_LIVE_REACHABILITY_UNPROVEN)
    if identity is None:
        reasons.append("required-live-consumer-identity-not-proven")
    if source is None:
        reasons.append("required-live-consumer-evidence-source-not-proven")
    if not current:
        reasons.append("required-live-consumer-evidence-not-current")
    if kind != LIVE_CONSUMER_OBSERVATION:
        reasons.append("required-live-consumer-evidence-not-live-observation")
    return reasons


def _successor_failures(issue: int, successor: int | None, current: bool, owns: bool) -> list[str]:
    reasons = []
    if successor is None or successor < 1 or successor == issue:
        reasons.append("residual-live-successor-identity-not-proven")
    if not current:
        reasons.append("residual-live-successor-currentness-not-proven")
    if not owns:
        reasons.append("residual-live-successor-ownership-not-proven")
    return reasons


def _next_action(
    complete: bool,
    route_available: bool,
    draft_exists: bool,
    goal: str,
    reasons: list[str] | tuple[str, ...],
) -> str:
    if complete:
        if goal == "engineering-verified":
            return "report-engineering-assignment-verified"
        return "report-canonically-verified-draft-pr-delivery"
    if not route_available:
        return "report-exact-patch-capability-blocker-without-completion-claim"
    if any(code.startswith(_LIVE_REASON_PREFIXES) for code in reasons):
        return "reconcile-live-consumer-or-successor-evidence"
    if draft_exists and "subordinate-write-is-not-parent-completion" not in reasons:
        if any(code.startswith(("canonical-assignment-", "assignment-goal-", "assignment-qa-")) for code in reasons):
            return "reacquire-current-acceptance-evidence"
        if "assignment-criteria-incomplete" in reasons:
            return "reconcile-unresolved-assignment-criteria"
        if any(code.startswith(("assignment-criterion-", "current-issue-", "current-pr-head-")) for code in reasons):
            return "reacquire-current-acceptance-evidence"
        if any(code.startswith("required-validation-") for code in reasons):
            return "repair-or-rerun-required-validation"
        if any(code.startswith("independent-qa-") for code in reasons):
            return "repair-or-reconcile-independent-qa"
    return "continue-same-lineage-on-capable-implementation-route"


@dataclass(frozen=True, slots=True)
class ParallelMissionCompletionAdmission:
    lane_count: int
    terminal_lane_count: int
    completion_admissible: bool
    reason_codes: tuple[str, ...]
    next_actions: tuple[str, ...]
    lane_reason_codes: tuple[tuple[int, tuple[str, ...]], ...]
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

    if len({lane.issue_number for lane in lanes}) != len(lanes):
        raise ValueError("parallel lane issue numbers must be unique")
    if len({validate_completion_repository(lane.repository).casefold() for lane in lanes}) != 1:
        raise ValueError("parallel lanes must belong to one repository")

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
        next_actions.append(_next_action(
            False, lane.capable_route_available, lane.draft_pr_exists, lane.assignment_goal, lane.reason_codes
        ))

    complete = terminal_count == len(lanes)
    if complete:
        reasons.append("all-parallel-lanes-terminal")
    else:
        reasons.append("parallel-mission-has-actionable-lanes")

    return ParallelMissionCompletionAdmission(
        lane_reason_codes=tuple((lane.issue_number, lane.reason_codes) for lane in lanes),
        lane_count=len(lanes),
        terminal_lane_count=terminal_count,
        completion_admissible=complete,
        reason_codes=tuple(reasons),
        next_actions=tuple(next_actions),
    )


def validate_completion_repository(value: object) -> str:
    if type(value) is not str or _REPOSITORY.fullmatch(value) is None:
        raise ValueError("repository must use bounded owner/name syntax")
    return value
