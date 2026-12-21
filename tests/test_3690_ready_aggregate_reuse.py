"""#3690: Ready reuses only a verified exact-head Draft aggregate (reverses #4059 for that step).

Positive, negative and regression controls for the reuse decision, the gate's
terminal status, the trusted pilot publisher, and the live workflow wiring.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import agent_os_ready_aggregate_reuse as reuse  # noqa: E402
from scripts.agent_os_aggregate_gate import decide_terminal_status  # noqa: E402

_PUB_SPEC = importlib.util.spec_from_file_location(
    "publisher_3690", ROOT / "scripts/agent_os_trusted_status_publisher.py"
)
pub = importlib.util.module_from_spec(_PUB_SPEC)
sys.modules["publisher_3690"] = pub
_PUB_SPEC.loader.exec_module(pub)

REPO = "Blummer92/agent-os"
SERVER = "https://github.com"
HEAD = "a" * 40
MERGE = "b" * 40
REF = "agent/3690-example"
SOURCE_RUN = 49559295949
WORKFLOW_ID = 445
PENDING = 900
BLOB = "c" * 40
WORKFLOW = ROOT / ".github/workflows/agent-os-validation.yml"


def _status(sid, state, *, context=reuse.CONTEXT, login="github-actions[bot]", run=SOURCE_RUN, target=None):
    return {
        "id": sid,
        "state": state,
        "context": context,
        "creator": {"login": login},
        "target_url": target if target is not None else f"{SERVER}/{REPO}/actions/runs/{run}",
    }


def _statuses():
    return [_status(PENDING, "pending", run=777), _status(500, "success"), _status(400, "pending")]


def _run(**fields):
    run = {
        "id": SOURCE_RUN,
        "event": "workflow_dispatch",
        "head_sha": HEAD,
        "head_branch": REF,
        "status": "completed",
        "conclusion": "success",
        "path": reuse.WORKFLOW_PATH,
        "workflow_id": WORKFLOW_ID,
        "repository": {"full_name": REPO},
    }
    run.update(fields)
    return run


def _jobs():
    names = [
        "Run frontend checks",
        reuse.AGGREGATE_JOB,
        "Check whether exact main needs validation",
        reuse.GATE_JOB,
    ]
    jobs = [
        {"id": n + 1, "run_id": SOURCE_RUN, "name": name, "status": "completed",
         "conclusion": "skipped" if name.startswith("Check") else "success"}
        for n, name in enumerate(names)
    ]
    return {"total_count": len(jobs), "jobs": jobs}


class World:
    def __init__(self):
        self.statuses = _statuses()
        self.run = _run()
        self.jobs = _jobs()
        self.blobs = {HEAD: BLOB, MERGE: BLOB}
        self.calls = []
        self.raise_on = None

    def fetch(self, path):
        self.calls.append(path)
        if self.raise_on and self.raise_on in path:
            raise RuntimeError("provider unavailable")
        if path == f"/repos/{REPO}/commits/{HEAD}/statuses?per_page=100":
            return self.statuses
        if path == f"/repos/{REPO}/actions/runs/{SOURCE_RUN}":
            return self.run
        if path == f"/repos/{REPO}/actions/runs/{SOURCE_RUN}/jobs?filter=latest&per_page=100":
            return self.jobs
        raise AssertionError(f"unexpected read {path}")

    def blob(self, ref):
        self.calls.append(f"blob:{ref}")
        if self.raise_on == "blob":
            raise RuntimeError("contents unavailable")
        return self.blobs.get(ref)

    def decide(self, **overrides):
        args = dict(
            event_name="pull_request",
            event_action="ready_for_review",
            pr_head_sha=HEAD,
            authority_head_sha=HEAD,
            pr_head_ref=REF,
            pending_status_id=str(PENDING),
            repository=REPO,
            server_url=SERVER,
            workflow_id=WORKFLOW_ID,
            fetch=self.fetch,
            workflow_blob_at=self.blob,
            workflow_sha=MERGE,
        )
        args.update(overrides)
        return reuse.decide(**args)


# Positive


def test_verified_exact_head_draft_aggregate_is_reused():
    world = World()
    assert world.decide() == reuse.Decision(True, "exact-head-draft-aggregate-reused", SOURCE_RUN)
    assert f"blob:{HEAD}" in world.calls and f"blob:{MERGE}" in world.calls


def test_other_contexts_never_hide_or_supply_evidence():
    world = World()
    world.statuses.append(_status(999, "failure", context="ci/other"))
    world.statuses.append(_status(901, "success", context="agent-os/trusted-aggregate-pilot"))
    assert world.decide().reused is True


def test_status_order_from_provider_does_not_matter():
    world = World()
    world.statuses.reverse()
    assert world.decide().reused is True


# Negative: event and identity


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"event_name": "workflow_dispatch"}, "not-ready-event"),
        ({"event_name": "push"}, "not-ready-event"),
        ({"event_action": "synchronize"}, "not-ready-event"),
        ({"event_action": "opened"}, "not-ready-event"),
        ({"pr_head_sha": "A" * 40, "authority_head_sha": "A" * 40}, "head-mismatch"),
        ({"pr_head_sha": "a" * 39, "authority_head_sha": "a" * 39}, "head-mismatch"),
        ({"authority_head_sha": "d" * 40}, "head-mismatch"),
        ({"authority_head_sha": ""}, "head-mismatch"),
        ({"pr_head_ref": ""}, "head-ref-missing"),
        ({"pending_status_id": ""}, "pending-missing"),
        ({"pending_status_id": "0"}, "pending-missing"),
        ({"pending_status_id": "9x"}, "pending-missing"),
        ({"workflow_sha": ""}, "contract-unknown"),
        ({"workflow_id": None}, "contract-unknown"),
        ({"workflow_id": True}, "contract-unknown"),
        ({"workflow_id": 0}, "contract-unknown"),
    ],
)
def test_identity_failures_never_reuse(overrides, reason):
    world = World()
    decision = world.decide(**overrides)
    assert decision == reuse.Decision(False, reason, None)
    assert world.calls == []


# Negative: canonical status history


def _with_statuses(statuses):
    world = World()
    world.statuses = statuses
    return world.decide()


@pytest.mark.parametrize(
    "statuses,reason",
    [
        ("not a list", "statuses-invalid"),
        ([_status(PENDING, "pending"), "junk"], "statuses-invalid"),
        ([_status(PENDING, "pending"), dict(_status(500, "success"), id="500")], "statuses-invalid"),
        ([_status(PENDING, "pending"), dict(_status(500, "success"), id=True)], "statuses-invalid"),
        ([], "pending-not-newest"),
        ([_status(500, "success")], "pending-not-newest"),
        # A newer failure after this run's pending wins over everything.
        ([_status(PENDING + 1, "failure"), _status(PENDING, "pending"), _status(500, "success")], "pending-not-newest"),
        ([_status(PENDING + 1, "success"), _status(PENDING, "pending"), _status(500, "success")], "pending-not-newest"),
        ([dict(_status(PENDING, "success"))], "pending-not-newest"),
        # Another run's newer pending also means this run is not the latest generation.
        ([_status(PENDING + 1, "pending", run=888), _status(PENDING, "pending"), _status(500, "success")], "pending-not-newest"),
        ([_status(PENDING, "pending")], "prior-missing"),
        ([_status(PENDING, "pending"), _status(500, "failure"), _status(400, "success")], "prior-not-success"),
        ([_status(PENDING, "pending"), _status(500, "error"), _status(400, "success")], "prior-not-success"),
        ([_status(PENDING, "pending"), _status(500, "pending"), _status(400, "success")], "prior-not-success"),
        ([_status(PENDING, "pending"), _status(500, "success", login="Blummer92")], "prior-creator-untrusted"),
        ([_status(PENDING, "pending"), _status(500, "success", login="codex[bot]")], "prior-creator-untrusted"),
        ([_status(PENDING, "pending"), dict(_status(500, "success"), creator=None)], "prior-creator-untrusted"),
        ([_status(PENDING, "pending"), _status(500, "success", target=f"{SERVER}/other/repo/actions/runs/{SOURCE_RUN}")], "prior-target-invalid"),
        ([_status(PENDING, "pending"), _status(500, "success", target=f"{SERVER}/{REPO}/actions/runs/{SOURCE_RUN}/job/1")], "prior-target-invalid"),
        ([_status(PENDING, "pending"), _status(500, "success", target=f"{SERVER}/{REPO}/actions/runs/0{SOURCE_RUN}")], "prior-target-invalid"),
        ([_status(PENDING, "pending"), _status(500, "success", target=f"https://evil.example/{REPO}/actions/runs/{SOURCE_RUN}")], "prior-target-invalid"),
        ([_status(PENDING, "pending"), dict(_status(500, "success"), target_url=None)], "prior-target-invalid"),
    ],
)
def test_status_history_failures_never_reuse(statuses, reason):
    assert _with_statuses(statuses) == reuse.Decision(False, reason, None)


# Negative: source run identity


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", SOURCE_RUN + 1),
        ("event", "pull_request"),
        ("event", "schedule"),
        ("head_sha", "d" * 40),
        ("head_branch", "main"),
        ("status", "in_progress"),
        ("conclusion", "failure"),
        ("conclusion", "cancelled"),
        ("path", ".github/workflows/agent-os-ckr6.yml"),
        ("workflow_id", WORKFLOW_ID + 1),
        ("workflow_id", True),
        ("repository", {"full_name": "someone/fork"}),
        ("repository", None),
    ],
)
def test_source_run_mismatch_never_reuses(field, value):
    world = World()
    world.run = _run(**{field: value})
    assert world.decide() == reuse.Decision(False, "source-run-mismatch", None)


def test_non_dict_source_run_never_reuses():
    world = World()
    world.run = ["junk"]
    assert world.decide() == reuse.Decision(False, "source-run-invalid", None)


# Negative: source jobs


def _jobs_case(mutate):
    world = World()
    listing = copy.deepcopy(_jobs())
    mutate(listing)
    world.jobs = listing
    return world.decide()


def _find(listing, name):
    return next(job for job in listing["jobs"] if job["name"] == name)


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda l: l.update(jobs="junk"), "source-jobs-invalid"),
        (lambda l: l.update(total_count=len(l["jobs"]) + 1), "source-jobs-incomplete"),
        (lambda l: l.update(total_count=str(len(l["jobs"]))), "source-jobs-incomplete"),
        (lambda l: l.update(jobs=l["jobs"] * 25, total_count=100), "source-jobs-incomplete"),
        (lambda l: l["jobs"][0].update(run_id=SOURCE_RUN + 1), "source-jobs-invalid"),
        (lambda l: _find(l, reuse.AGGREGATE_JOB).update(conclusion="failure"), "source-jobs-not-green"),
        (lambda l: _find(l, reuse.AGGREGATE_JOB).update(conclusion="skipped"), "source-jobs-not-green"),
        (lambda l: _find(l, reuse.AGGREGATE_JOB).update(status="in_progress"), "source-jobs-not-green"),
        (lambda l: _find(l, reuse.GATE_JOB).update(conclusion="cancelled"), "source-jobs-not-green"),
        (lambda l: l.update(jobs=[j for j in l["jobs"] if j["name"] != reuse.GATE_JOB], total_count=3), "source-jobs-not-green"),
        (lambda l: l.update(jobs=[j for j in l["jobs"] if j["name"] != reuse.AGGREGATE_JOB], total_count=3), "source-jobs-not-green"),
        (lambda l: l.update(jobs=l["jobs"] + [dict(_find(l, reuse.AGGREGATE_JOB), id=99)], total_count=5), "source-jobs-not-green"),
    ],
)
def test_source_job_failures_never_reuse(mutate, reason):
    assert _jobs_case(mutate) == reuse.Decision(False, reason, None)


# Negative: validation contract and provider failures


@pytest.mark.parametrize(
    "blobs",
    [
        {HEAD: BLOB, MERGE: "e" * 40},
        {HEAD: BLOB},
        {HEAD: None, MERGE: None},
        {HEAD: "not-a-sha", MERGE: "not-a-sha"},
    ],
)
def test_changed_or_unknown_workflow_contract_never_reuses(blobs):
    world = World()
    world.blobs = blobs
    assert world.decide() == reuse.Decision(False, "contract-mismatch", None)


@pytest.mark.parametrize("where", ["statuses", f"runs/{SOURCE_RUN}/jobs", f"runs/{SOURCE_RUN}", "blob"])
def test_provider_read_failure_runs_the_aggregate(where):
    world = World()
    world.raise_on = where
    assert world.decide() == reuse.Decision(False, "read-failed", None)


# CLI: outputs, receipt, never fails the job


def test_main_reused_writes_receipt_and_outputs(tmp_path, monkeypatch, capsys):
    world = World()

    def fake_gh(path):
        if path == f"/repos/{REPO}/actions/runs/777":
            return {"workflow_id": WORKFLOW_ID}
        if path.startswith(f"/repos/{REPO}/contents/"):
            return {"sha": world.blob(path.rsplit("ref=", 1)[1])}
        return world.fetch(path)

    monkeypatch.setattr(reuse, "_gh_json", fake_gh)
    env = {
        "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": "777", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "pull_request", "EVENT_ACTION": "ready_for_review",
        "PR_HEAD_SHA": HEAD, "AUTHORITY_HEAD_SHA": HEAD, "PR_HEAD_REF": REF,
        "PENDING_STATUS_ID": str(PENDING), "GITHUB_SERVER_URL": SERVER,
        "GITHUB_WORKFLOW_SHA": MERGE, "JUNIT_DIR": str(tmp_path / "junit"),
    }
    assert reuse.main(env) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["reused=true", "reason=exact-head-draft-aggregate-reused", f"source_run_id={SOURCE_RUN}"]
    receipt = json.loads((tmp_path / "junit" / reuse.RECEIPT_NAME).read_text())
    assert receipt["schema"] == reuse.RECEIPT_SCHEMA
    assert receipt["head_sha"] == HEAD and receipt["source_run_id"] == SOURCE_RUN


def test_main_never_fails_and_writes_no_receipt_without_reuse(tmp_path, monkeypatch, capsys):
    def broken(path):
        raise RuntimeError("gh unavailable")

    monkeypatch.setattr(reuse, "_gh_json", broken)
    env = {
        "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": "777", "GITHUB_EVENT_NAME": "pull_request",
        "EVENT_ACTION": "ready_for_review", "PR_HEAD_SHA": HEAD, "AUTHORITY_HEAD_SHA": HEAD,
        "PR_HEAD_REF": REF, "PENDING_STATUS_ID": str(PENDING), "GITHUB_SERVER_URL": SERVER,
        "GITHUB_WORKFLOW_SHA": MERGE, "JUNIT_DIR": str(tmp_path / "junit"),
    }
    assert reuse.main(env) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "reused=false" and out[2] == "source_run_id="
    assert not (tmp_path / "junit").exists()


# Gate terminal status


def _terminal(**overrides):
    args = dict(
        authoritative=True, reused=False, validate_result="success",
        aggregate_outcome="success", aggregate_reused_from_run=str(SOURCE_RUN),
    )
    args.update(overrides)
    return decide_terminal_status(**args)


def test_gate_publishes_success_naming_the_reused_source_run():
    status = _terminal()
    assert status.state == "success"
    assert str(SOURCE_RUN) in status.description and len(status.description) <= 140


@pytest.mark.parametrize("bad", ["0", "01", "abc", "-5", " 5", "1" * 21])
def test_gate_rejects_malformed_reuse_source(bad):
    assert _terminal(aggregate_reused_from_run=bad).state == "error"


def test_gate_rejects_reuse_without_aggregate_success():
    assert _terminal(aggregate_outcome="skipped").state == "error"


@pytest.mark.parametrize("plan", ["failure", "cancelled"])
def test_fresh_plan_failure_supersedes_reused_aggregate(plan):
    assert _terminal(plan_result=plan).state in {"failure", "error"}


def test_fresh_frontend_failure_supersedes_reused_aggregate():
    status = _terminal(frontend_required=True, frontend_result="failure",
                       frontend_tested_sha=HEAD, frontend_expected_sha=HEAD)
    assert status.state == "failure"


def test_validate_failure_with_reuse_never_passes():
    assert _terminal(validate_result="failure", aggregate_outcome="failure").state == "failure"


def test_direct_aggregate_success_is_unchanged():
    assert _terminal(aggregate_reused_from_run="") == decide_terminal_status(
        authoritative=True, reused=False, validate_result="success", aggregate_outcome="success"
    )


# Trusted pilot publisher: live reuse stays non-certifying


PUB_SHA = "a" * 40
PUB_RUN = 123


def _pub_source():
    return dict(id=PUB_RUN, run_attempt=1, workflow_id=WORKFLOW_ID, status="completed",
                conclusion="success", head_sha=PUB_SHA, head_branch=REF, path=pub.SOURCE_PATH,
                event="pull_request", repository={"full_name": REPO})


def _pub_jobs(aggregate_steps):
    result = []
    for n, name in enumerate(pub.JOBS):
        steps = [{"name": x, "conclusion": "success"} for x in pub.REQUIRED_STEPS.get(name, ())]
        if name == "Run aggregate validation":
            steps = aggregate_steps
        result.append(dict(id=n + 1, run_id=PUB_RUN, run_attempt=1, name=name, conclusion="success", steps=steps))
    return result


def _live_steps(reuse_conclusion, aggregate_conclusion):
    return [
        {"name": "Verify aggregate checkout identity", "conclusion": "success"},
        {"name": pub.LIVE_REUSE_STEP, "conclusion": reuse_conclusion},
        {"name": "Run aggregate validation", "conclusion": aggregate_conclusion},
        {"name": "Upload aggregate JUnit evidence", "conclusion": "success"},
    ]


def test_pilot_marks_live_reuse_pending_not_success():
    result = pub.evaluate(_pub_source(), _pub_jobs(_live_steps("success", "skipped")), {"src/safe.py"})
    assert result["state"] == "pending"


def test_pilot_still_certifies_ready_run_that_ran_the_aggregate():
    result = pub.evaluate(_pub_source(), _pub_jobs(_live_steps("success", "success")), {"src/safe.py"})
    assert result["state"] == "success"


def test_pilot_rejects_skipped_aggregate_without_reuse_step():
    steps = [s for s in _live_steps("success", "skipped") if s["name"] != pub.LIVE_REUSE_STEP]
    assert pub.evaluate(_pub_source(), _pub_jobs(steps), {"src/safe.py"})["state"] == "error"


def test_pilot_rejects_skipped_aggregate_when_reuse_step_skipped():
    result = pub.evaluate(_pub_source(), _pub_jobs(_live_steps("skipped", "skipped")), {"src/safe.py"})
    assert result["state"] == "error"


def test_pilot_rejects_unreviewed_step_beside_live_reuse():
    steps = _live_steps("success", "skipped") + [{"name": "Sneaky extra", "conclusion": "success"}]
    assert pub.evaluate(_pub_source(), _pub_jobs(steps), {"src/safe.py"})["state"] == "error"


def test_reuse_script_is_a_ci_authority_path():
    assert "scripts/agent_os_ready_aggregate_reuse.py" in pub.AUTHORITY_PATHS


# Live workflow wiring


def _validate_steps():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["validate"]["steps"]


def test_reuse_step_reads_only_workflow_provided_identity():
    step = next(s for s in _validate_steps() if s.get("name") == pub.LIVE_REUSE_STEP)
    env = step["env"]
    assert env["EVENT_ACTION"] == "${{ github.event.action }}"
    assert env["PR_HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert env["PR_HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
    assert env["JUNIT_DIR"] == "${{ runner.temp }}/junit-aggregate"
    assert "continue-on-error" not in step


def test_junit_upload_still_errors_when_nothing_was_written():
    upload = next(s for s in _validate_steps() if s.get("name") == "Upload aggregate JUnit evidence")
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["path"] == "${{ runner.temp }}/junit-aggregate/"
