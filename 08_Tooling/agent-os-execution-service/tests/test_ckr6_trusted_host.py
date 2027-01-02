"""Trusted Coder host: CKR6 task start is registered before any edit or worker."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_mutation_gate
from agent_os_execution_service.ckr6_mutation_gate import evaluate_mutation_boundary
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
from agent_os_execution_service.ckr6_production.host import (
    TaskNotStarted, TrustedCoderHost, TrustedTaskMetadata, WorkerRefused, link_pr_description,
)

from ckr6_github_api_sim import GitHubApiSim, SimHttpClient
from ckr_v2_fixtures import notion_adapter, write_config
from ckr_v2_fixtures import FakeClock, PagedNotion, iso, lesson

TASK_REF = "Fix flaky pytest fixture teardown in the scheduler tests"


def meta(task_id="task-1", issues=(4026,), **kw):
    return TrustedTaskMetadata(task_id=task_id, repository="Blummer92/agent-os", linked_issue_numbers=issues,
                               task_reference=kw.pop("task_reference", TASK_REF),
                               hints=kw.pop("hints", {"ecosystem_hints": ("python",), "capability_keywords": ("testing",),
                                                      "known_knowledge_refs": ("LL-1",)}), **kw)


def build(tmp_path, *, ceiling="observe", mode="observe", sim=None, clock=None, enabled=True):
    clock = clock or FakeClock()
    pager = PagedNotion([lesson()])
    sim = sim or GitHubApiSim(clock, notion=pager)
    env = write_config(tmp_path, enabled=enabled, ceiling=ceiling, mode=mode,
                       provider_base=None if ceiling != "enforce" else "https://127.0.0.1:9/")
    epoch = clock()
    service = build_production_ckr6_service(
        env, github_http=SimHttpClient(sim), notion_adapter=notion_adapter(pager), clock=clock, sleep=clock.sleep,
        monotonic=lambda: (clock() - epoch).total_seconds(), wait=clock.sleep)
    if service.transport is not None:
        sim.install_actions_reads(service.transport)
    return service, sim, clock


def test_edit_and_worker_are_refused_before_task_start(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host(write_file=lambda p, d: None)
    with pytest.raises(TaskNotStarted):
        host.edit("task-1", str(tmp_path / "f"), b"x")
    with pytest.raises(TaskNotStarted):
        host.spawn_worker("task-1", ["/bin/true"])
    assert sim.posts == 0 and host.events == []


def test_normal_task_init_runs_ckr6_once_before_first_edit(tmp_path):
    service, sim, _ = build(tmp_path)
    written = []
    host = service.host(write_file=lambda p, d: written.append(p))

    def work(h, session):
        assert session.observation.reason == "result-consumed"
        h.edit("task-1", "a.py", b"x")
        h.edit("task-1", "b.py", b"y")
        return session

    session = host.run(meta(), work)
    assert host.events == [("task-start-completed", "task-1"), ("edit", "task-1"), ("edit", "task-1")]
    assert sim.posts == 1 and service.transport.calls["post"] == 1
    assert service.transport.calls["get_comment"] == 1          # exactly one independent readback
    assert 1 <= session.polls <= 12
    assert session.observation.result["selected_lesson_ids"] == ["LL-1"]
    assert session.journal_state == "recorded"
    assert written == ["a.py", "b.py"]


@pytest.mark.parametrize("issue", [0, -1, True, "4026"])
def test_invalid_linked_issue_refused_before_task_start(tmp_path, issue):
    service, sim, _ = build(tmp_path, enabled=False)
    host = service.host()
    with pytest.raises(ValueError, match="^task-linked-issues-invalid$"):
        host.start_task(meta(issues=(4026, issue)))
    with pytest.raises(TaskNotStarted):
        host.spawn_worker("task-1", [])
    assert not host.events and not sim.requests


def test_start_task_twice_is_one_observation_and_one_post(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    first = host.start_task(meta())
    second = host.start_task(meta())
    assert first is second and sim.posts == 1


@pytest.mark.parametrize("change", [
    {"linked_issue_numbers": (4197,)}, {"task_reference": "A different task"}, {"hints": {}},
])
def test_reused_task_id_refuses_changed_binding(tmp_path, change):
    service, sim, _ = build(tmp_path)
    host = service.host()
    metadata = meta()
    session = host.start_task(metadata)
    with pytest.raises(TaskNotStarted, match="task-id-binding-mismatch"):
        host.start_task(replace(metadata, **change))
    assert host.start_task(metadata) is session and sim.posts == 1


def test_start_task_keeps_a_snapshot_of_caller_hints(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    hints = {"ecosystem_hints": ("python",)}
    metadata = meta(hints=hints)
    session = host.start_task(metadata)
    hints["ecosystem_hints"] = ("typescript",)
    assert session.metadata.hints["ecosystem_hints"] == ("python",)
    with pytest.raises(TaskNotStarted, match="task-id-binding-mismatch"):
        host.start_task(metadata)
    assert sim.posts == 1


def test_inflight_task_id_refuses_changed_binding(tmp_path, monkeypatch):
    service, sim, _ = build(tmp_path)
    host = service.host()
    entered, release = threading.Event(), threading.Event()
    start = host._run_task_start

    def paused(metadata):
        entered.set()
        assert release.wait(5)
        return start(metadata)

    monkeypatch.setattr(host, "_run_task_start", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(host.start_task, meta())
        try:
            assert entered.wait(5)
            conflict = pool.submit(host.start_task, meta(issues=(4197,)))
            with pytest.raises(TaskNotStarted, match="task-id-binding-mismatch"):
                conflict.result(timeout=2)
        finally:
            release.set()
        assert owner.result(timeout=5).metadata.linked_issue_numbers == (4026,)
    assert sim.posts == 1


def test_concurrent_start_for_one_task_posts_once(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    barrier, sessions = threading.Barrier(6), []

    def go():
        barrier.wait()
        sessions.append(host.start_task(meta()))

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sim.posts == 1 and len({id(s) for s in sessions}) == 1


def test_host_restart_resumes_the_journaled_request_without_reposting(tmp_path):
    service, sim, clock = build(tmp_path)
    service.host().start_task(meta())
    assert sim.posts == 1
    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)   # new process, same durable journal
    session = restarted.host().start_task(meta(task_id="task-1"))
    assert sim.posts == 1 and session.observation.reason == "result-consumed"
    assert restarted.transport.calls["post"] == 0


def test_two_tasks_with_identical_request_body_share_one_post(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    host.start_task(meta(task_id="task-a"))
    host.start_task(meta(task_id="task-b"))
    assert sim.posts == 1


def test_crash_between_post_and_record_recovers_by_adoption_not_repost(tmp_path):
    service, sim, clock = build(tmp_path)
    original = service.transport.post_comment

    def post_then_crash(issue, body):
        original(issue, body)
        raise RuntimeError("host died after the POST, before the journal record")
    service.transport.post_comment = post_then_crash
    crashed = service.host().start_task(meta())
    assert crashed.observation.reason == "request-post-unconfirmed" and sim.posts == 1
    clock.advance(60)  # restart takes time; the producer answers meanwhile
    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    session = restarted.host().start_task(meta())
    assert sim.posts == 1 and restarted.transport.calls["post"] == 0
    assert session.observation.reason == "result-consumed" and session.journal_state == "recorded"


def test_uncertain_claim_without_a_visible_request_stays_stopped(tmp_path):
    service, sim, clock = build(tmp_path)

    def failed_post(issue, body):
        raise RuntimeError("connection reset before any response")
    service.transport.post_comment = failed_post
    assert service.host().start_task(meta()).observation.reason == "request-post-unconfirmed"
    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    session = restarted.host().start_task(meta())
    assert session.observation.reason == "request-state-unconfirmed"
    assert sim.posts == 0 and restarted.transport.calls["post"] == 0


def test_linked_issue_comes_only_from_trusted_metadata(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    prose_issue = meta(task_id="t-prose", issues=())
    object.__setattr__(prose_issue, "task_reference", "Fix #4026 please (issue named only in prose)")
    assert host.start_task(prose_issue).observation.reason == "issue-link-missing"
    assert host.start_task(meta(task_id="t-two", issues=(4026, 4027))).observation.reason == "issue-link-ambiguous"
    assert sim.posts == 0
    with pytest.raises(ValueError, match="task-linked-issues-invalid"):
        host.start_task(meta(task_id="t-list", issues=[4026]))
    with pytest.raises(ValueError, match="task-repository-not-allowed"):
        host.start_task(TrustedTaskMetadata("t", "evil/agent-os", (4026,), TASK_REF))
    with pytest.raises(ValueError, match="task-hints-invalid"):
        host.start_task(meta(task_id="t-h", hints={"private_lesson_text": ("x",)}))


def test_off_mode_records_disabled_without_io_and_still_allows_work(tmp_path):
    service, sim, _ = build(tmp_path, mode="off")
    host = service.host(write_file=lambda p, d: None)
    session = host.start_task(meta())
    assert session.observation.reason == "disabled" and sim.requests == []
    host.edit("task-1", "x", b"")
    with pytest.raises(WorkerRefused, match="ckr6-not-enforcing"):
        host.spawn_worker("task-1", ["/bin/true"])


def test_default_disabled_config_builds_with_no_io_objects(tmp_path):
    service, sim, _ = build(tmp_path, enabled=False)
    assert service.transport is None and service.gateway is None
    assert service.host().start_task(meta()).observation.reason == "disabled"
    assert sim.requests == []


def test_task_start_observation_is_audited_without_text(tmp_path):
    service, sim, _ = build(tmp_path)
    service.host().start_task(meta())
    assert service.observer.wait_for_output(2)
    audit = (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text()
    assert '"kind":"ckr6-task-start"' in audit and '"reason":"result-consumed"' in audit
    for forbidden in (TASK_REF, "ghs_test_token", "Restore the patched", "task-1"):
        assert forbidden not in audit
    assert service.metrics.get("ckr6_task_start_total", "result-consumed") == 1


def test_untrusted_journal_directory_is_a_stop_observation_not_a_post(tmp_path):
    import os
    service, sim, _ = build(tmp_path)
    os.chmod(service.config.journal_dir, 0o755)
    session = service.host().start_task(meta())
    assert session.observation.reason == "request-state-unavailable" and sim.posts == 0


def test_factory_refuses_to_start_with_an_untrusted_journal_directory(tmp_path):
    import os
    from agent_os_execution_service.ckr6_production.journal import JournalUnavailable
    journal = tmp_path / "ckr6" / "journal"
    journal.mkdir(parents=True)
    os.chmod(journal, 0o777)
    with pytest.raises(JournalUnavailable, match="journal-dir-untrusted"):
        build(tmp_path)


def test_worker_is_refused_when_switched_out_of_enforce_even_with_a_gateway(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="observe")
    assert service.gateway is not None
    host = service.host(spawn_worker=lambda *a, **k: pytest.fail("spawned"))
    host.start_task(meta())
    with pytest.raises(WorkerRefused, match="ckr6-not-enforcing"):
        host.spawn_worker("task-1", ["/bin/true"])


def test_worker_is_refused_for_an_ambiguous_issue_link_in_enforce(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(spawn_worker=lambda *a, **k: pytest.fail("spawned"))
    host.start_task(meta(task_id="t2", issues=(4026, 4027)))
    with pytest.raises(WorkerRefused, match="issue-link-not-unique"):
        host.spawn_worker("t2", ["/bin/true"])

PR = 4194
HEAD_A = "a" * 40
HEAD_B = "b" * 40


def publish_pr_head(sim, clock, sha, *, observed=True, body="Part of #4026"):
    side = {"repo": {"full_name": "Blummer92/agent-os"}}
    sim.pulls[PR] = {
        "id": 1, "number": PR, "state": "open", "body": body,
        "base": {**side, "ref": "main", "sha": "c" * 40},
        "head": {**side, "ref": "topic", "sha": sha},
    }
    if observed:
        sim.workflow_runs.append({
            "id": len(sim.workflow_runs) + 1, "event": "pull_request",
            "path": ".github/workflows/agent-os-ckr6-hosted-refresh.yml", "head_sha": sha,
            "head_branch": "topic", "repository": side["repo"], "created_at": iso(clock()),
            "pull_requests": [{"number": PR}],
        })


def test_pr_description_uses_only_the_verified_assignment():
    original = "## Why\n\nRelated #4027\n"
    linked = link_pr_description(meta(), original)
    assert linked == "Part of #4026\n\n" + original
    assert link_pr_description(meta(), linked) == linked
    for text in ("Part of #4027", "Part of #4026\nFixes #4027"):
        with pytest.raises(ValueError):
            link_pr_description(meta(), text)
    for invalid in ((), (4026, 4027), (True,)):
        with pytest.raises(ValueError):
            link_pr_description(meta(issues=invalid), original)


def test_pr_refresh_keeps_task_start_and_each_verified_head_separate(tmp_path):
    service, sim, clock = build(tmp_path)
    host = service.host()
    startup = host.start_task(meta()).observation
    assert startup.reason == "result-consumed" and sim.posts == 1

    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    first = host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert first.reason == "result-consumed" and sim.posts == 2
    assert first.request_comment_id != startup.request_comment_id

    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    duplicate = restarted.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert duplicate.request_comment_id == first.request_comment_id and sim.posts == 2

    def evaluate_current(sha):
        observed = next(row["created_at"] for row in sim.workflow_runs if row["head_sha"] == sha)
        return evaluate_mutation_boundary(
            repository="Blummer92/agent-os", issue_number=4026, pr_number=PR,
            issue_comments=[sim.public(c) for c in sim.comments],
            head_sha=sha, head_proposed_at=observed,
        )

    assert evaluate_current(HEAD_A).admitted
    changed_hints = meta(hints={})
    changed = restarted.host().refresh_pr_request(changed_hints, pr_number=PR, event_head_sha=HEAD_A)
    assert changed.reason == "request-state-unconfirmed" and sim.posts == 2

    publish_pr_head(sim, clock, HEAD_B)
    clock.advance(1)
    assert evaluate_current(HEAD_B).reason_code == "ckr6-request-head-unbound"
    stale = host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert stale.reason == "pr-head-not-current" and sim.posts == 2
    second = host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_B)
    assert second.reason == "result-consumed" and sim.posts == 3
    assert second.request_comment_id != first.request_comment_id
    assert evaluate_current(HEAD_B).admitted
    for result, sha in ((first, HEAD_A), (second, HEAD_B)):
        record = next(comment for comment in sim.comments if comment["id"] == result.request_comment_id)
        payload = json.loads(record["body"].split("ckr6 ", 1)[1])
        assert payload["issue_number"] == 4026
        assert payload["task_reference"] == f"PR #{PR}, exact head {sha}. {TASK_REF}"
        assert result.result["request_comment_id"] == result.request_comment_id


@pytest.mark.parametrize("body,reason", [
    ("Related #4026", "ckr6-issue-link-missing"),
    ("Part of #4027", "pr-issue-mismatch"),
    ("Part of #4026\nPart of #4027", "ckr6-issue-link-ambiguous"),
])
def test_pr_refresh_refuses_unverified_links(tmp_path, body, reason):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A, body=body)
    clock.advance(1)
    assert service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == reason
    assert sim.posts == 0


def test_pr_refresh_waits_for_earlier_exact_gate_observation(tmp_path):
    service, sim, clock = build(tmp_path)
    host = service.host()
    publish_pr_head(sim, clock, HEAD_A, observed=False)
    assert host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "pr-head-not-observed"
    publish_pr_head(sim, clock, HEAD_A)
    assert host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "pr-head-not-observed"
    clock.advance(1)
    assert host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "result-consumed"
    assert sim.posts == 1


@pytest.mark.parametrize(("field", "replacement"), [("ref", "release"), ("sha", "d" * 40)])
def test_pr_refresh_refuses_base_changes_even_when_the_head_is_unchanged(
    tmp_path, monkeypatch, field, replacement,
):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    read_issue = service.transport.read_issue

    def change_base_after_first_snapshot(issue):
        sim.pulls[PR]["base"][field] = replacement
        return read_issue(issue)

    monkeypatch.setattr(service.transport, "read_issue", change_base_after_first_snapshot)
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "pr-binding-changed" and result.request_comment_id is None
    assert sim.posts == 0


def test_pr_refresh_rereads_head_before_writing(tmp_path, monkeypatch):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    read_issue = service.transport.read_issue

    def advance_after_first_snapshot(issue):
        publish_pr_head(sim, clock, HEAD_B)
        return read_issue(issue)

    monkeypatch.setattr(service.transport, "read_issue", advance_after_first_snapshot)
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "pr-binding-changed" and result.request_comment_id is None
    assert sim.posts == 0


def test_pr_refresh_off_does_not_read_or_write(tmp_path):
    service, sim, _ = build(tmp_path, enabled=False)
    assert service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "disabled"
    assert sim.requests == []


def test_pr_refresh_recovers_uncertain_write_without_reposting(tmp_path, monkeypatch):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    post = service.transport.post_pr_request

    def lose_ack(issue, body, **kw):
        post(issue, body, **kw)
        raise RuntimeError("transport lost the acknowledgement")

    monkeypatch.setattr(service.transport, "post_pr_request", lose_ack)
    first = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert first.reason == "request-post-unconfirmed" and sim.posts == 1
    clock.advance(60)
    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    recovered = restarted.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert recovered.reason == "result-consumed"
    assert recovered.request_comment_id == sim.comments[0]["id"]
    assert restarted.transport.calls["post"] == 0 and sim.posts == 1


def test_pr_refresh_rejects_unavailable_action_observation(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    sim.fail_next["read_actions"] = 503
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "pr-read-unavailable" and sim.posts == 0


def test_pr_refresh_refuses_workflow_decoder_depth_error(tmp_path, monkeypatch):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)

    def depth_error(_text):
        raise RecursionError

    monkeypatch.setattr(ckr6_mutation_gate, "json",
                        SimpleNamespace(loads=depth_error, JSONDecodeError=json.JSONDecodeError))
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "pr-read-unavailable" and result.request_comment_id is None and sim.posts == 0


def test_pr_refresh_checks_head_after_the_result(tmp_path, monkeypatch):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    post = service.transport.post_pr_request

    def post_then_advance(issue, body, **kw):
        comment_id = post(issue, body, **kw)
        publish_pr_head(sim, clock, HEAD_B)
        return comment_id

    monkeypatch.setattr(service.transport, "post_pr_request", post_then_advance)
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "pr-binding-changed" and result.request_comment_id is None
    assert sim.posts == 1


def test_pr_refresh_refuses_unapproved_posting_identity(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    owner = sim.authenticated_actor["id"]
    sim.authenticated_actor["id"] += 1
    host = service.host()
    result = host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert result.reason == "request-post-not-attempted"
    assert not any(method == "POST" for method, _ in sim.requests)
    sim.authenticated_actor["id"] = owner
    assert host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "result-consumed"
    assert sim.posts == 1


def test_task_start_retries_only_a_known_prewrite_failure(tmp_path):
    service, sim, _ = build(tmp_path)
    owner = sim.authenticated_actor["id"]
    sim.authenticated_actor["id"] += 1
    host = service.host()
    first = host.start_task(meta())
    assert first.observation.reason == "request-post-not-attempted"
    assert first.journal_state == "absent" and sim.posts == 0
    with pytest.raises(TaskNotStarted, match="task-id-binding-mismatch"):
        host.start_task(replace(meta(), task_reference="Unrelated task"))
    sim.authenticated_actor["id"] = owner
    second = host.start_task(meta())
    assert second.observation.reason == "result-consumed" and sim.posts == 1
    assert host.start_task(meta()) is second and sim.posts == 1


def test_bare_task_start_and_pr_refresh_export_metrics(tmp_path):
    service, sim, clock = build(tmp_path)
    host = service.host()
    assert host.start_task(meta()).observation.reason == "result-consumed"
    assert service.observer.wait_for_output(2)
    exported = tmp_path / "ckr6" / "metrics.json"
    assert json.loads(exported.read_text())["counters"]["ckr6_task_start_total{result-consumed}"] == 1
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    assert host.refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A).reason == "result-consumed"
    assert service.observer.wait_for_output(2)
    assert json.loads(exported.read_text())["counters"]["ckr6_task_start_total{result-consumed}"] == 2


def test_worker_rpc_exit_queues_metrics_after_socket_close():
    order = []
    observer = SimpleNamespace(defer_output=lambda job: order.append(job))
    service = SimpleNamespace(observer=observer, flush_metrics=lambda: None,
                              config=SimpleNamespace(enabled=True, metrics_path="metrics.json"))
    host = TrustedCoderHost(service)
    sock = SimpleNamespace(close=lambda: order.append("closed"))

    def fail(_sock):
        raise OSError("worker stopped")

    with pytest.raises(OSError, match="worker stopped"):
        host._serve(SimpleNamespace(serve=fail), sock)
    assert order == ["closed", service.flush_metrics]


def test_normal_host_run_flushes_metrics_without_touching_gateway_result(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()
    outcome = host.run(meta(), lambda _, session: session.observation.reason)
    assert outcome == "result-consumed"
    assert service.observer.wait_for_output(2)
    exported = json.loads((tmp_path / "ckr6" / "metrics.json").read_text())
    assert exported["counters"]["ckr6_task_start_total{result-consumed}"] == 1
    assert sim.posts == 1


def test_host_metrics_failure_cannot_override_work_result(tmp_path, monkeypatch):
    service, _, _ = build(tmp_path)
    host = service.host()
    monkeypatch.setattr(service, "flush_metrics", lambda: (_ for _ in ()).throw(OSError("full")))
    assert host.run(meta(), lambda _h, _s: "work-finished") == "work-finished"
    assert service.observer.wait_for_output(2)
    assert service.observer.observer_errors >= 1


def staged_records(service):
    """Everything a publisher could find, read the way the publisher reads it."""
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    journal = FileTaskRequestJournal(service.config.journal_dir, task_id="publisher-view")
    keys, more = journal.staged_learning_page(None)
    assert more is False
    return {key: journal.read_staged_learning(key) for key in keys}


def publishable(service):
    """The staged records the publisher's own admission check accepts."""
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
    from scripts.agent_os_notion_lessons_write.learning_connection import staged_create_entry

    accepted = []
    for key, record in staged_records(service).items():
        try:
            staged_create_entry(record)
        except WriteBlocked:
            continue
        accepted.append(key)
    return accepted


