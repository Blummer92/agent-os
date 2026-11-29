from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]


def config(name):
    return yaml.load(
        (ROOT / ".github" / "workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def test_main_ready_route_unchanged():
    event = config("agent-os-validation.yml")["on"]["pull_request"]
    assert event["branches"] == ["main"]
    assert "ready_for_review" in event["types"]


def test_stacked_aggregate_route_exists():
    path = ROOT / ".github/workflows/agent-os-stacked-validation.yml"
    assert path.exists(), "Ready stack has no aggregate validation route"
    spec = config(path.name)
    assert set(spec["on"]) == {"workflow_dispatch"}
    assert spec["permissions"] == {}
    assert "statuses" not in {
        key for job in spec["jobs"].values() for key in job["permissions"]
    }


import copy

import pytest

from scripts.agent_os_stacked_validation import (
    REPO,
    Target,
    Refused,
    changed_files,
    prior_success,
    execution_artifacts,
    verify,
)


@pytest.fixture
def scenario():
    target = Target(4174, "b" * 40, "a" * 40, "c" * 40, "Blummer92")
    branch = "ci/shared-source-inventory-20261128"
    candidate = "ci/example"
    repo = {"full_name": REPO}
    owner = {"login": target.owner}
    main = {"ref": "main", "repo": repo}
    base = {"ref": branch, "sha": target.base, "repo": repo}
    head = {"ref": candidate, "sha": target.head, "repo": repo}
    objects = {
        "git/ref/heads/main": {"object": {"sha": target.workflow_sha}},
        "git/ref/heads/" + branch: {"object": {"sha": target.base}},
        "git/ref/heads/" + candidate: {"object": {"sha": target.head}},
        "pulls/4174": dict(
            number=4174,
            state="open",
            draft=False,
            user=owner,
            base=base,
            head=head,
            changed_files=1,
        ),
        "pulls/4172": dict(
            number=4172, state="open", draft=False, user=owner, base=main, head=base
        ),
    }
    return target, copy.deepcopy(objects)


def test_stacked_ready_verified_but_draft_refused(scenario):
    target, values = scenario
    values["pulls/4174"]["draft"] = True
    with pytest.raises(Refused, match="Ready"):
        verify(target, values.__getitem__)
    values["pulls/4174"]["draft"] = False
    assert verify(target, values.__getitem__)["number"] == 4174


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("unapproved", "not approved"),
        ("head", "stale head"),
        ("head-moved", "stale head"),
        ("base", "stale base"),
        ("branch-rewritten", "stale base"),
        ("workflow-changed", "current main"),
        ("owner", "not owned"),
        ("external", "canonical repository"),
        ("dependency-closed", "approved open dependency"),
    ],
)
def test_refuses_untrusted_stale_or_unavailable_route(scenario, fault, reason):
    target, values = scenario
    p = values["pulls/4174"]
    if fault == "unapproved":
        p["base"] = {**p["base"], "ref": "ci/unapproved"}
    elif fault == "head":
        p["head"]["sha"] = "d" * 40
    elif fault == "head-moved":
        values["git/ref/heads/ci/example"]["object"]["sha"] = "d" * 40
    elif fault == "base":
        p["base"]["sha"] = "d" * 40
    elif fault == "branch-rewritten":
        values["git/ref/heads/ci/shared-source-inventory-20261128"]["object"]["sha"] = (
            "d" * 40
        )
    elif fault == "workflow-changed":
        values["git/ref/heads/main"]["object"]["sha"] = "d" * 40
    elif fault == "owner":
        p["user"]["login"] = "other"
    elif fault == "external":
        p["head"]["repo"] = {"full_name": "other/fork"}
    elif fault == "dependency-closed":
        values["pulls/4172"]["state"] = "closed"
    with pytest.raises(Refused, match=reason):
        verify(target, values.__getitem__)


def test_rename_and_complete_file_population(scenario):
    _, values = scenario
    pr = values["pulls/4174"]
    assert changed_files(
        pr, [[{"status": "renamed", "filename": "new", "previous_filename": "old"}]]
    ) == ("new", "old")
    with pytest.raises(Refused, match="incomplete"):
        changed_files(pr, [[]])


