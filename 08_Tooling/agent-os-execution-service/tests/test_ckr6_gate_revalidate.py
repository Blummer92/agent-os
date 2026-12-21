"""Offline controls for the default-branch CKR6 comment revalidation lane."""
from __future__ import annotations

import pytest

from agent_os_execution_service import ckr6_gate_revalidate as r

SHA = "a" * 40
REPO = r.REPO
EVENT = {
    "repository": {"full_name": REPO},
    "issue": {"number": 2425},
    "comment": {
        "id": 100, "created_at": "2026-11-14T16:00:00Z",
        "updated_at": "2026-11-14T16:00:00Z",
        "user": {"id": r.OWNER_ID, "login": "Blummer92"},
        "body": '/agent-os ckr6 {"operation":"issue-start","repository":"Blummer92/agent-os",'
                '"issue_number":2425,"task_reference":"PR #3966 head ' + SHA + '"}',
    },
}


def pr(number=3966, sha=SHA, body="Part of #2425", branch="agent/test"):
    return {
        "number": number, "state": "open", "merged": False, "body": body,
        "head": {"sha": sha, "ref": branch, "repo": {"full_name": REPO}},
    }


def runs(number=3966, sha=SHA, branch="agent/test"):
    return {"workflow_runs": [{
        "id": 88, "created_at": "2026-11-14T04:00:00Z",
        "head_sha": sha, "head_branch": branch, "event": "pull_request",
        "path": ".github/workflows/" + r.WORKFLOW,
        "pull_requests": [{"number": number}],
    }]}



JOBS_PATH = "/actions/runs/88/jobs?filter=latest&per_page=100"


def gate_jobs(run_id=88, conclusion="failure", extra=()):
    """Latest-attempt job population of the exact-head gate run."""
    jobs = [
        {"id": 880, "run_id": run_id, "name": r.GATE_JOB_NAME,
         "status": "completed", "conclusion": conclusion},
        {"id": 881, "run_id": run_id, "name": "CKR6 exact-ID full-suite baseline comparison",
         "status": "completed", "conclusion": "success"},
        {"id": 882, "run_id": run_id, "name": "CKR6 focused independent QA (exact head)",
         "status": "completed", "conclusion": "success"},
        *extra,
    ]
    return {"total_count": len(jobs), "jobs": jobs}


def test_trusted_owner_and_producer_trigger():
    assert r.triggered(EVENT)
    bot = {**EVENT, "comment": {"id": 101, "user": {"id": r.BOT_ID},
                                "body": "<!-- agent-os-ckr6-result:v1 -->\n{}"}}
    assert r.triggered(bot)


@pytest.mark.parametrize("change", [
    {"repository": {"full_name": "someone/else"}},
    {"issue": {"number": True}},
    {"comment": {"id": 1, "user": {"id": 6}, "body": "/agent-os ckr6 {}"}},
    {"comment": {"id": 1, "user": {"id": r.OWNER_ID}, "body": "ordinary comment"}},
    {"comment": {"id": 1, "user": {"id": r.BOT_ID}, "body": "/agent-os ckr6 {}"}},
])
def test_untrusted_comment_never_triggers(change):
    assert not r.triggered({**EVENT, **change})


def test_select_run_binds_exact_pr_head_and_identity():
    assert r.select_run(pr(), runs()) == 88
    with pytest.raises(ValueError, match="gate-run-association-unverified"):
        r.select_run(pr(3967), runs())
    assert r.select_run(pr(sha="b" * 40), runs()) is None
    assert r.select_run(pr(branch="another"), runs()) is None
    assert r.select_run({**pr(), "state": "closed"}, runs()) is None
    assert r.select_run({**pr(), "head": {**pr()["head"], "repo": {"full_name": "fork/name"}}}, runs()) is None


def test_missing_or_bad_association_is_never_accepted():
    data = runs()
    data["workflow_runs"][0]["pull_requests"] = []
    with pytest.raises(ValueError, match="association"):
        r.select_run(pr(), data)
    data["workflow_runs"][0]["pull_requests"] = None
    with pytest.raises(ValueError, match="association"):
        r.select_run(pr(), data)


def test_incomplete_run_page_never_selects_an_unproven_latest_run():
    page = runs()
    page["workflow_runs"] = page["workflow_runs"] * 100
    with pytest.raises(ValueError, match="incomplete"):
        r.select_run(pr(), page)


def test_no_matching_run_is_a_blocker_not_a_silent_success(monkeypatch):
    writes = []

    def fake(method, path, token):
        if method == "POST":
            writes.append(path)
        if path.startswith("/pulls?"):
            return [pr()]
        if path == "/pulls/3966":
            return pr()
        if path.startswith("/actions/workflows/"):
            return {"workflow_runs": []}
        raise AssertionError(path)

    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(ValueError, match="gate-run-missing"):
        r.revalidate(EVENT, "token")
    assert writes == []


def test_wrong_workflow_never_rerun():
    data = runs()
    data["workflow_runs"][0]["path"] = ".github/workflows/other.yml"
    assert r.select_run(pr(), data) is None


def test_issue_comment_selects_only_matching_pr(monkeypatch):
    requests = []
    def fake(method, path, token):
        requests.append((method, path))
        if path.startswith("/pulls?"):
            return [pr(), pr(4000, body="Part of #3418"),
                    pr(4001, body="Part of #2425\nPart of #3418")]
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    assert r.current_targets(EVENT, "token") == [3966]
    assert requests == []  # no broad PR census: one explicit target only


def test_pr_thread_does_not_enumerate_issue_population():
    e = {**EVENT,
         "issue": {"number": 3966, "pull_request": {"url": "safe"}},
         "comment": {**EVENT["comment"], "body": EVENT["comment"]["body"].replace(
             '"issue_number":2425', '"issue_number":3966')}}
    assert r.current_targets(e, "unused") == [3966]


def test_revalidate_reruns_only_verified_existing_run(monkeypatch):
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        if path.startswith("/pulls?"):
            return [pr()]
        if path == "/pulls/3966":
            return pr()
        if path.startswith("/actions/workflows/"):
            return runs()
        if (method, path) == ("GET", JOBS_PATH):
            return gate_jobs()
        if path == "/actions/jobs/880/rerun" and method == "POST":
            return None
        raise AssertionError((method, path))
    monkeypatch.setattr(r, "api", fake)
    assert r.revalidate(EVENT, "token") == [88]
    assert [method for method, _ in calls] == ["GET", "GET", "GET", "POST"]


def test_untrusted_trigger_never_fetches_or_writes(monkeypatch):
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("unauthorized provider call"))
    event = {**EVENT, "comment": {"id": 44, "user": {"id": 9}, "body": "noise"}}
    assert r.revalidate(event, "token") == []


def test_unverified_run_causes_no_post(monkeypatch):
    writes = []
    def fake(method, path, token):
        if method == "POST":
            writes.append(path)
        if path.startswith("/pulls?"):
            return [pr()]
        if path == "/pulls/3966":
            return pr()
        if path.startswith("/actions/workflows/"):
            return {"workflow_runs": [{"id": 88, "head_sha": SHA,
                                        "head_branch": "agent/test",
                                        "event": "pull_request",
                                        "path": ".github/workflows/" + r.WORKFLOW,
                                        "pull_requests": None}]}
        return None
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(ValueError):
        r.revalidate(EVENT, "token")
    assert writes == []


# #3418 live 2026-11-14: learning requests must not census three legacy Draft PRs.
def _event_for(data, *, issue_number=3418, pr_thread=False):
    import json
    event = {
        "repository": {"full_name": REPO},
        "issue": {"number": issue_number},
        "comment": {
            "id": 6880156571, "created_at": "2026-11-14T15:55:08Z",
            "updated_at": "2026-11-14T15:55:08Z",
            "user": {"id": r.OWNER_ID, "login": "Blummer92"},
            "body": "/agent-os ckr6 " + json.dumps(data, sort_keys=True, separators=(",", ":")),
        },
    }
    if pr_thread:
        event["issue"]["pull_request"] = {"url": "https://api.github.com/repos/Blummer92/agent-os/pulls/3824"}
    return event


def test_live_3418_positive_lesson_retrieval_does_not_census_prs(monkeypatch):
    payload = {
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "CKR6-POSITIVE-READ-20261114-R02: verify live eligible lesson selection",
        "ecosystem_hints": ["agent-os"], "language_hints": ["python"],
        "capability_keywords": ["testing", "failure-avoidance", "lessons-learned"],
        "target_path_hints": ["08_Tooling/agent-os-execution-service/src/agent_os_execution_service/lesson_learning_loop.py"],
        "canonical_rule_refs": ["https://github.com/Blummer92/agent-os/issues/3418"],
        "known_knowledge_refs": ["LL-87"], "specialized_knowledge_required": True,
    }
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("learning request must not read PR population"))
    result = r.evaluate(_event_for(payload), "unused")
    assert result["disposition"] == "not-applicable"
    assert result["run_ids"] == []


