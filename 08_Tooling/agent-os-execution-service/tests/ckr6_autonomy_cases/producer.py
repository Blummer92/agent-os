"""Producer verification, evidence integrity, retries, and dispatch order.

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


def test_failed_producer_run_is_reproduced_by_a_new_run(world):
    registered(world)
    world.host.reconcile()
    world.run_producer(conclusion="failure")
    world.tick()
    out = world.host.reconcile()
    assert out[0].state == "retry-pending" and out[0].reason == "ckr6-aggregate-producer-run-failed"
    world.tick(3600)
    world.cycle()
    assert world.gh.success_heads() == [A] and len(world.gh.runs) == 2


def test_in_progress_producer_run_is_retried_not_trusted(world):
    registered(world)
    world.host.reconcile()
    request = world.gh.dispatches.pop(0)
    run_id = world.gh.new_run()
    produced = []
    world.producer.produce(int(request["inputs"]["pr_number"]), run_id=run_id,
                           write_artifact=produced.append)
    world.tick()
    assert world.host.reconcile()[0].state == "retry-pending"
    world.gh.finish_run(run_id, "success", produced[0])
    world.tick(3600)
    assert world.host.reconcile()[0].state == "verified-current-head"


def test_tampered_artifact_is_rejected(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run = max(world.gh.runs)
    data = zipfile.ZipFile(io.BytesIO(world.gh.artifacts[run])).read("receipt.json")
    forged = data.replace(b'"not-needed"', b'"sufficient"', 1)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("receipt.json", forged)
    world.gh.artifacts[run] = buffer.getvalue()
    world.tick()
    out = world.host.reconcile()
    assert (out[0].state, out[0].reason) == ("blocked", "ckr6-aggregate-run-untrusted")
    assert world.gh.success_heads() == []


def test_pull_request_target_run_is_not_producer_evidence(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.gh.runs[max(world.gh.runs)]["event"] = "pull_request_target"
    world.tick()
    out = world.host.reconcile()
    assert (out[0].state, out[0].reason) == ("blocked", "ckr6-aggregate-run-untrusted")
    assert world.gh.success_heads() == []


def test_status_from_another_writer_does_not_count(world):
    registered(world)
    assert world.host.read_status(A, _CONTEXT, "success", "0" * 64) is False
    world.gh.statuses[A] = [{"context": _CONTEXT, "state": "success",
                             "description": "ckr6 receipt sha256:" + "0" * 64,
                             "creator": {"login": "mallory"}}]
    assert world.host.read_status(A, _CONTEXT, "success", "0" * 64) is False


def test_a_verified_head_is_refused_once_its_status_belongs_to_another_writer(world):
    from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateBlocked
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.host.verify_coding_head(PR, A)[0].head_sha == A
    for status in world.gh.statuses[A]:
        status["creator"] = {"login": "mallory"}
    with pytest.raises(AggregateBlocked, match="success-unconfirmed"):
        world.host.verify_coding_head(PR, A)


# ------------------------------------------------------- crash / restart


def test_independent_host_requires_run_revision_on_canonical_main(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run_id = max(world.gh.runs)
    world.gh.runs[int(run_id)]["head_sha"] = B
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "blocked"
    assert outcome.reason == "ckr6-aggregate-run-untrusted"
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    assert world.gh.success_heads() == []


def test_head_superseded_during_refresh_does_not_complete_old_work(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    observed = []

    original = world.host._current_binding

    def refresh(_pr, head):
        bound = original(_pr, head)
        observed.append(head)
        world.gh.head = B
        return bound

    monkeypatch.setattr(world.host, "_current_binding", refresh)
    result = world.host.reconcile()[0]
    assert observed == [A]
    assert (result.state, result.reason) == (
        "blocked", "ckr6-aggregate-approval-or-head-changed")
    assert B not in world.gh.success_heads()


@pytest.mark.parametrize("conclusion", [
    "action_required", "startup_failure", "cancelled", "skipped", "timed_out", None,
])
def test_non_runnable_gate_keeps_exact_head_pending_without_touching_actions(world, conclusion):
    # Preserve exact-ID baseline coverage while proving the retired QA lane is non-authorizing.
    registered(world)
    qa = world.gh.check(GATE_FILE, A)
    qa["conclusion"] = conclusion
    world.host.reconcile()
    world.run_producer()
    world.tick()
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.host.verify_completed(PR, A).head_sha == A
    assert world.gh.reruns == []


def test_unreserved_producer_refuses_queued_head(world):
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-not-reserved"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)


def test_crashed_producer_cannot_reclaim_expired_dispatch(world, monkeypatch):
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    def crashed(**kwargs):
        raise SystemExit("simulated lost worker")
    monkeypatch.setattr(runner, "produce_direct_head", crashed)
    with pytest.raises(SystemExit, match="simulated lost worker"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)
    world.tick(3600)
    reconciled = world.host.reconcile()[0]
    assert (reconciled.state, reconciled.reason) == ("blocked", "ckr6-dispatch-producer-attempt-unconfirmed")
    assert len(world.gh.dispatches) == 1
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-attempt-unconfirmed"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)


def test_producer_local_error_does_not_clear_dispatch_intent(world, monkeypatch):
    """Preserve baseline test identity; known-local failure permits bounded retry."""
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    original = runner.produce_direct_head

    def fail_locally(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-direct-evaluation-unavailable")

    monkeypatch.setattr(runner, "produce_direct_head", fail_locally)
    out = world.producer.produce(PR, run_id=world.gh.new_run(),
                                 write_artifact=lambda _: None)
    assert (out.state, out.reason) == ("retry-pending", "ckr6-direct-evaluation-unavailable")
    with world.host._dispatcher._connect() as con:
        status, reservation, claims = con.execute(
            "SELECT status,dispatched_until,producer_claim_dispatch FROM head_attempts"
        ).fetchone()
    assert status == "pending" and reservation == 0 and claims == 1
    # Consume the first synthetic dispatch. A fresh reservation is required.
    world.gh.dispatches.clear()
    world.tick(3600)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 1
    monkeypatch.setattr(runner, "produce_direct_head", original)
    assert world.run_producer().state == "awaiting-independent-aggregate"


def test_a_refused_evaluation_is_asked_again_a_bounded_number_of_times(world, monkeypatch):
    """Evidence can be repaired, but a refusal never admits and never loops for ever."""
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)

    def refused(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-direct-evaluation-incomplete")

    monkeypatch.setattr(runner, "produce_direct_head", refused)
    runs = 0
    for _ in range(30):
        world.host.reconcile()
        if world.gh.dispatches:
            runs += 1
            assert world.run_producer("failure").state == "retry-pending"
        with pytest.raises(Exception):
            world.host.verify_coding_head(PR, A)
        world.tick(3600)
    assert runs == world.host._max_attempts and world.gh.success_heads() == []
    assert world.host.reconcile()[0].state == "blocked"


def test_unknown_producer_failure_keeps_dispatch_intent_blocked(world, monkeypatch):
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"

    def fail_ambiguously(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-producer-run-ambiguous")

    monkeypatch.setattr(runner, "produce_direct_head", fail_ambiguously)
    out = world.producer.produce(PR, run_id=world.gh.new_run(),
                                 write_artifact=lambda _: None)
    assert out.state == "blocked"
    with world.host._dispatcher._connect() as con:
        status, reservation = con.execute(
            "SELECT status,dispatched_until FROM head_attempts"
        ).fetchone()
    assert status == "blocked" and reservation > 0
    world.tick(3600)
    assert world.host.reconcile()[0].state == "blocked"
    assert len(world.gh.dispatches) == 1


@pytest.mark.parametrize("failure", ("none", "status", "binding-changed", "dispatch"))
def test_produce_stage_preserves_reservation_status_and_dispatch_order(
    failure,
):
    """Synthetic host only: mutation proof of reservation/launch sequencing.

    A failed dispatch is ambiguous and must not release its reserved attempt;
    an unissued dispatch on a failed status/binding check must release it.
    """
    host = object.__new__(service_mod.Ckr6AutonomyService)
    calls = []
    stable_binding = object()
    conflicting_binding = object()
    binding_reads = []

    def binding(pr, head):
        assert (pr, head) == (PR, A)
        binding_reads.append(True)
        if failure == "binding-changed" and len(binding_reads) > 1:
            return conflicting_binding
        return stable_binding

    def reserve(**kwargs):
        calls.append(("reserve", kwargs))
        return "synthetic-reservation"

    def release(reservation, *, now):
        calls.append(("release", reservation, now))

    def status(head, *, state, context, description):
        calls.append(("status", head, state, context, description))
        if failure == "status":
            raise RuntimeError("synthetic status failure")

    def dispatch(workflow, *, ref, inputs):
        calls.append(("dispatch", workflow, ref, inputs))
        if failure == "dispatch":
            raise RuntimeError("synthetic ambiguous dispatch")

    host._dispatcher = SimpleNamespace(
        due_stage=lambda **kw: (A, "produce"),
        record_dispatch=reserve,
        _release_undispatched=release,
    )
    host._status = SimpleNamespace(create_commit_status=status)
    host._transport = SimpleNamespace(dispatch_workflow=dispatch)
    host._current_binding = binding
    host._require_status_identity = lambda: calls.append(("status-identity",))
    host._withdraw_if_revoked = lambda *_: None
    host._produce_lease = 75
    host._max_attempts = 3

    result = host.advance(PR, now=120)
    assert result.pr_number == PR
    assert calls[0] == ("status-identity",)
    assert calls[1] == ("reserve", {
        "repository": service_mod.GITHUB_REPOSITORY,
        "pr_number": PR,
        "head_sha": A,
        "now": 120,
        "until": 195,
        "max_dispatches": 3,
    })
    assert calls[2] == (
        "status", A, "pending", service_mod._CONTEXT,
        "ckr6 evaluation required",
    )
    if failure == "none":
        assert len(binding_reads) == 2
        assert calls[3] == ("dispatch", service_mod.PRODUCER_WORKFLOW_FILE,
                            "main", {"pr_number": str(PR)})
        assert len(calls) == 4
        assert (result.state, result.head_sha) == ("producer-dispatched", A)
    elif failure in ("status", "binding-changed"):
        assert not any(call[0] == "dispatch" for call in calls)
        assert calls[-1] == ("release", "synthetic-reservation", 120)
        assert result.reason == ("ckr6-autonomy-dispatch-binding-changed"
                                 if failure == "binding-changed"
                                 else "ckr6-autonomy-advance-unavailable")
        assert result.state in ("blocked", "retry-pending")
        assert (result.state == "blocked") is (failure == "binding-changed")
    else:
        assert len(binding_reads) == 2
        assert calls[3] == ("dispatch", service_mod.PRODUCER_WORKFLOW_FILE,
                            "main", {"pr_number": str(PR)})
        assert not any(call[0] == "release" for call in calls)
        assert result.state == "retry-pending"


__all__ = [
    "test_failed_producer_run_is_reproduced_by_a_new_run",
    "test_in_progress_producer_run_is_retried_not_trusted",
    "test_tampered_artifact_is_rejected",
    "test_pull_request_target_run_is_not_producer_evidence",
    "test_status_from_another_writer_does_not_count",
    "test_a_verified_head_is_refused_once_its_status_belongs_to_another_writer",
    "test_independent_host_requires_run_revision_on_canonical_main",
    "test_head_superseded_during_refresh_does_not_complete_old_work",
    "test_non_runnable_gate_keeps_exact_head_pending_without_touching_actions",
    "test_unreserved_producer_refuses_queued_head",
    "test_crashed_producer_cannot_reclaim_expired_dispatch",
    "test_producer_local_error_does_not_clear_dispatch_intent",
    "test_a_refused_evaluation_is_asked_again_a_bounded_number_of_times",
    "test_unknown_producer_failure_keeps_dispatch_intent_blocked",
    "test_produce_stage_preserves_reservation_status_and_dispatch_order",
]