@pytest.fixture
def completed(scenario):
    target, _ = scenario
    steps = [
        dict(name=name, status="completed", conclusion="success")
        for name in (
            "Run aggregate validation",
            "Run applicable frontend checks",
            "Upload aggregate JUnit",
            "Upload branch coverage",
        )
    ]
    jobs = [
        dict(
            name="Run stacked aggregate",
            status="completed",
            conclusion="success",
            run_id=10,
            head_sha=target.workflow_sha,
            steps=steps,
        )
    ]
    artifacts = [
        dict(
            name=f"stacked-{kind}-{target.pr}-{target.head}-1",
            expired=False,
            size_in_bytes=1,
            id=index,
            workflow_run={"id": 10, "head_sha": target.workflow_sha},
        )
        for index, kind in enumerate(("junit", "coverage", "completion"), start=101)
    ]
    run = dict(
        id=10,
        event="workflow_dispatch",
        head_branch="main",
        head_sha=target.workflow_sha,
        display_title=target.title,
        actor={"login": target.owner},
        run_attempt=1,
        conclusion="success",
    )
    return target, jobs, artifacts, run


def api(jobs, artifacts, runs=()):
    def get(path):
        if "/jobs?" in path:
            return dict(jobs=jobs, total_count=len(jobs))
        if "/artifacts?" in path:
            return dict(artifacts=artifacts, total_count=len(artifacts))
        if "/runs?" in path:
            return dict(workflow_runs=runs)
        raise AssertionError(path)

    return get


@pytest.mark.parametrize(
    "mutation",
    ["missing", "skipped", "no-junit", "expired", "wrong-attempt", "duplicate"],
)
def test_incomplete_result_is_never_evidence(completed, mutation):
    target, jobs, artifacts, _ = completed
    if mutation == "missing":
        jobs.clear()
    elif mutation == "skipped":
        jobs[0]["steps"][0]["conclusion"] = "skipped"
    elif mutation == "expired":
        artifacts[0]["expired"] = True
    elif mutation == "no-junit":
        artifacts.pop(0)
    elif mutation == "wrong-attempt":
        artifacts[1]["name"] = f"stacked-coverage-{target.pr}-{target.head}-2"
    else:
        artifacts.append(dict(artifacts[0]))
    assert not execution_artifacts(api(jobs, artifacts), target, 10, 1, completion=True)


def archived_completion(target, artifacts, *, override=None):
    import hashlib
    import io
    import zipfile
    from scripts.agent_os_stacked_validation import canonical_bytes, completion_payload

    payload = completion_payload(
        target,
        "d" * 64,
        10,
        1,
        {
            "junit": artifacts[0],
            "coverage": artifacts[1],
        },
    )
    if override is not None:
        payload.update(override)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as zipped:
        zipped.writestr("stacked-completion.json", canonical_bytes(payload) + b"\n")
    data = stream.getvalue()
    artifacts[-1].update(
        size_in_bytes=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest()
    )

    def download(identity):
        assert identity == artifacts[-1]["id"]
        return data

    return download


def test_duplicates_reuse_only_an_exact_completed_dispatch(completed):
    target, jobs, artifacts, run = completed
    download = archived_completion(target, artifacts)
    assert (
        prior_success(target, api(jobs, artifacts, [run]), 11, "d" * 64, download) == 10
    )
    assert (
        prior_success(target, api(jobs, artifacts, [run]), 10, "d" * 64, download)
        is None
    )
    assert (
        prior_success(target, api([], artifacts, [run]), 11, "d" * 64, download) is None
    )
    for invalid in (
        {**run, "head_sha": "d" * 40},
        {**run, "display_title": "other base"},
        {**run, "event": "pull_request"},
        {**run, "head_branch": "ci/other"},
        {**run, "run_attempt": True},
        {**run, "run_attempt": 0},
    ):
        assert (
            prior_success(
                target, api(jobs, artifacts, [invalid]), 11, "d" * 64, download
            )
            is None
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("base_sha", "b" * 40),
        ("head_sha", "a" * 40),
        ("run_id", 99),
        ("attempt", 2),
        ("plan_sha256", "e" * 64),
        ("junit_artifact_id", 99),
        ("pr", True),
    ],
)
def test_retained_receipt_cannot_substitute_a_different_execution(
    completed, field, value
):
    target, jobs, artifacts, run = completed
    download = archived_completion(target, artifacts, override={field: value})
    assert (
        prior_success(target, api(jobs, artifacts, [run]), 11, "d" * 64, download)
        is None
    )


