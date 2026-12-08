"""Regression for #3690: a fresh observation changes a strict post-approval identity.

This is a failing-behavior reproduction, not a repair or a new approval policy.
It uses production evidence models and the real stage identity verifier.
"""
from dataclasses import replace

import pytest

from scripts.agent_os_candidate_packet.legacy_identity_compatibility import (
    PostApprovalIdentityOutcome,
    verify_post_approval_stage_identities,
)
from scripts.agent_os_execution_capabilities import (
    CAPABILITY_EVIDENCE_SCHEMA_NAME,
    CAPABILITY_EVIDENCE_SCHEMA_VERSION,
    RepositoryEvidenceType,
    RepositoryIdentity,
    RepositoryStateEvidence,
    WorktreeState,
)


def _evidence():
    return RepositoryStateEvidence(
        schema_name=CAPABILITY_EVIDENCE_SCHEMA_NAME,
        evidence_schema_version=CAPABILITY_EVIDENCE_SCHEMA_VERSION,
        producer_adapter="regression-fixture",
        producer_adapter_version="1.0",
        correlation_id="approved-attempt",
        repository_identity=RepositoryIdentity(
            host="github.com", owner="Blummer92", repository="agent-os"
        ),
        base_ref="main",
        base_sha="a" * 40,
        head_ref="agent/3690-continuation-repro",
        head_sha="b" * 40,
        requested_ref="agent/3690-continuation-repro",
        requested_sha="b" * 40,
        observed_sha="b" * 40,
        tested_sha="b" * 40,
        pushed_sha=None,
        proposed_pr_sha=None,
        synthetic_merge_sha=None,
        external_build_sha=None,
        evidence_type=RepositoryEvidenceType.BRANCH_HEAD,
        contract_fingerprint="c" * 64,
        worktree_state=WorktreeState.CLEAN,
        worktree_reason_codes=(),
        observed_at="2026-12-08T16:00:00Z",
        freshness_boundary="current-run",
    )


def _verdict(before, after):
    expected = {
        "source": "same-issue-source",
        "issueplan": "same-current-issueplan",
        "repository-evidence": before.evidence_id,
        "planning-handoff": "same-plan",
        "proposal": "same-proposal",
        "approval-candidate": "same-approval-candidate",
    }
    current = {**expected, "repository-evidence": after.evidence_id}
    return verify_post_approval_stage_identities(
        expected_identities=expected,
        current_identities=current,
        planning_stage_result=None,
        approved_packet=None,
        repository_observation=None,
        candidate_context=None,
        observed_at=after.observed_at,
    )


def test_same_observation_verifies():
    evidence = _evidence()
    assert _verdict(evidence, evidence).outcome is PostApprovalIdentityOutcome.VERIFIED


def test_timestamp_only_rebuild_is_currently_rejected():
    initial = _evidence()
    next_run = replace(initial, observed_at="2026-12-08T16:05:00Z", evidence_id="")
    assert next_run.evidence_id != initial.evidence_id
    verdict = _verdict(initial, next_run)
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT
    assert "candidate-provenance-drift" in verdict.reason_codes


@pytest.mark.parametrize("change", [
    {"correlation_id": "second-attempt"},
    {"base_sha": "d" * 40},
    {"head_sha": "e" * 40},
    {"contract_fingerprint": "f" * 64},
    {"repository_identity": RepositoryIdentity(
        host="github.com", owner="someone-else", repository="agent-os"
    )},
])
def test_security_relevant_and_attempt_changes_remain_detectable(change):
    initial = _evidence()
    changed = replace(initial, **change, evidence_id="")
    assert changed.evidence_id != initial.evidence_id
    assert _verdict(initial, changed).outcome is PostApprovalIdentityOutcome.DRIFT
