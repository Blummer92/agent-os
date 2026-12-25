"""Required-check forgery guard: one identity contract, source-first selection.

These tests are local and synthetic. They prove the repository's code and
workflow text implement the trust contract; they are NOT evidence that
GitHub enforces it. Hosted evidence is recorded separately (see the cutover
runbook), and a green run of this file must never be described as proof of
hosted enforcement.

``yaml`` is imported unconditionally on purpose: the required lane installs
requirements-dev.txt (pyyaml), and a missing parser must fail collection,
never skip the workflow checks.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml  # mandatory: no importorskip

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import agent_os_aggregate_gate as aggregate_gate  # noqa: E402
from scripts import agent_os_required_check as contract  # noqa: E402
from scripts import agent_os_trusted_status_publisher as pub  # noqa: E402
from scripts.agent_os_issue_acceptance import merge_applicability as ma  # noqa: E402
from scripts.agent_os_issue_acceptance import merge_authorization as mauth  # noqa: E402
from scripts.agent_os_issue_acceptance.merge_authorization import (  # noqa: E402
    MergeCheckEvidence,
)
from scripts.agent_os_issue_labels.ready_admission_actions import (  # noqa: E402
    resolve_validation_evidence,
)
from scripts.agent_os_notion_lessons_write import protected_publisher as pp  # noqa: E402

# Reuse the merge-applicability fixtures (one evidence infrastructure).
_spec = importlib.util.spec_from_file_location(
    "_tapp_guard", ROOT / "tests/agent_os_issue_acceptance/test_merge_applicability.py")
_tapp = importlib.util.module_from_spec(_spec)
sys.modules["_tapp_guard"] = _tapp
_spec.loader.exec_module(_tapp)

AUTH = contract.AUTHORITATIVE_STATUS_CONTEXT
CANDIDATE = contract.CANDIDATE_STATUS_CONTEXT
ACTIONS = contract.GITHUB_ACTIONS_PUBLISHER
# Stand-in App: synthetic values only, never the real App's identity.
APP = contract.StatusPublisher(
    login="agent-os-status-publisher[bot]", user_id=900001,
    app_slug="agent-os-status-publisher", integration_id=123456,
)
REPO = _tapp.REPO
HEAD = _tapp.HEAD
WORKFLOWS = ROOT / ".github/workflows"
PILOT = WORKFLOWS / "agent-os-trusted-status-pilot.yml"


# ------------------------------------------------------------ phase fixtures
def _set_phase(monkeypatch, *, authoritative):
    gates = {id(contract): contract, id(pub.contract): pub.contract}
    for module in gates.values():
        monkeypatch.setattr(module, "STATUS_APP_PUBLISHER", APP)
        monkeypatch.setattr(module, "AUTHORITATIVE_PUBLISHER", authoritative)
        monkeypatch.setattr(module, "APP_PUBLISHED_CONTEXTS",
                            (AUTH, CANDIDATE) if authoritative == APP else (CANDIDATE,))
    monkeypatch.setattr(ma, "_STATUS_APP", APP)
    monkeypatch.setattr(mauth, "AUTHORITATIVE_AGGREGATE_APP_IDENTITY",
                        contract.consumer_identity(authoritative))


@pytest.fixture
def candidate_phase(monkeypatch):
    """Phase 2: App configured, Actions still the bound source."""
    _set_phase(monkeypatch, authoritative=ACTIONS)


@pytest.fixture
def app_phase(monkeypatch):
    """Phase 3+: the required context is bound to the App."""
    _set_phase(monkeypatch, authoritative=APP)


@pytest.fixture(params=["actions-bound", "app-bound"])
def phase(request, monkeypatch):
    """Trusted and untrusted sources for the required context, per phase."""
    if request.param == "actions-bound":
        _set_phase(monkeypatch, authoritative=ACTIONS)
        return SimpleNamespace(trusted=ACTIONS, other=APP)
    _set_phase(monkeypatch, authoritative=APP)
    return SimpleNamespace(trusted=APP, other=ACTIONS)


def _entry(status_id, state, source, context=AUTH, user_id=None, url=None):
    return {
        "id": status_id, "context": context, "state": state,
        "creator": {"login": source.login,
                    "id": source.user_id if user_id is None else user_id},
        "target_url": url,
    }


class _UrlStatus(_tapp._Status):
    def __init__(self, context, state, creator, creator_id, status_id, target_url=None):
        super().__init__(context, state, creator=creator, creator_id=creator_id,
                         status_id=status_id)
        self.target_url = target_url


def _fake_status(entry):
    return _UrlStatus(entry["context"], entry["state"], entry["creator"]["login"],
                      entry["creator"]["id"], entry["id"], entry.get("target_url"))


# ------------------------------------------- (B) source filtering, every path
# (name, statuses as (id, state, "trusted"|"other"), expected trusted verdict)
SCENARIOS = [
    ("trusted-success-then-other-success",
     [(1, "success", "trusted"), (2, "success", "other")], "success"),
    ("trusted-success-then-other-failure",
     [(1, "success", "trusted"), (2, "failure", "other")], "success"),
    ("trusted-failure-then-other-success",
     [(1, "failure", "trusted"), (2, "success", "other")], "failure"),
    ("no-trusted-but-other-success",
     [(1, "success", "other")], "missing"),
    ("trusted-success-then-newer-trusted-failure",
     [(1, "success", "trusted"), (2, "failure", "trusted")], "failure"),
    ("trusted-failure-then-newer-trusted-success",
     [(1, "failure", "trusted"), (2, "success", "trusted")], "success"),
    ("newer-trusted-failure-listed-first",
     [(2, "failure", "trusted"), (1, "success", "trusted")], "failure"),
]


def _scenario_entries(spec, phase):
    return [_entry(sid, state, phase.trusted if who == "trusted" else phase.other)
            for sid, state, who in spec]


@pytest.mark.parametrize("name,spec,expected", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_gate_selects_newest_among_trusted_only(phase, name, spec, expected):
    entries = _scenario_entries(spec, phase)
    assert contract.latest_authoritative_state(entries) == expected


@pytest.mark.parametrize("name,spec,expected", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_ready_admission_path_uses_trusted_source(phase, name, spec, expected):
    _, aggregate = resolve_validation_evidence([], _scenario_entries(spec, phase))
    # Ready only promotes on success; anything untrusted reads as not-success.
    assert (aggregate == "success") is (expected == "success")
    if expected == "failure":
        assert aggregate == "failure"


@pytest.mark.parametrize("name,spec,expected", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_merge_consumer_latest_evidence_uses_trusted_source(phase, name, spec, expected):
    commit = _tapp._Commit(statuses=[_fake_status(e) for e in _scenario_entries(spec, phase)])
    observed = ma._latest_evidence(commit).get(AUTH)
    if expected == "missing":
        assert observed is None
    else:
        state, publisher, is_status = observed
        assert state == expected and is_status is True
        assert publisher == contract.consumer_identity(phase.trusted)


def test_ready_provider_carries_creator_to_the_contract(phase):
    """The live Ready provider must pass the creator, or nothing is trusted."""
    source = Path(ROOT / "scripts/agent_os_issue_labels/ready_admission_actions.py").read_text()
    assert '"creator": None if creator is None else {' in source


@pytest.mark.parametrize("bad", [
    {"user_id": 41898282 + 1}, {"user_id": 0}, {"user_id": True},
])
def test_trusted_login_with_wrong_account_id_is_untrusted(phase, bad):
    entries = [_entry(1, "success", phase.trusted, **bad)]
    assert contract.latest_authoritative_state(entries) == "missing"
    commit = _tapp._Commit(statuses=[_fake_status(entries[0])])
    assert ma._latest_evidence(commit).get(AUTH) is None


@pytest.mark.parametrize("bad_id", [None, 0, -1, "7", True])
def test_trusted_status_without_usable_id_fails_closed(phase, bad_id):
    entries = [_entry(5, "success", phase.trusted), _entry(bad_id, "success", phase.trusted)]
    assert contract.select_trusted_status(entries, AUTH) is None
    assert contract.latest_authoritative_state(entries) == "missing"


@pytest.fixture
def unconfigured_app(monkeypatch):
    """Phase 1: the App identity is blank (as shipped before the owner fills it)."""
    blank = contract.StatusPublisher("", 0, "", 0)
    for module in {id(contract): contract, id(pub.contract): pub.contract}.values():
        monkeypatch.setattr(module, "STATUS_APP_PUBLISHER", blank)
        monkeypatch.setattr(module, "AUTHORITATIVE_PUBLISHER", ACTIONS)
    monkeypatch.setattr(ma, "_STATUS_APP", blank)


def test_unconfigured_app_trusts_nothing(unconfigured_app):
    """Blank App identity trusts no candidate status at all."""
    assert not contract.publisher_is_configured(contract.STATUS_APP_PUBLISHER)
    assert contract.trusted_publisher_for(CANDIDATE) is None
    entry = {"id": 1, "context": CANDIDATE, "state": "success",
             "creator": {"login": "", "id": 0}}
    assert contract.select_trusted_status([entry], CANDIDATE) is None


def test_candidate_context_is_trusted_only_from_the_app(candidate_phase):
    entries = [
        _entry(1, "success", APP, context=CANDIDATE),
        _entry(2, "failure", ACTIONS, context=CANDIDATE),
    ]
    assert contract.select_trusted_status(entries, CANDIDATE)["id"] == 1
    assert contract.select_trusted_status([entries[1]], CANDIDATE) is None


# ----------------------------------------- (B') through the real merge path
class _Run:
    def __init__(self, run_id, attempt, status="completed", conclusion="success",
                 head=HEAD, created="2026-07-26T14:00:00Z"):
        self.id, self.run_attempt = run_id, attempt
        self.status, self.conclusion = status, conclusion
        self.head_sha, self.event, self.path = head, "pull_request", contract.VALIDATION_WORKFLOW_PATH
        self.created_at = created


class _Workflow:
    def __init__(self, runs, fail=False):
        self._runs, self._fail = runs, fail

    def get_runs(self, head_sha, event):
        if self._fail:
            raise RuntimeError("provider unavailable")
        assert event == "pull_request"
        return [run for run in self._runs if run.head_sha == head_sha]


class _CertRepo(_tapp._Repo):
    full_name = REPO

    def __init__(self, *args, runs=(), workflow_fails=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._workflow = _Workflow(list(runs), fail=workflow_fails)

    def get_workflow(self, name):
        assert name == Path(contract.VALIDATION_WORKFLOW_PATH).name
        return self._workflow


def _dispatch(statuses, *, runs=(), workflow_fails=False):
    record = _tapp._authorized_record(None, required_checks=(
        MergeCheckEvidence(context="CI", app_identity="github-actions",
                           tested_sha=HEAD, evidence_id="", state="success"),
        MergeCheckEvidence(context=AUTH, app_identity=mauth.AUTHORITATIVE_AGGREGATE_APP_IDENTITY,
                           tested_sha=HEAD, evidence_id="", state="success"),
    ))
    commit = _tapp._Commit(runs=[_tapp._CheckRun("CI", "success")],
                           statuses=[_fake_status(e) for e in statuses])
    repo = _CertRepo(_tapp._PR(), _tapp._comments_for(None, record), commit=commit,
                     include_aggregate=False, runs=runs, workflow_fails=workflow_fails)
    return ma.evaluate_merge_dispatch_applicability(
        _tapp._transport(), repository=REPO, github_client=_tapp._Client(repo),
        evaluated_at=_tapp.NOW,
    )


def _passes_checks(receipt):
    return "checks" in receipt["verified"]


URL_7_1 = contract.attempt_url(REPO, 7, 1)
CURRENT_RUNS = (_Run(7, 1),)


@pytest.mark.parametrize("name,spec,expected", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_merge_dispatch_trusts_only_the_bound_source(phase, name, spec, expected):
    entries = _scenario_entries(spec, phase)
    for entry in entries:
        entry["target_url"] = URL_7_1
    receipt = _dispatch(entries, runs=CURRENT_RUNS)
    assert _passes_checks(receipt) is (expected == "success"), receipt["reason_codes"]
    if expected != "success":
        assert receipt["merge_authorized"] is False


def test_merge_dispatch_positive_app_bound_success(app_phase):
    receipt = _dispatch([_entry(1, "success", APP, url=URL_7_1)], runs=CURRENT_RUNS)
    assert receipt["dispatch_checks_passed"] is True
    assert _passes_checks(receipt)


# --------------------------------------------------------- (C) freshness
@pytest.mark.parametrize("name,url,runs,fails", [
    ("newer-attempt-running", URL_7_1, (_Run(7, 1), _Run(7, 2, "in_progress", None)), False),
    ("newer-attempt-failed", URL_7_1, (_Run(7, 1), _Run(7, 2, "completed", "failure")), False),
    ("newer-run-superseded", URL_7_1,
     (_Run(7, 1), _Run(8, 1, created="2026-07-26T14:05:00Z")), False),
    ("certified-attempt-cancelled", URL_7_1, (_Run(7, 1, "completed", "cancelled"),), False),
    ("no-attempt-url", None, CURRENT_RUNS, False),
    ("run-level-url-only", f"https://github.com/{REPO}/actions/runs/7", CURRENT_RUNS, False),
    ("other-repository-url", contract.attempt_url("mallory/agent-os", 7, 1), CURRENT_RUNS, False),
    ("no-validation-run", URL_7_1, (), False),
    ("provider-error", URL_7_1, CURRENT_RUNS, True),
])
def test_old_app_success_never_stands_in_for_a_newer_attempt(app_phase, name, url, runs, fails):
    receipt = _dispatch([_entry(1, "success", APP, url=url)], runs=runs, workflow_fails=fails)
    assert receipt["merge_authorized"] is False
    assert "checks.certification-stale" in receipt["reason_codes"]


def test_malformed_run_rows_fail_closed(app_phase):
    receipt = _dispatch([_entry(1, "success", APP, url=URL_7_1)],
                        runs=(_Run(7, 1, created="2026-99-01T00:00:00Z"),))
    assert "checks.certification-stale" in receipt["reason_codes"]


def test_actions_bound_phase_is_unchanged_by_freshness(candidate_phase):
    """Phase 1-2 consumers keep today's behaviour for the Actions-bound check."""
    receipt = _dispatch([_entry(1, "success", ACTIONS)])
    assert _passes_checks(receipt)


