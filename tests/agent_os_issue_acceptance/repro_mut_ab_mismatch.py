"""Reproduction cases for family-A _current_binding survivors
(MAB-028..MAB-050 per-field identity predicates, MAB-051/052/053/054 guards,
MAB-057 cohort classification).

Each case returns (expected, actual) under the contract. Run on the original
code: every case MATCHes. Run on the named mutant: that mutant's case
MISMATCHes. Also importable: the sibling pytest file parametrizes over CASES.

Note on MAB-048/MAB-049: repository head_sha and requested_sha cannot be
separated -- the repository validator requires requested_sha == head_sha, so
both predicates always fire together. The case therefore pins the EXACT
details tuple; neutering either predicate drops one element.
"""
from __future__ import annotations

import sys

from mut_ab_fixtures import (
    CONTRACT_DIGEST,
    CREATED_AT,
    EXPIRES_AT,
    ApprovalKind,
    HandoffCohort,
    RepositoryIdentity,
    _approved,
    _current_binding,
    _handoff,
    _issueplan,
    _planning_binding_forged,
    _proposal_inputs,
    _semantic_two_phase_approved,
    build_approval_candidate,
    forge,
    replace,
    run_cases,
)
from workflow_scheduler.planning.draft_ingestion import (  # noqa: E402
    DraftTaskProposal,
    _proposal_id_from_fields,
)


def _binding_case(detail, fn):
    try:
        binding, status, _reasons, details = fn()
    except Exception as exc:  # noqa: BLE001
        return (f"rejected:{detail}", f"raised {type(exc).__name__}: {exc}")
    if binding is None and detail in details:
        return (f"rejected:{detail}", f"rejected:{detail}")
    if binding is None:
        return (f"rejected:{detail}", f"rejected:other status={status} details={details}")
    return (f"rejected:{detail}", f"admitted:{status}")


def _proposal_forged(proposal, **changes):
    """Forge proposal fields and recompute proposal_id, so _verified_proposal
    accepts the well-formed but cross-inconsistent proposal. This isolates a
    single mismatch predicate: the proposal's stored evidence IDs still match
    the supplied issueplan/repository, so no other predicate fires."""
    vals = {
        "proposal_version": proposal.proposal_version,
        "handoff_digest": proposal.handoff_digest,
        "graph_digest": proposal.graph_digest,
        "planning_result_digest": proposal.planning_result_digest,
        "repository": proposal.repository,
        "base_branch": proposal.base_branch,
        "evaluated_repository_sha": proposal.evaluated_repository_sha,
        "evaluator_commit_sha": proposal.evaluator_commit_sha,
        "supplied_node_ids": proposal.supplied_node_ids,
        "cohort_summaries": proposal.cohort_summaries,
        "issueplan_current_state_evidence_id": proposal.issueplan_current_state_evidence_id,
        "repository_state_evidence_id": proposal.repository_state_evidence_id,
        "created_at": proposal.created_at,
    }
    vals.update(changes)
    proposal_id = _proposal_id_from_fields(
        proposal_version=vals["proposal_version"],
        handoff_digest=vals["handoff_digest"],
        graph_digest=vals["graph_digest"],
        planning_result_digest=vals["planning_result_digest"],
        repository=vals["repository"],
        base_branch=vals["base_branch"],
        evaluated_repository_sha=vals["evaluated_repository_sha"],
        evaluator_commit_sha=vals["evaluator_commit_sha"],
        supplied_node_ids=vals["supplied_node_ids"],
        cohort_summaries=vals["cohort_summaries"],
        issueplan_current_state_evidence_id=vals["issueplan_current_state_evidence_id"],
        repository_state_evidence_id=vals["repository_state_evidence_id"],
    )
    return DraftTaskProposal(proposal_id=proposal_id, **vals)


def _proposal_case(detail, *, proposal_changes=None, repository_forges=None):
    approved, _app, proposal, issueplan, repository = _approved()
    forged_proposal = _proposal_forged(proposal, **(proposal_changes or {}))
    forged_repo = forge(repository, **(repository_forges or {}))
    return _binding_case(
        detail, lambda: _current_binding(forged_proposal, issueplan, forged_repo)
    )


