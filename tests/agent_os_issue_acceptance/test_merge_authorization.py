from __future__ import annotations

import ast
import hashlib
import inspect
import json
import sys
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCHEDULER_SRC = ROOT / "08_Tooling/workflow-scheduler/src"
for path in (ROOT, SCHEDULER_SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from scripts.agent_os_execution_capabilities import (  # noqa: E402
    CAPABILITY_EVIDENCE_SCHEMA_NAME,
    CAPABILITY_EVIDENCE_SCHEMA_VERSION,
    RepositoryEvidenceType,
    RepositoryIdentity,
    RepositoryStateEvidence,
    WorktreeState,
)
from scripts.agent_os_issue_acceptance import (  # noqa: E402
    MERGE_AUTHORIZATION_SCHEMA_VERSION,
    MERGE_EXECUTION_OBSERVATION_SCHEMA_VERSION,
    ApprovalKind,
    ApprovalState,
    HandoffCohort,
    MergeAuthorizationApplicabilityResult,
    MergeAuthorizationBinding,
    MergeAuthorizationState,
    MergeCheckEvidence,
    MergeReviewEvidence,
    PullRequestMergeEvidence,
    SchedulerPlanningHandoff,
    build_approval_candidate,
    build_approved_execution_projection,
    build_issueplan_current_state_evidence,
    compute_handoff_digest,
    evaluate_approval_applicability,
    evaluate_merge_authorization_applicability,
    record_approval_decision,
    record_merge_authorization_decision,
    record_merge_execution_observation,
)
from scripts.agent_os_issue_acceptance.issueplan_scanner import (  # noqa: E402
    AdoptionClass,
    MetadataCandidate,
    ScanResult,
    SourceEnvelope,
)
from workflow_scheduler.planning import build_draft_task_proposals  # noqa: E402
from scripts.agent_os_issue_acceptance import merge_authorization as _mauth_module  # noqa: E402
from scripts.agent_os_issue_acceptance.merge_authorization import (  # noqa: E402
    MERGE_AUTHORIZATION_CURRENT_SCHEMA_VERSION,
    MergeAuthorizationBindingV2,
    build_merge_authorization_candidate_from_pr,
)
from scripts.agent_os_issue_acceptance import merge_authorization  # noqa: E402
from scripts.agent_os_issue_acceptance.lifecycle_mutation_guard import (  # noqa: E402
    IssueClosureAdmission,
    LifecycleMutationAuthorization,
    LifecycleStateSnapshot,
    evaluate_lifecycle_mutation,
)

HEAD = "a" * 40
BASE = "b" * 40
MERGE = "c" * 40
EVALUATOR = "d" * 40
GRAPH = "1" * 64
PLANNING = "2" * 64
CONTRACT = "3" * 64
CREATED = "2026-07-26T14:00:00Z"
APPROVED = "2026-07-26T14:10:00Z"
PROJECTED = "2026-07-26T14:20:00Z"
CANDIDATE = "2026-07-26T14:25:00Z"
AUTHORIZED = "2026-07-26T14:30:00Z"
MERGE_EXPIRES = "2026-07-26T15:00:00Z"
APPROVAL_EXPIRES = "2026-07-26T16:00:00Z"


# --- Planning fixtures: shared planning-approval tests only. ---
# These build approval/applicability/projection artifacts for
# approval_source tests. They are NOT merge authority under 1.2.

def _handoff(**changes):
    data = {
        "contract_version": "0.2.0",
        "planning_result_version": "0.1.0",
        "evaluator_commit_sha": EVALUATOR,
        "repository": "blummer92/agent-os",
        "base_branch": "main",
        "evaluated_repository_sha": HEAD,
        "supplied_node_ids": ["issue-629"],
        "graph_digest": GRAPH,
        "planning_result_digest": PLANNING,
        "cohort_summaries": [{
            "node_ids": ["issue-629"],
            "classification": "parallel-candidate",
            "reason_codes": ["covered-no-deterministic-conflict"],
        }],
        "planning_scope": "supplied-graph-only",
        "execution_authorized": False,
        "created_at": "2026-07-26T13:00:00Z",
        "handoff_digest": "0" * 64,
    }
    data.update(changes)
    data["handoff_digest"] = compute_handoff_digest(data)
    return SchedulerPlanningHandoff(
        contract_version=data["contract_version"],
        planning_result_version=data["planning_result_version"],
        evaluator_commit_sha=data["evaluator_commit_sha"],
        repository=data["repository"],
        base_branch=data["base_branch"],
        evaluated_repository_sha=data["evaluated_repository_sha"],
        supplied_node_ids=tuple(data["supplied_node_ids"]),
        graph_digest=data["graph_digest"],
        planning_result_digest=data["planning_result_digest"],
        cohort_summaries=tuple(HandoffCohort(**item) for item in data["cohort_summaries"]),
        created_at=data["created_at"],
        handoff_digest=data["handoff_digest"],
    )

def _issueplan(handoff, **changes):
    scan = ScanResult(
        source_locator="github:Blummer92/agent-os#629",
        source_revision="rev-1",
        findings=(),
        adoption_class=AdoptionClass.STRICT_NATIVE,
        candidates=(MetadataCandidate(1, "raw", {
            "profile_version": "issueplan-core/v1",
            "entity_id": "issue-629",
            "revision": "rev-1",
            "owner_agent": "Integration Manager",
            "required_files": ["scripts/agent_os_issue_acceptance/merge_authorization.py"],
        }),),
        strict_valid=True,
        execution_authorized=False,
        evidence=("bounded=true",),
    )
    envelope = SourceEnvelope(
        source_locator="github:Blummer92/agent-os#629",
        source_revision="rev-1",
        content="issue body",
        retrieval_complete=True,
        pagination_complete=True,
        accessible=True,
        source_family="github-issue",
    )
    values = {
        "repository": handoff.repository,
        "base_branch": handoff.base_branch,
        "evaluated_repository_sha": handoff.evaluated_repository_sha,
        "implementation_contract_fingerprint": CONTRACT,
        "allowed_files": ("scripts/agent_os_issue_acceptance/merge_authorization.py",),
        "forbidden_paths": (".github/workflows/**",),
        "required_tests": ("python -m pytest tests/agent_os_issue_acceptance/test_merge_authorization.py -q",),
        "graph_reference": handoff.graph_digest,
        "planning_result_reference": handoff.planning_result_digest,
        "handoff_reference": handoff.handoff_digest,
        "supplied_node_ids": handoff.supplied_node_ids,
    }
    values.update(changes)
    return build_issueplan_current_state_evidence(
        envelope,
        scan,
        observed_at="2026-07-26T13:30:00Z",
        freshness_boundary="main@5011d996",
        **values,
    )

def _repo(*, head=HEAD, tested=HEAD, contract=CONTRACT):
    return RepositoryStateEvidence(
        schema_name=CAPABILITY_EVIDENCE_SCHEMA_NAME,
        evidence_schema_version=CAPABILITY_EVIDENCE_SCHEMA_VERSION,
        producer_adapter="fixture-adapter",
        producer_adapter_version="1.0",
        correlation_id="issue-629",
        repository_identity=RepositoryIdentity(
            host="github.com", owner="blummer92", repository="agent-os",
            repository_id=123, default_branch="main",
        ),
        base_ref="main", base_sha=BASE,
        head_ref="agent/629-content-bound-merge-authorization", head_sha=head,
        requested_ref="agent/629-content-bound-merge-authorization", requested_sha=head,
        observed_sha=tested, tested_sha=tested, pushed_sha=head,
        proposed_pr_sha=head, synthetic_merge_sha=None, external_build_sha=tested,
        evidence_type=RepositoryEvidenceType.BRANCH_HEAD,
        contract_fingerprint=contract,
        worktree_state=WorktreeState.CLEAN,
        worktree_reason_codes=(),
        observed_at="2026-07-26T13:45:00Z",
        freshness_boundary="workflow-run-629",
    )

def _bundle(*, approval_expires=APPROVAL_EXPIRES):
    handoff = _handoff()
    issueplan = _issueplan(handoff)
    repository = _repo()
    proposals = build_draft_task_proposals(handoff, issueplan, repository, created_at=CREATED)
    assert proposals.status == "eligible"
    proposal = proposals.proposals[0]
    candidate = build_approval_candidate(
        proposal, issueplan, repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-requester", decision_id="approval-request",
        decision_at=CREATED, expires_at=approval_expires,
    )
    approval = record_approval_decision(
        candidate, state=ApprovalState.APPROVED,
        decision_id="approval-decision", authorizer_id="repository-owner",
        decision_at=APPROVED,
    )
    applicability = evaluate_approval_applicability(
        approval, proposal, issueplan, repository, evaluated_at=PROJECTED,
    )
    projection_result = build_approved_execution_projection(
        proposal, approval, applicability, issueplan, repository, projected_at=PROJECTED,
    )
    assert applicability.status == "applicable"
    assert projection_result.status == "complete" and projection_result.projection
    return approval, applicability, projection_result.projection, proposal, issueplan, repository

def _check(**changes):
    values = dict(context="Agent OS Validation Gate", app_identity="github-actions",
                  tested_sha=HEAD, evidence_id="", state="success")
    values.update(changes)
    return MergeCheckEvidence(**values)


def _aggregate_check(**changes):
    values = dict(context="agent-os/authoritative-aggregate",
                  app_identity=_mauth_module.AUTHORITATIVE_AGGREGATE_APP_IDENTITY, tested_sha=HEAD,
                  evidence_id="", state="success")
    values.update(changes)
    return MergeCheckEvidence(**values)


def _review(**changes):
    values = dict(blocking_review_present=False, unresolved_conversation_count=0,
                  exact_head_reviewed=True)
    values.update(changes)
    return MergeReviewEvidence(**values)


def _pr(bundle=None, **changes):
    # Standalone native 1.2 PR evidence; `bundle` is accepted only so
    # pre-1.2 call sites keep working while they are migrated away.
    values = dict(
        repository="blummer92/agent-os", pull_request_number=630,
        head_sha=HEAD, base_branch="main",
        base_sha_or_evidence_id=BASE, draft=False, ready_for_review=True,
        proposed_merge_method="squash", changed_scope_fingerprint=CONTRACT,
        allowed_files=("scripts/agent_os_issue_acceptance/merge_authorization.py",),
        forbidden_paths=(".github/workflows/**",),
        required_tests=("python -m pytest tests/agent_os_issue_acceptance/test_merge_authorization.py -q",),
        required_checks=(_check(), _aggregate_check()),
        review_evidence=_review(), evidence_id="",
        pr_title="", pr_body="",
        pr_metadata_sha256="",
        closure_admissions=(),
        commit_messages=(), linked_closing_issues=(),
    )
    values.update(changes)
    return PullRequestMergeEvidence(**values)


def _candidate(bundle=None, pr=None, **changes):
    values = dict(
        authorizer_id="repository-owner", decision_id="merge-request",
        decision_at=CANDIDATE, expires_at=MERGE_EXPIRES,
    )
    values.update(changes)
    return build_merge_authorization_candidate_from_pr(
        pr or _pr(bundle), **values,
    )


def _authorized(bundle=None, **changes):
    record = record_merge_authorization_decision(
        _candidate(bundle, **changes), state="authorized",
        decision_id="merge-authorized", authorizer_id="repository-owner",
        decision_at=AUTHORIZED,
    )
    return record, bundle


def _evaluate(record, bundle=None, pr=None, at="2026-07-26T14:40:00Z", events=()):
    return evaluate_merge_authorization_applicability(
        record, pr or _pr(bundle),
        evaluated_at=at, invalidation_events=events,
    )


def _historical_authorized():
    """Build a schema 1.1 record directly (no 1.1 builder remains).

    Historical records are decodable and serializable, but the evaluator
    must never treat them as current authority.
    """
    from scripts.agent_os_issue_acceptance.merge_authorization import (
        pr_metadata_fingerprint as _fingerprint,
    )
    binding = MergeAuthorizationBinding(
        repository="blummer92/agent-os", pull_request_number=630,
        exact_head_sha=HEAD, target_base_branch="main",
        base_sha_or_evidence_id=BASE, permitted_merge_method="squash",
        approval_id="approval:" + "a" * 64,
        approval_revision="approval-revision:" + "b" * 64,
        approval_applicability_identity="approval-applicability:" + "c" * 64,
        approval_expires_at=APPROVAL_EXPIRES,
        approved_execution_projection_id="approved-execution-projection:" + "d" * 64,
        changed_scope_fingerprint=CONTRACT,
        allowed_files=("scripts/agent_os_issue_acceptance/merge_authorization.py",),
        forbidden_paths=(".github/workflows/**",),
        required_tests=("python -m pytest tests/agent_os_issue_acceptance/test_merge_authorization.py -q",),
        required_check_evidence=(_check(), _aggregate_check()),
        review_evidence=_review(),
        pr_metadata_sha256=_fingerprint("", ""),
        closure_admission_ids=(),
        draft_ready_state="ready",
    )
    from scripts.agent_os_issue_acceptance.merge_authorization import (
        MergeAuthorizationRecord as _Record,
        pr_metadata_fingerprint,
    )
    pending = _Record(
        schema_version=MERGE_AUTHORIZATION_SCHEMA_VERSION,
        authorization_id="", authorization_revision="",
        revision_number=1, previous_revision=None,
        state=MergeAuthorizationState.PENDING, binding=binding,
        authorizer_id="repository-owner", decision_id="merge-request",
        decision_at=CANDIDATE, expires_at=MERGE_EXPIRES,
        supersedes_authorization_id=None, revoked_authorization_id=None,
        consumed_observation_id=None, emergency_override_reason=None,
        emergency_override_audit_location=None, reason_codes=(),
    )
    authorized = record_merge_authorization_decision(
        pending, state="authorized", decision_id="merge-authorized",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
    )
    return authorized


def test_public_schema_state_and_canonical_end_to_end_path():
    # Schema 1.1 is historical-only; 1.2 is the current authority (#3734).
    assert MERGE_AUTHORIZATION_SCHEMA_VERSION == "1.1"
    assert MERGE_AUTHORIZATION_CURRENT_SCHEMA_VERSION == "1.2"
    assert MERGE_EXECUTION_OBSERVATION_SCHEMA_VERSION == "1.0"
    assert tuple(item.value for item in MergeAuthorizationState) == (
        "pending", "authorized", "rejected", "expired", "invalidated",
        "consumed", "superseded",
    )
    authorized, bundle = _authorized()
    result = _evaluate(authorized, bundle)
    assert result.status == "applicable" and result.merge_authorized
    assert authorized.schema_version == "1.2"
    assert type(authorized.binding) is MergeAuthorizationBindingV2
    assert not hasattr(authorized.binding, "approval_id")


def test_determinism_immutability_and_content_bound_evidence():
    bundle = None
    assert _candidate(bundle) == _candidate(bundle)
    authorized, _ = _authorized()
    assert authorized.authorization_id == _candidate(bundle).authorization_id
    with pytest.raises(FrozenInstanceError):
        authorized.state = MergeAuthorizationState.REJECTED
    check = _check()
    with pytest.raises(ValueError, match="does not match"):
        replace(check, evidence_id="merge-check:" + "0" * 64)
    extra = _check(context="Navigation Registry Offline Tests")
    assert _pr(bundle, required_checks=(check, extra)) == _pr(bundle, required_checks=(extra, check))




def test_observation_returns_linked_consumed_successor_and_prevents_replay():
    authorized, bundle = _authorized()
    applicable = _evaluate(authorized, bundle)
    kwargs = dict(
        observed_merge_commit_sha=MERGE, observed_actor_id="repository-owner",
        observed_at="2026-07-26T14:45:00Z", audit_location="github:pull/630",
        observed_merge_method="squash",
    )
    first = record_merge_execution_observation(authorized, applicable, _pr(bundle), **kwargs)
    second = record_merge_execution_observation(authorized, applicable, _pr(bundle), **kwargs)
    assert first == second
    observation, consumed = first
    assert consumed.state is MergeAuthorizationState.CONSUMED
    assert consumed.consumed_observation_id == observation.observation_id
    assert _evaluate(consumed, bundle).status == "consumed"
    with pytest.raises(ValueError, match="authorized current revision"):
        record_merge_execution_observation(consumed, applicable, _pr(bundle), **kwargs)
    with pytest.raises(ValueError, match="invalid merge authorization transition"):
        record_merge_authorization_decision(
            authorized, state="consumed", decision_id="manual",
            authorizer_id="repository-owner", decision_at=kwargs["observed_at"],
        )


def test_observation_rejects_expired_authorization_and_mismatched_method():
    # Native 1.2 has no approval expiry; the binding expiry is the
    # merge authorization's own expires_at (#3734).
    bundle = None
    candidate = _candidate(bundle, expires_at="2026-07-26T14:50:00Z")
    authorized = record_merge_authorization_decision(
        candidate, state="authorized", decision_id="authorized",
        authorizer_id="repository-owner", decision_at="2026-07-26T14:49:00Z",
    )
    applicable = _evaluate(authorized, bundle, at="2026-07-26T14:49:30Z")
    with pytest.raises(ValueError, match="expired"):
        record_merge_execution_observation(
            authorized, applicable, _pr(bundle), observed_merge_commit_sha=MERGE,
            observed_actor_id="repository-owner", observed_at="2026-07-26T14:50:00Z",
            audit_location="github:pull/630", observed_merge_method="squash",
        )
    authorized, bundle = _authorized()
    with pytest.raises(ValueError, match="does not match"):
        record_merge_execution_observation(
            authorized, _evaluate(authorized, bundle), _pr(bundle),
            observed_merge_commit_sha=MERGE, observed_actor_id="repository-owner",
            observed_at="2026-07-26T14:45:00Z", audit_location="github:pull/630",
            observed_merge_method="merge",
        )


@pytest.mark.parametrize(("state", "status", "reason"), [
    ("pending", "needs-decision", "checks.pending"),
    ("failure", "blocked", "checks.failed"),
    ("cancelled", "blocked", "checks.cancelled"),
    ("skipped", "blocked", "checks.skipped"),
    ("not-triggered", "needs-decision", "checks.not-triggered"),
    ("unknown", "needs-decision", "checks.unknown"),
])
def test_non_success_check_states_remain_distinct(state, status, reason):
    authorized, bundle = _authorized()
    # Keep the authoritative aggregate in the evaluation evidence so the
    # result classifies the non-success check itself, not a missing
    # required check (native 1.2 binding comparison, #3734).
    result = _evaluate(authorized, bundle, _pr(bundle, required_checks=(_check(state=state), _aggregate_check())))
    assert result.status == status and reason in result.reason_codes


@pytest.mark.parametrize(("change", "reason"), [
    ({"repository": "other/repo"}, "pull-request.identity-changed"),
    ({"pull_request_number": 631}, "pull-request.identity-changed"),
    ({"base_branch": "release"}, "pull-request.base-changed"),
    ({"base_sha_or_evidence_id": "f" * 40}, "pull-request.base-changed"),
    ({"proposed_merge_method": "merge"}, "merge.method-changed"),
    ({"changed_scope_fingerprint": "e" * 64}, "contract.scope-changed"),
    ({"allowed_files": ("other.py",)}, "contract.allowlist-changed"),
    ({"review_evidence": _review(blocking_review_present=True)}, "review.blocked"),
    ({"draft": True, "ready_for_review": False}, "pull-request.draft"),
])
def test_material_pr_drift_fails_closed(change, reason):
    authorized, bundle = _authorized()
    result = _evaluate(authorized, bundle, _pr(bundle, **change))
    assert not result.merge_authorized and reason in result.reason_codes


def test_head_approval_state_is_recorded_not_gated():
    # #3463 reviewer correction: APPROVED-at-head state neither gates
    # admission nor stales a binding, in either drift direction. The
    # live gates that remain are blocking reviews and unresolved
    # threads (pinned below).
    authorized, bundle = _authorized()
    result = _evaluate(
        authorized, bundle,
        _pr(bundle, review_evidence=_review(exact_head_reviewed=False)),
    )
    assert result.status == "applicable" and result.merge_authorized
    assert "review.changed" not in result.changed_bindings
    assert "review.head-stale" not in result.reason_codes
    authorized_no_approval, _ = _authorized(
        pr=_pr(bundle, review_evidence=_review(exact_head_reviewed=False)),
    )
    result = _evaluate(authorized_no_approval, bundle)
    assert result.status == "applicable" and result.merge_authorized
    assert "review.changed" not in result.changed_bindings
    blocked, _ = _authorized()
    result = _evaluate(
        blocked, bundle,
        _pr(bundle, review_evidence=_review(unresolved_conversation_count=1)),
    )
    assert not result.merge_authorized and "review.unresolved" in result.reason_codes


def test_missing_check_and_duplicate_reason_inputs_are_stable():
    bundle = None
    candidate = _candidate(bundle, pr=_pr(bundle, required_checks=(
        _check(), _check(context="Navigation Registry Offline Tests"),
        _aggregate_check(),
    )))
    authorized = record_merge_authorization_decision(
        candidate, state="authorized", decision_id="authorized",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
    )
    result = _evaluate(authorized, bundle, events=("checks.changed", "checks.changed"))
    assert result.status == "needs-decision" and "checks.missing" in result.reason_codes
    assert result.reason_codes == tuple(sorted(set(result.reason_codes)))


@pytest.mark.parametrize(("field", "value"), [
    ("repository", " / "), ("base_branch", "   "),
    ("base_sha_or_evidence_id", "not-an-identity"),
])
def test_pr_identity_validation_is_canonical(field, value):
    with pytest.raises(ValueError):
        _pr(**{field: value})


@pytest.mark.parametrize(("field", "value"), [
    ("authorizer_id", "   "), ("decision_id", "   "),
])
def test_candidate_identity_validation_rejects_whitespace(field, value):
    with pytest.raises(ValueError):
        _candidate(**{field: value})


def test_applicable_result_requires_exact_identifiers_and_no_drift():
    with pytest.raises(ValueError, match="exact identifiers"):
        MergeAuthorizationApplicabilityResult(
            status="applicable", authorization_id=None, authorization_revision=None,
            current_pull_request_evidence_id=None, changed_bindings=(), reason_codes=(),
            merge_authorized=True,
        )


def test_module_has_no_external_io_or_authority_imports():
    source = inspect.getsource(merge_authorization)
    tree = ast.parse(source)
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported.update(
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    )
    assert imported.isdisjoint({
        "asyncio", "httpx", "os", "pathlib", "requests", "socket",
        "sqlite3", "subprocess", "urllib",
    })
    assert all(token not in source.lower() for token in (
        "datetime.now", "datetime.utcnow", "merge_pull_request",
        "scheduler_execution_concurrency",
    ))


# --- NO-GO repair: state/reason invariants and bounded diagnostics -----------

BLOCKING_REASONS = [
    ("checks.failed",), ("checks.pending",), ("checks.missing",),
    ("approval.not-applicable",), ("evidence.malformed",),
    ("authorization.rejected",), ("checks.failed", "review.blocked"),
    ("review.unresolved",), ("projection.incomplete",),
]


@pytest.mark.parametrize("reasons", BLOCKING_REASONS)
def test_authorized_revision_rejects_every_non_empty_reason_code_set(reasons):
    with pytest.raises(ValueError, match="cannot carry"):
        record_merge_authorization_decision(
            _candidate(), state="authorized", decision_id="contradiction",
            authorizer_id="repository-owner", decision_at=AUTHORIZED,
            reason_codes=reasons,
        )


def test_valid_authorized_revision_is_exactly_empty_reasons_and_merge_authorized():
    authorized, _ = _authorized()
    assert authorized.state is MergeAuthorizationState.AUTHORIZED
    assert authorized.reason_codes == ()
    assert authorized.merge_authorized is True


def test_pending_candidate_rejects_reason_codes():
    candidate = _candidate()
    assert candidate.state is MergeAuthorizationState.PENDING
    assert candidate.reason_codes == () and candidate.merge_authorized is False
    with pytest.raises(ValueError, match="cannot carry reason codes"):
        replace(candidate, authorization_revision="", reason_codes=("checks.failed",))


def test_rejected_revision_requires_at_least_one_reason():
    with pytest.raises(ValueError, match="requires at least one reason"):
        record_merge_authorization_decision(
            _candidate(), state="rejected", decision_id="no-reason",
            authorizer_id="repository-owner", decision_at=AUTHORIZED,
        )
    rejected = record_merge_authorization_decision(
        _candidate(), state="rejected", decision_id="explained",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
        reason_codes=("checks.failed",),
    )
    assert rejected.reason_codes == ("checks.failed",)
    assert rejected.merge_authorized is False


@pytest.mark.parametrize(("state", "at", "required"), [
    ("expired", "2026-07-26T15:05:00Z", "authorization.expired"),
    ("invalidated", AUTHORIZED, "authorization.invalidated"),
    ("superseded", AUTHORIZED, "authorization.superseded"),
])
def test_lifecycle_states_carry_only_their_required_reason(state, at, required):
    record = record_merge_authorization_decision(
        _candidate(), state=state, decision_id=f"to-{state}",
        authorizer_id="repository-owner", decision_at=at,
    )
    assert record.state.value == state
    assert required in record.reason_codes
    assert record.merge_authorized is False



@pytest.mark.parametrize("terminal_state", ["rejected", "invalidated", "superseded"])
def test_nov4_auth_66_terminal_predecessor_produces_content_bound_successor(terminal_state):
    """The real supersedes path must verify and preserve terminal prior identity.

    Mutmut survivor __mutmut_66 replaced _verified(prior) with None; that
    mutant fails these positive tests while current validated code succeeds.
    This pure constructor is not itself permission to merge.
    """
    prior = record_merge_authorization_decision(
        _candidate(), state=terminal_state,
        decision_id="terminal-prior", authorizer_id="repository-owner",
        decision_at=AUTHORIZED,
        reason_codes=("checks.failed",) if terminal_state == "rejected" else (),
    )
    successor = _candidate(
        decision_at="2026-07-26T14:35:00Z", supersedes=prior,
    )
    assert successor.state is MergeAuthorizationState.PENDING
    assert successor.merge_authorized is False
    assert successor.supersedes_authorization_id == prior.authorization_id
    assert successor.revision_number == 1
    assert successor.previous_revision is None

    successor_authorized = record_merge_authorization_decision(
        successor, state="authorized", decision_id="successor-authorized",
        authorizer_id="repository-owner", decision_at="2026-07-26T14:40:00Z",
    )
    assert successor_authorized.supersedes_authorization_id == prior.authorization_id
    assert successor_authorized.authorization_id == successor.authorization_id
    assert successor_authorized.authorization_revision != successor.authorization_revision


@pytest.mark.parametrize("prior_state", ["pending", "authorized"])
def test_nov4_auth_66_rejects_nonterminal_predecessor(prior_state):
    prior = _candidate() if prior_state == "pending" else _authorized()[0]
    with pytest.raises(ValueError, match="replacement requires terminal prior authorization"):
        _candidate(decision_at="2026-07-26T14:35:00Z", supersedes=prior)


def test_nov4_auth_66_rejects_unverified_predecessor_revision():
    prior = record_merge_authorization_decision(
        _candidate(), state="invalidated", decision_id="revoke",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
    )
    # Model corrupted provider evidence without adding a production entrypoint.
    object.__setattr__(
        prior, "authorization_revision",
        "merge-authorization-revision:" + "0" * 64,
    )
    with pytest.raises(ValueError, match="authorization_revision does not match"):
        _candidate(decision_at="2026-07-26T14:35:00Z", supersedes=prior)


def test_nov4_auth_66_rejects_replacement_predating_terminal_predecessor():
    prior = record_merge_authorization_decision(
        _candidate(), state="invalidated", decision_id="revoke",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
    )
    with pytest.raises(ValueError, match="replacement cannot predate prior authorization"):
        _candidate(supersedes=prior, decision_at=CANDIDATE)


def test_nov4_auth_66_rejects_nonrecord_predecessor():
    with pytest.raises(TypeError, match="expected MergeAuthorizationRecord"):
        _candidate(decision_at="2026-07-26T14:35:00Z", supersedes={"state": "invalidated"})



def test_invalidated_preserves_revocation_and_consumed_preserves_observation():
    invalidated = record_merge_authorization_decision(
        _candidate(), state="invalidated", decision_id="revoke",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
    )
    assert invalidated.revoked_authorization_id == invalidated.authorization_id
    assert "authorization.invalidated" in invalidated.reason_codes

    bundle = None
    authorized, _ = _authorized()
    _, consumed = record_merge_execution_observation(
        authorized, _evaluate(authorized, bundle), _pr(bundle),
        observed_merge_commit_sha=MERGE, observed_actor_id="repository-owner",
        observed_at="2026-07-26T14:45:00Z", audit_location="audit://merge/630",
        observed_merge_method="squash",
    )
    assert consumed.state is MergeAuthorizationState.CONSUMED
    assert consumed.consumed_observation_id is not None
    assert "authorization.consumed" in consumed.reason_codes
    assert consumed.merge_authorized is False


@pytest.mark.parametrize("reasons", [
    ("authorization.expired", "authorization.consumed"),
    ("authorization.invalidated",),
    ("authorization.superseded",),
    ("authorization.pending",),
])
def test_contradictory_lifecycle_reasons_fail_closed(reasons):
    rejected = record_merge_authorization_decision(
        _candidate(), state="rejected", decision_id="explained",
        authorizer_id="repository-owner", decision_at=AUTHORIZED,
        reason_codes=("checks.failed",),
    )
    with pytest.raises(ValueError):
        replace(rejected, authorization_revision="", reason_codes=reasons)


def test_no_non_authorized_state_reports_merge_authorized():
    records = [_candidate()]
    for state, at in (("rejected", AUTHORIZED), ("expired", "2026-07-26T15:05:00Z"),
                      ("invalidated", AUTHORIZED), ("superseded", AUTHORIZED)):
        records.append(record_merge_authorization_decision(
            _candidate(), state=state, decision_id=f"to-{state}",
            authorizer_id="repository-owner", decision_at=at,
            reason_codes=("checks.failed",) if state == "rejected" else (),
        ))
    for record in records:
        assert record.merge_authorized is (
            record.state is MergeAuthorizationState.AUTHORIZED
        )
        assert record.merge_authorized is False


def test_applicability_cannot_ignore_contradictory_record_local_reasons():
    bundle = None
    authorized, _ = _authorized()
    assert _evaluate(authorized, bundle).merge_authorized is True
    # Controlled hostile boundary: inject reasons past the corrected
    # constructor without adding any production construction path.
    object.__setattr__(authorized, "reason_codes", ("checks.failed",))
    result = _evaluate(authorized, bundle)
    assert result.status == "invalid" and result.merge_authorized is False
    assert "evidence.malformed" in result.reason_codes
    local = merge_authorization._record_local_reasons(authorized)
    assert {"checks.failed", "evidence.malformed"} <= local


def test_public_details_are_bounded_sanitized_and_deterministic():
    class Hostile:
        def __str__(self):
            return "SENTINEL-SECRET-" + "x" * 100_000
        __repr__ = __str__

    values = ["ok", Hostile(), "SENTINEL-SECRET-" * 2_000, "ctrl\x00\x07here"]
    details = merge_authorization._details(values)
    assert details == merge_authorization._details(values)
    assert details[1] == "<Hostile>"
    assert "\x00" not in details[3] and "\x07" not in details[3]
    assert all(len(item.encode("utf-8")) <= merge_authorization._MAX_DETAIL_BYTES
               for item in details)

    many = merge_authorization._details(f"detail-{index}" for index in range(500))
    assert len(many) == merge_authorization._MAX_DETAILS
    assert many[-1] == merge_authorization._DETAILS_TRUNCATED


def test_exception_details_never_propagate_message_text():
    try:
        raise ValueError("token=ghp_SENTINELSECRETVALUE must not leak")
    except ValueError as exc:
        detail = merge_authorization._exception_detail("current-evidence", exc)
    assert detail == "current-evidence:ValueError"
    assert "SENTINELSECRET" not in detail

    bundle = None
    authorized, _ = _authorized()
    object.__setattr__(authorized, "reason_codes", ("checks.failed",))
    result = _evaluate(authorized, bundle)
    assert all("SENTINELSECRET" not in item for item in result.details)
    assert all(len(item.encode("utf-8")) <= merge_authorization._MAX_DETAIL_BYTES
               for item in result.details)
    assert len(result.details) <= merge_authorization._MAX_DETAILS


# --------------------------------------------------------------------------
# #2337 red-merge incident regressions.
#
# PR #2335 was merged while its exact-head aggregate validation was failing.
# These tests pin the three confusions that made that merge look admissible,
# against the canonical merge-admission owner rather than a second framework.
# --------------------------------------------------------------------------

#: An earlier Draft-run head. Distinct from HEAD so "green, but for another
#: commit" stays representable.
DRAFT_HEAD = "e" * 40

_PLAN_CHECK = "Agent OS Validation Gate / Run validation plan"
_AGGREGATE_CHECK = "Agent OS Validation Gate / Run aggregate validation"


def test_2337_ready_state_exact_head_aggregate_failure_blocks_merge():
    """Ready + failing exact-head aggregate must never be merge-authorized."""
    authorized, bundle = _authorized()
    ready_but_red = _pr(
        bundle,
        draft=False,
        ready_for_review=True,
        required_checks=(_check(context=_AGGREGATE_CHECK, state="failure"),),
    )

    result = _evaluate(authorized, bundle, ready_but_red)

    assert result.status == "blocked"
    assert not result.merge_authorized
    assert "checks.failed" in result.reason_codes


def test_2337_sibling_validation_plan_success_does_not_offset_aggregate_failure():
    """A green sibling check cannot rescue a failing required aggregate."""
    bundle = None
    green_plan = _check(context=_PLAN_CHECK)
    green_aggregate = _check(context=_AGGREGATE_CHECK)
    authorized = record_merge_authorization_decision(
        _candidate(bundle, pr=_pr(bundle, required_checks=(green_plan, green_aggregate, _aggregate_check()))),
        state="authorized",
        decision_id="merge-authorized",
        authorizer_id="repository-owner",
        decision_at=AUTHORIZED,
    )

    # The plan job still succeeds; only the authoritative aggregate turns red.
    result = _evaluate(
        authorized,
        bundle,
        _pr(
            bundle,
            required_checks=(
                green_plan,
                _check(context=_AGGREGATE_CHECK, state="failure"),
            ),
        ),
    )

    assert result.status == "blocked"
    assert not result.merge_authorized
    assert "checks.failed" in result.reason_codes


def test_2337_earlier_draft_run_green_does_not_satisfy_the_current_head():
    """Green evidence bound to an earlier SHA is not exact-head evidence."""
    authorized, bundle = _authorized()
    stale_green = _check(context=_AGGREGATE_CHECK, state="success", tested_sha=DRAFT_HEAD)

    result = _evaluate(authorized, bundle, _pr(bundle, required_checks=(stale_green,)))

    assert not result.merge_authorized
    assert "checks.changed" in result.reason_codes


@pytest.mark.parametrize("state", ["failure", "pending", "cancelled", "skipped",
                                   "not-triggered", "unknown"])
def test_2337_only_terminal_success_on_the_exact_head_is_merge_evidence(state):
    """Every non-success terminal conclusion blocks, on the exact head."""
    authorized, bundle = _authorized()

    result = _evaluate(
        authorized,
        bundle,
        _pr(bundle, required_checks=(_check(context=_AGGREGATE_CHECK, state=state),)),
    )

    assert not result.merge_authorized
    assert result.status in {"blocked", "needs-decision"}


# --- #3157: GitHub-effective closing references fail closed at merge admission ---

# Verbatim shape from PR #3156 (merged 2026-09-30): "Part of #2772" plus a
# negated closing keyword. GitHub closed #2772 at merge; Agent OS must block
# merge admission for any such target outside the authorized closure set.
_PR_3156_BODY = "Part of #2772. This PR deliberately does **not** close #2772."


def _closure_admission(issue_number=2772, repository="blummer92/agent-os"):
    """Build canonical close-issue admission evidence for one issue (#3157)."""
    authorization, admission = _closure_parts(issue_number, repository)
    assert admission.admitted
    return IssueClosureAdmission(authorization=authorization, admission=admission)


def _closure_parts(issue_number=2772, repository="blummer92/agent-os", mutation="close-issue", issue_state="open", decision_id="test-decision"):
    """Build the authorization/admission pair, admitted only when the state matches."""
    authorization = LifecycleMutationAuthorization(
        schema_version="1.0",
        repository=repository,
        issue_number=issue_number,
        pull_request_number=None,
        authorized_mutations=(mutation,),
        expected_source_head=None,
        expected_base_head=None,
        expected_pr_state="none",
        expected_merged=False,
        expected_issue_state=issue_state,
        expected_review_state="unknown",
        expected_unresolved_threads=0,
        expected_lifecycle_labels=(),
        observed_at_revision="rev-1",
        state="authorized",
        authorizer_id="test-authorizer",
        decision_id=decision_id,
    )
    snapshot = LifecycleStateSnapshot(
        repository=repository,
        issue_number=issue_number,
        pull_request_number=None,
        source_head=None,
        base_head=None,
        pr_state="none",
        merged=False,
        issue_state=issue_state,
        review_state="unknown",
        unresolved_threads=0,
        lifecycle_labels=(),
        observed_revision="rev-1",
    )
    admission = evaluate_lifecycle_mutation(authorization, snapshot, mutation)
    return authorization, admission


def _closing_pr(bundle=None, body=_PR_3156_BODY, title="", admissions=(), **changes):
    values = dict(pr_title=title, pr_body=body, closure_admissions=admissions)
    values.update(changes)
    return _pr(bundle, **values)


# --- #3157: canonical close-issue admission evidence --------------------------

def test_3157_unauthorized_github_effective_closing_reference_blocks_candidate():
    """The verbatim #3156/#2772 shape cannot produce a merge candidate."""
    bundle = None
    with pytest.raises(ValueError, match="pull-request.unauthorized-closing-reference"):
        _candidate(bundle, pr=_closing_pr(bundle))


def test_3157_unauthorized_closing_reference_detail_names_offending_reference():
    """The blocking reason names the exact offending closing reference."""
    bundle = None
    try:
        _candidate(bundle, pr=_closing_pr(bundle))
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError("expected ValueError")
    assert "unauthorized-closing-reference:#2772" in message
    assert "close #2772" in message
    assert "source=body" in message


def test_3157_authorized_closing_target_passes_admission():
    """A closing reference covered by canonical admission evidence still merges."""
    bundle = None
    admission_2772 = _closure_admission(2772)
    pr = _closing_pr(bundle, admissions=(admission_2772,))
    record = _candidate(bundle, pr=pr)
    assert record.binding.closure_admission_ids == (
        admission_2772.admission.result_id,
    )
    assert (
        record.binding.pr_metadata_sha256
        == pr.pr_metadata_sha256
        == merge_authorization.pr_metadata_fingerprint("", _PR_3156_BODY)
    )


def test_3157_non_closing_prose_passes_admission():
    """Part of / Refs-only prose carries no closing references and passes."""
    bundle = None
    pr = _closing_pr(bundle, body="Part of #3157. Refs #3157.")
    _candidate(bundle, pr=pr)


def test_3157_closing_reference_added_after_authorization_blocks():
    """Post-authorization prose edits adding a closing reference block merge."""
    authorized, bundle = _authorized()
    result = _evaluate(authorized, bundle, pr=_closing_pr(bundle))
    assert result.status == "blocked"
    assert not result.merge_authorized
    assert "pull-request.unauthorized-closing-reference" in result.reason_codes


def test_3590_canonical_qualified_closing_reference_blocks_candidate():
    """``Closes <canonical>#N`` is detected (not raised) and still blocks merge."""
    bundle = None
    pr = _closing_pr(bundle, body="Closes Blummer92/agent-os#2772")
    with pytest.raises(ValueError, match="pull-request.unauthorized-closing-reference"):
        _candidate(bundle, pr=pr)


def test_3590_canonical_qualified_closing_reference_matches_its_admission():
    bundle = None
    admission_2772 = _closure_admission(2772)
    pr = _closing_pr(
        bundle, body="Closes Blummer92/agent-os#2772", admissions=(admission_2772,)
    )
    record = _candidate(bundle, pr=pr)
    assert record.binding.closure_admission_ids == (admission_2772.admission.result_id,)


def test_3157_clean_body_edit_after_authorization_is_stale_not_blocked():
    """A clean body edit still invalidates the binding via the metadata fingerprint."""
    authorized, bundle = _authorized()
    edited = _closing_pr(bundle, body="Part of #3157.")
    result = _evaluate(authorized, bundle, pr=edited)
    assert result.status == "stale"
    assert not result.merge_authorized
    assert "pull-request.unauthorized-closing-reference" not in result.reason_codes
    assert "pr_metadata_sha256" in result.changed_bindings


def test_3157_closing_evidence_round_trips_through_serialization():
    """The persisted binding shape (fingerprint + admission ids) round-trips."""
    authorized, _bundle_unused = _authorized()
    payload = merge_authorization.serialize_merge_authorization_record(authorized)
    reconstructed = merge_authorization.reconstruct_merge_authorization_record(payload)
    assert (
        reconstructed.binding.pr_metadata_sha256
        == authorized.binding.pr_metadata_sha256
    )
    assert (
        reconstructed.binding.closure_admission_ids
        == authorized.binding.closure_admission_ids
        == ()
    )


def test_3157_legacy_binding_shape_is_rejected():
    """The pre-simplification binding shape is rejected, not silently migrated."""
    authorized, _bundle_unused = _authorized()
    payload = json.loads(
        merge_authorization.serialize_merge_authorization_record(authorized)
    )
    binding = payload["binding"]
    binding["pr_body_sha256"] = "0" * 64
    del binding["pr_metadata_sha256"]
    with pytest.raises(ValueError, match="binding fields are invalid"):
        merge_authorization.reconstruct_merge_authorization_record(payload)


def test_3157_closure_admissions_require_canonical_evidence():
    """Raw target strings can never stand in for canonical admission evidence."""
    bundle = None
    admission_2772 = _closure_admission(2772)
    with pytest.raises(TypeError, match="IssueClosureAdmission"):
        _pr(bundle, closure_admissions=("#2772",))
    with pytest.raises(ValueError, match="duplicate"):
        _pr(bundle, closure_admissions=(admission_2772, admission_2772))
    blocked_authorization, blocked = _closure_parts(issue_state="closed")
    assert not blocked.admitted
    with pytest.raises(ValueError, match="admitted"):
        IssueClosureAdmission(authorization=blocked_authorization, admission=blocked)
    reopen_authorization, reopen = _closure_parts(
        mutation="reopen-issue", issue_state="closed"
    )
    assert reopen.admitted
    with pytest.raises(ValueError, match="close-issue"):
        IssueClosureAdmission(authorization=reopen_authorization, admission=reopen)
    other_authorization, _ = _closure_parts(decision_id="other-decision")
    with pytest.raises(ValueError, match="not bound"):
        IssueClosureAdmission(
            authorization=other_authorization, admission=admission_2772.admission
        )


def test_3157_cross_repository_admission_does_not_authorize():
    """An admission for another repository never authorizes the canonical target."""
    bundle = None
    foreign = _closure_admission(2772, repository="other/repo")
    assert foreign.target == "other/repo#2772"
    with pytest.raises(ValueError, match="pull-request.unauthorized-closing-reference"):
        _candidate(bundle, pr=_closing_pr(bundle, admissions=(foreign,)))


def test_3157_title_closing_reference_blocks_when_unauthorized():
    bundle = None
    pr = _closing_pr(bundle, body="Part of #3157.", title="Resolves #42")
    with pytest.raises(ValueError, match="pull-request.unauthorized-closing-reference"):
        _candidate(bundle, pr=pr)


def test_3157_metadata_fingerprint_is_content_bound():
    """The single title/body fingerprint is derived, verified, and sensitive."""
    bundle = None
    pr = _pr(bundle, pr_title="title", pr_body="body")
    assert pr.pr_metadata_sha256 == merge_authorization.pr_metadata_fingerprint(
        "title", "body"
    )
    assert (
        _pr(bundle, pr_title="title", pr_body="body!").pr_metadata_sha256
        != pr.pr_metadata_sha256
    )
    assert (
        _pr(bundle, pr_title="title!", pr_body="body").pr_metadata_sha256
        != pr.pr_metadata_sha256
    )
    with pytest.raises(ValueError, match="does not match"):
        _pr(bundle, pr_title="title", pr_body="body", pr_metadata_sha256="0" * 64)
    with pytest.raises(ValueError, match="NUL-free"):
        _pr(bundle, pr_body="bad\x00body")


# --- #2991: one primary PR cannot claim two distinct implemented issues ------
#
# Regression fixture: #2854's execution discovered defect #2989; PR #2990
# linked BOTH as implemented. A primary PR implements exactly one issue —
# the parent task must be linked as dependency/consumer evidence, not a
# second closing target. Both gates fail closed even when each closing target
# carries canonical close-issue admission evidence.


def test_2991_dual_authorized_closing_targets_block_merge():
    """The #2990 shape cannot produce a merge candidate: both #2989 (the
    prerequisite fix) and #2854 (the parent task) claimed as implemented."""
    bundle = None
    pr = _closing_pr(
        bundle,
        body="Fixes #2989\n\nFixes #2854",
        admissions=(_closure_admission(2989), _closure_admission(2854)),
    )
    with pytest.raises(ValueError, match="pull-request.multiple-implemented-issues"):
        _candidate(bundle, pr=pr)


def test_2991_dual_closing_targets_detail_names_both_issues():
    """The blocking detail names the exact offending closing references."""
    bundle = None
    pr = _closing_pr(
        bundle,
        body="Fixes #2989\n\nFixes #2854",
        admissions=(_closure_admission(2989), _closure_admission(2854)),
    )
    try:
        _candidate(bundle, pr=pr)
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError("expected ValueError")
    assert "multiple-implemented-issues:#2854/#2989" in message
    assert "fix #2989" in message
    assert "fix #2854" in message


def test_2991_single_implemented_issue_plus_dependency_linkage_merges():
    """The fixed shape: #2989 implemented, #2854 linked as consumer evidence."""
    bundle = None
    admission_2989 = _closure_admission(2989)
    pr = _closing_pr(
        bundle,
        body="Fixes #2989\n\nPart of #2854. Refs #2854.",
        admissions=(admission_2989,),
    )
    record = _candidate(bundle, pr=pr)
    assert record.binding.closure_admission_ids == (admission_2989.admission.result_id,)


# --- #3246: closure authorization is a precondition, not a derived fact -------
# QA / the designated acceptance owner judges whether acceptance is satisfied;
# that judgment is supplied here only as the presence of an IssueClosureAdmission.
# These tests prove the merge gate refuses closing linkage without a matching
# admission. They do not (and cannot) prove acceptance was semantically met.

_CLOSES_3246 = "Closes #3246"


def test_3246_closing_reference_blocks_without_matching_admission_with_named_reason():
    bundle = None
    pr = _closing_pr(bundle, body=_CLOSES_3246)  # otherwise valid: checks success, review clear
    assert all(check.state == "success" for check in pr.required_checks)
    with pytest.raises(ValueError) as excinfo:
        _candidate(bundle, pr=pr)
    message = str(excinfo.value)
    assert "pull-request.unauthorized-closing-reference" in message
    assert "unauthorized-closing-reference:#3246:close #3246" in message


def test_3246_matching_admission_is_the_only_difference_that_permits_closure():
    bundle = None
    admission = _closure_admission(3246)
    assert admission.target == "#3246"
    pr_without = _closing_pr(bundle, body=_CLOSES_3246)
    pr_with = _closing_pr(bundle, body=_CLOSES_3246, admissions=(admission,))
    with pytest.raises(ValueError, match="pull-request.unauthorized-closing-reference"):
        _candidate(bundle, pr=pr_without)
    record = _candidate(bundle, pr=pr_with)
    assert record.binding.closure_admission_ids == (admission.admission.result_id,)
    authorized, _ = _authorized(bundle, pr=pr_with)
    result = _evaluate(authorized, bundle, pr=pr_with)
    assert result.merge_authorized is True
    assert result.reason_codes == ()


def test_3246_admission_for_another_issue_does_not_authorize_closure():
    bundle = None
    other_issue = _closure_admission(3126)  # same repository, different issue
    pr = _closing_pr(bundle, body=_CLOSES_3246, admissions=(other_issue,))
    with pytest.raises(ValueError) as excinfo:
        _candidate(bundle, pr=pr)
    assert "unauthorized-closing-reference:#3246" in str(excinfo.value)


def test_3246_non_closing_linkage_is_permitted_while_acceptance_is_unresolved():
    bundle = None
    pr = _closing_pr(bundle, body="Refs #3246. Part of #3246.")
    record = _candidate(bundle, pr=pr)
    assert record.binding.closure_admission_ids == ()


# Mutation after authorization (a closing reference added to an authorized PR) is
# covered by test_3157_closing_reference_added_after_authorization_blocks above.
# The authoritative-aggregate case (#3114) is covered by
# tests/test_agent_os_aggregate_gate.py; it is intentionally not duplicated here.


# Native merge-specific v1.2 contract (planning approval remains legacy-only).
def test_v12_native_authorization_roundtrip_and_direct_applicability():
    from scripts.agent_os_issue_acceptance.merge_authorization import (
        MERGE_AUTHORIZATION_CURRENT_SCHEMA_VERSION,
        MergeAuthorizationBindingV2,
        build_merge_authorization_candidate_from_pr,
        reconstruct_merge_authorization_record,
        serialize_merge_authorization_record,
    )

    pr = _pr(None, required_checks=(
        _check(),
        _aggregate_check(),
    ))
    pending = build_merge_authorization_candidate_from_pr(
        pr,
        authorizer_id="Blummer92",
        decision_id="native-owner-decision",
        decision_at=CANDIDATE,
        expires_at=MERGE_EXPIRES,
    )
    assert pending.schema_version == MERGE_AUTHORIZATION_CURRENT_SCHEMA_VERSION == "1.2"
    assert type(pending.binding) is MergeAuthorizationBindingV2
    assert not hasattr(pending.binding, "approval_id")
    assert not hasattr(pending.binding, "approved_execution_projection_id")
    authorized = record_merge_authorization_decision(
        pending, state=MergeAuthorizationState.AUTHORIZED,
        decision_id="native-authorization", authorizer_id="Blummer92",
        decision_at=AUTHORIZED,
    )
    assert reconstruct_merge_authorization_record(
        serialize_merge_authorization_record(authorized)
    ) == authorized
    result = evaluate_merge_authorization_applicability(
        authorized, pr, evaluated_at="2026-07-26T14:40:00Z",
    )
    assert result.status == "applicable"
    assert result.merge_authorized is True
    assert result.changed_bindings == ()

    expired = evaluate_merge_authorization_applicability(
        authorized, pr, evaluated_at=MERGE_EXPIRES,
    )
    assert expired.merge_authorized is False
    assert "authorization.expired" in expired.reason_codes


    with pytest.raises(ValueError, match="authoritative aggregate"):
        build_merge_authorization_candidate_from_pr(
            _pr(None, required_checks=(_check(),)),
            authorizer_id="Blummer92",
            decision_id="missing-aggregate",
            decision_at=CANDIDATE,
            expires_at=MERGE_EXPIRES,
        )
    drift = _pr(None, head_sha="f" * 40,
                required_checks=(_check(tested_sha="f" * 40),))
    stale = evaluate_merge_authorization_applicability(
        authorized, drift, evaluated_at="2026-07-26T14:40:00Z",
    )
    assert stale.merge_authorized is False
    assert "exact_head_sha" in stale.changed_bindings
    assert "pull-request.head-changed" in stale.reason_codes

    contract_drift = replace(
        pr, forbidden_paths=("different/forbidden/*",), evidence_id="",
    )
    changed_contract = evaluate_merge_authorization_applicability(
        authorized, contract_drift, evaluated_at="2026-07-26T14:40:00Z",
    )
    assert changed_contract.merge_authorized is False
    assert "forbidden_paths" in changed_contract.changed_bindings
    assert "contract.forbidden-paths-changed" in changed_contract.reason_codes

    test_drift = replace(pr, required_tests=("pytest different.py",), evidence_id="")
    changed_tests = evaluate_merge_authorization_applicability(
        authorized, test_drift, evaluated_at="2026-07-26T14:40:00Z",
    )
    assert changed_tests.merge_authorized is False
    assert "required_tests" in changed_tests.changed_bindings
    assert "contract.required-tests-changed" in changed_tests.reason_codes

    with pytest.raises(ValueError, match="schema/binding"):
        replace(authorized, schema_version="1.1",
                authorization_id="", authorization_revision="")
    with pytest.raises(ValueError, match="schema/binding"):
        replace(_historical_authorized(), schema_version="1.2",
                authorization_id="", authorization_revision="")


def test_wrong_publisher_aggregate_cannot_mint_candidate():
    # M5 regression: a successful exact-head authoritative aggregate supplied
    # by an untrusted publisher must be refused by candidate construction.
    # The pre-existing missing-aggregate case covers absence, not a wrong
    # publisher, so it cannot detect removal of the publisher-identity check.
    with pytest.raises(ValueError, match="trusted authoritative aggregate"):
        build_merge_authorization_candidate_from_pr(
            _pr(None, required_checks=(_check(), _aggregate_check(app_identity="rogue-app"))),
            authorizer_id="Blummer92",
            decision_id="wrong-publisher-aggregate",
            decision_at=CANDIDATE,
            expires_at=MERGE_EXPIRES,
        )


def test_valid_record_against_wrong_publisher_evidence_keeps_aggregate_reason():
    # A valid record evaluated against current evidence whose aggregate
    # publisher is wrong must stay non-applicable with the authoritative
    # aggregate reason preserved, not a generic changed-binding refusal alone.
    authorized, _ = _authorized()
    result = _evaluate(
        authorized,
        pr=_pr(None, required_checks=(_check(), _aggregate_check(app_identity="rogue-app"))),
    )
    assert result.merge_authorized is False
    assert "checks.authoritative-aggregate-missing" in result.reason_codes



def test_v11_historical_records_remain_readable_not_native_authority():
    from scripts.agent_os_issue_acceptance.merge_authorization import (
        reconstruct_merge_authorization_record,
        serialize_merge_authorization_record,
    )

    historical = _historical_authorized()
    assert historical.schema_version == "1.1"
    restored = reconstruct_merge_authorization_record(
        serialize_merge_authorization_record(historical)
    )
    assert restored == historical
    assert hasattr(restored.binding, "approval_id")
    # Historical readability is not authority: the canonical evaluator
    # must refuse a 1.1 record even when its binding matches live PR
    # evidence exactly (#3734).
    result = evaluate_merge_authorization_applicability(
        historical, _pr(None), evaluated_at="2026-07-26T14:40:00Z",
    )
    assert result.status == "invalid"
    assert result.merge_authorized is False
    assert "version.unsupported" in result.reason_codes


# ---------------------------------------------------------------------------
# 2026-10-29 finish campaign (Workstream D): Draft/Ready isolation.
#
# Pre-existing coverage: draft=True/ready=False is rejected by eligibility
# ("pull-request.draft") and draft=False/ready=True is the eligible shape
# (positive applicable cases). The two contradictory shapes had NO test:
# PullRequestMergeEvidence construction requires exactly one of draft /
# ready_for_review to be true, so both are rejected at construction, not
# by eligibility. This test pins that construction guard, so removing it
# is detected even though eligibility would still reject both shapes for
# a different reason. Blocking-review and unresolved-thread isolation are
# already covered (review.blocked / review.unresolved and the
# applicability blocking-review / unresolved-thread tests) and are not
# duplicated here.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"draft": True, "ready_for_review": True},
        {"draft": False, "ready_for_review": False},
    ],
)
def test_contradictory_draft_ready_states_are_rejected_at_construction(change):
    with pytest.raises(ValueError, match="exactly one Draft/Ready state must be true"):
        _pr(**change)