@pytest.mark.parametrize("certified,newest,conclusion,ok", [
    ((7, 1), (7, 1), "success", True),
    ((7, 1), (7, 2), "success", False),
    ((7, 1), (7, 1), None, False),
    ((7, 1), (7, 1), "failure", False),
    (None, (7, 1), "success", False),
    ((7, 1), None, "success", False),
])
def test_certification_invariant(certified, newest, conclusion, ok):
    assert contract.certification_is_current(certified, newest, conclusion) is ok


# Reviewed defect 2 (Dec 15): run 11 was re-run (attempt 2, started 04:20)
# after run 12 (created 04:10) succeeded. The contract is creation order, not
# most-recent start: GitHub documents that a re-run keeps the original event's
# GITHUB_SHA, and for pull_request that is the merge commit made when that run
# was triggered. Run 11 attempt 2 therefore re-tests an older base than run 12,
# so it must never replace run 12's verdict, in either direction.
URL_11_2, URL_12_1 = contract.attempt_url(REPO, 11, 2), contract.attempt_url(REPO, 12, 1)


def _rerun_rows(conclusion_11, conclusion_12):
    return (_Run(11, 2, "completed", conclusion_11, created="2026-07-26T04:00:00Z"),
            _Run(12, 1, "completed", conclusion_12, created="2026-07-26T04:10:00Z"))


