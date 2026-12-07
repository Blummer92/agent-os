from __future__ import annotations

import pytest

from agent_os_execution_service.mcp_facade import (
    admit_agent_os_failed_repair,
    classify_agent_os_continuation,
    classify_agent_os_mission_completion,
    plan_agent_os_continuation,
)
from scripts.agent_os_execution_checkpoint.invocation_descriptor import (
    GovernedInvocationDescriptor,
    append_invocation_descriptor,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest


REPO = "Blummer92/agent-os"
ISSUE = 2765
HEAD = "a" * 40
ENGINEERING = ("canonical-implementation-delivery-proven", "engineering-assignment-verified")
LIVE_OK = "required-live-consumer-current-observation-proven"
SUCCESSOR_OK = "residual-live-acceptance-owned-by-current-successor"
IDENTITY = "chatgpt-host:agent-os"
CONTRACT = f"issue-contract:#{ISSUE}"
HANDOFF = "executor-handoff:" + "a" * 64
LINEAGE_OBLIGATIONS = ["preserve-existing-lineage", "route-through-owning-writer"]


def _payload(action, reasons=(), *, terminal=False, blocked=False):
    return {
        "action": action,
        "terminal": terminal,
        "blocked": blocked,
        "stalled": False,
        "reason_codes": list(reasons),
        "execution_authorized": False,
        "github_writes_authorized": False,
        "side_effects_performed": False,
    }


def _descriptor(issue=ISSUE):
    return GovernedInvocationDescriptor(
        schema_name="agent-os.governed-invocation-descriptor", schema_version="1.0",
        repository=REPO, issue_number=issue, issue_or_handoff_identity=f"issue:{issue}",
        handoff_id=HANDOFF, source_sha=HEAD, source_ref="refs/heads/main",
        **dict.fromkeys((
            "route_decision_id", "execution_service_request_fingerprint", "authorization_id",
            "checkpoint_id", "resume_plan_id", "environment_profile_id",
            "environment_health_evidence_id", "required_environment_id",
            "dependency_readiness_evidence_id", "execution_surface_id", "workspace_identity",
            "workflow_runtime_identity", "candidate_packet_id", "runtime_configuration_fingerprint",
            "execution_id", "invocation_id",
        ), "fixed-test-evidence"),
    )


def _assert_plan(result, handoff, reasons=()):
    action = "resume-existing-handoff" if handoff else "discover-current-handoff"
    assert result == {
        "status": "agent-os-route",
        "repository": REPO,
        "issue_number": ISSUE,
        "next_operation": action,
        "handoff_id": handoff,
        "ingress": f"/agent-os resume {handoff}" if handoff else None,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "scheduler_invoked": False,
        "side_effects_performed": False,
        "agent_os_continuation": _payload(action, reasons),
    }


@pytest.mark.parametrize(
    ("requested", "descriptor_issue", "expected", "reasons"),
    [
        (None, None, None, ()),
        (HANDOFF, None, None, ("handoff-lineage-not-proven",)),
        (HANDOFF, ISSUE, HANDOFF, ()),
        (HANDOFF, ISSUE + 1, None, ("handoff-lineage-not-proven",)),
    ],
)
def test_continuation_plan_is_non_authorizing(requested, descriptor_issue, expected, reasons):
    reads = []

    def read(handoff):
        reads.append(handoff)
        return _descriptor(descriptor_issue)

    _assert_plan(plan_agent_os_continuation(
        repository=REPO,
        issue_number=ISSUE,
        canonical_handoff_id=requested,
        read_handoff_descriptor=read if descriptor_issue is not None else None,
    ), expected, reasons)
    assert reads == ([requested] if descriptor_issue is not None else [])


@pytest.mark.parametrize("descriptor_issue", [ISSUE, ISSUE + 1])
def test_mcp_plan_uses_exact_host_descriptor_for_issue(tmp_path, monkeypatch, descriptor_issue):
    from agent_os_execution_service import mcp_server

    append_invocation_descriptor(tmp_path, _descriptor(descriptor_issue))
    monkeypatch.setenv("AGENT_OS_CHECKPOINT_STORE_ROOT", str(tmp_path))
    monkeypatch.setattr(mcp_server, "_github_target_entry_guard", lambda **_: None)
    result = mcp_server.plan_agent_os_continuation_tool(REPO, ISSUE, HANDOFF)
    if descriptor_issue == ISSUE:
        _assert_plan(result, HANDOFF)
    else:
        _assert_plan(result, None, ("handoff-lineage-not-proven",))


@pytest.mark.parametrize(
    "handoff",
    [
        "executor-handoff:" + "a" * 63,
        "executor-handoff:" + "g" * 64,
        "executor-handoff:" + "A" * 64,
        "wrong-prefix:" + "a" * 64,
        "executor-handoff:latest",
    ],
)
def test_plan_rejects_noncanonical_handoff_instead_of_guessing(handoff):
    with pytest.raises(ValueError, match="^handoff_id must be a canonical executor-handoff identity$"):
        plan_agent_os_continuation(repository=REPO, issue_number=ISSUE, canonical_handoff_id=handoff)


def _engineering():
    body = "## Acceptance criteria\n- [ ] producer implemented\n- [ ] consumer verified\n"
    digest = issue_body_digest(body)
    return {
        "repository": REPO,
        "issue_number": ISSUE,
        "canonical_issue_body": body,
        "current_issue_body_digest": digest,
        "branch_exists": True,
        "implementation_commit_count": 2,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{ISSUE}",
        "capable_route_available": True,
        "subordinate_writes_only": False,
        "satisfaction": {
            "repository": REPO,
            "issue_number": ISSUE,
            "issue_body_digest": digest,
            "status": "complete",
            "criteria": [
                {
                    "index": criterion.index,
                    "identity": criterion.identity,
                    "disposition": "satisfied",
                    "reason_code": "criterion-satisfied",
                    "evidence": ["current-pr-criterion-verdict"],
                }
                for criterion in parse_criteria_section(body)
            ],
        },
        "current_pr_head_sha": HEAD,
        "satisfaction_head_sha": HEAD,
        "validation_status": "passed",
        "validation_head_sha": HEAD,
        "independent_qa_required": True,
        "independent_qa_status": "passed",
        "independent_qa_head_sha": HEAD,
    }


def _live():
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": CONTRACT,
        "live_consumer_reachability_proven": True,
        "live_consumer_identity": IDENTITY,
        "live_consumer_evidence_source": "current-host-readback",
        "live_consumer_evidence_current": True,
        "live_consumer_evidence_kind": "live-consumer-observation",
        "live_consumer_observation_binding": f"observation-digest:live-consumer:{IDENTITY}:{ISSUE}",
    }


