"""Offline protected publication through the real reservation and writer."""
from copy import deepcopy
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sqlite3
import urllib.error

import pytest

from scripts.agent_os_notion_lessons_write import catalog, protected_publisher as runtime, relevance_qualification
from scripts.agent_os_notion_lessons_write.live import LessonsReadback
from tests.agent_os_notion_lessons_write.test_auto_publish import BASE, KEY, POLICY, manifest
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import OfflineTransport, Reply, git, repo  # noqa: F401
from tests.agent_os_notion_lessons_write.test_learning_connection import qualification, stage
from tests.agent_os_notion_lessons_write.test_protected_journal_recovery import journal
from tests.agent_os_notion_lessons_write.test_protected_publisher_runtime import key
from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID

EVENT = key(7)


class Transport(OfflineTransport):
    """Durable local model of provider side effects, including uncertain responses."""

    def __init__(self, store, head):
        super().__init__(store, head, None, None)
        self.break_at = None
        self.visible = True
        with sqlite3.connect(store) as db:
            db.execute("CREATE TABLE posts (payload TEXT)")

    def stop(self, boundary):
        if self.break_at == boundary:
            os.kill(os.getpid(), signal.SIGKILL)

    def read(self, client, action, **payload):
        with sqlite3.connect(self.store) as db:
            existing = db.execute("SELECT payload FROM posts LIMIT 1").fetchone()
        if existing:
            self.row = json.loads(existing[0])
        if existing and self.visible and action == "query_data_source":
            return {"results": [deepcopy(self.row)], "has_more": False}
        if action == "get_page" and type(client) is LessonsReadback:
            self.stop("before-independent-readback")
        return super().read(client, action, **payload)

    def open(self, request, timeout):
        auth = request.headers.get("Authorization")
        if request.full_url.endswith("/git/refs"):
            self.stop("before-reservation")
            if auth != "Bearer test-reservation":
                raise urllib.error.HTTPError(request.full_url, 401, "denied", {}, None)
            response = super().open(request, timeout)
            self.stop("after-reservation")
            if self.fault == "malformed-reservation-reply":
                return Reply(b"{")
            return response

        assert auth == "Bearer test-writer"
        try:
            response = super().open(request, timeout)
        finally:
            with sqlite3.connect(self.store) as db:
                db.execute("INSERT INTO posts VALUES (?)", (json.dumps(self.row),))
            self.stop("during-create")
        return response

    def counts(self):
        with sqlite3.connect(self.store) as db:
            return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                         for table in ("refs", "posts"))