def test_rerun_of_older_run_does_not_own_the_head():
    rows = [vars(r) for r in _rerun_rows("success", "success")]
    newest = contract.newest_validation_run(rows, HEAD)
    assert (newest["id"], newest["run_attempt"]) == (12, 1)


def test_rerun_of_older_merge_cannot_replace_newer_failure(app_phase):
    receipt = _dispatch([_entry(1, "success", APP, url=URL_11_2)],
                        runs=_rerun_rows("success", "failure"))
    assert receipt["merge_authorized"] is False
    assert "checks.certification-stale" in receipt["reason_codes"]


def test_newest_run_success_stands_after_older_run_is_rerun(app_phase):
    receipt = _dispatch([_entry(1, "success", APP, url=URL_12_1)],
                        runs=_rerun_rows("failure", "success"))
    assert "checks.certification-stale" not in receipt["reason_codes"]
    assert _passes_checks(receipt)


# --------------------------------------------- (C') the App publisher itself
def _run_event(action, status, run_id=7, attempt=1, head=HEAD):
    return {"action": action, "workflow_run": {
        "id": run_id, "run_attempt": attempt, "workflow_id": 55, "head_sha": head,
        "head_branch": "feat", "event": "pull_request", "path": contract.VALIDATION_WORKFLOW_PATH,
        "status": status, "conclusion": "success" if status == "completed" else None,
        "repository": {"full_name": REPO},
    }}


