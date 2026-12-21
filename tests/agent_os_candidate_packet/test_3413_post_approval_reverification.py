"""#3413 post-approval re-verification regressions.

Proves the five-point owner architecture decision end to end through the
real pipeline:

1. Phase-specific diagnostic readiness reason codes are excluded from
   approval-bound identity composition; a first-packet-approved candidate
   re-verifies under post-approval consumers.
2. Previously approved (pre-#3413 composition) candidate fingerprints verify
   through an explicitly proven, fail-closed legacy compatibility path --
   never silently rewritten or re-authorized.
3. Post-approval rebuilds require caller-supplied canonical dependency
   identities; omitting them still fails closed.
4. The #1320 post-approval evidence owners stay mandatory.
5. Security-relevant semantic evidence and current-state identity stay
   identity-bound.

Fixture harness (Tier-2, issueplan-core/v1, offline) is reused from the
#3354 lifecycle module; every run below drives the real
``prepare_candidate_packet`` pipeline, never a hand-built identity.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
EXECUTION_SERVICE_SRC = REPOSITORY_ROOT / "08_Tooling/agent-os-execution-service/src"
if str(EXECUTION_SERVICE_SRC) not in sys.path:
    sys.path.insert(0, str(EXECUTION_SERVICE_SRC))

import pytest  # noqa: E402

from scripts.agent_os_candidate_packet.cli import prepare_candidate_packet  # noqa: E402
from scripts.agent_os_candidate_packet.legacy_identity_compatibility import (  # noqa: E402
    PostApprovalIdentityOutcome,
    verify_post_approval_stage_identities,
)
from scripts.agent_os_candidate_packet.models import CandidatePacketPhase  # noqa: E402
from scripts.agent_os_candidate_packet.planning_stage import (  # noqa: E402
    PHASE_SPECIFIC_DIAGNOSTIC_REASON_CODES,
)
from scripts.agent_os_candidate_packet.stage_models import (  # noqa: E402
    DependencyEvidence,
    EvidenceStatus,
    IssueReadinessStageStatus,
    ValidationEvidence,
)
from scripts.agent_os_issue_acceptance import ApprovalState  # noqa: E402
from tests.agent_os_candidate_packet.test_first_packet_approval_lifecycle import (  # noqa: E402
    _REPOSITORY,
    _approval_ready,
    _candidate_context,
    _decision,
    _items,
    _kwargs,
    _observation,
    _PostApprovalReader,
)

_OBSERVED_AT = "2026-10-08T00:05:00Z"


def _post_approval_rebuild(first, **overrides):
    """Consumer-style rebuild: post-approval mode, clear evidence, identities.

    Reuses the first-packet run's own canonical ``DependencyIdentityEvidence``
    -- the identical structured identities and provenance the approval was
    granted on, exactly as the #3413 reproduction describes.
    """
    values = dict(
        repository_reader=_PostApprovalReader(
            EvidenceStatus.RESOLVED_CLEAR, EvidenceStatus.RESOLVED_CLEAR
        ),
        repository_observation=_observation(first.implementation_contract_fingerprint),
        candidate_context=_candidate_context(),
        approval_record_exists=True,
        dependency_identity_evidence=first.readiness_stage_result.dependency_identity_evidence,
        requested_phase=CandidatePacketPhase.APPROVAL_READY,
    )
    values.update(overrides)
    return prepare_candidate_packet(**_kwargs(_items(), **values))


# --------------------------------------------------------------------------
# Point 1: phase-specific diagnostic codes are not approval-bound.
# --------------------------------------------------------------------------


def test_post_approval_rebuild_reproduces_first_packet_stage_identities() -> None:
    """A first-packet-approved candidate re-verifies under post-approval mode.

    Fails on the pre-#3413 composition: the first-packet run hashed
    ``validation.first-packet-not-required`` and
    ``dependency-graph.no-dependencies-declared`` into the planning node, so
    ``planning-handoff`` / ``proposal`` / ``approval-candidate`` drifted.
    """
    first = _approval_ready()
    assert first.disposition == "approval-ready"
    assert "validation.first-packet-not-required" in (
        first.readiness_stage_result.reason_codes
    )
    # ... but the diagnostic code is not identity-bound anymore.
    assert (
        "validation.first-packet-not-required"
        not in first.planning_stage_result.node.readiness_evidence
    )
    assert (
        "dependency-graph.no-dependencies-declared"
        not in first.planning_stage_result.node.readiness_evidence
    )

    rebuild = _post_approval_rebuild(first)
    assert rebuild.disposition == "approval-ready", rebuild.compilation_failure

    prior = dict(first.packet.stage_identities)
    current = dict(rebuild.packet.stage_identities)
    for name in (
        "source",
        "issueplan",
        "planning-handoff",
        "repository-evidence",
        "proposal",
        "approval-candidate",
    ):
        assert prior[name] == current[name], name


def test_excluded_codes_are_exactly_the_governed_diagnostic_set() -> None:
    assert PHASE_SPECIFIC_DIAGNOSTIC_REASON_CODES == frozenset(
        {
            "validation.first-packet-not-required",
            "dependency-graph.no-dependencies-declared",
            "dependency-graph.all-dependencies-closed",
        }
    )


def test_security_relevant_evidence_stays_identity_bound() -> None:
    """authorization.not-granted and the issueplan marker still bind identity."""
    first = _approval_ready()
    evidence = first.planning_stage_result.node.readiness_evidence
    assert "authorization.not-granted" in evidence
    assert any(
        item.startswith("issueplan-evidence:") for item in evidence
    )


def test_changed_issueplan_still_drifts() -> None:
    """Current-state identity is preserved: a changed IssuePlan is drift."""
    first = _approval_ready()
    rebuild = _post_approval_rebuild(first)
    tampered = dict(rebuild.packet.stage_identities)
    tampered["issueplan"] = "issueplan-current-state:tampered"
    verdict = verify_post_approval_stage_identities(
        expected_identities=tampered,
        current_identities=dict(first.packet.stage_identities),
        planning_stage_result=rebuild.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=_observation(first.implementation_contract_fingerprint),
        candidate_context=_candidate_context(),
        observed_at=_OBSERVED_AT,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


# --------------------------------------------------------------------------
# Point 2: explicit fail-closed legacy compatibility path.
# --------------------------------------------------------------------------


def _legacy_approval_ready(**overrides):
    values = dict(identity_composition="legacy")
    values.update(overrides)
    return prepare_candidate_packet(**_kwargs(_items(), **values))


def test_legacy_first_packet_packet_verifies_via_explicit_legacy_path() -> None:
    """A pre-#3413-composed approval verifies through the named legacy path."""
    legacy = _legacy_approval_ready(
        repository_observation=_observation(
            _approval_ready().implementation_contract_fingerprint
        ),
        candidate_context=_candidate_context(),
    )
    assert legacy.disposition == "approval-ready"
    # The legacy packet really does carry the old composition.
    assert (
        "validation.first-packet-not-required"
        in legacy.planning_stage_result.node.readiness_evidence
    )

    current = _approval_ready()
    rebuild = _post_approval_rebuild(current)
    assert rebuild.disposition == "approval-ready"

    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(legacy.packet.stage_identities),
        current_identities=dict(rebuild.packet.stage_identities),
        planning_stage_result=rebuild.planning_stage_result,
        approved_packet=legacy.packet,
        repository_observation=_observation(current.implementation_contract_fingerprint),
        candidate_context=_candidate_context(),
        observed_at=_OBSERVED_AT,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.VERIFIED_LEGACY_COMPOSITION
    assert set(verdict.legacy_diagnostic_codes) == {
        "validation.first-packet-not-required",
        "dependency-graph.no-dependencies-declared",
    }
    assert verdict.reason_codes == ("candidate-legacy-identity-composition-verified",)


