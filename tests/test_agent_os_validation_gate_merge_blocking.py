import json
import os
import subprocess
import sys
from pathlib import Path

from tests.ci_aggregate_contract import assert_single_hosted_aggregate

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/agent-os-validation.yml"


def _workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _validate_job_header(content: str) -> str:
    start = content.index("  validate:\n")
    end = content.index("    runs-on:", start)
    return content[start:end]


def test_ready_for_review_event_rechecks_exact_head_gate() -> None:
    content = _workflow()
    pull_request = content.index("pull_request:")
    push = content.index("push:")
    trigger_block = content[pull_request:push]
    assert "ready_for_review" in trigger_block


def test_ready_pull_request_aggregate_gate_is_not_profile_skippable() -> None:
    header = _validate_job_header(_workflow())
    assert "github.event.pull_request.draft == false" in header
    assert "needs.plan.outputs.profile" not in header


def test_draft_pull_request_still_defers_automatic_aggregate_cost() -> None:
    header = _validate_job_header(_workflow())
    assert "github.event.pull_request.draft == false" in header
    assert "github.event_name != 'pull_request'" in header


def test_aggregate_command_remains_the_authoritative_gate_command() -> None:
    content = _workflow()
    assert_single_hosted_aggregate(ROOT)
    assert "name: Run aggregate validation" in content


def test_exact_head_final_candidate_dispatch_remains_available_for_drafts() -> None:
    content = _workflow()
    assert "workflow_dispatch:" in content
    assert 'echo "mode=final-candidate" >> "$GITHUB_OUTPUT"' in content
    assert 'if [ "$GITHUB_SHA" != "$EXPECTED_HEAD_SHA" ]' in content
    assert "dispatch the workflow on a ref resolving to the exact PR head" in content


def test_ready_event_does_not_cancel_equivalent_in_flight_same_pr_validation() -> None:
    content = _workflow()
    assert (
        "cancel-in-progress: ${{ github.event_name == 'pull_request' "
        "&& github.event.action != 'ready_for_review' }}"
    ) in content


def _steps() -> dict:
    workflow = yaml.safe_load(_workflow())
    return {step["name"]: step for step in workflow["jobs"]["validate"]["steps"]}


def test_ready_publishes_fresh_pending_and_reuses_only_verified_exact_head_aggregate() -> None:
    """#3690 reverses #4059 for the aggregate step only.

    Ready still publishes its own pending status unconditionally and runs the
    plan, frontend and main-health checks; the aggregate step alone is skipped,
    and only when the reuse step verified exact-head Draft evidence.
    """
    content = _workflow()
    steps = _steps()
    names = list(steps)
    assert "aggregate_evidence" not in content
    assert "Reuse valid exact-head aggregate evidence" not in steps
    assert steps["Publish authoritative aggregate pending status"]["if"] == (
        "${{ steps.authority.outputs.authoritative == 'true' }}"
    )
    reuse = steps["Reuse exact-head Draft aggregate evidence"]
    assert reuse["id"] == "reuse"
    assert reuse["if"] == (
        "${{ github.event_name == 'pull_request' && github.event.action == 'ready_for_review' "
        "&& steps.authority.outputs.authoritative == 'true' }}"
    )
    assert reuse["run"].strip() == 'python3 scripts/agent_os_ready_aggregate_reuse.py >> "$GITHUB_OUTPUT"'
    assert not reuse.get("continue-on-error")
    assert reuse["env"]["PENDING_STATUS_ID"] == "${{ steps.pending_status.outputs.id }}"
    assert reuse["env"]["AUTHORITY_HEAD_SHA"] == "${{ steps.authority.outputs.head_sha }}"
    assert names.index("Publish authoritative aggregate pending status") < names.index(
        "Reuse exact-head Draft aggregate evidence"
    ) < names.index("Run aggregate validation")
    assert steps["Run aggregate validation"]["if"] == "${{ steps.reuse.outputs.reused != 'true' }}"
    assert_single_hosted_aggregate(ROOT)
    outputs = yaml.safe_load(content)["jobs"]["validate"]["outputs"]
    assert outputs["aggregate_outcome"] == (
        "${{ steps.reuse.outputs.reused == 'true' && 'success' || steps.aggregate.outcome }}"
    )
    assert outputs["aggregate_reused_from_run"] == (
        "${{ steps.reuse.outputs.reused == 'true' && steps.reuse.outputs.source_run_id || '' }}"
    )
    terminal = yaml.safe_load(content)["jobs"]["aggregate-gate"]["steps"]
    publish = next(step for step in terminal if step["name"] == "Publish terminal authoritative aggregate status")
    assert "REUSED" not in publish["env"]
    assert publish["env"]["AGGREGATE_REUSED_FROM_RUN"] == "${{ needs.validate.outputs.aggregate_reused_from_run }}"


