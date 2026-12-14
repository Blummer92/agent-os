"""Reproduction cases for family-A lifecycle/transition survivors (MAB-003/004/005/006/007/012/022).

Each case returns (expected, actual) under the contract. Run on the original
code: every case MATCHes. Run on the named mutant: that mutant's case
MISMATCHes, showing the contract violation. Also importable: the sibling
pytest file parametrizes over CASES.
"""
from __future__ import annotations

import sys

from mut_ab_fixtures import (
    APPROVED_AT,
    CREATED_AT,
    EXPIRES_AT,
    PROJECTED_AT,
    ApprovalKind,
    ApprovalState,
    _approved,
    _proposal_inputs,
    _record_direct,
    build_approval_candidate,
    evaluate_approval_applicability,
    forge,
    record_approval_decision,
    replace,
    run_cases,
)


def _case_mab003():
    try:
        _record_direct(state=ApprovalState.PENDING)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "constructed revision-2 PENDING record")


def _case_mab004():
    try:
        _record_direct(
            state=ApprovalState.EXPIRED,
            decision_at=EXPIRES_AT,
            reason_codes=(),
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "constructed EXPIRED record without approval.expired")


def _case_mab005():
    proposal, issueplan, repository = _proposal_inputs()
    candidate = build_approval_candidate(
        proposal,
        issueplan,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at=CREATED_AT,
        expires_at=EXPIRES_AT,
    )
    rejected = record_approval_decision(
        candidate,
        state=ApprovalState.REJECTED,
        decision_id="decision-reject",
        authorizer_id="operator-2",
        decision_at=APPROVED_AT,
    )
    try:
        record_approval_decision(
            rejected,
            state=ApprovalState.APPROVED,
            decision_id="decision-resurrect",
            authorizer_id="operator-2",
            decision_at="2026-07-20T12:15:00Z",
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "resurrected REJECTED approval to APPROVED")


def _case_mab006():
    approved, _app, _p, _i, _r = _approved()
    try:
        record_approval_decision(
            approved,
            state=ApprovalState.INVALIDATED,
            decision_id="decision-invalidate",
            authorizer_id="operator-2",
            decision_at="2026-07-20T12:00:00Z",
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "accepted decision revision moving backward in time")


def _case_mab012():
    approved, _app, proposal, issueplan, repository = _approved()
    try:
        build_approval_candidate(
            proposal,
            issueplan,
            repository,
            approval_kind=ApprovalKind.IMPLEMENTATION,
            authorizer_id="operator-1",
            decision_id="request-supersede",
            decision_at="2026-07-20T12:15:00Z",
            expires_at=EXPIRES_AT,
            supersedes=approved,
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "built replacement candidate superseding APPROVED prior")


def _case_mab022():
    approved, _app, proposal, issueplan, repository = _approved()
    # A record whose binding carries proposal_version 9.9, consistently
    # constructed (approval_id="" so __post_init__ derives it from the new
    # binding instead of rejecting the stale id). State APPROVED revision 2
    # so evaluate reaches the changed-binding reason mapping.
    from scripts.agent_os_issue_acceptance.approval_records import ApprovalRecord

    new_binding = replace(approved.binding, proposal_version="9.9")
    forged = ApprovalRecord(
        schema_version="1.0",
        approval_id="",
        approval_revision="",
        revision_number=2,
        previous_revision="approval-revision:" + "0" * 64,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        state=ApprovalState.APPROVED,
        binding=new_binding,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at=APPROVED_AT,
        expires_at=EXPIRES_AT,
        supersedes_approval_id=None,
        reason_codes=(),
    )
    result = evaluate_approval_applicability(
        forged, proposal, issueplan, repository, evaluated_at=PROJECTED_AT
    )
    return ("invalid", result.status)


CASES = [
    ("MAB-003", "later revisions cannot return to PENDING", _case_mab003),
    ("MAB-004", "lifecycle reason must match approval state", _case_mab004),
    ("MAB-005", "REJECTED -> APPROVED transition is forbidden", _case_mab005),
    ("MAB-006", "decision revisions cannot move backward in time", _case_mab006),
    ("MAB-012", "replacement requires a terminal prior approval", _case_mab012),
    ("MAB-022", "version.unsupported is an invalid status, not stale", _case_mab022),
]

if __name__ == "__main__":
    sys.exit(1 if run_cases(CASES) else 0)
