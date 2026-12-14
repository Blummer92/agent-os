"""Reproduction cases for family-B projection survivors
(MAB-084/085/086/087/088/089/090/091/092/093/096/097 constructor validation,
MAB-099/100/101/102/103 result invariants, MAB-104/105 build diagnostics,
MAB-119 ID format, MAB-123/124 build type gates).

Each case returns (expected, actual) under the contract. Run on the original
code: every case MATCHes. Run on the named mutant: that mutant's case
MISMATCHes. Also importable: the sibling pytest file parametrizes over CASES.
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
    _build,
    _proposal_inputs,
    build_approval_candidate,
    build_approved_execution_projection,
    evaluate_approval_applicability,
    proj_mod,
    record_approval_decision,
    replace,
    run_cases,
)


def _projection_case(**changes):
    projection = _build().projection
    assert projection is not None
    try:
        replace(projection, projection_id="", **changes)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", f"constructed projection with {changes}")


def _result_case(status, projection, reason_codes):
    try:
        proj_mod.ApprovedExecutionProjectionResult(status, projection, reason_codes)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "constructed result")


def _expired_build():
    approved, _app, proposal, issueplan, repository = _approved()
    expired = record_approval_decision(
        approved,
        state=ApprovalState.EXPIRED,
        decision_id="decision-expire",
        authorizer_id="operator-2",
        decision_at=EXPIRES_AT,
    )
    applicability = evaluate_approval_applicability(
        expired, proposal, issueplan, repository, evaluated_at=EXPIRES_AT
    )
    return build_approved_execution_projection(
        proposal,
        expired,
        applicability,
        issueplan,
        repository,
        projected_at=EXPIRES_AT,
    )


def _case_mab099():
    return _result_case("bogus", None, ("candidate.changed",))


def _case_mab100():
    return _result_case("complete", None, ())


def _case_mab101():
    return _result_case("complete", _build().projection, ("candidate.changed",))


def _case_mab102():
    return _result_case("stale", _build().projection, ("candidate.changed",))


def _case_mab103():
    return _result_case("stale", None, ())


def _case_mab104():
    result = _expired_build()
    actual = "present" if "approval-state:expired" in result.details else "absent"
    return ("present", actual)


def _case_mab105():
    result = _expired_build()
    actual = "absent" if "approval.invalidated" not in result.reason_codes else "present"
    return ("absent", actual)


def _case_mab119():
    return _projection_case(approval_id="approval:" + "a" * 64 + "\n")


def _case_mab123():
    result = _build(planning_binding="not-a-binding")
    actual = (
        "present" if "planning-binding:invalid-type" in result.details else "absent"
    )
    return ("present", actual)


def _case_mab124():
    result = _build(approval_applicability="bogus")
    actual = (
        "present"
        if "approval-applicability:invalid-type" in result.details
        else "absent"
    )
    return ("present", actual)


CASES = [
    ("MAB-084", "projection requires a decision revision (>= 2)",
     lambda: _projection_case(approval_revision_number=1)),
    ("MAB-085", "projection requires approved approval state",
     lambda: _projection_case(approval_state="pending")),
    ("MAB-086", "projection repository must use owner/name form",
     lambda: _projection_case(repository="not-a-repo")),
    ("MAB-087", "projection approval_kind must be supported",
     lambda: _projection_case(approval_kind="bogus")),
    ("MAB-088", "projection repository_evidence_type must be supported",
     lambda: _projection_case(repository_evidence_type="bogus")),
    ("MAB-089", "projection proposal_id must be well formed",
     lambda: _projection_case(proposal_id="bogus")),
    ("MAB-090", "projection approval_id must be well formed",
     lambda: _projection_case(approval_id="bogus")),
    ("MAB-091", "projection approval_revision must be well formed",
     lambda: _projection_case(approval_revision="bogus")),
    ("MAB-092", "projection issueplan evidence ID must be well formed",
     lambda: _projection_case(issueplan_current_state_evidence_id="bogus")),
    ("MAB-093", "projection approval_supersedes_id must be well formed",
     lambda: _projection_case(approval_supersedes_id="bogus")),
    ("MAB-096", "projection approval_decision_at must be a timestamp",
     lambda: _projection_case(approval_decision_at="not-a-timestamp")),
    ("MAB-097", "projection approval_authorizer_id must be non-empty",
     lambda: _projection_case(approval_authorizer_id="")),
    ("MAB-099", "projection result status must be supported", _case_mab099),
    ("MAB-100", "complete result requires one projection", _case_mab100),
    ("MAB-101", "complete result cannot carry reason codes", _case_mab101),
    ("MAB-102", "non-complete result cannot carry a projection", _case_mab102),
    ("MAB-103", "non-complete result requires reason codes", _case_mab103),
    ("MAB-104", "expired build carries approval-state detail", _case_mab104),
    ("MAB-105", "expired build reports approval.expired, not invalidated", _case_mab105),
    ("MAB-119", "ID format check is a full match (no trailing newline)", _case_mab119),
    ("MAB-123", "wrong-type planning_binding is rejected up front", _case_mab123),
    ("MAB-124", "wrong-type applicability is rejected up front", _case_mab124),
]

if __name__ == "__main__":
    sys.exit(1 if run_cases(CASES) else 0)
