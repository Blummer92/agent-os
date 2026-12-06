"""Exact facade decisions over owner-provided evidence."""

import pytest

from agent_os_execution_service.mcp_facade import (
    admit_agent_os_failed_repair,
    classify_agent_os_continuation,
    classify_agent_os_mission_completion as classify,
    plan_agent_os_continuation,
)
from tests.completion_fixtures import (
    AUTHORITY_FIELDS, BLOCKED_ACTION, CONTINUE_ACTION, DELEGATED, ENGINEERING_ACTION,
    ENGINEERING_REASONS, ISSUE, LIVE_ACTION, OBSERVED, REPOSITORY, assert_continuation,
    assert_projection, canonical_handoff, green_admission, live_failure_cases, live_observation,
    successor_evidence, successor_failure_cases,
)


def _assert_plan(result, operation, handoff_id=None, reason=None):
    continuation = result["agent_os_continuation"]
    assert {key: value for key, value in result.items() if key != "agent_os_continuation"} == {
        "status": "needs-decision" if reason else "agent-os-route",
        "repository": REPOSITORY,
        "issue_number": ISSUE,
        "next_operation": operation,
        "handoff_id": handoff_id,
        "ingress": f"/agent-os resume {handoff_id}" if handoff_id else None,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "scheduler_invoked": False,
        "side_effects_performed": False,
    }
    assert_continuation(continuation, action=operation, reasons=() if reason is None else (reason,))


def test_plan_without_handoff_requires_server_side_discovery():
    result = plan_agent_os_continuation(repository=REPOSITORY, issue_number=ISSUE)
    _assert_plan(result, "discover-current-handoff")


def test_plan_preserves_canonical_handoff_byte_for_byte():
    proof = canonical_handoff(ISSUE)
    result = plan_agent_os_continuation(
        repository=REPOSITORY, issue_number=ISSUE, canonical_handoff_id=proof["handoff_id"],
        canonical_handoff=proof,
    )
    _assert_plan(result, "resume-existing-handoff", proof["handoff_id"])


@pytest.mark.parametrize(
    "handoff_id",
    [
        "executor-handoff:" + "b" * 63,
        "executor-handoff:" + "g" * 64,
        "executor-handoff:" + "A" * 64,
        "wrong-prefix:" + "a" * 64,
    ],
    ids=["short", "nonhex", "uppercase", "wrong-prefix"],
)
def test_plan_rejects_noncanonical_handoff_instead_of_guessing(handoff_id):
    result = plan_agent_os_continuation(
        repository=REPOSITORY, issue_number=ISSUE, canonical_handoff_id=handoff_id,
        canonical_handoff=canonical_handoff(ISSUE),
    )
    _assert_plan(result, "reconcile-currentness", reason="handoff-identity-invalid")


def test_plan_refuses_unverified_handoff_content():
    handoff = canonical_handoff(ISSUE)
    different = handoff | {"issue_or_handoff_identity": f"issue:{ISSUE + 1}"}
    result = plan_agent_os_continuation(
        repository=REPOSITORY, issue_number=ISSUE, canonical_handoff_id=handoff["handoff_id"],
        canonical_handoff=different,
    )
    _assert_plan(result, "reconcile-currentness", reason="handoff-evidence-invalid")


@pytest.mark.parametrize(
    ("handoff_issue", "handoff_repo", "supply_body", "foreign_id", "reason"),
    [
        (ISSUE + 1, REPOSITORY, True, False, "handoff-target-mismatch"),
        (ISSUE, "Other/agent-os", True, False, "handoff-target-mismatch"),
        (ISSUE, REPOSITORY, False, False, "handoff-target-binding-not-proven"),
        (ISSUE, REPOSITORY, True, True, "handoff-identity-mismatch"),
    ],
)
def test_plan_only_emits_ingress_for_bound_target(handoff_issue, handoff_repo, supply_body, foreign_id, reason):
    proof = canonical_handoff(handoff_issue, handoff_repo)
    found = plan_agent_os_continuation(
        repository=REPOSITORY, issue_number=ISSUE,
        canonical_handoff_id=("executor-handoff:" + "f" * 64) if foreign_id else proof["handoff_id"],
        canonical_handoff=proof if supply_body else None,
    )
    _assert_plan(found, "reconcile-currentness", reason=reason)


