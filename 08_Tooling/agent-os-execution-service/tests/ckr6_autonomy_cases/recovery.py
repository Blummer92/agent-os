"""Crash and restart recovery, durable queue, and reconciliation.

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


def test_crash_after_success_before_queue_completion_recovers_once(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()

    def crash(*_args, **_kwargs):
        raise SystemExit("worker killed after success status")
    monkeypatch.setattr(DurableHeadDispatcher, "completed", crash)
    with pytest.raises(SystemExit):
        world.host.reconcile()
    monkeypatch.undo()
    assert world.gh.success_heads() == [A]
    statuses = list(world.gh.statuses[A])

    world.tick(30)
    assert world.host.reconcile()[0].state == "idle"  # lease still held
    world.tick(600)  # lease expired: restart recovery
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.gh.statuses[A] == statuses  # no duplicate/downgrading status write
    assert world.host.reconcile()[0].state == "idle"


def test_restart_with_fresh_service_objects_continues(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    # Rebuild every object from the protected volume, as after a host reboot.
    read = world.host._transport
    intake = world.host._intake
    store = ProtectedApprovalState(world.state / "approvals.db", original_is_active=intake.original_is_active)
    fresh = service_mod.Ckr6AutonomyService(
        transport=read, status_transport=world.host._status, store=store,
        dispatcher=DurableHeadDispatcher(world.state / "heads.db"), intake=intake,
        approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY, clock=world.host._clock,
        status_writer_login=WRITER, status_writer_id=WRITER_ID)
    assert fresh.reconcile()[0].state == "verified-current-head"
    assert world.gh.success_heads() == [A]


def test_missing_protected_store_is_not_an_empty_approval(world):
    registered(world)
    (world.state / "approvals.db").unlink()
    with pytest.raises(Exception, match="ckr6-protected-source-unavailable"):
        world.host.reconcile()
    assert world.gh.dispatches == []


def test_receipt_digest_binds_artifact_bytes(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run = max(world.gh.runs)
    data = zipfile.ZipFile(io.BytesIO(world.gh.artifacts[run])).read("receipt.json")
    payload = json.loads(data)["payload"]
    assert payload["head_sha"] == A and payload["producer_run_id"] == str(run)
    world.tick()
    world.host.reconcile()
    status = world.gh.statuses[A][0]["description"].removeprefix("ckr6 receipt sha256:")
    expected = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert status == expected  # the published status names exactly this artifact


def test_host_status_readback_pins_numeric_writer_id(world):
    world.gh.statuses[A] = [{
        "id": 1, "context": _CONTEXT, "state": "pending",
        "description": "ckr6 receipt sha256:" + "0" * 64,
        "creator": {"login": WRITER, "type": "Bot", "id": WRITER_ID},
    }]
    assert world.host.read_status(A, _CONTEXT, "pending", "0" * 64)
    world.gh.statuses[A][0]["creator"]["id"] = WRITER_ID + 1
    assert not world.host.read_status(A, _CONTEXT, "pending", "0" * 64)


def test_advisory_success_recovers_without_rewriting_after_cursor_interruption(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()

    def interrupt(*_args, **_kwargs):
        raise SystemExit("worker interrupted before cursor commit")

    monkeypatch.setattr(ProtectedApprovalState, "record_published_head", interrupt)
    with pytest.raises(SystemExit):
        world.host.reconcile()
    monkeypatch.undo()
    assert world.gh.success_heads() == [A]
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    observed = list(world.gh.statuses[A])

    world.tick(600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.store.snapshot(REPO, PR).latest_accepted_head == A
    assert world.gh.statuses[A] == observed


def test_cursor_remote_readback_does_not_hold_queue_writer(world, monkeypatch):
    import sqlite3

    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    record = ProtectedApprovalState.record_published_head
    acquired = []

    def checked_record(self, *args, verify_published, **kwargs):
        def readback():
            # No sleeps: another connection can briefly take the same SQLite
            # write lock that a second PR would need while provider I/O runs.
            with sqlite3.connect(world.host._dispatcher._file, timeout=0) as con:
                con.execute("BEGIN IMMEDIATE")
                acquired.append(True)
                con.rollback()
            return verify_published()

        return record(self, *args, verify_published=readback, **kwargs)

    monkeypatch.setattr(ProtectedApprovalState, "record_published_head", checked_record)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert acquired == [True]
    assert world.host.verify_completed(PR, A).head_sha == A


def test_busy_queue_at_cursor_commit_rolls_back_and_can_retry(world, monkeypatch):
    from contextlib import contextmanager
    import sqlite3

    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    queue = world.host._dispatcher
    fence = queue.cursor_fence

    @contextmanager
    def busy_fence(claim):
        with sqlite3.connect(queue._file, timeout=0) as con:
            con.execute("BEGIN IMMEDIATE")
            with fence(claim):
                yield

    monkeypatch.setattr(queue, "cursor_fence", busy_fence)
    outcome = world.host.reconcile()[0]
    assert (outcome.state, outcome.reason) == (
        "retry-pending", "ckr6-aggregate-publication-unconfirmed")
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    assert world.gh.success_heads() == [A]  # advisory only
    statuses = list(world.gh.statuses[A])
    monkeypatch.undo()
    world.tick(600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.gh.statuses[A] == statuses
    assert world.host.verify_completed(PR, A).head_sha == A


def test_versioned_dispatch_store_migrates_existing_legacy_rows(tmp_path):
    """Upgrade a real prior-schema store without re-authorizing old dispatches."""
    import sqlite3

    folder = tmp_path / "protected"
    folder.mkdir(mode=0o700)
    file = folder / "heads.db"
    with sqlite3.connect(file) as con:
        con.execute("""CREATE TABLE head_attempts(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
            head_sha TEXT NOT NULL, status TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            lease_until INTEGER NOT NULL DEFAULT 0,
            next_retry INTEGER NOT NULL DEFAULT 0,
            dispatched_until INTEGER NOT NULL DEFAULT 0,
            dispatches INTEGER NOT NULL DEFAULT 0,
            receipt BLOB,
            UNIQUE(repository, pr_number, head_sha))""")
        con.execute(
            """INSERT INTO head_attempts
               (repository, pr_number, head_sha, status, dispatched_until, dispatches)
               VALUES (?, ?, ?, 'pending', 100, 1)""",
            (REPO, PR, A),
        )
    file.chmod(0o600)
    queue = DurableHeadDispatcher(file)
    # A legacy dispatch might have been claimed before the upgrade, so it
    # remains an uncertain fenced intent rather than an "unclaimed" retry.
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-attempt-unconfirmed"):
        queue.due_stage(repository=REPO, pr_number=PR, now=200)
    with sqlite3.connect(file) as con:
        cols = [row[1] for row in con.execute("PRAGMA table_info(head_attempts)")]
        assert "producer_claim_dispatch" in cols
        assert con.execute("PRAGMA user_version").fetchone()[0] == 2
        assert con.execute(
            "SELECT producer_claim_dispatch, dispatches, dispatched_until FROM head_attempts"
        ).fetchone() == (1, 1, 100)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-prior-dispatch-unconfirmed"):
        queue.record_dispatch(
            repository=REPO, pr_number=PR, head_sha=A,
            now=200, until=300, max_dispatches=10,
        )
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-already-exists"):
        queue.bootstrap()


def test_unsupported_dispatch_store_schema_fails_closed(tmp_path):
    import sqlite3

    folder = tmp_path / "protected"
    folder.mkdir(mode=0o700)
    file = folder / "heads.db"
    with sqlite3.connect(file) as con:
        con.execute("CREATE TABLE head_attempts(seq INTEGER PRIMARY KEY, unknown TEXT)")
    file.chmod(0o600)
    queue = DurableHeadDispatcher(file)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-schema-unsupported"):
        queue.due_stage(repository=REPO, pr_number=PR, now=10)
    with sqlite3.connect(file) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 0
        assert [v[1] for v in con.execute("PRAGMA table_info(head_attempts)")] == ["seq", "unknown"]


def test_expired_unclaimed_dispatch_requires_operator_recovery_or_new_head(world):
    """Never retry a provider call of unknown acceptance on lease expiry."""
    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 1
    world.tick(3600)
    blocked = world.host.reconcile()[0]
    assert (blocked.state, blocked.reason) == (
        "blocked", "ckr6-dispatch-unclaimed-reconcile-required",
    )
    assert len(world.gh.dispatches) == 1
    # The authorized forward head fences the old one. Never revive head A.
    world.gh.head = B
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 2
    with world.host._dispatcher._connect() as con:
        rows = con.execute(
            "SELECT head_sha, status, dispatches FROM head_attempts ORDER BY seq"
        ).fetchall()
    assert rows == [(A, "superseded", 1), (B, "pending", 1)]


def test_reconcile_reports_orphaned_durable_queue_without_dispatch(world):
    # A queue row can survive a state restore while the independent approval
    # store no longer holds the original grant. Never silently skip that row.
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO,
        pr_number=PR, issue_number=ISSUE, now=now,
    )
    assert world.store.active_targets() == ()
    assert world.host._dispatcher.active_targets() == ((REPO, PR),)
    result = world.host.reconcile()
    assert len(result) == 1 and result[0].state == "blocked"
    assert world.gh.dispatches == []


def test_recovery_inventory_is_bounded_and_does_not_grant_approval(world):
    queue = world.host._dispatcher
    assert queue.active_targets() == ()
    with pytest.raises(DispatchBlocked, match="limit-invalid"):
        queue.active_targets(limit=0)


def test_expired_uncertain_dispatch_reservation_is_durable_after_restart(world):
    """Restart/lease expiry cannot authorize another producer dispatch."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO,
        pr_number=PR, issue_number=ISSUE, now=now,
    )
    world.host._dispatcher.record_dispatch(
        repository=REPO, pr_number=PR, head_sha=A,
        now=now, until=now + 30, max_dispatches=10,
    )
    world.tick(120)
    recovered = DurableHeadDispatcher(world.state / "heads.db")
    later = int(world.now[0].timestamp())
    with pytest.raises(DispatchBlocked, match="unclaimed-reconcile-required"):
        recovered.due_stage(repository=REPO, pr_number=PR, now=later)
    with pytest.raises(DispatchBlocked, match="prior-dispatch-unconfirmed"):
        recovered.record_dispatch(
            repository=REPO, pr_number=PR, head_sha=A,
            now=later, until=later + 30, max_dispatches=10,
        )
    assert world.gh.dispatches == []


