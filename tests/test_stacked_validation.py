from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]


def config(name):
    return yaml.load((ROOT / ".github" / "workflows" / name).read_text(), Loader=yaml.BaseLoader)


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
    assert "statuses" not in {key for job in spec["jobs"].values() for key in job["permissions"]}


import copy

import pytest

from scripts.agent_os_stacked_validation import (
    REPO,
    Target,
    Refused,
    changed_files,
    prior_success,
    verified_run,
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
        "pulls/4174": dict(number=4174, state="open", draft=False, user=owner,
                           base=base, head=head, changed_files=1),
        "pulls/4172": dict(number=4172, state="open", user=owner, base=main, head=base),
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
        ("unapproved", "not approved"), ("head", "stale head"),
        ("head-moved", "stale head"), ("base", "stale base"),
        ("branch-rewritten", "stale base"), ("workflow-changed", "current main"),
        ("owner", "not owned"), ("external", "canonical repository"),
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
        values["git/ref/heads/ci/shared-source-inventory-20261128"]["object"]["sha"] = "d" * 40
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
    assert changed_files(pr, [[{"status": "renamed", "filename": "new", "previous_filename": "old"}]]) == ("new", "old")
    with pytest.raises(Refused, match="incomplete"):
        changed_files(pr, [[]])


@pytest.fixture
def completed(scenario):
    target, _ = scenario
    steps = [
        dict(name=name, conclusion="success")
        for name in ("Run aggregate validation", "Run applicable frontend checks",
                     "Upload aggregate JUnit", "Upload branch coverage")
    ]
    jobs = [dict(name="Run stacked aggregate", conclusion="success", steps=steps)]
    artifacts = [
        dict(name=f"stacked-{kind}-1", expired=False, size_in_bytes=1)
        for kind in ("junit", "coverage", "completion")
    ]
    run = dict(id=10, event="workflow_dispatch", head_branch="main",
               head_sha=target.workflow_sha, display_title=target.title,
               actor={"login": target.owner}, run_attempt=1, conclusion="success")
    return target, jobs, artifacts, run


def api(jobs, artifacts, runs=()):
    def get(path):
        if "/jobs?" in path:
            return dict(jobs=jobs)
        if "/artifacts?" in path:
            return dict(artifacts=artifacts)
        if "/runs?" in path:
            return dict(workflow_runs=runs)
        raise AssertionError(path)
    return get


@pytest.mark.parametrize("mutation", ["missing", "skipped", "no-junit", "expired", "wrong-attempt", "duplicate"])
def test_incomplete_result_is_never_evidence(completed, mutation):
    _, jobs, artifacts, _ = completed
    if mutation == "missing":
        jobs.clear()
    elif mutation == "skipped":
        jobs[0]["steps"][0]["conclusion"] = "skipped"
    elif mutation == "expired":
        artifacts[0]["expired"] = True
    elif mutation == "no-junit":
        artifacts.pop(0)
    elif mutation == "wrong-attempt":
        artifacts[1]["name"] = "stacked-coverage-2"
    else:
        artifacts.append(dict(artifacts[0]))
    assert not verified_run(api(jobs, artifacts), 10, 1, completion=True)


def test_duplicates_reuse_only_an_exact_completed_dispatch(completed):
    target, jobs, artifacts, run = completed
    assert prior_success(target, api(jobs, artifacts, [run]), 11) == 10
    assert prior_success(target, api(jobs, artifacts, [run]), 10) is None
    assert prior_success(target, api([], artifacts, [run]), 11) is None
    for invalid in ({**run, "head_sha": "d" * 40}, {**run, "display_title": "other base"},
                    {**run, "event": "pull_request"}, {**run, "head_branch": "ci/other"}):
        assert prior_success(target, api(jobs, artifacts, [invalid]), 11) is None


def test_workflow_isolated_from_required_status_and_checks_actual_execution():
    old = config("agent-os-validation.yml")
    assert "aggregate-gate" in old["jobs"]
    assert old["jobs"]["aggregate-gate"]["permissions"]["statuses"] == "write"
    spec = config("agent-os-stacked-validation.yml")
    assert all(value == "read" for job in spec["jobs"].values() for value in job["permissions"].values())
    assert spec["concurrency"]["cancel-in-progress"] == "false"
    jobs = spec["jobs"]
    assert jobs["complete"]["needs"] == ["admit", "validate"]
    assert "needs.admit.outputs.reuse == ''" in jobs["validate"]["if"]
    assert "if" not in jobs["admit"]  # unauthorized input fails, not a green all-skip
    assert "refs/heads/main" in jobs["admit"]["steps"][0]["run"]
    script = "\n".join(step.get("run", "") for job in jobs.values() for step in job["steps"])
    assert 'test "$VALIDATE_RESULT" = "success"' in script
    assert "ci-local.sh --hosted" in script
    assert "git merge-base --is-ancestor" in script
    assert "gh api -X" not in script and "authoritative-aggregate" not in script


def test_admission_shell_rejects_wrong_ref_before_checkout():
    import os
    import subprocess

    command = config("agent-os-stacked-validation.yml")["jobs"]["admit"]["steps"][0]["run"]
    settings = dict(os.environ, GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_dispatch",
                    GITHUB_REF="refs/heads/main", GITHUB_ACTOR="Blummer92",
                    TRIGGERING_ACTOR="Blummer92", REPO_OWNER="Blummer92")
    assert subprocess.run(["bash", "-c", command], env=settings).returncode == 0
    for field, value in [("GITHUB_REF", "refs/heads/unapproved"), ("GITHUB_ACTOR", "other"),
                         ("TRIGGERING_ACTOR", "unapproved"), ("GITHUB_EVENT_NAME", "pull_request")]:
        assert subprocess.run(["bash", "-c", command], env=settings | {field: value}).returncode != 0


def test_command_executes_canonical_plan_and_binds_checkout(scenario, monkeypatch, tmp_path):
    import sys
    import json
    from scripts import agent_os_stacked_validation as module

    target, values = scenario
    dest = tmp_path / "plan.json"
    request = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_dispatch",
                   GITHUB_REF="refs/heads/main", GITHUB_ACTOR=target.owner,
                   TRIGGERING_ACTOR=target.owner, REPO_OWNER=target.owner,
                   PR_NUMBER=str(target.pr), HEAD_SHA=target.head, BASE_SHA=target.base,
                   GITHUB_SHA=target.workflow_sha, GITHUB_RUN_ID="11",
                   GITHUB_RUN_ATTEMPT="1", PLAN_DEST=str(dest))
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
    monkeypatch.setattr(sys, "argv", ["entry", "admit"])
    assert module.main() == 0
    plan = json.loads(dest.read_text())
    assert plan["head_sha"] == target.head and plan["base_sha"] == target.base