def test_draft_dispatch_main_push_and_schedule_never_reuse() -> None:
    reuse = _steps()["Reuse exact-head Draft aggregate evidence"]
    assert "github.event.action == 'ready_for_review'" in reuse["if"]
    assert "github.event_name == 'pull_request'" in reuse["if"]


def test_pending_supersedes_prior_green_before_current_tests(tmp_path: Path) -> None:
    """Execute the actual pending shell using a local-only GitHub CLI stub."""
    statuses = tmp_path / "statuses.json"
    statuses.write_text(json.dumps([_status(1, "success")]), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[:3] == ['api', '-X', 'POST']\n"
        "assert args[3] == '/repos/Blummer92/agent-os/statuses/' + os.environ['STATUS_SHA']\n"
        "assert 'state=pending' in args and 'context=agent-os/authoritative-aggregate' in args\n"
        "path = pathlib.Path(os.environ['GH_FIXTURE'])\n"
        "statuses = json.loads(path.read_text())\n"
        "statuses.append(dict(id=2, state='pending', context='agent-os/authoritative-aggregate',\n"
        "                     creator=dict(login='github-actions[bot]', id=41898282)))\n"
        "path.write_text(json.dumps(statuses))\n"
        "assert args[-2:] == ['--jq', '.id']\n"
        "print(2)\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    steps = _steps()
    names = list(steps)
    pending_name = "Publish authoritative aggregate pending status"
    # The shell step below must actually be admitted even with prior success.
    assert steps[pending_name]["if"] == "${{ steps.authority.outputs.authoritative == 'true' }}"
    assert not steps[pending_name].get("continue-on-error")
    assert names.index(pending_name) < names.index("Check out repository")
    assert names.index(pending_name) < names.index("Run aggregate validation")
    subprocess.run(
        ["bash", "-c", steps[pending_name]["run"]],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GH_FIXTURE": str(statuses),
            "GITHUB_OUTPUT": str(tmp_path / "outputs"),
            "GITHUB_REPOSITORY": "Blummer92/agent-os",
            "STATUS_SHA": "d3501c232181963deda648483c9c65f4290f8ba7",
            "TARGET_URL": "https://example.invalid/actions/runs/123",
        },
        check=True,
    )
    from scripts.agent_os_aggregate_gate import latest_authoritative_state

    assert latest_authoritative_state(json.loads(statuses.read_text())) == "pending"
    assert (tmp_path / "outputs").read_text() == "id=2\n"


def test_dispatch_modes_keep_their_authority_contract() -> None:
    steps = _steps()
    admission = steps["Admit exact-head Draft final candidate"]
    authority = steps["Resolve authoritative candidate identity"]
    assert admission["if"] == "${{ github.event_name == 'workflow_dispatch' }}"
    for mode in ("diagnostic", "final-candidate", "ready-recovery"):
        assert f"mode={mode}" in admission["run"]
    assert "DISPATCH_MODE" in authority["env"] and 'echo "authoritative=false"' in authority["run"]
    assert "run_required" not in admission["if"]


def _status(status_id: int, state: str, context: str = "agent-os/authoritative-aggregate") -> dict:
    # Created by whichever source the identity contract binds in this phase.
    from scripts.agent_os_aggregate_gate import AUTHORITATIVE_PUBLISHER as source

    return {"id": status_id, "state": state, "context": context,
            "creator": {"login": source.login, "id": source.user_id}}


# (statuses newest-first as GitHub returns them, expected state, run_required)
REUSE_MATRIX = [
    ([], "missing", "true"),
    ([_status(1, "success")], "success", "false"),
    ([_status(2, "pending"), _status(1, "success")], "pending", "true"),
    # #2761: older success -> newer failure must not be reused.
    ([_status(2, "failure"), _status(1, "success")], "failure", "true"),
    ([_status(2, "error"), _status(1, "success")], "error", "true"),
    # Newer success after a failure is the governing evidence.
    ([_status(3, "success"), _status(2, "failure")], "success", "false"),
    # Ordering of the response must not matter; the highest id governs.
    ([_status(1, "success"), _status(2, "failure")], "failure", "true"),
    # Other contexts never count, however new or green.
    ([_status(9, "success", "ci/other")], "missing", "true"),
    ([_status(9, "success", "ci/other"), _status(2, "failure")], "failure", "true"),
]