def test_mission_completion_drives_remaining_same_lineage_work():
    proof = green_admission(draft_pr_exists=False)
    reason = ("draft-pr-not-proven",)
    assert_projection(classify(**proof), action=CONTINUE_ACTION, reasons=reason)
    assert_projection(
        classify(**(proof | {"implementation_pr_required": True})), action=CONTINUE_ACTION,
        reasons=(*reason, "required-implementation-pr-not-proven"),
    )


def test_mission_completion_is_terminal_only_after_pr_readback():
    assert_projection(
        classify(**green_admission()), complete=True, action=ENGINEERING_ACTION, reasons=ENGINEERING_REASONS,
    )
    assert_projection(
        classify(**green_admission(canonical_pr_readback_binding=None)),
        action=CONTINUE_ACTION, reasons=("canonical-pr-readback-not-proven",),
    )


def test_mission_completion_rejects_omitted_satisfaction_for_canonical_criteria():
    proof = green_admission()
    pending = tuple(
        f"{item['index']}:{item['identity']}:unverified" for item in proof.pop("satisfaction")["criteria"]
    )
    assert_projection(
        classify(**proof), action="reacquire-current-acceptance-evidence",
        reasons=("assignment-criterion-evidence-missing",), unresolved=pending,
    )


@pytest.mark.parametrize(("field", "value", "reason"), live_failure_cases())
def test_facade_preserves_each_live_failure_reason(field, value, reason):
    proof = green_admission() | live_observation() | {field: value}
    assert_projection(classify(**proof), action=LIVE_ACTION, reasons=(reason,))


@pytest.mark.parametrize("required", [False, True])
def test_facade_reachability_only_applies_when_required(required):
    proof = green_admission() | live_observation() | {
        "live_consumer_required": required, "live_consumer_reachability_proven": False,
    }
    assert_projection(
        classify(**proof), complete=not required, action=LIVE_ACTION if required else ENGINEERING_ACTION,
        reasons=("required-live-consumer-reachability-not-proven",) if required else ENGINEERING_REASONS,
    )


@pytest.mark.parametrize(("field", "value", "reason"), successor_failure_cases())
def test_facade_preserves_each_successor_failure_reason(field, value, reason):
    proof = green_admission() | successor_evidence() | {field: value}
    assert_projection(classify(**proof), action=LIVE_ACTION, reasons=(reason,))


@pytest.mark.parametrize(
    ("live", "reason"),
    [
        (live_observation(), OBSERVED),
        (successor_evidence(), DELEGATED),
        (live_observation() | successor_evidence() | {"successor_current": False}, OBSERVED),
    ],
    ids=["direct", "successor", "direct-before-partial-successor"],
)
def test_facade_projects_complete_live_proof(live, reason):
    assert_projection(
        classify(**(green_admission() | live)), complete=True, action=ENGINEERING_ACTION,
        reasons=(reason, *ENGINEERING_REASONS),
    )


def test_blocked_mission_completion_preserves_existing_next_action():
    proof = green_admission(branch_exists=False, capable_route_available=False)
    assert_projection(
        classify(**proof), blocked=True,
        action=BLOCKED_ACTION, reasons=("implementation-branch-not-proven",),
    )


def _repair_input():
    return {
        "activation_result": {
            "attempt_id": "attempt-1", "retry_reentry_outcome": "consumed",
            "selected_lesson_ids": ["LL-63"], "mutation_admissible": True,
        },
        "failed_repair_attempt_id": "attempt-1",
        "check_state": "red", "required_check_configuration_state": "current",
        "review_state": "clear", "branch_freshness": "current", "mergeability": "mergeable",
    }


