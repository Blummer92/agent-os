"""Exact-head, isolated mutmut 3.10 campaigns for scoped CKR6 behaviors.

Runs are advisory. Mutant survivors are not evidence of safe code deletion.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

SERVICE = "08_Tooling/agent-os-execution-service"
PACKAGE = "agent_os_execution_service"
LANES = {
    "positive": {
        "module": PACKAGE + ".ckr6_card_evidence",
        "source": "src/" + PACKAGE + "/ckr6_card_evidence.py",
        "tests": [SERVICE + "/tests/test_ckr6_card_visual.py"],
        "functions": ["_original_notion_link"],
        "intent": "valid verified source references render correctly",
    },
    "negative": {
        "module": PACKAGE + ".ckr6_gate_revalidate",
        "source": "src/" + PACKAGE + "/ckr6_gate_revalidate.py",
        "tests": [SERVICE + "/tests/test_ckr6_gate_revalidate.py"],
        "functions": ["triggered", "select_run"],
        "intent": "untrusted and mismatched trigger or run evidence is refused",
    },
}




# Lesson-delivery stack, one entry per PR layer. Each layer names only the
# module(s) that PR introduces (the adapter contract rides #4394) and only
# that layer's tests, so a per-PR campaign runs on that PR's own branch
# where upper-layer modules do not exist yet. The cumulative
# "ckr6-lesson-delivery" campaign and the per-PR "ckr6-prNNNN" campaigns
# are both built from this one table, so they cannot drift apart.
# Coverage is exhaustive, not sampled: every top-level function and every
# class method (named "Class.method") of each layer module is partitioned
# across the positive/negative lanes exactly once -- no duplicates within
# a layer. Nested functions need no entry of their own: mutmut mutates
# them under the enclosing top-level function's name. Entry points such
# as main() are included even where the layer tests do not cover them
# yet; their survivors are intended signal for the next CI run, not a
# reason to drop the target. The harness test re-derives this partition
# from the module sources by AST, so a new function or method fails the
# test until it is assigned to a lane.
# Selector (#4398, agent_memory_context_manager) is a different package:
# campaign_targets requires the execution-service prefix and the scratch
# mirror copies only that package, so it needs a separate harness lane.
LESSON_DELIVERY_LAYERS = {
    4389: {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_delivery_canary": [
                    "stage_worker", "plain_worker_spawner",
                    "_audit_records", "_result_comment_id",
                ],
                PACKAGE + ".ckr6_worker_process": [
                    "sha256_bytes", "bounded_reason",
                    "stderr_evidence", "text_evidence",
                    "stage_gateway_worker", "parse_hints",
                    "gateway_records_since", "worker_reply", "worker_claim",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_delivery_canary.py",
                SERVICE + "/tests/test_ckr6_canary_failure_reports.py",
                SERVICE + "/tests/test_ckr6_worker_process.py",
                SERVICE + "/tests/test_ckr6_canary_exact.py",
            ],
            "intent": "canary staging, audit lookup and bounded text-free evidence are exact",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_delivery_canary": [
                    "preflight", "run_canary", "main",
                ],
                PACKAGE + ".ckr6_worker_process": ["kill_and_reap", "run_gateway_worker"],
                PACKAGE + ".ckr6_refused": ["Ckr6Refused.reason"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_delivery_canary.py",
                SERVICE + "/tests/test_ckr6_canary_failure_reports.py",
                SERVICE + "/tests/test_ckr6_worker_process.py",
                SERVICE + "/tests/test_ckr6_canary_exact.py",
            ],
            "intent": "preflight, refused or timed-out canary workers and CLI refusal never spawn or leak output",
        },
    },
    4393: {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_startup_caller": [
                    "build_metadata", "task_prompt_binding",
                    "stage_startup_worker", "_delivery_evidence",
                ],
            },
            "tests": [SERVICE + "/tests/test_ckr6_startup_caller.py"],
            "intent": "startup metadata, worker staging, task-derived prompt binding and verified delivery evidence are exact",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_startup_caller": ["run_startup", "main"],
            },
            "tests": [SERVICE + "/tests/test_ckr6_startup_caller.py"],
            "intent": "only a sufficient, audit-verified selection dispatches a worker, including via the CLI entry point",
        },
    },
    4394: {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_guidance_coding_session": [
                    "GuidanceSessionEvidence.as_dict", "_sha256_text",
                    "_selected_items", "selected_guidance_digest",
                    "compose_advisory_context", "advisory_content_digest",
                    "guidance_delivery_binding",
                ],
                PACKAGE + ".ckr6_text_normalize": ["fold_confusables"],
                PACKAGE + ".coding_worker_claude_adapter": [
                    "_diagnostic_id", "_provider_response_contract",
                    "_provider_payload",
                    "build_claude_coding_worker_invocation",
                    "_parse_result_payload",
                    "normalize_claude_coding_worker_result",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_guidance_coding_session.py",
                SERVICE + "/tests/test_coding_worker_claude_adapter.py",
                SERVICE + "/tests/test_coding_worker_result_contract.py",
            ],
            "intent": "delivered guidance binds into the launch prompt by exact digest, evidence serializes exactly, and real coder results parse and normalize",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_guidance_coding_session": [
                    "_normalized_for_delimiter_check",
                    "_contains_relay_forgery", "_output_is_empty",
                    "build_guidance_coding_session", "_within",
                    "check_result_scope",
                ],
                PACKAGE + ".ckr6_text_normalize": ["is_sha256_hex"],
                PACKAGE + ".coding_worker_claude_adapter": [
                    "_validate_result_field_spec", "_path_within",
                    "_scope_violations", "_failure_result",
                    "_outside_fence_has_result_object",
                    "_validate_result_payload_shape",
                    "_extract_provider_result",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_guidance_coding_session.py",
                SERVICE + "/tests/test_coding_worker_claude_adapter.py",
                SERVICE + "/tests/test_coding_worker_result_contract.py",
            ],
            "intent": "forged delimiters, empty output, malformed results, bad digests and out-of-scope changes never pass",
        },
    },
    4395: {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_applied_evidence": [
                    "AppliedEvidenceRecord.as_dict",
                    "qa_verdict_from_outcome", "build_applied_evidence",
                ],
            },
            "tests": [SERVICE + "/tests/test_ckr6_applied_evidence.py"],
            "intent": "a complete delivery-session-change-QA chain is proven, link by link",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_applied_evidence": [
                    "_normalized_producer", "_producer_is_self_attestation",
                    "_outcome_field", "_is_head",
                ],
            },
            "tests": [SERVICE + "/tests/test_ckr6_applied_evidence.py"],
            "intent": "self-attestation, malformed producers or heads, and broken or mismatched links never prove application",
        },
    },
    4397: {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_session_diagnostics": [
                    "ActionRecord.as_dict", "action_log_digest",
                    "CitationCheck.as_dict", "check_citations",
                    "ObligationVerdict.as_dict", "evaluate_obligation",
                    "log_defect_then_test_obligation",
                    "discover_then_use_obligation",
                    "DiagnosticRecord.as_dict", "summarize_behavior",
                    "_rate", "aggregate_lesson_feedback", "writer_guidance",
                ],
            },
            "tests": [SERVICE + "/tests/test_ckr6_session_diagnostics.py"],
            "intent": "obligations, citations, digests, summaries and writer feedback describe observed behavior exactly",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_session_diagnostics": [
                    "_normalized_target", "validate_action_log",
                    "check_files_inspected", "build_diagnostic_record",
                    "_feedback_id_list", "_normalize_feedback_record",
                ],
            },
            "tests": [SERVICE + "/tests/test_ckr6_session_diagnostics.py"],
            "intent": "malformed logs, diagnostic records and feedback records are refused, never read as clean",
        },
    },
}


def _lesson_delivery_campaign(pr_numbers):
    """Build one campaign (both lanes) from the named stack layers, in order."""
    campaign = {}
    for lane in ("positive", "negative"):
        targets = {}
        tests = []
        intents = []
        for pr_number in pr_numbers:
            layer = LESSON_DELIVERY_LAYERS[pr_number][lane]
            for module, functions in layer["targets"].items():
                targets.setdefault(module, []).extend(functions)
            for test in layer["tests"]:
                if test not in tests:
                    tests.append(test)
            intents.append(layer["intent"])
        campaign[lane] = {
            "targets": targets,
            "tests": tests,
            "intent": "; ".join(intents),
        }
    return campaign


_PR4379_TESTS = [
    SERVICE + "/tests/test_ckr6_autonomous_cli.py",
    SERVICE + "/tests/test_ckr6_autonomous_e2e.py",
]
_PR4379_EXTENDED_TESTS = _PR4379_TESTS + [
    SERVICE + "/tests/test_ckr6_autonomy_units.py",
    SERVICE + "/tests/test_ckr6_autonomous_wake.py",
    SERVICE + "/tests/test_ckr6_task_approval.py",
]
_PR4379_SERVICE = PACKAGE + ".ckr6_production.autonomous_service"
_PR4379_CLI = PACKAGE + ".ckr6_production.autonomous_cli"
PR4379_LANES = {
    "core": {
        "positive": (
            {_PR4379_SERVICE: ["Ckr6AutonomyService.register",
                               "Ckr6AutonomyService.reconcile_registered_pr"]},
            _PR4379_TESTS,
            "current owner approval registers once and advances through the existing reconciler",
        ),
        "negative": (
            {_PR4379_CLI: ["_reconcile_owner_intake"],
             _PR4379_SERVICE: ["Ckr6AutonomyService.reconcile_owner_intake"]},
            _PR4379_TESTS,
            "missing, revoked, malformed, stale or conflicting approvals fail closed",
        ),
    },
    "extended": {
        "positive": (
            {_PR4379_CLI: ["_reconcile_command"],
             _PR4379_SERVICE: ["Ckr6AutonomyService.reconcile",
                               "Ckr6AutonomyService._reconcile_target",
                               "Ckr6AutonomyService.assignment"]},
            _PR4379_EXTENDED_TESTS,
            "intake results and every durable sweep outcome are emitted with the exact exit code",
        ),
        "negative": (
            {_PR4379_SERVICE: ["Ckr6AutonomyService._approval", "_reason"],
             PACKAGE + ".ckr6_production.task_approval": [
                 "_open_record", "_require_approval_payload"]},
            _PR4379_EXTENDED_TESTS,
            "a missing, forged or malformed sealed approval is refused with its exact reason",
        ),
    },
}


def _pr4379_campaign(scope):
    """Both lanes of one PR #4379 scope, built from PR4379_LANES."""
    return {
        lane: {"targets": dict(targets), "tests": list(tests), "intent": intent}
        for lane, (targets, tests, intent) in PR4379_LANES[scope].items()
    }


