"""Behavioural regression cover for the shared binding validation (P3b).

Proves that BOTH direct constructors — ``ApprovalBinding`` and
``ApprovedExecutionProjection`` — actually use the shared cohort validator
through ``approval_records._normalize_binding_arrays``: same normalisation,
same error types/messages, same failure precedence, and (via the monkeypatch
probes) routing through the records-owned ``_cohorts`` object rather than a
local copy.

This supersedes the removed identity assertion in
``test_validator_single_ownership.py`` (``_cohorts is approval_records._cohorts``),
which pinned an import mechanism rather than behaviour and is gone together
with the projection's now-unused ``_cohorts`` import.
"""

from __future__ import annotations

import pytest

from scripts.agent_os_execution_capabilities import (
    CAPABILITY_EVIDENCE_SCHEMA_NAME,
    CAPABILITY_EVIDENCE_SCHEMA_VERSION,
    RepositoryEvidenceType,
    RepositoryIdentity,
    RepositoryStateEvidence,
    WorktreeState,
)
from scripts.agent_os_issue_acceptance import (
    approval_records,
    approved_execution_projection,
)
from scripts.agent_os_issue_acceptance.approval_records import ApprovalBinding
from scripts.agent_os_issue_acceptance.approved_execution_projection import (
    APPROVED_EXECUTION_PROJECTION_SCHEMA_VERSION,
    ApprovedExecutionProjection,
)
from scripts.agent_os_issue_acceptance.scheduler_handoff import HandoffCohort


HEAD_SHA = "a" * 40
BASE_SHA = "b" * 40
MERGE_SHA = "c" * 40
CONTRACT_DIGEST = "1" * 64


def _state() -> RepositoryStateEvidence:
    return RepositoryStateEvidence(
        schema_name=CAPABILITY_EVIDENCE_SCHEMA_NAME,
        evidence_schema_version=CAPABILITY_EVIDENCE_SCHEMA_VERSION,
        producer_adapter="fixture-adapter",
        producer_adapter_version="1.0",
        correlation_id="issue-563",
        repository_identity=RepositoryIdentity(
            host="github.com",
            owner="blummer92",
            repository="agent-os",
            repository_id=1289370915,
            is_fork=False,
            default_branch="main",
        ),
        base_ref="main",
        base_sha=BASE_SHA,
        head_ref="agent/563-gex1f-correct-bindings",
        head_sha=HEAD_SHA,
        requested_ref="agent/563-gex1f-correct-bindings",
        requested_sha=HEAD_SHA,
        observed_sha=HEAD_SHA,
        tested_sha=HEAD_SHA,
        pushed_sha=HEAD_SHA,
        proposed_pr_sha=HEAD_SHA,
        synthetic_merge_sha=None,
        external_build_sha=HEAD_SHA,
        evidence_type=RepositoryEvidenceType.BRANCH_HEAD,
        contract_fingerprint=CONTRACT_DIGEST,
        worktree_state=WorktreeState.CLEAN,
        worktree_reason_codes=(),
        observed_at="2026-07-24T12:55:00Z",
        freshness_boundary="workflow-run-563",
    )


def _cohort(node_ids=("issue-563",), reason_codes=("covered-no-deterministic-conflict",)):
    return HandoffCohort(
        node_ids=node_ids,
        classification="parallel-candidate",
        reason_codes=reason_codes,
    )


def _binding_values(**overrides):
    state = _state()
    values = {
        "proposal_version": "1.0",
        "proposal_id": "draft-task-proposal:" + "3" * 64,
        "handoff_digest": "6" * 64,
        "graph_digest": "7" * 64,
        "planning_result_digest": "8" * 64,
        "repository": "blummer92/agent-os",
        "base_branch": "main",
        "evaluated_repository_sha": BASE_SHA,
        "evaluator_commit_sha": "e" * 40,
        "tested_repository_sha": state.tested_sha,
        "repository_evidence_type": state.evidence_type.value,
        "supplied_node_ids": ("issue-563",),
        "cohort_summaries": (_cohort(),),
        "issueplan_current_state_evidence_id": "issueplan-current-state:" + "9" * 64,
        "repository_state_evidence_id": state.evidence_id,
        "source_snapshot_fingerprint": "a" * 64,
        "scanner_result_fingerprint": "b" * 64,
        "implementation_contract_fingerprint": state.contract_fingerprint,
        "allowed_files": ("scripts/agent_os_execution_capabilities/approved_projection.py",),
        "forbidden_paths": (".github/workflows/**",),
        "required_tests": (
            "python -m pytest tests/agent_os_execution_capabilities/"
            "test_approved_projection.py -q",
        ),
    }
    values.update(overrides)
    return values