def _no_planning_case(detail, *, issueplan_overrides=None, repository_forges=None):
    # Issueplan differences must come from a SECOND, legitimately constructed
    # issueplan: forging evidence_id/content trips the fingerprint check
    # inside compare_issueplan_current_state before the mismatch predicates.
    # Repository differences use object.__new__ forgery (the repository
    # validator does not recompute evidence_id).
    approved, _app, proposal, _issueplan_a, repository = _approved()
    handoff = _handoff()
    issueplan_b = _issueplan(handoff, **(issueplan_overrides or {}))
    forged_repo = forge(repository, **(repository_forges or {}))
    return _binding_case(
        detail, lambda: _current_binding(proposal, issueplan_b, forged_repo)
    )


def _planning_case(detail, **changes):
    _approved_rec, proposal, issueplan, repository, binding = (
        _semantic_two_phase_approved()
    )
    forged = _planning_binding_forged(binding, **changes)
    return _binding_case(
        detail,
        lambda: _current_binding(proposal, issueplan, repository, planning_binding=forged),
    )


def _case_mab048_049():
    _approved_rec, _app, proposal, _ip, repository = _approved()
    forged = forge(
        repository,
        head_sha="c" * 40,
        requested_sha="c" * 40,
        observed_sha="c" * 40,
        tested_sha="c" * 40,
        pushed_sha="c" * 40,
        proposed_pr_sha="c" * 40,
        external_build_sha="c" * 40,
    )
    expected = "details=('repository-head:mismatch', 'repository-requested:mismatch')"
    try:
        binding, status, _reasons, details = _current_binding(proposal, _ip, forged)
    except Exception as exc:  # noqa: BLE001
        return (expected, f"raised {type(exc).__name__}: {exc}")
    if binding is None:
        return (expected, f"details={tuple(details)}")
    return (expected, f"admitted:{status}")


def _case_mab051():
    _approved_rec, proposal, issueplan, repository, binding = (
        _semantic_two_phase_approved()
    )
    forged = forge(binding, binding_id="planning-binding:" + "0" * 64)
    return _binding_case(
        "planning-binding:identity-mismatch",
        lambda: _current_binding(proposal, issueplan, repository, planning_binding=forged),
    )


def _case_mab052():
    _approved_rec, _app, proposal, _ip, repository = _approved()
    issueplan_none = _issueplan(_handoff(), implementation_contract_fingerprint=None)
    try:
        binding, status, _reasons, details = _current_binding(
            proposal, issueplan_none, repository
        )
    except Exception as exc:  # noqa: BLE001
        return (
            "needs-decision:('implementation-contract:missing',)",
            f"raised {type(exc).__name__}: {exc}",
        )
    if binding is None:
        return (
            "needs-decision:('implementation-contract:missing',)",
            f"{status}:{tuple(details)}",
        )
    return ("needs-decision:('implementation-contract:missing',)", f"admitted:{status}")


def _case_mab053():
    _approved_rec, _app, proposal, issueplan, repository = _approved()
    forged = forge(repository, evidence_type=None)
    try:
        binding, status, _reasons, details = _current_binding(
            proposal, issueplan, forged
        )
    except Exception as exc:  # noqa: BLE001
        return (
            "needs-decision:('repository-tested-evidence:missing',)",
            f"raised {type(exc).__name__}: {exc}",
        )
    if binding is None:
        return (
            "needs-decision:('repository-tested-evidence:missing',)",
            f"{status}:{tuple(details)}",
        )
    return ("needs-decision:('repository-tested-evidence:missing',)", f"admitted:{status}")


def _case_mab054():
    _approved_rec, _app, proposal, issueplan, repository = _approved()
    forged = forge(repository, repository_identity=None)
    try:
        binding, status, _reasons, details = _current_binding(
            proposal, issueplan, forged
        )
    except Exception as exc:  # noqa: BLE001
        return (
            "invalid:('repository-identity:missing',)",
            f"raised {type(exc).__name__}: {exc}",
        )
    if binding is None:
        return ("invalid:('repository-identity:missing',)", f"{status}:{tuple(details)}")
    return ("invalid:('repository-identity:missing',)", f"admitted:{status}")


