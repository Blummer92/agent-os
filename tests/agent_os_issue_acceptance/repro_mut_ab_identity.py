"""Reproduction cases for family-A identity/hash survivors
(MAB-013/014/015/016/017/018/019/020/021/023/024/025/026/027/059/060/065/066/069).

Each case returns (expected, actual) under the contract. Run on the original
code: every case MATCHes. Run on the named mutant: that mutant's case
MISMATCHes. Also importable: the sibling pytest file parametrizes over CASES.
"""
from __future__ import annotations

import json
import sys

from mut_ab_fixtures import (
    APPROVED_AT,
    CONTRACT_DIGEST,
    CREATED_AT,
    EXPIRES_AT,
    PROJECTED_AT,
    ApprovalKind,
    ApprovalState,
    RepositoryIdentity,
    _approved,
    _current_binding,
    _digest,
    _handoff,
    _issueplan,
    _proposal_inputs,
    _record_direct,
    build_approval_candidate,
    compute_current_approval_binding,
    compute_semantic_approval_subject,
    evaluate_approval_applicability,
    forge,
    reconstruct_approval_record,
    replace,
    run_cases,
    serialize_approval_record,
)
from scripts.agent_os_issue_acceptance.approval_records import (  # noqa: E402
    _approval_id,
    _approval_revision,
)


def _candidate(**overrides):
    proposal, issueplan, repository = _proposal_inputs()
    values = {
        "approval_kind": ApprovalKind.IMPLEMENTATION,
        "authorizer_id": "operator-1",
        "decision_id": "request-407",
        "decision_at": CREATED_AT,
        "expires_at": EXPIRES_AT,
    }
    values.update(overrides)
    return build_approval_candidate(proposal, issueplan, repository, **values)


def _case_mab013():
    first = _candidate(expires_at=EXPIRES_AT)
    second = _candidate(expires_at="2026-07-20T14:00:00Z")
    actual = "different" if first.approval_id != second.approval_id else "equal"
    return ("different", actual)


def _case_mab014():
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
    from mut_ab_fixtures import record_approval_decision

    rejected = record_approval_decision(
        candidate,
        state=ApprovalState.REJECTED,
        decision_id="decision-reject",
        authorizer_id="operator-2",
        decision_at=APPROVED_AT,
    )
    first = _candidate()
    second = build_approval_candidate(
        proposal,
        issueplan,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at="2026-07-20T12:15:00Z",
        expires_at=EXPIRES_AT,
        supersedes=rejected,
    )
    actual = "different" if first.approval_id != second.approval_id else "equal"
    return ("different", actual)


def _case_mab015():
    proposal_a, issueplan_a, repository = _proposal_inputs()
    handoff = _handoff()
    issueplan_b = _issueplan(handoff, allowed_files=("different.py",))
    proposal_b, _ib, _rb = _proposal_inputs(issueplan=issueplan_b)
    first = build_approval_candidate(
        proposal_a,
        issueplan_a,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at=CREATED_AT,
        expires_at=EXPIRES_AT,
    )
    second = build_approval_candidate(
        proposal_b,
        issueplan_b,
        repository,
        approval_kind=ApprovalKind.IMPLEMENTATION,
        authorizer_id="operator-1",
        decision_id="request-407",
        decision_at=CREATED_AT,
        expires_at=EXPIRES_AT,
    )
    actual = "different" if first.approval_id != second.approval_id else "equal"
    return ("different", actual)


def _case_mab016():
    approved, _app, _p, _i, _r = _approved()
    first = _approval_revision(forge(approved, state=ApprovalState.INVALIDATED))
    second = _approval_revision(forge(approved, state=ApprovalState.SUPERSEDED))
    actual = "different" if first != second else "equal"
    return ("different", actual)


def _case_mab017():
    approved, _app, _p, _i, _r = _approved()
    first = _approval_revision(forge(approved, decision_at="2026-07-20T12:20:00Z"))
    second = _approval_revision(forge(approved, decision_at="2026-07-20T12:30:00Z"))
    actual = "different" if first != second else "equal"
    return ("different", actual)


def _case_mab018():
    approved, _app, _p, _i, _r = _approved()
    first = _approval_id(
        ApprovalKind.IMPLEMENTATION, approved.binding, EXPIRES_AT, None
    )
    other = replace(approved.binding, repository="Blummer92/agent-os")
    second = _approval_id(ApprovalKind.IMPLEMENTATION, other, EXPIRES_AT, None)
    actual = "equal" if first == second else "different"
    return ("equal", actual)


def _reason_case(changes, code):
    # The changed issueplan must come with a proposal built FROM it, so the
    # evidence IDs stay consistent and the change surfaces through
    # _changed_bindings/_binding_reasons rather than the evidence-ID
    # mismatch predicate.
    approved, _app, _old_proposal, _old_issueplan, repository = _approved()
    handoff = _handoff()
    changed_issueplan = _issueplan(handoff, **changes)
    changed_proposal, _ci, _cr = _proposal_inputs(
        handoff=handoff, issueplan=changed_issueplan
    )
    result = evaluate_approval_applicability(
        approved, changed_proposal, changed_issueplan, repository,
        evaluated_at=PROJECTED_AT,
    )
    actual = "present" if code in result.reason_codes else "absent"
    return ("present", actual)