def _assert_repair(data, action, reasons, admitted):
    result = admit_agent_os_failed_repair(**data)
    activation = data["activation_result"]
    assert_continuation(
        result.pop("agent_os_continuation"), action=action if admitted else "", blocked=not admitted,
        reasons=reasons,
    )
    expected = {key: data[key] for key in (
        "check_state", "required_check_configuration_state", "review_state",
        "branch_freshness", "mergeability",
    )}
    assert result == expected | {
        "attempt_id": activation["attempt_id"],
        "selected_lesson_ids": tuple(activation["selected_lesson_ids"]),
        "retry_reentry_outcome": activation["retry_reentry_outcome"],
        "mutation_admissible": admitted,
        "reason_codes": list(reasons),
        "next_action": action,
        "recovery_stalled": False,
        "bounded_continuation_admitted": False,
        "zero_job_recovery": None,
        "next_diagnostic_surface": None,
        "diagnostic_blocker": None,
        "validation_head_disposition": None,
        "validation_failure_classification": None,
        "validation_repair_ladder": None,
        **dict.fromkeys((*AUTHORITY_FIELDS, "protected_setting_authorized"), False),
    }


def test_failed_repair_admission_is_consumed_after_lesson_activation():
    _assert_repair(
        _repair_input(), "continue-authorized-repair-mutation", ("retry-lessons-and-diagnostics-converged",), True,
    )


@pytest.mark.parametrize(
    ("field", "value", "reason", "action"),
    [
        ("failed_repair_attempt_id", "attempt-2", "retry-outcome-bound-to-different-attempt",
         "reenter-ckr6-for-exact-failed-attempt"),
        ("mutation_admissible", False, "retry-specific-lessons-not-consumed", "reenter-ckr6-for-exact-failed-attempt"),
        ("check_state", "green", "check-state-not-failed", "reconcile-green-check-before-code-repair"),
        ("review_state", "requested-changes", "review-state-blocking-or-unresolved", "resolve-or-reacquire-review-state"),
        ("branch_freshness", "behind", "branch-freshness-blocking-or-unresolved",
         "route-branch-state-through-existing-refresh-conflict-owner"),
        ("mergeability", "conflicting", "mergeability-conflict-signal",
         "route-branch-state-through-existing-refresh-conflict-owner"),
    ],
)
def test_failed_repair_rejects_each_failed_precondition(field, value, reason, action):
    proof = _repair_input()
    inputs = proof["activation_result"] if field == "mutation_admissible" else proof
    inputs[field] = value
    _assert_repair(proof, action, (reason,), False)


def test_selected_lessons_cannot_be_ignored_as_not_material():
    proof = _repair_input()
    activation = proof["activation_result"]
    activation.update(retry_reentry_outcome="not-material", selected_lesson_ids=[])
    _assert_repair(proof, "continue-authorized-repair-mutation", ("retry-lessons-and-diagnostics-converged",), True)
    activation["selected_lesson_ids"] = ["LL-63"]
    _assert_repair(
        proof, "reenter-ckr6-for-exact-failed-attempt", ("not-material-retry-has-selected-lessons",), False,
    )


def _continuation(**overrides):
    return classify_agent_os_continuation(**({
        "repository": REPOSITORY, "issue_number": ISSUE, "operation_id": "replace-exact-changelog",
        "surface_outcome": "selected-surface-unavailable", "approved_alternative_capability": "github-exact-blob-read",
        "branch": f"agent/issue-{ISSUE}", "pull_request": 3280, "target_identity_reacquired": True,
        "requires_exact_blob_identity": True, "exact_blob_identity_reacquired": True,
    } | overrides))