@pytest.mark.parametrize("statuses,state,run_required", REUSE_MATRIX)
def test_latest_authoritative_status_helper_preserves_history_ordering(
    statuses: list[dict], state: str, run_required: str
) -> None:
    from scripts.agent_os_aggregate_gate import evaluate_reuse

    assert evaluate_reuse(statuses) == (run_required == "false", state)


_SHA = "a" * 40
_TARGET = "https://github.com/Blummer92/agent-os/actions/runs/123"


def _terminal_status(tmp_path: Path, statuses: list[dict], *,
                     pending_id: str = "10", outcome: str = "success",
                     read_failure: bool = False) -> tuple[subprocess.CompletedProcess, list[dict]]:
    """Replay the exact terminal shell and real gate CLI with a disk-only fake gh."""
    fixture = tmp_path / "terminal-statuses.json"
    fixture.write_text(json.dumps(statuses), encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
repo = os.environ["GITHUB_REPOSITORY"]
sha = os.environ["STATUS_SHA"]
store = pathlib.Path(os.environ["GH_FIXTURE"])
statuses = json.loads(store.read_text())
if args[:2] == ["api", "--paginate"]:
    assert args[2:] == [f"/repos/{repo}/commits/{sha}/statuses?per_page=100"]
    if os.environ["READ_FAILURE"] == "yes":
        sys.exit(1)
    print(json.dumps(statuses[:2]))
    print(json.dumps(statuses[2:]))
elif args[:3] == ["api", "-X", "POST"]:
    assert args[3] == f"/repos/{repo}/statuses/{sha}"
    fields = dict(item.split("=", 1) for item in args[5::2])
    statuses.append(dict(id=1 + max((row["id"] for row in statuses), default=0), **fields))
    store.write_text(json.dumps(statuses))
else:
    raise AssertionError(args)
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    job = yaml.safe_load(_workflow())["jobs"]["aggregate-gate"]
    step = next(s for s in job["steps"] if s["name"] == "Publish terminal authoritative aggregate status")
    env = dict(
        os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", GH_FIXTURE=str(fixture),
        GITHUB_REPOSITORY="Blummer92/agent-os", STATUS_SHA=_SHA, TARGET_URL=_TARGET,
        PENDING_STATUS_ID=pending_id, READ_FAILURE="yes" if read_failure else "no",
        AUTHORITATIVE="true", VALIDATE_RESULT=outcome, AGGREGATE_OUTCOME=outcome,
        PLAN_RESULT="success", FRONTEND_RESULT="success", FRONTEND_REQUIRED="true",
        FRONTEND_EXPECTED_SHA=_SHA, FRONTEND_TESTED_SHA=_SHA,
        DUPLICATE_RESULT="success", DUPLICATE_REQUIRED="true", DUPLICATE_TESTED_SHA=_SHA,
        MAIN_HEALTH_OUTCOME="", MAIN_RECOVERY_STOP_OUTCOME="", REUSED="false",
    )
    result = subprocess.run(["bash", "-c", step["run"]], cwd=ROOT, env=env, capture_output=True, text=True)
    return result, json.loads(fixture.read_text())


def _own_pending() -> dict:
    return dict(_status(10, "pending"), target_url=_TARGET)


def test_late_old_success_cannot_overwrite_already_published_ready_failure(tmp_path: Path) -> None:
    # Deliberately put the governing status on the second provider page.
    statuses = [_status(15, "success", "ci/unrelated"), _own_pending(),
                _status(11, "pending"), _status(12, "failure")]
    result, after = _terminal_status(tmp_path, statuses)
    assert result.returncode != 0, after
    assert after == statuses
    assert "no longer owns" in result.stderr


def test_terminal_accepts_own_current_pending_and_ignores_other_contexts(tmp_path: Path) -> None:
    statuses = [_own_pending(), _status(15, "failure", "ci/unrelated")]
    result, after = _terminal_status(tmp_path, statuses)
    assert result.returncode == 0, result.stderr
    assert after[-1]["state"] == "success"


@pytest.mark.parametrize("pending_id,read_failure,replace_url", [
    ("", False, False), ("10", True, False), ("10", False, True),
])
def test_terminal_success_fails_closed_without_current_owned_receipt(
    tmp_path: Path, pending_id: str, read_failure: bool, replace_url: bool,
) -> None:
    statuses = [_own_pending()]
    if replace_url:
        statuses[0]["target_url"] = "https://github.com/Blummer92/agent-os/actions/runs/124"
    result, after = _terminal_status(tmp_path, statuses, pending_id=pending_id, read_failure=read_failure)
    assert result.returncode != 0, after
    assert after == statuses


def test_terminal_failure_stays_available_when_pending_was_not_established(tmp_path: Path) -> None:
    result, after = _terminal_status(tmp_path, [], pending_id="", outcome="failure")
    assert result.returncode == 0, result.stderr
    assert after[-1]["state"] == "failure"


# --- #3722: a body edit after validation withdraws the required status -----

CKR6_WORKFLOW = ROOT / ".github/workflows/agent-os-ckr6-mutation-gate.yml"
HEAD_SHA = "d3501c232181963deda648483c9c65f4290f8ba7"
RUN_URL = "https://github.com/Blummer92/agent-os/actions/runs/9/attempts/1"


def _withdrawal_job() -> dict:
    return yaml.safe_load(CKR6_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["linkage-withdrawal"]


def _run_with_statuses(tmp_path: Path, script: str, statuses: list[dict], **env: str):
    """Run workflow shell against a local GitHub CLI stub that stores statuses."""
    store = tmp_path / "statuses.json"
    store.write_text(json.dumps(statuses), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "path = pathlib.Path(os.environ['GH_FIXTURE'])\n"
        "rows = json.loads(path.read_text())\n"
        "sha = os.environ['STATUS_SHA']\n"
        "if 'POST' in args:\n"
        "    assert f'/repos/Blummer92/agent-os/statuses/{sha}' in args\n"
        "    fields = dict(a.split('=', 1) for a in args if '=' in a)\n"
        "    row = dict(fields, id=max([r['id'] for r in rows], default=0) + 1)\n"
        "    row['creator'] = dict(login='github-actions[bot]', id=41898282)\n"
        "    path.write_text(json.dumps([row] + rows))\n"
        "else:\n"
        "    assert any(a.startswith(f'/repos/Blummer92/agent-os/commits/{sha}/statuses') for a in args)\n"
        "    print(json.dumps(rows))\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", script], cwd=ROOT, capture_output=True, text=True,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_FIXTURE": str(store),
             "GITHUB_REPOSITORY": "Blummer92/agent-os", "STATUS_SHA": HEAD_SHA,
             "TARGET_URL": RUN_URL, **env},
    )
    return done, json.loads(store.read_text(encoding="utf-8"))