# The existing manually dispatched pilot remains the default. Other campaigns
# configure behavior, not a copy of the mutation harness.
CAMPAIGNS = {
    "pilot": LANES,
    "ckr6-selection": {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": ["_public_selection_match", "build_projection"],
                PACKAGE + ".ckr6_github_bridge": ["_admission_card"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_card_visual.py",
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_v6_technical_ci.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_v7_selection_match.py",
            ],
            "replay_tests": [
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_v7_selection_match.py",
            ],
            "intent": "the signed v6 selection trace and presentation remain truthful",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": ["_validate_match_basis", "projection_is_current"],
                PACKAGE + ".ckr6_github_bridge": ["_selection_explanation"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_card_visual.py",
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_v6_technical_ci.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_v7_selection_match.py",
            ],
            "replay_tests": [
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_v7_selection_match.py",
            ],
            "intent": "malformed or stale signed source evidence remains untrusted",
        },
    },

    "ckr6-4351": {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": [
                    "render_public_guidance", "public_guidance_is_approved",
                ],
                PACKAGE + ".ckr6_application_review": ["review_lesson_application"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_public_notion_guidance.py",
                SERVICE + "/tests/test_ckr6_public_guidance_v8_compat.py",
                SERVICE + "/tests/test_ckr6_application_review.py",
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_v6_field_provenance.py",
            ],
            "intent": "approved lesson text renders accurately and correlated application evidence is never overstated",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": [
                    "public_guidance_approvals", "_validate_public_guidance",
                    "verify_source_projection",
                ],
                PACKAGE + ".ckr6_github_bridge": ["parse_ckr6_result_comment"],
                PACKAGE + ".ckr6_application_review": ["review_lesson_application"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_public_notion_guidance.py",
                SERVICE + "/tests/test_ckr6_public_guidance_v8_compat.py",
                SERVICE + "/tests/test_ckr6_application_review.py",
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_v6_field_provenance.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_result_parser_boundaries.py",
                SERVICE + "/tests/test_ckr6_v6_technical_ci.py",
                "tests/test_ckr7_receipt_read_binding.py",
            ],
            # The historical GitHub-workflow installation check expects a
            # regular sys.path. Mutmut replay intentionally loads mutants/src.
            # Exclude that ONE layout-only case, not the entire bridge suite.
            "replay_pytest_args": [
                "-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6",
            ],
            "intent": "unapproved/stale/tampered guidance and unverified application or QA remain blocked",
        },
    },

    "ckr6-4351-extended": {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": [
                    "_notion_source_link", "render_public_verification",
                    "render_locations", "build_projection",
                ],
                PACKAGE + ".ckr6_github_bridge": [
                    "_admission_card", "_card_result_body",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_public_notion_guidance.py",
                SERVICE + "/tests/test_ckr6_public_guidance_v8_compat.py",
                SERVICE + "/tests/test_ckr6_card_visual.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_v6_field_provenance.py",
                SERVICE + "/tests/test_ckr6_v7_selection_match.py",
                # Existing regressions that already pin these functions; the
                # extended lane previously omitted them, so their survivors
                # were a lane-membership artifact, not a missing behavior.
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_issue_scope_context.py",
                SERVICE + "/tests/test_ckr6_phase2_diagnostic_contracts.py",
                SERVICE + "/tests/test_ckr6_result_parser_boundaries.py",
                SERVICE + "/tests/test_ckr6_v6_technical_ci.py",
                SERVICE + "/tests/test_ckr6_extended_lane_contracts.py",
            ],
            "replay_pytest_args": [
                "-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6",
            ],
            "intent": "source reads, exact-head selection projection and v9 card presentation preserve positive behaviors",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_card_evidence": [
                    "_guidance_fields", "seal_source_projection", "validate_projection",
                ],
                PACKAGE + ".ckr6_github_bridge": ["_require_public_guidance_postback_approval"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_public_notion_guidance.py",
                SERVICE + "/tests/test_ckr6_public_guidance_v8_compat.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_v6_selection_evidence.py",
                SERVICE + "/tests/test_ckr6_v6_field_provenance.py",
                SERVICE + "/tests/test_ckr6_card_visual.py",
                SERVICE + "/tests/test_ckr6_phase2_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_p2_consolidation.py",
                SERVICE + "/tests/test_ckr6_issue_scope_context.py",
                SERVICE + "/tests/test_ckr6_phase2_diagnostic_contracts.py",
                SERVICE + "/tests/test_ckr6_p2_presentation_regressions.py",
                SERVICE + "/tests/test_ckr6_extended_lane_contracts.py",
                "tests/test_ckr7_receipt_read_binding.py",
            ],
            "replay_pytest_args": [
                "-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6",
            ],
            "intent": "field and selection validation, same-job MAC, and postback disclosure stay fail closed",
        },
    },
    # PR #4372 hosted-only smoke campaign. Reuse the canonical scratch,
    # instrumented-import, baseline, and survivor-reporting harness.
    "ckr6-4372": {
        "positive": {
            "targets": {
                PACKAGE + ".ckr6_application_review": [
                    "review_lesson_application", "gateway_delivery_state",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_application_lifecycle.py",
                SERVICE + "/tests/test_ckr6_application_review.py",
                SERVICE + "/tests/test_ckr6_gateway_delivery_state.py",
                SERVICE + "/tests/test_ckr6_provider_delivery_receipt.py",
                SERVICE + "/tests/test_ckr6_application_observation.py",
            ],
            "intent": "valid lifecycle and provider receipt evidence is classified without overstating causality",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_application_review": [
                    "_gateway_delivery_matches", "gateway_audit_delivery_inputs",
                ],
                PACKAGE + ".ckr6_application_observation": ["_receipt_bodies"],
                PACKAGE + ".ckr6_delivery_canary": ["_result_comment_id"],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_application_lifecycle.py",
                SERVICE + "/tests/test_ckr6_application_observation.py",
                SERVICE + "/tests/test_ckr6_delivery_canary.py",
                SERVICE + "/tests/test_ckr6_provider_delivery_receipt.py",
                SERVICE + "/tests/test_ckr6_gateway_delivery_state.py",
            ],
            "intent": "bad or conflicting evidence cannot impersonate verified provider receipt or application",
        },
    },

    # PR #4379 owner-approved task intake. The core lanes pin the code the
    # PR adds; the extended lanes pin the existing code the intake path
    # flows through (reconcile command, durable sweep, sealed-record read).
    "ckr6-pr4379": _pr4379_campaign("core"),
    "ckr6-pr4379-extended": _pr4379_campaign("extended"),

    # Cumulative lesson-delivery campaign: every stack layer at the top
    # head. Per-PR campaigns (ckr6-pr4389 etc.) are added below from the
    # same LESSON_DELIVERY_LAYERS table.
    "ckr6-lesson-delivery": _lesson_delivery_campaign(
        sorted(LESSON_DELIVERY_LAYERS)
    ),
}