def _learning_outcome():
    from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome

    repo = "Blummer92/agent-os"
    head = "a" * 40
    ref = f"https://github.com/{repo}/pull/4255/commits/{head}"
    candidate = {
        "source_reference": ref, "signal": "substantive-review-finding",
        "failure_signature": "dispatch-checkpoint-availability",
        "ecosystem": "agent-os", "capability_kind": "dispatch-evidence",
        "lesson_summary": "Keep independent readback checks",
        "what_happened": "The later readback refused after the first reported success.",
        "severity": "medium", "owner_agent": "Coder",
        "evidence_refs": [ref], "reusable_rule_proven": True,
        "what_to_do_next_time": "Deduplicate mapping but retain the two checks.",
        "guardrail": "Exercise positive initial readback followed by a failed later check.",
        "root_cause_or_diagnosis": "The lease may change between observations.",
    }
    return VerifiedEngineeringOutcome("task-1", repo, 4026, 4255, head, "finding-1", candidate)


def test_real_host_hands_off_qualified_outcome_not_worker_payload(tmp_path):
    from agent_os_execution_service.ckr6_production.learning import EngineeringLearningIntake

    service, sim, _ = build(tmp_path)
    outcome = _learning_outcome()
    staged = {}

    def stage(key, payload):
        if key in staged:
            assert staged[key] == payload
            return False
        staged[key] = payload
        return True

    worker_output = {"lesson": "worker text must not be ingested"}
    intake = EngineeringLearningIntake(lambda _: outcome, stage)
    host = TrustedCoderHost(service, learning_intake=intake)
    assert host.run(meta(), lambda *_: worker_output) is worker_output
    assert staged == {}, "finishing coding is not a learning event"
    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    proposal = next(iter(staged.values()))
    assert proposal["outcome"]["status"] == "reusable-new"
    assert proposal["publication_authorized"] is proposal["activation_authorized"] is False
    assert "worker text" not in repr(proposal)
    # Recreate the host but keep the same persistence port. This tests stable
    # replay identity, not a deployed durable store.
    restarted = TrustedCoderHost(service, learning_intake=intake)
    assert restarted.after_verified_qa(meta()) == "learning-event-already-staged"
    assert len(staged) == 1 and sim.posts == 1