def test_legacy_composition_all_closed_code_set() -> None:
    """Reinstating the all-closed code set reproduces the legacy handoff digest.

    A declared (closed) dependency keeps planning at needs-decision (#3354
    gap 1), so this is proven at the composition level: the legacy planning
    result built by the real stage and the recomputation with the all-closed
    code set reinstated must agree, while the no-deps set must not.
    """
    from scripts.agent_os_candidate_packet.legacy_identity_compatibility import (
        legacy_handoff_digest_for_codes,
    )
    from scripts.agent_os_candidate_packet.planning_stage import (
        prepare_planning_handoff,
    )

    items = _items(f"  depends_on:\n    - {_REPOSITORY}#41", ((41, "closed"),))
    first = prepare_candidate_packet(**_kwargs(items, approval_record_exists=False))
    assert first.readiness_stage_result.status is IssueReadinessStageStatus.READY
    assert (
        "dependency-graph.all-dependencies-closed"
        in first.readiness_stage_result.reason_codes
    )

    legacy_planning = prepare_planning_handoff(
        first.readiness_stage_result,
        evaluator_sha="a" * 40,
        created_at=_OBSERVED_AT,
        identity_composition="legacy",
    )
    recomputed = legacy_handoff_digest_for_codes(
        first.planning_stage_result,
        (
            "validation.first-packet-not-required",
            "dependency-graph.all-dependencies-closed",
        ),
    )
    assert recomputed is not None
    assert recomputed[0] == legacy_planning.handoff.handoff_digest

    wrong_set = legacy_handoff_digest_for_codes(
        first.planning_stage_result,
        (
            "validation.first-packet-not-required",
            "dependency-graph.no-dependencies-declared",
        ),
    )
    assert wrong_set is not None
    assert wrong_set[0] != legacy_planning.handoff.handoff_digest


