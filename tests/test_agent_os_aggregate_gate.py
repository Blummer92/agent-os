"""Tests for the terminal aggregator-gate decision (#3114).

The gate is the CI-level backstop for the workflow-vs-aggregate confusion:
GitHub reports skipped jobs as Success on the enclosing workflow, so the
gate must fail unless the authoritative aggregate job itself reports exactly
``success``. These tests simulate each upstream disposition — including the
#3105/#3106/#3108 skipped-aggregate shape — and assert the gate outcome.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.agent_os_aggregate_gate import evaluate_aggregate_gate, main

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _no_frontend_job_unless_a_test_says_otherwise(monkeypatch):
    # The gate CLI treats the frontend verdict as required unless FRONTEND_REQUIRED is
    # exactly "false" (fail closed). Tests of the non-frontend semantics say "false".
    monkeypatch.setenv("FRONTEND_REQUIRED", "false")
    monkeypatch.setenv("DUPLICATE_REQUIRED", "false")


def test_skipped_aggregate_closes_the_gate():
    gate_open, message = evaluate_aggregate_gate("skipped")
    assert gate_open is False
    assert "skipped" in message


@pytest.mark.parametrize("result", ["failure", "cancelled", "timed_out", ""])
def test_non_success_dispositions_close_the_gate(result):
    gate_open, _ = evaluate_aggregate_gate(result)
    assert gate_open is False


def test_exact_success_opens_the_gate():
    gate_open, message = evaluate_aggregate_gate("success")
    assert gate_open is True
    assert "gate open" in message


def test_near_success_values_do_not_open_the_gate():
    for result in ["Success", "SUCCESS", "successful", "success "]:
        assert evaluate_aggregate_gate(result)[0] is False


def test_non_string_result_is_rejected():
    with pytest.raises(TypeError):
        evaluate_aggregate_gate(None)


def test_main_exits_nonzero_for_skipped_aggregate(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "skipped")
    monkeypatch.setenv("PLAN_RESULT", "success")
    assert main() == 1


def test_main_exits_zero_for_successful_aggregate(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "skipped")
    assert main() == 0


def test_script_entrypoint_skipped_aggregate_exits_nonzero():
    env = dict(os.environ, VALIDATE_RESULT="skipped", PLAN_RESULT="success")
    completed = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py"],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert completed.returncode == 1
    assert "gate is closed" in completed.stderr


# --- #2589 authoritative commit-status decision matrix ----------------------

import json  # noqa: E402

import yaml  # noqa: E402

from scripts.agent_os_aggregate_gate import (  # noqa: E402
    DuplicateEvidence,
    AUTHORITATIVE_STATUS_CONTEXT,
    SHA,
    decide_terminal_status,
    latest_authoritative_state,
    resolve_terminal_authority,
)

WORKFLOW = ROOT / ".github/workflows/agent-os-validation.yml"


def _decide(**kw):
    base = dict(authoritative=True, reused=False, validate_result="success", aggregate_outcome="success")
    base.update(kw)
    return decide_terminal_status(**base)


def test_canonical_context_identity():
    assert AUTHORITATIVE_STATUS_CONTEXT == "agent-os/authoritative-aggregate"


def test_non_authoritative_runs_never_publish():
    # Ordinary Draft / diagnostic / main-push runs: no status, in every disposition.
    for result in ("success", "failure", "cancelled", "skipped", ""):
        assert _decide(authoritative=False, validate_result=result) is None


def test_real_aggregate_success_publishes_success():
    assert _decide().state == "success"


def test_success_without_successful_aggregate_step_is_not_success():
    assert _decide(aggregate_outcome="skipped").state == "error"
    assert _decide(aggregate_outcome="").state == "error"


def test_reused_success_republishes_nothing():
    assert _decide(reused=True, aggregate_outcome="skipped") is None


def test_aggregate_failure_publishes_failure():
    assert _decide(validate_result="failure", aggregate_outcome="failure").state == "failure"


def test_infrastructure_failure_publishes_error():
    assert _decide(validate_result="failure", aggregate_outcome="skipped").state == "error"


@pytest.mark.parametrize("result", ["cancelled", "skipped", "timed_out", ""])
def test_cancelled_or_unreported_never_publishes_success(result):
    assert _decide(validate_result=result, aggregate_outcome="").state == "error"


def test_main_health_withheld_is_pending_not_failure():
    for key in ("main_health_outcome", "main_recovery_stop_outcome"):
        decision = _decide(validate_result="failure", aggregate_outcome="skipped", **{key: "failure"})
        assert decision.state == "pending"


def test_only_exact_success_inputs_can_produce_success():
    for result in ("failure", "cancelled", "skipped", "", "Success"):
        for outcome in ("success", "failure", "cancelled", "skipped", ""):
            for health in ("", "failure"):
                decision = _decide(validate_result=result, aggregate_outcome=outcome, main_health_outcome=health)
                assert decision is None or decision.state != "success"


def test_status_cli_prints_json_or_nothing():
    base = dict(os.environ, AUTHORITATIVE="true", VALIDATE_RESULT="failure", AGGREGATE_OUTCOME="failure")
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
        env=base, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(done.stdout)["state"] == "failure"
    base["AUTHORITATIVE"] = "false"
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
        env=base, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == ""


def test_statuses_write_is_granted_only_to_validate_and_aggregate_gate():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert "statuses" not in workflow["permissions"]
    granted = {name for name, job in workflow["jobs"].items() if job.get("permissions", {}).get("statuses") == "write"}
    assert granted == {"validate", "aggregate-gate"}
    for name in granted:
        assert workflow["jobs"][name]["permissions"]["contents"] == "read"
        assert not any(v == "write" for k, v in workflow["jobs"][name]["permissions"].items() if k != "statuses")


def test_pending_is_published_before_expensive_work_and_only_when_authoritative():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["validate"]["steps"]
    names = [s.get("name") for s in steps]
    pending = names.index("Publish authoritative aggregate pending status")
    assert pending < names.index("Check out repository")
    assert pending < names.index("Run aggregate validation")
    assert pending > names.index("Resolve authoritative candidate identity")
    assert steps[pending]["if"] == "${{ steps.authority.outputs.authoritative == 'true' }}"
    assert "-f state=pending" in steps[pending]["run"]
    assert "agent-os/authoritative-aggregate" in steps[pending]["run"]


def test_ordinary_draft_publishes_no_status_by_job_conditions():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for job in ("validate", "aggregate-gate"):
        assert "pull_request.draft == false" in workflow["jobs"][job]["if"]
    # plan job (the only Draft-running job) must never touch commit statuses.
    assert "statuses" not in json.dumps(workflow["jobs"]["plan"])


# --- Track B: a failed/cancelled focused plan (for example React) closes the gate ---


@pytest.mark.parametrize("plan_result", ["failure", "cancelled"])
def test_failed_or_cancelled_plan_closes_gate_even_with_aggregate_success(plan_result):
    gate_open, message = evaluate_aggregate_gate("success", plan_result)
    assert gate_open is False
    assert plan_result in message


@pytest.mark.parametrize("plan_result", ["success", "skipped", ""])
def test_passing_or_absent_plan_leaves_gate_semantics_unchanged(plan_result):
    assert evaluate_aggregate_gate("success", plan_result)[0] is True
    assert evaluate_aggregate_gate("skipped", plan_result)[0] is False


def test_main_closes_gate_when_plan_failed(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "failure")
    assert main() == 1


def test_failed_plan_publishes_failure_status_instead_of_success():
    assert _decide(plan_result="failure").state == "failure"
    assert _decide(plan_result="cancelled").state == "error"


def test_failed_plan_supersedes_reused_success():
    assert _decide(reused=True, plan_result="failure").state == "failure"


def test_failed_plan_never_publishes_for_non_authoritative_runs():
    assert _decide(authoritative=False, plan_result="failure") is None


def test_successful_or_skipped_plan_keeps_existing_status_decisions():
    assert _decide(plan_result="success").state == "success"
    assert _decide(plan_result="skipped").state == "success"
    assert _decide(reused=True, plan_result="success") is None


# --- CI-trust repair: the frontend job is part of the required decision ---------

from scripts.agent_os_aggregate_gate import frontend_blocker  # noqa: E402


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", "", "timed_out", "Success", "success "])
def test_required_frontend_only_exact_success_opens_the_gate(result):
    # Control 4: missing, skipped, cancelled, or failed mandatory checks can never
    # produce a successful decision, even with a green aggregate and plan.
    gate_open, message = evaluate_aggregate_gate("success", "success", result, True)
    assert gate_open is False
    assert "frontend" in message


def test_required_frontend_success_opens_the_gate():
    assert evaluate_aggregate_gate("success", "success", "success", True, SHA_A, SHA_A)[0] is True


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_unrequired_frontend_still_blocks_on_failure_or_cancel(result):
    # `push` to main runs no frontend job, but a failing one is never ignored.
    assert evaluate_aggregate_gate("success", "skipped", result, False)[0] is False


@pytest.mark.parametrize("result", ["skipped", ""])
def test_unrequired_frontend_skip_is_neutral_for_push(result):
    assert evaluate_aggregate_gate("success", "skipped", result, False)[0] is True
    assert evaluate_aggregate_gate("skipped", "skipped", result, False)[0] is False


def test_frontend_success_cannot_rescue_a_failed_aggregate_or_plan():
    assert evaluate_aggregate_gate("failure", "success", "success", True)[0] is False
    assert evaluate_aggregate_gate("success", "failure", "success", True)[0] is False


def test_frontend_result_must_be_a_string():
    with pytest.raises(TypeError):
        frontend_blocker(None, True)


def test_main_closes_gate_when_required_frontend_did_not_succeed(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "success")
    monkeypatch.setenv("FRONTEND_REQUIRED", "true")
    for result in ("failure", "skipped", "cancelled", ""):
        monkeypatch.setenv("FRONTEND_RESULT", result)
        assert main() == 1
    monkeypatch.setenv("FRONTEND_RESULT", "success")
    monkeypatch.setenv("FRONTEND_TESTED_SHA", SHA_A)
    monkeypatch.setenv("FRONTEND_EXPECTED_SHA", SHA_A)
    assert main() == 0


@pytest.mark.parametrize(
    ("frontend", "state"),
    [("failure", "failure"), ("cancelled", "error"), ("skipped", "error"), ("", "error")],
)
def test_frontend_non_success_publishes_non_success_status(frontend, state):
    assert _decide(frontend_result=frontend, frontend_required=True).state == state


def test_frontend_failure_supersedes_reused_aggregate_success():
    assert _decide(reused=True, frontend_result="failure", frontend_required=True).state == "failure"


def test_frontend_success_keeps_existing_status_decisions():
    bound = dict(frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_A, frontend_expected_sha=SHA_A)
    assert _decide(**bound).state == "success"
    assert _decide(reused=True, **bound) is None


def test_frontend_never_publishes_for_non_authoritative_runs():
    assert _decide(authoritative=False, frontend_result="failure", frontend_required=True) is None


def test_only_exact_frontend_success_can_produce_success_status():
    for frontend in ("failure", "cancelled", "skipped", "", "Success"):
        decision = _decide(frontend_result=frontend, frontend_required=True)
        assert decision is not None and decision.state != "success"


def test_workflow_gate_requires_frontend_job_and_passes_its_result_to_both_steps():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    gate = workflow["jobs"]["aggregate-gate"]
    assert set(gate["needs"]) == {"plan", "validate", "frontend", "duplicate-code"}
    for step in gate["steps"]:
        if "env" in step and "PLAN_RESULT" in step["env"]:
            assert step["env"]["FRONTEND_RESULT"] == "${{ needs.frontend.result }}"
            assert step["env"]["FRONTEND_REQUIRED"] == (
                "${{ github.event_name != 'push' && github.event_name != 'schedule' }}")
    frontend = workflow["jobs"]["frontend"]
    # Runs wherever the gate is admitted for a PR/dispatch, and never on a profile or Draft condition
    # that could turn "no frontend verdict" into silence.
    assert "pull_request" in frontend["if"] and "workflow_dispatch" in frontend["if"]
    assert "profile" not in frontend["if"] and "draft" not in frontend["if"]
    assert "needs" not in frontend
    assert "statuses" not in json.dumps(frontend)


# --- stale head: the frontend verdict must cover the SHA the status is minted for ---

SHA_A, SHA_B = "a" * 40, "b" * 40


def test_required_frontend_success_for_another_sha_closes_the_gate():
    gate_open, message = evaluate_aggregate_gate("success", "success", "success", True, SHA_B, SHA_A)
    assert gate_open is False
    assert "different SHA" in message


def test_required_frontend_success_without_a_tested_sha_closes_the_gate():
    assert evaluate_aggregate_gate("success", "success", "success", True, "", SHA_A)[0] is False


def test_required_frontend_success_for_the_same_sha_opens_the_gate():
    assert evaluate_aggregate_gate("success", "success", "success", True, SHA_A, SHA_A)[0] is True


def test_sha_binding_is_skipped_only_when_the_frontend_verdict_is_unrequired():
    # push to main: no frontend job and no verdict SHA to bind.
    assert evaluate_aggregate_gate("success", "skipped", "skipped", False, "", "")[0] is True
    assert evaluate_aggregate_gate("success", "skipped", "success", False, SHA_B, SHA_A)[0] is True


def test_required_frontend_success_with_no_verdict_sha_closes_the_gate():
    # Fail closed: a dropped or empty FRONTEND_EXPECTED_SHA can never make the binding vacuous.
    gate_open, message = evaluate_aggregate_gate("success", "success", "success", True, SHA_B, "")
    assert gate_open is False
    assert "no verdict SHA" in message
    assert _decide(frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_A).state == "error"


@pytest.mark.parametrize("value", ["", "true", "True", "FALSE", "no", "0", "1"])
def test_cli_treats_anything_but_an_exact_false_as_frontend_required(monkeypatch, value):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "skipped")
    monkeypatch.setenv("FRONTEND_RESULT", "skipped")
    monkeypatch.setenv("FRONTEND_REQUIRED", value)
    assert main() == 1


def test_cli_fails_closed_when_the_frontend_variables_are_dropped(monkeypatch):
    for name in ("FRONTEND_REQUIRED", "FRONTEND_RESULT", "FRONTEND_TESTED_SHA", "FRONTEND_EXPECTED_SHA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "success")
    assert main() == 1
    monkeypatch.setenv("AUTHORITATIVE", "true")
    monkeypatch.setenv("AGGREGATE_OUTCOME", "success")
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
        env=dict(os.environ), capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(done.stdout)["state"] == "error"


def test_cli_exact_false_is_the_only_way_to_make_the_frontend_verdict_optional(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "skipped")
    monkeypatch.setenv("FRONTEND_RESULT", "skipped")
    monkeypatch.setenv("FRONTEND_REQUIRED", "false")
    assert main() == 0


def test_other_sha_frontend_publishes_error_not_success():
    decision = _decide(frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_B, frontend_expected_sha=SHA_A)
    assert decision.state == "error"
    assert "different SHA" in decision.description
    assert _decide(frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_A, frontend_expected_sha=SHA_A).state == "success"


def test_other_sha_frontend_supersedes_a_reused_success():
    decision = _decide(reused=True, frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_B, frontend_expected_sha=SHA_A)
    assert decision.state == "error"


@pytest.mark.parametrize("frontend", ["failure", "cancelled", "skipped", "", "success"])
def test_every_status_description_fits_githubs_140_character_limit(frontend):
    decision = _decide(frontend_result=frontend, frontend_required=True, frontend_tested_sha=SHA_B, frontend_expected_sha=SHA_A)
    assert decision is not None and len(decision.description) <= 140


def test_main_closes_gate_on_other_sha_frontend_and_reports_both_shas(monkeypatch, capsys):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "skipped")
    monkeypatch.setenv("FRONTEND_RESULT", "success")
    monkeypatch.setenv("FRONTEND_REQUIRED", "true")
    monkeypatch.setenv("FRONTEND_TESTED_SHA", SHA_B)
    monkeypatch.setenv("FRONTEND_EXPECTED_SHA", SHA_A)
    assert main() == 1
    captured = capsys.readouterr()
    assert SHA_A in captured.out and SHA_B in captured.out
    monkeypatch.setenv("FRONTEND_TESTED_SHA", SHA_A)
    assert main() == 0


def test_status_cli_reads_frontend_sha_binding_from_the_environment():
    env = dict(
        os.environ, AUTHORITATIVE="true", VALIDATE_RESULT="success", AGGREGATE_OUTCOME="success",
        FRONTEND_RESULT="success", FRONTEND_REQUIRED="true", FRONTEND_TESTED_SHA=SHA_B, FRONTEND_EXPECTED_SHA=SHA_A,
    )
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"], env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(done.stdout)["state"] == "error"
    env["FRONTEND_TESTED_SHA"] = SHA_A
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"], env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(done.stdout)["state"] == "success"


def test_workflow_binds_frontend_output_sha_to_the_verdict_sha_in_both_gate_steps():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    frontend = workflow["jobs"]["frontend"]
    assert frontend["outputs"]["tested_sha"] == "${{ steps.frontend.outputs.tested_sha }}"
    assert any(step.get("id") == "frontend" for step in frontend["steps"])
    gate_steps = [s for s in workflow["jobs"]["aggregate-gate"]["steps"] if "PLAN_RESULT" in s.get("env", {})]
    assert len(gate_steps) == 2
    for step in gate_steps:
        assert step["env"]["FRONTEND_TESTED_SHA"] == "${{ needs.frontend.outputs.tested_sha }}"
        assert "FRONTEND_EXPECTED_SHA" not in step["env"]  # defined once, at job level
    # Never the PR merge commit: the status SHA, else the head the event or dispatch names (the same
    # chain the frontend job tests), else the dispatch SHA.
    assert workflow["jobs"]["aggregate-gate"]["env"]["FRONTEND_EXPECTED_SHA"] == (
        "${{ needs.validate.outputs.head_sha || github.event.pull_request.head.sha"
        " || inputs.expected_head_sha || github.sha }}"
    )


# --- NC19 missing-authority contract -------------------------------------------
# Hosted NC19 (2026-11-08, PR #3857): the validate job was skipped, so the
# gate published no authoritative status at all. Merge stayed blocked (safe),
# but no red status was ever minted. These tests pin the contract: a skipped
# aggregate is an error verdict, a missing status is "missing" (never red,
# never success), and terminal authority may only be re-derived from the
# trusted event when the validate job's output is absent.


def test_nc19_skipped_aggregate_publishes_error_not_success():
    decision = _decide(validate_result="skipped", aggregate_outcome="")
    assert decision is not None and decision.state == "error"
    assert "skipped" in decision.description


def test_nc19_missing_required_status_is_missing_not_red():
    # Absence is its own state: it must never be read as failure/error (red)
    # or as success. Only the newest published status for the context governs.
    assert latest_authoritative_state([]) == "missing"
    assert latest_authoritative_state([{"context": "some/other", "id": 1, "state": "failure"}]) == "missing"
    from scripts.agent_os_aggregate_gate import evaluate_reuse

    assert evaluate_reuse([]) == (False, "missing")


@pytest.mark.parametrize(
    (
        "validate_authoritative", "validate_result", "event_name", "pr_draft",
        "validate_head_sha", "pr_head_sha", "expected",
    ),
    [
        ("true", "success", "pull_request", "false", SHA_A, SHA_A, (True, SHA_A)),
        ("true", "failure", "pull_request", "false", SHA_A, SHA_A, (True, SHA_A)),
        ("true", "success", "workflow_dispatch", "", SHA_A, "", (True, SHA_A)),
        # Do not replace missing or mismatched validation identity.
        ("true", "success", "pull_request", "false", SHA_A, SHA_B, (False, "")),
        ("true", "success", "pull_request", "false", "", SHA_A, (False, "")),
        ("true", "success", "pull_request", "false", "not-a-sha", SHA_A, (False, "")),
        ("true", "success", "pull_request", "true", SHA_A, SHA_A, (False, "")),
        ("true", "success", "push", "", SHA_A, "", (False, "")),
        # Explicit denial cannot be overridden.
        ("false", "skipped", "pull_request", "false", "", SHA_A, (False, "")),
        ("false", "success", "workflow_dispatch", "", SHA_A, "", (False, "")),
        # NC19 requires an actually skipped job, not merely empty output.
        ("", "skipped", "pull_request", "false", "", SHA_A, (True, SHA_A)),
        ("", "success", "pull_request", "false", "", SHA_A, (False, "")),
        ("", "failure", "pull_request", "false", "", SHA_A, (False, "")),
        ("", "cancelled", "pull_request", "false", "", SHA_A, (False, "")),
        ("", "", "pull_request", "false", "", SHA_A, (False, "")),
        ("", "skipped", "pull_request", "true", "", SHA_A, (False, "")),
        ("", "skipped", "workflow_dispatch", "", "", SHA_A, (False, "")),
        ("", "skipped", "push", "", "", "", (False, "")),
        ("yes", "skipped", "pull_request", "false", "", SHA_A, (False, "")),
        ("TRUE", "skipped", "pull_request", "false", "", SHA_A, (False, "")),
        ("", "skipped", "pull_request", "false", "", "not-a-sha", (False, "")),
        ("", "skipped", "pull_request", "false", "", "", (False, "")),
    ],
)
def test_resolve_terminal_authority_truth_table(
    validate_authoritative, validate_result, event_name, pr_draft,
    validate_head_sha, pr_head_sha, expected,
):
    assert resolve_terminal_authority(
        validate_authoritative=validate_authoritative,
        validate_result=validate_result,
        event_name=event_name,
        pr_draft=pr_draft,
        validate_head_sha=validate_head_sha,
        pr_head_sha=pr_head_sha,
    ) == expected


def test_resolve_terminal_authority_rejects_non_strings():
    with pytest.raises(TypeError):
        resolve_terminal_authority(validate_authoritative=None, event_name="pull_request", pr_draft="false")


def test_resolve_authority_cli_prints_github_output_lines(monkeypatch):
    env = dict(
        os.environ,
        VALIDATE_AUTHORITATIVE="",
        VALIDATE_JOB_RESULT="skipped",
        VALIDATE_HEAD_SHA="",
        EVENT_NAME="pull_request",
        PR_DRAFT="false",
        PR_HEAD_SHA=SHA_A,
    )
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "resolve-authority"],
        env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == f"authoritative=true\nhead_sha={SHA_A}\n"
    env["VALIDATE_JOB_RESULT"] = "success"
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "resolve-authority"],
        env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == "authoritative=false\nhead_sha=\n"
    env["VALIDATE_JOB_RESULT"] = "skipped"
    env["EVENT_NAME"] = "workflow_dispatch"
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "resolve-authority"],
        env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == "authoritative=false\nhead_sha=\n"


def test_resolve_authority_cli_fails_closed_when_inputs_dropped():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VALIDATE_", "EVENT_", "PR_"))}
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "resolve-authority"],
        env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == "authoritative=false\nhead_sha=\n"


def _gate_steps():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["aggregate-gate"]["steps"]


def test_workflow_resolves_terminal_authority_before_publishing():
    steps = _gate_steps()
    names = [s.get("name") for s in steps]
    resolver = names.index("Resolve terminal publication authority")
    publish = names.index("Publish terminal authoritative aggregate status")
    assert resolver < publish
    assert resolver > names.index("Check out repository")
    step = steps[resolver]
    assert step["id"] == "terminal_authority"
    assert "resolve-authority" in step["run"]
    assert "agent_os_aggregate_gate.py" in step["run"]
    # The resolver step is pure wiring: it must not carry gate-decision env
    # (existing tests require exactly two PLAN_RESULT gate steps).
    assert "PLAN_RESULT" not in step.get("env", {})
    assert step["env"]["VALIDATE_AUTHORITATIVE"] == "${{ needs.validate.outputs.authoritative }}"
    assert step["env"]["VALIDATE_JOB_RESULT"] == "${{ needs.validate.result }}"
    assert "VALIDATE_RESULT" not in step["env"]
    assert step["env"]["PR_HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    publish_step = steps[publish]
    assert publish_step["env"]["AUTHORITATIVE"] == "${{ steps.terminal_authority.outputs.authoritative }}"
    assert publish_step["env"]["STATUS_SHA"] == "${{ steps.terminal_authority.outputs.head_sha }}"


def test_nc19_resolver_output_feeds_error_status_for_skipped_aggregate():
    """End-to-end NC19 composition: the resolver's outputs for an explicitly
    skipped validate job on a non-Draft PR must feed an `error` terminal
    verdict bound to the event head SHA — the exact data flow the workflow
    runs (resolver step -> publish step). The frontend is a real success on
    the same head, so the error is attributable to the skipped aggregate
    alone. An empty authority output without an explicit skipped result must
    not reach this flow (see the truth table)."""
    authoritative, head_sha = resolve_terminal_authority(
        validate_authoritative="", validate_result="skipped",
        event_name="pull_request", pr_draft="false",
        validate_head_sha="", pr_head_sha=SHA_A,
    )
    assert (authoritative, head_sha) == (True, SHA_A)
    decision = decide_terminal_status(
        authoritative=authoritative, reused=False, validate_result="skipped",
        aggregate_outcome="",
    )
    assert decision is not None and decision.state == "error"
    # Same flow through the two CLI modes the workflow actually invokes.
    resolve_env = dict(
        os.environ, VALIDATE_AUTHORITATIVE="", VALIDATE_JOB_RESULT="skipped",
        VALIDATE_HEAD_SHA="", EVENT_NAME="pull_request", PR_DRAFT="false",
        PR_HEAD_SHA=SHA_A,
    )
    resolved = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "resolve-authority"],
        env=resolve_env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert resolved.stdout == f"authoritative=true\nhead_sha={SHA_A}\n"
    status_env = dict(
        os.environ, AUTHORITATIVE="true", VALIDATE_RESULT="skipped",
        FRONTEND_RESULT="success", FRONTEND_REQUIRED="true",
        FRONTEND_TESTED_SHA=SHA_A, FRONTEND_EXPECTED_SHA=SHA_A,
    )
    status = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
        env=status_env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(status.stdout)["state"] == "error"


@pytest.mark.parametrize("result", ["skipped", "cancelled"])
def test_nc19_skipped_or_cancelled_supersedes_reused_success(result):
    """A skipped/cancelled aggregate must publish `error` even when a prior
    success stands for the head: reuse suppresses re-publication only for a
    fresh success, never for a newer non-success disposition (#2761)."""
    decision = _decide(validate_result=result, reused=True, aggregate_outcome="")
    assert decision is not None and decision.state == "error"


# --- direct CKR6 evidence is a conjunct that can only close the gate (#4254) ---

from scripts.agent_os_aggregate_gate import CKR6_STATUS_CONTEXT, ckr6_evidence_state  # noqa: E402


def test_pending_ckr6_publishes_nothing_so_the_run_keeps_its_own_pending_status():
    assert _decide(ckr6_state="pending") is None
    assert _decide(ckr6_state="pending", reused=True, aggregate_outcome="skipped").state == "pending"
    assert evaluate_aggregate_gate("success", ckr6_state="pending")[0] is False


@pytest.mark.parametrize("ckr6", ["blocked", "", "Accepted", "accepted"])
def test_unaccepted_ckr6_closes_the_gate_even_for_reused_success(ckr6):
    assert evaluate_aggregate_gate("success", ckr6_state=ckr6)[0] is False
    for reused in (False, True):
        assert _decide(ckr6_state=ckr6, reused=reused).state == "error"


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_accepted_ckr6_cannot_replace_an_aggregate_result(result):
    assert evaluate_aggregate_gate(result, ckr6_state="accepted")[0] is False
    decision = _decide(validate_result=result, aggregate_outcome="", ckr6_state="accepted")
    assert decision.state != "success"


@pytest.mark.parametrize("autonomy,result,code", [
    ("", None, 0), ("", "blocked", 0), ("enabled", "accepted", 1), ("enabled", "not-applicable", 0),
    ("enabled", "pending", 1), ("enabled", "blocked", 1), ("enabled", None, 1),
])
def test_gate_cli_fails_closed_when_enabled_ckr6_result_is_lost(autonomy, result, code):
    env = dict(os.environ, VALIDATE_RESULT="success", FRONTEND_REQUIRED="false", CKR6_AUTONOMY=autonomy)
    env.pop("CKR6_RESULT", None)
    if result is not None:
        env["CKR6_RESULT"] = result
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py"],
        env=env, capture_output=True, text=True, cwd=str(ROOT),
    )
    assert done.returncode == code, done.stdout + done.stderr