# One campaign per stack PR, scoped to that PR's own layer so it runs on
# that PR's branch before upper layers exist.
for _pr_number in sorted(LESSON_DELIVERY_LAYERS):
    CAMPAIGNS[f"ckr6-pr{_pr_number}"] = _lesson_delivery_campaign([_pr_number])
del _pr_number

# PR #4409 is a follow-up, not a stack layer: it moves the worker
# staging, spawn/wait, reply parsing, hint parsing and audit lookup the
# canary and startup caller both duplicated into ckr6_worker_process.
# Its campaign mutates exactly what it touched in all three modules.
_STARTUP_FOLLOWUP_TESTS = [
    SERVICE + "/tests/test_ckr6_worker_process.py",
    SERVICE + "/tests/test_ckr6_startup_caller.py",
    SERVICE + "/tests/test_ckr6_delivery_canary.py",
    SERVICE + "/tests/test_ckr6_canary_failure_reports.py",
    SERVICE + "/tests/test_ckr6_canary_exact.py",
]
CAMPAIGNS["ckr6-pr4409"] = {
    "positive": {
        "targets": {
            PACKAGE + ".ckr6_worker_process": [
                "stage_gateway_worker", "parse_hints",
                "gateway_records_since", "worker_reply", "worker_claim",
            ],
            PACKAGE + ".ckr6_startup_caller": ["stage_startup_worker", "_delivery_evidence"],
            PACKAGE + ".ckr6_delivery_canary": ["stage_worker"],
        },
        "tests": list(_STARTUP_FOLLOWUP_TESTS),
        "intent": "shared worker staging, hint parsing, audit lookup and reply reading are exact for both callers",
    },
    "negative": {
        "targets": {
            PACKAGE + ".ckr6_worker_process": ["run_gateway_worker"],
            PACKAGE + ".ckr6_startup_caller": ["run_startup", "main"],
            PACKAGE + ".ckr6_delivery_canary": ["run_canary", "main"],
        },
        "tests": list(_STARTUP_FOLLOWUP_TESTS),
        "intent": "refused, timed-out or malformed workers never admit, through either caller or CLI",
    },
}