def _successor():
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": CONTRACT,
        "successor_issue_number": ISSUE + 1,
        "successor_current": True,
        "successor_owns_residual_live_acceptance": True,
    }


def _assert_completion(result, reasons, action, *, terminal=False, blocked=False):
    assert result["completion_admissible"] is terminal
    assert result["reason_codes"] == list(reasons)
    assert result["next_action"] == action
    assert result["agent_os_continuation"] == _payload(
        "" if terminal else action, reasons, terminal=terminal, blocked=blocked
    )


@pytest.mark.parametrize(
    ("extra", "reasons"),
    [({}, ENGINEERING), (_live(), (LIVE_OK, *ENGINEERING)),
     (_successor(), (SUCCESSOR_OK, *ENGINEERING))],
)
def test_facade_projects_exact_terminal_evidence(extra, reasons):
    result = classify_agent_os_mission_completion(**(_engineering() | extra))
    _assert_completion(result, reasons, "report-engineering-assignment-verified", terminal=True)


@pytest.mark.parametrize(
    ("missing", "reasons", "action"),
    [
        ("satisfaction", ("assignment-criterion-evidence-missing",),
         "reacquire-current-acceptance-evidence"),
        ("canonical_pr_readback_binding", ("canonical-pr-readback-not-proven",),
         "continue-same-lineage-on-capable-implementation-route"),
    ],
)
def test_facade_refuses_one_missing_binding(missing, reasons, action):
    values = _engineering()
    del values[missing]
    _assert_completion(classify_agent_os_mission_completion(**values), reasons, action)


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("live_consumer_requirement_source", None, "required-live-consumer-contract-source-not-proven"),
        ("live_consumer_requirement_source", f"issue-contract:#{ISSUE + 1}", "required-live-consumer-contract-source-not-proven"),
        ("live_consumer_reachability_proven", False, "required-live-consumer-reachability-not-proven"),
        ("live_consumer_identity", None, "required-live-consumer-identity-not-proven"),
        ("live_consumer_evidence_source", None, "required-live-consumer-evidence-source-not-proven"),
        ("live_consumer_evidence_current", False, "required-live-consumer-evidence-not-current"),
        ("live_consumer_evidence_kind", "repository-delivery", "required-live-consumer-evidence-not-live-observation"),
        ("live_consumer_observation_binding", None, "required-live-consumer-reachability-not-proven"),
        ("live_consumer_observation_binding", f"wrong:live-consumer:{IDENTITY}:{ISSUE}", "required-live-consumer-reachability-not-proven"),
        ("live_consumer_observation_binding", f"observation-digest:live-consumer:other-host:{ISSUE}", "required-live-consumer-reachability-not-proven"),
        ("live_consumer_observation_binding", f"observation-digest:live-consumer:{IDENTITY}:{ISSUE + 1}", "required-live-consumer-reachability-not-proven"),
        ("live_consumer_observation_binding", "reconcile-live-consumer-or-successor-evidence", "required-live-consumer-reachability-not-proven"),
    ],
)
def test_facade_live_consumer_refuses_each_incomplete_input(key, value, reason):
    result = classify_agent_os_mission_completion(**(_engineering() | _live() | {key: value}))
    _assert_completion(result, (reason,), "reconcile-live-consumer-or-successor-evidence")


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("successor_issue_number", None, "residual-live-successor-identity-not-proven"),
        ("successor_current", False, "residual-live-successor-currentness-not-proven"),
        ("successor_owns_residual_live_acceptance", False, "residual-live-successor-ownership-not-proven"),
    ],
)
def test_facade_successor_refusal_and_independent_direct_proof(key, value, reason):
    values = _engineering() | _successor() | {key: value}
    _assert_completion(
        classify_agent_os_mission_completion(**values),
        (reason,),
        "reconcile-live-consumer-or-successor-evidence",
    )
    _assert_completion(
        classify_agent_os_mission_completion(**(values | _live())),
        (LIVE_OK, *ENGINEERING),
        "report-engineering-assignment-verified",
        terminal=True,
    )