def test_live_3418_refinement_does_not_census_prs(monkeypatch):
    payload = {
        "operation": "lesson-refinement", "repository": REPO, "issue_number": 3418,
        "task_reference": "CKR7-LIVE-20261114-R03-verify-owner-LL87-use-receipt",
        "refinement": {
            "lesson_id": "LL-87", "source_revision": "2026-10-05T13:06:00.000Z",
            "receipt_refs": ["https://api.github.com/repos/Blummer92/agent-os/issues/comments/6880266923"],
            "evidence": [{
                "reference": "https://github.com/Blummer92/agent-os/pull/3824",
                "effect": "confirms",
                "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/3418"],
                "evidence_refs": ["https://github.com/Blummer92/agent-os/pull/3824"],
            }],
        },
    }
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("refinement must not rerun unrelated PR gate"))
    result = r.evaluate(_event_for(payload), "unused")
    assert result == {"disposition": "not-applicable", "reason_code": "learning-operation", "run_ids": []}


def test_explicit_issue_pr_head_is_one_target_not_a_linked_pr_sweep():
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    assert r.current_targets(event, "unused") == [3824]


def test_exact_pr_without_initial_run_stays_blocked(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    writes = []
    def fake(method, path, token):
        if method == "POST":
            writes.append(path)
        if path == "/pulls/3824":
            return pr(number=3824, body="Part of #3418")
        if path.startswith("/actions/workflows/"):
            return {"total_count": 0, "workflow_runs": []}
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="gate-run-missing"):
        r.evaluate(event, "unused")
    assert writes == []


def test_closed_pr_is_not_a_rerun_target(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    calls = []
    def fake(method, path, token):
        calls.append(path)
        assert path == "/pulls/3824"
        return pr(number=3824, body="Part of #3418") | {"state": "closed"}
    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "unused")["reason_code"] == "pr-closed"
    assert calls == ["/pulls/3824"]


def test_missing_published_run_association_is_explicit_stop():
    data = runs(number=3966)
    data["workflow_runs"][0]["pull_requests"] = []
    with pytest.raises(r.RevalidationBlocked, match="gate-run-association-unverified"):
        r.select_run(pr(), data)


def test_real_api_permission_denial_does_not_log_body(monkeypatch):
    from urllib.error import HTTPError
    def forbidden(*args, **kwargs):
        raise HTTPError("https://api.github.com/", 403, "private-token-is-not-a-reason", {}, None)
    monkeypatch.setattr(r.urllib.request, "urlopen", forbidden)
    with pytest.raises(r.RevalidationBlocked, match="rerun-permission-denied"):
        r.api("POST", "/actions/jobs/880/rerun", "secret-must-not-be-shown")


def test_edited_owner_record_fails_closed_even_if_head_is_exact(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    event["comment"]["updated_at"] = "2026-11-14T15:56:08Z"
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("edited request cannot route"))
    with pytest.raises(r.RevalidationBlocked, match="request-provenance-unverified"):
        r.evaluate(event, "unused")

def test_postback_complete_refuses_missing_result_and_never_posts(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        if "/comments?per_page=100&since=" in path:
            return []
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="result-not-returned"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_postback_complete_requires_single_correlated_bot_result(monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    result = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "one",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 200, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:56:08Z",
        "updated_at": "2026-11-14T15:56:08Z",
        "body": serialize_ckr6_result_comment(result, request_comment_id=6880156571),
    }
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        if "/comments?per_page=100&since=" in path:
            return [receipt]
        if path == "/pulls/3824":
            return pr(3824, sha=SHA, body="Part of #3418")
        if path.startswith("/actions/workflows/"):
            return runs()
        if path == "/actions/runs/88":
            return {"id": 88, "status": "completed", "run_attempt": 1}
        if (method, path) == ("GET", JOBS_PATH):
            return gate_jobs()
        if path == "/actions/jobs/880/rerun" and method == "POST":
            return None
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    # The request and receipt are verified, but the synthetic run association
    # belongs to PR #3966, so this must fail closed before any POST.
    with pytest.raises(r.RevalidationBlocked, match="gate-run"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)
    receipt["body"] = serialize_ckr6_result_comment(
        {**result, "attempt_id": "wrong"}, request_comment_id=6880156571
    )
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r.evaluate(event, "unused", postback_complete=True)


RECEIPT_AT = "2026-11-14T15:56:08Z"


def test_postback_complete_rejects_active_or_repeated_run(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    # Exercise the completed-run guard after the separately tested receipt
    # check; never create a check or synthesize a successful gate.
    monkeypatch.setattr(r, "_completed_result_for_owner", lambda *_: {"status": "insufficient", "receipt_created_at": RECEIPT_AT})
    def fake(method, path, token):
        if path == "/pulls/3824":
            return pr(3824, sha=SHA, body="Part of #3418")
        if path.startswith("/actions/workflows/"):
            listing = runs()
            listing["workflow_runs"][0]["pull_requests"] = [{"number": 3824}]
            return listing
        if path == "/actions/runs/88":
            return {"id": 88, "status": "in_progress", "run_attempt": 1}
        if method == "POST":
            pytest.fail("active gate must not be rerun")
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    with pytest.raises(r.RevalidationBlocked, match="gate-run-in-progress"):
        r.evaluate(event, "unused", postback_complete=True)



def test_postback_waits_for_existing_gate_to_complete_then_reruns_once(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    count = {"n": 0}
    sleeps = []
    def fake(method, path, token):
        if method == "GET" and path == "/actions/runs/88":
            count["n"] += 1
            if count["n"] < 3:
                calls.append((method, path))
                return {"id": 88, "status": "in_progress", "run_attempt": 1}
        return original(method, path, token)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda seconds: sleeps.append(seconds))
    result = r.evaluate(event, "unused", postback_complete=True)
    assert result["disposition"] == "rerun-requested"
    assert count["n"] == 3
    assert sleeps == [r.GATE_POLL_INTERVAL_SECONDS] * 2
    assert [x for x in calls if x[0] == "POST"] == [
        ("POST", "/actions/jobs/880/rerun")
    ]


def test_long_gate_finishes_after_old_sixty_second_window_and_reruns(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    initial = r.api
    polls = {"count": 0}
    sleeps = []

    def fake(method, path, token):
        if (method, path) == ("GET", "/actions/runs/88"):
            polls["count"] += 1
            if polls["count"] <= 7:
                calls.append((method, path))
                return {"id": 88, "status": "in_progress", "run_attempt": 1}
        return initial(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda seconds: sleeps.append(seconds))
    assert r.evaluate(event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert polls["count"] == 8
    assert len(sleeps) == 7
    assert all(seconds == r.GATE_POLL_INTERVAL_SECONDS for seconds in sleeps)
    assert sum(sleeps) > 60
    assert [entry for entry in calls if entry[0] == "POST"] == [
        ("POST", "/actions/jobs/880/rerun")
    ]


def test_postback_wait_timeout_is_finite_and_posts_nothing(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "in_progress", "run_attempt": 1,
    })
    sleeps = []
    monkeypatch.setattr(r.time, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(r.RevalidationBlocked, match="gate-run-in-progress"):
        r.evaluate(event, "unused", postback_complete=True)
    assert len([x for x in calls if x == ("GET", "/actions/runs/88")]) == r.MAX_GATE_POLL_READS
    assert sleeps == [r.GATE_POLL_INTERVAL_SECONDS] * (r.MAX_GATE_POLL_READS - 1)
    assert not any(x[0] == "POST" for x in calls)


@pytest.mark.parametrize("payload", [
    {"id": 89, "status": "completed", "run_attempt": 1},
    {"id": 88, "status": "completed", "run_attempt": True},
    {"id": 88, "status": "unknown", "run_attempt": 1},
    {"id": 88, "status": "completed", "run_attempt": 0},
])
def test_postback_wait_rejects_invalid_run_without_post(monkeypatch, payload):
    event, calls = _postback_fixture(monkeypatch, payload)
    monkeypatch.setattr(r.time, "sleep", lambda _: pytest.fail("invalid state must not sleep"))
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(x[0] == "POST" for x in calls)


def test_postback_attempt_drift_fails_closed_without_post(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "run_attempt": 2,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    seen = {"n": 0}
    def fake(method, path, token):
        if method == "GET" and path == "/actions/runs/88":
            seen["n"] += 1
            if seen["n"] == 1:
                calls.append((method, path))
                return {"id": 88, "status": "in_progress", "run_attempt": 1}
        return original(method, path, token)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.evaluate(event, "unused", postback_complete=True)
    assert seen["n"] == 2
    assert not any(method == "POST" for method, _ in calls)


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "timed_out", "action_required", "startup_failure", None])
def test_postback_nonrunnable_completed_gate_never_reruns(monkeypatch, conclusion):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": conclusion,
        "run_attempt": 1, "run_started_at": "2026-11-14T15:50:00Z",
    })
    monkeypatch.setattr(r.time, "sleep", lambda _: pytest.fail("no sleep"))
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_postback_immediate_completion_never_sleeps(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 2,
        "run_started_at": "2026-11-14T15:56:09Z",
    })
    monkeypatch.setattr(r.time, "sleep", lambda _: pytest.fail("completed gate must not wait"))
    result = r.evaluate(event, "unused", postback_complete=True)
    assert result["reason_code"] == "already-rerun"
    assert not any(x[0] == "POST" for x in calls)


