"""Focused independent CKR6 security mutation replay. Mutations are process-local."""
import importlib
import inspect
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

import pytest

TESTS = Path(__file__).resolve().parent
CASES = [
    ("missing-read-proof", "ckr6_github_bridge", "result_proves_complete_assessment", 'or payload.get("notion_read_performed") is not True', "or False", "test_ckr6_result_consumption.py", "test_4254_issue_start_not_needed_without_complete_assessment_never_admits"),
    ("missing-retrieval-proof", "ckr6_github_bridge", "result_proves_complete_assessment", 'or payload.get("retrieval_required") is not True', "or False", "test_ckr6_result_consumption.py", "test_4254_issue_start_not_needed_without_complete_assessment_never_admits"),
    ("noncanonical-negative", "ckr6_github_bridge", "result_proves_complete_assessment", 'return type(codes) is list and is_complete_assessment_not_needed("not-needed", codes, selected)', "return type(codes) is list", "test_ckr6_result_consumption.py", "test_4254_issue_start_not_needed_without_complete_assessment_never_admits"),
    ("legacy-negative-admitted", "ckr6_github_bridge", "ckr6_result_admits_boundary", 'if payload.get("status") == "not-needed" and not result_proves_complete_assessment(payload):', 'if payload.get("status") == "not-needed" and False:', "test_ckr6_completed_assessment_admission.py", "test_legacy_not_needed_cannot_admit"),
    ("fallback-admitted", "ckr6_github_bridge", "ckr6_result_admits_boundary", 'if payload.get("status") == "unavailable-safe-fallback":', 'if payload.get("status") == "never-unavailable":', "test_ckr6_result_consumption.py", "test_p1_issue_start_consumption_refuses_unavailable_fallback"),
    ("wrong-attempt-admitted", "ckr6_github_bridge", "consume_ckr6_result_comment", "if attempt_id != expected_attempt_id:", "if False:", "test_ckr6_result_consumption.py", "test_consume_rejects_wrong_attempt_result"),
    ("forged-owner", "ckr6_mutation_gate", "_trusted_boundary_requests", "or account_id != allowed_actor_id", "or False", "test_ckr6_mutation_gate.py", "test_request_with_owner_login_but_wrong_account_id_is_untrusted"),
    ("edited-owner", "ckr6_mutation_gate", "_trusted_boundary_requests", "or updated_at != created_at:", "or False:", "test_ckr6_mutation_gate.py", "test_edited_request_ignored"),
    ("wrong-head", "ckr6_mutation_gate", "evaluate_mutation_boundary", "if head_sha is not None and named_heads != {head_sha.lower()}:", "if False:", "test_ckr6_mutation_gate.py", "test_request_naming_a_different_head_does_not_admit"),
    ("stale-head", "ckr6_mutation_gate", "evaluate_mutation_boundary", "if head_dt is not None and _parse_github_ts(newest.created_at) <= head_dt:", "if False:", "test_ckr6_mutation_gate.py", "test_request_predating_head_push_is_stale"),
    ("cross-pr", "ckr6_mutation_gate", "evaluate_mutation_boundary", "requests = [r for r in requests if _request_applies_to_pr(r, pr_number)]", "requests = list(requests)", "test_ckr6_mutation_gate.py", "test_parent_different_pr_without_own_request_is_not_admitted"),
]

def run_case(filename, selector, plugin=None):
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    env = os.environ.copy()
    root = TESTS.parents[2]
    sources = [
        root,
        root / "08_Tooling" / "agent-os-execution-service" / "src",
        root / "08_Tooling" / "agent-memory-context-manager" / "src",
        root / "08_Tooling" / "reusable-capability-registry" / "src",
        root / "08_Tooling" / "workflow-scheduler" / "src",
        root / "src",
    ]
    if plugin:
        cmd += ["-p", "ckr6_mutant_plugin"]
        sources.insert(0, plugin)
    env["PYTHONPATH"] = os.pathsep.join(map(str, sources)) + os.pathsep + env.get("PYTHONPATH", "")
    cmd += [str(TESTS / filename), "-k", selector]
    return subprocess.run(cmd, cwd=TESTS, env=env, capture_output=True, text=True, timeout=90, check=False)

@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_mutation_killed(case, tmp_path):
    name, module, target, before, after, filename, selector = case
    baseline = run_case(filename, selector)
    assert baseline.returncode == 0 and re.search(r"\b[1-9]\d* passed\b", baseline.stdout), f"BASELINE {name}: {baseline.stdout[-1800:]} {baseline.stderr[-1000:]}"
    plugin = (
        "import importlib,inspect,textwrap\n"
        "def pytest_configure(config):\n"
        f"    module=importlib.import_module('agent_os_execution_service.{module}')\n"
        f"    target={target!r}\n"
        "    source=textwrap.dedent(inspect.getsource(getattr(module,target)))\n"
        f"    before={before!r}\n"
        f"    after={after!r}\n"
        "    assert source.count(before)==1, 'mutation anchor missing'\n"
        "    exec(compile(source.replace(before,after),'<mutant>','exec'),module.__dict__)\n"
    )
    (tmp_path / "ckr6_mutant_plugin.py").write_text(plugin)
    replay = run_case(filename, selector, tmp_path)
    assert replay.returncode == 1 and re.search(r"\b[1-9]\d* failed\b", replay.stdout) and ("AssertionError" in replay.stdout or "Failed:" in replay.stdout), f"SURVIVED/INCONCLUSIVE {name}: {replay.stdout[-2500:]} {replay.stderr[-1000:]}"

@pytest.mark.parametrize("filename,selector", [
    ("test_ckr6_model_gateway.py", "test_concurrent_duplicates_produce_exactly_one_post_and_one_backend_call"),
    ("test_ckr6_model_gateway.py", "test_result_edited_after_selection_fails_the_independent_reread"),
    ("test_ckr6_model_gateway.py", "test_attempt_superseded_between_admission_and_dispatch_is_stale"),
    ("test_ckr6_mutation_gate.py", "test_paginated_read_http_failure_fails_closed"),
    ("test_ckr6_provider_production.py", "test_timeout_is_a_finite_failure_with_one_request"),
], ids=["concurrent-dispatch","result-edit","attempt-supersession","http-error","provider-timeout"])
def test_fault_injection(filename, selector):
    result = run_case(filename, selector)
    assert result.returncode == 0 and re.search(r"\b[1-9]\d* passed\b", result.stdout), f"FAULT FAILURE {filename}:{selector}: {result.stdout[-1800:]} {result.stderr[-1000:]}"