def _case_mab019():
    return _reason_case({"allowed_files": ("different.py",)}, "contract.allowlist-changed")


def _case_mab020():
    return _reason_case({"required_tests": ("different test",)}, "contract.required-tests-changed")


def _case_mab021():
    approved, _app, _old_proposal, _old_issueplan, repository = _approved()
    retry_handoff = _handoff(created_at="2026-07-20T11:05:00Z")
    retry_proposal, retry_issueplan, _rr = _proposal_inputs(handoff=retry_handoff)
    result = evaluate_approval_applicability(
        approved, retry_proposal, retry_issueplan, repository, evaluated_at=PROJECTED_AT
    )
    actual = "present" if "handoff.changed" in result.reason_codes else "absent"
    return ("present", actual)


def _subject_pair(binding=None, repository=None):
    approved, _app, _p, issueplan, repo = _approved()
    kwargs = {
        "approval_kind": ApprovalKind.IMPLEMENTATION,
        "expires_at": EXPIRES_AT,
        "supersedes_approval_id": None,
    }
    first = compute_semantic_approval_subject(approved.binding, repo, **kwargs)
    second = compute_semantic_approval_subject(
        binding if binding is not None else approved.binding,
        repository if repository is not None else repo,
        **kwargs,
    )
    actual = "different" if first != second else "equal"
    return ("different", actual)


def _case_mab023():
    approved, _app, _p, _i, _r = _approved()
    other = replace(approved.binding, evaluated_repository_sha="c" * 40)
    return _subject_pair(binding=other)


def _case_mab024():
    approved, _app, _p, _i, repository = _approved()
    other = forge(repository, head_sha="c" * 40)
    return _subject_pair(repository=other)


def _case_mab025():
    approved, _app, _p, _i, repository = _approved()
    other_identity = RepositoryIdentity(
        host="github.com",
        owner="other",
        repository="agent-os",
        repository_id=123,
        default_branch="main",
    )
    other = forge(repository, repository_identity=other_identity)
    return _subject_pair(repository=other)


def _case_mab026():
    approved, _app, _p, _i, _r = _approved()
    other = replace(approved.binding, tested_repository_sha="c" * 40)
    return _subject_pair(binding=other)


def _case_mab027():
    approved, _app, _p, _i, repository = _approved()
    other = forge(repository, evidence_id="forged-evidence-id")
    try:
        compute_semantic_approval_subject(
            approved.binding,
            other,
            approval_kind=ApprovalKind.IMPLEMENTATION,
            expires_at=EXPIRES_AT,
            supersedes_approval_id=None,
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "computed a subject for mismatched evidence")


def _case_mab059():
    approved, _app, _p, _i, _r = _approved()
    payload = json.loads(serialize_approval_record(approved))
    payload["execution_authorized"] = True
    try:
        reconstruct_approval_record(payload)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "reconstructed record with execution_authorized=True")


def _case_mab060():
    approved, _app, _p, _i, _r = _approved()
    try:
        replace(approved.binding, source_snapshot_fingerprint="z" * 64)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "constructed binding with malformed fingerprint")


def _case_mab065():
    first = _digest({"b": 1, "a": 2})
    second = _digest({"a": 2, "b": 1})
    actual = "equal" if first == second else "different"
    return ("equal", actual)


def _case_mab066():
    try:
        _record_direct(authorizer_id="   ")
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "constructed record with whitespace-only authorizer_id")


def _case_mab069():
    _approved_rec, _app, proposal, _ip, repository = _approved()
    bad_issueplan = _issueplan(_handoff(), retrieval_complete=False)
    try:
        compute_current_approval_binding(proposal, bad_issueplan, repository)
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "returned a binding (or None) for invalid inputs")


CASES = [
    ("MAB-013", "approval_id binds expires_at", _case_mab013),
    ("MAB-014", "approval_id binds supersedes_approval_id", _case_mab014),
    ("MAB-015", "approval_id binds the binding payload", _case_mab015),
    ("MAB-016", "approval_revision binds state", _case_mab016),
    ("MAB-017", "approval_revision binds decision_at", _case_mab017),
    ("MAB-018", "approval_id repository binding is case-insensitive", _case_mab018),
    ("MAB-019", "allowed_files change maps to contract.allowlist-changed", _case_mab019),
    ("MAB-020", "required_tests change maps to contract.required-tests-changed", _case_mab020),
    ("MAB-021", "handoff_digest change maps to handoff.changed", _case_mab021),
    ("MAB-023", "semantic subject binds evaluated_repository_sha", _case_mab023),
    ("MAB-024", "semantic subject binds head_sha", _case_mab024),
    ("MAB-025", "semantic subject binds repository_identity", _case_mab025),
    ("MAB-026", "semantic subject binds tested_repository_sha", _case_mab026),
    ("MAB-027", "semantic subject verifies repository evidence identity", _case_mab027),
    ("MAB-059", "reconstruct_approval_record enforces fixed-false flags", _case_mab059),
    ("MAB-060", "source_snapshot_fingerprint must be a SHA-256 digest", _case_mab060),
    ("MAB-065", "digest is insertion-order independent", _case_mab065),
    ("MAB-066", "whitespace-only text is rejected", _case_mab066),
    ("MAB-069", "compute_current_approval_binding raises for invalid inputs", _case_mab069),
]

if __name__ == "__main__":
    sys.exit(1 if run_cases(CASES) else 0)