class _CodedPostApprovalReader:
    """Clear post-approval evidence that still carries a semantic reason code."""

    def read_dependency_evidence(self, repository: str, issue_number: int):
        return DependencyEvidence(
            status=EvidenceStatus.RESOLVED_CLEAR,
            reason_codes=("dependency.test-semantic-code",),
        )

    def read_validation_evidence(self, repository: str, issue_number: int):
        return ValidationEvidence(status=EvidenceStatus.RESOLVED_CLEAR)


def test_legacy_verifier_fails_closed_when_rebuild_has_extra_codes() -> None:
    """Extra semantic codes in the rebuild make the legacy proof unprovable.

    The rebuild still reaches APPROVAL_READY, but its node carries a code the
    approval-time run never emitted, so no closed legacy code set can
    reproduce the stored identities. Fail closed, never guess.
    """
    legacy = _legacy_approval_ready(
        repository_observation=_observation(
            _approval_ready().implementation_contract_fingerprint
        ),
        candidate_context=_candidate_context(),
    )
    current = _approval_ready()
    rebuild = prepare_candidate_packet(
        **_kwargs(
            _items(),
            repository_reader=_CodedPostApprovalReader(),
            repository_observation=_observation(
                current.implementation_contract_fingerprint
            ),
            candidate_context=_candidate_context(),
            approval_record_exists=True,
            dependency_identity_evidence=(
                current.readiness_stage_result.dependency_identity_evidence
            ),
            requested_phase=CandidatePacketPhase.APPROVAL_READY,
        )
    )
    assert rebuild.disposition == "approval-ready"
    assert (
        "dependency.test-semantic-code"
        in rebuild.planning_stage_result.node.readiness_evidence
    )
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(legacy.packet.stage_identities),
        current_identities=dict(rebuild.packet.stage_identities),
        planning_stage_result=rebuild.planning_stage_result,
        approved_packet=legacy.packet,
        repository_observation=_observation(
            current.implementation_contract_fingerprint
        ),
        candidate_context=_candidate_context(),
        observed_at=_OBSERVED_AT,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.LEGACY_UNPROVABLE
    assert verdict.reason_codes == ("candidate-legacy-compatibility-unprovable",)


