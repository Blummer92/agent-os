"""End-to-end authorization-to-publication lifecycle and concurrent wakeups.

Imported by test_ckr6_autonomous_e2e.py so existing exact pytest/JUnit test IDs remain stable.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _CONTEXT,
    _SOURCE,
    _ts,
    _ancestors,
    _child_reserve_dispatch,
    _protected_coding_fixture,
    _completion_world,
    _states,
    _drive_to_published_b,
    _terminal_lines,
)


def test_one_owner_authorization_drives_a_then_b_with_zero_owner_ckr6_commands(world):
    registered(world)
    assert len(world.gh.comments) == 1  # the single original owner authorization

    a = world.cycle()
    assert a.head_sha == A and world.gh.success_heads() == [A]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == A

    world.gh.head = B  # the agent pushes the next commit; nobody comments
    world.tick()
    b = world.cycle()
    assert b.head_sha == B and sorted(world.gh.success_heads()) == [A, B]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B

    # Zero additional owner commands, CKR6 requests, reruns or re-approvals.
    assert len(world.gh.comments) == 1
    assert {login for login, _ in world.gh.writes} == {"agent-os-ckr6-host", WRITER}
    status_writes = [p for login, p in world.gh.writes if "/statuses/" in p]
    assert all(login == WRITER for login, p in world.gh.writes if "/statuses/" in p)
    assert len(status_writes) == 6  # per head: evaluation required, publishing, success
    assert world.gh.unauthenticated_artifact_reads >= 2

    # Independently re-verify the latest-head result from provider evidence.
    latest = world.gh.statuses[B][0]
    digest = latest["description"].removeprefix("ckr6 receipt sha256:")
    assert world.host.read_status(B, _CONTEXT, "success", digest) is True
    run = max(world.gh.runs)
    evidence = world.host.read_trusted_run(str(run))
    assert evidence["candidate_sha"] == B and evidence["receipt_digest"] == digest
    assert world.host.reconcile()[0].state == "idle"


def test_approved_multi_criterion_task_keeps_relevant_canonical_guidance(world, monkeypatch):
    from agent_os_execution_service import ckr6_github_bridge as bridge
    from ckr_v2_fixtures import notion_row

    body = (
        "## Acceptance criteria\n"
        "- [ ] Verify pagination cursors and quarantine retention.\n"
        "- [ ] Update dashboard navigation, keyboard shortcuts, publication typography, and deployment analytics.\n"
        "- [ ] Document notification templates, onboarding profiles, editorial calendars, and accessibility formatting.\n"
        "- [ ] Review onboarding recordings and accessibility theme metadata for exported videos.\n"
    )
    row = notion_row(87, title="Review bounded pagination", next_time="Verify pagination cursors and quarantine retention.")
    row["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [{
            "type": "text",
            "text": {"content": "Verify pagination cursors; Verify quarantine retention"},
        }],
    }
    read = []


    def read_page(query):
        read.append(query)
        return {"results": [row], "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read_page))
    world.gh.issue_body = body
    approval = world.proposal(issue_digest=issue_body_digest(body))
    world.authorize(approval)
    world.host.register(approval)
    receipt = world.cycle()
    assert receipt.head_sha == A
    proof = world.host.verify_completed(PR, A)
    assert proof.status == "sufficient"
    assert proof.selected_lesson_ids == ("LL-87",)
    assert len(read) == 1


def test_registered_head_a_then_signed_webhook_head_b_stays_exact_and_deduplicated(world):
    """The new trusted CLI seams reach the preexisting A/B producer lifecycle."""
    registered(world)
    first = world.host.reconcile_registered_pr(PR)
    assert (first.state, first.head_sha) == ("producer-dispatched", A)
    assert world.host.reconcile_registered_pr(PR).state == "idle"
    assert len(world.gh.dispatches) == 1
    assert world.run_producer().state == "awaiting-independent-aggregate"
    world.tick()
    assert world.host.reconcile()[0].state == "verified-current-head"

    world.gh.head = B
    world.tick()
    event = json.dumps({
        "action": "synchronize",
        "repository": {"full_name": REPO},
        "pull_request": {"number": PR, "head": {"sha": C}},
    }).encode()
    signature = "sha256=" + hmac.digest(WEBHOOK_SECRET, event, "sha256").hex()
    wake = world.host.receive_webhook(
        body=event, signature=signature, webhook_secret=WEBHOOK_SECRET)
    assert wake.state == "queued" and wake.head_sha == B
    repeat = world.host.receive_webhook(
        body=event, signature=signature, webhook_secret=WEBHOOK_SECRET)
    assert repeat.head_sha == B
    assert len(world.gh.dispatches) == 1
    assert world.run_producer().state == "awaiting-independent-aggregate"
    world.tick()
    published = world.host.reconcile()
    assert published[0].state == "verified-current-head"
    assert published[0].head_sha == B
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert sorted(world.gh.success_heads()) == [A, B]
    assert len(world.gh.comments) == 1  # owner original grant only


def test_concurrent_duplicate_wakes_reserve_only_one_producer_dispatch(world, monkeypatch):
    """Both workers observe due before either reserves; only one may dispatch."""
    registered(world)
    # Enqueue without invoking advance so the race is forced at the same head.
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=int(world.now[0].timestamp()))
    queue = world.host._dispatcher
    original_due = queue.due_stage
    both_read_due = Barrier(2)

    def synchronized_due(*, repository, pr_number, now):
        result = original_due(repository=repository, pr_number=pr_number, now=now)
        assert result == (A, "produce")
        both_read_due.wait(timeout=10)
        return result

    monkeypatch.setattr(queue, "due_stage", synchronized_due)
    now = int(world.now[0].timestamp())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: world.host.advance(PR, now=now), range(2)))
    assert sorted(out.state for out in outcomes) == ["idle", "producer-dispatched"]
    assert world.gh.dispatches == [{"ref": "main", "inputs": {"pr_number": str(PR)}}]
    assert original_due(repository=REPO, pr_number=PR, now=now) is None


@pytest.mark.parametrize("workers", [2, 5, 10, 20])
def test_parallel_independent_dispatch_connections_reserve_once(world, workers):
    """All connections observe due before racing the same protected SQLite row."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    barrier = Barrier(workers)

    def reserve(_):
        # Each worker owns a separate dispatcher and SQLite connection.
        queue = DurableHeadDispatcher(world.state / "heads.db")
        assert queue.due_stage(repository=REPO, pr_number=PR, now=now) == (A, "produce")
        barrier.wait(timeout=20)
        try:
            queue.record_dispatch(
                repository=REPO, pr_number=PR, head_sha=A,
                now=now, until=now + 1800, max_dispatches=10)
            return "reserved"
        except DispatchBlocked as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        decisions = list(pool.map(reserve, range(workers)))
    assert decisions.count("reserved") == 1
    assert decisions.count("ckr6-dispatch-already-dispatched") == workers - 1
    assert world.host._dispatcher.due_stage(repository=REPO, pr_number=PR, now=now) is None