@pytest.fixture
def posts(monkeypatch):
    calls = []
    monkeypatch.setattr(pub, "post_status",
                        lambda *args: calls.append(args))
    return calls


def _app_args(tmp_path, event, **extra):
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event), encoding="utf-8")
    values = dict(repository=REPO, event=path, owner_certify=False, pr=0, head="")
    values.update(extra)
    return SimpleNamespace(**values)


def test_unconfigured_publisher_posts_nothing(unconfigured_app, tmp_path, posts):
    assert not contract.publisher_is_configured(pub.contract.STATUS_APP_PUBLISHER)
    assert pub.app_main(_app_args(tmp_path, _run_event("requested", "queued"))) == 0
    assert posts == []


def _live_attempt(monkeypatch, status, run_id=7, attempt=1):
    """The provider's current view of the attempt, read at decision time."""
    seen = []

    def api(endpoint):
        seen.append(endpoint)
        if endpoint != f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}":
            raise AssertionError(f"unexpected provider read {endpoint}")
        if isinstance(status, Exception):
            raise status
        return {"id": run_id, "run_attempt": attempt, "status": status}
    monkeypatch.setattr(pub, "api", api)
    return seen


def _late_start_provider(monkeypatch, *, verdict):
    """Attempt 7/1 has completed; the completion decision yields ``verdict``."""
    reads, decided = [], []

    def api(endpoint):
        reads.append(endpoint)
        if endpoint == f"repos/{REPO}/actions/runs/7/attempts/1":
            return _run_event("completed", "completed")["workflow_run"]
        return {"id": 55}  # the validation workflow, for the pre-write recheck

    def decide(event, repo):
        decided.append(event)
        return pub.result(verdict, "verdict")
    monkeypatch.setattr(pub, "api", api)
    monkeypatch.setattr(pub, "decide", decide)
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: (7, 1))
    monkeypatch.setattr(pub, "lookup_pr", lambda *a: {"number": 630})
    return reads, decided


def test_started_attempt_posts_attempt_bound_pending(candidate_phase, tmp_path, posts, monkeypatch):
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: (7, 1))
    _live_attempt(monkeypatch, "queued")
    assert pub.app_main(_app_args(tmp_path, _run_event("requested", "queued"))) == 0
    assert [(c[2], c[3], c[5]) for c in posts] == [(CANDIDATE, "pending", URL_7_1)]


def test_start_pending_survives_provider_error(candidate_phase, monkeypatch):
    def boom(*a):
        raise RuntimeError("provider down")
    monkeypatch.setattr(pub, "latest_attempt", boom)
    monkeypatch.setattr(pub, "api", boom)
    assert pub.decide_start(_run_event("requested", "queued"), REPO)["state"] == "pending"


def test_late_start_event_cannot_overwrite_newer_attempt(candidate_phase, monkeypatch):
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: (7, 2))
    assert pub.decide_start(_run_event("requested", "queued"), REPO)["state"] is None


# Reproduced defect 1 (Dec 15 review): run 7 attempt 1 completed and the App
# published success; the in_progress event for that same attempt arrived late.
# The newest-attempt check passes (it is still 7/1), so only the attempt's live
# status can tell the event is late. The late event restates the attempt's own
# verdict, so it can neither overwrite it with pending nor, when the completion
# job was cancelled in the concurrency queue, leave the check pending (QA gap).
@pytest.mark.parametrize("action,status", [("in_progress", "in_progress"), ("requested", "queued")])
def test_delayed_start_for_completed_attempt_keeps_its_verdict(
    candidate_phase, tmp_path, posts, monkeypatch, action, status,
):
    _completed(monkeypatch, newest=(7, 1))
    assert pub.app_main(_app_args(tmp_path, _run_event("completed", "completed"))) == 0
    assert [(c[3], c[5]) for c in posts] == [("success", URL_7_1)]
    reads, decided = _late_start_provider(monkeypatch, verdict="success")
    assert pub.decide_start(_run_event(action, status), REPO)["state"] == "success"
    assert pub.app_main(_app_args(tmp_path, _run_event(action, status))) == 0
    assert [c[3] for c in posts] == ["success", "success"]  # never pending
    assert all(c[5] == URL_7_1 for c in posts)
    # The verdict came from the provider's live record, not the event snapshot.
    assert f"repos/{REPO}/actions/runs/7/attempts/1" in reads
    assert decided[0]["workflow_run"]["status"] == "completed"


@pytest.mark.parametrize("verdict,code", [("success", 0), ("failure", 1), ("error", 1)])
def test_late_start_publishes_verdict_when_completion_job_never_ran(
    candidate_phase, tmp_path, posts, monkeypatch, verdict, code,
):
    """The completion job was cancelled while waiting; the late start recovers it."""
    _late_start_provider(monkeypatch, verdict=verdict)
    assert pub.app_main(_app_args(tmp_path, _run_event("in_progress", "in_progress"))) == code
    assert [(c[2], c[3], c[5]) for c in posts] == [(CANDIDATE, verdict, URL_7_1)]