def _withdraw_script() -> str:
    return next(s for s in _withdrawal_job()["steps"]
                if s.get("name") == "Withdraw the authoritative aggregate status")["run"]


@pytest.mark.parametrize("standing", ["success", "pending"])
def test_link_removed_after_validation_withdraws_the_standing_status(tmp_path: Path, standing: str) -> None:
    from scripts.agent_os_aggregate_gate import latest_authoritative_state

    done, rows = _run_with_statuses(tmp_path, _withdraw_script(), [_status(1, standing)])
    assert done.returncode == 0, done.stderr
    assert latest_authoritative_state(rows) == "failure"
    assert len(rows[0]["description"]) <= 140


@pytest.mark.parametrize("statuses", [
    [], [_status(1, "failure")], [_status(1, "error")], [_status(1, "success", "agent-os/other")],
])
def test_withdrawal_adds_nothing_when_no_validation_stands(tmp_path: Path, statuses: list[dict]) -> None:
    done, rows = _run_with_statuses(tmp_path, _withdraw_script(), statuses)
    assert done.returncode == 0, done.stderr
    assert rows == statuses


def test_withdrawal_during_a_run_stops_that_run_from_publishing_success(tmp_path: Path) -> None:
    """The existing pending-ownership check honours a withdrawal made mid-run."""
    gate = yaml.safe_load(_workflow())["jobs"]["aggregate-gate"]["steps"]
    publish = next(s for s in gate if s["name"] == "Publish terminal authoritative aggregate status")["run"]
    pending = _status(1, "pending") | {"target_url": RUN_URL}
    green = {"AUTHORITATIVE": "true", "VALIDATE_RESULT": "success", "AGGREGATE_OUTCOME": "success",
             "FRONTEND_REQUIRED": "false", "DUPLICATE_REQUIRED": "false", "PENDING_STATUS_ID": "1"}
    (tmp_path / "a").mkdir()
    done, rows = _run_with_statuses(tmp_path / "a", publish, [pending], **green)
    assert done.returncode == 0 and rows[0]["state"] == "success", done.stderr
    (tmp_path / "b").mkdir()
    done, rows = _run_with_statuses(tmp_path / "b", publish, [_status(2, "failure"), pending], **green)
    assert done.returncode == 1
    assert rows[0]["state"] == "failure"