def test_only_producer_postback_revalidates_under_bounded_permissions():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    assert not (root / ".github/workflows/agent-os-ckr6-comment-revalidation.yml").exists()
    workflow = (root / ".github/workflows/agent-os-ckr6.yml").read_text()
    job = workflow.split("  revalidate-after-postback:", 1)[1].split("  report-failure:", 1)[0]
    assert "needs: [classify, execute]" in job
    assert "actions: write" in job
    assert "persist-credentials: false" in job
    assert "ref: ${{ github.event.repository.default_branch }}" in job
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in job
    assert 'python3 -m venv "$RUNNER_TEMP/ckr6-revalidation-venv"' in job
    assert "ckr6_gate_revalidate --postback-complete" in job
    assert "NOTION_TOKEN" not in job
    assert all(
        f"{permission}: write" not in job
        for permission in ("statuses", "checks", "contents", "pull-requests")
    )


def test_postback_comment_population_boundary_100_fails_closed_99_is_complete(monkeypatch):
    """One valid receipt does not make a full, possibly truncated page complete."""
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment

    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    payload = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "one",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 200, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:56:08Z",
        "updated_at": "2026-11-14T15:56:08Z",
        "body": serialize_ckr6_result_comment(payload, request_comment_id=6880156571),
    }
    filler = [
        {"id": i + 300, "user": {"id": 12345},
         "created_at": "2026-11-14T15:56:09Z",
         "updated_at": "2026-11-14T15:56:09Z", "body": "irrelevant"}
        for i in range(99)
    ]
    state = {"count": 100}
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        assert method == "GET"
        assert "/comments?per_page=100&since=" in path
        return [receipt, *filler[:state["count"] - 1]]
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r._completed_result_for_owner(event, "unused")
    # The fake repeats the same server IDs on page two: fail closed on
    # an unstable population, not after burning the entire page budget.
    assert len(calls) == 2
    assert all(method != "POST" for method, _ in calls)

    state["count"] = 99
    calls.clear()
    result = r._completed_result_for_owner(event, "unused")
    assert result["request_comment_id"] == event["comment"]["id"]
    assert result["status"] == "insufficient"
    assert len(calls) == 1
    assert all(method != "POST" for method, _ in calls)


def test_postback_result_on_second_page_is_verified_without_mutation(monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    result = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "one",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 9000, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:57:08Z",
        "updated_at": "2026-11-14T15:57:08Z",
        "body": serialize_ckr6_result_comment(
            result, request_comment_id=event["comment"]["id"]
        ),
    }
    filler = [
        {"id": 300 + i, "user": {"id": 12345},
         "created_at": "2026-11-14T15:56:09Z",
         "updated_at": "2026-11-14T15:56:09Z", "body": "irrelevant"}
        for i in range(r.COMMENT_PAGE_SIZE)
    ]
    calls = []
    pages = {1: filler, 2: [receipt]}
    def fake(method, path, token):
        calls.append((method, path))
        assert method == "GET"
        assert "/comments?per_page=100&since=" in path
        page = int(path.rsplit("page=", 1)[1])
        return pages[page]
    monkeypatch.setattr(r, "api", fake)
    got = r._completed_result_for_owner(event, "unused")
    assert got["request_comment_id"] == event["comment"]["id"]
    assert got["receipt_created_at"] == receipt["created_at"]
    # Two bounded scans prove a stable population before selecting a result.
    assert len(calls) == 4
    assert calls[2:] == calls[:2]
    assert all(method != "POST" for method, _ in calls)


@pytest.mark.parametrize("bad_second_page, expected_calls", [
    ([{"id": 300, "user": {"id": 12345}, "body": "duplicate id"}], 2),
    ([{"id": 9001, "user": None, "body": "malformed author"}], 4),
    ([{"id": 9001, "user": {"id": 12345}, "body": "irrelevant"}] * 101, 2),
])
def test_postback_pagination_invalid_second_page_fails_closed(
    monkeypatch, bad_second_page, expected_calls,
):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    first = [
        {"id": 300 + i, "user": {"id": 12345}, "body": "noise"}
        for i in range(r.COMMENT_PAGE_SIZE)
    ]
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        assert method == "GET"
        return first if path.endswith("&page=1") else bad_second_page
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r._completed_result_for_owner(event, "unused")
    # Malformed author is checked after stable paging; malformed page or
    # repeated ID is rejected at once, before the second pass.
    assert len(calls) == expected_calls
    assert all(method != "POST" for method, _ in calls)