@pytest.mark.parametrize("newest,pr", [((7, 2), True), ((8, 1), True), ((7, 1), False)])
def test_late_start_verdict_still_passes_the_prewrite_recheck(
    candidate_phase, tmp_path, posts, monkeypatch, newest, pr,
):
    _late_start_provider(monkeypatch, verdict="success")
    calls = iter([(7, 1), newest])  # decide_start's check, then the pre-write recheck
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: next(calls))
    monkeypatch.setattr(pub, "lookup_pr", lambda *a: {"number": 630} if pr else None)
    pub.app_main(_app_args(tmp_path, _run_event("in_progress", "in_progress")))
    assert posts == []


def test_late_start_with_no_verdict_publishes_nothing(candidate_phase, tmp_path, posts, monkeypatch):
    """A completed attempt the decision cannot certify gets no pending either."""
    _late_start_provider(monkeypatch, verdict=None)
    assert pub.app_main(_app_args(tmp_path, _run_event("requested", "queued"))) == 0
    assert posts == []


@pytest.mark.parametrize("live", ["in_progress", "queued", "waiting"])
def test_start_for_running_attempt_still_posts_pending(candidate_phase, monkeypatch, live):
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: (7, 1))
    _live_attempt(monkeypatch, live)
    assert pub.decide_start(_run_event("in_progress", "in_progress"), REPO)["state"] == "pending"


@pytest.mark.parametrize("live", [
    RuntimeError("provider down"), ValueError("malformed"),
    {"id": 7, "run_attempt": 2, "status": "completed"},   # another attempt's record
    {"id": 8, "run_attempt": 1, "status": "completed"},   # another run's record
    {"id": 7, "run_attempt": 1},                          # no status
    ["not", "a", "record"],
])
def test_unproven_completion_fails_closed_to_pending(candidate_phase, monkeypatch, live):
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: (7, 1))
    if isinstance(live, Exception):
        _live_attempt(monkeypatch, live)
    else:
        monkeypatch.setattr(pub, "api", lambda endpoint: live)
    assert pub.decide_start(_run_event("in_progress", "in_progress"), REPO)["state"] == "pending"


def test_publisher_ignores_rerun_of_older_run(candidate_phase, tmp_path, posts, monkeypatch):
    rows = [vars(r) | {"workflow_id": 55} for r in _rerun_rows("success", "failure")]
    monkeypatch.setattr(pub, "api", lambda endpoint: {"workflow_runs": rows})
    assert pub.latest_attempt(REPO, 55, HEAD) == (12, 1)
    start = _run_event("in_progress", "in_progress", run_id=11, attempt=2)
    assert pub.decide_start(start, REPO)["state"] is None


def test_start_event_from_another_workflow_is_ignored(candidate_phase):
    event = _run_event("requested", "queued")
    event["workflow_run"]["path"] = ".github/workflows/other.yml"
    assert pub.decide_start(event, REPO)["state"] is None


def _completed(monkeypatch, *, newest, pr=True, outcome="success"):
    monkeypatch.setattr(pub, "decide", lambda event, repo: pub.result(outcome, "verdict"))
    monkeypatch.setattr(pub, "lookup_pr", lambda *a: {"number": 630} if pr else None)
    monkeypatch.setattr(pub, "api", lambda endpoint: {"id": 55})
    monkeypatch.setattr(pub, "latest_attempt", lambda *a: newest)


def test_completed_attempt_posts_bound_verdict(candidate_phase, tmp_path, posts, monkeypatch):
    _completed(monkeypatch, newest=(7, 1))
    assert pub.app_main(_app_args(tmp_path, _run_event("completed", "completed"))) == 0
    assert [(c[2], c[3], c[5]) for c in posts] == [(CANDIDATE, "success", URL_7_1)]


@pytest.mark.parametrize("newest,pr", [((7, 2), True), ((8, 1), True), ((7, 1), False)])
def test_recheck_mismatch_publishes_nothing(candidate_phase, tmp_path, posts, monkeypatch, newest, pr):
    _completed(monkeypatch, newest=newest, pr=pr)
    pub.app_main(_app_args(tmp_path, _run_event("completed", "completed")))
    assert posts == []


def test_app_bound_phase_posts_both_contexts_after_flip(app_phase, tmp_path, posts, monkeypatch):
    _completed(monkeypatch, newest=(7, 1), outcome="failure")
    assert pub.app_main(_app_args(tmp_path, _run_event("completed", "completed"))) == 1
    assert sorted(c[2] for c in posts) == sorted([AUTH, CANDIDATE])
    assert {c[3] for c in posts} == {"failure"}


def test_rejected_publication_fails_the_job(monkeypatch):
    """Unauthorized publication (or a missing token) is an error, never silent."""
    monkeypatch.setattr(pub.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 1, "", "HTTP 403: Resource not accessible by integration"))
    with pytest.raises(SystemExit):
        pub.post_status(REPO, HEAD, CANDIDATE, "success", "x", URL_7_1)