def test_withdrawal_job_can_only_close_the_gate_and_runs_trusted_code() -> None:
    document = yaml.safe_load(CKR6_WORKFLOW.read_text(encoding="utf-8"))
    assert "edited" in document[True]["pull_request"]["types"]
    job = _withdrawal_job()
    condition = " ".join(job["if"].split())
    for clause in ("github.event.pull_request.state == 'open'", "github.event.pull_request.base.ref == 'main'"):
        assert clause in condition
    # Only edited/reopened can leave a standing status stale. A synchronize
    # cancelling an edit's run is safe: the new head has no standing status
    # and its own validation runs the linkage step. Running withdrawal on
    # synchronize instead races that validation's pending status.
    assert document["concurrency"]["cancel-in-progress"] is True
    assert "github.event.action == 'edited'" in condition
    assert "github.event.action == 'reopened'" in condition
    assert job["permissions"] == {
        "contents": "read", "issues": "read", "pull-requests": "read", "statuses": "write"}
    assert not job.get("continue-on-error")
    steps = job["steps"]
    # The write token never runs pull request code.
    assert steps[0]["with"] == {
        "ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}
    check = next(s for s in steps if s.get("name") == "Verify primary issue linkage")
    assert "scripts.agent_os_issue_acceptance.primary_pr_creation_admission" in check["run"]
    withdraw = steps[-1]
    assert withdraw["if"] == "${{ failure() }}"
    assert "state=failure" in withdraw["run"]
    assert "state=success" not in json.dumps(job) and "state=pending" not in json.dumps(job)
    # No other job in this workflow gained write access.
    assert "write" not in document["permissions"].values()
    for name, other in document["jobs"].items():
        if name != "linkage-withdrawal":
            assert "write" not in (other.get("permissions") or {}).values(), name


def test_withdrawal_check_runs_with_only_its_installed_dependency(tmp_path: Path) -> None:
    """An undeclared import would crash the check and withdraw correctly linked PRs."""
    installs = [s["run"] for s in _withdrawal_job()["steps"] if "pip install" in s.get("run", "")]
    assert installs == ['python -m pip install "PyYAML==6.0.3"']
    (tmp_path / "yaml").symlink_to(Path(yaml.__file__).parent)
    done = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.agent_os_issue_acceptance.primary_pr_creation_admission",
         "--repository", "other/repo", "--pr-number", "1"],
        cwd=ROOT, capture_output=True, text=True,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(tmp_path)})
    assert done.returncode == 1, done.stderr
    assert json.loads(done.stdout)["reason_code"] == "repository-not-allowed"


def test_withdrawal_verify_step_asserts_the_linked_verdict() -> None:
    # F3: exit 0 alone is vacuous when the module on main has no entry
    # point; the step must assert the linked:true JSON verdict.
    verify = next(s for s in _withdrawal_job()["steps"]
                  if s.get("name") == "Verify primary issue linkage")
    assert "python -m scripts.agent_os_issue_acceptance.primary_pr_creation_admission" in verify["run"]
    assert """grep -q '"linked": true'""" in verify["run"]


def test_withdrawal_runs_only_when_a_standing_status_can_be_stale() -> None:
    # synchronize/opened carry a new head with no standing status; running
    # withdrawal there races the Validation Gate pending status and blocks
    # the terminal publisher from owning it.
    condition = _withdrawal_job()["if"]
    assert "github.event.action == 'edited'" in condition
    assert "github.event.action == 'reopened'" in condition
    assert "synchronize" not in condition