def _projection_values(**overrides):
    state = _state()
    values = _binding_values()
    values.update(
        {
            "schema_version": APPROVED_EXECUTION_PROJECTION_SCHEMA_VERSION,
            "projection_id": "",
            "approval_id": "approval:" + "4" * 64,
            "approval_revision": "approval-revision:" + "5" * 64,
            "approval_revision_number": 2,
            "approval_kind": "implementation",
            "approval_state": "approved",
            "approval_authorizer_id": "operator-2",
            "approval_decision_id": "decision-563",
            "approval_decision_at": "2026-07-24T12:40:00Z",
            "approval_expires_at": "2026-07-24T15:00:00Z",
            "approval_supersedes_id": None,
            "projected_at": "2026-07-24T13:00:00Z",
        }
    )
    values.update(overrides)
    return values


def _build(which: str, **overrides):
    if which == "binding":
        return ApprovalBinding(**_binding_values(**overrides))
    return ApprovedExecutionProjection(**_projection_values(**overrides))


@pytest.fixture(params=["binding", "projection"], ids=["binding", "projection"])
def which(request):
    return request.param


# Group 1 — normalisation / ordering (2 cases).
def test_shared_normalisation_sorts_and_deduplicates(which):
    built = _build(
        which,
        supplied_node_ids=("issue-408", "issue-407", "issue-407"),
        cohort_summaries=(_cohort(("issue-408", "issue-407")),),
        allowed_files=("z.py", "a.py", "a.py"),
        forbidden_paths=("b/**", "a/**", "a/**"),
        required_tests=("pytest z", "pytest a", "pytest a"),
    )
    assert built.supplied_node_ids == ("issue-407", "issue-408")
    assert built.allowed_files == ("a.py", "z.py")
    assert built.forbidden_paths == ("a/**", "b/**")
    assert built.required_tests == ("pytest a", "pytest z")


def test_shared_normalisation_orders_cohorts_identically_on_both_constructors():
    binding = _build(
        "binding",
        supplied_node_ids=("issue-407", "issue-408"),
        cohort_summaries=(_cohort(("issue-408",)), _cohort(("issue-407",))),
    )
    projection = _build(
        "projection",
        supplied_node_ids=("issue-407", "issue-408"),
        cohort_summaries=(_cohort(("issue-408",)), _cohort(("issue-407",))),
    )
    assert [c.node_ids for c in binding.cohort_summaries] == [("issue-407",), ("issue-408",)]
    assert binding.cohort_summaries == projection.cohort_summaries
    assert binding.supplied_node_ids == projection.supplied_node_ids
    assert binding.allowed_files == projection.allowed_files
    assert binding.forbidden_paths == projection.forbidden_paths
    assert binding.required_tests == projection.required_tests


@pytest.mark.parametrize(
    "field",
    (
        "repository_state_evidence_id",
        "handoff_digest",
        "graph_digest",
        "planning_result_digest",
        "source_snapshot_fingerprint",
        "scanner_result_fingerprint",
        "implementation_contract_fingerprint",
        "evaluated_repository_sha",
        "evaluator_commit_sha",
        "tested_repository_sha",
    ),
)
def test_each_shared_digest_field_is_validated(which, field):
    with pytest.raises(ValueError, match=f"^{field} must be"):
        _build(which, **{field: "invalid"})


# Group 2 — bare-string arrays (4 fields x 2 ctors = 8 cases).
@pytest.mark.parametrize(
    "field,value",
    [
        ("supplied_node_ids", "issue-407"),
        ("allowed_files", "x.py"),
        ("forbidden_paths", "x.py"),
        ("required_tests", "pytest"),
    ],
)
def test_shared_bare_string_arrays_rejected(which, field, value):
    with pytest.raises(TypeError, match=f"{field} must be a sequence"):
        _build(which, **{field: value})


# Group 3 — malformed cohort types (5 values x 2 ctors = 10 cases).
@pytest.mark.parametrize(
    "cohorts",
    ["x", [None], (), (123,), {"a": True}],
    ids=["bare-str", "none-item", "empty", "int-item", "dict"],
)
def test_shared_malformed_cohort_types_rejected(which, cohorts):
    with pytest.raises(
        TypeError, match="cohort_summaries must contain HandoffCohort values"
    ):
        _build(which, cohort_summaries=cohorts)