@pytest.mark.parametrize(("fault", "expected"), [
    ("untrusted-binding", "learning-evidence-binding-invalid"),
    ("head-missing", "learning-head-evidence-missing"),
    ("supersession", "learning-evidence-changed"),
    ("noise", "learning-outcome-recorded"),
])
def test_learning_handler_refuses_misbinding_currentness_and_noise(tmp_path, fault, expected):
    from agent_os_execution_service.ckr6_production.learning import EngineeringLearningIntake

    service, _, _ = build(tmp_path)
    o = _learning_outcome()
    if fault == "untrusted-binding":
        o = replace(o, issue_number=4027)
    if fault == "head-missing":
        o = replace(o, candidate={**o.candidate, "evidence_refs": []})
    if fault == "noise":
        o = replace(o, candidate={**o.candidate, "signal": "ordinary-pass"})
    newer = replace(o, head_sha="b" * 40) if fault == "supersession" else o
    reads = iter((o, newer))
    staged = []
    host = TrustedCoderHost(service, learning_intake=EngineeringLearningIntake(
        lambda _: next(reads), lambda k, p: (staged.append((k, p)) or True)))
    assert host.after_verified_qa(meta()) == expected
    if fault == "noise":
        assert len(staged) == 1 and staged[0][1]["outcome"]["lesson_proposal"] is None
    else:
        assert staged == []


def test_disabled_host_does_not_call_learning_source(tmp_path):
    from agent_os_execution_service.ckr6_production.learning import EngineeringLearningIntake

    reader = lambda _: pytest.fail("learning source must not be read")
    intake = EngineeringLearningIntake(reader, lambda *_: pytest.fail("unexpected stage"))
    disabled, _, _ = build(tmp_path, enabled=False)
    assert TrustedCoderHost(disabled, learning_intake=intake).run(meta(), lambda *_: "safe") == "safe"


@pytest.mark.parametrize("with_reader", [False, True])
def test_production_host_refuses_direct_learning_intake(tmp_path, with_reader):
    service, sim, _ = build(tmp_path)
    kwargs = {"read_verified_learning_outcome": lambda _: None} if with_reader else {}
    with pytest.raises(ValueError, match="learning-host-composition-invalid"):
        service.host(learning_intake=object(), **kwargs)
    assert sim.posts == 0


@pytest.mark.parametrize("source_fails", [False, True], ids=["missing", "unavailable"])
def test_failed_host_work_without_verified_evidence_stages_nothing(tmp_path, source_fails):
    service, _, _ = build(tmp_path)
    error = OSError("unverified diagnosis")
    calls = []

    def read_outcome(task_id):
        calls.append(task_id)
        if source_fails:
            raise TimeoutError("protected reader unavailable")
        return None

    def work(*_):
        raise error

    host = service.host(read_verified_learning_outcome=read_outcome)

    with pytest.raises(OSError) as raised:
        host.run(meta(), work)
    assert raised.value is error
    assert calls == [], "failed work does not go looking for QA evidence"
    status = (
        "learning-handoff-unavailable:evidence-reader-failed"
        if source_fails
        else "learning-evidence-unavailable"
    )
    assert host.after_verified_qa(meta()) == status
    assert calls == ["task-1"]
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


@pytest.mark.parametrize("work_fails", [False, True], ids=["completed", "failed"])
def test_installed_host_factory_durably_stages_and_reopens_learning(tmp_path, work_fails):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    service, sim, clock = build(tmp_path)
    finding = _learning_outcome()
    first = service.host(read_verified_learning_outcome=lambda _: finding)
    error = OSError("untrusted work output")

    def work(*_):
        if work_fails:
            raise error
        return "untrusted work output"

    if work_fails:
        with pytest.raises(OSError) as raised:
            first.run(meta(), work)
        assert raised.value is error
    else:
        assert first.run(meta(), work) == "untrusted work output"
    assert staged_records(service) == {}
    assert first.after_verified_qa(meta()) == "learning-proposal-staged"

    state = FileTaskRequestJournal(service.config.journal_dir, task_id="reopened")
    files = list((tmp_path / "ckr6" / "journal").glob("learning-*.json"))
    assert len(files) == 1
    key = "ckr6-learning-v1:" + files[0].stem.removeprefix("learning-")
    result = state.read_staged_learning(key)
    assert result["outcome"]["status"] == "reusable-new"
    assert result["head_sha"] == finding.head_sha
    assert result["publication_authorized"] is result["activation_authorized"] is False
    assert "untrusted work output" not in repr(result)

    restarted, _, _ = build(tmp_path, sim=sim, clock=clock)
    second = restarted.host(read_verified_learning_outcome=lambda _: finding)
    assert second.after_verified_qa(meta()) == "learning-event-already-staged"
    assert state.read_staged_learning(key) == result


@pytest.mark.parametrize("disposition", ["learning-publication-blocked", "learning-publication-queued"])
def test_host_dispatches_after_durable_create_stage_and_reconciles_replay(tmp_path, disposition):
    """The durable record is the dispatch: no publisher disposition comes back through the host."""
    service, sim, _ = build(tmp_path)
    finding = _learning_outcome()
    host = service.host(read_verified_learning_outcome=lambda _: finding,
                        read_existing_lessons=lambda: ([], True))
    assert host.run(meta(), lambda *_: "work-result") == "work-result"
    for expected in ("learning-proposal-staged", "learning-event-already-staged"):
        assert host.after_verified_qa(meta()) == expected != disposition
    ((key, record),) = staged_records(service).items()
    assert publishable(service) == [key]
    assert record["assignment_id"] == finding.assignment_id
    assert record["head_sha"] == finding.head_sha
    assert record["publication_authorized"] is record["activation_authorized"] is False


def test_protected_qa_reader_and_ckr5_reader_must_agree_on_exact_event(tmp_path):
    """Same task and head with a different QA event cannot silently stage."""
    service, sim, _ = build(tmp_path)
    original = _learning_outcome()
    different_event = replace(original, event_id="finding-2")
    different_content = replace(original, candidate={
        **original.candidate, "guardrail": "Different proposed safety invariant.",
    })
    for observed in (different_event, different_content):
        host = service.host(read_verified_learning_outcome=lambda _, row=observed: row)
        assert host.after_verified_qa(meta(), expected_outcome=original) == "learning-evidence-diverged"
    assert sim.posts == 0
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))
    stable = service.host(read_verified_learning_outcome=lambda _: original)
    assert stable.after_verified_qa(meta(), expected_outcome=original) == "learning-proposal-staged"
    assert stable.after_verified_qa(meta(), expected_outcome=original) == "learning-event-already-staged"


def test_qa_completion_stages_once_without_starting_coding(tmp_path):
    """QA completion is a journal-only wake: no task-start POST or worker."""
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    service, sim, _ = build(tmp_path)
    finding = _learning_outcome()
    host = service.host(read_verified_learning_outcome=lambda _: finding)

    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert host.events == [
        ("learning-proposal-staged", "task-1"),
        ("learning-event-already-staged", "task-1"),
    ]
    assert sim.posts == 0
    assert host._sessions == {}
    files = list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert len(files) == 1
    key = "ckr6-learning-v1:" + files[0].stem.removeprefix("learning-")
    journal = FileTaskRequestJournal(service.config.journal_dir, task_id="qa-reader")
    staged = journal.read_staged_learning(key)
    assert staged["head_sha"] == finding.head_sha
    assert staged["publication_authorized"] is False
    assert staged["activation_authorized"] is False


def test_qa_completion_shares_host_journal_event_key(tmp_path):
    """Coding stages nothing; every QA completion shares one record."""
    service, sim, _ = build(tmp_path)
    finding = _learning_outcome()
    host = service.host(read_verified_learning_outcome=lambda _: finding)

    assert host.run(meta(), lambda *_: "coded") == "coded"
    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert host.events[-1] == ("learning-event-already-staged", "task-1")
    assert sim.posts == 1
    assert len(list(Path(service.config.journal_dir).glob("learning-*.json"))) == 1


@pytest.mark.parametrize("disabled_config", [False, True], ids=["runtime-off", "disabled"])
def test_qa_completion_kill_switch_does_not_read_or_stage(tmp_path, disabled_config):
    from agent_os_execution_service.ckr6_production.learning import EngineeringLearningIntake

    service, sim, _ = build(tmp_path, enabled=not disabled_config, mode="observe")
    reader = lambda _: pytest.fail("disabled host must not read QA evidence")
    if disabled_config:
        # Disabled production composition refuses a learning reader, so use
        # the existing test-only host injection to exercise the OFF branch.
        intake = EngineeringLearningIntake(reader, lambda *_: pytest.fail("unexpected stage"))
        host = TrustedCoderHost(service, learning_intake=intake)
    else:
        host = service.host(read_verified_learning_outcome=reader)
        # Verify the operational kill switch is re-read after host creation,
        # rather than only testing an initially OFF service.
        Path(service.config.mode_file).write_text("off")

    assert host.after_verified_qa(meta()) == "learning-host-disabled"
    assert sim.posts == 0
    assert host.events == []


def test_qa_completion_does_not_accept_worker_output_as_verified_evidence(tmp_path):
    service, sim, _ = build(tmp_path)
    worker_output = {"status": "success", "independent_qa_verified": False}
    host = service.host(read_verified_learning_outcome=lambda _: worker_output)

    assert host.after_verified_qa(meta()) == "learning-evidence-binding-invalid"
    assert host.events == [("learning-evidence-binding-invalid", "task-1")]
    assert sim.posts == 0
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


def test_qa_completion_rejects_unbound_intake_and_bad_metadata(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host()

    assert host.after_verified_qa(meta()) == "learning-intake-unavailable"
    with pytest.raises(TypeError, match="learning-task-metadata-invalid"):
        host.after_verified_qa({"task_id": "task-1"})
    with pytest.raises(ValueError, match="task-id-invalid"):
        host.after_verified_qa(meta(task_id="invalid task"))
    assert sim.posts == 0
    assert host.events == []
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


def test_qa_completion_concurrent_replay_stages_one_journal_record(tmp_path):
    """Concurrent verified QA callbacks share the journal's durable event key."""
    service, sim, _ = build(tmp_path)
    finding = _learning_outcome()
    host = service.host(read_verified_learning_outcome=lambda _: finding)
    barrier = threading.Barrier(6)

    def complete(_index):
        barrier.wait(timeout=10)
        return host.after_verified_qa(meta())

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(complete, range(6)))

    assert results.count("learning-proposal-staged") == 1
    assert results.count("learning-event-already-staged") == 5
    assert len(list(Path(service.config.journal_dir).glob("learning-*.json"))) == 1
    assert sim.posts == 0
    assert host._sessions == {}


# #4269: a completed CKR6 no-match is a learning *opportunity*, not a lesson.
def _complete_no_match_observation():
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    request_id = 337
    return TaskStartObservation("result-consumed", request_id, {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4026,
        "request_comment_id": request_id,
        "status": "insufficient",
        "reason_codes": ["no-relevant-candidate"],
        "selected_lesson_ids": [],
        "selected_lessons": [],
        "substantial_hypothesis_admissible": False,
        "handoff_projection": {
            "known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"],
        },
    })


def test_no_match_qa_candidate_is_staged_for_existing_writer(tmp_path):
    service, sim, _ = build(tmp_path)
    finding = replace(_learning_outcome(), issue_start_observation=_complete_no_match_observation())
    host = service.host(read_verified_learning_outcome=lambda _: finding,
                        read_existing_lessons=lambda: ([], True))
    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert sim.posts == 0  # QA callback must not mint a task-start request
    assert host._sessions == {}
    ((key, record),) = staged_records(service).items()
    assert publishable(service) == [key]
    assert record["knowledge_gap"] == {
        "selection_basis": "no-relevant-signal", "request_comment_id": 337,
    }
    assert record["outcome"]["status"] == "reusable-new"
    assert record["outcome"]["lesson_proposal"]["operation"] == "create"
    assert record["publication_authorized"] is record["activation_authorized"] is False