# PR #4441: protected-runtime startup admission gate and the verified
# complete-assessment no-match handoff into the existing CKR5 intake.
_PR4441_TESTS = [
    SERVICE + "/tests/test_ckr6_task_start.py",
    SERVICE + "/tests/test_ckr6_trusted_host.py",
    SERVICE + "/tests/test_ckr6_request_composer.py",
    SERVICE + "/tests/test_ckr6_connector_route_docs.py",
    SERVICE + "/tests/test_ckr6_learning_lifecycle.py",
    SERVICE + "/tests/test_ckr6_actions_prewrite.py",
    SERVICE + "/tests/test_ckr6_production_journal.py",
    SERVICE + "/tests/test_ckr6_producer_verification.py",
]
CAMPAIGNS["ckr6-pr4441"] = {
    "positive": {
        "targets": {
            PACKAGE + ".ckr6_task_start": ["_assessed_no_match", "_no_relevant_signal"],
            PACKAGE + ".ckr6_production.host": [
                "TrustedCoderHost.preflight_verdict", "TrustedCoderHost.spawn_worker",
            ],
            PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
        },
        "tests": list(_PR4441_TESTS),
        "intent": "an admitted start is GREEN, the prewrite receipt admits, a worker launches once, and only the canonical admitted no-match is recognized",
    },
    "negative": {
        "targets": {
            PACKAGE + ".ckr6_production.host": [
                "TrustedCoderHost._require_preflight", "TrustedCoderHost._verify_current", "TrustedCoderHost._record_learning",
                "TrustedCoderHost.spawn_worker",
            ],
            PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
            PACKAGE + ".ckr6_mutation_gate": ["recheck_mutation_boundary"],
            PACKAGE + ".ckr6_producer_verification": ["verify_producer"],
            PACKAGE + ".ckr6_production.journal": ["FileTaskRequestJournal.release_startup_worker"],
        },
        "tests": list(_PR4441_TESTS),
        "intent": "an unadmitted, superseded, timed-out or unlinked start is BLOCKED, a forged no-match never stages a gap, and a burned worker slot is never resurrected",
    },
}