# Group 4 — coverage (4 shapes x 2 ctors = 8 cases).
@pytest.mark.parametrize(
    "nodes,cohorts",
    [
        (("issue-407",), (_cohort(("issue-407",)), _cohort(("issue-407",)))),
        (("issue-407",), (_cohort(("issue-407", "issue-407")),)),
        (("issue-407",), (_cohort(("issue-407", "issue-408")),)),
        (("issue-407", "issue-408"), (_cohort(("issue-407",)),)),
    ],
    ids=["overlapping", "duplicate-node-in-cohort", "extra-node", "missing-node"],
)
def test_shared_cohort_coverage_rejected(which, nodes, cohorts):
    with pytest.raises(
        ValueError, match="cohort_summaries must cover supplied_node_ids exactly"
    ):
        _build(which, supplied_node_ids=nodes, cohort_summaries=cohorts)


# Group 5 — failure precedence (4 combos x 2 ctors = 8 cases).
@pytest.mark.parametrize(
    "overrides,exc_type,message",
    [
        (
            {"handoff_digest": "0" * 63, "cohort_summaries": (_cohort(("issue-407",)),),
             "supplied_node_ids": ("issue-407", "issue-408")},
            ValueError,
            "handoff_digest must be a SHA-256 digest",
        ),
        (
            {"supplied_node_ids": "issue-407", "cohort_summaries": (123,)},
            TypeError,
            "supplied_node_ids must be a sequence",
        ),
        (
            {"supplied_node_ids": ("issue-407", "issue-408"),
             "cohort_summaries": (123,)},
            TypeError,
            "cohort_summaries must contain HandoffCohort values",
        ),
        (
            {"supplied_node_ids": ("issue-407", "issue-408"),
             "cohort_summaries": (_cohort(("issue-407",)),),
             "allowed_files": "x.py"},
            ValueError,
            "cohort_summaries must cover supplied_node_ids exactly",
        ),
    ],
    ids=["digest-before-coverage", "sequence-before-cohort", "cohort-before-coverage", "coverage-before-trailing-arrays"],
)
def test_shared_failure_precedence(which, overrides, exc_type, message):
    with pytest.raises(exc_type, match=message):
        _build(which, **overrides)


# Group 6 — empty inputs (2 shapes x 2 ctors = 4 cases).
@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"supplied_node_ids": []}, "supplied_node_ids must contain non-empty strings"),
        (
            {"cohort_summaries": (_cohort(()),)},
            "cohort_summaries must cover supplied_node_ids exactly",
        ),
    ],
    ids=["empty-supplied-nodes", "empty-cohort-nodes"],
)
def test_shared_empty_inputs_rejected(which, overrides, message):
    with pytest.raises(ValueError, match=message):
        _build(which, **overrides)


# Group 7 — shared-use probes (2 cases, each covering both constructors).
def test_both_constructors_route_through_shared_cohort_validator(monkeypatch):
    calls = []
    original = approval_records._cohorts

    def recording(values):
        calls.append(values)
        return original(values)

    monkeypatch.setattr(approval_records, "_cohorts", recording)
    _build("binding")
    _build("projection")
    assert len(calls) == 2


def test_shared_cohort_validator_sentinel_surfaces_on_both_constructors(monkeypatch):
    def raising(values):
        raise RuntimeError("probe-cohorts")

    monkeypatch.setattr(approval_records, "_cohorts", raising)
    with pytest.raises(RuntimeError, match="probe-cohorts"):
        _build("binding")
    with pytest.raises(RuntimeError, match="probe-cohorts"):
        _build("projection")


# Group 8 — secondary probe: patching _normalize_binding_arrays itself must
# patch BOTH module attributes, because the projection from-imported the name.
# (2 cases, one per constructor.)
def test_normalize_helper_sentinel_surfaces_on_both_constructors(monkeypatch, which):
    def raising(binding):
        raise RuntimeError("probe-normalize")

    monkeypatch.setattr(approval_records, "_normalize_binding_arrays", raising)
    monkeypatch.setattr(
        approved_execution_projection, "_normalize_binding_arrays", raising
    )
    with pytest.raises(RuntimeError, match="probe-normalize"):
        _build(which)
