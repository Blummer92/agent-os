import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.agent_os_remote_validation import (
    SelectionInput,
    load_rule_map,
    select_validation_plan,
)
from scripts.agent_os_remote_validation.main_health import project_main_health
from scripts.agent_os_remote_validation.main_health_admission import (
    evaluate_final_validation_admission,
)


WORKFLOW = Path(".github/workflows/agent-os-validation.yml")

REPOSITORY = "Blummer92/agent-os"
CURRENT_MAIN = "1111111111111111111111111111111111111111"
STALE_BASE = "2222222222222222222222222222222222222222"
CANDIDATE_HEAD = "3333333333333333333333333333333333333333"
AGGREGATE_CHANGES = (".github/workflows/agent-os-validation.yml",)
FOCUSED_CHANGES = ("scripts/agent_os_remote_validation/selector.py",)
MANUAL_REVIEW_CHANGES = ("README.md",)


def _main_health_blockers(admission) -> tuple[str, ...]:
    """Mirror the `Project exact-current main health` step's freeze rule.

    The gate owns exactly one question, so only a `main-health.*` reason may
    freeze the run; candidate-evidence dispositions belong to their existing
    downstream owners.
    """
    return tuple(
        reason for reason in admission.reason_codes if reason.startswith("main-health.")
    )


def _admission(
    validation_conclusion: str,
    *,
    plan_base_sha: str = CURRENT_MAIN,
    evidence_sha: str | None = CURRENT_MAIN,
    changed_files: tuple[str, ...] = AGGREGATE_CHANGES,
    recovery_requested: bool = False,
):
    """Reproduce the workflow gate's composition exactly, offline."""
    plan = select_validation_plan(
        SelectionInput(
            repository=REPOSITORY,
            pull_request=2620,
            base_sha=plan_base_sha,
            head_sha=CANDIDATE_HEAD,
            changed_files=changed_files,
        ),
        load_rule_map(),
    )
    health = project_main_health(
        repository=REPOSITORY,
        current_main_sha=CURRENT_MAIN,
        evidence_sha=evidence_sha,
        validation_conclusion=validation_conclusion,
        recovery_requested=recovery_requested,
    )
    return evaluate_final_validation_admission(
        plan,
        None,
        main_health=health,
        current_base_sha=CURRENT_MAIN,
        current_head_sha=CANDIDATE_HEAD,
    )


def test_authoritative_aggregate_path_consumes_exact_main_health_before_candidate_run():
    text = WORKFLOW.read_text(encoding="utf-8")

    aggregate_job = text.split("  validate:\n", 1)[1]
    aggregate_command = "      - name: Run aggregate validation\n"
    assert aggregate_command in aggregate_job

    before_aggregate = aggregate_job.split(aggregate_command, 1)[0]
    assert "Project exact-current main health" in before_aggregate
    assert "evaluate_final_validation_admission" in before_aggregate
    assert "project_main_health" in before_aggregate
    assert "main-health.exact-main-red" in before_aggregate


def test_3351_main_health_wait_is_bounded_and_only_for_in_flight_evidence():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    assert "main_health_wait_seconds=900" in step
    assert "main_health_poll_seconds=30" in step
    assert 'if [ "$check_status" != "queued" ] && [ "$check_status" != "in_progress" ]; then' in step
    assert 'if [ "$main_health_elapsed_seconds" -ge "$main_health_wait_seconds" ]; then' in step
    assert 'sleep "$sleep_seconds"' in step
    assert "main_health_elapsed_seconds=$((main_health_elapsed_seconds + sleep_seconds))" in step


def test_3351_main_health_wait_rechecks_before_existing_classification():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    lookup = 'check-runs?check_name=Run%20aggregate%20validation&per_page=100'
    assert step.count(lookup) == 1
    assert step.index("while true; do") < step.index('check_conclusion="$(jq -r')
    assert step.index('check_conclusion="$(jq -r') < step.index('case "$check_status" in')


def test_3351_timeout_preserves_pending_fail_closed_classification():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    timeout = 'if [ "$main_health_elapsed_seconds" -ge "$main_health_wait_seconds" ]; then'
    pending = 'queued|in_progress)\n              validation_conclusion="pending"'
    assert timeout in step
    assert pending in step
    assert step.index(timeout) < step.index(pending)
    assert "main-health.validation-pending" in step


def test_3351_does_not_change_pr_concurrency_key():
    text = WORKFLOW.read_text(encoding="utf-8")
    concurrency = text.split("concurrency:", 1)[1].split("\njobs:", 1)[0]

    assert "cancel-in-progress:" in concurrency
    assert "github.event.pull_request.number" in concurrency
    assert "github.event.pull_request.head.sha" not in concurrency