def campaign_targets(config: dict) -> dict[str, list[str]]:
    """Normalize historical one-module lanes and new multi-module campaigns."""
    if "targets" in config:
        targets = config["targets"]
    else:
        targets = {config["module"]: config["functions"]}
    if not isinstance(targets, dict) or not targets or not all(
        isinstance(module, str) and module.startswith(PACKAGE + ".")
        and isinstance(functions, list) and functions
        and all(
            isinstance(fn, str)
            # A target is a top-level function ("name") or one class
            # method ("Class.method"); deeper qualnames are not mutated
            # under their own mutmut name.
            and 1 <= len(fn.split(".")) <= 2
            and all(part.isidentifier() for part in fn.split("."))
            for fn in functions
        )
        for module, functions in targets.items()
    ):
        raise ValueError("Invalid mutation target manifest")
    return targets


def module_source(module: str) -> str:
    return "src/" + module.replace(".", "/") + ".py"


def patterns(config: dict) -> list[str]:
    # Mutmut names top-level mutants "x_<fn>__mutmut_<n>" but method
    # mutants "xǁ<Class>ǁ<method>__mutmut_<n>" (verified in hosted
    # results artifacts, e.g. xǁAppliedEvidenceRecordǁas_dict).
    return [
        f"{module}.xǁ{name.replace('.', 'ǁ')}__mutmut_*"
        if "." in name else f"{module}.x_{name}__mutmut_*"
        for module, functions in campaign_targets(config).items()
        for name in functions
    ]