@pytest.fixture
def protected(monkeypatch, repo, tmp_path):
    # Keep test state outside the protected runtime's immutable checkout.
    state = tmp_path.parent / (tmp_path.name + "-state")
    state.mkdir(mode=0o700)
    log = journal(state / "staging")
    receipts = journal(state / "receipts")
    payload = stage()
    # The publisher reads its reviewed sources from the pinned commit.
    for module in (catalog, relevance_qualification):
        target = Path("scripts/agent_os_notion_lessons_write", Path(module.__file__).name)
        target.write_bytes(Path(module.__file__).read_bytes())
        git("add", str(target))
    git("commit", "-qm", "Reviewed publisher sources")
    head = git("rev-parse", "HEAD")
    transport = Transport(state / "provider.sqlite", head)
    env = {
        "AGENT_OS_LEARNING_PUBLISH_ENABLED": "true",
        "AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED": "true",
        "AGENT_OS_LEARNING_MAIN_SHA": head,
        "AGENT_OS_LEARNING_POLICY_REVISION": "policy-r1",
        "AGENT_OS_AUTO_DRAFT_SOURCE_POLICY": POLICY,
        "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID": SOURCE_ID,
        "AGENT_OS_LEARNING_RECEIPTS_DIR": str(state / "receipts"),
        "AGENT_OS_LEARNING_JOURNAL_SOCKET": str(state / "broker.sock"),
        "AGENT_OS_LEARNING_JOURNAL_UID": "1234",
        "AGENT_OS_LEARNING_RESERVATION_TOKEN": "test-reservation",
        "AGENT_OS_LEARNING_READBACK_TOKEN": "test-independent",
        "NOTION_TOKEN": "test-writer",
        "GITHUB_TOKEN": "unrelated-ci-token",
        "GITHUB_SHA": BASE,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    def init_reader(self, source_id, *, adapter_factory=None):
        self.source_id = source_id
        self._reader = type("ReaderVersion", (), {"notion_version": "2025-09-03"})()
        if adapter_factory is not None:
            assert adapter_factory().token == "test-independent"

    monkeypatch.setattr(LessonsReadback, "__init__", init_reader)
    monkeypatch.setattr(LessonsReadback, "verify_binding", lambda self: SOURCE_ID)
    monkeypatch.setattr(LessonsReadback, "_read", lambda self, *a, **kw: transport.read(self, *a, **kw))
    monkeypatch.setattr("urllib.request.build_opener", lambda *args: transport)
    monkeypatch.setattr(runtime, "JournalReader", lambda *_a, **_kw: log)
    monkeypatch.setattr(runtime, "_main_sha", lambda: head)
    monkeypatch.setattr(runtime, "_main_protected", lambda: True)
    return log, receipts, payload, transport


def providers(grant=lambda *_: True):
    """The protected supervisor's authenticated providers, all current by default."""
    return dict(policy_is_current=lambda *_: True,
                read_novel_qualification=qualification,
                novel_policy_is_current=lambda *_: True, novel_grant_is_current=grant)


def publish(grant=lambda *_: True):
    return runtime.run_protected_publisher(**providers(grant))


def test_content_already_enrolled_for_the_owner_lane_is_never_created_here(protected):
    """One route per lesson: a manifest entry is published by the owner's push lane."""
    log, receipts, payload, transport = protected
    payload["outcome"]["lesson_proposal"]["catalog_entry_draft"]["properties"] = dict(
        catalog.entry_for(KEY)["properties"])
    log.stage_learning_once(EVENT, payload)
    assert publish() == "learning-publication-unconfirmed"
    assert transport.counts() == (0, 0)
    assert receipts.read_staged_learning(EVENT) is None


def test_protected_reservation_uses_pinned_sha_and_dedicated_token(protected):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    assert publish() == "learning-recovery-scan-complete"
    receipt = receipts.read_staged_learning(EVENT)
    assert receipt["runtime_head"] == transport.head
    assert not receipt["publication_authorized"] and not receipt["activation_authorized"]
    assert len(transport.gets) == 2
    assert publish() == "learning-recovery-scan-complete"
    assert transport.counts() == (1, 1)


@pytest.mark.parametrize("fault, expected_refs, expected_posts", [
    ("missing", 0, 0),
    ("bad-token", 0, 0),
    ("stale", 0, 0),
    ("revoked", 1, 0),
    ("reservation-interrupted", 1, 0),
    ("reservation-wrong-sha", 1, 0),
    ("malformed-reservation-reply", 1, 0),
    ("notion-interrupted", 1, 1),
    ("independent-content", 1, 1),
])
def test_fault_does_not_commit_receipt_or_replay_uncertain_post(
        protected, monkeypatch, fault, expected_refs, expected_posts):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    grant = lambda *_: True
    if fault == "missing":
        monkeypatch.delenv("AGENT_OS_LEARNING_RESERVATION_TOKEN")
    elif fault == "bad-token":
        monkeypatch.setenv("AGENT_OS_LEARNING_RESERVATION_TOKEN", "wrong")
    elif fault == "stale":
        monkeypatch.setattr(runtime, "_main_sha", lambda: BASE)
    elif fault == "revoked":
        grant = lambda *_: transport.counts()[0] == 0
    else:
        transport.fault = fault
    if fault == "notion-interrupted":
        transport.visible = False
    assert publish(grant) in ("learning-publication-unconfirmed", "learning-publication-blocked",
                             "learning-reservation-credential-unavailable")
    assert receipts.read_staged_learning(EVENT) is None
    assert transport.counts() == (expected_refs, expected_posts)
    if expected_refs:
        transport.fault = None
        transport.visible = False
        assert publish() == "learning-publication-unconfirmed"
        assert transport.counts() == (expected_refs, expected_posts)
        assert receipts.read_staged_learning(EVENT) is None
        if expected_posts:
            transport.visible = True
            assert publish() == "learning-recovery-scan-complete"
            assert receipts.read_staged_learning(EVENT) is not None
            assert transport.counts() == (1, 1)


def hard_exit(process):
    process.join(10)
    assert process.exitcode == -signal.SIGKILL


@pytest.mark.parametrize("point, counts, receipt_before, receipt_after", [
    ("before-staging", (0, 0), False, True),
    ("after-staging", (0, 0), False, True),
    ("during-pagination", (0, 0), False, True),
    ("before-reservation", (0, 0), False, True),
    ("after-reservation", (1, 0), False, False),
    ("during-create", (1, 1), False, True),
    ("after-uncertain-response", (1, 1), False, True),
    ("before-independent-readback", (1, 1), False, True),
    ("after-readback-before-receipt", (1, 1), False, True),
    ("after-receipt", (1, 1), True, True),
    ("during-restart", (0, 0), False, True),
])
def test_hard_crash_preserves_at_most_once(
        protected, point, counts, receipt_before, receipt_after):
    log, receipts, payload, transport = protected

    def child():
        real_page = log.staged_learning_page
        real_writer = runtime._receipt_writer

        def interrupted_page(after=None):
            result = real_page(after)
            transport.stop("during-pagination")
            return result

        def interrupted_writer(journal):
            write = real_writer(journal)

            def record(event_key, receipt):
                transport.stop("after-readback-before-receipt")
                result = write(event_key, receipt)
                transport.stop("after-receipt")
                return result

            return record

        runtime._receipt_writer = interrupted_writer
        log.staged_learning_page = interrupted_page
        transport.break_at = point
        if point == "after-uncertain-response":
            transport.fault = "notion-interrupted"
            transport.visible = False
        transport.stop("before-staging")
        if point == "during-restart":
            def stop_during_cursor_load(directory):
                os.kill(os.getpid(), signal.SIGKILL)
            runtime._read_cursor = stop_during_cursor_load
        log.stage_learning_once(EVENT, payload)
        transport.stop("after-staging")
        publish()
        transport.stop("after-uncertain-response")

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    hard_exit(process)
    assert transport.counts() == counts
    assert (receipts.read_staged_learning(EVENT) is not None) is receipt_before
    if point == "before-staging":
        assert log.read_staged_learning(EVENT) is None
        log.stage_learning_once(EVENT, payload)
    assert publish() == ("learning-recovery-scan-complete" if receipt_after
                         else "learning-publication-unconfirmed")
    assert (receipts.read_staged_learning(EVENT) is not None) is receipt_after
    expected_posts = int(receipt_after)
    assert transport.counts() == (1, expected_posts)
    assert publish() == ("learning-recovery-scan-complete" if receipt_after
                         else "learning-publication-unconfirmed")
    assert transport.counts() == (1, expected_posts)


def test_overlapping_publishers_share_one_reservation(protected):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    ctx = multiprocessing.get_context("fork")
    reserving = ctx.Event()
    resume = ctx.Event()

    def hold(boundary):
        if boundary == "before-reservation":
            reserving.set()
            assert resume.wait(10)

    transport.stop = hold
    running = ctx.Process(target=publish)
    running.start()
    try:
        assert reserving.wait(10)
        assert publish() == "learning-publication-unconfirmed"
        assert transport.counts() == (0, 0)
    finally:
        resume.set()
        running.join(10)
        if running.is_alive():
            running.kill()
            running.join()
    assert running.exitcode == 0
    assert transport.counts() == (1, 1)
    assert receipts.read_staged_learning(EVENT) is not None


def test_scan_status_and_late_arrivals_across_restarts(protected, monkeypatch):
    log, receipts, payload, transport = protected
    for n in range(1, 130):
        log.stage_learning_once(key(n), payload)
    visited = []

    def recover(config, event_key, **ports):
        visited.append(event_key)
        return ("learning-publication-unconfirmed" if event_key == key(1)
                else "learning-existing-lesson-verified")

    monkeypatch.setattr(runtime, "consume_protected_novel_event", recover)
    assert publish() == "learning-publication-unconfirmed"
    assert visited == [key(n) for n in range(1, 129)]
    log.stage_learning_once(key(0), payload)
    assert publish() == "learning-publication-unconfirmed"
    assert visited[-1] == key(129)
    assert publish() == "learning-publication-unconfirmed"
    assert visited[129] == key(0)
    assert transport.counts() == (0, 0)


def test_recovery_deadline_checkpoints_attempted_prefix(monkeypatch, protected):
    """Two-record page: the deadline must leave the second event pending."""
    log, receipts, payload, transport = protected
    first = key(7)
    second = key(8)
    log.stage_learning_once(first, payload)
    log.stage_learning_once(second, payload)
    ticks = iter((0.0, 1.0, 100.0))
    monkeypatch.setattr(runtime.time, "monotonic", lambda: next(ticks))
    assert publish() == "learning-recovery-window-complete"
    cursor, unresolved = runtime._read_cursor(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"])
    assert cursor == first
    assert unresolved is False
    assert receipts.read_staged_learning(second) is None


def test_deadline_exhausted_during_paging_does_not_start_first_event(
        monkeypatch, protected):
    """Time spent listing counts toward the budget, and a stall is reported.

    The fake clock only moves while the broker lists, so this fails if the
    deadline is taken after paging instead of before it.
    """
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    visited = []
    monkeypatch.setattr(
        runtime, "consume_protected_novel_event",
        lambda config, event_key, **ports: visited.append(event_key)
        or "learning-existing-lesson-verified",
    )
    clock = [0.0]
    real_page = log.staged_learning_page

    def slow_page(*args, **kwargs):
        clock[0] += runtime._PAGE_BUDGET_SECONDS + 1
        return real_page(*args, **kwargs)

    monkeypatch.setattr(log, "staged_learning_page", slow_page)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    # Every wake whose listing alone uses the budget is a visible stall,
    # never a completed window, and never moves the cursor.
    for _ in range(3):
        assert publish() == "learning-recovery-budget-exhausted"
    assert visited == []
    assert runtime._read_cursor(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"]) == (None, False)
    assert transport.counts() == (0, 0)

    # A subsequent wake with a fast listing still attempts the intact key.
    monkeypatch.setattr(log, "staged_learning_page", real_page)
    assert publish() == "learning-recovery-scan-complete"
    assert visited == [EVENT]
    assert transport.counts() == (0, 0)


@pytest.mark.parametrize("entry_kind", ["symlink", "dangling_symlink", "directory", "fifo"])
def test_nonregular_journal_entry_does_not_stall_other_events(
        monkeypatch, protected, tmp_path, entry_kind):
    """One damaged journal entry stays unresolved; the other events still run."""
    log, receipts, payload, transport = protected
    seen = []
    real = runtime.consume_protected_novel_event

    def spy(config, event_key, **ports):
        result = real(config, event_key, **ports)
        seen.append((event_key, result))
        return result

    monkeypatch.setattr(runtime, "consume_protected_novel_event", spy)
    for n in (1, 3):
        log.stage_learning_once(key(n), payload)
    damaged = os.path.join(log._dir, "learning-" + key(2).split(":")[1] + ".json")
    if entry_kind == "symlink":
        os.symlink(os.path.join(log._dir, "learning-" + key(1).split(":")[1] + ".json"), damaged)
    elif entry_kind == "dangling_symlink":
        os.symlink(str(tmp_path / "not-present"), damaged)
    elif entry_kind == "directory":
        os.mkdir(damaged)
    else:
        os.mkfifo(damaged)

    assert publish() == "learning-publication-unconfirmed"
    # The damaged entry never reaches either consumer; both intact ones do.
    assert [k for k, _ in seen] == [key(1), key(3)]
    assert receipts.read_staged_learning(key(1)) is not None
    assert receipts.read_staged_learning(key(2)) is None
    # Visible on every sweep until the journal owner removes it.
    assert publish() == "learning-publication-unconfirmed"
    assert [k for k, _ in seen if k == key(2)] == []

    if entry_kind == "directory":
        os.rmdir(damaged)
    else:
        os.unlink(damaged)
    assert publish() == "learning-recovery-scan-complete"


def test_missing_dedicated_reservation_does_not_use_valid_ambient_ci_token(
        protected, monkeypatch):
    """Even valid ambient GitHub credentials cannot replace the protected pair."""
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setenv("GITHUB_TOKEN", "test-reservation")
    monkeypatch.setenv("GITHUB_SHA", transport.head)
    monkeypatch.delenv("AGENT_OS_LEARNING_RESERVATION_TOKEN")
    assert publish() == "learning-reservation-credential-unavailable"
    assert transport.counts() == (0, 0)
    assert receipts.read_staged_learning(EVENT) is None

    # Restore protected credentials but poison ambient values. The pinned
    # verified SHA and dedicated token still authorize the one create.
    monkeypatch.setenv("AGENT_OS_LEARNING_RESERVATION_TOKEN", "test-reservation")
    monkeypatch.setenv("GITHUB_TOKEN", "unrelated-ci-token")
    monkeypatch.setenv("GITHUB_SHA", BASE)
    assert publish() == "learning-recovery-scan-complete"
    assert transport.counts() == (1, 1)
    assert receipts.read_staged_learning(EVENT) is not None


def test_malformed_record_does_not_starve_later_events(monkeypatch, protected):
    """A poisoned middle record stays unresolved and visible; later keys still run."""
    log, receipts, payload, transport = protected
    seen = []
    real = runtime.consume_protected_novel_event

    def spy(config, event_key, **ports):
        result = real(config, event_key, **ports)
        seen.append((event_key, result))
        return result

    monkeypatch.setattr(runtime, "consume_protected_novel_event", spy)
    for n in (1, 2, 3):
        log.stage_learning_once(key(n), payload)
    slot = os.path.join(log._dir, "learning-" + key(2).split(":")[1] + ".json")
    original = open(slot, "rb").read()
    open(slot, "wb").write(b"{not json")

    assert publish() == "learning-publication-unconfirmed"
    # The routing precheck now rejects a malformed private record *before*
    # invoking either writer; the original event remains unresolved.
    assert [k for k, _ in seen] == [key(1), key(3)]
    assert key(2) not in dict(seen)
    assert dict(seen)[key(3)] != "learning-publication-unconfirmed"
    assert transport.counts() == (1, 1)  # only the intact first event created

    open(slot, "wb").write(original)  # operator repairs the record
    assert publish() == "learning-recovery-scan-complete"
    assert receipts.read_staged_learning(key(2)) is not None
    assert transport.counts()[1] <= 3


@pytest.mark.parametrize("hang_at, counts, receipt_after", [
    ("after-reservation", (1, 0), False),
    ("during-create", (1, 1), True),
    ("before-independent-readback", (1, 1), True),
])
def test_simulated_hard_watchdog_kills_hung_call_without_post_replay(
        protected, hang_at, counts, receipt_after):
    """SIMULATION of a supervisor hard deadline; no deployed supervision is claimed.

    The cooperative budget cannot interrupt an in-flight call. An external
    deadline SIGKILLs the hung publisher; recovery must treat the call as
    uncertain and never blindly repeat the POST.
    """
    import time

    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    real_stop = transport.stop

    def child():
        def hang(boundary):
            if boundary == hang_at:
                time.sleep(3600)
            real_stop(boundary)

        transport.stop = hang
        publish()

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    process.join(2.0)  # the simulated hard deadline
    assert process.is_alive(), "the call must still be in flight at the deadline"
    assert transport.counts() == counts  # side effects up to the hang point only
    # An overlapping wake cannot start a second create while the first is hung.
    assert publish() == "learning-publication-unconfirmed"
    assert transport.counts() == counts
    os.kill(process.pid, signal.SIGKILL)
    process.join(10)
    assert process.exitcode == -signal.SIGKILL
    assert receipts.read_staged_learning(EVENT) is None
    # Restart: the lock died with the process; the reservation stays consumed.
    assert publish() == ("learning-recovery-scan-complete" if receipt_after
                         else "learning-publication-unconfirmed")
    assert transport.counts() == (1, counts[1])
    assert (receipts.read_staged_learning(EVENT) is not None) is receipt_after


def test_novel_event_uses_existing_protected_recovery_when_enabled(protected, monkeypatch):
    """One original journal, one publisher, no second Notion writer or workflow."""
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setenv("AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED", "true")
    monkeypatch.setattr(runtime, "_manifest", lambda _: {})
    calls = []
    monkeypatch.setattr(
        runtime, "consume_protected_novel_event",
        lambda config, key, **ports: (
            calls.append((key, ports)),
            "learning-publication-verified",
        )[1],
    )
    output = runtime.run_protected_publisher(
        policy_is_current=lambda *_: True,
        read_novel_qualification=lambda *_: object(),
        novel_policy_is_current=lambda *_: True,
        novel_grant_is_current=lambda *_: True,
    )
    assert output == "learning-recovery-scan-complete"
    assert len(calls) == 1 and calls[0][0] == EVENT
    assert callable(calls[0][1]["client_factory"])
    assert callable(calls[0][1]["read_protected_sources"])
    assert transport.counts() == (0, 0)


def test_novel_path_disabled_or_missing_authenticated_provider_refuses(protected, monkeypatch):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setattr(runtime, "_manifest", lambda _: {})
    monkeypatch.setattr(
        runtime, "consume_protected_novel_event",
        lambda *_a, **_kw: pytest.fail("novel path must remain disabled"),
    )
    monkeypatch.delenv("AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED")
    assert publish() == "learning-publication-unconfirmed"
    monkeypatch.setenv("AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED", "true")
    for provider in ("read_novel_qualification", "novel_policy_is_current", "novel_grant_is_current"):
        assert runtime.run_protected_publisher(
            **{**providers(), provider: None}) == "learning-publication-blocked"
    assert transport.counts() == (0, 0)


def test_reviewed_uncertainty_never_falls_back_to_novel_create(protected, monkeypatch):
    """Enrolled content stays with the owner's lane even if that lane left no receipt."""
    from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest

    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    digest = reviewed_entry_digest(payload["outcome"]["lesson_proposal"]["catalog_entry_draft"])
    monkeypatch.setattr(runtime, "_manifest", lambda _: {"reviewed-key": digest})
    monkeypatch.setattr(
        runtime, "consume_protected_novel_event",
        lambda *_a, **_kw: pytest.fail("reviewed uncertainty must never issue a new POST"),
    )
    assert publish() == "learning-publication-unconfirmed"
    assert transport.counts() == (0, 0)


def test_visible_page_after_lost_post_response_is_not_a_confirmed_publication(protected):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    transport.fault = "notion-interrupted"
    assert transport.visible
    assert publish() == "learning-publication-unconfirmed"
    assert receipts.read_staged_learning(EVENT) is None
    assert transport.counts() == (1, 1)

    transport.fault = None
    assert publish() == "learning-recovery-scan-complete"
    receipt = receipts.read_staged_learning(EVENT)
    assert receipt["publication_disposition"] == "reconciled-existing"
    assert receipt["write_attempts"] == 0 and not receipt["write_causality_established"]
    assert transport.counts() == (1, 1)


def test_novel_route_refuses_changed_selected_journal_record(protected, monkeypatch):
    """The consumer rechecks the admission snapshot before any client exists."""
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    monkeypatch.setenv("AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED", "true")
    monkeypatch.setattr(runtime, "_manifest", lambda _: {})
    original_read = log.read_staged_learning
    calls = []

    def changed_between_reads(event_key):
        current = original_read(event_key)
        calls.append(event_key)
        if event_key == EVENT and len(calls) >= 2 and current is not None:
            current = deepcopy(current)
            current["pr_number"] += 1
        return current

    monkeypatch.setattr(log, "read_staged_learning", changed_between_reads)
    seen = []

    def novel_consumer(config, key, **ports):
        # The consumer's first private re-read is already rejected. A real
        # consumer refuses the event before constructing a privileged client.
        seen.append(ports["read_staged"](key))
        return "learning-publication-unconfirmed"

    monkeypatch.setattr(runtime, "consume_protected_novel_event", novel_consumer)
    result = runtime.run_protected_publisher(
        policy_is_current=lambda *_: True,
        read_novel_qualification=lambda *_: object(),
        novel_policy_is_current=lambda *_: True,
        novel_grant_is_current=lambda *_: True,
    )
    assert result == "learning-publication-unconfirmed"
    assert seen == [None]
    assert transport.counts() == (0, 0)


@pytest.mark.parametrize(("outcome", "expected"), [
    ({"status": "non-reusable", "lesson_proposal": None}, "learning-recovery-scan-complete"),
    ({"status": "insufficient-evidence", "lesson_proposal": None}, "learning-publication-unconfirmed"),
    ({"status": "non-reusable", "lesson_proposal": {}}, "learning-publication-unconfirmed"),
])
def test_recovery_settles_only_explicit_no_lesson_outcomes(protected, outcome, expected):
    log, receipts, payload, transport = protected
    # A stale informational label is neither authorization nor a terminal verdict.
    log.stage_learning_once(EVENT, {**payload, "outcome": outcome, "decision": {"label": "no-lesson-warranted"}})
    assert publish() == expected
    assert publish() == expected
    assert transport.counts() == (0, 0)
    assert receipts.read_staged_learning(EVENT) is None