def test_main_health_gate_is_fail_closed_for_unproven_current_main():
    text = WORKFLOW.read_text(encoding="utf-8")
    aggregate_job = text.split("  validate:\n", 1)[1]

    assert "main-health.validation-missing" in aggregate_job
    assert "main-health.validation-pending" in aggregate_job
    assert "main-health.infrastructure-unproven" in aggregate_job
    assert "ordinary final candidate aggregate blocked by exact-current main health" in aggregate_job


def test_focused_plan_job_remains_independent_of_main_health_gate():
    text = WORKFLOW.read_text(encoding="utf-8")
    plan_job, aggregate_job = text.split("  validate:\n", 1)

    assert "Run focused validation plan" in plan_job
    assert "Project exact-current main health" not in plan_job
    assert "Project exact-current main health" in aggregate_job


def test_healthy_current_main_does_not_freeze_any_candidate_profile():
    """Regression for the gate that froze every candidate (#2550).

    With healthy current main and no candidate evidence yet, the composed
    admission reports the candidate's own obligation: `require-aggregate` for an
    aggregate plan, `admission.focused-evidence-missing` for a focused plan, and
    `admission.selector-manual-review` for a manual-review plan. None of those is
    a main-health failure, so none of them may freeze this gate.
    """
    for changed_files in (AGGREGATE_CHANGES, FOCUSED_CHANGES, MANUAL_REVIEW_CHANGES):
        admission = _admission("success", changed_files=changed_files)
        assert _main_health_blockers(admission) == (), changed_files
        assert all(
            not reason.startswith("main-health.") for reason in admission.reason_codes
        ), changed_files


def test_healthy_current_main_reports_the_aggregate_obligation_it_is_about_to_run():
    admission = _admission("success")

    assert admission.status == "require-aggregate"
    assert admission.reason_codes == ("admission.aggregate-required",)
    assert _main_health_blockers(admission) == ()


def test_unhealthy_current_main_freezes_the_candidate_aggregate():
    admission = _admission("repository-failure")

    assert admission.status == "block"
    assert _main_health_blockers(admission) == ("main-health.exact-main-red",)


def test_bounded_recovery_lane_allows_only_explicit_recovery_projection():
    ordinary = _admission("repository-failure")
    recovery = _admission("repository-failure", recovery_requested=True)

    assert ordinary.status == "block"
    assert _main_health_blockers(ordinary) == ("main-health.exact-main-red",)
    assert recovery.status == "require-aggregate"
    assert _main_health_blockers(recovery) == ()


def test_workflow_recovery_binding_consumes_reusable_content_bound_authorization():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    assert "recovery_issue_reference" in step
    assert "evaluate_recovery_authorization" in step
    assert 'gh api "/repos/$GITHUB_REPOSITORY/issues/$recovery_issue_number"' in step
    assert 'repository_owner="${GITHUB_REPOSITORY%%/*}"' in step
    assert 'current_main_sha=os.environ["CURRENT_MAIN_SHA"]' in step
    assert 'pull_request=int(os.environ["PR_NUMBER"])' in step
    assert 'current_head_sha=os.environ["CANDIDATE_HEAD_SHA"]' in step
    assert 'main_check_details_url=os.environ["MAIN_CHECK_DETAILS_URL"]' in step
    assert '"main-health-changed-files.txt"' in step
    assert 'recovery_requested=os.environ["RECOVERY_REQUESTED"] == "true"' in step
    assert "recovery authorization rejected" in step


def test_workflow_has_no_historical_incident_specific_recovery_selector():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    assert "5fa6fe672c233344e041cbfeac20cfed20130b69" not in step
    assert "/actions/runs/36155587326/job/108139205339" not in step
    assert 'recovery_pr_number="2937"' not in step
    assert "tests/test_agent_os_host_runtime_install_workflow.py" not in step
    assert '[ "$validation_conclusion" = "repository-failure" ]' in step
    assert '[ "$CANDIDATE_BASE_SHA" = "$current_main_sha" ]' in step


def test_unproven_current_main_evidence_fails_closed():
    # Each pair is what the gate step actually produces: an absent check run
    # yields no evidence SHA, every other unproven conclusion keeps one.
    cases = (
        ("missing", None, "main-health.evidence-missing"),
        ("pending", CURRENT_MAIN, "main-health.validation-pending"),
        ("cancelled", CURRENT_MAIN, "main-health.validation-cancelled"),
        ("infrastructure-failure", CURRENT_MAIN, "main-health.infrastructure-unproven"),
    )
    for conclusion, evidence_sha, expected in cases:
        admission = _admission(conclusion, evidence_sha=evidence_sha)
        assert admission.status == "block", conclusion
        assert _main_health_blockers(admission) == (expected,), conclusion