@pytest.mark.parametrize("direct", [{}, _live()])
def test_facade_self_successor_is_invalid_even_when_other_fields_are_current(direct):
    result = classify_agent_os_mission_completion(
        **(_engineering() | _successor() | direct | {"successor_issue_number": ISSUE})
    )
    _assert_completion(
        result,
        ("residual-live-successor-identity-not-proven",),
        "reconcile-live-consumer-or-successor-evidence",
    )


@pytest.mark.parametrize("issue", [0, -1])
def test_facade_rejects_nonpositive_successor(issue):
    with pytest.raises(ValueError, match="^successor_issue_number must be None or a positive built-in integer$"):
        classify_agent_os_mission_completion(**(_engineering() | _successor() | {"successor_issue_number": issue}))


def test_facade_explicit_pr_delivery_and_capability_blockers():
    values = _engineering() | {
        "draft_pr_exists": False,
        "canonical_pr_readback_verified": False,
        "canonical_pr_readback_binding": None,
        "implementation_pr_required": True,
        "subordinate_writes_only": True,
    }
    reasons = ("draft-pr-not-proven", "subordinate-write-is-not-parent-completion",
               "required-implementation-pr-not-proven")
    _assert_completion(
        classify_agent_os_mission_completion(**values),
        reasons,
        "continue-same-lineage-on-capable-implementation-route",
    )
    _assert_completion(
        classify_agent_os_mission_completion(**(values | {"capable_route_available": False})),
        reasons,
        "report-exact-patch-capability-blocker-without-completion-claim",
        blocked=True,
    )


def _failed_repair(**changes):
    return admit_agent_os_failed_repair(**({
        "activation_result": {
            "attempt_id": "attempt-1",
            "retry_reentry_outcome": "consumed",
            "selected_lesson_ids": [],
            "mutation_admissible": True,
        },
        "failed_repair_attempt_id": "attempt-1",
        "check_state": "red",
        "required_check_configuration_state": "current",
        "review_state": "clear",
        "branch_freshness": "current",
        "mergeability": "mergeable",
    } | changes))


def test_facade_failed_repair_projects_consumed_current_attempt():
    result = _failed_repair()
    assert result["mutation_admissible"] is True
    assert result["reason_codes"] == ["retry-lessons-and-diagnostics-converged"]
    assert result["agent_os_continuation"] == _payload(
        "continue-authorized-repair-mutation", ("retry-lessons-and-diagnostics-converged",)
    )


@pytest.mark.parametrize(
    ("changes", "reason", "action"),
    [
        ({"failed_repair_attempt_id": "attempt-2"}, "retry-outcome-bound-to-different-attempt",
         "reenter-ckr6-for-exact-failed-attempt"),
        ({"check_state": "green"}, "failed-check-not-proven", "reacquire-independent-diagnostics"),
        ({"review_state": "requested-changes"}, "review-state-blocking-or-unresolved",
         "resolve-or-reacquire-review-state"),
        ({"branch_freshness": "behind"}, "branch-freshness-blocking-or-unresolved",
         "route-branch-state-through-existing-refresh-conflict-owner"),
        ({"mergeability": "conflicting"}, "mergeability-conflict-signal",
         "route-branch-state-through-existing-refresh-conflict-owner"),
    ],
)
def test_facade_failed_repair_blocks_one_adverse_input(changes, reason, action):
    result = _failed_repair(**changes)
    assert result["mutation_admissible"] is False
    assert result["bounded_continuation_admitted"] is False
    assert result["next_action"] == action
    assert result["reason_codes"] == [reason]
    assert result["agent_os_continuation"] == _payload("", (reason,), blocked=True)