def test_ckr6_cli_projects_status_list_from_stdin():
    row = {"id": 1, "context": "agent-os/ckr6-direct-aggregate", "state": "success",
           "creator": {"login": "writer[bot]", "id": 87000, "type": "Bot"}}
    env = dict(os.environ, CKR6_AUTONOMY="enabled", CKR6_STATUS_WRITER="writer[bot]", CKR6_STATUS_WRITER_ID="87000")
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "ckr6"], input=json.dumps([row]),
        env=env, capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert done.stdout == "ckr6_result=accepted\n"


def test_workflow_feeds_ckr6_result_to_both_decisions_without_new_permissions():
    gate = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["aggregate-gate"]
    assert gate["permissions"] == {"contents": "read", "statuses": "write"}
    steps = [s for s in gate["steps"] if "env" in s and "PLAN_RESULT" in s["env"]]
    assert len(steps) == 2
    for step in steps:
        assert step["env"]["CKR6_RESULT"] == "${{ steps.ckr6.outputs.ckr6_result }}"
        assert step["env"]["CKR6_AUTONOMY"] == "${{ vars.AGENT_OS_CKR6_AUTONOMY }}"
    names = [s.get("name") for s in gate["steps"]]
    assert names.index("Hold CKR6 aggregate until protected progression is verified") < names.index(
        "Publish terminal authoritative aggregate status")