def test_candidate_behind_current_main_is_branch_drift_not_a_main_health_block():
    """A base merely behind current main must not be reported as stale health.

    The gate selects the plan against exact-current main; selecting it against
    the candidate's recorded base made every behind candidate fail closed with
    `main-health.evidence-stale` even while main was green.
    """
    assert _main_health_blockers(_admission("success")) == ()

    misaligned = _admission("success", plan_base_sha=STALE_BASE)
    assert misaligned.status == "block"
    assert _main_health_blockers(misaligned) == ("main-health.evidence-stale",)


def test_gate_freeze_rule_matches_the_workflow_step():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    assert 'reason.startswith("main-health.")' in step
    assert "if main_health_blockers:" in step
    # The plan must be selected against exact-current main, not the stale base.
    assert 'base_sha=os.environ["CURRENT_MAIN_SHA"]' in step
    assert 'base_sha=os.environ["CANDIDATE_BASE_SHA"]' not in step


def test_recovery_runs_canonical_aggregate_on_trusted_main_without_dispatch():
    text = WORKFLOW.read_text(encoding="utf-8")
    jobs = yaml.safe_load(text)["jobs"]
    probe = jobs["reconcile-main"]
    assert "github.event_name == 'schedule'" in probe["if"]
    assert "github.ref == 'refs/heads/main'" in probe["if"]
    assert probe["permissions"] == {"actions": "read", "contents": "read"}
    assert "steps.inspect.outputs.needed" in probe["outputs"]["needed"]
    aggregate = jobs["validate"]
    assert aggregate["needs"] == ["reconcile-main"]
    assert "needs.reconcile-main.outputs.needed == 'true'" in aggregate["if"]
    assert aggregate["permissions"]["actions"] == "read"
    assert "Main validation not needed" in aggregate["name"]
    assert "gh workflow run" not in text
    assert "actions: write" not in text
    identity = next(step["run"] for step in aggregate["steps"]
                    if step["name"] == "Verify aggregate checkout identity")
    assert '"$checked_out_sha" == "$GITHUB_SHA"' in identity
    assert 'git/ref/heads/main' in identity


def test_main_health_lookup_filters_aggregate_check_server_side_before_page_limit():
    """Unrelated checks cannot evict exact-main aggregate evidence from page 1."""
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    assert (
        'check-runs?check_name=Run%20aggregate%20validation&per_page=100'
        in step
    )
    assert 'check-runs?per_page=100' not in step


@pytest.mark.parametrize(
    ("case", "needed", "ok"),
    [
        ("absent", True, True),
        ("push", False, True),
        ("stale", False, False),
        ("drift", False, False),
        ("provider-error", False, False),
        ("incomplete-history", False, False),
        ("previous-aggregate", False, True),
        ("known-aggregate", False, True),
        ("previous-noop", True, True),
        ("later-completed-aggregate", False, True),
        ("previous-no-jobs", False, False),
    ],
)
def test_scheduled_probe_uses_bounded_readback_only(tmp_path, case, needed, ok):
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (step,) = workflow["jobs"]["reconcile-main"]["steps"]
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
arg = sys.argv[2]
case = os.environ["CASE"]
sha = os.environ["GITHUB_SHA"]
if "/git/ref/heads/main" in arg:
    readings = Path(os.environ["READINGS"])
    current = int(readings.read_text()) if readings.exists() else 0
    readings.write_text(str(current + 1))
    print(("b" * 40) if case == "stale" or case == "drift" and current else sha)
elif arg.endswith("event=push&per_page=1"):
    if case == "provider-error":
        raise SystemExit(1)
    print(json.dumps({"total_count": int(case == "push")}))
elif "/check-runs?check_name=Run%20aggregate%20validation&per_page=100" in arg:
    rows = [{"details_url": "https://github.com/Blummer92/agent-os/actions/runs/99/job/35"}] if case == "known-aggregate" else []
    print(json.dumps({"total_count": len(rows), "check_runs": rows}))
elif arg.endswith("/actions/runs/99"):
    print(json.dumps({"id": 99, "head_sha": sha, "head_branch": "main",
                      "workflow_id": 314047915, "event": "schedule"}))
elif arg.endswith("event=schedule&per_page=100"):
    def row(id):
        return dict(id=id, head_sha=sha, head_branch="main", event="schedule",
                    workflow_id=314047915, status="completed")
    rows = [row(100)]
    if case.startswith("previous-"):
        rows.append(row(99))
    if case.startswith("later-"):
        rows.append(row(101))
    print(json.dumps({"total_count": len(rows) + int(case == "incomplete-history"),
                      "workflow_runs": rows}))