def test_reconcile_paginates_orphaned_queue_targets_without_global_limit(world, monkeypatch):
    registered(world)
    queue = world.host._dispatcher
    entries = tuple((REPO, number) for number in range(20000, 20150))
    pages = {None: (entries[:100], entries[99]),
             entries[99]: (entries[100:], None)}
    monkeypatch.setattr(queue, "active_targets_page",
                        lambda *, after=None, limit=100: pages[after])
    seen = []
    monkeypatch.setattr(
        world.host, "_reconcile_target",
        lambda repository, pr, now: (
            seen.append((repository, pr)) or service_mod.ReconcileOutcome(pr, "blocked")
        ),
    )
    outcomes = world.host.reconcile()
    assert len(outcomes) == 151
    assert len(seen) == 151 and set(seen) == {(REPO, PR), *entries}
    assert world.gh.dispatches == []


def test_queue_recovery_cursor_validation_and_empty_page(world):
    queue = world.host._dispatcher
    assert queue.active_targets_page() == ((), None)
    with pytest.raises(DispatchBlocked, match="limit-invalid"):
        queue.active_targets_page(limit=0)
    with pytest.raises(DispatchBlocked, match="cursor-invalid"):
        queue.active_targets_page(after="not-a-cursor")


@pytest.mark.parametrize("source", ["approval", "dispatch"])
def test_reconcile_reports_prior_outcomes_when_inventory_page_fails(
        world, monkeypatch, capsys, source):
    from agent_os_execution_service.ckr6_production import autonomous_cli
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked

    registered(world)
    queue = world.host._dispatcher
    inventory = world.store if source == "approval" else queue
    cursor = (REPO, PR)
    error = ProtectedStateBlocked if source == "approval" else DispatchBlocked

    def fail_later_page(*, after=None):
        if after is None:
            return (cursor,), cursor
        assert after == cursor
        raise error("ckr6-internal-detail-must-not-be-emitted")

    monkeypatch.setattr(autonomous_cli, "build_service", lambda *_a, **_kw: world.host)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled"}
    with monkeypatch.context() as fault:
        fault.setattr(inventory, "active_targets_page", fail_later_page)
        exit_code = autonomous_cli.main(["reconcile"], env=env)

    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert exit_code == autonomous_cli._EXIT_BLOCKED
    assert records == [
        {"pr_number": PR, "state": "producer-dispatched", "head_sha": A, "reason": None},
        {"state": "inventory-incomplete", "reason": f"ckr6-{source}-inventory-unavailable"},
    ]
    assert len(world.gh.dispatches) == 1

    assert autonomous_cli.main(["reconcile"], env=env) == 0
    assert len(world.gh.dispatches) == 1


__all__ = [
    "test_crash_after_success_before_queue_completion_recovers_once",
    "test_restart_with_fresh_service_objects_continues",
    "test_missing_protected_store_is_not_an_empty_approval",
    "test_receipt_digest_binds_artifact_bytes",
    "test_host_status_readback_pins_numeric_writer_id",
    "test_advisory_success_recovers_without_rewriting_after_cursor_interruption",
    "test_cursor_remote_readback_does_not_hold_queue_writer",
    "test_busy_queue_at_cursor_commit_rolls_back_and_can_retry",
    "test_versioned_dispatch_store_migrates_existing_legacy_rows",
    "test_unsupported_dispatch_store_schema_fails_closed",
    "test_expired_unclaimed_dispatch_requires_operator_recovery_or_new_head",
    "test_reconcile_reports_orphaned_durable_queue_without_dispatch",
    "test_recovery_inventory_is_bounded_and_does_not_grant_approval",
    "test_expired_uncertain_dispatch_reservation_is_durable_after_restart",
    "test_reconcile_paginates_orphaned_queue_targets_without_global_limit",
    "test_queue_recovery_cursor_validation_and_empty_page",
    "test_reconcile_reports_prior_outcomes_when_inventory_page_fails",
]