def test_postback_full_page_budget_fails_closed(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        assert method == "GET"
        page = int(path.rsplit("page=", 1)[1])
        return [
            {"id": page * 1000 + i, "user": {"id": 12345}, "body": "noise"}
            for i in range(r.COMMENT_PAGE_SIZE)
        ]
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r._completed_result_for_owner(event, "unused")
    assert len(calls) == r.MAX_COMMENT_PAGES
    assert all(method != "POST" for method, _ in calls)


def _postback_fixture(monkeypatch, run_payload, receipt=None):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    if receipt is None:
        receipt = {"status": "insufficient", "receipt_created_at": RECEIPT_AT}
    monkeypatch.setattr(r, "_completed_result_for_owner", lambda *_: receipt)
    calls = []

    def fake(method, path, token):
        calls.append((method, path))
        if path == "/pulls/3824":
            return pr(3824, sha=SHA, body="Part of #3418")
        if path.startswith("/actions/workflows/"):
            listing = runs()
            listing["workflow_runs"][0]["pull_requests"] = [{"number": 3824}]
            return listing
        if path == "/actions/runs/88":
            return run_payload
        if path == "/issues/3418/comments?per_page=100&page=1" and method == "GET":
            return [event["comment"]]
        if path == "/issues/3824/comments?per_page=100&page=1" and method == "GET":
            return []
        if (method, path) == ("GET", JOBS_PATH):
            return gate_jobs()
        if path == "/actions/jobs/880/rerun" and method == "POST":
            return None
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    return event, calls


def test_old_postback_cannot_rerun_after_new_owner_request(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    from copy import deepcopy
    newer = deepcopy(event["comment"])
    newer["id"] = event["comment"]["id"] + 1
    newer["created_at"] = newer["updated_at"] = "2026-11-14T16:00:01Z"
    original = r.api

    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3418/comments?per_page=100&page=1"):
            calls.append((method, path))
            return [event["comment"], newer]
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "unused", postback_complete=True) == {
        "disposition": "not-applicable", "reason_code": "request-superseded", "run_ids": [],
    }
    assert not any(method == "POST" for method, _ in calls)


def test_new_request_for_another_pr_does_not_supersede_target(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    from copy import deepcopy
    newer = deepcopy(event["comment"])
    newer["id"] = event["comment"]["id"] + 1
    newer["created_at"] = newer["updated_at"] = "2026-11-14T16:00:01Z"
    newer["body"] = newer["body"].replace("PR #3824", "PR #3825")
    original = r.api

    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3418/comments?per_page=100&page=1"):
            calls.append((method, path))
            return [event["comment"], newer]
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert [entry for entry in calls if entry[0] == "POST"] == [
        ("POST", "/actions/jobs/880/rerun")
    ]


def test_new_pr_thread_request_supersedes_old_issue_postback(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    from copy import deepcopy
    newer = deepcopy(event["comment"])
    newer["id"] = event["comment"]["id"] + 1
    newer["created_at"] = newer["updated_at"] = "2026-11-14T16:00:01Z"
    newer["body"] = newer["body"].replace('"issue_number":3418', '"issue_number":3824')
    original = r.api

    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3824/comments?per_page=100&page=1"):
            calls.append((method, path))
            return [newer]
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "unused", postback_complete=True) == {
        "disposition": "not-applicable", "reason_code": "request-superseded", "run_ids": [],
    }
    assert not any(method == "POST" for method, _ in calls)


def test_pr_thread_event_competes_with_linked_issue_request(monkeypatch):
    from copy import deepcopy
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    newer = deepcopy(event["comment"])
    newer["id"] = event["comment"]["id"] + 1
    newer["created_at"] = newer["updated_at"] = "2026-11-14T16:00:01Z"
    newer["body"] = newer["body"].replace('"issue_number":3418', '"issue_number":3824')
    pr_event = {
        **event,
        "issue": {"number": 3824, "pull_request": {"url": "https://api.github.com/repos/Blummer92/agent-os/pulls/3824"}},
        "comment": newer,
    }
    original = r.api

    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3824/comments?per_page=100&page=1"):
            return [newer]
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r, "_completed_result_for_owner", lambda *_: {
        "status": "insufficient", "receipt_created_at": "2026-11-14T16:01:00Z",
    })
    assert r.evaluate(pr_event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert [entry for entry in calls if entry[0] == "POST"] == [
        ("POST", "/actions/jobs/880/rerun")
    ]


def test_postback_refuses_pr_head_drift_after_gate_completes(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    pr_reads = {"n": 0}

    def fake(method, path, token):
        if (method, path) == ("GET", "/pulls/3824"):
            pr_reads["n"] += 1
            if pr_reads["n"] == 2:
                return pr(3824, sha="b" * 40, body="Part of #3418")
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="target-head-mismatch"):
        r.evaluate(event, "unused", postback_complete=True)
    assert pr_reads["n"] == 2
    assert not any(method == "POST" for method, _ in calls)


def test_postback_refuses_pr_parent_drift_after_gate_completes(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    reads = {"n": 0}

    def fake(method, path, token):
        if (method, path) == ("GET", "/pulls/3824"):
            reads["n"] += 1
            if reads["n"] == 2:
                return pr(3824, sha=SHA, body="Part of #8888")
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="pr-linkage-unverified"):
        r.evaluate(event, "unused", postback_complete=True)
    assert reads["n"] == 2
    assert not any(method == "POST" for method, _ in calls)


def test_postback_missing_latest_request_population_fails_closed(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api

    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3418/comments?per_page=100&page=1"):
            return []
        return original(method, path, token)

    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="request-provenance-unverified"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_second_request_same_head_reruns_attempt_two_finished_before_receipt(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 2,
        "run_started_at": "2026-11-14T15:50:00Z",
        "updated_at": "2026-11-14T15:50:30Z"})
    result = r.evaluate(event, "unused", postback_complete=True)
    assert result["disposition"] == "rerun-requested"
    assert [c for c in calls if c[0] == "POST"] == [("POST", "/actions/jobs/880/rerun")]


def test_straddling_attempt_started_before_receipt_finished_after_is_rerun(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 2,
        "run_started_at": "2026-11-14T15:56:00Z", "updated_at": "2026-11-14T15:56:40Z"})
    assert r.evaluate(event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert [c for c in calls if c[0] == "POST"] == [("POST", "/actions/jobs/880/rerun")]


def test_gate_attempt_started_after_receipt_is_not_rerun_again(monkeypatch):
    for started in ("2026-11-14T15:56:09Z", "2026-11-14T16:30:00Z"):
        event, calls = _postback_fixture(monkeypatch, {
            "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 2,
            "run_started_at": started, "updated_at": "2026-11-14T16:31:00Z"})
        assert r.evaluate(event, "unused", postback_complete=True) == {
            "disposition": "not-applicable", "reason_code": "already-rerun", "run_ids": []}
        assert not any(method == "POST" for method, _ in calls)


def test_missing_or_invalid_timing_fails_closed_without_rerun(monkeypatch):
    bad_runs = [
        {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1},
        {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1, "run_started_at": "yesterday"},
        {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1, "run_started_at": 5},
        # started in the same second as the receipt: ambiguous, fail closed
        {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1, "run_started_at": RECEIPT_AT},
        # updated_at alone is not accepted as the timing source
        {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1, "updated_at": "2026-11-14T15:50:00Z"},
    ]
    for payload in bad_runs:
        event, calls = _postback_fixture(monkeypatch, payload)
        with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
            r.evaluate(event, "unused", postback_complete=True)
        assert not any(method == "POST" for method, _ in calls)
    good = {"id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1, "run_started_at": "2026-11-14T15:50:00Z"}
    for receipt in ({"status": "insufficient"},
                    {"status": "insufficient", "receipt_created_at": "bad"}):
        event, calls = _postback_fixture(monkeypatch, good, receipt=receipt)
        with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
            r.evaluate(event, "unused", postback_complete=True)
        assert not any(method == "POST" for method, _ in calls)


def test_receipt_created_at_is_carried_from_the_matching_bot_receipt(monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h", "result_summary": "r",
        "repair_context": "ci-diagnosis",
    })
    payload = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "one",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 200, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:56:08Z", "updated_at": "2026-11-14T15:56:08Z",
        "body": serialize_ckr6_result_comment(payload, request_comment_id=event["comment"]["id"]),
    }
    monkeypatch.setattr(r, "api", lambda *_: [receipt])
    got = r._completed_result_for_owner(event, "unused")
    assert got["receipt_created_at"] == "2026-11-14T15:56:08Z"
    assert r._parse_time("2026-11-14T15:56:08Z") is not None
    assert r._parse_time("2026-11-14T15:56:08") is None
    assert r._parse_time(None) is None


def test_revalidation_job_install_pins_full_runtime_graph_in_isolated_venv():
    from pathlib import Path
    import re
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/agent-os-ckr6.yml").read_text(encoding="utf-8")
    block = text.split("- name: Install revalidation runtime in isolated environment")[1]
    bounded = block.split("\n\n", 1)[0]
    installed = re.findall(r"^\s*-e\s+(\S+?)\s*\\?$", bounded, re.MULTILINE)
    assert installed == [
        "08_Tooling/reusable-capability-registry",
        "08_Tooling/agent-memory-context-manager",
        "08_Tooling/workflow-scheduler",
        "src",
        ".",
        "08_Tooling/agent-os-execution-service",
    ]
    assert 'ckr6-revalidation-venv/bin/python" -m pip install' in bounded
    # The step that runs the verifier must use that same isolated interpreter.
    assert "ckr6-revalidation-venv/bin/python" in block.split("Verify completed result", 1)[1]


# --- Single target grammar (#3690 audit): revalidation reruns the gate, so it
# must interpret PR/head targets with the gate's own grammar, never a copy.
from agent_os_execution_service import ckr6_github_bridge as _bridge  # noqa: E402
from agent_os_execution_service import ckr6_mutation_gate as _gate  # noqa: E402


def test_revalidation_reuses_gate_target_grammar_and_identities():
    assert r.PR_REFERENCE is _gate._PR_TARGET_RE
    assert r.SHA_REFERENCE is _gate._HEAD_REFERENCE_RE
    assert r.MUTATION_OPERATIONS is _gate.BOUNDARY_OPERATIONS
    assert r.OWNER_ID == _gate.DEFAULT_ALLOWED_ACTOR_ID
    assert r.BOT_ID == _bridge.CKR6_PRODUCER_ACCOUNT_ID
    assert r.RESULT_MARKER == _bridge.CKR6_RESULT_MARKER


@pytest.mark.parametrize(
    "reference",
    ["PR # 4105 head", "PR\n#4105", "ÆPR#4105", "PR #4105 and PR #4106",
     "https://github.com/Blummer92/agent-os/pull/4105"],
)
def test_revalidation_and_gate_agree_on_pr_targets(reference):
    def numbers(regex):
        return {int(m.group(1) or m.group(2)) for m in regex.finditer(reference)}
    assert numbers(r.PR_REFERENCE) == numbers(_gate._PR_TARGET_RE)


@pytest.mark.parametrize("response_body", [
    b"x" * (r._MAX_RESPONSE_BYTES + 1),
    b"not-json",
    bytes([255]),
])
def test_revalidation_get_refuses_oversized_or_malformed_json_without_leaking_token(
    monkeypatch, response_body,
):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            assert size == r._MAX_RESPONSE_BYTES + 1
            return response_body[:size]

    monkeypatch.setattr(r.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    with pytest.raises(r.RevalidationBlocked, match="github-read-failed") as err:
        r.api("GET", "/issues/3418/comments?per_page=100", "never-log-this-token")
    assert "never-log-this-token" not in str(err.value)


def test_revalidation_get_decodes_valid_bounded_json_and_preserves_post_semantics(monkeypatch):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            assert size == r._MAX_RESPONSE_BYTES + 1
            return b'[{"id":1}]'

    monkeypatch.setattr(r.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    assert r.api("GET", "/issues/3418/comments?per_page=100", "token") == [{"id": 1}]


def test_revalidation_get_accepts_valid_json_at_the_exact_byte_limit(monkeypatch):
    limit = 64
    monkeypatch.setattr(r, "_MAX_RESPONSE_BYTES", limit)
    payload = b'[{"id":1}]'.ljust(limit, b" ")
    responses = iter((payload, payload + b" "))
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            assert size == limit + 1
            return next(responses)[:size]

    def read_only(request, *, timeout):
        calls.append(request.method)
        assert request.method == "GET"
        return Response()

    monkeypatch.setattr(r.urllib.request, "urlopen", read_only)
    path = "/issues/3418/comments?per_page=100"
    assert r.api("GET", path, "offline-fixture") == [{"id": 1}]
    with pytest.raises(r.RevalidationBlocked, match="^github-read-failed$"):
        r.api("GET", path, "offline-fixture")
    assert calls == ["GET", "GET"]


def test_select_run_picks_latest_exact_match_regardless_of_list_order():
    listing = runs()
    older = listing["workflow_runs"][0]
    later = {**older, "id": 89, "created_at": "2026-11-14T04:01:00Z"}
    assert r.select_run(pr(), {"total_count": 2, "workflow_runs": [later, older]}) == 89
    assert r.select_run(pr(), {"total_count": 2, "workflow_runs": [older, later]}) == 89


# Mutation QA follow-up for #4344: exact input boundaries, source-identity
# changes, and successful outcomes not exercised by failure-only fixtures.

@pytest.mark.parametrize("status, conclusion, expected", [
    ("completed", "success", True),
    ("completed", "failure", True),
    ("completed", "cancelled", False),
    ("completed", "timed_out", False),
    ("completed", None, False),
    ("queued", "success", False),
    ("in_progress", "failure", False),
])
def test_positive_and_negative_runnable_outcome_allowlist(status, conclusion, expected):
    assert r.is_runnable_gate_outcome({"status": status, "conclusion": conclusion}) is expected


@pytest.mark.parametrize("invalid", [
    {"state": "closed"},
    {"state": "merged"},
    {"head": None},
    {"head": {"sha": SHA, "ref": "agent/test", "repo": None}},
    {"head": {"sha": SHA, "ref": "agent/test", "repo": {"full_name": "other/repo"}}},
])
def test_negative_invalid_pr_identity_never_selects_run(invalid):
    assert r.select_run({**pr(), **invalid}, runs()) is None


@pytest.mark.parametrize("invalid_head", [
    {"sha": None},
    {"sha": 1},
    {"sha": "invalid"},
    {"ref": None},
    {"ref": 1},
    {"ref": ""},
])
def test_negative_invalid_head_identity_blocks_selection(invalid_head):
    value = pr()
    value["head"] = {**value["head"], **invalid_head}
    with pytest.raises(r.RevalidationBlocked, match="pr-head-unavailable"):
        r.select_run(value, runs())


@pytest.mark.parametrize("invalid_listing", [
    None,
    [],
    {},
    {"workflow_runs": None},
    {"workflow_runs": "not-a-list"},
])
def test_negative_invalid_run_listing_fails_closed(invalid_listing):
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.select_run(pr(), invalid_listing)


@pytest.mark.parametrize("count", [0, 2, 99, 101])
def test_negative_incomplete_run_total_count_mismatch_fails_closed(count):
    rows = runs()
    rows["total_count"] = count
    with pytest.raises(r.RevalidationBlocked, match="gate-run-population-incomplete"):
        r.select_run(pr(), rows)


@pytest.mark.parametrize("invalid_id", [None, False, 0, -1, "88"])
def test_negative_invalid_run_identifier_never_selected(invalid_id):
    rows = runs()
    rows["workflow_runs"][0]["id"] = invalid_id
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.select_run(pr(), rows)


@pytest.mark.parametrize("invalid_time", [None, False, 10])
def test_negative_invalid_run_creation_timestamp_never_selected(invalid_time):
    rows = runs()
    rows["workflow_runs"][0]["created_at"] = invalid_time
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.select_run(pr(), rows)


@pytest.mark.parametrize("field,wrong", [
    ("head_sha", "b" * 40),
    ("head_branch", "different-branch"),
    ("event", "push"),
    ("path", ".github/workflows/unrelated.yml"),
])
def test_negative_wrong_run_before_valid_run_does_not_hide_match(field, wrong):
    from copy import deepcopy
    rows = runs()
    unrelated = deepcopy(rows["workflow_runs"][0])
    unrelated[field] = wrong
    rows["workflow_runs"].insert(0, unrelated)
    rows["total_count"] = 2
    assert r.select_run(pr(), rows) == 88


def test_positive_latest_exact_run_wins_over_older_valid_and_other_pr():
    from copy import deepcopy
    listing = runs()
    old = deepcopy(listing["workflow_runs"][0])
    old["created_at"] = "2026-11-14T04:00:00Z"
    newer = deepcopy(old)
    newer.update({"id": 91, "created_at": "2026-11-14T04:10:00Z"})
    unrelated = deepcopy(old)
    unrelated.update({"id": 95, "created_at": "2026-11-14T05:00:00Z",
                      "head_sha": "b" * 40})
    listing["workflow_runs"] = [old, unrelated, newer]
    listing["total_count"] = 3
    assert r.select_run(pr(), listing) == 91


@pytest.mark.parametrize("kind,expected", [
    ("wrong_number", "pr-state-unavailable"),
    ("closed", "pr-state-unavailable"),
    ("wrong_repo", "pr-head-unavailable"),
    ("wrong_sha", "target-head-mismatch"),
    ("wrong_ref", "target-head-mismatch"),
    ("wrong_parent", "pr-linkage-unverified"),
])
def test_negative_pr_identity_drift_recheck_blocks_before_post(monkeypatch, kind, expected):
    from copy import deepcopy
    original = pr(number=3824, body="Part of #3418")
    current = deepcopy(original)
    if kind == "wrong_number":
        current["number"] = 3825
    elif kind == "closed":
        current["state"] = "closed"
    elif kind == "wrong_repo":
        current["head"]["repo"] = {"full_name": "untrusted/fork"}
    elif kind == "wrong_sha":
        current["head"]["sha"] = "b" * 40
    elif kind == "wrong_ref":
        current["head"]["ref"] = "different-branch"
    elif kind == "wrong_parent":
        current["body"] = "Part of #9999"
    reads = []
    def fake(method, path, token):
        reads.append((method, path))
        assert (method, path) == ("GET", "/pulls/3824")
        return current
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match=expected):
        r._verify_current_target(original, "token", number=3824, sha=SHA, issue=3418)
    assert reads == [("GET", "/pulls/3824")]


def test_positive_unchanged_pr_identity_recheck_returns_fresh_snapshot(monkeypatch):
    from copy import deepcopy
    original = pr(number=3824, body="Part of #3418")
    current = deepcopy(original)
    monkeypatch.setattr(r, "api", lambda *args: current)
    assert r._verify_current_target(original, "token", number=3824, sha=SHA, issue=3418) is current


def test_negative_untrusted_newer_comment_cannot_supersede_valid_owner(monkeypatch):
    from copy import deepcopy
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    untrusted = deepcopy(event["comment"])
    untrusted["id"] += 5
    untrusted["user"] = {"id": 99, "login": "not-the-owner"}
    untrusted["created_at"] = untrusted["updated_at"] = "2026-11-14T17:00:00Z"
    original_api = r.api
    def fake(method, path, token):
        if (method, path) == ("GET", "/issues/3418/comments?per_page=100&page=1"):
            calls.append((method, path))
            return [event["comment"], untrusted]
        return original_api(method, path, token)
    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert [call for call in calls if call[0] == "POST"] == [("POST", "/actions/jobs/880/rerun")]


def test_negative_duplicate_result_receipts_fail_closed(monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    payload = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "one",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 400, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:56:08Z",
        "updated_at": "2026-11-14T15:56:08Z",
        "body": serialize_ckr6_result_comment(payload, request_comment_id=event["comment"]["id"]),
    }
    second = {**receipt, "id": 401, "created_at": "2026-11-14T15:56:09Z",
              "updated_at": "2026-11-14T15:56:09Z"}
    monkeypatch.setattr(r, "read_bounded_comment_pages",
                        lambda *args, **kwargs: [receipt, second])
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r._completed_result_for_owner(event, "token")


def test_negative_latest_request_duplicate_across_pages_is_not_authoritative(monkeypatch):
    """The latest-request guard must use verified IDs, not merely seen text."""
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    owner_id = event["comment"]["id"]
    filler = [
        {"id": owner_id + offset, "user": {"id": 101, "login": "outsider"},
         "body": "untrusted", "created_at": "2026-11-14T16:00:00Z",
         "updated_at": "2026-11-14T16:00:00Z"}
        for offset in range(1, r.COMMENT_PAGE_SIZE)
    ]
    first_page = [event["comment"], *filler]
    reads = []
    def fake(method, path, token):
        reads.append((method, path))
        assert method == "GET"
        if path == "/issues/3824/comments?per_page=100&page=1":
            return []
        if path == "/issues/3418/comments?per_page=100&page=1":
            return first_page
        if path == "/issues/3418/comments?per_page=100&page=2":
            return [filler[-1]]
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="request-provenance-unverified"):
        r._request_is_still_latest(event, "token", pr(number=3824, body="Part of #3418"))
    assert len(reads) == 3
    assert all(method != "POST" for method, _ in reads)


def test_negative_parentless_pr_cannot_validate_issue_thread_request(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("No read permitted for unverified linkage"))
    with pytest.raises(r.RevalidationBlocked, match="pr-linkage-unverified"):
        r._request_is_still_latest(event, "token", pr(number=3824, body="Unrelated change"))


# #4344 additional mutation-targeted acceptance: high-risk survivors from the
# full 745623d GitHub Actions negative campaign (152 surviving mutant diffs).

def test_negative_ineligible_event_has_exact_nonmutation_disposition(monkeypatch):
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("ineligible event must not query GitHub"))
    invalid = {**EVENT, "comment": {"id": 400, "user": {"id": 9}, "body": "not a CKR6 request"}}
    assert r.evaluate(invalid, "token") == {
        "disposition": "not-applicable", "reason_code": "event-not-eligible", "run_ids": [],
    }