elif "/jobs?filter=all&per_page=100" in arg:
    jobs = [] if case == "previous-no-jobs" else [
        {"name": "Main validation not needed" if case == "previous-noop" else "Run aggregate validation"}
    ]
    print(json.dumps({"total_count": len(jobs), "jobs": jobs}))
else:
    raise SystemExit(91)
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    out = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CASE": case,
             "GITHUB_REPOSITORY": "Blummer92/agent-os", "GITHUB_SHA": "a" * 40,
             "GITHUB_RUN_ID": "100", "GITHUB_OUTPUT": str(out),
             "READINGS": str(tmp_path / "readings")},
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == ok, result.stderr
    assert out.exists() == needed
    if needed:
        assert out.read_text() == "needed=true\n"


def _summary_step_script() -> str:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (step,) = [
        step
        for step in workflow["jobs"]["validate"]["steps"]
        if step.get("name") == "Publish validation summary"
    ]
    return step["run"]


def _render_summary(tmp_path, **outcomes: str) -> str:
    summary = tmp_path / "summary.md"
    env = {
        "PATH": os.environ["PATH"],
        "GITHUB_SHA": CANDIDATE_HEAD,
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_STEP_SUMMARY": str(summary),
        "PR_HEAD_SHA": CANDIDATE_HEAD,
        "RUN_REQUIRED": "true",
        **outcomes,
    }
    completed = subprocess.run(
        ["bash", "-e", "-c", _summary_step_script()],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    # Unescaped backticks would execute words as commands and lose the label.
    assert "command not found" not in completed.stderr
    return summary.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("reason", "conclusion"),
    [
        ("main-health.validation-pending", "pending"),  # #2779 shape
        ("main-health.exact-main-red", "repository-failure"),  # #2768 shape
    ],
)
def test_2783_main_health_block_is_summarized_as_admission_not_candidate_failure(
    tmp_path, reason, conclusion
):
    rendered = _render_summary(
        tmp_path,
        MAIN_HEALTH_OUTCOME="failure",
        MAIN_HEALTH_CONCLUSION=conclusion,
        MAIN_HEALTH_REASONS=reason,
        AGGREGATE_OUTCOME="skipped",
    )

    assert f"- Failure class: `main-health-admission` (reason: `{reason}`;" in rendered
    assert f"exact-current main validation: `{conclusion}`" in rendered
    assert "Candidate aggregate tests were not executed" in rendered
    assert "candidate-aggregate" not in rendered
    assert "Aggregate step completed; verify test execution" not in rendered


def test_2783_missing_main_recovery_is_summarized_as_admission(tmp_path):
    rendered = _render_summary(
        tmp_path,
        MAIN_RECOVERY_STOP_OUTCOME="failure",
        AGGREGATE_OUTCOME="skipped",
    )

    assert "- Failure class: `main-health-admission` (reason: `main-health.validation-missing`;" in rendered
    assert "Aggregate step completed; verify test execution" not in rendered


def test_2783_real_candidate_failure_stays_classified_as_candidate(tmp_path):
    # #2762 shape: main is healthy and the candidate aggregate itself failed.
    rendered = _render_summary(
        tmp_path,
        MAIN_HEALTH_OUTCOME="success",
        MAIN_HEALTH_CONCLUSION="success",
        AGGREGATE_OUTCOME="failure",
    )

    assert "- Failure class: `candidate-aggregate`. Aggregate step failed; inspect JUnit and logs before classifying the failure." in rendered
    assert "main-health-admission" not in rendered
    assert "Aggregate step completed; verify test execution using JUnit and the manifest." in rendered


def test_2783_healthy_passing_run_reports_no_failure_class(tmp_path):
    rendered = _render_summary(
        tmp_path,
        MAIN_HEALTH_OUTCOME="success",
        MAIN_HEALTH_CONCLUSION="success",
        AGGREGATE_OUTCOME="success",
    )

    assert "Failure class" not in rendered
    assert "Aggregate step completed; verify test execution using JUnit and the manifest." in rendered


def test_2783_main_health_reason_is_published_before_the_step_can_fail():
    step = WORKFLOW.read_text(encoding="utf-8").split(
        "      - name: Project exact-current main health\n", 1
    )[1].split("\n      - name: ", 1)[0]

    conclusion_output = 'echo "validation_conclusion=$validation_conclusion" >> "$GITHUB_OUTPUT"'
    admission_projection = "from scripts.agent_os_remote_validation import ("
    assert conclusion_output in step
    assert admission_projection in step
    assert step.index(conclusion_output) < step.index(admission_projection)
    assert step.index('output.write("reason_codes="') < step.index("raise SystemExit(")