def test_receipt_digest_and_complete_api_populations_are_required(completed):
    target, jobs, artifacts, run = completed
    download = archived_completion(target, artifacts)
    assert (
        prior_success(
            target,
            api(jobs, artifacts, [run]),
            11,
            "d" * 64,
            lambda i: download(i) + b"broken",
        )
        is None
    )
    get = api(jobs, artifacts, [run])

    def partial(url):
        reply = get(url)
        if "/artifacts?" in url:
            reply["total_count"] += 1
        return reply

    assert not execution_artifacts(partial, target, 10, 1, completion=True)


def test_workflow_isolated_from_required_status_and_checks_actual_execution():
    old = config("agent-os-validation.yml")
    assert "aggregate-gate" in old["jobs"]
    assert old["jobs"]["aggregate-gate"]["permissions"]["statuses"] == "write"
    spec = config("agent-os-stacked-validation.yml")
    assert all(
        value == "read"
        for job in spec["jobs"].values()
        for value in job["permissions"].values()
    )
    assert spec["concurrency"]["cancel-in-progress"] == "false"
    jobs = spec["jobs"]
    assert jobs["complete"]["needs"] == ["admit", "validate"]
    assert "needs.admit.outputs.reuse == ''" in jobs["validate"]["if"]
    assert "if" not in jobs["admit"]  # unauthorized input fails, not a green all-skip
    assert "refs/heads/main" in jobs["admit"]["steps"][0]["run"]
    script = "\n".join(
        step.get("run", "") for job in jobs.values() for step in job["steps"]
    )
    assert 'test "$VALIDATE_RESULT" = "success"' in script
    assert "ci-local.sh --hosted" in script
    assert "verify-candidate-ancestry" in script
    assert "gh api -X" not in script and "authoritative-aggregate" not in script


def test_admission_shell_rejects_wrong_ref_before_checkout():
    import os
    import subprocess

    command = config("agent-os-stacked-validation.yml")["jobs"]["admit"]["steps"][0][
        "run"
    ]
    settings = dict(
        os.environ,
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main",
        GITHUB_ACTOR="Blummer92",
        TRIGGERING_ACTOR="Blummer92",
        REPO_OWNER="Blummer92",
        PR_NUMBER="4174",
        HEAD_SHA="a" * 40,
        BASE_SHA="b" * 40,
        GITHUB_SHA="c" * 40,
        GITHUB_RUN_ID="123",
        GITHUB_RUN_ATTEMPT="1",
    )
    assert subprocess.run(["bash", "-c", command], env=settings).returncode == 0
    for field, value in [
        ("GITHUB_REF", "refs/heads/unapproved"),
        ("GITHUB_ACTOR", "other"),
        ("TRIGGERING_ACTOR", "unapproved"),
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("PR_NUMBER", "0"),
        ("HEAD_SHA", "f" * 39),
        ("BASE_SHA", "A" * 40),
        ("GITHUB_RUN_ATTEMPT", "0"),
        ("HEAD_SHA", "b" * 40),
    ]:
        assert (
            subprocess.run(
                ["bash", "-c", command], env=settings | {field: value}
            ).returncode
            != 0
        )


def test_command_executes_canonical_plan_and_binds_checkout(
    scenario, monkeypatch, tmp_path
):
    import sys
    import json
    from scripts import agent_os_stacked_validation as module

    target, values = scenario
    dest = tmp_path / "plan.json"
    request = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main",
        GITHUB_ACTOR=target.owner,
        TRIGGERING_ACTOR=target.owner,
        REPO_OWNER=target.owner,
        PR_NUMBER=str(target.pr),
        HEAD_SHA=target.head,
        BASE_SHA=target.base,
        GITHUB_SHA=target.workflow_sha,
        GITHUB_RUN_ID="11",
        GITHUB_RUN_ATTEMPT="1",
        RUNNER_TEMP=str(tmp_path),
        PLAN_DEST=str(dest),
    )
    for name, value in request.items():
        monkeypatch.setenv(name, value)

    def read(path, *, paginate=False):
        if paginate:
            assert path == "pulls/4174/files?per_page=100"
            return [[dict(filename="scripts/jscpd_advisory.py", status="modified")]]
        if path.startswith("actions/workflows/"):
            return {"workflow_runs": []}
        return values[path]

    monkeypatch.setattr(module, "gh", read)
    monkeypatch.setattr(
        module, "dependency_fingerprints", lambda *args: fixture_pip_inputs()
    )
    monkeypatch.setattr(sys, "argv", ["entry", "admit"])
    assert module.main() == 0
    plan = json.loads(dest.read_text())["validation_plan"]
    assert plan["head_sha"] == target.head and plan["base_sha"] == target.base


