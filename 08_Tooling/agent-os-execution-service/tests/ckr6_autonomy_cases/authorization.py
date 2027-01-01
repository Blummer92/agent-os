"""Original owner authorization, protected reads, and trusted admission.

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


def test_registration_without_owner_record_is_rejected(world):
    with pytest.raises(TaskApprovalBlocked, match="authorization-missing"):
        world.host.register(world.proposal())
    assert world.store.active_targets() == ()


def test_non_owner_record_cannot_authorize(world):
    approval = world.proposal()
    world.authorize(approval, author="mallory")
    with pytest.raises(TaskApprovalBlocked, match="authorization-missing"):
        world.host.register(approval)


def test_proposal_wider_than_owner_record_is_rejected(world):
    world.authorize(world.proposal())
    wider = world.proposal(allowed_paths=("src/a.py", "src/b.py", "src/outside.py"))
    with pytest.raises(TaskApprovalBlocked, match="ckr6-owner-authorization-"):
        world.host.register(wider)


def test_owner_revocation_stops_the_next_head(world):
    approval = registered(world)
    world.cycle()
    world.authorize(approval, active=False)  # owner's revocation record
    world.gh.head = B
    world.tick()
    assert [o.state for o in world.host.reconcile()] == ["withdrawn"]
    # no new work, and the earlier published result no longer reads as success
    assert world.gh.dispatches == [] and world.gh.success_heads() == []
    assert world.gh.statuses[A][0]["state"] == "failure"


def test_revocation_between_production_and_publication_blocks_result(world):
    approval = registered(world)
    world.host.reconcile()
    world.run_producer()
    world.authorize(approval, active=False)
    world.tick()
    world.host.reconcile()
    assert world.gh.success_heads() == []


# ------------------------------------------------------- head progression


def test_superseded_during_production_only_latest_head_is_accepted(world):
    registered(world)
    world.host.reconcile()

    def push_b():
        world.gh.on_pull_read = None
        world.gh.head = B
    calls = []
    world.gh.on_pull_read = lambda: (calls.append(1), len(calls) == 6 and push_b())
    blocked = world.run_producer()
    assert blocked.state == "blocked" and blocked.reason == "ckr6-direct-head-or-grant-changed"
    world.tick()
    world.cycle()
    assert world.gh.success_heads() == [B]


def test_stale_prior_head_receipt_is_never_published(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()          # receipt for A is stored
    world.gh.head = B             # B arrives before the aggregate runs
    world.tick()
    out = world.host.reconcile()  # enqueue B supersedes A, B producer requested
    assert [o.state for o in out] == ["producer-dispatched"] and out[0].head_sha == B
    assert world.gh.success_heads() == []
    world.run_producer()
    world.tick()
    world.host.reconcile()
    assert world.gh.success_heads() == [B]


@pytest.mark.parametrize("bad_head", [A, D], ids=["rewound", "divergent"])
def test_rewound_or_divergent_head_after_acceptance_is_rejected(world, bad_head):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.cycle()
    world.gh.head = bad_head
    world.tick()
    out = world.host.reconcile()
    assert [o.state for o in out] == ["blocked"]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert world.gh.dispatches == []


def test_out_of_scope_head_is_never_accepted(world):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.cycle()
    world.gh.head = C  # touches src/outside.py
    world.tick()
    # Reject the broadened scope at the protected admission boundary, before
    # a producer workflow is dispatched or a pending status is minted.
    blocked = world.host.reconcile()
    assert [o.state for o in blocked] == ["blocked"]
    assert blocked[0].reason
    assert world.gh.dispatches == []
    assert C not in world.gh.statuses
    assert C not in world.gh.success_heads()
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


# ----------------------------------------------- producer evidence / retry


def test_protected_reader_refuses_rewind_after_newer_completion(world):
    registered(world)
    world.cycle()
    assert world.host.verify_completed(PR, A).head_sha == A

    world.gh.head = B
    world.tick()
    world.cycle()
    writes = list(world.gh.writes)
    dispatches = list(world.gh.dispatches)

    assert world.host.verify_completed(PR, B).head_sha == B

    world.gh.head = A
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)
    with pytest.raises(ValueError, match="approval-or-head-changed"):
        world.host.verify_completed(PR, B)
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert world.gh.writes == writes
    assert world.gh.dispatches == dispatches


def test_protected_reader_refuses_pending_and_revoked_work(world):
    approval = registered(world)
    world.host.reconcile()
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)

    world.run_producer()
    world.tick()
    world.host.reconcile()
    world.authorize(approval, active=False)
    with pytest.raises(ValueError, match="revoked"):
        world.host.verify_completed(PR, A)


def test_protected_reader_does_not_accept_broken_producer_receipt(world):
    registered(world)
    world.cycle()
    world.gh.artifacts[max(world.gh.runs)] = b"unavailable bytes"
    with pytest.raises(ValueError, match="run-unavailable"):
        world.host.verify_completed(PR, A)


def test_protected_pilot_observes_completion_without_accepting_a_rewind(world, monkeypatch, tmp_path, capsys):
    from scripts import agent_os_trusted_status_publisher as pilot
    from agent_os_execution_service.ckr6_production import autonomous_cli

    registered(world)
    world.cycle()
    run = {
        "id": 12, "run_attempt": 1, "workflow_id": 123, "head_sha": A,
        "head_branch": "ckr6-work", "event": "pull_request", "status": "completed",
        "conclusion": "failure", "path": pilot.SOURCE_PATH, "repository": {"full_name": REPO},
    }
    ready = {"number": PR, "head": {"sha": A}}
    jobs = [{
        "run_id": 12, "run_attempt": 1, "name": name,
        "conclusion": "failure" if name == "Agent OS aggregate gate" else "success",
        "steps": [{"name": step, "conclusion": "success"}
                  for step in pilot.REQUIRED_STEPS.get(name, ())],
    } for name in pilot.JOBS]
    monkeypatch.setattr(pilot, "lookup_pr", lambda *_: ready)
    monkeypatch.setattr(pilot, "_current_pr", lambda *_: ready)
    monkeypatch.setattr(pilot, "latest_attempt", lambda *_: (12, 1))
    monkeypatch.setattr(pilot, "changed_paths", lambda *_: {"src/a.py"})
    monkeypatch.setattr(pilot, "jobs_for_attempt", lambda *_: jobs)
    monkeypatch.setenv("AGENT_OS_CKR6_AUTONOMY", "enabled")

    def build(_env, *, with_status_writer, verify_status_writer):
        assert not with_status_writer
        assert verify_status_writer
        return world.host

    monkeypatch.setattr(autonomous_cli, "build_service", build)
    event = tmp_path / "run-event.json"
    event.write_text(json.dumps({"workflow_run": run}))
    args = ["--repository", REPO, "--event", str(event), "--protected-ckr6-shadow"]
    writes = list(world.gh.writes)
    assert pilot.main(args) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "shadow-verified"
    assert world.gh.writes == writes

    world.gh.head = B
    world.tick()
    world.cycle()
    world.gh.head = A
    writes = list(world.gh.writes)
    assert pilot.main(args) == 1
    assert json.loads(capsys.readouterr().out)["state"] is None
    assert world.gh.writes == writes


def test_protected_reader_rechecks_head_after_final_state_read(world, monkeypatch):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    lookup = world.host._dispatcher.read_latest_completed_receipt
    reads = 0

    def rewind_after_final_read(**kwargs):
        nonlocal reads
        record = lookup(**kwargs)
        reads += 1
        if reads == 2:
            world.gh.head = A
        return record

    monkeypatch.setattr(world.host._dispatcher, "read_latest_completed_receipt",
                        rewind_after_final_read)
    with pytest.raises(ValueError, match="approval-or-head-changed"):
        world.host.verify_completed(PR, B)
    assert reads == 2
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


@pytest.mark.parametrize("change", ["missing", "pending", "wrong-receipt", "untrusted-writer"])
def test_protected_reader_requires_current_authenticated_status(world, change):
    registered(world)
    world.cycle()
    latest = world.gh.statuses[A][0]
    if change == "missing":
        world.gh.statuses.pop(A)
    elif change == "pending":
        latest["state"] = "pending"
    elif change == "wrong-receipt":
        latest["description"] = "ckr6 receipt sha256:" + "0" * 64
    else:
        latest["creator"]["id"] = 41898282
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-aggregate-success-unconfirmed"):
        world.host.verify_completed(PR, A)
    assert world.gh.writes == writes


def test_protected_reader_rechecks_base_after_status_readback(world, monkeypatch):
    registered(world)
    world.cycle()
    pull = world.gh.pull
    read_status = world.host.read_status

    def changed_base():
        result = pull()
        result["base"]["sha"] = "f" * 40
        return result

    def read_then_change_base(*args):
        confirmed = read_status(*args)
        monkeypatch.setattr(world.gh, "pull", changed_base)
        return confirmed

    monkeypatch.setattr(world.host, "read_status", read_then_change_base)
    with pytest.raises(ValueError, match="ckr6-aggregate-approval-or-head-changed"):
        world.host.verify_completed(PR, A)


def test_protected_reader_rechecks_issue_after_status_readback(world, monkeypatch):
    registered(world)
    world.cycle()
    assert world.host.verify_completed(PR, A).head_sha == A
    read_status = world.host.read_status

    def read_then_change_issue(*args):
        confirmed = read_status(*args)
        world.gh.issue_body += "\n- [ ] Additional approval criterion\n"
        return confirmed

    monkeypatch.setattr(world.host, "read_status", read_then_change_issue)
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-aggregate-approval-or-head-changed"):
        world.host.verify_completed(PR, A)
    assert world.gh.writes == writes


def test_protected_reader_rechecks_queue_after_final_provider_read(world, monkeypatch):
    registered(world)
    world.cycle()
    queue = world.host._dispatcher
    transport = world.host._transport
    lookup = queue.read_latest_completed_receipt
    read_pull = transport.read_pull
    reads = 0
    queued = []

    def count_completed_reads(**kwargs):
        nonlocal reads
        record = lookup(**kwargs)
        reads += 1
        return record

    def read_with_concurrent_successor(pr_number):
        pull = read_pull(pr_number)
        if reads == 2 and not queued:
            # Record a successor as the final provider read returns its snapshot.
            world.gh.head = B
            queued.append(B)
            assert queue.enqueue_current(
                transport=transport, repository=REPO, pr_number=PR,
                issue_number=ISSUE, now=int(world.now[0].timestamp())) == B
        return pull

    monkeypatch.setattr(queue, "read_latest_completed_receipt", count_completed_reads)
    monkeypatch.setattr(transport, "read_pull", read_with_concurrent_successor)
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-dispatch-head-not-latest-completed"):
        world.host.verify_completed(PR, A)
    assert queued == [B]
    assert world.gh.writes == writes


def test_trusted_admission_cli_requires_latest_protected_completion(world, monkeypatch, tmp_path, capsys):
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli

    registered(world)
    world.cycle()

    def build(_env, *, with_status_writer, verify_status_writer):
        assert not with_status_writer and verify_status_writer
        return world.host

    class Reader:
        def __init__(self, *, token_provider):
            pass

        def read_head_observed_at(self, *_args):
            return _ts(T0)

        def read_issue_comments(self, repository, issue):
            assert repository == REPO
            return list(world.gh.comments) if issue == ISSUE else []

    monkeypatch.setattr(cli, "build_service", build)
    monkeypatch.setattr(gate, "PaginatedIssueCommentReader", Reader)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled"}
    event = tmp_path / "event.json"

    def candidate(pull):
        event.write_text(json.dumps({"pull_request": pull}))

    def decide():
        writes = list(world.gh.writes)
        code = cli.main(["trusted-admission", "--event", str(event)], env=env)
        result = json.loads(capsys.readouterr().out)
        assert world.gh.writes == writes
        return code, result

    first = world.gh.pull()
    candidate(first)
    assert decide() == (0, gate.GateDecision(True, gate.ADMITTED, operation="issue-start",
                                             status="not-needed").as_dict())

    candidate(dict(first, body=f"Part of #{ISSUE + 1}"))
    code, result = decide()
    assert code == 1 and result["admitted"] is False

    world.gh.head = B
    world.tick()
    world.cycle()
    candidate(world.gh.pull())
    assert decide()[0] == 0

    world.gh.head = A
    candidate(first)
    code, result = decide()
    assert code == 1 and result["admitted"] is False
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


def test_trusted_completion_cannot_override_manual_denial():
    from agent_os_execution_service import ckr6_mutation_gate as gate

    manual = gate.GateDecision(False, gate.BOUNDARY_BLOCKED)
    def unexpected(*args):
        pytest.fail("protected completion must not run after an explicit denial")

    assert gate.apply_direct_evidence(
        manual, env={"AGENT_OS_CKR6_AUTONOMY": "enabled"},
        repository=REPO, pr_number=PR, issue_number=ISSUE, head_sha=A,
        protected_completion=unexpected) == manual


# ---------------------------------------------------------------------------
# Protected CKR6 -> original Scheduler coding claim.  The FakeGitHub boundary
# makes these source-level regressions, not an installed provider canary.
# ---------------------------------------------------------------------------


def test_protected_coding_head_rechecks_original_owner_scope(world):
    approval = registered(world)
    world.cycle()
    proof, current = world.host.verify_coding_head(PR, A)
    assert current == approval
    assert proof.head_sha == A and proof.status in {"not-needed", "sufficient"}

    world.gh.head = B  # No next-head CKR6 evaluation yet.
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, A)
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, B)

    world.tick()
    world.cycle()
    assert world.host.verify_coding_head(PR, B)[0].head_sha == B
    world.authorize(approval, active=False)
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, B)


__all__ = [
    "test_registration_without_owner_record_is_rejected",
    "test_non_owner_record_cannot_authorize",
    "test_proposal_wider_than_owner_record_is_rejected",
    "test_owner_revocation_stops_the_next_head",
    "test_revocation_between_production_and_publication_blocks_result",
    "test_superseded_during_production_only_latest_head_is_accepted",
    "test_stale_prior_head_receipt_is_never_published",
    "test_rewound_or_divergent_head_after_acceptance_is_rejected",
    "test_out_of_scope_head_is_never_accepted",
    "test_protected_reader_refuses_rewind_after_newer_completion",
    "test_protected_reader_refuses_pending_and_revoked_work",
    "test_protected_reader_does_not_accept_broken_producer_receipt",
    "test_protected_pilot_observes_completion_without_accepting_a_rewind",
    "test_protected_reader_rechecks_head_after_final_state_read",
    "test_protected_reader_requires_current_authenticated_status",
    "test_protected_reader_rechecks_base_after_status_readback",
    "test_protected_reader_rechecks_issue_after_status_readback",
    "test_protected_reader_rechecks_queue_after_final_provider_read",
    "test_trusted_admission_cli_requires_latest_protected_completion",
    "test_trusted_completion_cannot_override_manual_denial",
    "test_protected_coding_head_rechecks_original_owner_scope",
]