@pytest.mark.parametrize("rows,expected", [
    ([], "not-applicable"),
    ([("success", "writer[bot]")], "accepted"),
    ([("pending", "writer[bot]")], "pending"),
    ([("failure", "writer[bot]")], "blocked"),
    ([("success", "github-actions[bot]")], "blocked"),
    ([("success", "mallory"), ("failure", "writer[bot]")], "blocked"),
])
def test_ckr6_status_projection(rows, expected):
    statuses = [{"id": 100 - i, "context": CKR6_STATUS_CONTEXT, "state": state, "creator": {"login": who, "id": 87000, "type": "Bot"}}
                for i, (state, who) in enumerate(rows)]
    assert ckr6_evidence_state(statuses, writer="writer[bot]", writer_id="87000", enabled=True) == expected
    assert ckr6_evidence_state(statuses, writer="writer[bot]", writer_id="87000", enabled=False) == "not-applicable"


def test_unconfigured_ckr6_writer_blocks_any_ckr6_status():
    rows = [{"id": 1, "context": CKR6_STATUS_CONTEXT, "state": "success", "creator": {"login": ""}}]
    assert ckr6_evidence_state(rows, writer="", enabled=True) == "blocked"


@pytest.mark.parametrize(("login", "configured_id", "creator"), [
    ("github-actions[bot]", "41898282", {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}),
    ("writer[bot]", "", {"login": "writer[bot]", "id": 87000, "type": "Bot"}),
    ("writer[bot]", "41898282", {"login": "writer[bot]", "id": 41898282, "type": "Bot"}),
    ("writer[bot]", "87000", {"login": "writer[bot]", "id": 87001, "type": "Bot"}),
    ("writer[bot]", "87000", {"login": "writer[bot]", "id": 87000, "type": "User"}),
    ("writer[bot]", "87000", {"login": "writer[bot]", "id": "87000", "type": "Bot"}),
])
def test_ckr6_status_writer_requires_dedicated_bot_identity(login, configured_id, creator):
    row = {"id": 1, "context": CKR6_STATUS_CONTEXT, "state": "success", "creator": creator}
    assert ckr6_evidence_state([row], writer=login, writer_id=configured_id, enabled=True) == "blocked"