def test_plan_requires_the_verified_digest_and_exact_tuple(scenario):
    import hashlib

    from scripts.agent_os_remote_validation import (
        SelectionInput,
        load_rule_map,
        select_validation_plan,
    )
    from scripts.agent_os_stacked_validation import (
        canonical_bytes,
        plan_envelope,
        verify_plan_bytes,
    )

    target, _ = scenario
    plan = select_validation_plan(
        SelectionInput(
            REPO, target.pr, target.base, target.head, ("scripts/jscpd_advisory.py",)
        ),
        load_rule_map(),
    )
    data = canonical_bytes(plan_envelope(plan, target, fixture_pip_inputs()))
    bound = hashlib.sha256(data).hexdigest()
    assert verify_plan_bytes(target, data, bound) == (plan, fixture_pip_inputs())
    with pytest.raises(Refused, match="does not match admission"):
        verify_plan_bytes(target, data + b" ", bound)
    for wrong in (
        Target(target.pr, "c" * 40, target.base, target.workflow_sha, target.owner),
        Target(target.pr, target.head, "b" * 40, target.workflow_sha, target.owner),
    ):
        with pytest.raises(Refused, match="does not bind"):
            verify_plan_bytes(wrong, data, bound)


def test_frontend_runs_after_an_actual_aggregate_attempt_even_on_failure():
    workflow = config("agent-os-stacked-validation.yml")
    validate = workflow["jobs"]["validate"]["steps"]
    step = next(
        step
        for step in validate
        if step.get("name") == "Run applicable frontend checks"
    )
    assert "!cancelled()" in step["if"]
    assert "steps.aggregate.outcome == 'success'" in step["if"]
    assert "steps.aggregate.outcome == 'failure'" in step["if"]
    assert step.get("continue-on-error") is None


def test_upload_warning_is_not_a_completion_waiver(completed):
    workflow = config("agent-os-stacked-validation.yml")
    validate = workflow["jobs"]["validate"]["steps"]
    for name in ("Upload aggregate JUnit", "Upload branch coverage"):
        upload = next(s for s in validate if s.get("name") == name)
        assert upload["continue-on-error"] == "true"
        assert upload["with"]["if-no-files-found"] == "warn"
    target, jobs, artifacts, _ = completed
    assert execution_artifacts(api(jobs, artifacts), target, 10, 1, completion=True)
    assert not execution_artifacts(
        api(jobs, artifacts[1:]), target, 10, 1, completion=True
    )


def fixture_pip_inputs():
    from scripts.agent_os_stacked_validation import PIP_REQUIRED

    return {path: "100644:" + "a" * 40 for path in PIP_REQUIRED}


def test_pip_input_fingerprints_capture_requirement_and_setup_changes(tmp_path):
    import subprocess

    from scripts.agent_os_stacked_validation import (
        PIP_REQUIRED,
        dependency_fingerprints,
    )

    def git(*args):
        return subprocess.check_output(("git", *args), cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "fixture@example.test")
    git("config", "user.name", "Fixture")
    for filename in PIP_REQUIRED:
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture\n")
    git("add", ".")
    git("commit", "-qm", "trusted declarations")
    original = dependency_fingerprints(tmp_path, "HEAD")
    assert original.keys() == set(PIP_REQUIRED)
    (tmp_path / "requirements-dev.txt").write_text("second fixture\n")
    (tmp_path / "src/setup.py").write_text("# fixture only\n")
    git("add", ".")
    git("commit", "-qm", "modified test declarations")
    changed = dependency_fingerprints(tmp_path, "HEAD")
    assert changed["requirements-dev.txt"] != original["requirements-dev.txt"]
    assert "src/setup.py" not in original and "src/setup.py" in changed


