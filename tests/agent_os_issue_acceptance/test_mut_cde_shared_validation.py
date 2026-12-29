"""Regression tests for mutation lane C+D+E survivors (family D: shared
validation and refactoring), PR #4260, worktree mut-b head a127075e.

Each test FAILS on its named mutant (MCDE-xxx) and PASSES on the unmodified
head. See test_mut_cde_transport.py for how to run them.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

WT = Path(__file__).resolve().parents[2]
if str(WT) not in sys.path:
    sys.path.insert(0, str(WT))
if str(WT / "08_Tooling/workflow-scheduler/src") not in sys.path:
    sys.path.insert(0, str(WT / "08_Tooling/workflow-scheduler/src"))

import tests.agent_os_issue_acceptance.test_shared_binding_validation as shared  # noqa: E402
from scripts.agent_os_issue_acceptance.approval_records import (  # noqa: E402
    serialize_approval_record,
)
from scripts.agent_os_issue_acceptance.approved_execution_projection import (  # noqa: E402
    ApprovedExecutionProjectionResult,
    serialize_approved_execution_projection,
)
from scripts.agent_os_issue_acceptance.scheduler_handoff import HandoffCohort  # noqa: E402


def _binding(**over):
    return shared._build("binding", **over)


def _projection(**over):
    return shared._build("projection", **over)


def _cohort(node_ids=("issue-563",), classification="parallel-candidate",
            reason_codes=("covered-no-deterministic-conflict",)):
    return HandoffCohort(node_ids, classification, reason_codes)


# LL-133: one test per digest field, each on its own (MCDE-037, MCDE-039..046).
def test_mcde037_malformed_repository_state_evidence_id_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(repository_state_evidence_id="not-a-digest")


def test_mcde039_malformed_graph_digest_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(graph_digest="zz")


def test_mcde040_malformed_planning_result_digest_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(planning_result_digest="zz")


def test_mcde041_malformed_source_snapshot_fingerprint_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(source_snapshot_fingerprint="zz")


def test_mcde042_malformed_scanner_result_fingerprint_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(scanner_result_fingerprint="zz")


def test_mcde043_malformed_implementation_contract_fingerprint_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(implementation_contract_fingerprint="zz")


def test_mcde044_malformed_evaluated_repository_sha_rejected():
    with pytest.raises(ValueError, match="must be a full lowercase commit SHA"):
        _binding(evaluated_repository_sha="zz")


def test_mcde045_malformed_evaluator_commit_sha_rejected():
    with pytest.raises(ValueError, match="must be a full lowercase commit SHA"):
        _binding(evaluator_commit_sha="zz")


def test_mcde046_malformed_tested_repository_sha_rejected():
    with pytest.raises(ValueError, match="must be a full lowercase commit SHA"):
        _binding(tested_repository_sha="zz")


def test_mcde049_empty_trailing_arrays_accepted():
    _binding(allowed_files=(), forbidden_paths=(), required_tests=())


def test_mcde052_empty_string_node_id_rejected():
    with pytest.raises(ValueError, match="must contain non-empty strings"):
        _binding(supplied_node_ids=("",), cohort_summaries=(_cohort(("",)),))


def test_mcde054_cohorts_sort_by_classification():
    a = _cohort(("a",), classification="z-class")
    b = _cohort(("b",), classification="a-class")
    built = _binding(supplied_node_ids=("a", "b"), cohort_summaries=(a, b))
    assert [c.classification for c in built.cohort_summaries] == ["a-class", "z-class"]


def test_mcde059_serialize_record_rejects_non_record_with_type_error():
    with pytest.raises(TypeError, match="record must be ApprovalRecord"):
        serialize_approval_record("not-a-record")


def test_mcde060_serialize_projection_rejects_non_projection_with_type_error():
    with pytest.raises(TypeError, match="projection must be ApprovedExecutionProjection"):
        serialize_approved_execution_projection("x")


def test_mcde064_unratified_reason_code_rejected():
    with pytest.raises(ValueError, match="ratified #347 vocabulary"):
        ApprovedExecutionProjectionResult("blocked", None, ("bogus.code",), ())


def test_mcde065_whitespace_only_text_rejected():
    with pytest.raises(ValueError, match="must be a non-empty string"):
        _binding(proposal_version="   ")


def test_mcde066_sha40_with_trailing_newline_rejected():
    with pytest.raises(ValueError, match="must be a full lowercase commit SHA"):
        _binding(evaluated_repository_sha="a" * 40 + "\n")


def test_mcde067_sha256_with_trailing_newline_rejected():
    with pytest.raises(ValueError, match="must be a SHA-256 digest"):
        _binding(handoff_digest="6" * 64 + "\n")


def test_mcde069_empty_expires_at_rejected():
    with pytest.raises(ValueError, match="must be an RFC3339 UTC timestamp"):
        _projection(approval_expires_at="")