def test_no_match_without_independent_qa_cannot_create_lesson(tmp_path):
    service, sim, _ = build(tmp_path)
    host = service.host(read_verified_learning_outcome=lambda _: None)
    assert host.after_verified_qa(meta()) == "learning-evidence-unavailable"
    assert sim.posts == 0
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


def test_no_match_with_nonreusable_qa_stages_no_lesson_proposal(tmp_path):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    service, sim, _ = build(tmp_path)
    outcome = _learning_outcome()
    candidate = {**outcome.candidate, "signal": "ordinary-pass"}
    finding = replace(outcome, candidate=candidate, issue_start_observation=_complete_no_match_observation())
    host = service.host(read_verified_learning_outcome=lambda _: finding)
    assert host.after_verified_qa(meta()) == "learning-outcome-recorded"
    files = list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert len(files) == 1
    key = "ckr6-learning-v1:" + files[0].stem.removeprefix("learning-")
    report = FileTaskRequestJournal(service.config.journal_dir, task_id="gap-reader").read_staged_learning(key)
    assert report["knowledge_gap"]["selection_basis"] == "no-relevant-signal"
    assert report["outcome"]["lesson_proposal"] is None
    assert report["publication_authorized"] is False
    assert sim.posts == 0


@pytest.mark.parametrize("fault", [
    "wrong-repository", "wrong-issue", "wrong-request", "unconsumed",
    "no-comment-id", "contradictory-admission", "wrong-type",
])
def test_no_match_binding_refuses_untrusted_or_inconsistent_evidence(tmp_path, fault):
    service, sim, _ = build(tmp_path)
    observation = _complete_no_match_observation()
    if fault == "wrong-type":
        observation = {"reason": "result-consumed", "status": "insufficient"}
    elif fault == "unconsumed":
        observation = replace(observation, reason="result-pending")
    elif fault == "no-comment-id":
        observation = replace(observation, request_comment_id=None)
    else:
        result = dict(observation.result)
        if fault == "wrong-repository":
            result["repository"] = "another/repo"
        elif fault == "wrong-issue":
            result["issue_number"] = 1
        elif fault == "wrong-request":
            result["request_comment_id"] = 338
        else:
            result["substantial_hypothesis_admissible"] = True
        observation = replace(observation, result=result)
    finding = replace(_learning_outcome(), issue_start_observation=observation)
    host = service.host(read_verified_learning_outcome=lambda _: finding)
    assert host.after_verified_qa(meta()) == "learning-preflight-binding-invalid"
    assert sim.posts == 0
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


def test_knowledge_gap_replay_conflict_is_not_silently_overwritten(tmp_path):
    service, sim, _ = build(tmp_path)
    finding = replace(_learning_outcome(), issue_start_observation=_complete_no_match_observation())
    current = [finding]
    host = service.host(read_verified_learning_outcome=lambda _: current[0])

    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    current[0] = replace(finding, issue_start_observation=None)
    # A previously staged authenticated no-match cannot be erased. The new
    # explicit conflict reason is more precise than the old caught exception.
    assert host.after_verified_qa(meta()) == "learning-stage-conflict"
    assert len(list(Path(service.config.journal_dir).glob("learning-*.json"))) == 1
    assert sim.posts == 0


def test_real_host_no_match_flows_into_verified_learning_record(tmp_path):
    """A genuine completed CKR6 read, not QA prose, supplies the gap."""
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    service, sim, _ = build(tmp_path)
    sim.notion.rows.clear()
    finding = _learning_outcome()  # Independent QA; no injected preflight text.
    host = service.host(read_verified_learning_outcome=lambda _: finding)
    session = host.run(meta(), lambda _host, session: session)

    assert session.observation.completed_no_match
    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    assert sim.posts == 1
    files = list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert len(files) == 1
    key = "ckr6-learning-v1:" + files[0].stem.removeprefix("learning-")
    record = FileTaskRequestJournal(service.config.journal_dir, task_id="read").read_staged_learning(key)
    assert record["knowledge_gap"] == {
        "selection_basis": "no-relevant-signal",
        "request_comment_id": session.observation.request_comment_id,
    }
    assert record["outcome"]["status"] == "reusable-new"
    assert record["publication_authorized"] is record["activation_authorized"] is False


def test_real_host_rejects_qa_claim_conflicting_with_no_match_receipt(tmp_path):
    """Even protected QA may not replace the host's observed CKR6 result."""
    service, sim, _ = build(tmp_path)
    sim.notion.rows.clear()
    observed = _complete_no_match_observation()
    other_id = observed.request_comment_id + 1
    forged = replace(observed, request_comment_id=other_id,
                     result={**observed.result, "request_comment_id": other_id})
    finding = replace(_learning_outcome(), issue_start_observation=forged)
    host = service.host(read_verified_learning_outcome=lambda _: finding)

    session = host.run(meta(), lambda _host, session: session)
    assert session.observation.completed_no_match
    assert host.after_verified_qa(meta()) == "learning-preflight-binding-invalid"
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert sim.posts == 1


def test_no_match_automatically_wakes_existing_protected_writer_from_same_task(tmp_path):
    """The journal record of the original task is the whole wake; it cannot grant a Notion write."""
    service, sim, _ = build(tmp_path)
    sim.notion.rows.clear()
    host = service.host(read_verified_learning_outcome=lambda _: _learning_outcome(),
                        read_existing_lessons=lambda: ([], True))
    session = host.run(meta(), lambda _host, session: session)
    assert session.observation.completed_no_match
    assert publishable(service) == [], "coding alone offers the publisher nothing"

    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    ((key, record),) = staged_records(service).items()
    assert publishable(service) == [key]
    assert record["knowledge_gap"]["selection_basis"] == "no-relevant-signal"
    assert record["publication_authorized"] is record["activation_authorized"] is False
    assert host.after_verified_qa(meta()) == "learning-event-already-staged"
    assert publishable(service) == [key]
    assert sim.posts == 1  # original CKR6 task only; never a second workflow


def test_qa_completion_off_during_verified_read_does_not_stage(tmp_path):
    """OFF during the authenticated QA read blocks journal staging."""
    service, sim, _ = build(tmp_path)
    outcome = _learning_outcome()
    calls = []

    def read_verified(task_id):
        calls.append(task_id)
        if len(calls) == 2:
            Path(service.config.mode_file).write_text("off")
        return outcome

    host = service.host(read_verified_learning_outcome=read_verified)
    assert host.after_verified_qa(meta()) == "learning-host-disabled"
    assert len(calls) == 2
    assert host.events == [("learning-host-disabled", "task-1")]
    assert sim.posts == 0
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))


def test_qa_completion_off_after_staging_prevents_publisher_wake(tmp_path):
    """OFF after a durable stage changes nothing already recorded and admits nothing new.

    The host holds no publisher port, so whether that record is published is
    decided only by the publisher's own switch, policy and grant.
    """
    service, sim, _ = build(tmp_path)
    finding = [_learning_outcome()]
    host = service.host(read_verified_learning_outcome=lambda _: finding[0],
                        read_existing_lessons=lambda: ([], True))
    assert host.after_verified_qa(meta()) == "learning-proposal-staged"
    before = staged_records(service)
    Path(service.config.mode_file).write_text("off")
    finding[0] = replace(finding[0], event_id="finding-2")
    assert host.after_verified_qa(meta()) == "learning-host-disabled"
    assert staged_records(service) == before and len(before) == 1
    with pytest.raises(TypeError):
        service.host(read_verified_learning_outcome=lambda _: finding[0],
                     publish_learning_event=lambda *_: "learning-publication-queued")
    assert sim.posts == 0


def test_independent_qa_handoff_refuses_cross_reader_divergence(tmp_path):
    """Two independent QA readers must agree on exact evidence before CKR5 stages."""
    service, sim, _ = build(tmp_path)
    from dataclasses import replace
    admitted = _learning_outcome()
    separately_read = replace(admitted, event_id="different-verified-event")
    host = service.host(read_verified_learning_outcome=lambda _: separately_read)
    result = host.after_verified_qa(meta(), expected_outcome=admitted)
    assert result == "learning-evidence-diverged"
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert sim.posts == 0
    # The independent intake accepts precisely the originally authenticated
    # outcome and the same event stays idempotent across repeated completion.
    assert host.after_verified_qa(meta(), expected_outcome=separately_read) == "learning-proposal-staged"
    assert host.after_verified_qa(meta(), expected_outcome=separately_read) == "learning-event-already-staged"
    assert len(list(Path(service.config.journal_dir).glob("learning-*.json"))) == 1
    assert sim.posts == 0


# ---------------------------------------------------------------------------
# PR #4441: startup GREEN/BLOCKED enforcement and verified no-match learning wake.

_ROUTINE_HINTS = {"ecosystem_hints": ("python",), "capability_keywords": ("testing",)}


def test_enforce_startup_is_green_only_for_an_admitted_result(tmp_path):
    written = []
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: written.append(p))
    session = host.start_task(meta(task_id="green"))
    assert session.observation.result["status"] == "sufficient"
    assert host.preflight_verdict("green") == "green"
    host.edit("green", str(tmp_path / "f"), b"x")
    assert written == [str(tmp_path / "f")] and sim.posts == 1


@pytest.mark.parametrize("fault", ["timeout", "blocked-no-match", "issue-link-missing"])
def test_enforce_startup_is_blocked_and_blocks_every_edit(tmp_path, fault):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: pytest.fail("edit reached the workspace"),
                        spawn_worker=lambda *a, **k: pytest.fail("worker spawned"))
    if fault == "timeout":
        sim.producer_enabled = False
        task = meta(task_id="red")
    elif fault == "blocked-no-match":
        sim.notion.rows.clear()  # a required known lesson cannot be satisfied
        task = meta(task_id="red")
    else:
        task = meta(task_id="red", issues=())
    host.start_task(task)
    assert host.preflight_verdict("red") == "blocked"
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("red", str(tmp_path / "f"), b"x")
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.run(task, lambda *_: pytest.fail("work ran"))
    assert ("edit", "red") not in host.events


def test_observe_and_off_report_their_advisory_verdict(tmp_path):
    (tmp_path / "observe").mkdir()
    (tmp_path / "off").mkdir()
    service, _, _ = build(tmp_path / "observe")
    host = service.host(write_file=lambda p, d: None)
    host.start_task(meta(task_id="obs"))
    assert host.preflight_verdict("obs") == "observe-only"
    off, sim, _ = build(tmp_path / "off", mode="off", ceiling="off")
    host = off.host(write_file=lambda p, d: None)
    host.start_task(meta(task_id="off"))
    assert host.preflight_verdict("off") == "disabled" and sim.posts == 0
    assert host.preflight_verdict("never-started") == "blocked"


def test_admitted_complete_assessment_no_match_wakes_the_existing_protected_writer(tmp_path):
    """The producer's real no-match (not-needed, complete snapshot) reaches CKR5 staging."""
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    sim.notion.rows.clear()
    host = service.host(write_file=lambda p, d: None,
                        read_verified_learning_outcome=lambda _: _learning_outcome(),
                        read_existing_lessons=lambda: ([], True))
    task = meta(hints=_ROUTINE_HINTS)
    session = host.run(task, lambda _host, session: session)
    observation = session.observation
    assert observation.result["status"] == "not-needed"
    assert observation.result["reason_codes"] == ["no-applicable-lesson-after-complete-snapshot"]
    assert observation.assessed_no_match and observation.verified_no_match
    assert not observation.completed_no_match
    assert host.preflight_verdict(task.task_id) == "green"
    assert publishable(service) == []

    assert host.after_verified_qa(task) == "learning-proposal-staged"
    ((key, record),) = staged_records(service).items()
    assert record["knowledge_gap"] == {
        "selection_basis": "no-relevant-signal",
        "request_comment_id": observation.request_comment_id,
    }
    assert publishable(service) == [key]
    assert record["publication_authorized"] is record["activation_authorized"] is False
    assert sim.posts == 1


