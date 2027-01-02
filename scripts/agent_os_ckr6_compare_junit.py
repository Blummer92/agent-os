"""Compare exact pytest JUnit identities for historical baseline vs candidate.

A historical failure is not a current regression; a novel error, missing
collected case, or fresh failure is. Does not mark baseline failures as fixed.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


# Exactly one independently observed parameter-contract migration (PR #4306).
# This mapping is not a wildcard: absent, renamed-to-something-else or failing
# replacements still block. Preserve exact JUnit identities for every other test.
REVIEWED_TEST_MIGRATIONS = {
    "08_Tooling.agent-os-execution-service.tests.test_ckr6_retrieval_diagnostics::"
    "test_incomplete_subreasons_are_finite_and_fail_closed[page-bound-page-bound-exceeded-5]":
    "08_Tooling.agent-os-execution-service.tests.test_ckr6_retrieval_diagnostics::"
    "test_incomplete_subreasons_are_finite_and_fail_closed[page-bound-page-bound-exceeded-32]",
}

# PR #4382 removed paths that had no production caller. The owner approved retiring these
# IDs on the condition that each replacement keeps the behavior and security coverage; the
# eight stop-reason formatting tests of the removed evaluator have no replacement.
_T = "08_Tooling.agent-os-execution-service.tests."
REVIEWED_TEST_MIGRATIONS.update({
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-event-already-staged]":
    _T + "test_ckr6_assignment_completion::test_recorded_learning_retires_the_assignment_whatever_the_publisher_does[learning-event-already-staged]",
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-existing-lesson-verified]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-existing-lesson-verified]",
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-publication-blocked]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-publication-blocked]",
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-publication-queued]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-publication-queued]",
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-publication-unconfirmed]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-publication-unconfirmed]",
    _T + "test_ckr6_assignment_completion::test_publisher_dispatch_outcome_never_blocks_terminal[learning-publication-verified]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-publication-verified]",
    _T + "test_ckr6_assignment_completion::test_verified_staged_lesson_decision_allows_governed_merge_handoff[learning-publication-queued]":
    _T + "test_ckr6_assignment_completion::test_a_publisher_outcome_is_never_evidence_that_learning_was_recorded[learning-publication-queued]",
    _T + "test_ckr6_authorized_head_contract::test_independent_gate_rejection_blocks":
    _T + "test_ckr6_autonomous_e2e::test_status_from_another_writer_does_not_count",
    _T + "test_ckr6_authorized_head_contract::test_legacy_admitted_infrastructure_fallback_is_not_complete":
    _T + "test_ckr6_autonomous_cycle::test_infrastructure_fallback_is_never_sealed_as_a_completed_evaluation",
    _T + "test_ckr6_authorized_head_contract::test_missing_actions_head_observation_is_not_event_proof":
    _T + "test_ckr6_mutation_gate::test_head_observation_without_run_fails_closed",
    _T + "test_ckr6_authorized_head_contract::test_new_pr_head_during_provider_read_blocks":
    _T + "test_ckr6_autonomous_cycle::test_grant_or_head_change_during_evaluation_seals_nothing[head-superseded]",
    _T + "test_ckr6_authorized_head_contract::test_no_request_before_active_original_grant":
    _T + "test_ckr6_autonomous_cycle::test_pre_retrieval_revocation_blocks_execution",
    _T + "test_ckr6_authorized_head_contract::test_provider_failure_is_finite_without_private_details":
    _T + "test_ckr6_autonomous_cycle::test_provider_failure_never_exposes_private_details[False]",
    _T + "test_ckr6_authorized_head_contract::test_revocation_during_evaluation_blocks_result":
    _T + "test_ckr6_autonomous_cycle::test_grant_or_head_change_during_evaluation_seals_nothing[grant-revoked]",
    _T + "test_ckr6_authorized_head_contract::test_same_grant_id_with_changed_issue_digest_blocks":
    _T + "test_ckr6_autonomous_cycle::test_grant_or_head_change_during_evaluation_seals_nothing[criteria-changed]",
    _T + "test_ckr6_authorized_head_contract::test_success_returns_evidence_not_merge_authority":
    _T + "test_ckr6_autonomous_cycle::test_direct_evaluator_reuses_existing_engine_without_comment",
    _T + "test_ckr6_authorized_head_integration::test_existing_host_and_real_gate_validate_a_then_b":
    _T + "test_ckr6_autonomous_e2e::test_one_owner_authorization_drives_a_then_b_with_zero_owner_ckr6_commands",
    _T + "test_ckr6_authorized_head_integration::test_revoked_grant_blocks_before_any_head_request":
    _T + "test_ckr6_autonomous_e2e::test_owner_revocation_stops_the_next_head",
    _T + "test_ckr6_authorized_head_integration::test_stale_head_refuses_before_post":
    _T + "test_ckr6_autonomous_e2e::test_protected_coding_refuses_stale_and_revoked_heads_without_claim",
    _T + "test_ckr6_guidance_gateway_pilot::test_configured_guidance_refuses_direct_launch_before_admission":
    _T + "test_ckr6_lesson_delivery_dispatch::test_sufficient_without_guidance_or_guided_port_never_claims_or_launches",
    _T + "test_ckr6_model_gateway::test_claude_launch_is_admitted_once_bound_to_the_exact_argv_and_is_session_start_only":
    _T + "test_ckr6_lesson_delivery_dispatch::test_manual_route_carries_verified_guidance_and_records_launch_binding",
    _T + "test_ckr6_model_gateway::test_claude_launch_is_denied_without_ckr6_admission_and_spawns_nothing":
    _T + "test_ckr6_lesson_delivery_dispatch::test_sufficient_without_guidance_or_guided_port_never_claims_or_launches",
    _T + "test_ckr6_model_gateway::test_claude_launch_receipt_is_scoped_to_launch_not_to_model_calls":
    _T + "test_ckr6_lesson_delivery_dispatch::test_manual_route_carries_verified_guidance_and_records_launch_binding",
    _T + "test_ckr6_model_gateway::test_unexpected_pre_dispatch_failure_is_terminal[gate_launch-_consume]":
    _T + "test_ckr6_model_gateway::test_unexpected_pre_dispatch_failure_is_terminal[invoke-_consume]",
    _T + "test_ckr6_task_approval::test_registered_session_is_not_itself_approval[<lambda>-intake-mismatch]":
    _T + "test_ckr6_autonomous_e2e::test_proposal_wider_than_owner_record_is_rejected",
    _T + "test_ckr6_task_approval::test_registered_session_is_not_itself_approval[<lambda>-missing]":
    _T + "test_ckr6_autonomous_e2e::test_registration_without_owner_record_is_rejected",
})
# #4539 (PR #4543) reverses one rule: a verified empty lesson search lets issue
# start continue even when the caller declared a lesson required. The owner asked
# for these five IDs to be recorded once their replacements were checked. Failed
# reads, partial or forged results and explicit requirements still block.
REVIEWED_TEST_MIGRATIONS.update({
    _T + "test_ckr6_fulfillment_ci::test_not_needed_without_complete_assessment_evidence_is_red[caller-material]":
    _T + "test_ckr6_fulfillment_ci::test_b2_verified_not_needed_passes_when_the_caller_declared_material",
    _T + "test_ckr6_materiality_vs_relevance::test_caller_asserted_material_without_relevant_lesson_blocks[rows0]":
    _T + "test_ckr6_materiality_vs_relevance::test_caller_asserted_material_without_relevant_lesson_continues[rows0]",
    _T + "test_ckr6_materiality_vs_relevance::test_caller_asserted_material_without_relevant_lesson_blocks[rows1]":
    _T + "test_ckr6_materiality_vs_relevance::test_caller_asserted_material_without_relevant_lesson_continues[rows1]",
    _T + "test_ckr6_result_consumption::test_4254_issue_start_not_needed_without_complete_assessment_never_admits[caller-material]":
    _T + "test_ckr6_result_consumption::test_4539_issue_start_verified_no_match_admits_caller_declared_material",
    _T + "test_ckr6_selection_basis::test_failure_and_empty_snapshot_have_identical_status_and_differ_only_in_basis":
    _T + "test_ckr6_selection_basis::test_failed_read_stays_blocked_while_a_completed_empty_search_admits",
})
# PR #4572: finite, verified file moves for the 85 tests from PR #4571.
# Names are read from concrete source functions, not invented or globbed.
def _autonomy_moves() -> dict[str, str]:
    import ast
    directory = (Path(__file__).resolve().parents[1] /
                 "08_Tooling/agent-os-execution-service/tests/ckr6_autonomy_cases")
    result = {}
    for family in ("lifecycle", "authorization", "producer", "recovery",
                   "scheduler", "completion"):
        tree = ast.parse((directory / (family + ".py")).read_text(encoding="utf-8"))
        tests = {n.name for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}
        exports = next((n.value for n in tree.body if isinstance(n, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == "__all__"
                                for t in n.targets)), None)
        if not isinstance(exports, (ast.List, ast.Tuple)):
            raise ValueError("autonomy-migration-exports-missing")
        names = [n.value for n in exports.elts
                 if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        if (len(names) != len(exports.elts) or len(names) != len(set(names))
                or set(names) != tests):
            raise ValueError("autonomy-migration-coverage-mismatch")
        for name in names:
            before = _T + "test_ckr6_autonomous_e2e::" + name
            if before in result:
                raise ValueError("autonomy-migration-duplicate")
            result[before] = _T + "test_ckr6_autonomy_" + family + "::" + name
    if len(result) != 85:
        raise ValueError("autonomy-migration-count-changed")
    return result


_AUTONOMY_MOVES = _autonomy_moves()
# Historic approved replacement IDs that used to point at the large module
# must point to the new actual collection locations.
REVIEWED_TEST_MIGRATIONS = {
    old: _AUTONOMY_MOVES.get(new, new)
    for old, new in REVIEWED_TEST_MIGRATIONS.items()
}

# PR #4573: the production-connection suite is split into focused files.
# Only source-declared, exact function names can migrate. Parametrized suffixes
# must still match and the replacement must be present and passing.
def _production_connection_moves() -> dict[str, str]:
    import ast
    source = (Path(__file__).resolve().parents[1] /
              "08_Tooling/agent-os-execution-service/tests/ckr6_production_connection_cases")
    moved: dict[str, str] = {}
    for family in ("worker", "publication", "qa", "lesson_selection",
                   "lesson_worker", "connection", "repair"):
        tree = ast.parse((source / (family + ".py")).read_text(encoding="utf-8"))
        definitions = {node.name for node in tree.body
                       if isinstance(node, ast.FunctionDef)
                       and node.name.startswith("test_")}
        exported = next((node.value for node in tree.body
                         if isinstance(node, ast.Assign)
                         and any(isinstance(t, ast.Name) and t.id == "__all__"
                                 for t in node.targets)), None)
        if not isinstance(exported, (ast.List, ast.Tuple)):
            raise ValueError("production-connection-migration-exports-missing")
        names = [node.value for node in exported.elts
                 if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        if len(names) != len(exported.elts) or len(names) != len(set(names)) or set(names) != definitions:
            raise ValueError("production-connection-migration-coverage-mismatch")
        for name in names:
            old = _T + "test_ckr6_production_connection::" + name
            if old in moved:
                raise ValueError("production-connection-migration-duplicate")
            module = "connection_runtime" if family == "connection" else family
            moved[old] = _T + "test_ckr6_production_" + module + "::" + name
    if len(moved) != 74:
        raise ValueError("production-connection-migration-test-count-changed")
    return moved


_PRODUCTION_CONNECTION_MOVES = _production_connection_moves()

# PR #4584: split three large test modules without retiring any test.
# Read only exact source-declared functions; old modules must not duplicate them.
def _focused_test_split_moves() -> dict[str, str]:
    import ast

    directory = (Path(__file__).resolve().parents[1] /
                 "08_Tooling/agent-os-execution-service/tests")
    splits = (
        ("test_ckr6_actions_hosted_writer",
         "test_ckr6_actions_hosted_writer_repair_contracts", 85),
        ("test_ckr6_assignment_completion",
         "test_ckr6_assignment_completion_terminal", 12),
        ("test_ckr6_chat_writer_retrieval",
         "test_ckr6_chat_writer_binding_contracts", 10),
    )
    moves: dict[str, str] = {}
    for original, moved, expected in splits:
        def tests_in(stem: str) -> list[str]:
            tree = ast.parse((directory / (stem + ".py")).read_text(encoding="utf-8"))
            return [node.name for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name.startswith("test_")]

        before, after = tests_in(original), tests_in(moved)
        if (len(after) != expected or len(set(after)) != expected
                or set(before).intersection(after)):
            raise ValueError("ckr6-split-test-identity-mismatch")
        for test in after:
            moves[_T + original + "::" + test] = _T + moved + "::" + test
    if len(moves) != 107:
        raise ValueError("ckr6-split-test-count-mismatch")
    return moves


_FOCUSED_SPLIT_MOVES = _focused_test_split_moves()
# Historic approved migrations may target a now-split module.
REVIEWED_TEST_MIGRATIONS = {
    old: _FOCUSED_SPLIT_MOVES.get(new, new)
    for old, new in REVIEWED_TEST_MIGRATIONS.items()
}

REVIEWED_TEST_RETIREMENTS = frozenset({
    _T + "test_ckr6_authorized_head_contract::test_keeps_typed_protected_source_stop_reason[False]",
    _T + "test_ckr6_authorized_head_contract::test_keeps_typed_protected_source_stop_reason[True]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[a:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-a:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[a:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-ckr6-head-evaluation-unavailable]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[coding-knowledge-selection-basis:no-relevant-signal-coding-knowledge-selection-basis:no-relevant-signal]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[provider: https://private.example/details-ckr6-head-evaluation-unavailable]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[provider::private-ckr6-head-evaluation-unavailable]",
    _T + "test_ckr6_authorized_head_contract::test_preserves_only_bounded_reason_tokens[provider:private\\n-ckr6-head-evaluation-unavailable]",
})


def identities(path: str) -> tuple[set[str], set[str], dict[str, str]]:
    root = ET.parse(path).getroot()
    collected: set[str] = set()
    failed: set[str] = set()
    detail: dict[str, str] = {}
    for case in root.iter("testcase"):
        identity = str(case.get("classname", "")) + "::" + str(case.get("name", ""))
        if identity in collected or identity == "::":
            raise ValueError("ambiguous-test-identity")
        collected.add(identity)
        problems = [element for element in case if element.tag in ("failure", "error")]
        if problems:
            failed.add(identity)
            detail[identity] = ",".join(element.tag for element in problems)
        elif case.find("skipped") is not None:
            detail[identity] = "skipped"
    if not collected:
        raise ValueError("no-collected-tests")
    return collected, failed, detail


def compare(baseline: str, candidate: str) -> dict[str, object]:
    b_collected, b_failed, _ = identities(baseline)
    c_collected, c_failed, c_detail = identities(candidate)
    c_passed = c_collected - c_detail.keys()
    # A test that disappeared may represent lost coverage, not a fix.
    # Apply only the exact, reviewed 5 -> 32 page-contract migration if its
    # replacement exists AND passes. All other identities remain strict.
    missing = b_collected - c_collected
    migrations = []
    for previous, replacement in REVIEWED_TEST_MIGRATIONS.items():
        if previous in missing and replacement in c_passed:
            missing.remove(previous)
            migrations.append({"baseline_test_id": previous, "candidate_test_id": replacement})
    # Exact source-name moves preserve parametrized IDs (e.g. [restart]).
    # Only a present, passing replacement of the same test is accepted.
    for previous, replacement in (*_AUTONOMY_MOVES.items(),
                                  *_PRODUCTION_CONNECTION_MOVES.items(),
                                  *_FOCUSED_SPLIT_MOVES.items()):
        for old_id in tuple(missing):
            if old_id != previous and not old_id.startswith(previous + "["):
                continue
            new_id = replacement + old_id[len(previous):]
            if new_id in c_passed:
                missing.remove(old_id)
                migrations.append({"baseline_test_id": old_id,
                                   "candidate_test_id": new_id})
    retirements = sorted(missing & REVIEWED_TEST_RETIREMENTS)
    missing -= REVIEWED_TEST_RETIREMENTS
    missing = sorted(missing)
    novel = sorted(c_failed - b_failed)
    common = sorted(c_failed & b_failed)
    resolved = sorted(b_failed - c_failed)
    return {
        "baseline_collected": len(b_collected),
        "candidate_collected": len(c_collected),
        "baseline_failures": sorted(b_failed),
        "candidate_failures": sorted(c_failed),
        "preexisting_failures": common,
        "resolved_failures": resolved,
        "new_failures": [{"test_id": item, "kind": c_detail[item]} for item in novel],
        "missing_baseline_tests": missing,
        "verified_test_migrations": migrations,
        "verified_test_retirements": retirements,
        "comparison_passed": not novel and not missing,
    }


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: compare_junit.py baseline.xml candidate.xml report.json")
    report = compare(sys.argv[1], sys.argv[2])
    Path(sys.argv[3]).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: (len(v) if isinstance(v, list) else v)
                      for k, v in report.items() if k != "baseline_failures" and k != "candidate_failures"},
                     sort_keys=True))
    return 0 if report["comparison_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