@pytest.mark.parametrize("env", [
    {"GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REF": "refs/heads/main"},
    {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/feat"},
    {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
     "GITHUB_ACTOR": "Blummer92", "GITHUB_TRIGGERING_ACTOR": "mallory"},
])
def test_owner_certification_only_from_main_dispatch(candidate_phase, tmp_path, posts, monkeypatch, env):
    for key in ("GITHUB_EVENT_NAME", "GITHUB_REF", "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit):
        pub.app_main(_app_args(tmp_path, {}, owner_certify=True, pr=630, head=HEAD))
    assert posts == []


def test_non_owner_cannot_certify(monkeypatch):
    monkeypatch.setattr(pub, "api", lambda endpoint: {"owner": {"login": "Blummer92"}})
    outcome, certified = pub.decide_owner_certified(REPO, 630, HEAD, "mallory")
    assert outcome["state"] is None and certified is None


def test_owner_certification_cannot_lift_a_failure(monkeypatch):
    """Owner attestation lifts only the CI-authority hold, never a failed job."""
    monkeypatch.setattr(pub, "touches_authority", lambda paths: True)
    source = {"conclusion": "failure", "status": "completed"}
    held = pub.evaluate(source, [], set(), owner_certified=False)
    lifted = pub.evaluate(source, [], set(), owner_certified=True)
    assert lifted["state"] != "success" and held["state"] != "success"


def test_cli_modes_are_exclusive():
    with pytest.raises(SystemExit):
        pub.main(["--owner-certify", "--repository", REPO])
    with pytest.raises(SystemExit):
        pub.main(["--app", "--publish", "--repository", REPO])


def test_only_the_app_mode_writes_required_contexts():
    source = (ROOT / "scripts/agent_os_trusted_status_publisher.py").read_text()
    tree = ast.parse(source)
    users = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
             and "APP_PUBLISHED_CONTEXTS" in ast.unparse(node)}
    assert users == {"publish_app_status"}
    assert pub.CONTEXT not in (AUTH, CANDIDATE)
    assert source.count("subprocess.run(") == 2  # the status write and the API reader


# ------------------------------------- (A) one identity contract, all boundaries
def test_consumers_derive_identity_from_the_contract():
    assert mauth.AUTHORITATIVE_AGGREGATE_APP_IDENTITY == contract.consumer_identity(
        contract.AUTHORITATIVE_PUBLISHER)
    assert mauth.AUTHORITATIVE_AGGREGATE_CONTEXT == AUTH
    assert pub.SOURCE_PATH == contract.VALIDATION_WORKFLOW_PATH


def test_ruleset_adapter_binds_the_contract_integration_id():
    path = ROOT / "08_Tooling/workflow-scheduler/src/workflow_scheduler/adapters/github_ruleset_admin_adapter.py"
    tree = ast.parse(path.read_text())
    assigns = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
               for target in node.targets if isinstance(target, ast.Name)}
    assert ast.literal_eval(assigns["REQUIRED_CONTEXT"]) == AUTH
    value = assigns["REQUIRED_INTEGRATION_ID"]
    assert isinstance(value, ast.Attribute) and value.attr == "integration_id"
    local = {(alias.asname or alias.name): alias.name for node in tree.body
             if isinstance(node, ast.ImportFrom) and node.module == "scripts.agent_os_required_check"
             for alias in node.names}
    assert local.get(ast.unparse(value.value)) == "AUTHORITATIVE_PUBLISHER"


def test_identity_literals_live_only_in_the_contract():
    consumers = [
        "scripts/agent_os_issue_acceptance/merge_applicability.py",
        "scripts/agent_os_issue_acceptance/merge_authorization.py",
        "scripts/agent_os_issue_labels/ready_admission_actions.py",
        "scripts/agent_os_notion_lessons_write/protected_publisher.py",
        "scripts/agent_os_trusted_status_publisher.py",
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/adapters/github_ruleset_admin_adapter.py",
    ]
    for rel in consumers:
        text = (ROOT / rel).read_text()
        assert not re.search(r"\b(15368|41898282)\b", text), rel


def test_app_identity_is_blank_or_fully_configured():
    app = contract.STATUS_APP_PUBLISHER
    blank = app == contract.StatusPublisher("", 0, "", 0)
    assert blank or contract.publisher_is_configured(app)
    assert contract.publisher_is_configured(contract.AUTHORITATIVE_PUBLISHER)


@pytest.mark.parametrize("publisher,ok", [
    (APP, True), (ACTIONS, True),
    (APP._replace(login="agent-os-status-publisher"), False),
    (APP._replace(login="other[bot]"), False),
    (APP._replace(user_id=0), False),
    (APP._replace(integration_id=0), False),
])
def test_publisher_names_must_agree(publisher, ok):
    assert contract.publisher_is_configured(publisher) is ok


def test_phase_marker_matches_who_posts_the_required_context():
    """Exactly one source posts the bound context in any phase."""
    validation = (WORKFLOWS / "agent-os-validation.yml").read_text()
    actions_posts = "-f context=agent-os/authoritative-aggregate " in validation
    app_posts = AUTH in contract.APP_PUBLISHED_CONTEXTS
    assert actions_posts is (contract.AUTHORITATIVE_PUBLISHER == ACTIONS)
    assert app_posts is (contract.AUTHORITATIVE_PUBLISHER == contract.STATUS_APP_PUBLISHER
                         and contract.publisher_is_configured(contract.STATUS_APP_PUBLISHER))
    assert not (actions_posts and app_posts)


def _ruleset(checks):
    return {"id": 19123362, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": [{"type": "required_status_checks",
                       "parameters": {"required_status_checks": checks}}]}


def _protected(monkeypatch, checks):
    answers = {"/branches/main": {"name": "main", "protected": True},
               "/rulesets/19123362": _ruleset(checks), "": {"default_branch": "main"}}
    monkeypatch.setattr(pp, "_get", lambda path: answers[path])
    return pp._main_protected()