def test_concurrency_serializes_the_same_subject_across_workflow_revisions():
    group = config("agent-os-stacked-validation.yml")["concurrency"]["group"]
    assert group == (
        "stacked-validation-${{ inputs.pr_number }}-${{ inputs.expected_head_sha }}"
        "-${{ inputs.expected_base_sha }}"
    )


def test_verified_candidate_must_include_dependency_and_workflow_ancestry(tmp_path):
    import subprocess

    from scripts import agent_os_stacked_validation as module

    candidate = tmp_path / "candidate"
    candidate.mkdir()
    trusted = tmp_path / "trusted"

    def git(*args):
        return subprocess.check_output(("git", *args), cwd=candidate, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "fixture@example.test")
    git("config", "user.name", "Fixture")
    git("commit", "-qm", "common", "--allow-empty")
    git("branch", "stack")
    git("commit", "-qm", "protected workflow", "--allow-empty")
    protected = git("rev-parse", "HEAD")
    git("worktree", "add", "-q", "--detach", str(trusted), protected)
    git("switch", "-q", "stack")
    git("commit", "-qm", "dependency", "--allow-empty")
    dependency = git("rev-parse", "HEAD")
    git("commit", "-qm", "candidate", "--allow-empty")
    speculative = git("rev-parse", "HEAD")

    target = Target(4174, speculative, dependency, protected, "Blummer92")
    for path, checkout in ((candidate, speculative), (trusted, protected)):
        with pytest.raises(Refused, match="refresh the stack"):
            module.verify_ancestry(target, path, checked_out_sha=checkout)

    git("merge", "-q", "--no-edit", protected)
    refreshed = git("rev-parse", "HEAD")
    target = Target(target.pr, refreshed, dependency, protected, target.owner)
    module.verify_ancestry(target, candidate, checked_out_sha=refreshed)
    module.verify_ancestry(target, trusted, checked_out_sha=protected)
    assert git("for-each-ref", "refs/remotes/origin/main") == ""

    bad_dependency = Target(target.pr, refreshed, "c" * 40, protected, target.owner)
    with pytest.raises(Refused, match="exact approved dependency"):
        module.verify_ancestry(bad_dependency, trusted, checked_out_sha=protected)
    with pytest.raises(Refused, match="exact SHA"):
        module.verify_ancestry(target, trusted, checked_out_sha=refreshed)

    workflow = config("agent-os-stacked-validation.yml")
    steps = workflow["jobs"]["validate"]["steps"]
    step = next(
        s
        for s in steps
        if s.get("name") == "Verify checkout and dependency and workflow ancestry"
    )
    assert step["working-directory"] == "trusted"
    assert step["run"].endswith("verify-candidate-ancestry")
    trusted_checkout = workflow["jobs"]["complete"]["steps"][0]["with"]
    assert trusted_checkout["ref"] == "${{ github.sha }}"
    assert trusted_checkout["fetch-depth"] == "0"


def test_frontend_identity_guard_does_not_invoke_runner_for_wrong_attempt(tmp_path):
    import os
    import subprocess

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "agent_os_frontend_checks.py").write_text(
        "from pathlib import Path\nPath('frontend-ran').touch()\n"
    )
    step = next(
        s
        for s in config("agent-os-stacked-validation.yml")["jobs"]["validate"]["steps"]
        if s.get("name") == "Run applicable frontend checks"
    )
    env = dict(
        os.environ,
        EXPECTED_HEAD_SHA="a" * 40,
        EXPECTED_RUN_ID="123",
        EXPECTED_RUN_ATTEMPT="2",
        GITHUB_RUN_ID="123",
        GITHUB_RUN_ATTEMPT="3",
    )

    def guard(values):
        return subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=tmp_path,
            env=values,
            capture_output=True,
            check=False,
        )

    assert guard(env).returncode != 0 and not (tmp_path / "frontend-ran").exists()
    positive = guard(env | {"GITHUB_RUN_ATTEMPT": "2"})
    assert positive.returncode == 0 and b"run=123 attempt=2" in positive.stdout
    assert (tmp_path / "frontend-ran").exists()