@pytest.mark.parametrize("fault", ["unadmitted", "partial-read", "legacy-reason", "selected", "wrong-request"])
def test_tampered_complete_assessment_no_match_never_becomes_a_knowledge_gap(tmp_path, fault):
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    base = _assessed_no_match_observation()
    assert base.assessed_no_match
    result = dict(base.result)
    if fault == "unadmitted":
        result["substantial_hypothesis_admissible"] = False
    elif fault == "partial-read":
        result["notion_read_performed"] = False
    elif fault == "legacy-reason":
        result["reason_codes"] = ["knowledge-not-needed"]
    elif fault == "selected":
        result["selected_lesson_ids"] = ["LL-1"]
    else:
        result["request_comment_id"] = base.request_comment_id + 1
    forged = TaskStartObservation(base.reason, base.request_comment_id, result)
    assert not forged.assessed_no_match and not forged.verified_no_match
    service, sim, _ = build(tmp_path)
    finding = replace(_learning_outcome(), issue_start_observation=None)
    host = service.host(read_verified_learning_outcome=lambda _: finding)
    assert host.after_verified_qa(meta(), trusted_no_match=forged) == "learning-preflight-binding-invalid"
    assert not list(Path(service.config.journal_dir).glob("learning-*.json"))
    assert sim.posts == 0


def _assessed_no_match_observation():
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    request_id = 337
    return TaskStartObservation("result-consumed", request_id, {
        "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 4026,
        "request_comment_id": request_id, "status": "not-needed",
        "reason_codes": ["no-applicable-lesson-after-complete-snapshot"],
        "selected_lesson_ids": [], "selected_lessons": [], "canonical_github_refs": [],
        "retrieval_required": True, "notion_read_performed": True,
        "materiality_source": "independent-assessment-required",
        "substantial_hypothesis_admissible": True, "mutation_admissible": False,
        "handoff_projection": {"known_facts": [
            "coding-knowledge-sufficiency:not-needed",
            "coding-knowledge-materiality:independent-assessment-required",
            "coding-knowledge-selection-basis:no-relevant-signal",
        ], "allowed_inspect_first": [], "prior_decisions": [], "stop_conditions": []},
        "execution_authorized": False, "github_writes_authorized": False, "merge_authorized": False,
        "closure_authorized": False, "side_effects_performed": False,
    })


@pytest.mark.parametrize("fault", [
    "reason", "request-id-missing", "request-id-zero", "not-mapping", "wrong-request", "wrong-repository",
    "wrong-issue", "wrong-operation", "blocked-status", "boundary-refused",
])
def test_enforce_gate_rejects_any_observation_that_is_not_the_correlated_admission(tmp_path, fault):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: pytest.fail("edit reached the workspace"))
    task = meta(task_id="tamper", hints=_ROUTINE_HINTS)
    sim.notion.rows.clear()
    good = host.start_task(task)
    obs = good.observation
    reads = len(sim.requests)
    assert host.preflight_verdict("tamper") == "green"
    result = dict(obs.result)
    if fault == "reason":
        obs = replace(obs, reason="result-pending")
    elif fault == "request-id-missing":
        obs = replace(obs, request_comment_id=None)
    elif fault == "request-id-zero":
        obs = replace(obs, request_comment_id=0)
        result["request_comment_id"] = 0
    elif fault == "not-mapping":
        result = None
    elif fault == "wrong-request":
        result["request_comment_id"] = obs.request_comment_id + 1
    elif fault == "wrong-repository":
        result["repository"] = "another/repo"
    elif fault == "wrong-issue":
        result["issue_number"] = 4027
    elif fault == "wrong-operation":
        result.update(operation="failed-repair", mutation_admissible=True,
                      materiality_source="independent-assessment-complete",
                      retry_reentry_outcome="not-material", lesson_disposition="not-material")
    elif fault == "blocked-status":
        result["status"] = "manual-review"
    else:
        result["notion_read_performed"] = False
    if fault != "reason" and fault != "request-id-missing":
        obs = replace(obs, result=result)
    host._sessions["tamper"] = replace(good, observation=obs)
    reads = len(sim.requests)
    assert host.preflight_verdict("tamper") == ("pending" if fault == "reason" else "blocked")
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("tamper", str(tmp_path / "f"), b"x")
    assert len(sim.requests) == reads  # reject invalid local evidence before any remote lookup
    assert sim.posts == 1


def test_request_comment_id_one_is_a_valid_admission(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    sim.next_id = 0
    host = service.host()
    assert host.start_task(meta(task_id="one")).observation.request_comment_id == 1
    assert host.preflight_verdict("one") == "green"


def test_strict_preflight_refuses_observe_mode_with_its_own_code(tmp_path):
    from dataclasses import replace as dc_replace

    service, sim, _ = build(tmp_path)
    service.config = dc_replace(service.config, require_verified_task_preflight=True)
    host = service.host(write_file=lambda p, d: pytest.fail("edit reached the workspace"))
    host.start_task(meta(task_id="strict"))
    assert host.preflight_verdict("strict") == "blocked"
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-enforcing$"):
        host.edit("strict", str(tmp_path / "f"), b"x")


def test_pending_during_start_never_releases_a_write(tmp_path, monkeypatch):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    writes = []
    host = service.host(write_file=lambda *args: writes.append(args))
    entered, release = threading.Event(), threading.Event()
    read = service.transport.read_comment

    def pause_request(comment_id):
        entered.set()
        assert release.wait(5)
        return read(comment_id)

    monkeypatch.setattr(service.transport, "read_comment", pause_request)
    with ThreadPoolExecutor(1) as pool:
        start = pool.submit(host.start_task, meta())
        try:
            assert entered.wait(5)
            assert host.preflight_verdict("task-1") == "pending"
            with pytest.raises(TaskNotStarted):
                host.edit("task-1", "x", b"")
            assert writes == []
        finally:
            release.set()
        start.result(timeout=5)
        assert host.preflight_verdict("task-1") == "green"
        entered.clear()
        release.clear()
        # Producer provenance is cached after the green verdict; pause on a
        # freshness read, which must still run before the edit.
        first = pool.submit(host.edit, "task-1", "x", b"")
        try:
            assert entered.wait(5)
            sim.comments[0]["updated_at"] = sim.comments[1]["created_at"]
        finally:
            release.set()
        with pytest.raises(TaskNotStarted):
            first.result(timeout=5)
    assert not writes and sim.posts == 1


def test_resume_pending_does_not_repost(tmp_path):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    sim.fail_next["get_comment"] = 503
    assert service.host().start_task(meta()).observation.reason == "request-readback-unavailable"
    host = service.host()
    assert host.start_task(meta()).observation.reason == "result-pending"
    assert host.preflight_verdict("task-1") == "pending"
    with pytest.raises(TaskNotStarted):
        host.edit("task-1", str(tmp_path / "pending"), b"")
    clock.advance(60)
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green" and sim.posts == 1


@pytest.mark.parametrize("fault", [
    "owner", "edited", "bot", "duplicate", "stale", "closed",
    "head", "fork", "link", "changed-task", "mode", "newer-request", "missing-journal", "lesson-revision",
    "unobserved-head", "wrong-issue", "pr-as-issue", "wrong-login", "wrong-id", "edited-request", "bad-selection",
])
def test_current_pr_admission_is_rechecked_before_any_effect(tmp_path, fault):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    effects = []
    host = service.host(write_file=lambda *a: effects.append("write"),
                        spawn_worker=lambda *a, **kw: pytest.fail("worker reached"))
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    task = replace(meta(), pr_number=PR, head_sha=HEAD_A, task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    obs = host.start_task(task).observation
    assert host.preflight_verdict(task.task_id) == "green"
    request, result = sim.comments
    if fault == "owner":
        request["user"]["id"] += 1
    elif fault == "edited":
        result["updated_at"] = iso(clock())
    elif fault == "bot":
        result["user"]["id"] += 1
    elif fault == "duplicate":
        sim.add_comment(4026, result["body"], login=result["user"]["login"], uid=result["user"]["id"])
    elif fault == "stale":
        clock.advance(86401)
    elif fault == "closed":
        sim.issues[4026]["state"] = "closed"
    elif fault == "head":
        publish_pr_head(sim, clock, HEAD_B)
    elif fault == "fork":
        sim.pulls[PR]["head"]["repo"] = {"full_name": "fork/agent-os"}
    elif fault == "link":
        sim.pulls[PR]["body"] = "Part of #4027"
    elif fault == "changed-task":
        request["body"] = request["body"].replace(TASK_REF, "other task")
    elif fault == "mode":
        Path(service.config.mode_file).write_text("off")
    elif fault == "newer-request":
        sim.add_comment(4026, request["body"])
    elif fault == "unobserved-head":
        sim.workflow_runs.clear()
    elif fault in ("wrong-issue", "pr-as-issue"):
        record = service.transport.read_issue(4026)
        record.update({"number": 4027} if fault == "wrong-issue" else {"pull_request": {}})
        service.transport.read_issue = lambda _: record
    elif fault in ("wrong-login", "wrong-id", "edited-request"):
        # The single-comment read disagrees with the otherwise authentic thread.
        record = service.transport.read_comment(request["id"])
        if fault == "edited-request":
            record["updated_at"] = iso(clock())
        else:
            record["user"].update({"login": "other"} if fault == "wrong-login" else {"id": 42})
        service.transport.read_comment = lambda _: record
    elif fault == "bad-selection":
        obs.result["selected_lessons"].clear()
    elif fault == "missing-journal":
        for path in Path(service.config.journal_dir).glob("*.json"):
            path.unlink()
    else:
        obs.result["selected_lessons"][0]["source_revision"] = "2026-12-01T00:00:00Z"
    reads = len(sim.requests)
    assert host.preflight_verdict(task.task_id) == "blocked"
    if fault == "bad-selection":
        assert len(sim.requests) == reads
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-(admitted|enforcing)$"):
        host.edit(task.task_id, "x", b"")
    with pytest.raises(TaskNotStarted):
        host.run(task, lambda *_: effects.append("work"))
    with pytest.raises((TaskNotStarted, WorkerRefused)):
        host.spawn_worker(task.task_id, ["worker"], prompt_binding="bound")
    assert not effects and sim.posts == 1 and service.gateway.stats.backend_calls == 0


def test_admission_cannot_transfer_or_launch_twice_after_restart(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(spawn_worker=lambda *a, **kw: object())
    host.start_task(meta())
    host.start_task(meta(task_id="other"))
    assert host.preflight_verdict("other") == "blocked"
    host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    restarted = service.host(spawn_worker=lambda *a, **kw: pytest.fail("replayed worker"))
    restarted.start_task(meta())
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        restarted.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert sim.posts == 1


@pytest.mark.parametrize("complete", [True, False])
def test_attestation_lag_uses_existing_poll_budget(tmp_path, complete):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    original = service.transport.list_workflow_runs
    calls = []

    def runs(*args):
        calls.append(1)
        if complete and len(calls) > 1:
            return original(*args)
        return {"total_count": 0, "workflow_runs": []}

    service.transport.list_workflow_runs = runs
    host = service.host(write_file=lambda *a: pytest.fail("unexpected write"))
    session = host.start_task(meta())
    assert 1 < len(calls) <= service.config.max_polls and sim.posts == 1
    assert host.preflight_verdict("task-1") == ("green" if complete else "blocked")
    if not complete:
        assert session.observation.reason == "result-timeout"
        with pytest.raises(TaskNotStarted):
            host.edit("task-1", "x", b"")


def test_restart_cannot_renew_a_timed_out_request(tmp_path):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    sim.producer_delay_s = 500
    assert service.host().start_task(meta()).observation.reason == "result-timeout"
    clock.advance(500)
    host = service.host()
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "blocked" and sim.posts == 1


@pytest.mark.parametrize("pr,sha", [(None, None), (PR, None), (PR, HEAD_B), (PR + 1, HEAD_A)])
def test_pr_context_must_be_explicit_and_exact_before_post(tmp_path, pr, sha):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    task = replace(meta(), task_reference=f"PR #{PR} {HEAD_A}", pr_number=pr, head_sha=sha)
    host = service.host()
    host.start_task(task)
    assert host.preflight_verdict(task.task_id) == "blocked" and sim.posts == 0


@pytest.mark.parametrize("change", [
    {"admitted": False}, {"operation": "failed-repair"}, {"request_comment_id": 99}, {"status": "not-needed"},
    "request", "head", "mode", "newer-request",
])
def test_first_edit_rejects_each_change_during_the_last_gate(tmp_path, monkeypatch, change):
    from agent_os_execution_service.ckr6_production import host as runtime

    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda *_: pytest.fail("write escaped"))
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    task = replace(meta(), pr_number=PR, head_sha=HEAD_A, task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    host.start_task(task)
    assert host.preflight_verdict(task.task_id) == "green"

    checked = []

    def changed_gate(**kwargs):
        fresh = ckr6_mutation_gate.run_gate(**kwargs)
        checked.append((kwargs.get("pr_number"), fresh.admitted))
        if change == "request":
            sim.comments[0]["body"] += " "
        elif change == "head":
            publish_pr_head(sim, clock, HEAD_B)
        elif change == "mode":
            Path(service.config.mode_file).write_text("observe")
        elif change == "newer-request":
            # Posted after the gate snapshot: only the final recheck sees it.
            sim.add_comment(4026, sim.comments[0]["body"])
        else:
            return replace(fresh, **change)
        return fresh

    monkeypatch.setattr(runtime, "run_gate", changed_gate)
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit(task.task_id, "x", b"")
    assert checked == [(PR, True)]
    assert ("edit", task.task_id) not in host.events


def _provenance_counter(service):
    counts = {"runs": 0, "jobs": 0, "artifacts": 0}
    transport = service.transport
    originals = {name: getattr(transport, name) for name in
                 ("list_workflow_runs", "list_run_jobs", "download_run_artifact")}

    def wrap(name, key):
        def counted(*args, **kwargs):
            counts[key] += 1
            return originals[name](*args, **kwargs)
        return counted

    transport.list_workflow_runs = wrap("list_workflow_runs", "runs")
    transport.list_run_jobs = wrap("list_run_jobs", "jobs")
    transport.download_run_artifact = wrap("download_run_artifact", "artifacts")
    return counts


def test_producer_provenance_cached_but_freshness_reread_every_edit(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: None)
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"  # seeded at task start
    counts = _provenance_counter(service)
    sim.requests.clear()
    for name in ("a.py", "b.py", "c.py"):
        host.edit("task-1", name, b"x")
    # Immutable provenance is not re-downloaded...
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}
    # ...but every freshness population is re-read on every edit:
    # producer thread + gate thread + final recheck thread, request
    # pre/post reads, and the issue record.
    paths = [path for _method, path in sim.requests]
    assert paths.count("/repos/Blummer92/agent-os/issues/4026/comments") == 9
    assert paths.count("/repos/Blummer92/agent-os/issues/4026") == 3
    assert sum("/issues/comments/" in path for path in paths) == 6
    # A restarted host has an empty cache: its task start re-proves
    # provenance from GitHub, then its first verdict is warm.
    restarted = service.host(write_file=lambda p, d: None)
    counts.update(runs=0, jobs=0, artifacts=0)
    restarted.start_task(meta())
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    counts.update(runs=0, jobs=0, artifacts=0)
    assert restarted.preflight_verdict("task-1") == "green"
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}


def test_producer_cache_is_exact_keyed_and_never_revives_revocation(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: pytest.fail("write escaped"))
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    # A different task/request does not reuse the first task's receipt:
    # its own task start pays the full producer proof.
    other = meta(task_id="task-2", task_reference="A different task entirely")
    counts = _provenance_counter(service)
    host.start_task(other)
    # Exact-time prefilter skips the earlier unrelated producer execution.
    # It must never download that execution's jobs or artifacts.
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    counts.update(runs=0, jobs=0, artifacts=0)
    assert host.preflight_verdict("task-2") == "green"
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}
    # Revocation after the cache is warm still blocks the next edit.
    sim.add_comment(4026, sim.comments[0]["body"])
    with pytest.raises(TaskNotStarted):
        host.edit("task-2", "x", b"")
    Path(service.config.mode_file).write_text("off")
    with pytest.raises(TaskNotStarted):
        host.edit("task-2", "x", b"")