def test_negative_unbound_head_has_exact_nonmutation_disposition(monkeypatch):
    monkeypatch.setattr(r, "api", lambda *_: pytest.fail("unbound request must not query PRs"))
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 but no commit SHA",
    })
    assert r.evaluate(event, "token") == {
        "disposition": "not-applicable", "reason_code": "no-head-bound-request", "run_ids": [],
    }


def test_negative_closed_pr_has_exact_nonmutation_disposition(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        assert (method, path) == ("GET", "/pulls/3824")
        return {**pr(3824, body="Part of #3418"), "state": "closed"}
    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "token") == {
        "disposition": "not-applicable", "reason_code": "pr-closed", "run_ids": [],
    }
    assert calls == [("GET", "/pulls/3824")]


def test_negative_explicit_run_query_preserves_all_filters_and_authentication(monkeypatch):
    import urllib.parse
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    calls = []
    def fake(method, path, token):
        assert token == "trusted-unique-token"
        calls.append((method, path))
        if path == "/pulls/3824":
            assert method == "GET"
            return pr(3824, body="Part of #3418")
        if path.startswith("/actions/workflows/"):
            assert method == "GET"
            base, sep, query = path.partition("?")
            assert base == "/actions/workflows/" + r.WORKFLOW + "/runs"
            assert sep
            assert urllib.parse.parse_qs(query) == {
                "head_sha": [SHA], "event": ["pull_request"], "per_page": ["100"],
            }
            data = runs(number=3824)
            data["total_count"] = 1
            return data
        if (method, path) == ("GET", JOBS_PATH):
            return gate_jobs()
        assert (method, path) == ("POST", "/actions/jobs/880/rerun")
        return None
    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "trusted-unique-token") == {
        "disposition": "rerun-requested",
        "reason_code": "exact-head-run-verified",
        "run_ids": [88],
    }
    assert [m for m, _ in calls] == ["GET", "GET", "GET", "POST"]