def classify_results(lines: list[str], targets: list[str]) -> tuple[dict, list[str]]:
    states = Counter()
    matched = set()
    findings = []
    seen = set()
    for line in lines:
        mutant, sep, status = line.strip().partition(": ")
        if not sep or "__mutmut_" not in mutant:
            continue
        if not any(fnmatchcase(mutant, pattern) for pattern in targets):
            continue
        if mutant in seen:
            raise ValueError("Campaign incomplete: duplicate target result")
        seen.add(mutant)
        if status not in {"killed", "survived"}:
            raise ValueError("Campaign incomplete: target results include an unverified state")
        matched.add(mutant.rsplit("__mutmut_", 1)[0])
        states[status] += 1
        if status == "survived":
            findings.append(mutant)
    # Method patterns ("...xǁClassǁmethod__mutmut_*") need no special
    # case: ǁ is not an fnmatch metacharacter, and stripping the
    # "__mutmut_*" suffix yields exactly the matched mutant prefix.
    missing = [p for p in targets if p.removesuffix("__mutmut_*") not in matched]
    if missing:
        raise ValueError(f"No mutants generated for configured targets: {missing}")
    if not states["killed"]:
        raise ValueError("Campaign has no real killed target mutant")
    return dict(states), findings


def inventory(path: Path) -> list[tuple[str, str, str]]:
    root = ET.parse(path).getroot()
    cases = []
    for case in root.iter("testcase"):
        status = ("skip" if case.find("skipped") is not None else
                  "fail" if case.find("failure") is not None else
                  "error" if case.find("error") is not None else "pass")
        cases.append((case.get("classname") or "", case.get("name") or "", status))
    return sorted(cases)


def verify_baselines(directory: Path) -> int:
    original = inventory(directory / "canonical.xml")
    isolated = inventory(directory / "isolated.xml")
    if not original or not any(status == "pass" for _, _, status in original):
        raise ValueError("No executing canonical tests")
    if original != isolated:
        raise ValueError("Canonical and isolated test identities/results differ")
    if any(status != "pass" for _, _, status in original):
        raise ValueError("Baseline did not pass cleanly")
    return len(original)


IMPORT_GUARD = '''"""Verify that tests import instrumented mutations, not the installed project."""
import importlib
import json
import os
from pathlib import Path
import pytest


def _instrumented(module, fn):
    if "." not in fn:
        return hasattr(module, "x_" + fn + "__mutmut_orig")
    # Method target "Class.method": mutmut names its mutants
    # xǁClassǁmethod__mutmut_<n>, but the __mutmut_orig trampoline may
    # live on the module under that full name or as an attribute of the
    # class itself. Accept either home (and the class-local spellings)
    # so the guard proves instrumentation without false-failing on
    # where mutmut chose to park the original; an uninstrumented module
    # has none of these names.
    cls_name, method = fn.split(".", 1)
    full = "xǁ" + cls_name + "ǁ" + method + "__mutmut_orig"
    if hasattr(module, full):
        return True
    cls = getattr(module, cls_name, None)
    return cls is not None and any(
        hasattr(cls, name)
        for name in (full, "xǁ" + method + "__mutmut_orig",
                     "x_" + method + "__mutmut_orig")
    )


def pytest_sessionstart(session):
    targets = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])
    for module_name, functions in targets.items():
        module = importlib.import_module(module_name)
        expected = Path(os.environ["SCRATCH"]) / "mutants" / (
            "src/" + module_name.replace(".", "/") + ".py")
        if Path(module.__file__).resolve() != expected.resolve():
            raise pytest.UsageError("Uninstrumented mutation import: " + module_name)
        if not all(_instrumented(module, fn) for fn in functions):
            raise pytest.UsageError("Missing mutation instrumentation: " + module_name)
'''