def test_artifact_names_bind_pr_head_and_attempt_consistently():
    spec = config("agent-os-stacked-validation.yml")
    references = [
        (s["uses"], s["with"]["name"])
        for job in spec["jobs"].values()
        for s in job["steps"]
        if "artifact@" in s.get("uses", "")
    ]
    for _, name in references:
        assert name.endswith(
            "-${{ inputs.pr_number }}-${{ inputs.expected_head_sha }}-${{ github.run_attempt }}"
        )
    plans = {name for _, name in references if name.startswith("stacked-plan-")}
    assert len(plans) == 1


def test_long_running_steps_have_local_bounds_within_job_budget():
    jobs = config("agent-os-stacked-validation.yml")["jobs"]
    for key in ("admit", "validate", "complete"):
        assert all(
            int(s["timeout-minutes"]) < int(jobs[key]["timeout-minutes"])
            for s in jobs[key]["steps"]
            if "timeout-minutes" in s
        )
    validate = jobs["validate"]
    assert sum(
        int(s["timeout-minutes"]) for s in validate["steps"] if "timeout-minutes" in s
    ) < int(validate["timeout-minutes"])


def test_downloaded_plan_requires_runner_temporary_regular_file(tmp_path):
    from scripts.agent_os_stacked_validation import plan_destination

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    plan = artifacts / "plan.json"
    env = {"RUNNER_TEMP": str(artifacts), "PLAN_DEST": str(plan)}
    assert plan_destination(env, must_exist=False) == plan
    with pytest.raises(Refused, match="missing"):
        plan_destination(env, must_exist=True)
    with pytest.raises(Refused, match="outside"):
        plan_destination(
            env | {"PLAN_DEST": str(tmp_path / "plan.json")}, must_exist=False
        )
    plan.symlink_to(tmp_path / "plan.json")
    with pytest.raises(Refused, match="regular absolute"):
        plan_destination(env, must_exist=False)


def test_plan_rejects_noncanonical_json_even_when_digest_matches(scenario):
    import hashlib
    from scripts.agent_os_stacked_validation import verify_plan_bytes

    target, _ = scenario
    data = b'{"schema":"duplicate","schema":"duplicate"}'
    with pytest.raises(Refused, match="duplicate JSON"):
        verify_plan_bytes(target, data, hashlib.sha256(data).hexdigest())


def test_operator_documentation_names_the_producer_and_evidence_limitations():
    guide = (ROOT / "docs/ci_perf/stacked_advisory_validation.md").read_text()
    assert "bash scripts/ci-local.sh --hosted" in guide
    assert "python scripts/agent_os_frontend_checks.py" in guide
    assert "current protected main commit" in guide
    assert "3,000-file" in guide and "100-entry page" in guide
    assert "does not independently reopen" in guide


def test_inline_workflow_shell_parses():
    import subprocess

    spec = config("agent-os-stacked-validation.yml")
    scripts = [
        s["run"] for job in spec["jobs"].values() for s in job["steps"] if "run" in s
    ]
    for script in scripts:
        result = subprocess.run(
            ["bash", "-n"], input=script, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr


def test_complete_reads_protected_plan_and_emits_bound_receipt(
    scenario, completed, monkeypatch, tmp_path, capsys
):
    import hashlib
    import json
    import sys

    from scripts import agent_os_stacked_validation as module
    from scripts.agent_os_remote_validation import (
        SelectionInput,
        load_rule_map,
        select_validation_plan,
    )

    target, objects = scenario
    plan = select_validation_plan(
        SelectionInput(
            REPO, target.pr, target.base, target.head, ("scripts/jscpd_advisory.py",)
        ),
        load_rule_map(),
    )
    artifact_path = tmp_path / "stacked-plan.json"
    plan_payload = module.canonical_bytes(
        module.plan_envelope(plan, target, fixture_pip_inputs())
    )
    _, jobs, artifacts, _ = completed
    artifact_lookup = api(jobs, artifacts[:2])
    read_calls = []
    move_after_evidence = False

    def get(path, *, paginate=False):
        read_calls.append(path)
        if move_after_evidence and "/artifacts?" in path:
            head_ref = objects["pulls/4174"]["head"]["ref"]
            objects[f"git/ref/heads/{head_ref}"]["object"]["sha"] = "e" * 40
        return objects[path] if path in objects else artifact_lookup(path)

    request = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main",
        GITHUB_ACTOR=target.owner,
        TRIGGERING_ACTOR=target.owner,
        REPO_OWNER=target.owner,
        PR_NUMBER=str(target.pr),
        HEAD_SHA=target.head,
        BASE_SHA=target.base,
        GITHUB_SHA=target.workflow_sha,
        GITHUB_RUN_ID="10",
        GITHUB_RUN_ATTEMPT="1",
        RUNNER_TEMP=str(tmp_path),
        PLAN_DEST=str(artifact_path),
        PLAN_SHA256=hashlib.sha256(plan_payload).hexdigest(),
    )
    for key, value in request.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(module, "gh", get)
    monkeypatch.setattr(sys, "argv", ["entry", "complete"])
    ancestry = []
    monkeypatch.setattr(
        module,
        "verify_ancestry",
        lambda checked, path, *, checked_out_sha: ancestry.append(
            (checked, path, checked_out_sha)
        ),
    )
    assert module.main() == 1
    assert not any(path.startswith("actions/") for path in read_calls)

    artifact_path.write_bytes(plan_payload)
    assert module.main() == 0
    assert (
        read_calls.count("pulls/4174") == 3
    )  # first refusal, then before and after evidence
    # A later fresh lookup observes a ref move instead of reusing admission reads.
    capsys.readouterr()
    move_after_evidence = True
    assert module.main() == 1
    terminal = capsys.readouterr()
    assert "stale head" in terminal.err and terminal.out == ""
    assert read_calls.count("pulls/4174") == 5