def test_negative_run_with_mismatched_pr_association_does_not_shadow_exact_run():
    from copy import deepcopy
    listing = runs()
    wrong = deepcopy(listing["workflow_runs"][0])
    wrong.update({
        "id": 99,
        "created_at": "2026-11-14T18:00:00Z",
        "pull_requests": [{"number": 7777}],
    })
    listing["workflow_runs"] = [wrong, listing["workflow_runs"][0]]
    listing["total_count"] = 2
    assert r.select_run(pr(), listing) == 88


@pytest.mark.parametrize("field,wrong", [
    ("head_sha", "b" * 40),
    ("head_branch", "unrelated-branch"),
    ("event", "push"),
])
def test_negative_newer_unrelated_run_cannot_win_identity_match(field, wrong):
    from copy import deepcopy
    listing = runs()
    unrelated = deepcopy(listing["workflow_runs"][0])
    unrelated.update({"id": 99, "created_at": "2026-11-14T18:00:00Z", field: wrong})
    listing["workflow_runs"] = [unrelated, listing["workflow_runs"][0]]
    listing["total_count"] = 2
    assert r.select_run(pr(), listing) == 88


def test_negative_minimum_valid_positive_run_id_one_is_not_rejected():
    listing = runs()
    listing["workflow_runs"][0]["id"] = 1
    assert r.select_run(pr(), listing) == 1


def test_negative_postback_attempt_mismatch_blocks_directly(monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    payload = {
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "status": "insufficient", "attempt_id": "different-attempt",
        "selected_lesson_ids": [], "mutation_admissible": False,
    }
    receipt = {
        "id": 400, "user": {"id": r.BOT_ID},
        "body": serialize_ckr6_result_comment(payload, request_comment_id=event["comment"]["id"]),
        "created_at": "2026-11-14T15:56:08Z", "updated_at": "2026-11-14T15:56:08Z",
    }
    monkeypatch.setattr(r, "read_bounded_comment_pages", lambda *args, **kwargs: [receipt])
    with pytest.raises(r.RevalidationBlocked, match="result-provenance-unverified"):
        r._completed_result_for_owner(event, "token")


@pytest.mark.parametrize("wrong_field, wrong_value", [
    ("request_comment_id", 99999),
    ("issue_number", 8888),
    ("repository", "another-owner/another-repo"),
])
def test_negative_unrelated_receipt_before_valid_result_is_skipped(monkeypatch, wrong_field, wrong_value):
    from copy import deepcopy
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    matched = {
        "request_comment_id": event["comment"]["id"], "issue_number": 3418,
        "repository": REPO, "operation": "failed-repair",
        "attempt_id": "one", "status": "insufficient",
    }
    mismatched = {**matched, wrong_field: wrong_value}
    def record(identifier, label):
        return {
            "id": identifier, "user": {"id": r.BOT_ID}, "body": label,
            "created_at": "2026-11-14T15:56:08Z", "updated_at": "2026-11-14T15:56:08Z",
        }
    monkeypatch.setattr(r, "parse_ckr6_result_comment",
                        lambda body: mismatched if body == "unrelated" else matched)
    monkeypatch.setattr(r, "read_bounded_comment_pages",
                        lambda *a, **k: [record(200, "unrelated"), record(201, "matched")])
    got = r._completed_result_for_owner(event, "token")
    assert got["request_comment_id"] == event["comment"]["id"]
    assert got["receipt_created_at"] == "2026-11-14T15:56:08Z"


@pytest.mark.parametrize("bad_kind", ["wrong_actor", "edited", "invalid_json", "earlier"])
def test_negative_bad_receipt_before_valid_result_cannot_abort_or_qualify_it(monkeypatch, bad_kind):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    matched = {
        "request_comment_id": event["comment"]["id"], "issue_number": 3418,
        "repository": REPO, "operation": "failed-repair",
        "attempt_id": "one", "status": "insufficient",
    }
    bad = {
        "id": 200, "user": {"id": r.BOT_ID}, "body": "bad",
        "created_at": "2026-11-14T15:56:08Z",
        "updated_at": "2026-11-14T15:56:08Z",
    }
    if bad_kind == "wrong_actor":
        bad["user"] = {"id": 999}
    elif bad_kind == "edited":
        bad["updated_at"] = "2026-11-14T16:01:08Z"
    elif bad_kind == "earlier":
        bad["created_at"] = bad["updated_at"] = "2026-11-14T15:50:00Z"
    good = {**bad, "id": 201, "user": {"id": r.BOT_ID},
            "body": "good", "created_at": "2026-11-14T15:56:09Z",
            "updated_at": "2026-11-14T15:56:09Z"}
    def parse(label):
        if label == "bad" and bad_kind == "invalid_json":
            raise ValueError("unrelated malformed result")
        return matched
    monkeypatch.setattr(r, "parse_ckr6_result_comment", parse)
    monkeypatch.setattr(r, "read_bounded_comment_pages", lambda *a, **k: [bad, good])
    assert r._completed_result_for_owner(event, "token")["status"] == "insufficient"


def test_negative_result_created_at_same_second_as_request_is_allowed(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    result = {
        "request_comment_id": event["comment"]["id"], "issue_number": 3418,
        "repository": REPO, "operation": "failed-repair", "attempt_id": "one",
    }
    receipt = {
        "id": 201, "user": {"id": r.BOT_ID}, "body": "valid",
        "created_at": event["comment"]["created_at"],
        "updated_at": event["comment"]["created_at"],
    }
    monkeypatch.setattr(r, "parse_ckr6_result_comment", lambda _: result)
    monkeypatch.setattr(r, "read_bounded_comment_pages", lambda *a, **k: [receipt])
    assert r._completed_result_for_owner(event, "token")["request_comment_id"] == event["comment"]["id"]


def test_negative_postback_result_reader_forwards_credentials_and_since(monkeypatch):
    import urllib.parse
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    result = {
        "request_comment_id": event["comment"]["id"], "issue_number": 3418,
        "repository": REPO, "operation": "failed-repair", "attempt_id": "one",
    }
    receipt = {
        "id": 201, "user": {"id": r.BOT_ID}, "body": "valid",
        "created_at": "2026-11-14T15:56:08Z", "updated_at": "2026-11-14T15:56:08Z",
    }
    reads = []
    def fake(method, path, token):
        reads.append(path)
        assert method == "GET"
        assert token == "unique-token"
        base, _, query = path.partition("?")
        assert base == "/issues/3418/comments"
        assert urllib.parse.parse_qs(query) == {
            "per_page": ["100"], "since": [event["comment"]["created_at"]], "page": ["1"],
        }
        return [receipt]
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r, "parse_ckr6_result_comment", lambda _: result)
    got = r._completed_result_for_owner(event, "unique-token")
    assert got["receipt_created_at"] == receipt["created_at"]
    assert len(reads) == 1


def test_negative_latest_request_reader_verifies_thread_kinds_and_token(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    seen = []
    original = r._trusted_boundary_requests
    def spy(records, **kwargs):
        seen.append((kwargs["thread_number"], kwargs["target_kind"]))
        assert kwargs["target_kind"] == ("pr" if kwargs["thread_number"] == 3824 else "issue")
        return original(records, **kwargs)
    def fake(method, path, token):
        assert method == "GET"
        assert token == "unique-token"
        if path == "/issues/3824/comments?per_page=100&page=1":
            return []
        if path == "/issues/3418/comments?per_page=100&page=1":
            return [event["comment"]]
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r, "_trusted_boundary_requests", spy)
    assert r._request_is_still_latest(event, "unique-token", pr(number=3824, body="Part of #3418"))
    assert seen == [(3824, "pr"), (3418, "issue")]


def test_negative_current_pr_reader_passes_actual_authentication_token(monkeypatch):
    original = pr(number=3824, body="Part of #3418")
    reads = []
    def fake(method, path, token):
        reads.append((method, path, token))
        assert (method, path, token) == ("GET", "/pulls/3824", "unique-token")
        return original
    monkeypatch.setattr(r, "api", fake)
    assert r._verify_current_target(original, "unique-token", number=3824, sha=SHA, issue=3418) is original
    assert len(reads) == 1


def test_negative_parent_binding_conflict_with_requested_issue_fails_closed(monkeypatch):
    original = pr(number=3824, body="Part of #3418")
    monkeypatch.setattr(r, "api", lambda *_: original)
    with pytest.raises(r.RevalidationBlocked, match="pr-linkage-unverified"):
        r._verify_current_target(original, "token", number=3824, sha=SHA, issue=9999)


def test_negative_pr_thread_target_keeps_linked_parent_unmodified(monkeypatch):
    original = pr(number=3824, body="Part of #3418")
    monkeypatch.setattr(r, "api", lambda *_: original)
    assert r._verify_current_target(original, "token", number=3824, sha=SHA, issue=3824) is original


def test_negative_missing_fresh_pr_head_exact_reason(monkeypatch):
    original = pr(number=3824, body="Part of #3418")
    monkeypatch.setattr(r, "api", lambda *_: {**original, "head": None})
    with pytest.raises(r.RevalidationBlocked, match="pr-head-unavailable"):
        r._verify_current_target(original, "token", number=3824, sha=SHA, issue=3418)


@pytest.mark.parametrize("status", ["queued", "waiting", "pending", "requested", "in_progress"])
def test_negative_each_valid_transient_gate_status_is_polled_then_rerun(monkeypatch, status):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure",
        "run_attempt": 1, "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    state = {"polls": 0}
    sleeps = []
    def fake(method, path, token):
        if (method, path) == ("GET", "/actions/runs/88"):
            state["polls"] += 1
            if state["polls"] == 1:
                calls.append((method, path))
                return {"id": 88, "status": status, "run_attempt": 1}
        return original(method, path, token)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda seconds: sleeps.append(seconds))
    assert r.evaluate(event, "unused", postback_complete=True)["disposition"] == "rerun-requested"
    assert state["polls"] == 2
    assert sleeps == [r.GATE_POLL_INTERVAL_SECONDS]