def prepare(lane: str, scratch: Path, evidence: Path, *, campaign: str = "pilot") -> None:
    config = dict(CAMPAIGNS[campaign][lane])
    config["campaign"] = campaign
    targets = campaign_targets(config)
    scratch = scratch.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    for module in targets:
        source = module_source(module)
        if not (scratch / source).is_file():
            raise ValueError("Missing mirrored source: " + source)
    for test in config["tests"]:
        if not (scratch / test).is_file():
            raise ValueError("Missing canonical test: " + test)
    project = scratch / "pyproject.toml"
    contents = project.read_text(encoding="utf-8")
    if "[tool.mutmut]" in contents:
        raise ValueError("Refusing to override existing mutmut config")
    extras = sorted(item.name for item in scratch.iterdir() if item.name != "src")
    contents += "\n[tool.mutmut]\n"
    contents += 'source_paths = ["src/"]\n'
    contents += "also_copy = " + json.dumps(extras) + "\n"
    contents += "only_mutate = " + json.dumps([module_source(m) for m in targets]) + "\n"
    contents += "pytest_add_cli_args_test_selection = " + json.dumps(config["tests"]) + "\n"
    contents += 'pytest_add_cli_args = ["-q", "-p", "qa_mutation_import_guard"]\n'
    contents += 'mutants_dir = "mutants"\n'
    if campaign in {"ckr6-selection", "ckr6-4351", "ckr6-4351-extended", "ckr6-lesson-delivery"} or campaign.startswith("ckr6-pr"):
        contents += 'process_isolation = "forkserver"\n'
        contents += 'forkserver_warmup = "none"\n'
        contents += 'max_stack_depth = 20\n'
    project.write_text(contents, encoding="utf-8")
    (scratch / "src/qa_mutation_import_guard.py").write_text(IMPORT_GUARD, encoding="utf-8")
    config["targets"] = targets
    for name, body in {
        "mutmut-pyproject.toml": contents,
        "selection.json": json.dumps(config, indent=2, sort_keys=True),
        "targets.txt": "\n".join(patterns(config)) + "\n",
        "tests.txt": "\n".join(config["tests"]) + "\n",
    }.items():
        (evidence / name).write_text(body, encoding="utf-8")


def report(directory: Path) -> None:
    config = json.loads((directory / "selection.json").read_text())
    output = subprocess.run(["mutmut", "results", "--all", "true"],
                            capture_output=True, text=True, check=True, timeout=60)
    (directory / "results.txt").write_text(output.stdout, encoding="utf-8")
    counts, findings = classify_results(output.stdout.splitlines(), patterns(config))
    subprocess.run(["mutmut", "export-cicd-stats"], check=True, timeout=60)
    stats = Path("mutants/mutmut-cicd-stats.json")
    if stats.is_file():
        (directory / "all-generated-stats.json").write_bytes(stats.read_bytes())
    result = {
        "head": os.environ.get("EXPECTED_HEAD"),
        "lane": os.environ.get("LANE"),
        "modules": sorted(campaign_targets(config)),
        "campaign": config.get("campaign", "pilot"),
        "intent": config["intent"],
        "reported_target_results": sum(counts.values()),
        "states": counts,
        "findings": findings,
    }
    (directory / "summary.json").write_text(json.dumps(result, sort_keys=True, indent=2))
    with (directory / "finding-diffs.txt").open("w", encoding="utf-8") as stream:
        # A first-100 truncation silently hid v9 guardrail mutations when
        # legacy parser wording mutants dominated the ordered result list.
        # Export every scoped survivor, with a bounded per-diff excerpt.
        for name in findings:
            try:
                delta = subprocess.run(["mutmut", "show", name], capture_output=True,
                                       text=True, check=True, timeout=10)
                stream.write("=== " + name + " ===\n" + delta.stdout[:1600] + "\n")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                stream.write("=== " + name + " ===\nDiff unavailable\n")
    location = os.environ.get("GITHUB_STEP_SUMMARY")
    if location:
        with Path(location).open("a", encoding="utf-8") as summary:
            summary.write(f"### {result['lane']} mutation campaign ({str(result['head'])[:12]})\n\n")
            summary.write(f"Target results: {result['reported_target_results']}; tool-reported kills: {counts.get('killed', 0)}; ")
            summary.write(f"survived: {counts.get('survived', 0)}.\n\n")
            summary.write("Mutmut may count a pytest internal error as a kill. These counts do not prove assertion-only kills.\n\n")
    print(json.dumps({k: v for k, v in result.items() if k != "findings"}, sort_keys=True))



REPLAY_GUARD = '''"""Replay must import only the disposable checked-out source."""
import importlib
import json
import os
from pathlib import Path
import pytest


def pytest_sessionstart(session):
    roots = [Path(path).resolve() for path in
             os.environ["QA_REPLAY_ROOTS"].split(os.pathsep)]
    for module in json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"]):
        loaded = importlib.import_module(module)
        suffix = Path(module.replace(".", "/") + ".py")
        if Path(loaded.__file__).resolve() not in [root / suffix for root in roots]:
            raise pytest.UsageError("Replay imported checkout outside scratch: " + module)
'''


