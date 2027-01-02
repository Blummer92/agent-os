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
# Explicit alternate package allowed only for the synthetic PR-history campaign.
PR_HISTORY_MODULE = "agent_memory_context_manager.pr_history_index"
PR_HISTORY_ABLATION_MODULE = "agent_memory_context_manager.pr_history_synthetic_ablations"
PR_HISTORY_PHASE3_MODULE = "agent_memory_context_manager.pr_history_phase3"
PR_HISTORY_PHASE3_ADAPTER = "workflow_scheduler.adapters.github_readonly_adapter"
PR_HISTORY_SERVICE = "08_Tooling/agent-memory-context-manager"
PRODUCTION_SELECTOR_TESTS = (
    PR_HISTORY_SERVICE + "/tests/test_ckr2_applicability_evidence.py",
    PR_HISTORY_SERVICE + "/tests/test_ckr2_negation_hints.py",
    PR_HISTORY_SERVICE + "/tests/test_lesson_retrieval_orchestrator.py",
)
PR_HISTORY_SCHEDULER = "08_Tooling/workflow-scheduler"
LANES = {
    "positive": {
        "module": PACKAGE + ".ckr6_card_evidence",
        "source": "src/" + PACKAGE + "/ckr6_card_evidence.py",
        "tests": [SERVICE + "/tests/test_ckr6_card_visual.py"],
        "functions": ["_original_notion_link"],
        "intent": "valid verified source references render correctly",
    },
    "negative": {
        "module": PACKAGE + ".ckr6_mutation_gate",
        "source": "src/" + PACKAGE + "/ckr6_mutation_gate.py",
        "tests": [SERVICE + "/tests/test_ckr6_mutation_gate.py"],
        "functions": ["_trusted_boundary_requests", "evaluate_mutation_boundary"],
        "intent": "current request admission rejects untrusted, stale and wrong-head evidence",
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
                    "refused_admission_result",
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
    SERVICE + "/tests/test_ckr6_autonomy_lifecycle.py",
    SERVICE + "/tests/test_ckr6_autonomy_authorization.py",
    SERVICE + "/tests/test_ckr6_autonomy_producer.py",
    SERVICE + "/tests/test_ckr6_autonomy_recovery.py",
    SERVICE + "/tests/test_ckr6_autonomy_scheduler.py",
    SERVICE + "/tests/test_ckr6_autonomy_completion.py",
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


def _verified_two_lane_campaign(tests, positive, negative):
    """Both lanes of a verify-killed campaign sharing one test list.

    Each lane is a ``(targets, intent)`` pair; lane dicts keep the
    hand-written verify_killed/targets/tests/intent key order.
    """
    return {
        lane: {"verify_killed": True, "targets": targets,
               "tests": tests, "intent": intent}
        for lane, (targets, intent) in
        (("positive", positive), ("negative", negative))
    }


# PR #4467 mutation scope completeness (F6). Every top-level function and
# class method in these modules must be targeted by the ckr6-pr4467 lanes
# or appear here with a specific reason. The AST test in
# tests/quality_ci/test_mutmut_campaign.py enforces this, so a new
# function cannot silently escape the gate and a stale exclusion fails.
PR4467_SCOPE_MODULES = {
    PACKAGE + ".ckr6_private_ab_experiment":
        SERVICE + "/src/agent_os_execution_service/ckr6_private_ab_experiment.py",
    PACKAGE + ".ckr6_private_coder_delivery":
        SERVICE + "/src/agent_os_execution_service/ckr6_private_coder_delivery.py",
    PACKAGE + ".ckr6_agent_guidance_mcp":
        SERVICE + "/src/agent_os_execution_service/ckr6_agent_guidance_mcp.py",
    PACKAGE + ".ckr6_actions_protected_host":
        SERVICE + "/src/agent_os_execution_service/ckr6_actions_protected_host.py",
    PACKAGE + ".ckr6_private_github_handoff":
        SERVICE + "/src/agent_os_execution_service/ckr6_private_github_handoff.py",
    PACKAGE + ".ckr6_model_gateway.provider":
        SERVICE + "/src/agent_os_execution_service/ckr6_model_gateway/provider.py",
}
PR4467_MUTATION_EXCLUSIONS = {
    PACKAGE + ".ckr6_private_github_handoff": {
        "_canonical": "pre-existing at merge-base; gated by ckr6-pr4466 positive lane",
        "_digest": "pre-existing at merge-base; gated by ckr6-pr4466 positive lane",
        "private_path": "pre-existing at merge-base; gated by ckr6-pr4466 positive lane",
        "build_private_record": "pre-existing at merge-base; gated by ckr6-pr4466 positive lane",
        "_ReceiptReservation.__init__":
            "field initialization only; behavior gated via __enter__/commit/abort targets",
        "_ReceiptReservation.__exit__":
            "delegation to abort() on uncommitted reservation; abort is targeted",
        "_ReceiptReservation._close_parent":
            "fd cleanup helper; exercised by targeted commit/abort paths",
    },
    PACKAGE + ".ckr6_model_gateway.provider": {
        # Only __post_init__, __init__ credential/model checks and _json
        # changed in #4467 and all three are targeted. The rest of this
        # pre-existing module is unchanged by the PR.
        "ProviderError.reason": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend.__repr__": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._connection": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._headers": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._post": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._read_bounded": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend.complete": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend.complete_with_receipt":
            "unchanged by #4467; receipt boundary gated via delivery deliver_verified_guidance",
        "HttpProviderBackend._request_id": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._sent_prompt": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._anthropic_text": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._openai_text":
            "added by #4563 hosted writer; covered by focused provider tests, not #4467 scope",
        "HttpProviderBackend.stream": "unchanged by #4467 (pre-existing module)",
        "HttpProviderBackend._iter_stream": "unchanged by #4467 (pre-existing module)",
    },
}
SEMANTIC_PHASE5_SCOPE_MODULES = {
    "agent_memory_context_manager.semantic_discovery_shadow":
        "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/semantic_discovery_shadow.py",
    "agent_memory_context_manager.semantic_lesson_vectors":
        "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/semantic_lesson_vectors.py",
}


# The existing manually dispatched pilot remains the default. Other campaigns
# configure behavior, not a copy of the mutation harness.
CAMPAIGNS = {
    "pilot": LANES,
    "ckr6-pr4466": {
        "positive": {
            "targets": {PACKAGE + ".ckr6_private_github_handoff": [
                "_canonical", "_digest", "private_path", "build_private_record",
                "private_attestation_from_env",
            ]},
            "tests": [
                SERVICE + "/tests/test_ckr6_private_github_handoff.py",
                SERVICE + "/tests/test_ckr6_private_delivery_hardening.py",
            ],
            "intent": "exact selected guidance and request/result binding",
        },
        "negative": {
            "targets": {PACKAGE + ".ckr6_private_github_handoff": [
                "verify_private_record", "github_api", "publish_private_record", "main",
                "valid_credential", "strict_json_loads",
                "read_bounded_regular_file", "attestation_matches",
            ]},
            "tests": [
                SERVICE + "/tests/test_ckr6_private_github_handoff.py",
                SERVICE + "/tests/test_ckr6_private_delivery_hardening.py",
            ],
            "intent": "reject forged or public lesson disclosure and unsafe publication",
        },
    },
    # PR #4467: both lanes gate the added/modified private-to-Coder,
    # protected-host, MCP, AB-experiment and provider-boundary functions.
    # Scope completeness is machine-checked: every function in
    # PR4467_SCOPE_MODULES is either targeted below or listed in
    # PR4467_MUTATION_EXCLUSIONS with a reason (see
    # test_pr4467_mutation_scope_is_complete). No diagnostic exemptions:
    # every selected survivor is a CI failure, and verify_killed audits
    # every claimed kill through independent pytest XML.
    # PR #4478: every function in the new signed, owner-verified receipt
    # transport is assigned to exactly one positive/negative CI-only lane.
    # No private credentials, Notion reads or local VM mutation permitted.
    "ckr6-pr4478": {
        "positive": {
            "targets": {PACKAGE + ".ckr6_signed_receipt_transport": [
                "receipt_path", "signed_envelope",
                "publish_receipt", "download_receipt", "install_receipt",
            ]},
            "tests": [SERVICE + "/tests/test_ckr6_signed_receipt_transport.py"],
            "intent": "valid signed private receipt publication, authenticated download and secure installation",
        },
        "negative": {
            "targets": {PACKAGE + ".ckr6_signed_receipt_transport": [
                "_refuse", "_private_signer", "_public_verifier",
                "_validated_receipt", "verify_envelope", "_checked_private_repo",
                "verify_installed_receipt", "main",
            ]},
            "tests": [SERVICE + "/tests/test_ckr6_signed_receipt_transport.py"],
            "intent": "invalid signing material, forged receipts, wrong private repository, bad signature and CLI failures must refuse",
        },
    },
    "ckr6-pr4467": {
        "positive": {
            "verify_killed": True,
            "targets": {
                PACKAGE + ".ckr6_private_ab_experiment": ["prepare"],
                PACKAGE + ".ckr6_private_coder_delivery": [
                    "read_private_guidance_record", "deliver_verified_guidance",
                    "_dispatch_identity",
                ],
                PACKAGE + ".ckr6_agent_guidance_mcp": [
                    "read_verified_guidance_for_agent",
                ],
                PACKAGE + ".ckr6_private_github_handoff": [
                    "private_attestation_from_env",
                ],
                PACKAGE + ".ckr6_actions_protected_host": [
                    "_load_protected_host",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_private_ab_experiment.py",
                SERVICE + "/tests/test_ckr6_private_coder_delivery.py",
                SERVICE + "/tests/test_ckr6_private_coder_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_private_cli_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_private_positive_survivor_regressions.py",
                SERVICE + "/tests/test_ckr6_private_negative_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_agent_guidance_mcp.py",
                SERVICE + "/tests/test_ckr6_private_guided_worker_binding.py",
                SERVICE + "/tests/test_ckr6_actions_protected_host.py",
                SERVICE + "/tests/test_ckr6_scheduler_dispatch.py",
                SERVICE + "/tests/test_ckr6_private_delivery_hardening.py",
                SERVICE + "/tests/test_ckr6_private_github_handoff.py",
            ],
            "intent": "matched lesson experiment identity and verified private GitHub guidance reach the exact model receiving boundary",
        },
        "negative": {
            "verify_killed": True,
            "targets": {
                PACKAGE + ".ckr6_private_ab_experiment": [
                    "compare_observations", "main", "_read_json_file",
                    "_private_ref_valid", "_manifest_pair", "_project",
                    "_safe_output_dir", "_write_pair", "_rollback_pair",
                ],
                PACKAGE + ".ckr6_private_coder_delivery": [
                    "_refuse", "_json_response", "_pr_is_current_open_draft",
                    "_owner_request_envelope", "_owner_pr_reference_exact",
                    "_write_all", "resolve_verified_private_guidance",
                    "bind_private_guidance_to_coding_worker", "main",
                    "_open_dispatch_fence_dir", "_claim_dispatch_fence",
                ],
                PACKAGE + ".ckr6_agent_guidance_mcp": [
                    "_blocked", "retrieve_agent_os_verified_guidance_tool",
                    "register_verified_guidance_tool",
                ],
                PACKAGE + ".ckr6_actions_protected_host": [
                    "run_guarded_host", "_read_bounded_json",
                    "require_owner_installed", "_strict_input_json",
                    "_bindings_file_trusted", "load_owner_installed_module",
                    "require_owner_service_file", "load_owner_service_module",
                    "main",
                ],
                PACKAGE + ".ckr6_private_github_handoff": [
                    "valid_credential", "strict_json_loads",
                    "read_bounded_regular_file", "attestation_matches",
                    "verify_private_record", "github_api",
                    "publish_private_record", "main",
                    "_open_pinned_dir", "_attestation_from_receipt",
                    "private_attestation_from_file",
                    "private_attestation_from_host_config",
                    "_ReceiptReservation.__enter__",
                    "_ReceiptReservation.commit",
                    "_ReceiptReservation.abort",
                ],
                PACKAGE + ".ckr6_model_gateway.provider": [
                    "ProviderDelivery.__post_init__",
                    "HttpProviderBackend._json",
                    "HttpProviderBackend.__init__",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_private_ab_experiment.py",
                SERVICE + "/tests/test_ckr6_private_coder_delivery.py",
                SERVICE + "/tests/test_ckr6_private_coder_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_private_cli_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_private_negative_mutation_regressions.py",
                SERVICE + "/tests/test_ckr6_agent_guidance_mcp.py",
                SERVICE + "/tests/test_ckr6_private_guided_worker_binding.py",
                SERVICE + "/tests/test_ckr6_actions_protected_host.py",
                SERVICE + "/tests/test_ckr6_scheduler_dispatch.py",
                SERVICE + "/tests/test_ckr6_private_github_handoff.py",
                SERVICE + "/tests/test_ckr6_private_delivery_hardening.py",
            ],
            "intent": "stale or forged records, missing approval, invalid guidance and fake execution evidence fail closed before native Coder launches",
        },
    },
    # PR #4453: two real, all-survivors-gating mutation lanes, scoped to
    # the new observational read/verified PR-context implementation seams.
    # Do not add diagnostic (non-gating) mutants: every generated scoped
    # survivor must remain a blocking QA finding.
    "ckr6-pr4453": {
        "positive": {
            # The source-layout workflow test expects no temporary `mutants/`
            # directory. It runs in both canonical and isolated baselines;
            # only the disposable survivor-replay baseline excludes it.
            "replay_pytest_args": ["-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6"],
            # Unlike the historical survivor-only replay, audit EVERY claimed
            # kill through independent pytest XML, including infra/error checks.
            "verify_killed": True,
            "targets": {
                PACKAGE + ".ckr6_github_bridge": [
                    "retrieval_diagnostics_projection",
                    "_record_diagnostics",
                    "_execute_with_read_route",
                    "write_retrieval_diagnostics_summary",
                    "write_retrieval_diagnostics_artifact",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_retrieval_diagnostics.py",
                SERVICE + "/tests/test_ckr6_pr4453_mutation_boundaries.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_ckr6_selection_basis.py",
                SERVICE + "/tests/test_ckr6_issue_scope_context.py",
                SERVICE + "/tests/test_issue_start_structural_findings.py",
            ],
            "intent": "successful, insufficient and failed CKR6 reads report actual executor attempts only in bounded observational diagnostics",
        },
        "negative": {
            "targets": {
                PACKAGE + ".ckr6_github_bridge": [
                    "_exportable_retrieval_diagnostics",
                    "_verified_issue_start_pr_context",
                    "main",
                ],
                PACKAGE + ".ckr6_card_evidence": [
                    "build_issue_scope_projection",
                    "_changed_review_targets",
                    "_changed_definitions",
                ],
            },
            "tests": [
                SERVICE + "/tests/test_ckr6_retrieval_diagnostics.py",
                SERVICE + "/tests/test_ckr6_pr4453_mutation_boundaries.py",
                SERVICE + "/tests/test_ckr6_issue_scope_context.py",
                SERVICE + "/tests/test_ckr6_github_bridge.py",
                SERVICE + "/tests/test_issue_start_structural_findings.py",
                SERVICE + "/tests/test_ckr6_selection_basis.py",
            ],
            "replay_pytest_args": ["-k", "not test_workflow_installs_repository_local_agent_os_runtime_graph_before_ckr6"],
            "verify_killed": True,
            "intent": "malformed diagnostics, stale heads, incomplete compare evidence and mismatched PR scope fail closed",
        },
    },
    # Exhaustive partition of all ten top-level functions in PR #4454's new
    # offline-only index. Every mutant is gating; none is diagnostic-only.
    # PR #4458: phase-2 synthetic-only C-history ablations. All three new
    # top-level functions are mutated exactly once across the two gating
    # lanes. No diagnostic / non-gating targets or skips.
    # Phase 3 entire changed-production surface: 8 history functions and
    # the Scheduler default-off adapter method, partitioned without omissions.
    "pr-history-phase3": {
        "positive": {
            "targets": {PR_HISTORY_PHASE3_MODULE: [
                "_stage_digest", "stage_history_pages", "_merged_record",
                "collect_merged_pr_pages", "discover_history",
            ]},
            "tests": ["tests/quality_ci/test_pr_history_phase3_mutation.py",
                      "tests/quality_ci/test_pr_history_phase3_survivor_contract.py"],
            "intent": "bounded completed GitHub pages, idempotent incremental stages, exact path discovery and content-free advisory results",
        },
        "negative": {
            "targets": {
                PR_HISTORY_PHASE3_MODULE: [
                    "_identity", "_verified_stage", "collect_and_discover",
                ],
                PR_HISTORY_PHASE3_ADAPTER: ["GitHubReadOnlyAdapter._action_collect_pr_history"],
            },
            "tests": [
                "tests/quality_ci/test_pr_history_phase3_mutation.py",
                "tests/quality_ci/test_pr_history_phase3_adapter_mutation.py",
                "tests/quality_ci/test_pr_history_phase3_survivor_contract.py",
            ],
            "intent": "stale, malformed, incomplete, conflicting or tampered evidence and default-off adapter must never authorize or ingest",
        },
    },
    "pr-history-4458": {
        "positive": {
            "targets": {PR_HISTORY_ABLATION_MODULE: [
                "_one_arm", "evaluate_synthetic_history_ablations",
            ]},
            "tests": [
                "tests/quality_ci/test_pr_history_ablations_mutation.py",
            ],
            "intent": "C-path, C-symbol and C-full discovery-only results, determinism, digest receipts, bounded lead counts and ten shuffle parity",
        },
        "negative": {
            "targets": {PR_HISTORY_ABLATION_MODULE: [
                "_validate_case",
            ]},
            "tests": [
                "tests/quality_ci/test_pr_history_ablations_mutation.py",
            ],
            "intent": "stale heads, malformed or duplicate cases, unauthorized selection, hard-negative discovery without authority and unavailable index aborts",
        },
    },
    "pr-history-4454": {
        "positive": {
            "targets": {PR_HISTORY_MODULE: [
                "_canonical_record", "evidence_digest", "_terms",
                "build_synthetic_snapshot",
            ]},
            "tests": [
                "tests/quality_ci/test_pr_history_index_mutation.py",
            ],
            "intent": "valid synthetic snapshots, deterministic history indexing, positive exact path/symbol matches and bounded lexical discovery",
        },
        "negative": {
            "targets": {PR_HISTORY_MODULE: [
                "_path", "_links", "_validate", "_validate_head",
                "_regular_bytes", "probe_synthetic_snapshot",
            ]},
            "tests": [
                "tests/quality_ci/test_pr_history_index_mutation.py",
            ],
            "intent": "malformed or stale PR evidence, untrusted path, bogus digest and corrupt FTS5 snapshot remain unavailable or unscorable without an authoritative lead",
        },
    },
    # PR #4462 Phase 5 (now inside #4467, shadow-only): every function in
    # both semantic modules is gating -- completeness is machine-checked
    # by test_semantic_phase5_mutation_scope_is_complete. The adapter
    # test file loads both canonical semantic test suites unchanged.
    "semantic-phase5-shadow": {
        "positive": {
            "verify_killed": True,
            "targets": {
                "agent_memory_context_manager.semantic_discovery_shadow": [
                    "evaluate_synthetic_semantic_discovery", "_embed_vector",
                ],
                "agent_memory_context_manager.semantic_lesson_vectors": [
                    "find_real_lesson_vectors", "_document", "_batches",
                ],
            },
            "tests": ["tests/quality_ci/test_semantic_shadow_mutation.py"],
            "intent": "deterministic local synthetic semantic discovery and text-free unqualified ranking",
        },
        "negative": {
            "verify_killed": True,
            "targets": {
                "agent_memory_context_manager.semantic_discovery_shadow": [
                    "_validate_hint", "_vector",
                    "_validate_synthetic_identity",
                    "UnqualifiedSemanticLead.__post_init__",
                ],
                "agent_memory_context_manager.semantic_lesson_vectors": [
                    "RealLessonVectorLead.__post_init__", "_unit_vector",
                    "_strict_json", "LoopbackOllamaEmbeddings.__post_init__",
                    "LoopbackOllamaEmbeddings.__call__",
                    "_require_owner_approval",
                ],
            },
            "tests": ["tests/quality_ci/test_semantic_shadow_mutation.py"],
            "intent": "bad private-style hints, nonfinite vectors, duplicate fixtures and missing approval cannot become authoritative",
        },
    },
    # Opt-in production selection. Existing semantic-shadow jobs retain their
    # own inventory; this campaign is selected explicitly by the operator.
    "ckr6-production-selector": {
        "positive": {
            "verify_killed": True,
            "targets": {
                "agent_memory_context_manager.coding_knowledge_selection": [
                    "_evaluate_applicability_with_signals",
                ],
                "agent_memory_context_manager.lesson_retrieval_orchestrator": [
                    "orchestrate_lesson_retrieval",
                ],
            },
            "tests": [
                *PRODUCTION_SELECTOR_TESTS,
            ],
            "intent": "independently satisfied lesson conditions and bounded canonical retrieval",
        },
        "negative": {
            "verify_killed": True,
            "targets": {
                "agent_memory_context_manager.coding_knowledge_selection": [
                    "_hint_tokens", "_match_candidate",
                ],
                "agent_memory_context_manager.lesson_retrieval_orchestrator": [
                    "is_complete_assessment_not_needed",
                ],
                PACKAGE + ".issue_start_lesson_preflight": [
                    "resolve_issue_start_materiality", "activate_issue_start_lesson_preflight",
                ],
            },
            "tests": [
                *PRODUCTION_SELECTOR_TESTS,
                SERVICE + "/tests/test_issue_start_lesson_preflight.py",
            ],
            "intent": "excluded, incomplete or noncurrent evidence cannot clear issue-start admission",
        },
    },
    # Independent Astra QA: bounded owner criterion semantics versus canonical
    # producer run/attempt provenance. Narrow, separately reported CI lanes.
    "ckr6-criterion-boundary": {
        "positive": {
            "verify_killed": True,
            "targets": {PACKAGE + ".ckr6_production.autonomous_producer": [
                "_criterion_hint_groups",
            ]},
            "tests": [
                SERVICE + "/tests/test_ckr6_criterion_boundary_mutation.py",
            ],
            "intent": "owner-approved long criteria preserve positive and veto scope, or fail closed",
        },
        "negative": {
            "verify_killed": True,
            "targets": {"agent_memory_context_manager.coding_knowledge_selection": [
                "_hint_tokens",
            ]},
            "tests": [
                SERVICE + "/tests/test_ckr6_criterion_boundary_mutation.py",
                PR_HISTORY_SERVICE + "/tests/test_ckr2_negation_hints.py",
            ],
            "intent": "negation, quote, padding and clause segmentation cannot promote exclusions",
        },
    },
    "ckr6-receipt-provenance": {
        "positive": {
            "verify_killed": True,
            "targets": {PACKAGE + ".ckr6_producer_verification": [
                "verify_producer",
            ]},
            "tests": [
                SERVICE + "/tests/test_ckr6_producer_verification.py",
                "tests/test_agent_os_architecture_receipts.py",
            ],
            "intent": "exact canonical run and attempt alone prove posted result provenance",
        },
        "negative": {
            "verify_killed": True,
            "targets": {"scripts.agent_os_architecture_receipts": [
                "receipt_for_run",
            ]},
            "tests": [
                "tests/test_agent_os_architecture_receipts.py",
            ],
            "intent": "cross-run proof borrowing, malformed attestation and unsafe runtime receipts fail closed",
        },
    },
    # PR #4461 Phase 4: every new production function is a gating mutant.
    "ckr6-phase4-handoff": {
        "positive": {
            "verify_killed": True,
            "targets": {PACKAGE + ".coding_worker_handoff_budget": [
                "measure_native_argv",
            ]},
            "tests": [SERVICE + "/tests/test_coding_worker_handoff_budget.py",
                      SERVICE + "/tests/test_coding_worker_claude_scheduler_host.py"],
            "intent": "exact UTF-8 single-arg and cumulative argv budget, text-free prelaunch accounting",
        },
        "negative": {
            "verify_killed": True,
            "targets": {PACKAGE + ".coding_worker_handoff_budget": [
                "verify_guided_native_handoff",
            ]},
            "tests": [SERVICE + "/tests/test_coding_worker_handoff_budget.py",
                      SERVICE + "/tests/test_coding_worker_claude_scheduler_host.py"],
            "intent": "stale, malformed or substituted guided context can never pass native launch preflight",
        },
    },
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

# Draft PR #4491 — two bounded CKR2 agent-native protocol mutation lanes.
# These are real mutants of the new trust boundary; mutation success requires
# independent replay and full target inventory. Any timeout is incomplete.
# This does NOT qualify an external ChatGPT, Claude, Muse or Instinct host.
CAMPAIGNS["ckr2-agent-native"] = {
    "positive": {
        "verify_killed": True,
        "targets": {
            "agent_memory_context_manager.agent_native_lesson_relevance": [
                "_preview", "_ranking",
            ],
        },
        "tests": [
            PR_HISTORY_SERVICE + "/tests/test_agent_native_lesson_relevance.py",
        ],
        "intent": "complete source preview, canonical provenance and deterministic recall ordering",
    },
    "negative": {
        "verify_killed": True,
        "targets": {
            "agent_memory_context_manager.agent_native_lesson_relevance": [
                "_evidence_allowed",
            ],
            "agent_memory_context_manager.agent_native_session_adapter": [
                "AgentNativeLessonSession._verified_host",
            ],
        },
        "tests": [
            PR_HISTORY_SERVICE + "/tests/test_agent_native_lesson_relevance.py",
        ],
        "intent": "bad evidence, spoofed host and unsupported provider identities never admit",
    },
}

# PR #4519 lesson-challenge F1-F7 corrections. Narrow corrected-behavior
# functions only (not whole journal/writer files); lanes are disjoint.
_CHALLENGE_TESTS = [
    # Kill modules first: replay runs -x, so mutants fail fast.
    SERVICE + "/tests/test_ckr2_challenge_kill_neg.py",
    SERVICE + "/tests/test_ckr2_challenge_kill_pos.py",
    SERVICE + "/tests/test_ckr2_challenge_kill_pub.py",
    SERVICE + "/tests/test_ckr2_challenge_journal.py",
    SERVICE + "/tests/test_ckr2_challenge_revision.py",
    SERVICE + "/tests/test_ckr2_challenge_wiring.py",
    SERVICE + "/tests/test_ckr2_challenge_mutation_regressions.py",
    "tests/agent_os_notion_lessons_write/test_sanitize_receipt.py",
]
CAMPAIGNS["ckr6-pr4519"] = _verified_two_lane_campaign(
    _CHALLENGE_TESTS,
    positive=({
        PACKAGE + ".ckr6_production.journal": [
            "FileTaskRequestJournal.stage_lesson_challenges",
            "FileTaskRequestJournal.lesson_challenge_page",
            "FileTaskRequestJournal.claim_challenge_update_once",
        ],
        PACKAGE + ".ckr6_production.challenge_wiring": [
            "challenge_sink_from_env", "list_lesson_challenges",
            "dispatch_owner_comment",
        ],
        "scripts.agent_os_notion_lessons_write.challenge_revision": [
            "publish_approved_challenge", "_recorded_replay",
            "_reconcile_claimed", "_independent_client",
        ],
    }, "valid challenge stages atomically, is discoverable, publishes once, replays/reconciles read-only"),
    negative=({
        PACKAGE + ".ckr6_production.journal": [
            "FileTaskRequestJournal._challenge_entry",
            "FileTaskRequestJournal.release_challenge_update_claim",
        ],
        "scripts.agent_os_notion_lessons_write.challenge_revision": [
            "_owner_grant", "verify_review_comment", "_proposal_valid",
        ],
        "scripts.agent_os_notion_lessons_write.challenge_review_runner": [
            "main",
        ],
        "scripts.agent_os_notion_lessons_write.sanitize_receipt": [
            "_enum",
        ],
    }, "forged/expired/wrong-issue grants, unknown proposal keys, burned ambiguous claims and unknown reason codes fail closed"),
)
# PR #4541 causal-QA repair: challenge projection persistence and public
# validation. Changed functions only; both lanes gate. Registered after the
# ckr2-agent-native assignment, away from the pilot insertion point.
CAMPAIGNS["ckr6-pr4541"] = {
    "positive": {
        "verify_killed": True,
        "targets": {
            PACKAGE + ".ckr2_native_github_exchange": [
                "_public_challenges", "_publish_public",
            ],
        },
        "tests": [
            SERVICE + "/tests/test_ckr2_native_github_exchange.py",
        ],
        "intent": "valid challenges project with omission flagged and publication readback confirms the stored body",
    },
    "negative": {
        "verify_killed": True,
        "targets": {
            PACKAGE + ".ckr2_native_github_exchange": [
                "_public_challenge", "_valid_revision",
                "_valid_public_lessons", "_staged_pointers",
            ],
        },
        "tests": [
            SERVICE + "/tests/test_ckr2_native_github_exchange.py",
        ],
        "intent": "impossible challenge combinations are refused and prior verdicts spend the packet",
    },
}

# The split production-connection test modules are shared by both CI repair
# mutation lanes. Keep their selectors in one place as suites evolve.
_CKR6_PRODUCTION_CONNECTION_TESTS = [
    SERVICE + "/tests/test_ckr6_production_connection.py",
    SERVICE + "/tests/test_ckr6_production_worker.py",
    SERVICE + "/tests/test_ckr6_production_publication.py",
    SERVICE + "/tests/test_ckr6_production_qa.py",
    SERVICE + "/tests/test_ckr6_production_lesson_selection.py",
    SERVICE + "/tests/test_ckr6_production_lesson_worker.py",
    SERVICE + "/tests/test_ckr6_production_connection_runtime.py",
    SERVICE + "/tests/test_ckr6_production_repair.py",
]

# PR #4374 verified CI debugging re-entry. Registered here (not inline in its
# workflow) so the campaign stays runnable after merge and shares the harness
# tests. The two lanes have disjoint function targets.
CAMPAIGNS["ckr6-pr4374"] = {
    "positive": {
        "targets": {
            PACKAGE + ".ckr6_production.debugging": [
                "invocation_for_failure", "verify_debugging_failure"],
            PACKAGE + ".ckr6_scheduler_dispatch": ["bind_ci_repair_runner"],
            PACKAGE + ".ckr6_production.autonomous_service": [
                "bind_ci_debugging_callback"],
            PACKAGE + ".ckr6_scoped_publisher": ["published_output_matches"],
        },
        "tests": [
            SERVICE + "/tests/test_ckr6_debugging_reentry.py",
            SERVICE + "/tests/test_ckr6_scheduler_dispatch.py",
            *_CKR6_PRODUCTION_CONNECTION_TESTS,
            SERVICE + "/tests/test_ckr6_repair_publication.py",
        ],
        "intent": "valid verified CI failure yields bound Claude repair and independently verified settled publication evidence",
    },
    "negative": {
        "targets": {
            PACKAGE + ".ckr6_production.ci_failure_source": [
                "TrustedCIFailureSource._observe",
                "TrustedCIFailureSource.bind_publisher_reader"],
            PACKAGE + ".ckr6_production.debugging": [
                "VerifiedDebuggingFailure.validate"],
            PACKAGE + ".ckr6_production.journal": [
                "FileTaskRequestJournal.record_ci_repair_once",
                "FileTaskRequestJournal.read_ci_repair"],
            PACKAGE + ".ckr6_scoped_publisher": [
                "publish_verified_repair_result"],
        },
        "tests": [
            SERVICE + "/tests/test_ckr6_ci_failure_source.py",
            SERVICE + "/tests/test_ckr6_ci_attempt_binding_4374.py",
            SERVICE + "/tests/test_ckr6_debugging_reentry.py",
            *_CKR6_PRODUCTION_CONNECTION_TESTS,
            SERVICE + "/tests/test_ckr6_repair_publication.py",
        ],
        "intent": "stale, unapproved, wrong-run, replayed and unverified repair publication must fail closed",
    },
}

# PR #4564 hosted writer: the module no CI mutmut campaign covered (QA
# F52). Scoped to the guard/evidence functions the hosted-writer tests pin
# exactly; both lanes share that one test module.
CAMPAIGNS["ckr6-pr4564"] = {
    "positive": {
        "targets": {
            PACKAGE + ".ckr6_actions_hosted_writer": [
                "ci_failure_evidence", "ci_failure_context",
                "implementation_packet", "parse_claude_version",
                "supporting_cases_retrievable",
            ],
        },
        "tests": [
            SERVICE + "/tests/test_ckr6_actions_hosted_writer.py",
        ],
        "intent": "failing-check evidence (incl. cancelled/timed_out), repair packet, CLI version parsing and retrievable supporting cases are exact",
    },
    "negative": {
        "targets": {
            PACKAGE + ".ckr6_actions_hosted_writer": [
                "contains_secret", "redact_secrets",
                "patch_added_lines_contain_secret",
                "_require_trusted_event", "capture_patch",
                # QA #4564 C1/C2/H1 remediation: publish patch scope,
                # staged-tree truth, git child env, workspace git
                # sanitization, and lesson binding must fail closed.
                "parse_patch_scope", "parse_staged_raw", "_git_env",
                "_sanitize_workspace_git", "verify_lesson_binding",
            ],
        },
        "tests": [
            SERVICE + "/tests/test_ckr6_actions_hosted_writer.py",
        ],
        "intent": "secret-looking values are refused/redacted, untrusted events and out-of-scope or .github patch paths fail closed; tampered publish patches, staged-tree disagreement, secret-bearing git children, coder git config, and unbound lesson writes fail closed",
    },
}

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
# Focused "targets" are the corrected-behavior merge gate: zero focused
# survivors (report + replay) is required. "diagnostic_targets" are the
# broad whole-function campaigns retained from the 589b8aa3 run
# (spawn_worker, verify_producer): they are still mutated in CI and
# their survivors are reported, replayed and risk-classified in
# SURVIVOR-CLASSIFICATION.md and the mutation ledger, but they do not
# gate, because whole-function mutants in code this PR did not correct
# are not corrected-behavior evidence. Diagnostic survivors are NOT
# harmless: genuinely behavioral ones are retained findings requiring
# follow-up triage, never silently deleted.
# test_ckr6_prewrite_mutation_replay is deliberately NOT a lane test:
# it builds an exact-source mutant of prewrite_decision, which cannot
# admit under mutmut-instrumented source, so it breaks mutmut stats
# collection and fails both lanes before mutation (0ca8c12b evidence).
# It remains covered by focused QA and the full-suite baseline.
_PR4441_TESTS = [
    SERVICE + "/tests/test_ckr6_task_start.py",
    SERVICE + "/tests/test_ckr6_trusted_host.py",
    SERVICE + "/tests/test_ckr6_request_composer.py",
    SERVICE + "/tests/test_ckr6_connector_route_docs.py",
    SERVICE + "/tests/test_ckr6_learning_lifecycle.py",
    SERVICE + "/tests/test_ckr6_actions_prewrite.py",
    SERVICE + "/tests/test_ckr6_production_journal.py",
    SERVICE + "/tests/test_ckr6_producer_verification.py",
    SERVICE + "/tests/test_ckr6_mutation_gate.py",
]
CAMPAIGNS["ckr6-pr4441"] = {
    "positive": {
        "targets": {
            PACKAGE + ".ckr6_task_start": ["_assessed_no_match", "_no_relevant_signal"],
            PACKAGE + ".ckr6_production.host": ["TrustedCoderHost.preflight_verdict"],
            PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
            PACKAGE + ".ckr6_mutation_gate": ["recheck_mutation_boundary"],
            PACKAGE + ".ckr6_production.journal": ["FileTaskRequestJournal.release_startup_worker"],
        },
        "diagnostic_targets": {
            PACKAGE + ".ckr6_production.host": ["TrustedCoderHost.spawn_worker"],
        },
        "tests": list(_PR4441_TESTS),
        "intent": "focused gate: an admitted start is GREEN, the prewrite receipt admits after the final recheck, a released startup slot can launch once, and only the canonical admitted no-match is recognized; diagnostic spawn_worker survivors are classified, not gating",
    },
    "negative": {
        "targets": {
            PACKAGE + ".ckr6_production.host": [
                "TrustedCoderHost._require_preflight", "TrustedCoderHost._verify_current", "TrustedCoderHost._record_learning",
            ],
            PACKAGE + ".ckr6_actions_prewrite": ["prewrite_decision"],
            PACKAGE + ".ckr6_mutation_gate": ["recheck_mutation_boundary"],
            PACKAGE + ".ckr6_production.journal": ["FileTaskRequestJournal.release_startup_worker"],
        },
        "diagnostic_targets": {
            PACKAGE + ".ckr6_production.host": ["TrustedCoderHost.spawn_worker"],
            PACKAGE + ".ckr6_producer_verification": ["verify_producer"],
        },
        "tests": list(_PR4441_TESTS),
        "intent": "focused gate: an unadmitted, superseded, timed-out or unlinked start is BLOCKED, a forged no-match never stages a gap, the final recheck refuses a changed admission, and a burned worker slot is never resurrected; diagnostic spawn_worker/verify_producer survivors are classified, not gating",
    },
}


def _validate_target_manifest(targets: object, label: str) -> dict[str, list[str]]:
    if not isinstance(targets, dict) or not targets or not all(
        isinstance(module, str) and (
            module.startswith(PACKAGE + ".")
            or module in {PR_HISTORY_MODULE, PR_HISTORY_ABLATION_MODULE,
                          PR_HISTORY_PHASE3_MODULE, PR_HISTORY_PHASE3_ADAPTER,
                          "agent_memory_context_manager.semantic_discovery_shadow",
                          "agent_memory_context_manager.semantic_lesson_vectors",
                          "agent_memory_context_manager.coding_knowledge_selection",
                          "agent_memory_context_manager.lesson_retrieval_orchestrator",
                          "agent_memory_context_manager.repair_lesson_activation",
                          "agent_memory_context_manager.agent_native_lesson_relevance",
                          "agent_memory_context_manager.agent_native_session_adapter",
                          "scripts.agent_os_architecture_receipts",
                          "scripts.agent_os_notion_lessons_write.challenge_revision",
                          "scripts.agent_os_notion_lessons_write.challenge_review_runner",
                          "scripts.agent_os_notion_lessons_write.sanitize_receipt"}
        )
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
        raise ValueError(f"Invalid mutation {label} manifest")
    return targets


def campaign_targets(config: dict) -> dict[str, list[str]]:
    """Focused gating targets; normalize historical one-module lanes.

    A lane may also declare "diagnostic_targets": broad whole-function
    targets that are still mutated, reported and replayed in CI but do
    not gate (see diagnostic_targets). Validating them here means every
    consumer of the focused manifest also rejects an invalid or
    overlapping diagnostic manifest; lanes without diagnostic targets
    behave exactly as before.
    """
    if "targets" in config:
        targets = config["targets"]
    else:
        targets = {config["module"]: config["functions"]}
    targets = _validate_target_manifest(targets, "target")
    diagnostic_targets(config, focused=targets)
    return targets


def diagnostic_targets(
    config: dict, *, focused: dict[str, list[str]] | None = None,
) -> dict[str, list[str]]:
    """Broad non-gating targets, or {} when the lane declares none.

    Present-but-empty is an error (a silently dropped diagnostic
    campaign must not read as a clean lane), the manifest shape is
    validated exactly like the focused one, and a module+function may
    not be both focused and diagnostic: one mutant, one classification.
    """
    if "diagnostic_targets" not in config:
        return {}
    diagnostic = _validate_target_manifest(
        config["diagnostic_targets"], "diagnostic target")
    if focused is None:
        focused = _validate_target_manifest(
            config["targets"] if "targets" in config
            else {config["module"]: config["functions"]}, "target")
    overlap = sorted(
        f"{module}.{fn}"
        for module, functions in diagnostic.items()
        for fn in functions
        if fn in focused.get(module, [])
    )
    if overlap:
        raise ValueError(
            "Focused and diagnostic mutation targets overlap: "
            + ", ".join(overlap))
    return diagnostic


def all_campaign_targets(config: dict) -> dict[str, list[str]]:
    """Focused + diagnostic targets: everything mutated in the lane."""
    merged = {module: list(functions)
              for module, functions in campaign_targets(config).items()}
    for module, functions in diagnostic_targets(config).items():
        merged.setdefault(module, []).extend(functions)
    return merged


def module_source(module: str) -> str:
    """Map root scripts to their real source, not a shadow src/scripts copy."""
    relative = module.replace(".", "/") + ".py"
    return relative if module.startswith("scripts.") else "src/" + relative


def _target_patterns(targets: dict[str, list[str]]) -> list[str]:
    # Mutmut names top-level mutants "x_<fn>__mutmut_<n>" but method
    # mutants "xǁ<Class>ǁ<method>__mutmut_<n>" (verified in hosted
    # results artifacts, e.g. xǁAppliedEvidenceRecordǁas_dict).
    return [
        f"{module}.xǁ{name.replace('.', 'ǁ')}__mutmut_*"
        if "." in name else f"{module}.x_{name}__mutmut_*"
        for module, functions in targets.items()
        for name in functions
    ]


def patterns(config: dict) -> list[str]:
    """Focused gating mutant patterns (diagnostic targets excluded)."""
    return _target_patterns(campaign_targets(config))


def diagnostic_patterns(config: dict) -> list[str]:
    """Diagnostic (mutated, reported, non-gating) mutant patterns."""
    return _target_patterns(diagnostic_targets(config))


def all_patterns(config: dict) -> list[str]:
    """Every mutant pattern the lane runs: focused, then diagnostic."""
    return patterns(config) + diagnostic_patterns(config)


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


def verify_complete_mutant_inventory(lines: list[str], stats: dict) -> int:
    """Reject truncated/malformed mutmut results before reporting any gate."""
    generated = stats.get("total")
    if type(generated) is not int or generated <= 0:
        raise ValueError("Campaign incomplete: missing generated mutant count")
    known = {"killed", "survived", "not checked", "skipped", "suspicious",
             "timeout", "no tests", "segfault"}
    seen: set[str] = set()
    for line in lines:
        name, sep, status = line.strip().partition(": ")
        if not sep or "__mutmut_" not in name:
            raise ValueError("Campaign incomplete: malformed mutant inventory")
        if name in seen or status not in known:
            raise ValueError("Campaign incomplete: duplicate or unknown mutant result")
        seen.add(name)
    if len(seen) != generated:
        raise ValueError("Campaign incomplete: truncated generated mutant inventory")
    # Exported totals may include mutants not run in the focused lane.
    for state in ("killed", "survived", "no_tests", "skipped", "suspicious",
                  "timeout", "segfault"):
        value = stats.get(state, 0)
        if type(value) is not int or value < 0:
            raise ValueError("Campaign incomplete: invalid exported mutant counts")
    if sum(stats.get(k, 0) for k in ("killed", "survived", "no_tests",
                                   "skipped", "suspicious", "timeout", "segfault")) > generated:
        raise ValueError("Campaign incomplete: impossible exported mutant counts")
    return generated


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


# Diagnostic targets are baked in by prepare(): the workflow passes only
# the focused manifest via QA_MUTMUT_TARGETS_JSON, but diagnostic
# modules must prove instrumentation too, or their survivors could be
# an uninstrumented-import artifact instead of a coverage finding.
DIAGNOSTIC_TARGETS = {}


def pytest_sessionstart(session):
    targets = json.loads(os.environ["QA_MUTMUT_TARGETS_JSON"])
    for module_name, functions in DIAGNOSTIC_TARGETS.items():
        targets[module_name] = sorted(
            set(targets.get(module_name, [])) | set(functions))
    for module_name, functions in targets.items():
        module = importlib.import_module(module_name)
        source = module_name.replace(".", "/") + ".py"
        if not module_name.startswith("scripts."):
            source = "src/" + source
        expected = Path(os.environ["SCRATCH"]) / "mutants" / source
        if Path(module.__file__).resolve() != expected.resolve():
            raise pytest.UsageError(
                "Uninstrumented mutation import: " + module_name
                + " actual=" + str(Path(module.__file__).resolve())
                + " expected=" + str(expected.resolve()))
        if not all(_instrumented(module, fn) for fn in functions):
            raise pytest.UsageError("Missing mutation instrumentation: " + module_name)
'''


def prepare(lane: str, scratch: Path, evidence: Path, *, campaign: str = "pilot") -> None:
    config = dict(CAMPAIGNS[campaign][lane])
    config["campaign"] = campaign
    targets = campaign_targets(config)
    diagnostic = diagnostic_targets(config)
    # Focused and diagnostic targets are both mutated in CI; only the
    # gating classification differs (report/replay).
    mutated = all_campaign_targets(config)
    scratch = scratch.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    # Some workflows park the root scripts package under src/ in the
    # disposable scratch; restore the genuine root layout the harness
    # mutates so mirrored-source checks see the real package.
    nested_scripts = scratch / "src/scripts"
    root_scripts = scratch / "scripts"
    if any(m.startswith("scripts.") for m in mutated):
        # A disposable scratch never legitimately contains a symlinked
        # or duplicated scripts layout; refuse ambiguity instead of
        # guessing which tree mutmut would import. is_symlink() also
        # catches broken links, which exists() reports as absent.
        for layout in (root_scripts, nested_scripts):
            if layout.is_symlink():
                raise ValueError(
                    "Refusing symlinked scripts layout: "
                    + str(layout.relative_to(scratch)))
        if nested_scripts.is_dir() and root_scripts.exists():
            raise ValueError(
                "Ambiguous scripts layout: both scripts/ and "
                "src/scripts present")
        if nested_scripts.is_dir():
            nested_scripts.rename(root_scripts)
    for module in mutated:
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
    root_script_target = any(name.startswith("scripts.") for name in mutated)
    # Mutate the genuine root scripts package, never a src/scripts shadow.
    source_roots = ["src/"] + (["scripts/"] if root_script_target else [])
    copied_source_roots = {item.rstrip("/") for item in source_roots}
    extras = sorted(
        item.name for item in scratch.iterdir() if item.name not in copied_source_roots
    )
    contents += "\n[tool.mutmut]\n"
    contents += "source_paths = " + json.dumps(source_roots) + "\n"
    contents += "also_copy = " + json.dumps(extras) + "\n"
    contents += "only_mutate = " + json.dumps([module_source(m) for m in mutated]) + "\n"
    contents += "pytest_add_cli_args_test_selection = " + json.dumps(config["tests"]) + "\n"
    contents += 'pytest_add_cli_args = ["-q", "-p", "qa_mutation_import_guard"]\n'
    contents += 'mutants_dir = "mutants"\n'
    if campaign in {"pr-history-4454", "pr-history-4458", "pr-history-phase3", "semantic-phase5-shadow", "ckr6-receipt-provenance"}:
        # Synthetic-only CI diagnostics: print the actual pytest error if the
        # alternate package import guard or runner fails before mutations.
        contents += "debug = true\n"
    if campaign in {"ckr6-selection", "ckr6-4351", "ckr6-4351-extended", "ckr6-lesson-delivery"} or campaign.startswith("ckr6-pr"):
        contents += 'process_isolation = "forkserver"\n'
        contents += 'forkserver_warmup = "none"\n'
        contents += 'max_stack_depth = 20\n'
    project.write_text(contents, encoding="utf-8")
    guard = IMPORT_GUARD.replace(
        "DIAGNOSTIC_TARGETS = {}",
        "DIAGNOSTIC_TARGETS = " + json.dumps(diagnostic, sort_keys=True), 1)
    (scratch / "src/qa_mutation_import_guard.py").write_text(guard, encoding="utf-8")
    config["targets"] = targets
    if diagnostic:
        config["diagnostic_targets"] = diagnostic
    for name, body in {
        "mutmut-pyproject.toml": contents,
        "selection.json": json.dumps(config, indent=2, sort_keys=True),
        # Plain patterns only (the workflow feeds each line to mutmut):
        # focused first, then diagnostic; selection.json carries the
        # focused/diagnostic classification of each pattern.
        "targets.txt": "\n".join(all_patterns(config)) + "\n",
        "tests.txt": "\n".join(config["tests"]) + "\n",
    }.items():
        (evidence / name).write_text(body, encoding="utf-8")


DIAGNOSTIC_CLASSIFICATION_NOTE = (
    "states/findings/reported_target_results are the focused "
    "corrected-behavior gate; diagnostic_states/diagnostic_findings are "
    "broad whole-function targets still mutated in CI, reported and "
    "replayed but not gating. Diagnostic survivors are retained "
    "findings for risk classification and follow-up triage (see "
    "SURVIVOR-CLASSIFICATION.md / mutation ledger), not harmless and "
    "not silently deleted."
)


def _sectioned_results(lines: list[str], config: dict) -> str:
    """results.txt body: raw mutmut output, sectioned when diagnostic.

    Without diagnostic targets the raw output is preserved verbatim.
    With them, each result line is kept verbatim under a focused /
    diagnostic / other-generated header so the classification of every
    scoped mutant is parseable from the artifact alone.
    """
    diagnostic = diagnostic_patterns(config)
    if not diagnostic:
        return "\n".join(lines) + ("\n" if lines else "")
    focused = patterns(config)
    sections: dict[str, list[str]] = {"focused": [], "diagnostic": [], "other": []}
    for line in lines:
        mutant = line.strip().partition(": ")[0]
        scope = ("focused" if any(fnmatchcase(mutant, p) for p in focused)
                 else "diagnostic" if any(fnmatchcase(mutant, p) for p in diagnostic)
                 else "other")
        sections[scope].append(line)
    return "".join(
        f"# {scope} targets\n" + "".join(line + "\n" for line in sections[scope])
        for scope in ("focused", "diagnostic", "other")
    )


def capture_mutation_triage(directory: Path, lines: list[str], config: dict) -> None:
    """Retain complete survivor evidence even when the strict gate refuses.

    This is diagnostic only. It cannot turn timeouts, skips or survivors into
    kills and does not publish a passing summary for an incomplete campaign.
    """
    focused = patterns(config)
    diagnostic = diagnostic_patterns(config)
    triage: dict[str, list] = {
        "focused_survivors": [], "diagnostic_survivors": [], "unverified": [],
    }
    scoped_survivors: list[tuple[str, str]] = []
    for line in lines:
        mutant, sep, status = line.strip().partition(": ")
        if not sep or "__mutmut_" not in mutant:
            continue
        scope = ("focused" if any(fnmatchcase(mutant, p) for p in focused)
                 else "diagnostic" if any(fnmatchcase(mutant, p) for p in diagnostic)
                 else None)
        if scope is None:
            continue
        if status == "survived":
            triage[f"{scope}_survivors"].append(mutant)
            scoped_survivors.append((scope, mutant))
        elif status != "killed":
            triage["unverified"].append({
                "scope": scope, "mutant": mutant, "state": status,
            })
    (directory / "mutation-triage.json").write_text(
        json.dumps(triage, sort_keys=True, indent=2), encoding="utf-8")
    with (directory / "finding-diffs.txt").open("w", encoding="utf-8") as stream:
        # Export every scoped survivor, not a first-100 sample. Preserve
        # diagnostic/focused labels exactly as in the complete report.
        for scope, name in scoped_survivors:
            header = (f"=== {scope}: {name} ===\n" if diagnostic
                      else f"=== {name} ===\n")
            try:
                delta = subprocess.run(["mutmut", "show", name], capture_output=True,
                                       text=True, check=True, timeout=10)
                stream.write(header + delta.stdout[:1600] + "\n")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                stream.write(header + "Diff unavailable\n")


def report(directory: Path) -> None:
    config = json.loads((directory / "selection.json").read_text())
    output = subprocess.run(["mutmut", "results", "--all", "true"],
                            capture_output=True, text=True, check=True, timeout=60)
    (directory / "results.txt").write_text(
        _sectioned_results(output.stdout.splitlines(), config)
        if diagnostic_targets(config) else output.stdout,
        encoding="utf-8")
    capture_mutation_triage(directory, output.stdout.splitlines(), config)
    counts, findings = classify_results(output.stdout.splitlines(), patterns(config))
    diagnostic = diagnostic_targets(config)
    # Diagnostic classification fails closed on the same terms as the
    # focused one (missing mutants, unverified states, zero kills):
    # a diagnostic campaign that silently produced nothing must not
    # read as a clean lane. Only survivor gating differs (replay).
    diagnostic_counts, diagnostic_findings = (
        classify_results(output.stdout.splitlines(), diagnostic_patterns(config))
        if diagnostic else ({}, []))
    subprocess.run(["mutmut", "export-cicd-stats"], check=True, timeout=60)
    stats = Path("mutants/mutmut-cicd-stats.json")
    if not stats.is_file():
        raise ValueError("Campaign incomplete: missing generated mutant statistics")
    generated_count = verify_complete_mutant_inventory(
        output.stdout.splitlines(), json.loads(stats.read_text(encoding="utf-8")))
    (directory / "all-generated-stats.json").write_bytes(stats.read_bytes())
    result = {
        "head": os.environ.get("EXPECTED_HEAD"),
        "lane": os.environ.get("LANE"),
        "modules": sorted(campaign_targets(config)),
        "campaign": config.get("campaign", "pilot"),
        "intent": config["intent"],
        "reported_target_results": sum(counts.values()),
        "generated_mutant_inventory": generated_count,
        "states": counts,
        "findings": findings,
        # Do not advertise the replay-baseline layout exclusion as no exclusions.
        "replay_pytest_args": config.get("replay_pytest_args", []),
        "kill_replay_required": config.get("verify_killed", False),
    }
    if diagnostic:
        result.update({
            "diagnostic_modules": sorted(diagnostic),
            "diagnostic_reported_target_results": sum(diagnostic_counts.values()),
            "diagnostic_states": diagnostic_counts,
            "diagnostic_findings": diagnostic_findings,
            "classification": DIAGNOSTIC_CLASSIFICATION_NOTE,
        })
    (directory / "summary.json").write_text(json.dumps(result, sort_keys=True, indent=2))
    location = os.environ.get("GITHUB_STEP_SUMMARY")
    if location:
        with Path(location).open("a", encoding="utf-8") as summary:
            summary.write(f"### {result['lane']} mutation campaign ({str(result['head'])[:12]})\n\n")
            summary.write(f"Target results: {result['reported_target_results']}; tool-reported kills: {counts.get('killed', 0)}; ")
            summary.write(f"survived: {counts.get('survived', 0)}.\n\n")
            if diagnostic:
                summary.write(
                    f"Diagnostic (non-gating, classified) results: "
                    f"{result['diagnostic_reported_target_results']}; "
                    f"tool-reported kills: {diagnostic_counts.get('killed', 0)}; "
                    f"survived: {diagnostic_counts.get('survived', 0)}.\n\n")
            summary.write("Mutmut may count a pytest internal error as a kill. These counts do not prove assertion-only kills.\n\n")
    print(json.dumps(
        {k: v for k, v in result.items()
         if k not in {"findings", "diagnostic_findings"}}, sort_keys=True))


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


def _classify_direct_pytest(returncode: int, log: str, junit: Path) -> str:
    """Only a pytest test FAILURE is an independently confirmed kill.

    Exit 1 alone is not proof: internal errors, collection/import errors and
    infrastructure crashes can also yield a nonzero mutmut outcome. Always
    inspect machine-readable JUnit; fail closed on missing/invalid XML.
    """
    if returncode == 0:
        return "DIRECT_SURVIVED"
    if any(word in log for word in ("INTERNALERROR", "UsageError", "ImportError")):
        return "REPLAY_INFRA_FAILURE"
    try:
        cases = inventory(junit)
    except (OSError, ET.ParseError, ValueError):
        return "REPLAY_INFRA_FAILURE"
    states = Counter(status for _, _, status in cases)
    if returncode == 1 and states["fail"] > 0 and states["error"] == 0:
        return "DIRECT_TEST_FAILURE"
    if states["error"] or not cases:
        return "REPLAY_INFRA_FAILURE"
    return "DIRECT_NON_ASSERTION_FAILURE"


def replay(directory: Path, scratch: Path) -> None:
    """Replay survivors independently in a scratch checkout; never patch GITHUB_WORKSPACE.

    A clean baseline is mandatory. Mutmut's tool-reported result is retained
    separately; PR #4453 independently replays every claimed kill and blocks
    on internal errors, non-assertion outcomes and incomplete replay.

    Only focused survivors gate: any focused result (or unverified
    focused replay) raises exactly as before. Diagnostic survivors are
    replayed and recorded with their scope, but never raise -- they are
    retained, risk-classified findings, not a merge gate and not
    harmless. Without diagnostic targets this is unchanged.
    """
    config = json.loads((directory / "selection.json").read_text(encoding="utf-8"))
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    diagnostic = diagnostic_targets(config)
    # Diagnostic mutants live in diagnostic modules too: apply/restore
    # and the import guard must cover every mutated module, or a
    # diagnostic-only module would read as APPLY_NOT_VERIFIED.
    targets = all_campaign_targets(config)
    tests = config.get("replay_tests", config["tests"])
    replay_pytest_args = config.get("replay_pytest_args", ())
    if (type(replay_pytest_args) not in (list, tuple)
            or any(type(item) is not str for item in replay_pytest_args)):
        raise ValueError("Invalid replay pytest selection arguments")
    scratch = scratch.resolve()
    module_files = {name: scratch / module_source(name) for name in targets}
    service_files = {
        name: (scratch / module_source(name) if name.startswith("scripts.") else
               scratch / (
                   PR_HISTORY_SERVICE if name.startswith("agent_memory_context_manager.")
                   else PR_HISTORY_SCHEDULER if name.startswith("workflow_scheduler.")
                   else SERVICE
               ) / "src" / Path(module_source(name)).relative_to("src"))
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
    replay_roots = [
        str(scratch / "src"), str(scratch / SERVICE / "src"),
        str(scratch / PR_HISTORY_SERVICE / "src"),
        str(scratch / PR_HISTORY_SCHEDULER / "src"),
    ]
    if any(name.startswith("scripts.") for name in targets):
        # Only this new campaign allows the root scripts source path.
        replay_roots.insert(0, str(scratch))
    env["QA_REPLAY_ROOTS"] = os.pathsep.join(replay_roots)
    command = ["python", "-B", "-m", "pytest", "-q", "-x",
               "-p", "qa_mutation_replay_guard", *replay_pytest_args, *tests]
    baseline = subprocess.run(command, cwd=scratch, env=env, capture_output=True,
                              text=True, timeout=180, check=False)
    if baseline.returncode != 0:
        raise ValueError("Disposable direct-replay baseline failed: " +
                         (baseline.stdout + baseline.stderr)[-1000:])
    results = []
    scoped_findings = [("focused", name) for name in summary["findings"]]
    scoped_findings += [("diagnostic", name)
                        for name in summary.get("diagnostic_findings", [])]
    if config.get("verify_killed"):
        # Read the complete raw inventory, not the summary count or mutmut's
        # 'killed' predicate alone; each focused kill is independently replayed.
        lines = (directory / "results.txt").read_text(encoding="utf-8").splitlines()
        counts, _ = classify_results(lines, patterns(config))
        if counts != summary["states"]:
            raise ValueError("Tool-reported kill inventory disagrees with summary")
        killed = []
        for line in lines:
            name, sep, status = line.strip().partition(": ")
            if (sep and status == "killed"
                    and any(fnmatchcase(name, pattern) for pattern in patterns(config))):
                killed.append(("kill", name))
        if len(killed) != counts.get("killed", 0):
            raise ValueError("Kill inventory count mismatch")
        scoped_findings += killed
    for scope, mutant in scoped_findings:
        print(f"replay {scope} {mutant}", flush=True)
        # The scope field is additive only for diagnostic lanes; a lane
        # without diagnostic targets keeps its historical row shape.
        # A confirmed kill is audited separately and must never be
        # interpreted as a scoped survivor by the final replay gate.
        row_scope = {"scope": scope} if (diagnostic or scope == "kill") else {}
        if scope == "kill":
            row_scope["classification"] = "kill"
        try:
            applied = subprocess.run(["mutmut", "apply", mutant], cwd=scratch,
                                     capture_output=True, text=True, timeout=20, check=False)
            changed = [name for name, path in module_files.items()
                       if path.read_bytes() != originals[name]]
            if applied.returncode != 0 or not changed:
                results.append({"name": mutant, "status": "APPLY_NOT_VERIFIED",
                                **row_scope})
                continue
            for name in changed:
                service_files[name].write_bytes(module_files[name].read_bytes())
            junit = directory / "direct-replay-current.xml"
            junit.unlink(missing_ok=True)
            run = subprocess.run([*command, "--junitxml=" + str(junit)],
                                 cwd=scratch, env={
                **env, "MUTANT_UNDER_TEST": mutant,
            }, capture_output=True, text=True, timeout=180, check=False)
            log = run.stdout + run.stderr
            status = _classify_direct_pytest(run.returncode, log, junit)
            results.append({"name": mutant, "status": status,
                            "exit_code": run.returncode, "output_tail": log[-1200:],
                            **row_scope})
        except subprocess.TimeoutExpired:
            results.append({"name": mutant, "status": "DIRECT_TIMEOUT",
                            **row_scope})
        finally:
            (directory / "direct-replay-current.xml").unlink(missing_ok=True)
            for name, content in originals.items():
                module_files[name].write_bytes(content)
            for name, content in service_originals.items():
                service_files[name].write_bytes(content)
    replay_record = {
        "head": os.environ.get("EXPECTED_HEAD"), "campaign": config.get("campaign"),
        "lane": os.environ.get("LANE"), "results": results,
    }
    if diagnostic:
        replay_record["diagnostic_survivors"] = [
            row["name"] for row in results if row.get("scope") == "diagnostic"]
        replay_record["classification"] = DIAGNOSTIC_CLASSIFICATION_NOTE
    (directory / "direct-survivor-replay.json").write_text(
        json.dumps(replay_record, indent=2, sort_keys=True), encoding="utf-8")
    if config.get("verify_killed"):
        audited_kills = [row for row in results if row.get("classification") == "kill"]
        confirmed = sum(row["status"] == "DIRECT_TEST_FAILURE" for row in audited_kills)
        summary["independently_verified_assertion_kills"] = confirmed
        summary["independent_kill_replay_total"] = len(audited_kills)
        (directory / "summary.json").write_text(
            json.dumps(summary, sort_keys=True, indent=2), encoding="utf-8")
        if (len(audited_kills) != summary["states"].get("killed", 0)
                or confirmed != len(audited_kills)):
            raise ValueError("Claimed mutation kills include unverified or infrastructure outcomes")
    focused_results = [row for row in results
                       if row.get("scope", "focused") == "focused"
                       and row.get("classification") != "kill"]
    if any(row["status"] in {"REPLAY_INFRA_FAILURE", "DIRECT_TIMEOUT",
                              "APPLY_NOT_VERIFIED", "DIRECT_NON_ASSERTION_FAILURE"}
           for row in focused_results):
        raise ValueError("Replay incomplete: mutation activation or execution not verified")
    if focused_results:
        raise ValueError(
            f"{len(focused_results)} scoped survivors require behavioral triage")


def _shard_targets(targets: dict, shard: int, shards: int) -> dict:
    """Deterministic round-robin partition of (module, function) targets."""
    pairs = sorted(
        (module, fn) for module, functions in targets.items() for fn in functions)
    selected: dict[str, list[str]] = {}
    for index, (module, fn) in enumerate(pairs):
        if index % shards == shard:
            selected.setdefault(module, []).append(fn)
    return selected


def shard_selection(config: dict, shard: int, shards: int) -> dict:
    """One bounded shard of a lane selection; union of shards is the lane.

    Sharding exists so a lane's mutation plus independent kill replay fits
    inside one job's timeout with intermediate evidence per shard. It never
    drops a target: merge_shards refuses unless the shards partition the
    full campaign target inventory exactly.
    """
    if type(shard) is not int or type(shards) is not int \
            or not 0 <= shard < shards:
        raise ValueError("Invalid mutation shard selection")
    trimmed = dict(config)
    trimmed["targets"] = _shard_targets(campaign_targets(config), shard, shards)
    if not trimmed["targets"]:
        raise ValueError("Mutation shard has no targets")
    diagnostic = diagnostic_targets(config)
    if diagnostic:
        trimmed_diagnostic = _shard_targets(diagnostic, shard, shards)
        if trimmed_diagnostic:
            trimmed["diagnostic_targets"] = trimmed_diagnostic
        else:
            trimmed.pop("diagnostic_targets", None)
    return trimmed


def _write_shard_evidence(directory, config, trimmed, targets, shard, shards):
    """The shard evidence files both merges consume, written in merge order."""
    (directory / "full-selection.json").write_text(
        json.dumps(config, indent=2, sort_keys=True), encoding="utf-8")
    (directory / "selection.json").write_text(
        json.dumps(trimmed, indent=2, sort_keys=True), encoding="utf-8")
    (directory / "targets.txt").write_text("\n".join(targets()) + "\n", encoding="utf-8")
    (directory / "shard.json").write_text(json.dumps(
        {"shard": shard, "shards": shards}, sort_keys=True), encoding="utf-8")


def apply_shard(directory: Path, shard: int, shards: int) -> None:
    """Trim a prepared evidence directory to one shard, keeping the full
    selection beside it for the fail-closed merge."""
    config = json.loads((directory / "selection.json").read_text(encoding="utf-8"))
    trimmed = shard_selection(config, shard, shards)
    _write_shard_evidence(directory, config, trimmed, lambda: all_patterns(trimmed), shard, shards)


def _require_merge_shard_set(directories, shards, prefix):
    if type(shards) is not int or shards < 1 or len(directories) != shards:
        raise ValueError(f"{prefix}: incomplete shard set")


def _merge_shard(directory, shards, seen_shards, prefix):
    directory = Path(directory)
    record = json.loads((directory / "shard.json").read_text(encoding="utf-8"))
    shard = record.get("shard")
    if (record.get("shards") != shards or type(shard) is not int
            or not 0 <= shard < shards or shard in seen_shards):
        raise ValueError(f"{prefix}: duplicate or invalid shard")
    seen_shards.add(shard)
    return directory, shard


def _merge_summary_replay(directory):
    return (json.loads((directory / "summary.json").read_text(encoding="utf-8")),
            json.loads((directory / "direct-survivor-replay.json").read_text(encoding="utf-8")))


def _require_merge_binding(summary, replay, expected_head, lane, campaign, prefix):
    if any(record.get(key) != value for record in (summary, replay)
           for key, value in (("head", expected_head), ("lane", lane), ("campaign", campaign))):
        raise ValueError(f"{prefix}: head/lane/campaign mismatch")


def _verified_kill_names(rows, seen_names, prefix):
    """Validate direct kill rows and reject duplicate names in or across shards."""
    names = set()
    for row in rows:
        name = row.get("name") if type(row) is dict else None
        if (type(row) is not dict or row.get("classification") != "kill"
                or row.get("status") != "DIRECT_TEST_FAILURE" or row.get("exit_code") != 1
                or type(name) is not str or not name
                or name in names or name in seen_names):
            raise ValueError(f"{prefix}: unverified or duplicate kill row")
        names.add(name)
    return names


def merge_shards(directories, *, expected_head: str, lane: str,
                 campaign: str, shards: int) -> dict:
    """Fail-closed merge of sharded lane evidence.

    Every shard must be present exactly once, bound to the same head, lane
    and campaign, and the trimmed selections must partition the campaign's
    full target inventory with no overlap or omission. Each shard's summary
    and independent kill replay must agree exactly: reported results are
    all killed, every kill independently replayed as a direct test
    failure, mutant names unique across shards, no survivors or findings.
    """
    _require_merge_shard_set(directories, shards, "Mutation shard merge")
    full_targets = campaign_targets(CAMPAIGNS[campaign][lane])
    seen_shards, names, totals = set(), set(), Counter()
    union: dict[str, list[str]] = {}
    for directory in directories:
        directory, shard = _merge_shard(directory, shards, seen_shards, "Mutation shard merge")
        full = json.loads((directory / "full-selection.json").read_text(encoding="utf-8"))
        if campaign_targets(full) != full_targets or full.get("campaign") != campaign:
            raise ValueError("Mutation shard merge: full selection mismatch")
        trimmed = json.loads((directory / "selection.json").read_text(encoding="utf-8"))
        if campaign_targets(trimmed) != campaign_targets(shard_selection(full, shard, shards)):
            raise ValueError("Mutation shard merge: shard selection mismatch")
        for module, functions in campaign_targets(trimmed).items():
            if set(functions) & set(union.get(module, [])):
                raise ValueError("Mutation shard merge: overlapping targets")
            union.setdefault(module, []).extend(functions)
        summary, replay = _merge_summary_replay(directory)
        killed = summary.get("states", {}).get("killed", 0)
        rows = replay.get("results")
        _require_merge_binding(summary, replay, expected_head, lane, campaign,
                               "Mutation shard merge")
        if (set(summary.get("states", {})) != {"killed"} or not killed
                or summary.get("findings") != []
                or summary.get("reported_target_results") != killed
                or summary.get("independently_verified_assertion_kills") != killed
                or summary.get("independent_kill_replay_total") != killed
                or type(rows) is not list or len(rows) != killed):
            raise ValueError("Mutation shard merge: incomplete kill evidence")
        names.update(_verified_kill_names(rows, names, "Mutation shard merge"))
        totals["killed"] += killed
        totals["reported_target_results"] += summary["reported_target_results"]
    if (seen_shards != set(range(shards))
            or {m: sorted(f) for m, f in union.items()}
            != {m: sorted(f) for m, f in full_targets.items()}):
        raise ValueError("Mutation shard merge: target inventory incomplete")
    return {"head": expected_head, "lane": lane, "campaign": campaign, "shards": shards,
            "states": {"killed": totals["killed"]},
            "reported_target_results": totals["reported_target_results"],
            "independently_verified_assertion_kills": totals["killed"],
            "unique_kill_rows": len(names)}


def _survivor_lane(record: dict, lane: str, campaign: str) -> tuple[list, dict]:
    if record.get("campaign") != campaign:
        raise ValueError("Survivor inventory campaign mismatch")
    lane_record = record.get("lanes", {}).get(lane)
    if type(lane_record) is not dict:
        raise ValueError("Survivor inventory lane missing")
    survivors = lane_record.get("survivors")
    equivalents = lane_record.get("equivalents", {})
    if type(survivors) is not list or not survivors \
            or any(type(name) is not str or not name for name in survivors) \
            or len(set(survivors)) != len(survivors) \
            or type(equivalents) is not dict \
            or any(type(k) is not str or type(v) is not str or not v.strip()
                   for k, v in equivalents.items()) \
            or not set(equivalents) <= set(survivors):
        raise ValueError("Invalid survivor inventory")
    return sorted(survivors), equivalents


def apply_survivors(directory: Path, survivors_file: Path, lane: str,
                    shard: int, shards: int) -> None:
    """Trim a prepared lane to exact previously-surviving mutants, one shard.

    Iteration aid only: the full lane remains the gate, because a targeted
    run cannot prove a new test did not un-kill a previously killed mutant.
    Equivalents stay in the inventory with reasons; merge_survivors reports
    unclassified survivors instead of failing forever on unkillable mutants.
    """
    if type(shard) is not int or type(shards) is not int \
            or not 0 <= shard < shards:
        raise ValueError("Invalid mutation shard selection")
    config = json.loads((directory / "selection.json").read_text(encoding="utf-8"))
    record = json.loads(survivors_file.read_text(encoding="utf-8"))
    survivors, equivalents = _survivor_lane(record, lane, config.get("campaign"))
    lane_patterns = patterns(config)
    unknown = [name for name in survivors
               if not any(fnmatchcase(name, pattern) for pattern in lane_patterns)]
    if unknown:
        raise ValueError("Survivor inventory outside lane targets: "
                         + ", ".join(unknown[:5]))
    names = [name for index, name in enumerate(survivors)
             if index % shards == shard]
    if not names:
        raise ValueError("Mutation shard has no targets")
    functions: dict[str, list[str]] = {}
    for module, fns in campaign_targets(config).items():
        for fn in fns:
            pattern = _target_patterns({module: [fn]})[0]
            if any(fnmatchcase(name, pattern) for name in names):
                functions.setdefault(module, []).append(fn)
    trimmed = dict(config)
    trimmed["targets"] = functions
    trimmed.pop("diagnostic_targets", None)
    _write_shard_evidence(directory, config, trimmed, lambda: names, shard, shards)
    (directory / "survivor-selection.json").write_text(json.dumps({
        "lane": lane, "campaign": config.get("campaign"),
        "source_head": record.get("source_head"), "names": names,
        "equivalents": {name: equivalents[name] for name in names
                        if name in equivalents},
    }, indent=2, sort_keys=True), encoding="utf-8")


def merge_survivors(directories, *, expected_head: str, lane: str,
                    campaign: str, shards: int, survivors_file: Path) -> dict:
    """Fail-closed merge of survivor-targeted shard evidence.

    The shards must partition the recorded survivor inventory exactly.
    Every targeted mutant is accounted killed or survived; kills are
    independently replay-verified; survivors must all be classified
    equivalents with reasons, otherwise the merge refuses.
    """
    _require_merge_shard_set(directories, shards, "Survivor merge")
    record = json.loads(survivors_file.read_text(encoding="utf-8"))
    survivors, equivalents = _survivor_lane(record, lane, campaign)
    seen_shards, seen_names, kill_names = set(), set(), set()
    totals = Counter()
    unclassified = []
    for directory in directories:
        directory, shard = _merge_shard(directory, shards, seen_shards, "Survivor merge")
        selection = json.loads((directory / "survivor-selection.json").read_text(encoding="utf-8"))
        expected_names = [name for index, name in enumerate(survivors) if index % shards == shard]
        if (selection.get("names") != expected_names or selection.get("lane") != lane
                or selection.get("campaign") != campaign):
            raise ValueError("Survivor merge: shard selection mismatch")
        seen_names.update(expected_names)
        summary, replay = _merge_summary_replay(directory)
        states = summary.get("states", {})
        killed = states.get("killed", 0)
        survived = states.get("survived", 0)
        _require_merge_binding(summary, replay, expected_head, lane, campaign, "Survivor merge")
        if (set(states) - {"killed", "survived"}
                or killed + survived != len(expected_names)
                or summary.get("reported_target_results") != len(expected_names)
                or summary.get("independently_verified_assertion_kills") != killed
                or summary.get("independent_kill_replay_total") != killed
                or len(summary.get("findings", [])) != survived):
            raise ValueError("Survivor merge: incomplete targeted evidence")
        rows = [row for row in replay.get("results", [])
                if type(row) is dict and row.get("classification") == "kill"]
        verified = _verified_kill_names(rows, kill_names, "Survivor merge")
        if len(rows) != killed:
            raise ValueError("Survivor merge: unverified or duplicate kill row")
        kill_names.update(verified)
        unclassified += [name for name in summary["findings"] if name not in equivalents]
        totals["killed"] += killed
        totals["survived"] += survived
    if seen_shards != set(range(shards)) or seen_names != set(survivors):
        raise ValueError("Survivor merge: inventory incomplete")
    if unclassified:
        raise ValueError("Survivor merge: unclassified survivors: "
                         + ", ".join(sorted(unclassified)[:10]))
    return {"head": expected_head, "lane": lane, "campaign": campaign, "shards": shards,
            "targeted": len(survivors), "killed": totals["killed"],
            "survived_equivalent": totals["survived"], "unclassified_survivors": 0}


def run_campaign(service: str, package: str, name: str, campaign: dict) -> None:
    """Run the canonical harness bound to one externally declared campaign.

    Binding happens only here, at CLI entry: importing a campaign module
    must not leak its service/package into other campaigns sharing the
    process.
    """
    global SERVICE, PACKAGE
    SERVICE = service
    PACKAGE = package
    CAMPAIGNS[name] = campaign
    main()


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
    shard = commands.add_parser("shard")
    shard.add_argument("--evidence", type=Path, required=True)
    shard.add_argument("--shard", type=int, required=True)
    shard.add_argument("--shards", type=int, required=True)
    merge = commands.add_parser("merge")
    merge.add_argument("--evidence", type=Path, action="append", required=True)
    merge.add_argument("--expected-head", required=True)
    merge.add_argument("--lane", choices=sorted(LANES), required=True)
    merge.add_argument("--campaign", choices=sorted(CAMPAIGNS), required=True)
    merge.add_argument("--shards", type=int, required=True)
    survivors = commands.add_parser("survivors")
    survivors.add_argument("--evidence", type=Path, required=True)
    survivors.add_argument("--file", type=Path, required=True)
    survivors.add_argument("--lane", choices=sorted(LANES), required=True)
    survivors.add_argument("--shard", type=int, required=True)
    survivors.add_argument("--shards", type=int, required=True)
    merge_survivors_cmd = commands.add_parser("merge-survivors")
    merge_survivors_cmd.add_argument("--evidence", type=Path, action="append", required=True)
    merge_survivors_cmd.add_argument("--file", type=Path, required=True)
    merge_survivors_cmd.add_argument("--expected-head", required=True)
    merge_survivors_cmd.add_argument("--lane", choices=sorted(LANES), required=True)
    merge_survivors_cmd.add_argument("--campaign", choices=sorted(CAMPAIGNS), required=True)
    merge_survivors_cmd.add_argument("--shards", type=int, required=True)
    args = cli.parse_args()
    if args.command == "prepare":
        prepare(args.lane, args.scratch, args.evidence, campaign=args.campaign)
    elif args.command == "verify-baselines":
        print(f"Verified {verify_baselines(args.evidence)} canonical/isolated test cases")
    elif args.command == "report":
        report(args.evidence)
    elif args.command == "shard":
        apply_shard(args.evidence, args.shard, args.shards)
    elif args.command == "survivors":
        apply_survivors(args.evidence, args.file, args.lane, args.shard, args.shards)
    elif args.command == "merge-survivors":
        print(json.dumps(merge_survivors(
            args.evidence, expected_head=args.expected_head, lane=args.lane,
            campaign=args.campaign, shards=args.shards,
            survivors_file=args.file), sort_keys=True))
    elif args.command == "merge":
        print(json.dumps(merge_shards(
            args.evidence, expected_head=args.expected_head, lane=args.lane,
            campaign=args.campaign, shards=args.shards), sort_keys=True))
    else:
        replay(args.evidence, args.scratch)


if __name__ == "__main__":
    main()