def _case_mab057():
    proposal, issueplan, repository = _proposal_inputs()
    cohorts = (
        HandoffCohort(
            ("issue-407",),
            "sequential",
            ("covered-no-deterministic-conflict",),
        ),
    )
    proposal_id = _proposal_id_from_fields(
        proposal_version=proposal.proposal_version,
        handoff_digest=proposal.handoff_digest,
        graph_digest=proposal.graph_digest,
        planning_result_digest=proposal.planning_result_digest,
        repository=proposal.repository,
        base_branch=proposal.base_branch,
        evaluated_repository_sha=proposal.evaluated_repository_sha,
        evaluator_commit_sha=proposal.evaluator_commit_sha,
        supplied_node_ids=proposal.supplied_node_ids,
        cohort_summaries=cohorts,
        issueplan_current_state_evidence_id=proposal.issueplan_current_state_evidence_id,
        repository_state_evidence_id=proposal.repository_state_evidence_id,
    )
    bad_proposal = DraftTaskProposal(
        proposal_version=proposal.proposal_version,
        proposal_id=proposal_id,
        handoff_digest=proposal.handoff_digest,
        graph_digest=proposal.graph_digest,
        planning_result_digest=proposal.planning_result_digest,
        repository=proposal.repository,
        base_branch=proposal.base_branch,
        evaluated_repository_sha=proposal.evaluated_repository_sha,
        evaluator_commit_sha=proposal.evaluator_commit_sha,
        supplied_node_ids=proposal.supplied_node_ids,
        cohort_summaries=cohorts,
        issueplan_current_state_evidence_id=proposal.issueplan_current_state_evidence_id,
        repository_state_evidence_id=proposal.repository_state_evidence_id,
        created_at=proposal.created_at,
    )
    try:
        build_approval_candidate(
            bad_proposal,
            issueplan,
            repository,
            approval_kind=ApprovalKind.IMPLEMENTATION,
            authorizer_id="operator-1",
            decision_id="request-407",
            decision_at=CREATED_AT,
            expires_at=EXPIRES_AT,
        )
    except ValueError:
        return ("raises ValueError", "raises ValueError")
    return ("raises ValueError", "built candidate from non-parallel-candidate cohort")