def test_negative_changed_gate_attempt_during_poll_is_rejected(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure",
        "run_attempt": 2, "run_started_at": "2026-11-14T15:50:00Z",
    })
    original = r.api
    polls = {"count": 0}
    def fake(method, path, token):
        if (method, path) == ("GET", "/actions/runs/88"):
            polls["count"] += 1
            if polls["count"] == 1:
                return {"id": 88, "status": "in_progress", "run_attempt": 1}
        return original(method, path, token)
    monkeypatch.setattr(r, "api", fake)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.evaluate(event, "unused", postback_complete=True)
    assert polls["count"] == 2
    assert not any(method == "POST" for method, _ in calls)


# CKR6 #4344: remaining high-risk survivor distinction tests from 37816f2.

def test_negative_malformed_run_row_retains_safe_reason_code():
    listing = runs()
    listing["workflow_runs"] = [None]
    with pytest.raises(r.RevalidationBlocked, match="^gate-run-invalid$"):
        r.select_run(pr(), listing)


def test_negative_receipt_reader_rejects_edited_owner_before_github_read(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    event["comment"]["updated_at"] = "2026-11-14T16:00:00Z"
    monkeypatch.setattr(r, "api", lambda *a: pytest.fail("edited owner must be rejected before read"))
    with pytest.raises(r.RevalidationBlocked, match="^request-provenance-unverified$"):
        r._completed_result_for_owner(event, "token")


def test_negative_receipt_reader_missing_owner_identity_has_safe_reason(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    event["comment"].pop("user")
    monkeypatch.setattr(r, "api", lambda *a: pytest.fail("unidentified request must not read"))
    with pytest.raises(r.RevalidationBlocked, match="^request-provenance-unverified$"):
        r._completed_result_for_owner(event, "token")


def test_negative_wrong_receipt_operation_has_exact_provenance_code(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    comment = {
        "id": 700, "user": {"id": r.BOT_ID},
        "created_at": "2026-11-14T15:56:08Z", "updated_at": "2026-11-14T15:56:08Z",
        "body": "result",
    }
    monkeypatch.setattr(r, "read_bounded_comment_pages", lambda *a, **k: [comment])
    monkeypatch.setattr(r, "parse_ckr6_result_comment", lambda *_: {
        "operation": "issue-start", "repository": REPO,
        "issue_number": 3418, "request_comment_id": event["comment"]["id"],
    })
    with pytest.raises(r.RevalidationBlocked, match="^result-provenance-unverified$"):
        r._completed_result_for_owner(event, "token")


def test_negative_pr_cannot_be_its_own_parent_for_latest_request(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3824,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    }, issue_number=3824)
    monkeypatch.setattr(r, "api", lambda *a: pytest.fail("self-parent should fail before read"))
    with pytest.raises(r.RevalidationBlocked, match="^pr-linkage-unverified$"):
        r._request_is_still_latest(event, "token", pr(number=3824, body="Part of #3824"))


def test_negative_outside_request_thread_fails_before_pagination(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 9999,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    }, issue_number=9999)
    monkeypatch.setattr(r, "api", lambda *a: pytest.fail("unrelated issue should not be read"))
    with pytest.raises(r.RevalidationBlocked, match="^pr-linkage-unverified$"):
        r._request_is_still_latest(event, "token", pr(number=3824, body="Part of #3418"))


def test_negative_ambiguous_parent_link_returns_exact_reason(monkeypatch):
    event = _event_for({
        "operation": "failed-repair", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
        "attempt_id": "one", "failed_hypothesis": "h",
        "result_summary": "r", "repair_context": "ci-diagnosis",
    })
    monkeypatch.setattr(r, "api", lambda *a: pytest.fail("ambiguous parent must be rejected"))
    with pytest.raises(r.RevalidationBlocked, match="^pr-linkage-unverified$"):
        r._request_is_still_latest(event, "token", pr(number=3824, body="Part of #3418\nPart of #3419"))


def test_negative_pr_parent_identity_is_not_its_own_number(monkeypatch):
    original = pr(number=3824, body="Part of #3824")
    monkeypatch.setattr(r, "api", lambda *a: original)
    with pytest.raises(r.RevalidationBlocked, match="^pr-linkage-unverified$"):
        r._verify_current_target(original, "token", number=3824, sha=SHA, issue=3824)


@pytest.mark.parametrize("bad_pr", [None, [], "invalid", {"number": 3824}, {"number": 9999}])
def test_negative_invalid_pr_read_is_a_safe_revalidation_block(monkeypatch, bad_pr):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    monkeypatch.setattr(r, "api", lambda *a: bad_pr)
    with pytest.raises(r.RevalidationBlocked, match="^pr-state-unavailable$"):
        r.evaluate(event, "token")


@pytest.mark.parametrize("invalid_head", [None, [], {"repo": None, "sha": SHA}, {"repo": [], "sha": SHA}])
def test_negative_invalid_pr_head_is_safe_revalidation_block(monkeypatch, invalid_head):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    monkeypatch.setattr(r, "api", lambda *a: {**pr(3824, body="Part of #3418"), "head": invalid_head})
    with pytest.raises(r.RevalidationBlocked, match="^pr-head-unavailable$"):
        r.evaluate(event, "token")


@pytest.mark.parametrize("bad_run", [
    {"id": 0, "run_attempt": 1, "status": "completed", "conclusion": "failure"},
    {"id": 88, "run_attempt": 0, "status": "completed", "conclusion": "failure"},
    {"id": 88, "run_attempt": None, "status": "completed", "conclusion": "failure"},
    {"id": "88", "run_attempt": 1, "status": "completed", "conclusion": "failure"},
    None,
])
def test_negative_malformed_poll_run_rejected_without_post(monkeypatch, bad_run):
    event, calls = _postback_fixture(monkeypatch, bad_run)
    with pytest.raises(r.RevalidationBlocked, match="^gate-run-invalid$"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_negative_nonmapping_receipt_fails_closed_not_with_attribute_error(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    monkeypatch.setattr(r, "_completed_result_for_owner", lambda *_: "not-a-receipt")
    with pytest.raises(r.RevalidationBlocked, match="^gate-run-invalid$"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_negative_postback_all_sensitive_reads_preserve_authentication(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    source_api = r.api
    source_completed = r._completed_result_for_owner
    source_target = r._target
    source_verify = r._verify_current_target
    source_latest = r._request_is_still_latest
    observations = []
    def checked_api(method, path, token):
        assert token == "distinct-authorization-token"
        observations.append(("api", method, path))
        return source_api(method, path, token)
    def checked_completed(e, token):
        assert token == "distinct-authorization-token"
        observations.append(("receipt",))
        return source_completed(e, token)
    def checked_target(e, token):
        assert token == "distinct-authorization-token"
        observations.append(("target",))
        return source_target(e, token)
    def checked_verify(pr_, token, **kwargs):
        assert token == "distinct-authorization-token"
        observations.append(("verify",))
        return source_verify(pr_, token, **kwargs)
    def checked_latest(e, token, pr_):
        assert token == "distinct-authorization-token"
        observations.append(("latest",))
        return source_latest(e, token, pr_)
    monkeypatch.setattr(r, "api", checked_api)
    monkeypatch.setattr(r, "_completed_result_for_owner", checked_completed)
    monkeypatch.setattr(r, "_target", checked_target)
    monkeypatch.setattr(r, "_verify_current_target", checked_verify)
    monkeypatch.setattr(r, "_request_is_still_latest", checked_latest)
    assert r.evaluate(event, "distinct-authorization-token", postback_complete=True) == {
        "disposition": "rerun-requested", "reason_code": "exact-head-run-verified", "run_ids": [88],
    }
    assert {"target", "receipt", "verify", "latest"} <= {x[0] for x in observations}


def test_negative_postback_timeout_reports_exact_safe_reason(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 88, "status": "in_progress", "run_attempt": 1,
    })
    monkeypatch.setattr(r, "MAX_GATE_POLL_READS", 2)
    monkeypatch.setattr(r.time, "sleep", lambda _: None)
    with pytest.raises(r.RevalidationBlocked, match="^gate-run-in-progress$"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


def test_negative_pr_thread_event_does_not_require_issue_body_link(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3824,
        "task_reference": "PR #3824 exact head " + SHA,
    }, issue_number=3824, pr_thread=True)
    calls = []
    def fake(method, path, token):
        calls.append((method, path))
        if path == "/pulls/3824":
            return pr(3824, body="Unrelated PR, no issue linkage")
        if path.startswith("/actions/workflows/"):
            return runs(number=3824)
        if (method, path) == ("GET", JOBS_PATH):
            return gate_jobs()
        if (method, path) == ("POST", "/actions/jobs/880/rerun"):
            return None
        raise AssertionError(path)
    monkeypatch.setattr(r, "api", fake)
    assert r.evaluate(event, "token") == {
        "disposition": "rerun-requested", "reason_code": "exact-head-run-verified", "run_ids": [88],
    }
    assert [x for x in calls if x[0] == "POST"] == [("POST", "/actions/jobs/880/rerun")]


# #4344 final material-survivor discriminators: head/linkage reason codes
# and the fetched run's exact identifier (not merely its integer type).

def test_negative_pr_head_mismatch_reports_exact_safe_reason(monkeypatch):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    def fake(method, path, token):
        assert (method, path) == ("GET", "/pulls/3824")
        return pr(3824, sha="b" * 40, body="Part of #3418")
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="^target-head-mismatch$"):
        r.evaluate(event, "token")


@pytest.mark.parametrize("body", [
    "No issue link present",
    "Part of #9999",
    "Part of #3418\nPart of #9999",
])
def test_negative_unlinked_or_ambiguous_issue_reports_exact_safe_reason(monkeypatch, body):
    event = _event_for({
        "operation": "issue-start", "repository": REPO, "issue_number": 3418,
        "task_reference": "PR #3824 exact head " + SHA,
    })
    def fake(method, path, token):
        assert (method, path) == ("GET", "/pulls/3824")
        return pr(3824, body=body)
    monkeypatch.setattr(r, "api", fake)
    with pytest.raises(r.RevalidationBlocked, match="^pr-linkage-unverified$"):
        r.evaluate(event, "token")


def test_negative_poll_run_id_mismatch_must_not_rerun_even_with_int_id(monkeypatch):
    event, calls = _postback_fixture(monkeypatch, {
        "id": 89, "status": "completed", "conclusion": "failure", "run_attempt": 1,
        "run_started_at": "2026-11-14T15:50:00Z",
    })
    with pytest.raises(r.RevalidationBlocked, match="^gate-run-invalid$"):
        r.evaluate(event, "unused", postback_complete=True)
    assert not any(method == "POST" for method, _ in calls)


# --- #3690: re-evaluate only the boundary verdict, keep same-run QA evidence ---


def _gate_only_fake(calls, listing):
    def fake(method, path, token):
        calls.append((method, path))
        if path == "/pulls/3966":
            return pr()
        if path.startswith("/actions/workflows/"):
            return runs()
        if (method, path) == ("GET", JOBS_PATH):
            return listing
        if (method, path) == ("POST", "/actions/jobs/880/rerun"):
            return None
        raise AssertionError((method, path))
    return fake


@pytest.mark.parametrize("conclusion", ["failure", "success"])
def test_3690_reruns_only_the_gate_job_never_the_whole_run(monkeypatch, conclusion):
    # A green gate is re-evaluated too, so a newer blocked request still revokes.
    calls = []
    monkeypatch.setattr(r, "api", _gate_only_fake(calls, gate_jobs(conclusion=conclusion)))
    assert r.evaluate(EVENT, "token")["run_ids"] == [88]
    posts = [c for c in calls if c[0] == "POST"]
    assert posts == [("POST", "/actions/jobs/880/rerun")]
    assert not any("/actions/runs/88/rerun" in path for _, path in calls)


def test_3690_failed_same_run_qa_is_not_rerun_or_hidden_by_this_lane(monkeypatch):
    # Only the comment-reading verdict is re-evaluated; a red suite stays red.
    listing = gate_jobs()
    listing["jobs"][1]["conclusion"] = "failure"
    calls = []
    monkeypatch.setattr(r, "api", _gate_only_fake(calls, listing))
    r.evaluate(EVENT, "token")
    assert [c for c in calls if c[0] == "POST"] == [("POST", "/actions/jobs/880/rerun")]


def test_3690_gate_job_name_matches_the_workflow():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows" / r.WORKFLOW).read_text(encoding="utf-8")
    assert f"name: {r.GATE_JOB_NAME}\n" in workflow
    assert workflow.count(f"name: {r.GATE_JOB_NAME}\n") == 1


def _job(**changes):
    job = {"id": 880, "run_id": 88, "name": r.GATE_JOB_NAME,
           "status": "completed", "conclusion": "failure"}
    job.update(changes)
    return job


def test_3690_select_gate_job_positive():
    assert r.select_gate_job(88, gate_jobs()) == 880


@pytest.mark.parametrize(
    "listing, code",
    [
        (None, "gate-run-invalid"),
        ({"jobs": "x", "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [], "total_count": 0}, "gate-run-invalid"),  # no gate job
        ({"jobs": [_job(), _job(id=889)], "total_count": 2}, "gate-run-invalid"),  # two
        ({"jobs": [_job(run_id=87)], "total_count": 1}, "gate-run-invalid"),  # other run
        ({"jobs": [_job(status="in_progress", conclusion=None)], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(status="in_progress")], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(status="queued", conclusion="success")], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(conclusion="cancelled")], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(conclusion="skipped")], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(id=True)], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(id=0)], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job(id="880")], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": ["x"], "total_count": 1}, "gate-run-invalid"),
        ({"jobs": [_job()], "total_count": 2}, "gate-run-population-incomplete"),
        ({"jobs": [_job()]}, "gate-run-population-incomplete"),
        ({"jobs": [_job(id=1000 + i, name=f"j{i}") for i in range(100)], "total_count": 100},
         "gate-run-population-incomplete"),
    ],
)
def test_3690_select_gate_job_fails_closed(listing, code):
    with pytest.raises(r.RevalidationBlocked, match=code):
        r.select_gate_job(88, listing)


def test_3690_unreadable_job_listing_posts_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(r, "api", _gate_only_fake(calls, {"jobs": [], "total_count": 0}))
    with pytest.raises(r.RevalidationBlocked, match="gate-run-invalid"):
        r.evaluate(EVENT, "token")
    assert [c for c in calls if c[0] == "POST"] == []