def replay(directory: Path, scratch: Path) -> None:
    """Replay survivors independently in a scratch checkout; never patch GITHUB_WORKSPACE.

    A clean baseline is mandatory. Mutmut's tool-reported result is retained
    separately; a non-assertion pytest error is not an assertion kill.
    """
    config = json.loads((directory / "selection.json").read_text(encoding="utf-8"))
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    targets = campaign_targets(config)
    tests = config.get("replay_tests", config["tests"])
    replay_pytest_args = config.get("replay_pytest_args", ())
    if (type(replay_pytest_args) not in (list, tuple)
            or any(type(item) is not str for item in replay_pytest_args)):
        raise ValueError("Invalid replay pytest selection arguments")
    scratch = scratch.resolve()
    module_files = {name: scratch / module_source(name) for name in targets}
    service_files = {
        name: scratch / SERVICE / "src" / Path(module_source(name)).relative_to("src")
        for name in targets
    }
    originals = {name: path.read_bytes() for name, path in module_files.items()}
    service_originals = {name: path.read_bytes() for name, path in service_files.items()}
    guard = scratch / "src" / "qa_mutation_replay_guard.py"
    guard.write_text(REPLAY_GUARD, encoding="utf-8")
    env = dict(os.environ)
    env["QA_MUTMUT_TARGETS_JSON"] = json.dumps(targets)
    env["PYTHONPATH"] = os.pathsep.join((str(scratch / "src"), str(scratch)))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["QA_REPLAY_ROOTS"] = os.pathsep.join((
        str(scratch / "src"), str(scratch / SERVICE / "src"),
    ))
    command = ["python", "-B", "-m", "pytest", "-q", "-x",
               "-p", "qa_mutation_replay_guard", *replay_pytest_args, *tests]
    baseline = subprocess.run(command, cwd=scratch, env=env, capture_output=True,
                              text=True, timeout=180, check=False)
    if baseline.returncode != 0:
        raise ValueError("Disposable direct-replay baseline failed: " +
                         (baseline.stdout + baseline.stderr)[-1000:])
    results = []
    for mutant in summary["findings"]:
        try:
            applied = subprocess.run(["mutmut", "apply", mutant], cwd=scratch,
                                     capture_output=True, text=True, timeout=20, check=False)
            changed = [name for name, path in module_files.items()
                       if path.read_bytes() != originals[name]]
            if applied.returncode != 0 or not changed:
                results.append({"name": mutant, "status": "APPLY_NOT_VERIFIED"})
                continue
            for name in changed:
                service_files[name].write_bytes(module_files[name].read_bytes())
            run = subprocess.run(command, cwd=scratch, env={
                **env, "MUTANT_UNDER_TEST": mutant,
            }, capture_output=True, text=True, timeout=180, check=False)
            log = run.stdout + run.stderr
            if run.returncode == 0:
                status = "DIRECT_SURVIVED"
            elif "INTERNALERROR" in log or "UsageError" in log or "ImportError" in log:
                status = "REPLAY_INFRA_FAILURE"
            elif "AssertionError" in log or "FAILED " in log:
                status = "DIRECT_TEST_FAILURE"
            else:
                status = "DIRECT_NON_ASSERTION_FAILURE"
            results.append({"name": mutant, "status": status,
                            "exit_code": run.returncode, "output_tail": log[-1200:]})
        except subprocess.TimeoutExpired:
            results.append({"name": mutant, "status": "DIRECT_TIMEOUT"})
        finally:
            for name, content in originals.items():
                module_files[name].write_bytes(content)
            for name, content in service_originals.items():
                service_files[name].write_bytes(content)
    (directory / "direct-survivor-replay.json").write_text(json.dumps({
        "head": os.environ.get("EXPECTED_HEAD"), "campaign": config.get("campaign"),
        "lane": os.environ.get("LANE"), "results": results,
    }, indent=2, sort_keys=True), encoding="utf-8")
    if any(row["status"] in {"REPLAY_INFRA_FAILURE", "DIRECT_TIMEOUT",
                              "APPLY_NOT_VERIFIED", "DIRECT_NON_ASSERTION_FAILURE"}
           for row in results):
        raise ValueError("Replay incomplete: mutation activation or execution not verified")
    if results:
        raise ValueError(f"{len(results)} scoped survivors require behavioral triage")



def main() -> None:
    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(dest="command", required=True)
    first = commands.add_parser("prepare")
    first.add_argument("--lane", choices=sorted(LANES), required=True)
    first.add_argument("--campaign", choices=sorted(CAMPAIGNS), default="pilot")
    first.add_argument("--scratch", type=Path, required=True)
    first.add_argument("--evidence", type=Path, required=True)
    for name in ("verify-baselines", "report"):
        commands.add_parser(name).add_argument("--evidence", type=Path, required=True)
    rerun = commands.add_parser("replay")
    rerun.add_argument("--scratch", type=Path, required=True)
    rerun.add_argument("--evidence", type=Path, required=True)
    args = cli.parse_args()
    if args.command == "prepare":
        prepare(args.lane, args.scratch, args.evidence, campaign=args.campaign)
    elif args.command == "verify-baselines":
        print(f"Verified {verify_baselines(args.evidence)} canonical/isolated test cases")
    elif args.command == "report":
        report(args.evidence)
    else:
        replay(args.evidence, args.scratch)


if __name__ == "__main__":
    main()