def test_legacy_verifier_requires_candidate_context() -> None:
    """Without the approval-time context the legacy proof cannot be built."""
    legacy = _legacy_approval_ready(
        repository_observation=_observation(
            _approval_ready().implementation_contract_fingerprint
        ),
        candidate_context=_candidate_context(),
    )
    current = _approval_ready()
    rebuild = _post_approval_rebuild(current)
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(legacy.packet.stage_identities),
        current_identities=dict(rebuild.packet.stage_identities),
        planning_stage_result=rebuild.planning_stage_result,
        approved_packet=legacy.packet,
        repository_observation=_observation(current.implementation_contract_fingerprint),
        candidate_context=None,
        observed_at=_OBSERVED_AT,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.LEGACY_UNPROVABLE


def test_current_composition_packets_verify_strictly() -> None:
    """Post-#3413 approvals take the strict path, never the legacy one."""
    first = _approval_ready()
    rebuild = _post_approval_rebuild(first)
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=dict(rebuild.packet.stage_identities),
        planning_stage_result=rebuild.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=_observation(first.implementation_contract_fingerprint),
        candidate_context=_candidate_context(),
        observed_at=_OBSERVED_AT,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.VERIFIED
    assert verdict.legacy_diagnostic_codes == ()


# --------------------------------------------------------------------------
# Points 3-4: identity evidence required; #1320 owners stay mandatory.
# --------------------------------------------------------------------------


def test_missing_identity_evidence_still_fails_closed() -> None:
    """Omitting dependency identities still stops truthfully (point 3)."""
    first = _approval_ready()
    rebuild = prepare_candidate_packet(
        **_kwargs(
            _items(),
            repository_reader=_PostApprovalReader(
                EvidenceStatus.RESOLVED_CLEAR, EvidenceStatus.RESOLVED_CLEAR
            ),
            repository_observation=_observation(first.implementation_contract_fingerprint),
            candidate_context=_candidate_context(),
            approval_record_exists=True,
            requested_phase=CandidatePacketPhase.APPROVAL_READY,
        )
    )
    assert rebuild.disposition == "needs-decision"
    assert (
        "dependency-identity.not-supplied"
        in rebuild.readiness_stage_result.dependency_identity_evidence.reason_codes
    )
    assert (
        "dependency-identity-incomplete"
        in rebuild.planning_stage_result.reason_codes
    )


def test_post_approval_evidence_owners_stay_mandatory() -> None:
    """#1320 DependencyReadinessEvidence/AdvisoryEvidenceResult still gate."""
    first = _approval_ready()
    rebuild = prepare_candidate_packet(
        **_kwargs(
            _items(),
            repository_reader=_PostApprovalReader(
                EvidenceStatus.UNAVAILABLE, EvidenceStatus.UNAVAILABLE
            ),
            repository_observation=_observation(first.implementation_contract_fingerprint),
            candidate_context=_candidate_context(),
            approval_record_exists=True,
            dependency_identity_evidence=(
                first.readiness_stage_result.dependency_identity_evidence
            ),
            requested_phase=CandidatePacketPhase.APPROVAL_READY,
        )
    )
    assert rebuild.disposition in ("blocked", "needs-decision")
    assert rebuild.packet is None


# #3690: timestamp-only refresh proves identities without rewriting evidence.
def _timestamp_refresh_case():
    from dataclasses import replace

    first = _approval_ready()
    when = "2026-10-08T00:05:01Z"
    observation = replace(
        _observation(first.implementation_contract_fingerprint), observed_at=when
    )
    # Keep the planning handoff's identity-bound creation time stable.
    # Otherwise a normal rebuild also changes planning-handoff, which is a
    # separate strict identity and must not be mislabeled repository-only drift.
    rebuilt = _post_approval_rebuild(
        first, repository_observation=observation, observed_at=when,
        planning_created_at=_OBSERVED_AT,
    )
    assert first.packet is not None
    assert rebuilt.packet is not None
    assert rebuilt.disposition == "approval-ready"
    return first, rebuilt, observation, when