# --- GitHub commit-message and manually linked closing channels ---------------

def test_commit_message_closing_reference_blocks_unless_admitted():
    authorized, bundle = _authorized()
    pr = _pr(bundle, commit_messages=("Implement\n\nCloses #2772",))
    result = _evaluate(authorized, bundle, pr=pr)
    assert result.status == "blocked" and not result.merge_authorized
    assert "pull-request.unauthorized-closing-reference" in result.reason_codes


def test_manually_linked_closing_issue_blocks():
    authorized, bundle = _authorized()
    pr = _pr(bundle, linked_closing_issues=("Blummer92/agent-os#2772",))
    result = _evaluate(authorized, bundle, pr=pr)
    assert result.status == "blocked"
    assert "pull-request.unauthorized-closing-reference" in result.reason_codes


@pytest.mark.parametrize("missing", ["commit_messages", "linked_closing_issues"])
def test_uncollected_closing_channel_blocks(missing):
    authorized, bundle = _authorized()
    result = _evaluate(authorized, bundle, pr=_pr(bundle, **{missing: None}))
    assert result.status == "blocked" and not result.merge_authorized
    assert "pull-request.closing-channels-unverified" in result.reason_codes


def test_admitted_target_in_commit_and_link_channels_passes():
    admission = _closure_admission(2772)
    pr = _pr(None, closure_admissions=(admission,),
             commit_messages=("Fixes #2772",),
             linked_closing_issues=("Blummer92/agent-os#2772",))
    _candidate(None, pr=pr)


def test_commit_channel_count_is_bounded():
    with pytest.raises(ValueError, match="bounded commit count"):
        _pr(None, commit_messages=("x",) * 251)
