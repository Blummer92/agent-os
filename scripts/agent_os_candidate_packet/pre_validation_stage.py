"""Pre-validation candidate inputs for the #1985 first-run evidence seam.

This module intentionally carries only facts available before validation evidence
exists. It delegates canonical subject/plan construction to the existing
validation-stage machinery without making #1104 evidence-reference IDs optional.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from scripts.agent_os_execution_capabilities import RepositoryIdentity, RepositoryStateEvidence
from .approval_stage import ApprovalProjectionStageResult
from .validation_stage import (
    ValidationStageResult,
    _prepare_candidate_validation,
    _validate_candidate_facts,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PreValidationCandidateInputs:
    """Exact candidate facts available before validation/advisory evidence exists."""

    repository_identity: RepositoryIdentity
    repository_state_evidence: RepositoryStateEvidence
    issue_number: int
    invocation_id: str
    candidate_branch: str
    candidate_sha: str
    tested_sha: str
    evaluator_sha: str
    expected_changed_paths: tuple[str, ...]
    required_tests: tuple[str, ...]
    execution_authorized: Literal[False] = field(default=False, init=False)
    merge_authorized: Literal[False] = field(default=False, init=False)
    side_effects_performed: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        _validate_candidate_facts(self)


def prepare_pre_validation_stage(
    approval_projection_stage_result: ApprovalProjectionStageResult,
    candidate_inputs: PreValidationCandidateInputs,
) -> ValidationStageResult:
    """Build the existing canonical PR-less subject/plan from pre-validation facts only."""

    if type(approval_projection_stage_result) is not ApprovalProjectionStageResult:
        raise TypeError("approval_projection_stage_result must be exact ApprovalProjectionStageResult")
    if type(candidate_inputs) is not PreValidationCandidateInputs:
        raise TypeError("candidate_inputs must be exact PreValidationCandidateInputs")

    return _prepare_candidate_validation(approval_projection_stage_result, candidate_inputs)