def test_reuse_has_a_distinct_uploaded_receipt_and_cannot_become_execution_proof(
    scenario, completed, monkeypatch, tmp_path, capsys
):
    import hashlib
    import json
    import sys

    from scripts import agent_os_stacked_validation as module
    from scripts.agent_os_remote_validation import (
        SelectionInput,
        load_rule_map,
        select_validation_plan,
    )

    target, objects = scenario
    plan = select_validation_plan(
        SelectionInput(
            REPO, target.pr, target.base, target.head, ("scripts/jscpd_advisory.py",)
        ),
        load_rule_map(),
    )
    path = tmp_path / "stacked-plan.json"
    data = module.canonical_bytes(
        module.plan_envelope(plan, target, fixture_pip_inputs())
    )
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    request = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main",
        GITHUB_ACTOR=target.owner,
        TRIGGERING_ACTOR=target.owner,
        REPO_OWNER=target.owner,
        PR_NUMBER=str(target.pr),
        HEAD_SHA=target.head,
        BASE_SHA=target.base,
        GITHUB_SHA=target.workflow_sha,
        GITHUB_RUN_ID="11",
        GITHUB_RUN_ATTEMPT="1",
        RUNNER_TEMP=str(tmp_path),
        PLAN_DEST=str(path),
        PLAN_SHA256=digest,
        PRIOR_RUN="10",
    )
    for key, value in request.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(module, "gh", objects.__getitem__)
    monkeypatch.setattr(module, "prior_success", lambda *args: 10)
    monkeypatch.setattr(sys, "argv", ["entry", "confirm-reuse"])
    ancestry = []
    monkeypatch.setattr(
        module,
        "verify_ancestry",
        lambda checked, path, *, checked_out_sha: ancestry.append(
            (checked, path, checked_out_sha)
        ),
    )
    assert module.main() == 0
    assert ancestry == [(target, ROOT, target.workflow_sha)]
    receipt = json.loads(capsys.readouterr().out)
    assert receipt == module.reuse_payload(target, digest, 11, 1, 10)
    assert receipt["actual_tests_executed"] is False
    assert receipt["schema"] == "agent-os-stacked-reuse/1"
    assert "junit_artifact_id" not in receipt

    steps = config("agent-os-stacked-validation.yml")["jobs"]["complete"]["steps"]
    reuse = next(
        step for step in steps if step.get("name") == "Explain duplicate execution"
    )
    upload = next(
        step
        for step in steps
        if step.get("name") == "Upload advisory completion receipt"
    )
    assert '> "$RUNNER_TEMP/stacked-completion.json"' in reuse["run"]
    assert "if" not in upload
    _, jobs, artifacts, previous_run = completed
    download = archived_completion(target, artifacts, override=receipt)
    assert (
        prior_success(
            target, api(jobs, artifacts, [previous_run]), 12, "d" * 64, download
        )
        is None
    )


