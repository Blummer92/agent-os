"""Shared fixtures for mutation-lane A+B survivor reproduction + regression tests.

Mirrors the fixture helpers of the repo suite file
tests/agent_os_issue_acceptance/test_approved_execution_projection.py so the
reproductions build exactly the same evidence objects. The repository root is
resolved from MUT_AB_REPO_ROOT, else by walking up from this file until a
directory containing the production sources is found (works when these files
are copied into <worktree>/tests/agent_os_issue_acceptance/ for verification).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dataclasses import replace  # noqa: E402  (re-exported for case modules)


def _repo_root() -> Path:
    env = os.environ.get("MUT_AB_REPO_ROOT")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        if (parent / "scripts/agent_os_issue_acceptance/approved_execution_projection.py").exists():
            return parent
    raise RuntimeError("cannot locate repository root for mut-ab fixtures")


REPOSITORY_ROOT = _repo_root()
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
from scripts.agent_os_issue_acceptance import (  # noqa: E402
    APPROVAL_RECORD_SEMANTIC_SCHEMA_VERSION,
    ApprovalKind,
    ApprovalState,
    HandoffCohort,
    SchedulerPlanningHandoff,
    build_approval_candidate,
    build_approved_execution_projection,
    build_issueplan_current_state_evidence,
    build_planning_binding_evidence,
    compute_handoff_digest,
    compute_planning_binding_fingerprint,
    compute_semantic_approval_subject,
    evaluate_approval_applicability,
    record_approval_decision,
    reconstruct_approval_record,
    serialize_approval_record,
)
from scripts.agent_os_issue_acceptance import approved_execution_projection as proj_mod  # noqa: E402
from scripts.agent_os_issue_acceptance import approval_records as rec_mod  # noqa: E402
from scripts.agent_os_issue_acceptance.approval_records import (  # noqa: E402
    ApprovalRecord,
    _approval_id,
    _approval_revision,
    _current_binding,
    _digest,
    compute_current_approval_binding,
)
from scripts.agent_os_issue_acceptance.issueplan_scanner import (  # noqa: E402
    AdoptionClass,
    MetadataCandidate,
    ScanFinding,
    ScanResult,
    SourceEnvelope,
)
from workflow_scheduler.planning import build_draft_task_proposals  # noqa: E402
from workflow_scheduler.planning.draft_ingestion import _proposal_id_from_fields  # noqa: E402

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


def forge(obj, **changes):
    """Copy a frozen dataclass instance bypassing __post_init__ validation."""
    clone = object.__new__(type(obj))
    for name in obj.__dataclass_fields__:
        object.__setattr__(clone, name, getattr(obj, name))
    for name, value in changes.items():
        object.__setattr__(clone, name, value)
    return clone


def _handoff(**changes):
    payload = {
        "contract_version": "0.2.0",
        "planning_result_version": "0.1.0",
        "evaluator_commit_sha": EVALUATOR_SHA,
        "repository": "blummer92/agent-os",
        "base_branch": "main",
        "evaluated_repository_sha": HEAD_SHA,
        "supplied_node_ids": ["issue-407"],
        "graph_digest": GRAPH_DIGEST,
        "planning_result_digest": PLANNING_DIGEST,
        "cohort_summaries": [
            {
                "node_ids": ["issue-407"],
                "classification": "parallel-candidate",
                "reason_codes": ["covered-no-deterministic-conflict"],
            }
        ],
        "planning_scope": "supplied-graph-only",
        "execution_authorized": False,
        "created_at": "2026-07-20T11:00:00Z",
        "handoff_digest": "0" * 64,
    }
    payload.update(changes)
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


def _issueplan(
    handoff,
    *,
    revision="rev-1",
    findings=(),
    adoption=AdoptionClass.STRICT_NATIVE,
    retrieval_complete=True,
    pagination_complete=True,
    accessible=True,
    source_family="github-issue",
    **changes,
):
    candidate = MetadataCandidate(
        1,
        "raw",
        {
            "profile_version": "issueplan-core/v1",
            "entity_id": "issue-407",
            "revision": revision,
            "owner_agent": "Integration Manager",
            "required_files": [
                "scripts/agent_os_issue_acceptance/approved_execution_projection.py"
            ],
        },
    )
    scan = ScanResult(
        source_locator="github:Blummer92/agent-os#407",
        source_revision=revision,
        findings=findings,
        adoption_class=adoption,
        candidates=(candidate,),
        strict_valid=True,
        execution_authorized=False,
        evidence=("bounded=true",),
    )
    envelope = SourceEnvelope(
        source_locator="github:Blummer92/agent-os#407",
        source_revision=revision,
        content="issue body",
        retrieval_complete=retrieval_complete,
        pagination_complete=pagination_complete,
        accessible=accessible,
        source_family=source_family,
    )
    values = {
        "repository": handoff.repository,
        "base_branch": handoff.base_branch,
        "evaluated_repository_sha": handoff.evaluated_repository_sha,
        "implementation_contract_fingerprint": CONTRACT_DIGEST,
        "allowed_files": (
            "scripts/agent_os_issue_acceptance/approved_execution_projection.py",
        ),
        "forbidden_paths": (".github/workflows/**",),
        "required_tests": (
            "python -m pytest tests/agent_os_issue_acceptance/"
            "test_approved_execution_projection.py -q",
        ),
        "graph_reference": handoff.graph_digest,
        "planning_result_reference": handoff.planning_result_digest,
        "handoff_reference": handoff.handoff_digest,
        "supplied_node_ids": handoff.supplied_node_ids,
    }
    values.update(changes)
    return build_issueplan_current_state_evidence(
        envelope,
        scan,
        observed_at="2026-07-20T11:30:00Z",
        freshness_boundary="main@ab85a143",
        **values,
    )


def _repository_state(
    *,
    head_sha=HEAD_SHA,
    requested_sha=HEAD_SHA,
    tested_sha=HEAD_SHA,
    contract_fingerprint=CONTRACT_DIGEST,
    synthetic=False,
    worktree=WorktreeState.CLEAN,
):
    return RepositoryStateEvidence(
        schema_name=CAPABILITY_EVIDENCE_SCHEMA_NAME,
        evidence_schema_version=CAPABILITY_EVIDENCE_SCHEMA_VERSION,
        producer_adapter="fixture-adapter",
        producer_adapter_version="1.0",
        correlation_id="issue-407",
        repository_identity=RepositoryIdentity(
            host="github.com",
            owner="blummer92",
            repository="agent-os",
            repository_id=123,
            default_branch="main",
        ),
        base_ref="main",
        base_sha=BASE_SHA,
        head_ref="agent/idb2d-approved-execution-projection",
        head_sha=head_sha,
        requested_ref="agent/idb2d-approved-execution-projection",
        requested_sha=requested_sha,
        observed_sha=tested_sha,
        tested_sha=tested_sha,
        pushed_sha=head_sha,
        proposed_pr_sha=head_sha,
        synthetic_merge_sha=tested_sha if synthetic else None,
        external_build_sha=tested_sha,
        evidence_type=(
            RepositoryEvidenceType.SYNTHETIC_PR_MERGE
            if synthetic
            else RepositoryEvidenceType.BRANCH_HEAD
        ),
        contract_fingerprint=contract_fingerprint,
        worktree_state=worktree,
        worktree_reason_codes=(
            ("worktree.dirty",) if worktree is WorktreeState.DIRTY else ()
        ),
        observed_at="2026-07-20T11:45:00Z",
        freshness_boundary="workflow-run-407",
    )


def _repository_state_with(base, **changes):
    changes.setdefault("evidence_id", "")
    return replace(base, **changes)


def _proposal_inputs(*, handoff=None, issueplan=None, repository=None):
    handoff = handoff or _handoff()
    issueplan = issueplan or _issueplan(handoff)
    repository = repository or _repository_state(
        head_sha=handoff.evaluated_repository_sha,
        requested_sha=handoff.evaluated_repository_sha,
    )
    result = build_draft_task_proposals(
        handoff,
        issueplan,
        repository,
        created_at=CREATED_AT,
    )
    assert result.status == "eligible"
    return result.proposals[0], issueplan, repository


def _approved(*, expires_at=EXPIRES_AT, **inputs):
    proposal, issueplan, repository = _proposal_inputs(**inputs)
    candidate = build_approval_candidate(
        proposal,
        issueplan,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at=CREATED_AT,
        expires_at=expires_at,
    )
    approved = record_approval_decision(
        candidate,
        state=ApprovalState.APPROVED,
        decision_id="decision-approve-407",
        authorizer_id="operator-2",
        decision_at=APPROVED_AT,
    )
    applicability = evaluate_approval_applicability(
        approved,
        proposal,
        issueplan,
        repository,
        evaluated_at=PROJECTED_AT,
    )
    assert applicability.status == "applicable"
    return approved, applicability, proposal, issueplan, repository


def _build(**changes):
    approved, applicability, proposal, issueplan, repository = _approved()
    values = {
        "proposal": proposal,
        "approval_record": approved,
        "approval_applicability": applicability,
        "issueplan_current_state_evidence": issueplan,
        "repository_state_evidence": repository,
        "projected_at": PROJECTED_AT,
    }
    values.update(changes)
    return build_approved_execution_projection(**values)


def _semantic_two_phase_approved():
    handoff = _handoff()
    issueplan = _issueplan(
        handoff,
        graph_reference=None,
        planning_result_reference=None,
        handoff_reference=None,
        supplied_node_ids=(),
    )
    repository = _repository_state(
        head_sha=handoff.evaluated_repository_sha,
        requested_sha=handoff.evaluated_repository_sha,
    )
    binding = build_planning_binding_evidence(
        issueplan, handoff, created_at=CREATED_AT
    )
    result = build_draft_task_proposals(
        handoff,
        issueplan,
        repository,
        created_at=CREATED_AT,
        planning_binding=binding,
    )
    assert result.status == "eligible"
    proposal = result.proposals[0]
    candidate = build_approval_candidate(
        proposal,
        issueplan,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-1115-projection",
        decision_at=CREATED_AT,
        expires_at=EXPIRES_AT,
        planning_binding=binding,
        schema_version=APPROVAL_RECORD_SEMANTIC_SCHEMA_VERSION,
    )
    approved = record_approval_decision(
        candidate,
        state=ApprovalState.APPROVED,
        decision_id="decision-1115-projection",
        authorizer_id="operator-2",
        decision_at=APPROVED_AT,
    )
    return approved, proposal, issueplan, repository, binding


def _planning_binding_forged(binding, **changes):
    """Forge one planning-binding field and recompute its binding_id."""
    forged = forge(binding, **changes)
    fingerprint = compute_planning_binding_fingerprint(forged)
    return forge(forged, binding_id="planning-binding:" + fingerprint)


def _record_direct(**overrides):
    """Construct an ApprovalRecord directly with blank derived IDs.

    approval_id/approval_revision are passed empty so __post_init__ derives
    them from content instead of rejecting a stale id -- required when the
    case changes a field that feeds the revision hash (state, decision_at,
    authorizer_id), so the case exercises the intended check rather than the
    revision-mismatch check.
    """
    approved, _app, _p, _i, _r = _approved()
    values = {
        "schema_version": "1.0",
        "approval_id": "",
        "approval_revision": "",
        "revision_number": 2,
        "previous_revision": "approval-revision:" + "0" * 64,
        "approval_kind": ApprovalKind.IMPLEMENTATION,
        "state": ApprovalState.APPROVED,
        "binding": approved.binding,
        "authorizer_id": "operator-2",
        "decision_id": "decision-approve-407",
        "decision_at": APPROVED_AT,
        "expires_at": EXPIRES_AT,
        "supersedes_approval_id": None,
        "reason_codes": (),
    }
    values.update(overrides)
    return ApprovalRecord(**values)


def run_cases(cases):
    """Run [(mutant_id, title, fn)] cases; fn() -> (expected, actual).

    Prints EXPECTED vs ACTUAL per case. Returns the number of mismatches.
    A mismatch means the exercised behavior differs from the contract the
    case pins down (on original code: 0 mismatches; on a mutant: the cases
    covering that mutant mismatch).
    """
    mismatches = 0
    for mid, title, fn in cases:
        try:
            expected, actual = fn()
        except Exception as exc:  # noqa: BLE001
            expected, actual = "<case raised>", f"{type(exc).__name__}: {exc}"
        ok = expected == actual
        mismatches += 0 if ok else 1
        print(f"[{mid}] {'MATCH' if ok else 'MISMATCH'} {title}")
        print(f"    expected: {expected}")
        print(f"    actual:   {actual}")
    print(f"{len(cases) - mismatches}/{len(cases)} cases match contract")
    return mismatches