def test_lesson_publisher_requires_the_contract_binding(monkeypatch):
    bound = {"context": AUTH, "integration_id": contract.AUTHORITATIVE_PUBLISHER.integration_id}
    assert _protected(monkeypatch, [bound]) is True
    assert _protected(monkeypatch, [bound, {"context": CANDIDATE, "integration_id": 123456}]) is True
    assert _protected(monkeypatch, [{"context": AUTH}]) is False  # any source
    assert _protected(monkeypatch, [bound, bound]) is False
    assert _protected(monkeypatch, [{"context": AUTH, "integration_id": 1}]) is False
    assert _protected(monkeypatch, []) is False


def test_lesson_publisher_follows_the_flip(app_phase, monkeypatch):
    assert _protected(monkeypatch, [{"context": AUTH, "integration_id": APP.integration_id}]) is True
    assert _protected(monkeypatch, [{"context": AUTH, "integration_id": 15368}]) is False


# ------------------------------------------------ (D) workflow static checks
def _load(path):
    return yaml.safe_load(Path(path).read_text())


def _triggers(doc):
    return doc.get("on", doc.get(True))


def check_app_job(doc):
    """Return the problems with the App publisher job; empty means safe."""
    problems = []
    job = doc["jobs"].get("publish-app") or {}
    triggers = _triggers(doc) or {}
    if set(triggers) - {"workflow_run", "workflow_dispatch"}:
        problems.append("unexpected trigger")
    if job.get("environment") != "agent-os-status-publisher":
        problems.append("not in the main-only environment")
    if job.get("permissions") != {"contents": "read"}:
        problems.append("workflow token can write")
    if job.get("continue-on-error"):
        problems.append("continue-on-error")
    condition = re.sub(r"\s+", " ", str(job.get("if", "")))
    for needed in ("github.ref == 'refs/heads/main'",
                   "github.actor == github.repository_owner",
                   "github.triggering_actor == github.repository_owner",
                   "github.event.workflow_run.event == 'pull_request'"):
        if needed not in condition:
            problems.append(f"missing gate: {needed}")
    for step in job.get("steps", []):
        uses, run = step.get("uses", ""), step.get("run", "")
        text = json.dumps(step)
        if uses and not re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses):
            problems.append(f"unpinned action {uses}")
        if "download-artifact" in uses:
            problems.append("downloads artifacts")
        if uses.startswith("actions/checkout"):
            with_ = step.get("with", {})
            if with_.get("ref") != "${{ github.event.repository.default_branch }}":
                problems.append("checks out a non-default ref")
            if with_.get("persist-credentials") is not False:
                problems.append("persists credentials")
        if step.get("continue-on-error") or re.search(r"always\(\)|failure\(\)", str(step.get("if", ""))):
            problems.append("runs after a failed step")
        if run and not run.startswith("python3 scripts/agent_os_trusted_status_publisher.py --app"):
            problems.append(f"unexpected command {run!r}")
        if re.search(r"pip|npm|head_sha\s*}}|head\.sha|github\.event\.pull_request", run):
            problems.append("installs or references PR code")
        if "${{" in run:
            problems.append("expression interpolated into a shell command")
        token = (step.get("env") or {}).get("GH_TOKEN")
        if token is not None and token != "${{ steps.app_token.outputs.token }}":
            problems.append("status token is not the App token")
        if "github.token" in text or "GITHUB_TOKEN" in text:
            problems.append("workflow token used")
    mint = [s for s in job.get("steps", []) if s.get("id") == "app_token"]
    if len(mint) != 1 or mint[0]["with"].get("permission-statuses") != "write":
        problems.append("App token not minted once with statuses: write")
    elif any(key.startswith("permission-") and value == "write" and key != "permission-statuses"
             for key, value in mint[0]["with"].items()):
        problems.append("App token has extra write scope")
    return problems


def test_app_publisher_job_is_isolated():
    assert check_app_job(_load(PILOT)) == []


@pytest.mark.parametrize("mutate,expected", [
    (lambda j: j.pop("environment"), "not in the main-only environment"),
    (lambda j: j.__setitem__("permissions", {"statuses": "write"}), "workflow token can write"),
    (lambda j: j["steps"][0]["with"].__setitem__("ref", "${{ github.event.workflow_run.head_sha }}"),
     "checks out a non-default ref"),
    (lambda j: j["steps"][2]["env"].__setitem__("GH_TOKEN", "${{ github.token }}"),
     "status token is not the App token"),
    (lambda j: j["steps"][2].__setitem__("continue-on-error", True), "runs after a failed step"),
    (lambda j: j["steps"][2].__setitem__("if", "${{ always() }}"), "runs after a failed step"),
    (lambda j: j["steps"].insert(1, {"uses": "actions/download-artifact@v4"}), "downloads artifacts"),
    (lambda j: j["steps"].insert(1, {"run": "pip install -r requirements.txt"}),
     "installs or references PR code"),
    (lambda j: j.__setitem__("if", "${{ vars.AGENT_OS_STATUS_APP_CLIENT_ID != '' }}"),
     "missing gate: github.actor == github.repository_owner"),
    (lambda j: j["steps"][1]["with"].__setitem__("permission-contents", "write"),
     "App token has extra write scope"),
])
def test_app_job_checker_catches_planted_weakness(mutate, expected):
    doc = _load(PILOT)
    mutate(doc["jobs"]["publish-app"])
    assert expected in check_app_job(doc)


def test_planted_pull_request_target_trigger_is_caught():
    doc = _load(PILOT)
    _triggers(doc)["pull_request_target"] = None
    assert "unexpected trigger" in check_app_job(doc)