def test_separate_processes_cannot_duplicate_dispatch(world):
    """Independent processes sharing the protected DB must agree on one intent."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    ctx = get_context("fork")
    workers = 5
    barrier, output = ctx.Barrier(workers), ctx.Queue()
    procs = [ctx.Process(
        target=_child_reserve_dispatch,
        args=(world.state / "heads.db", barrier, output, now),
    ) for _ in range(workers)]
    try:
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=30)
        assert all(proc.exitcode == 0 for proc in procs)
        decisions = [output.get(timeout=3) for _ in procs]
        assert decisions.count("reserved") == 1
        assert decisions.count("ckr6-dispatch-already-dispatched") == workers - 1
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)
        output.close()


def test_webhook_wake_and_duplicate_delivery_are_idempotent(world):
    registered(world)
    body = json.dumps({"action": "synchronize", "repository": {"full_name": REPO},
                       "pull_request": {"number": PR, "head": {"sha": D}}}).encode()
    sig = "sha256=" + hmac.digest(WEBHOOK_SECRET, body, "sha256").hex()
    for _ in range(2):
        out = world.host.receive_webhook(body=body, signature=sig, webhook_secret=WEBHOOK_SECRET)
        assert out.state == "queued" and out.head_sha == A  # live SHA, not event SHA
    assert len(world.gh.dispatches) == 1


# ------------------------------------------------- original authorization


__all__ = [
    "test_one_owner_authorization_drives_a_then_b_with_zero_owner_ckr6_commands",
    "test_approved_multi_criterion_task_keeps_relevant_canonical_guidance",
    "test_registered_head_a_then_signed_webhook_head_b_stays_exact_and_deduplicated",
    "test_concurrent_duplicate_wakes_reserve_only_one_producer_dispatch",
    "test_parallel_independent_dispatch_connections_reserve_once",
    "test_separate_processes_cannot_duplicate_dispatch",
    "test_webhook_wake_and_duplicate_delivery_are_idempotent",
]
