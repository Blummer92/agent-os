"""Shared fixtures for mutation-lane A+B survivor reproduction + regression tests.

Imports the same canonical fixture helpers as
tests/agent_os_issue_acceptance/test_approved_execution_projection.py to
build identical evidence objects without copying the implementations. The repository root is
resolved from MUT_AB_REPO_ROOT, else by walking up from this file until a
directory containing the production sources is found (works when these files
are copied into <worktree>/tests/agent_os_issue_acceptance/ for verification). Also copy approval_projection_fixtures.py from this
directory into the same location in any isolated mutation worktree.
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

from approval_projection_fixtures import (  # noqa: E402
    _approved,
    _build,
    _handoff,
    _issueplan,
    _proposal_inputs,
    _repository_state,
    _repository_state_with,
    _semantic_two_phase_approved,
)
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