def _assert_classification(
    result, classification, reason, obligations=(), *, alternative=None, owner=None,
    blocker=None, clearing=None,
):
    continuation = result["agent_os_continuation"]
    automatic = alternative is not None
    blocked = blocker is not None
    action = "continue-with-approved-alternative" if automatic else (
        "halt-no-capable-authorized-route" if blocked else "discharge-continuation-obligations"
    )
    assert_continuation(continuation, blocked=blocked, action=action, reasons=(reason,))
    payload = dict(result)
    payload.pop("agent_os_continuation")
    identifier = payload.pop("decision_id")
    expected_obligations = sorted(("preserve-existing-lineage", "route-through-owning-writer", *obligations))
    assert identifier.startswith("post-selection-continuation:")
    assert payload == {
        "schema_name": "agent-os.execution-interface-post-selection-continuation",
        "schema_version": "1.0",
        "operation_id": "replace-exact-changelog",
        "lineage": {
            "repository": REPOSITORY, "issue_number": ISSUE, "branch": f"agent/issue-{ISSUE}",
            "pull_request": 3280, "checkpoint_id": None, "lease_id": None,
        },
        "classification": classification,
        "reason_codes": [reason],
        "obligations": expected_obligations,
        "continue_automatically": automatic,
        "mutation_permitted": automatic,
        "alternative_capability": alternative,
        "delegated_owner": owner,
        "blocker": blocker,
        "clearing_condition": clearing,
        "capability_limitation_is_mission_blocker": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "issue_closure_authorized": False,
        "external_writes_authorized": False,
        "lease_acquired": False,
        "scheduler_invoked": False,
        "competing_lineage_created": False,
        "side_effects_performed": False,
    }


def test_capability_alternative_continues_same_lineage():
    _assert_classification(
        _continuation(), "capability-alternative-available", "alternative-capability-approved",
        ("reacquire-operation-bindings",), alternative="github-exact-blob-read",
    )


@pytest.mark.parametrize(
    ("field", "reason", "obligation"),
    [
        ("target_identity_reacquired", "target-identity-unproven", "reacquire-exact-head"),
        ("exact_blob_identity_reacquired", "exact-blob-identity-unproven", "reacquire-exact-blob"),
    ],
)
def test_facade_checks_each_currentness_proof(field, reason, obligation):
    _assert_classification(
        _continuation(**{field: False}), "currentness-or-identity-unproven", reason,
        (obligation, "reacquire-operation-bindings"),
    )


def test_ambiguous_prior_effect_requires_readback():
    _assert_classification(
        _continuation(prior_effect="ambiguous"), "partial-effect-reconciliation-required",
        "prior-effect-ambiguous", ("read-back-canonical-state",),
    )


def test_active_foreign_lease_never_creates_competing_execution():
    _assert_classification(
        _continuation(active_foreign_lease=True), "authority-or-scope-boundary", "active-foreign-lease",
    )


def test_repeated_equivalent_transition_only_blocks_its_own_issue():
    repeated = _continuation(equivalent_transition_repeated=True, prior_transition_issue_number=ISSUE)
    _assert_classification(
        repeated, "no-capable-authorized-route", "equivalent-transition-repeated", owner="#1200",
        blocker="an equivalent capability transition has already repeated for operation replace-exact-changelog",
        clearing="#1200 semantic no-progress evaluation resolves the repeated transition; this seam does not retry",
    )
    different_issue = _continuation(equivalent_transition_repeated=True, prior_transition_issue_number=ISSUE + 1)
    _assert_classification(
        different_issue, "capability-alternative-available", "alternative-capability-approved",
        ("reacquire-operation-bindings",), alternative="github-exact-blob-read",
    )
    assert different_issue["decision_id"] != repeated["decision_id"]


@pytest.mark.parametrize(("domain", "owner"), [("base-drift", "#1209"), ("red-ci", "#1251"), ("stale-gate", "#1235")])
def test_adjacent_lifecycles_are_not_absorbed(domain, owner):
    with pytest.raises(ValueError, match=f"{domain} lifecycle is owned by {owner}.*must not absorb it"):
        _continuation(non_absorbed_domain=domain)


def test_foreign_transition_metadata_without_recurrence_preserves_continuation():
    result = _continuation(prior_transition_issue_number=ISSUE + 1)
    _assert_classification(
        result, "capability-alternative-available", "alternative-capability-approved",
        ("reacquire-operation-bindings",), alternative="github-exact-blob-read",
    )


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"operation_id": ""}, "operation_id must be non-empty exact text"),
        ({"operation_id": True}, "operation_id must be non-empty exact text"),
        ({"surface_outcome": "arbitrary"}, "unsupported finite Agent OS continuation value"),
        ({"prior_transition_issue_number": True}, "issue_number must be a positive built-in integer"),
    ],
)
def test_facade_refuses_malformed_continuation_input(override, message):
    with pytest.raises(ValueError, match=message):
        _continuation(**override)