CASES = [
    ("MAB-028", "proposal/issueplan evidence-ID mismatch is rejected",
     lambda: _no_planning_case("issueplan-evidence-id:mismatch",
                               issueplan_overrides={"revision": "rev-2"})),
    ("MAB-029", "proposal/repository evidence-ID mismatch is rejected",
     lambda: _proposal_case("repository-evidence-id:mismatch",
                            proposal_changes={"repository_state_evidence_id": "0" * 64})),
    ("MAB-030", "proposal/issueplan repository mismatch is rejected",
     lambda: _proposal_case("repository:mismatch",
                            proposal_changes={"repository": "other/repo"},
                            repository_forges={"repository_identity": RepositoryIdentity(
                                host="github.com", owner="other", repository="repo",
                                repository_id=123, default_branch="main")})),
    ("MAB-031", "issueplan/proposal base-branch mismatch is rejected",
     lambda: _proposal_case("base-branch:mismatch",
                            proposal_changes={"base_branch": "dev"},
                            repository_forges={"base_ref": "dev"})),
    ("MAB-032", "issueplan/proposal evaluated-SHA mismatch is rejected",
     lambda: _proposal_case("source-head:mismatch",
                            proposal_changes={"evaluated_repository_sha": "c" * 40},
                            repository_forges={
                                "head_sha": "c" * 40,
                                "requested_sha": "c" * 40,
                                "observed_sha": "c" * 40,
                                "tested_sha": "c" * 40,
                                "pushed_sha": "c" * 40,
                                "proposed_pr_sha": "c" * 40,
                                "external_build_sha": "c" * 40,
                            })),
    ("MAB-033", "issueplan/proposal handoff mismatch is rejected",
     lambda: _proposal_case("handoff:mismatch",
                            proposal_changes={"handoff_digest": "5" * 64})),
    ("MAB-034", "issueplan/proposal graph mismatch is rejected",
     lambda: _proposal_case("graph:mismatch",
                            proposal_changes={"graph_digest": "6" * 64})),
    ("MAB-035", "issueplan/proposal planning-result mismatch is rejected",
     lambda: _proposal_case("planning-result:mismatch",
                            proposal_changes={"planning_result_digest": "7" * 64})),
    ("MAB-036", "issueplan/proposal supplied-node mismatch is rejected",
     lambda: _proposal_case("supplied-node-ids:mismatch",
                            proposal_changes={
                                "supplied_node_ids": ("issue-999",),
                                "cohort_summaries": (
                                    HandoffCohort(
                                        ("issue-999",),
                                        "parallel-candidate",
                                        ("covered-no-deterministic-conflict",),
                                    ),
                                ),
                            })),    ("MAB-037", "planning-binding/issueplan evidence-ID mismatch is rejected",
     lambda: _planning_case("planning-binding-issueplan:mismatch",
                            issueplan_current_state_evidence_id="issueplan-current-state:" + "0" * 64)),
    ("MAB-038", "planning-binding contract fingerprint mismatch is rejected",
     lambda: _planning_case("planning-binding-contract:mismatch",
                            implementation_contract_fingerprint="4" * 64)),
    ("MAB-039", "planning-binding repository mismatch is rejected",
     lambda: _planning_case("planning-binding-repository:mismatch",
                            repository="other/repo")),
    ("MAB-040", "planning-binding base-branch mismatch is rejected",
     lambda: _planning_case("planning-binding-base-branch:mismatch",
                            base_branch="dev")),
    ("MAB-041", "planning-binding evaluated-SHA mismatch is rejected",
     lambda: _planning_case("planning-binding-source-head:mismatch",
                            evaluated_repository_sha="c" * 40)),
    ("MAB-042", "planning-binding handoff mismatch is rejected",
     lambda: _planning_case("handoff:mismatch", handoff_digest="5" * 64)),
    ("MAB-043", "planning-binding graph mismatch is rejected",
     lambda: _planning_case("graph:mismatch", graph_digest="6" * 64)),
    ("MAB-044", "planning-binding planning-result mismatch is rejected",
     lambda: _planning_case("planning-result:mismatch",
                            planning_result_digest="7" * 64)),
    ("MAB-045", "planning-binding supplied-node mismatch is rejected",
     lambda: _planning_case("supplied-node-ids:mismatch",
                            supplied_node_ids=("issue-999",))),
    ("MAB-046", "proposal repository vs canonical identity mismatch is rejected",
     lambda: _no_planning_case(
         "repository-identity:mismatch",
         repository_forges={"repository_identity": RepositoryIdentity(
             host="github.com", owner="other", repository="agent-os",
             repository_id=123, default_branch="main")})),
    ("MAB-047", "repository base_ref vs proposal base_branch mismatch is rejected",
     lambda: _no_planning_case("repository-base:mismatch",
                               repository_forges={"base_ref": "dev"})),
    ("MAB-048", "repository head/requested SHA mismatches carry both details",
     _case_mab048_049),
    ("MAB-049", "repository head/requested SHA mismatches carry both details",
     _case_mab048_049),
    ("MAB-050", "repository/issueplan contract fingerprint mismatch is rejected",
     lambda: _no_planning_case("implementation-contract:mismatch",
                               repository_forges={"contract_fingerprint": "4" * 64})),
    ("MAB-051", "planning-binding identity is verified", _case_mab051),
    ("MAB-052", "missing implementation-contract fingerprint needs decision", _case_mab052),
    ("MAB-053", "missing tested_sha/evidence_type needs decision", _case_mab053),
    ("MAB-054", "missing repository identity is invalid", _case_mab054),
    ("MAB-057", "only parallel-candidate cohorts may be approved", _case_mab057),
]

if __name__ == "__main__":
    sys.exit(1 if run_cases(CASES) else 0)