@pytest.mark.parametrize("statuses", [{}, [None], [{"context": CKR6_STATUS_CONTEXT}],
    [{"context": CKR6_STATUS_CONTEXT, "id": 1}, {"context": CKR6_STATUS_CONTEXT, "id": 1}]])
def test_ckr6_status_projection_refuses_incomplete_or_ambiguous_data(statuses):
    assert ckr6_evidence_state(statuses, writer="writer[bot]", writer_id="87000", enabled=True) == "blocked"


@pytest.mark.parametrize(("mode", "event", "expected"), [
    ("enabled", "pull_request", "blocked"),
    ("enabled", "workflow_dispatch", "blocked"),
    ("enabled", "push", "not-applicable"),
    ("enabled", "schedule", "not-applicable"),
    ("", "pull_request", "not-applicable"),
])
def test_pr_workflow_does_not_consume_status_as_protected_ckr6(tmp_path, mode, event, expected):
    step = next(s for s in _gate_steps() if s.get("id") == "ckr6")
    assert "GH_TOKEN" not in step["env"]
    output = tmp_path / "output"
    done = subprocess.run(
        ["bash", "-c", step["run"]],
        env=dict(os.environ, CKR6_AUTONOMY=mode, EVENT_NAME=event, GITHUB_OUTPUT=str(output)),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    assert output.read_text() == f"ckr6_result={expected}\n"


# --- #4484: the duplicate-code gate is a conjunct bound to the same verdict SHA ---

_FRONTEND_OK = dict(frontend_result="success", frontend_required=True, frontend_tested_sha=SHA_A, frontend_expected_sha=SHA_A)


def _gate_with_duplicates(result, tested=SHA_A, required=True):
    return evaluate_aggregate_gate(
        "success", "success", **_FRONTEND_OK,
        duplicate=DuplicateEvidence(result, required, tested),
    )


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", "", "Success"])
def test_required_duplicate_gate_non_success_closes_gate_and_status(result):
    gate_open, message = _gate_with_duplicates(result)
    assert gate_open is False and "Duplicate-code gate" in message
    for reused in (False, True):
        decision = _decide(reused=reused, **_FRONTEND_OK,
                           duplicate=DuplicateEvidence(result, True, SHA_A))
        assert decision.state == ("failure" if result == "failure" else "error")
        assert len(decision.description) <= 140


def test_duplicate_gate_success_must_name_the_verdict_sha():
    assert _gate_with_duplicates("success")[0] is True
    assert _gate_with_duplicates("success", SHA_B)[0] is False
    assert _gate_with_duplicates("success", "")[0] is False
    assert _decide(**_FRONTEND_OK, duplicate=DuplicateEvidence("success", True, SHA_A)).state == "success"


def test_duplicate_gate_on_push_is_neutral_when_skipped_but_never_ignored_when_failed():
    assert _gate_with_duplicates("skipped", "", required=False)[0] is True
    assert _gate_with_duplicates("failure", "", required=False)[0] is False


def test_cli_fails_closed_when_the_duplicate_variables_are_dropped(monkeypatch):
    monkeypatch.setenv("VALIDATE_RESULT", "success")
    monkeypatch.setenv("PLAN_RESULT", "success")
    assert main() == 0
    for name in ("DUPLICATE_REQUIRED", "DUPLICATE_RESULT", "DUPLICATE_TESTED_SHA"):
        monkeypatch.delenv(name, raising=False)
    assert main() == 1
    done = subprocess.run(
        [sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
        env=dict(os.environ, AUTHORITATIVE="true", AGGREGATE_OUTCOME="success"),
        capture_output=True, text=True, cwd=str(ROOT), check=True,
    )
    assert json.loads(done.stdout)["state"] == "error"


def test_workflow_binds_the_duplicate_gate_to_both_gate_steps_and_the_exact_head():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    steps = [s for s in jobs["aggregate-gate"]["steps"] if "PLAN_RESULT" in s.get("env", {})]
    assert len(steps) == 2
    for step in steps:
        assert step["env"]["DUPLICATE_RESULT"] == "${{ needs.duplicate-code.result }}"
        assert step["env"]["DUPLICATE_REQUIRED"] == (
            "${{ github.event_name != 'push' && github.event_name != 'schedule' }}"
        )
        assert step["env"]["DUPLICATE_TESTED_SHA"] == "${{ needs.duplicate-code.outputs.tested_sha }}"
    job = jobs["duplicate-code"]
    # Every event that can mint a verdict runs it, Draft included; no condition can turn it off.
    assert job["if"] == jobs["frontend"]["if"]
    assert "needs" not in job and "continue-on-error" not in json.dumps(job)
    assert job["permissions"] == {"contents": "read"}
    assert job["env"]["EXPECTED_HEAD_SHA"] == jobs["frontend"]["env"]["EXPECTED_HEAD_SHA"]
    scan = next(step for step in job["steps"] if step.get("id") == "duplicates")
    script = scan["run"]
    assert "|| true" not in script
    assert script.index("duplicate_gate.sh") < script.index("tested_sha=")  # only a pass names a SHA
    upload = job["steps"][-1]
    assert upload["if"] == "${{ !cancelled() }}" and upload["with"]["if-no-files-found"] == "error"


# --- #3722: a PR without one valid primary issue cannot earn the required status ---


def test_linkage_failure_publishes_an_actionable_failure_not_infrastructure_error():
    decision = _decide(validate_result="failure", aggregate_outcome="skipped", linkage_outcome="failure")
    assert decision.state == "failure"
    assert "primary issue" in decision.description
    assert len(decision.description) <= 140


@pytest.mark.parametrize("outcome", ["", "success", "skipped", "cancelled"])
def test_linkage_outcome_never_improves_a_verdict(outcome):
    decision = _decide(validate_result="failure", aggregate_outcome="skipped", linkage_outcome=outcome)
    assert decision.state == "error"


def test_main_health_and_proven_test_failures_keep_their_own_verdict():
    withheld = _decide(validate_result="failure", aggregate_outcome="skipped",
                       main_health_outcome="failure", linkage_outcome="skipped")
    assert withheld.state == "pending"
    failed = _decide(validate_result="failure", aggregate_outcome="failure", linkage_outcome="success")
    assert "validation failed" in failed.description


def test_status_cli_reads_the_linkage_outcome():
    env = dict(os.environ, AUTHORITATIVE="true", VALIDATE_RESULT="failure", AGGREGATE_OUTCOME="skipped",
               LINKAGE_OUTCOME="failure", FRONTEND_REQUIRED="false", DUPLICATE_REQUIRED="false")
    done = subprocess.run([sys.executable, "scripts/agent_os_aggregate_gate.py", "status"],
                          env=env, capture_output=True, text=True, cwd=str(ROOT), check=True)
    assert "primary issue" in json.loads(done.stdout)["description"]


def test_workflow_binds_linkage_to_the_required_status():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    validate = jobs["validate"]
    steps = {step["name"]: step for step in validate["steps"]}
    names = list(steps)
    linkage = steps["Verify primary issue linkage"]
    # Every run that can publish the required status, and no other, is checked.
    assert linkage["if"] == steps["Publish authoritative aggregate pending status"]["if"]
    assert not linkage.get("continue-on-error")
    assert names.index("Install validation dependencies") < names.index("Verify primary issue linkage")
    # Ready reuse must not be able to skip it.
    assert names.index("Verify primary issue linkage") < names.index("Reuse exact-head Draft aggregate evidence")
    # The step asserts the linked:true verdict, not just exit 0, so a module
    # without an entry point cannot pass vacuously.
    assert "python -m scripts.agent_os_issue_acceptance.primary_pr_creation_admission" in linkage["run"]
    assert '--repository "$GITHUB_REPOSITORY" --pr-number "$PR_NUMBER"' in linkage["run"]
    assert """grep -q '"linked": true'""" in linkage["run"]
    assert linkage["env"]["PR_NUMBER"] == steps["Project exact-current main health"]["env"]["PR_NUMBER"]
    assert validate["permissions"]["issues"] == "read"
    assert validate["outputs"]["linkage_outcome"] == "${{ steps.linkage.outcome }}"
    publish = next(s for s in jobs["aggregate-gate"]["steps"]
                   if s["name"] == "Publish terminal authoritative aggregate status")
    assert publish["env"]["LINKAGE_OUTCOME"] == "${{ needs.validate.outputs.linkage_outcome }}"