def test_timestamp_only_refresh_reuses_proven_original_identity() -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    expected = dict(first.packet.stage_identities)
    current = dict(rebuilt.packet.stage_identities)
    assert expected["repository-evidence"] != current["repository-evidence"]
    assert expected["planning-handoff"] == current["planning-handoff"]
    verdict = verify_post_approval_stage_identities(
        expected_identities=expected,
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.VERIFIED
    assert verdict.reason_codes == ("candidate-repository-timestamp-refresh-proven",)
    assert first.packet.packet_id != rebuilt.packet.packet_id


@pytest.mark.parametrize("field,wrong", [
    ("base_sha", "e" * 40),
    ("head_sha", "e" * 40),
    ("contract_fingerprint", "e" * 64),
    ("correlation_id", "different-correlation"),
    ("freshness_boundary", "different-freshness"),
])
def test_timestamp_refresh_rejects_other_repository_drift(field, wrong) -> None:
    from dataclasses import replace

    first, rebuilt, observation, when = _timestamp_refresh_case()
    changed = replace(observation, **{field: wrong})
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=dict(rebuilt.packet.stage_identities),
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=changed,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_refresh_rejects_changed_repository_or_stages() -> None:
    from dataclasses import replace

    first, rebuilt, observation, when = _timestamp_refresh_case()
    expected = dict(first.packet.stage_identities)
    current = dict(rebuilt.packet.stage_identities)
    foreign = replace(
        observation,
        repository_identity=replace(observation.repository_identity, owner="OtherOwner"),
    )
    for actual_observation, ids in (
        (foreign, current),
        (observation, {**current, "planning-handoff": "changed"}),
        (observation, {**current, "source": "changed"}),
        (observation, {**current, "issueplan": "changed"}),
        (observation, {**current, "proposal": "changed"}),
        (observation, {**current, "approval-candidate": "changed"}),
    ):
        verdict = verify_post_approval_stage_identities(
            expected_identities=expected,
            current_identities=ids,
            planning_stage_result=rebuilt.planning_stage_result,
            approved_packet=first.packet,
            repository_observation=actual_observation,
            candidate_context=_candidate_context(),
            observed_at=when,
        )
        assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


@pytest.mark.parametrize("absent", [
    "source", "issueplan", "planning-handoff", "repository-evidence",
    "proposal",
])
def test_timestamp_refresh_missing_stage_identity_fails_closed(absent) -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current.pop(absent)
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_refresh_requires_candidate_context_and_current_time() -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    expected = dict(first.packet.stage_identities)
    current = dict(rebuilt.packet.stage_identities)
    for context, checked_at in ((None, when), (_candidate_context(), _OBSERVED_AT)):
        verdict = verify_post_approval_stage_identities(
            expected_identities=expected,
            current_identities=current,
            planning_stage_result=rebuilt.planning_stage_result,
            approved_packet=first.packet,
            repository_observation=observation,
            candidate_context=context,
            observed_at=checked_at,
        )
        assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_refresh_accepts_recomputed_five_field_production_projection() -> None:
    """Actual production handoff/state consumers omit current approval-candidate."""
    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current.pop("approval-candidate")
    assert set(current) == {
        "source", "issueplan", "planning-handoff", "repository-evidence", "proposal"
    }
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.VERIFIED
    assert verdict.reason_codes == ("candidate-repository-timestamp-refresh-proven",)


def test_timestamp_refresh_projection_missing_approval_cannot_add_extra_fields() -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current.pop("approval-candidate")
    current["approval-decision"] = "unverified-extra-stage"
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


@pytest.mark.parametrize("context_field,altered", [
    ("authorizer_id", "different-preparer"),
    ("decision_id", "different-decision"),
    ("decision_at", "2026-10-07T00:00:00Z"),
    ("expires_at", "2026-10-08T00:08:00Z"),
])
def test_timestamp_refresh_projection_rejects_changed_approval_context(
    context_field, altered
) -> None:
    from dataclasses import replace

    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current.pop("approval-candidate")
    context = replace(_candidate_context(), **{context_field: altered})
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=context,
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_refresh_projection_rejects_missing_approved_candidate() -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    expected = dict(first.packet.stage_identities)
    expected.pop("approval-candidate")
    current = dict(rebuilt.packet.stage_identities)
    current.pop("approval-candidate")
    verdict = verify_post_approval_stage_identities(
        expected_identities=expected,
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_refresh_cannot_reconstruct_pending_identity_from_owner_decision() -> None:
    """A decided approval record does not retain the original proposer identity.

    Production handoff/state sources currently derive candidate context from
    the human decision. Replaying that as the pending candidate must refuse
    until an authenticated approval-time candidate context is available.
    """
    from dataclasses import replace

    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current.pop("approval-candidate")
    owner_decision = _decision()
    owner_context = replace(
        _candidate_context(),
        authorizer_id=owner_decision.authorizer_id,
        decision_id=owner_decision.decision_id,
        decision_at=owner_decision.decision_at,
    )
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=owner_context,
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_unpinned_planning_timestamp_does_not_bypass_identity_drift() -> None:
    """The normal default also changes handoff creation time and must stop."""
    from dataclasses import replace

    first = _approval_ready()
    when = "2026-10-08T00:05:01Z"
    observation = replace(
        _observation(first.implementation_contract_fingerprint), observed_at=when
    )
    rebuilt = _post_approval_rebuild(
        first, repository_observation=observation, observed_at=when
    )
    assert rebuilt.packet is not None
    expected = dict(first.packet.stage_identities)
    current = dict(rebuilt.packet.stage_identities)
    assert expected["planning-handoff"] != current["planning-handoff"]
    verdict = verify_post_approval_stage_identities(
        expected_identities=expected,
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT


def test_timestamp_verification_does_not_silently_carry_human_approval() -> None:
    """Approval binding remains independently authoritative after stage proof.

    The existing schema-1.0 approval binds the original proposal/evidence.
    Even a proven timestamp-only stage refresh does not authorize rewriting
    that human decision, so the separate applicability gate remains stale.
    This is the bounded scope's outstanding end-to-end continuation gap.
    """
    from scripts.agent_os_candidate_packet.approval_stage import (
        prepare_approval_projection,
    )
    from scripts.agent_os_issue_acceptance import evaluate_approval_applicability

    first, rebuilt, observation, when = _timestamp_refresh_case()
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=dict(rebuilt.packet.stage_identities),
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.VERIFIED

    approved = prepare_approval_projection(
        first.proposal_stage_result,
        candidate_context=_candidate_context(),
        approval_decision=_decision(),
        evaluated_at="2026-10-08T00:07:30Z",
        projected_at="2026-10-08T00:07:30Z",
    )
    assert approved.decision_revision is not None
    applicability = evaluate_approval_applicability(
        approved.decision_revision,
        rebuilt.proposal_stage_result.proposal,
        rebuilt.readiness_stage_result.issueplan_current_state_evidence,
        rebuilt.proposal_stage_result.repository_state_evidence,
        evaluated_at="2026-10-08T00:07:30Z",
        planning_binding=rebuilt.proposal_stage_result.planning_binding,
    )
    assert applicability.status == "stale"


def test_timestamp_refresh_rejects_unexpected_current_identity_even_with_candidate() -> None:
    first, rebuilt, observation, when = _timestamp_refresh_case()
    current = dict(rebuilt.packet.stage_identities)
    current["approval-decision"] = "unexpected-approval-decision"
    verdict = verify_post_approval_stage_identities(
        expected_identities=dict(first.packet.stage_identities),
        current_identities=current,
        planning_stage_result=rebuilt.planning_stage_result,
        approved_packet=first.packet,
        repository_observation=observation,
        candidate_context=_candidate_context(),
        observed_at=when,
    )
    assert verdict.outcome is PostApprovalIdentityOutcome.DRIFT