def test_early_metadata_guard_refuses_values_outside_canonical_numeric_bounds():
    import os
    import subprocess

    spec = config("agent-os-stacked-validation.yml")
    shell = spec["jobs"]["admit"]["steps"][0]["run"]
    env = dict(
        os.environ,
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REF="refs/heads/main",
        GITHUB_ACTOR="Blummer92",
        TRIGGERING_ACTOR="Blummer92",
        REPO_OWNER="Blummer92",
        PR_NUMBER="1",
        HEAD_SHA="a" * 40,
        BASE_SHA="b" * 40,
        GITHUB_SHA="c" * 40,
        GITHUB_RUN_ID="9" * 20,
        GITHUB_RUN_ATTEMPT="9" * 10,
    )
    assert subprocess.run(["bash", "-c", shell], env=env).returncode == 0
    for field in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        assert (
            subprocess.run(
                ["bash", "-c", shell], env=env | {field: env[field] + "0"}
            ).returncode
            != 0
        )


@pytest.mark.parametrize(
    "part, field, value",
    [
        ("job", "run_id", 11),
        ("job", "head_sha", "e" * 40),
        ("job", "run_attempt", 2),
        ("job", "status", "in_progress"),
        ("artifact", "workflow_run", {"id": 11}),
    ],
)
def test_provider_job_and_artifact_payloads_must_agree_with_query_scope(
    completed, part, field, value
):
    target, jobs, artifacts, _ = completed
    record = jobs[0] if part == "job" else artifacts[0]
    record[field] = value
    assert not execution_artifacts(api(jobs, artifacts), target, 10, 1, completion=True)


@pytest.mark.parametrize("job_first_ready", [True, False])
def test_only_completed_past_job_facts_are_reused_within_one_discovery(
    completed, job_first_ready
):
    target, jobs, artifacts, prior = completed
    download = archived_completion(target, artifacts)
    get = api(jobs, artifacts, [prior, prior])
    calls = {"runs": 0, "jobs": 0, "artifacts": 0}

    def read(path):
        field = next(field for field in calls if f"/{field}?" in path)
        calls[field] += 1
        if not job_first_ready and field == "jobs" and calls[field] == 1:
            return {"jobs": [], "total_count": 1}
        if job_first_ready and field == "artifacts" and calls[field] == 1:
            return {"artifacts": [], "total_count": 0}
        return get(path)

    assert prior_success(target, read, 12, "d" * 64, download) == 10
    if job_first_ready:
        assert calls == {"runs": 1, "jobs": 1, "artifacts": 2}
    else:
        assert calls == {"runs": 1, "jobs": 2, "artifacts": 1}
    # A new discovery cannot use the previous invocation's job or artifact facts.
    before = calls.copy()
    artifacts[0]["expired"] = True
    assert prior_success(target, read, 12, "d" * 64, download) is None
    assert calls == {
        key: before[key] + inc
        for key, inc in (("runs", 1), ("jobs", 1), ("artifacts", 2))
    }


def test_runner_temp_context_is_not_used_in_job_environment():
    spec = config("agent-os-stacked-validation.yml")
    consumers = {"admit", "validate-plan", "verify-pip", "confirm-reuse", "complete"}
    observed = set()
    for job in spec["jobs"].values():
        assert not any(
            "${{ runner." in value for value in job.get("env", {}).values()
        )
        for step in job["steps"]:
            run = step.get("run", "")
            for consumer in consumers:
                command = f"python3 -m scripts.agent_os_stacked_validation {consumer}"
                if any(line.startswith(command) for line in run.splitlines()):
                    observed.add(consumer)
                    assert step["env"]["PLAN_DEST"] == "${{ runner.temp }}/stacked-plan.json"
    assert observed == consumers


def test_shadow_route_has_no_trigger_or_authority_over_required_validation():
    stacked = config("agent-os-stacked-validation.yml")
    existing = config("agent-os-validation.yml")
    assert set(stacked["on"]) == {"workflow_dispatch"}
    assert stacked["permissions"] == {}
    assert all(
        mode == "read"
        for job in stacked["jobs"].values()
        for mode in job["permissions"].values()
    )
    assert "aggregate-gate" not in stacked["jobs"]
    assert existing["jobs"]["aggregate-gate"]["permissions"]["statuses"] == "write"