def _workflow_docs():
    return {path.name: path.read_text() for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def check_secret_isolation(docs):
    problems = []
    for name, text in docs.items():
        doc = yaml.safe_load(text)
        if "pull_request_target" in (_triggers(doc) or {}):
            problems.append(f"{name}: pull_request_target")
        for job_name, job in (doc.get("jobs") or {}).items():
            body = json.dumps(job)
            if "AGENT_OS_STATUS_APP_PRIVATE_KEY" in body and job.get("environment") != "agent-os-status-publisher":
                problems.append(f"{name}:{job_name}: App key outside the environment")
            if CANDIDATE in body and not (name == PILOT.name and job_name == "publish-app"):
                problems.append(f"{name}:{job_name}: posts the candidate context")
    return problems


def test_app_key_and_candidate_context_stay_in_the_publisher_job():
    assert check_secret_isolation(_workflow_docs()) == []


def test_secret_isolation_checker_catches_planted_leak():
    docs = _workflow_docs()
    docs["planted.yml"] = (
        "on: {pull_request_target: {}}\njobs:\n  leak:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo ${{ secrets.AGENT_OS_STATUS_APP_PRIVATE_KEY }}\n"
        f"      - run: gh api -f context={CANDIDATE}\n")
    problems = check_secret_isolation(docs)
    assert "planted.yml: pull_request_target" in problems
    assert "planted.yml:leak: App key outside the environment" in problems
    assert "planted.yml:leak: posts the candidate context" in problems


def test_yaml_is_a_declared_dependency_of_the_required_lane():
    requirements = (ROOT / "requirements-dev.txt").read_text()
    assert re.search(r"^pyyaml>=", requirements, re.M | re.I)
    validation = (WORKFLOWS / "agent-os-validation.yml").read_text()
    assert "python -m pip install -r requirements-dev.txt" in validation


def test_record_producer_refuses_what_dispatch_would_refuse_as_stale(app_phase):
    """The owner console applies the same freshness rule before minting a record."""
    from scripts.agent_os_issue_acceptance import merge_authorization_owner_console as console
    source = Path(console.__file__).read_text()
    assert "_merge_applicability._requires_certification(context)" in source
    assert "_merge_applicability._certification_current(repo, head, context)" in source
    assert ma._requires_certification(AUTH) is True
    assert ma._requires_certification("CI") is False


# ------------------------------------------------------------ packaging (#4316)
_SHIPPED_CONSUMERS = (
    "scripts/agent_os_issue_acceptance/merge_applicability.py",
    "scripts/agent_os_issue_acceptance/merge_authorization.py",
    "scripts/agent_os_issue_labels/ready_admission_actions.py",
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/adapters/github_ruleset_admin_adapter.py",
)


def test_gate_reexports_the_one_contract():
    """The gate CLI reads the very same contract objects, not a copy."""
    for name in ("AUTHORITATIVE_STATUS_CONTEXT", "AUTHORITATIVE_PUBLISHER",
                 "STATUS_APP_PUBLISHER", "select_trusted_status",
                 "latest_authoritative_state", "newest_validation_run"):
        assert getattr(aggregate_gate, name) is getattr(contract, name), name


def test_scheduler_wheel_ships_the_contract_its_consumers_import():
    """Installed wheels import the contract; the gate module never ships."""
    import tomllib

    config = tomllib.loads(
        (ROOT / "08_Tooling/workflow-scheduler/pyproject.toml").read_text())["tool"]["setuptools"]
    assert "scripts.agent_os_required_check" in config["packages"]
    assert config["package-dir"]["scripts.agent_os_required_check"] == \
        "../../scripts/agent_os_required_check"
    for rel in _SHIPPED_CONSUMERS:
        tree = ast.parse((ROOT / rel).read_text())
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not any(m and m.endswith("agent_os_aggregate_gate") for m in modules), rel
        assert {"scripts.agent_os_required_check", "agent_os_required_check"} & modules, rel


def test_contract_changes_are_ci_authority_changes():
    assert pub.touches_authority({"scripts/agent_os_required_check/__init__.py"})


def test_qa_context_unconfigured_app_trusts_nothing():
    """F-01 slice 1: QA context registered, App blank, nothing trusted yet."""
    assert contract.INDEPENDENT_QA_STATUS_CONTEXT == "agent-os/independent-qa-v2"
    assert not contract.publisher_is_configured(contract.QA_APP_PUBLISHER)
    assert contract.trusted_publisher_for(
        contract.INDEPENDENT_QA_STATUS_CONTEXT) is None
    forged = {"id": 1, "context": contract.INDEPENDENT_QA_STATUS_CONTEXT,
              "state": "success",
              "creator": {"login": "github-actions[bot]", "id": 41898282}}
    assert contract.select_trusted_status(
        [forged], contract.INDEPENDENT_QA_STATUS_CONTEXT) is None


def test_qa_context_trusted_only_from_qa_app(monkeypatch):
    qa_app = contract.StatusPublisher(
        login="agent-os-independent-qa[bot]", user_id=900002,
        app_slug="agent-os-independent-qa", integration_id=123457)
    monkeypatch.setattr(contract, "QA_APP_PUBLISHER", qa_app)
    context = contract.INDEPENDENT_QA_STATUS_CONTEXT
    entries = [
        {"id": 1, "context": context, "state": "success",
         "creator": {"login": qa_app.login, "id": qa_app.user_id}},
        {"id": 2, "context": context, "state": "success",
         "creator": {"login": "github-actions[bot]", "id": 41898282}},
    ]
    assert contract.select_trusted_status(entries, context)["id"] == 1
    assert contract.select_trusted_status([entries[1]], context) is None