def test_proof_unavailable_at_task_start_caches_nothing_then_retries(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: None)
    download = service.transport.download_run_artifact

    def unavailable(*args, **kwargs):
        raise OSError("artifact unavailable")

    service.transport.download_run_artifact = unavailable
    session = host.start_task(meta())
    assert session.observation.reason != "result-consumed"
    assert host.preflight_verdict("task-1") == "blocked"
    assert host._proven_producer == {}  # failed proof seeds nothing
    # A restarted host retries the journaled request, proves provenance
    # at task start, and seeds the receipt for its first edit.
    service.transport.download_run_artifact = download
    restarted = service.host(write_file=lambda p, d: None)
    assert restarted.start_task(meta()).observation.reason == "result-consumed"
    assert len(restarted._proven_producer) == 1
    assert restarted.preflight_verdict("task-1") == "green"
    # Artifact expiry after a completed proof is availability, not a truth
    # change; a duplicate result in the fresh population still revokes.
    sim.artifacts.clear()
    restarted.edit("task-1", "x", b"")
    result = sim.comments[1]
    sim.add_comment(4026, result["body"], login=result["user"]["login"],
                    uid=result["user"]["id"])
    with pytest.raises(TaskNotStarted):
        restarted.edit("task-1", "y", b"")


def test_first_edit_after_start_task_reuses_task_start_producer_proof(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: None)
    counts = _provenance_counter(service)
    host.start_task(meta())
    # Task start pays the full immutable-producer proof exactly once and
    # seeds the exact-keyed receipt instead of discarding it.
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    assert len(host._proven_producer) == 1
    counts.update(runs=0, jobs=0, artifacts=0)
    sim.requests.clear()
    host.edit("task-1", "a.py", b"x")  # first edit is warm, not cold
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}
    # Every mutable/freshness population is still re-read on that edit:
    # producer thread + gate thread + final recheck thread, issue record.
    paths = [path for _method, path in sim.requests]
    assert paths.count("/repos/Blummer92/agent-os/issues/4026/comments") == 3
    assert "/repos/Blummer92/agent-os/issues/4026" in paths


def test_first_pr_edit_after_start_task_reuses_task_start_producer_proof(tmp_path):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: None)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    task = replace(meta(), pr_number=PR, head_sha=HEAD_A,
                   task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    counts = _provenance_counter(service)
    host.start_task(task)
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    assert len(host._proven_producer) == 1
    counts.update(runs=0, jobs=0, artifacts=0)
    sim.requests.clear()
    host.edit(task.task_id, "a.py", b"x")  # first PR edit is warm, not cold
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}
    # PR/head binding is still re-read fresh on that edit.
    paths = [path for _method, path in sim.requests]
    assert any("/pulls/" in path for path in paths)


def test_seeded_producer_receipt_wrong_key_reproves_on_first_edit(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: None)
    counts = _provenance_counter(service)
    host.start_task(meta())
    (key, proven), = host._proven_producer.items()
    # A receipt under any other exact key (here: request created_at) must
    # miss and re-prove provenance from GitHub, never match loosely.
    wrong_key = key[:4] + ("2026-01-01T00:00:00Z",) + key[5:]
    host._proven_producer = {wrong_key: proven}
    counts.update(runs=0, jobs=0, artifacts=0)
    host.edit("task-1", "a.py", b"x")
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    assert host._proven_producer[wrong_key] == proven
    assert host._proven_producer[key] == proven  # correct key re-seeded


def test_seeded_producer_receipt_never_revives_duplicated_result(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: pytest.fail("write escaped"))
    host.start_task(meta())
    assert len(host._proven_producer) == 1
    # Fresh population check still runs: an identical re-posted result
    # after task start revokes admission despite the seeded receipt.
    result = sim.comments[1]
    sim.add_comment(4026, result["body"], login=result["user"]["login"],
                    uid=result["user"]["id"])
    with pytest.raises(TaskNotStarted):
        host.edit("task-1", "x", b"")
    assert host._proven_producer == {}  # evicted on fresh-check failure


def test_seeded_producer_receipt_expires_with_24h_freshness_bound(tmp_path):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda p, d: pytest.fail("write escaped"))
    host.start_task(meta())
    assert len(host._proven_producer) == 1
    # Freshness is never cached: past the 24h bound the seeded receipt
    # does not admit, and the stale receipt is evicted.
    clock.advance(25 * 3600)
    with pytest.raises(TaskNotStarted):
        host.edit("task-1", "x", b"")
    assert host._proven_producer == {}


def test_observe_start_seeds_no_producer_receipt_until_enforce_proof(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="observe")
    host = service.host(write_file=lambda p, d: None)
    counts = _provenance_counter(service)
    host.start_task(meta())
    # No producer proof ran in observe mode, so nothing may be seeded.
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}
    assert host._proven_producer == {}
    Path(service.config.mode_file).write_text("enforce")
    host.start_task(meta())  # mode raise re-proves under enforce, then seeds
    assert counts == {"runs": 1, "jobs": 1, "artifacts": 2}
    assert len(host._proven_producer) == 1
    counts.update(runs=0, jobs=0, artifacts=0)
    host.edit("task-1", "a.py", b"x")
    assert counts == {"runs": 0, "jobs": 0, "artifacts": 0}