@pytest.mark.parametrize("ids", [[], ["63"]])
def test_selected_lesson_ids_do_not_override_failed_repair_refusal(ids):
    result = _failed_repair(activation_result={
        "attempt_id": "attempt-1",
        "retry_reentry_outcome": "consumed",
        "selected_lesson_ids": ids,
        "mutation_admissible": False,
    })
    assert result["selected_lesson_ids"] == tuple(ids)
    assert result["mutation_admissible"] is False
    assert result["bounded_continuation_admitted"] is False
    assert result["next_action"] == "reenter-ckr6-for-exact-failed-attempt"
    assert result["reason_codes"] == ["retry-specific-lessons-not-consumed"]
    assert result["agent_os_continuation"] == _payload(
        "", ("retry-specific-lessons-not-consumed",), blocked=True
    )


def _continuation(**changes):
    return classify_agent_os_continuation(**({
        "repository": REPO,
        "issue_number": ISSUE,
        "operation_id": "replace-exact-changelog",
        "surface_outcome": "selected-surface-unavailable",
        "approved_alternative_capability": "github-exact-blob-read",
        "branch": "agent/issue-2765",
        "pull_request": 1263,
        "target_identity_reacquired": True,
        "requires_exact_blob_identity": True,
        "exact_blob_identity_reacquired": True,
    } | changes))


@pytest.mark.parametrize(
    ("changes", "classification", "reason", "obligations", "proceeds"),
    [
        ({}, "capability-alternative-available", "alternative-capability-approved",
         ["reacquire-operation-bindings"], True),
        ({"target_identity_reacquired": False}, "currentness-or-identity-unproven",
         "target-identity-unproven", ["reacquire-exact-head", "reacquire-operation-bindings"], False),
        ({"exact_blob_identity_reacquired": False}, "currentness-or-identity-unproven",
         "exact-blob-identity-unproven", ["reacquire-exact-blob", "reacquire-operation-bindings"], False),
        ({"active_foreign_lease": True}, "authority-or-scope-boundary", "active-foreign-lease", [], False),
        ({"prior_effect": "ambiguous"}, "partial-effect-reconciliation-required", "prior-effect-ambiguous",
         ["read-back-canonical-state"], False),
    ],
)
def test_facade_classifies_full_absorbed_decision(changes, classification, reason, obligations, proceeds):
    result = _continuation(**changes)
    assert result["classification"] == classification
    assert result["reason_codes"] == [reason]
    assert result["obligations"] == sorted(LINEAGE_OBLIGATIONS + obligations)
    assert result["continue_automatically"] is proceeds
    assert result["mutation_permitted"] is proceeds
    assert result["alternative_capability"] == ("github-exact-blob-read" if proceeds else None)
    assert result["delegated_owner"] is None
    assert result["blocker"] is None
    assert result["clearing_condition"] is None
    assert result["lineage"] == {
        "repository": REPO, "issue_number": ISSUE, "branch": "agent/issue-2765",
        "pull_request": 1263, "checkpoint_id": None, "lease_id": None,
    }
    assert result["competing_lineage_created"] is False
    assert result["agent_os_continuation"] == _payload(
        "continue-with-approved-alternative" if proceeds else "discharge-continuation-obligations",
        (reason,),
    )


def test_facade_repeated_transition_does_not_create_cross_issue_state():
    result = _continuation(equivalent_transition_repeated=True)
    assert result["classification"] == "no-capable-authorized-route"
    assert result["reason_codes"] == ["equivalent-transition-repeated"]
    assert result["obligations"] == LINEAGE_OBLIGATIONS
    assert result["continue_automatically"] is False
    assert result["mutation_permitted"] is False
    assert result["delegated_owner"] == "#1200"
    assert result["lineage"]["issue_number"] == ISSUE
    assert result["agent_os_continuation"] == _payload(
        "halt-no-capable-authorized-route", ("equivalent-transition-repeated",), blocked=True
    )

    sibling = _continuation(issue_number=ISSUE + 1, branch="agent/issue-2766", pull_request=1264)
    assert sibling["lineage"]["issue_number"] == ISSUE + 1
    assert sibling["classification"] == "capability-alternative-available"
    assert sibling["reason_codes"] == ["alternative-capability-approved"]
    assert sibling["continue_automatically"] is True
    assert sibling["mutation_permitted"] is True
    assert sibling["agent_os_continuation"] == _payload(
        "continue-with-approved-alternative", ("alternative-capability-approved",)
    )


@pytest.mark.parametrize("domain", ["base-drift", "red-ci", "stale-gate"])
def test_adjacent_lifecycles_are_not_absorbed(domain):
    with pytest.raises(ValueError, match=rf"^{domain} lifecycle is owned by #\d+; #1237 post-selection continuation must not absorb it$"):
        _continuation(non_absorbed_domain=domain)