def test_mode_flip_after_reserve_releases_slot_for_one_later_launch(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    spawns = []
    host = service.host(spawn_worker=lambda *a, **k: spawns.append(1) or object())
    host.start_task(meta())
    reserve = FileTaskRequestJournal.reserve_startup_worker

    def reserve_then_downgrade(self, comment_id):
        reserved = reserve(self, comment_id)
        if reserved:
            Path(service.config.mode_file).write_text("observe")
        return reserved

    monkeypatch.setattr(FileTaskRequestJournal, "reserve_startup_worker",
                        reserve_then_downgrade)
    with pytest.raises(WorkerRefused, match="^ckr6-not-enforcing$"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == []
    monkeypatch.setattr(FileTaskRequestJournal, "reserve_startup_worker", reserve)
    Path(service.config.mode_file).write_text("enforce")
    host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == [1]
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    restarted = service.host(spawn_worker=lambda *a, **k: pytest.fail("replayed"))
    restarted.start_task(meta())
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        restarted.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == [1]


def test_spawn_exception_and_concurrent_spawn_stay_exactly_once(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")

    def explode(*args, **kwargs):
        raise RuntimeError("spawn uncertain")

    host = service.host(spawn_worker=explode)
    host.start_task(meta())
    with pytest.raises(RuntimeError, match="spawn uncertain"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    # Launch was attempted: the slot stays burned.
    retry = service.host(spawn_worker=lambda *a, **k: pytest.fail("replayed"))
    retry.start_task(meta())
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        retry.spawn_worker("task-1", ["worker"], prompt_binding="bound")

    (tmp_path / "second").mkdir()
    service2, _sim2, _ = build(tmp_path / "second", ceiling="enforce", mode="enforce")
    spawns = []
    host2 = service2.host(spawn_worker=lambda *a, **k: spawns.append(1) or object())
    host2.start_task(meta())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(
            lambda _: _spawn_outcome(host2), range(2)))
    assert sorted(outcomes) == ["already-claimed", "spawned"]
    assert spawns == [1]


def _spawn_outcome(host):
    try:
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    except WorkerRefused as exc:
        assert str(exc) == "startup-worker-already-claimed"
        return "already-claimed"
    return "spawned"


def test_composer_validation_applies_in_recovery_and_journal_state(tmp_path):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
    from agent_os_execution_service.ckr6_request_composer import compose_request_comment
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    service, sim, _ = build(tmp_path)  # observe: validation must still apply
    host = service.host()
    invalid = replace(meta(), pr_number=PR, head_sha=None,
                      task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    journal = FileTaskRequestJournal(service.config.journal_dir, task_id="task-1")
    assert host._journal_state(journal, invalid) == "absent"
    pending = TaskStartObservation("request-state-unconfirmed")
    reads = len(sim.requests)
    assert host._recover(invalid, journal, pending, lambda: pytest.fail("resumed")) is pending
    assert len(sim.requests) == reads  # refused before any comment listing
    valid = replace(meta(), pr_number=PR, head_sha=HEAD_A,
                    task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    # Validated composition is byte-identical to the bare composer.
    assert valid.request_body() == compose_request_comment(valid.issue_start_request())



def _started_pr_host(tmp_path):
    service, sim, clock = build(tmp_path, ceiling="enforce", mode="enforce")
    writes = []
    host = service.host(write_file=lambda p, d: writes.append(p))
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    task = replace(meta(), pr_number=PR, head_sha=HEAD_A,
                   task_reference=f"PR #{PR} {HEAD_A} {TASK_REF}")
    session = host.start_task(task)
    assert host.preflight_verdict(task.task_id) == "green"
    return service, sim, clock, host, task, session, writes


def _assert_recheck_call(captured, session):
    assert len(captured) == 1
    reader, kwargs = captured[0]
    assert callable(reader.read_issue_comments)
    assert kwargs["repository"] == "Blummer92/agent-os"
    assert kwargs["issue_number"] == 4026
    assert kwargs["pr_number"] == PR
    assert kwargs["head_sha"] == HEAD_A
    expected = kwargs["expected"]
    assert expected.admitted is True
    assert expected.operation == "issue-start"
    assert expected.status == session.observation.result["status"]
    assert expected.request_comment_id == session.observation.request_comment_id


def test_verify_current_recheck_binds_pr_thread_and_exact_head(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_github_bridge import COMMAND_PREFIX
    from agent_os_execution_service.ckr6_production import host as runtime

    service, sim, clock, host, task, session, writes = _started_pr_host(tmp_path)
    sim.issues[PR] = {"state": "open", "updated_at": iso(clock())}
    captured = []
    original = runtime.recheck_mutation_boundary

    def inject_pr_request_then_recheck(reader, **kwargs):
        captured.append((reader, kwargs))
        # A newer owner request on the PR conversation (not the issue
        # thread) lands after the gate snapshot: only a recheck bound to
        # this PR number can see it supersede the admission.
        body = COMMAND_PREFIX + json.dumps({
            "issue_number": PR, "operation": "issue-start",
            "repository": "Blummer92/agent-os",
            "task_reference": f"PR #{PR} {HEAD_A}",
        }, sort_keys=True, separators=(",", ":"))
        sim.add_comment(PR, body)
        return original(reader, **kwargs)

    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        inject_pr_request_then_recheck)
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit(task.task_id, "x", b"")
    assert writes == []
    _assert_recheck_call(captured, session)


def test_verify_current_recheck_head_binding_blocks_renamed_head(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import host as runtime

    service, sim, clock, host, task, session, writes = _started_pr_host(tmp_path)
    captured = []
    original = runtime.recheck_mutation_boundary

    def rename_head_then_recheck(reader, **kwargs):
        captured.append((reader, kwargs))
        # The newest request now names a different head than the gated one;
        # only a recheck bound to the exact head_sha refuses it.
        sim.comments[0]["body"] = sim.comments[0]["body"].replace(HEAD_A, HEAD_B)
        return original(reader, **kwargs)

    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        rename_head_then_recheck)
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit(task.task_id, "x", b"")
    assert writes == []
    _assert_recheck_call(captured, session)


def test_verify_current_gate_tuple_single_field_mismatch_blocks(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import host as runtime

    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    writes = []
    host = service.host(write_file=lambda p, d: writes.append(p))
    session = host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    obs = session.observation
    assert obs.result["status"] == "sufficient"
    base = {"admitted": True, "reason_code": ckr6_mutation_gate.ADMITTED,
            "operation": "issue-start", "status": obs.result["status"],
            "request_comment_id": obs.request_comment_id}
    # Neutralize the final recheck so the gate-tuple check itself is the
    # only thing that can block each single-field mismatch.
    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        lambda *args, **kwargs: True)
    for change in ({"admitted": False}, {"operation": "failed-repair"},
                   {"status": "not-needed"},
                   {"request_comment_id": obs.request_comment_id + 1}):
        fresh = ckr6_mutation_gate.GateDecision(**{**base, **change})
        monkeypatch.setattr(runtime, "run_gate", lambda **kwargs: fresh)
        with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
            host.edit("task-1", "x", b"")
    assert writes == []
    monkeypatch.setattr(runtime, "run_gate",
                        lambda **kwargs: ckr6_mutation_gate.GateDecision(**base))
    host.edit("task-1", "x", b"")
    assert writes == ["x"]


def _verify_current_unit(directory, monkeypatch, result):
    """White-box _verify_current harness: real journal ownership, stubbed
    producer/gate/recheck, so cache-key construction is directly observable."""
    from datetime import datetime, timezone

    from agent_os_execution_service.ckr6_production import host as runtime
    from agent_os_execution_service.ckr6_production.journal import (
        FileTaskRequestJournal,
    )
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    task = meta()
    body = task.request_body()
    journal_dir = directory / "journal"
    journal = FileTaskRequestJournal(str(journal_dir), task_id=task.task_id)
    assert journal.claim(4026, body) == 0
    journal.record(4026, body, 700)
    request = {"id": 700, "body": body,
               "user": {"id": 32861845, "login": "Blummer92"},
               "created_at": "2026-12-20T12:00:00Z",
               "updated_at": "2026-12-20T12:00:00Z"}
    transport = SimpleNamespace(
        read_comment=lambda comment_id: dict(request),
        read_issue=lambda issue: {"number": issue, "state": "open"},
        gate_reader=lambda: object(),
    )
    service = SimpleNamespace(
        config=SimpleNamespace(journal_dir=str(journal_dir)),
        transport=transport,
        mode=SimpleNamespace(enforcing=lambda: True),
        clock=lambda: datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
    )
    host = TrustedCoderHost(service, write_file=lambda p, d: None)
    calls = {"producer": [], "gate": [], "recheck": []}
    state = {"fail": False}

    def verify_producer(*args, **kwargs):
        calls["producer"].append(kwargs)
        if state["fail"]:
            raise RuntimeError("producer-down")
        return 900

    monkeypatch.setattr(runtime, "verify_producer", verify_producer)
    monkeypatch.setattr(runtime, "run_gate", lambda **kwargs: (
        calls["gate"].append(kwargs) or ckr6_mutation_gate.GateDecision(
            True, ckr6_mutation_gate.ADMITTED, operation="issue-start",
            status=result["status"], request_comment_id=700)))
    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        lambda reader, **kwargs: calls["recheck"].append(kwargs) or True)
    session = runtime.TaskSession(
        metadata=task, mode=runtime.Ckr6Mode.ENFORCE,
        observation=TaskStartObservation(
            "result-consumed", request_comment_id=700, result=result),
        polls=1, journal_state="recorded")
    return host, session, task, body, request, calls, state


def test_verify_current_proven_producer_cache_key_contract(tmp_path, monkeypatch):
    """Key-contract test: the exact cache-key tuple, including kind, body
    digest and canonical result digest (sorted keys, compact separators,
    unescaped non-ASCII), is the producer-receipt identity."""
    import hashlib

    result = {"status": "not-needed", "operation": "issue-start",
              "note": "café ☃", "nested": {"z": 1, "a": 2},
              "issue_number": 4026, "repository": "Blummer92/agent-os",
              "request_comment_id": 700}
    host, session, task, body, request, calls, _state = _verify_current_unit(
        tmp_path, monkeypatch, result)
    host._verify_current(session)
    expected_key = (
        task.task_id, 4026, "issue", 700, request["created_at"],
        hashlib.sha256(body.encode("utf-8")).hexdigest(),
        hashlib.sha256(json.dumps(
            result, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest(),
    )
    assert host._proven_producer == {expected_key: 900}
    assert calls["producer"][0]["proven_result_comment_id"] is None
    host._verify_current(session)
    assert calls["producer"][1]["proven_result_comment_id"] == 900
    assert host._proven_producer == {expected_key: 900}


def test_verify_current_cache_evicted_on_producer_failure(tmp_path, monkeypatch):
    result = {"status": "not-needed", "operation": "issue-start",
              "issue_number": 4026, "repository": "Blummer92/agent-os",
              "request_comment_id": 700}
    host, session, _task, _body, _request, calls, state = _verify_current_unit(
        tmp_path, monkeypatch, result)
    # Failure before any proof: the original error propagates (not masked)
    # and nothing is cached, so the next verify re-proves from scratch.
    state["fail"] = True
    with pytest.raises(RuntimeError, match="^producer-down$"):
        host._verify_current(session)
    assert host._proven_producer == {}
    state["fail"] = False
    host._verify_current(session)
    assert [c["proven_result_comment_id"] for c in calls["producer"]] == [None, None]
    assert len(host._proven_producer) == 1
    # Failure after a warm proof evicts the receipt: the next verify must
    # re-prove provenance instead of reusing the stale receipt.
    host._verify_current(session)
    assert calls["producer"][-1]["proven_result_comment_id"] == 900
    state["fail"] = True
    with pytest.raises(RuntimeError, match="^producer-down$"):
        host._verify_current(session)
    assert host._proven_producer == {}
    state["fail"] = False
    host._verify_current(session)
    assert calls["producer"][-1]["proven_result_comment_id"] is None
    assert len(host._proven_producer) == 1


def test_verify_current_cache_key_refuses_nonfinite_result(tmp_path, monkeypatch):
    result = {"status": "not-needed", "operation": "issue-start",
              "score": float("nan"), "issue_number": 4026,
              "repository": "Blummer92/agent-os", "request_comment_id": 700}
    host, session, _task, _body, _request, calls, _state = _verify_current_unit(
        tmp_path, monkeypatch, result)
    with pytest.raises(ValueError, match="Out of range float"):
        host._verify_current(session)
    assert host._proven_producer == {}
    assert calls["producer"] == []


# ---------------------------------------------------------------------------
# Lane C: mode transitions, late kill-switch, one-shot recovery, exact
# PR/head binding and typed _verify_current reason codes.

@pytest.mark.parametrize("reference,kw", [
    (f"PR #{PR} fix the thing", {}),                    # PR only, unbound
    (f"exact head {HEAD_A} fix the thing", {}),         # head only, unbound
    (f"PR #{PR} {HEAD_A} fix the thing", {}),           # both, still unbound
    (f"PR #{PR} {HEAD_A} fix the thing",
     {"pr_number": PR, "head_sha": HEAD_B}),            # bound to wrong head
    (f"PR #{PR} {HEAD_A} fix the thing",
     {"pr_number": PR + 1, "head_sha": HEAD_A}),        # bound to wrong PR
])
def test_observe_start_never_posts_unbound_pr_or_head_reference(
        tmp_path, reference, kw):
    # Observe is advisory for gating, not for posting: an unbound PR/head
    # reference must not reach GitHub in any mode, or a later mode raise
    # could inherit a request that was never exact-head bound.
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="observe")
    host = service.host()
    task = replace(meta(), task_reference=reference, **kw)
    session = host.start_task(task)
    assert session.observation.reason == "request-invalid"
    assert sim.posts == 0


def test_mode_raise_observe_session_must_restart_before_enforcing(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="observe")
    writes = []
    host = service.host(write_file=lambda p, d: writes.append(p))
    session = host.start_task(meta())
    assert session.observation.reason == "result-consumed"
    # Ceiling is enforce, so observe is a lowered kill-switch: blocked.
    assert host.preflight_verdict("task-1") == "blocked"
    Path(service.config.mode_file).write_text("enforce")
    # The observe snapshot alone never authorizes an edit, even now that
    # the switch reads enforce.
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("task-1", "x", b"")
    assert writes == []
    # Re-starting under enforce re-proves the same journaled request
    # (producer provenance included) instead of reusing the observe
    # session forever; it must not post a second request.
    upgraded = host.start_task(meta())
    assert upgraded is not session
    assert upgraded.mode.value == "enforce"
    assert upgraded.observation.reason == "result-consumed"
    assert upgraded.observation.request_comment_id == \
        session.observation.request_comment_id
    assert sim.posts == 1
    assert host.preflight_verdict("task-1") == "green"
    host.edit("task-1", "x", b"")
    assert writes == ["x"]


def test_mode_raise_off_session_must_restart_before_work(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="off")
    host = service.host(write_file=lambda p, d: None)
    session = host.start_task(meta())
    assert session.observation.reason == "disabled" and sim.posts == 0
    Path(service.config.mode_file).write_text("enforce")
    upgraded = host.start_task(meta())
    assert upgraded is not session
    assert upgraded.mode.value == "enforce"
    assert upgraded.observation.reason == "result-consumed"
    assert sim.posts == 1
    assert host.preflight_verdict("task-1") == "green"


def test_mode_raise_off_to_observe_restarts_and_posts_once(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="observe", mode="off")
    host = service.host()
    assert host.start_task(meta()).observation.reason == "disabled"
    Path(service.config.mode_file).write_text("observe")
    session = host.start_task(meta())
    assert session.mode.value == "observe"
    assert session.observation.reason == "result-consumed"
    assert sim.posts == 1
    # Same-mode reuse is still one observation, one post.
    assert host.start_task(meta()) is session and sim.posts == 1


def test_mode_lower_then_raise_between_ops_keeps_enforce_session(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    writes, spawns = [], []
    host = service.host(write_file=lambda p, d: writes.append(p),
                        spawn_worker=lambda *a, **k: spawns.append(1))
    session = host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    Path(service.config.mode_file).write_text("observe")
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-enforcing$"):
        host.edit("task-1", "x", b"")
    with pytest.raises(WorkerRefused, match="^ckr6-not-enforcing$"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    # Lowering never downgrades/replaces the enforce session.
    assert host.start_task(meta()) is session
    assert writes == [] and spawns == []
    Path(service.config.mode_file).write_text("enforce")
    host.edit("task-1", "x", b"")
    assert writes == ["x"] and sim.posts == 1


def test_transient_lower_and_raise_inside_one_verify_linearizes_at_final_check(
        tmp_path, monkeypatch):
    # Pinned semantics: admission linearizes at the final enforcing()
    # read in _verify_current. A lower+raise completed before that read
    # does not latch; a lower still in effect at that read refuses
    # (next test). Changing this requires a deliberate latching decision.
    from agent_os_execution_service.ckr6_production import host as runtime
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    writes = []
    host = service.host(write_file=lambda p, d: writes.append(p))
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    original = runtime.run_gate

    def flip_down_and_up(**kwargs):
        Path(service.config.mode_file).write_text("observe")
        fresh = original(**kwargs)
        Path(service.config.mode_file).write_text("enforce")
        return fresh

    monkeypatch.setattr(runtime, "run_gate", flip_down_and_up)
    host.edit("task-1", "x", b"")
    assert writes == ["x"]


def test_lower_during_final_recheck_refuses_edit(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import host as runtime
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(write_file=lambda *_: pytest.fail("write escaped"))
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    original = runtime.recheck_mutation_boundary

    def lower_then_recheck(reader, **kwargs):
        Path(service.config.mode_file).write_text("observe")
        return original(reader, **kwargs)

    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        lower_then_recheck)
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("task-1", "x", b"")


def test_late_kill_switch_during_spawn_preflight_burns_nothing(
        tmp_path, monkeypatch):
    # Kill-switch lowered after spawn_worker's entry check, during the
    # preflight verify, before any reservation: refuse, spawn nothing,
    # and leave the one-shot slot usable after enforce is restored.
    from agent_os_execution_service.ckr6_production import host as runtime
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    spawns = []
    host = service.host(spawn_worker=lambda *a, **k: spawns.append(1) or object())
    host.start_task(meta())
    assert host.preflight_verdict("task-1") == "green"
    original = runtime.run_gate

    def lower_during_gate(**kwargs):
        fresh = original(**kwargs)
        Path(service.config.mode_file).write_text("observe")
        return fresh

    monkeypatch.setattr(runtime, "run_gate", lower_during_gate)
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == []
    monkeypatch.setattr(runtime, "run_gate", original)
    Path(service.config.mode_file).write_text("enforce")
    host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == [1]
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")


def test_release_failure_after_reserve_stays_burned(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production.journal import (
        FileTaskRequestJournal, JournalUnavailable)
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    spawns = []
    host = service.host(spawn_worker=lambda *a, **k: spawns.append(1) or object())
    host.start_task(meta())
    reserve = FileTaskRequestJournal.reserve_startup_worker

    def reserve_then_downgrade(self, comment_id):
        reserved = reserve(self, comment_id)
        if reserved:
            Path(service.config.mode_file).write_text("observe")
        return reserved

    def release_fails(self, comment_id):
        raise JournalUnavailable("journal-entry-corrupt")

    monkeypatch.setattr(FileTaskRequestJournal, "reserve_startup_worker",
                        reserve_then_downgrade)
    monkeypatch.setattr(FileTaskRequestJournal, "release_startup_worker",
                        release_fails)
    with pytest.raises(WorkerRefused, match="^ckr6-not-enforcing$"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == []
    monkeypatch.setattr(FileTaskRequestJournal, "reserve_startup_worker",
                        reserve)
    Path(service.config.mode_file).write_text("enforce")
    # Release was not proven, so the slot stays burned: no resurrection.
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert spawns == []


def test_crash_after_reserve_before_spawn_refuses_at_host(tmp_path):
    from agent_os_execution_service.ckr6_production.journal import (
        FileTaskRequestJournal)
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    host = service.host(spawn_worker=lambda *a, **k: pytest.fail("replayed"))
    session = host.start_task(meta())
    # A prior process reserved the slot and died before spawn/release.
    journal = FileTaskRequestJournal(service.config.journal_dir,
                                     task_id="task-1")
    assert journal.reserve_startup_worker(
        session.observation.request_comment_id) is True
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")


def test_ambiguous_spawn_that_launched_then_raised_stays_burned(tmp_path):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    launched = []

    def launch_then_raise(*args, **kwargs):
        launched.append(1)          # the worker may be running
        raise RuntimeError("spawn outcome unknown")

    host = service.host(spawn_worker=launch_then_raise)
    host.start_task(meta())
    with pytest.raises(RuntimeError, match="spawn outcome unknown"):
        host.spawn_worker("task-1", ["worker"], prompt_binding="bound")
    assert launched == [1]
    retry = service.host(spawn_worker=lambda *a, **k: pytest.fail("replayed"))
    retry.start_task(meta())
    with pytest.raises(WorkerRefused, match="startup-worker-already-claimed"):
        retry.spawn_worker("task-1", ["worker"], prompt_binding="bound")


def _live_pull():
    side = {"repo": {"full_name": "Blummer92/agent-os"}}
    return {"number": PR, "state": "open", "body": "Part of #4026",
            "base": {**side, "ref": "main", "sha": "c" * 40},
            "head": {**side, "ref": "topic", "sha": HEAD_A}}


@pytest.mark.parametrize("change,reason", [
    (lambda p: p.update(state="closed"), "pr-identity-invalid"),
    (lambda p: p.update(number=PR + 1), "pr-identity-invalid"),
    (lambda p: p.update(number=True), "pr-identity-invalid"),
    (lambda p: p["head"].update(repo={"full_name": "fork/agent-os"}),
     "pr-identity-invalid"),
    (lambda p: p["base"].update(repo={"full_name": "fork/agent-os"}),
     "pr-identity-invalid"),
    (lambda p: p["head"].update(ref=""), "pr-identity-invalid"),
    (lambda p: p["head"].update(ref=" topic"), "pr-identity-invalid"),
    (lambda p: p["base"].update(ref="main "), "pr-identity-invalid"),
    (lambda p: p["base"].update(sha="not-hex"), "pr-identity-invalid"),
    (lambda p: p["base"].update(sha="c" * 39), "pr-identity-invalid"),
    (lambda p: p["head"].update(sha=HEAD_B), "pr-head-not-current"),
    (lambda p: p.update(body="Part of #4027"), "pr-issue-mismatch"),
    (lambda p: p.update(body=f"Part of #{PR}"), "pr-issue-mismatch"),
])
def test_bind_live_pull_request_single_field_refusal(change, reason):
    from agent_os_execution_service.ckr6_production.github_transport import (
        bind_live_pull_request)
    pull = _live_pull()
    change(pull)
    with pytest.raises(ValueError, match=f"^{reason}$"):
        bind_live_pull_request(pull, repository="Blummer92/agent-os",
                               pr_number=PR, head_sha=HEAD_A,
                               issue_number=4026)


def test_bind_live_pull_request_canonical_binding():
    from agent_os_execution_service.ckr6_production.github_transport import (
        bind_live_pull_request)
    binding = bind_live_pull_request(
        _live_pull(), repository="Blummer92/agent-os", pr_number=PR,
        head_sha=HEAD_A, issue_number=4026)
    assert (binding.head_ref, binding.base_ref, binding.base_sha) == \
        ("topic", "main", "c" * 40)


def _not_needed_result():
    return {"status": "not-needed", "operation": "issue-start",
            "issue_number": 4026, "repository": "Blummer92/agent-os",
            "request_comment_id": 700}


def test_verify_current_reason_code_journal_not_owned(tmp_path, monkeypatch):
    host, session, *_ = _verify_current_unit(
        tmp_path, monkeypatch, _not_needed_result())
    foreign = replace(session, observation=replace(
        session.observation, request_comment_id=701))
    with pytest.raises(ValueError, match="^ckr6-verify-journal-not-owned$"):
        host._verify_current(foreign)


def test_verify_current_reason_code_request_changed(tmp_path, monkeypatch):
    host, session, _task, _body, request, _calls, _state = \
        _verify_current_unit(tmp_path, monkeypatch, _not_needed_result())
    host._service.transport.read_comment = lambda _id: {
        **request, "body": request["body"] + " "}
    with pytest.raises(ValueError, match="^ckr6-verify-request-changed$"):
        host._verify_current(session)


def test_verify_current_reason_code_gate_tuple_changed(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import host as runtime
    host, session, *_ = _verify_current_unit(
        tmp_path, monkeypatch, _not_needed_result())
    monkeypatch.setattr(runtime, "run_gate", lambda **kwargs: (
        ckr6_mutation_gate.GateDecision(
            True, ckr6_mutation_gate.ADMITTED, operation="issue-start",
            status="sufficient", request_comment_id=700)))
    with pytest.raises(ValueError, match="^ckr6-verify-gate-changed$"):
        host._verify_current(session)


def test_verify_current_reason_code_newer_request_supersedes(
        tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import host as runtime
    host, session, *_ = _verify_current_unit(
        tmp_path, monkeypatch, _not_needed_result())
    monkeypatch.setattr(runtime, "recheck_mutation_boundary",
                        lambda reader, **kwargs: False)
    with pytest.raises(ValueError, match="^ckr6-verify-superseded$"):
        host._verify_current(session)


def test_verify_current_reason_code_mode_not_enforcing(tmp_path, monkeypatch):
    host, session, *_ = _verify_current_unit(
        tmp_path, monkeypatch, _not_needed_result())
    host._service.mode = SimpleNamespace(enforcing=lambda: False)
    with pytest.raises(ValueError, match="^ckr6-verify-not-enforcing$"):
        host._verify_current(session)


@pytest.mark.parametrize("appended,admitted", [
    ("\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_", True),
    ("\nmore", False),
])
def test_edit_rechecks_accept_only_the_documented_host_trailer(tmp_path, appended, admitted):
    service, sim, _ = build(tmp_path, ceiling="enforce", mode="enforce")
    real = service.transport.post_comment
    service.transport.post_comment = lambda issue, body: real(issue, body + appended)
    written = []
    host = service.host(write_file=lambda p, d: written.append(p))
    if admitted:
        host.run(meta(), lambda h, session: h.edit("task-1", "a.py", b"x"))
        assert written == ["a.py"]
    else:
        with pytest.raises(TaskNotStarted):
            host.run(meta(), lambda h, session: h.edit("task-1", "a.py", b"x"))
        assert written == []
    assert sim.posts == 1
