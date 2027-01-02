"""Durable TaskRequestJournal: atomic claims, persistence, concurrency, crash safety."""
from __future__ import annotations

import fcntl
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import textwrap
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

BODY = '/agent-os ckr6 {"issue_number":4026,"operation":"issue-start"}'


def journal(tmp_path: Path, task: str = "task-1") -> FileTaskRequestJournal:
    return FileTaskRequestJournal(str(tmp_path / "j"), task_id=task)


def test_claim_winner_then_known_id_after_record_and_restart(tmp_path):
    j = journal(tmp_path)
    assert j.claim(4026, BODY) == 0
    assert j.claim(4026, BODY) is None  # pending: in flight, uncertain
    j.record(4026, BODY, 77)
    j.record(4026, BODY, 77)  # idempotent
    restarted = journal(tmp_path, "task-1")  # a new process/instance sees durable state
    assert restarted.claim(4026, BODY) == 77
    assert restarted.state(4026, BODY) == "recorded"


def test_record_refuses_conflicting_id_and_record_without_claim(tmp_path):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable, match="journal-record-without-claim"):
        j.record(4026, BODY, 1)
    assert j.claim(4026, BODY) == 0
    j.record(4026, BODY, 5)
    with pytest.raises(JournalUnavailable, match="journal-record-conflict"):
        j.record(4026, BODY, 6)


def test_pending_claim_never_expires_into_a_new_write(tmp_path):
    t = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    j = FileTaskRequestJournal(str(tmp_path / "j"), task_id="t", clock=lambda: t[0])
    assert j.claim(4026, BODY) == 0
    t[0] += timedelta(days=365)
    assert j.claim(4026, BODY) is None
    assert FileTaskRequestJournal(str(tmp_path / "j"), task_id="other", clock=lambda: t[0]).claim(4026, BODY) is None


def test_distinct_bodies_and_issues_are_independent(tmp_path):
    j = journal(tmp_path)
    assert j.claim(4026, BODY) == 0
    assert j.claim(4026, BODY + " ") == 0
    assert j.claim(4027, BODY) == 0


def test_journal_never_stores_request_text(tmp_path):
    j = journal(tmp_path)
    j.claim(4026, BODY)
    for path in (tmp_path / "j").iterdir():
        assert "agent-os ckr6" not in path.read_text(errors="ignore")


def test_corrupt_or_tampered_entry_is_uncertain_stop(tmp_path):
    j = journal(tmp_path)
    j.claim(4026, BODY)
    j.record(4026, BODY, 9)
    (entry,) = [p for p in (tmp_path / "j").iterdir() if p.suffix == ".json"]
    entry.write_text("{not json")
    assert j.claim(4026, BODY) is None
    entry.write_text(json.dumps({"version": 1, "key": entry.stem, "state": "recorded", "comment_id": True}))
    assert j.claim(4026, BODY) is None
    assert j.state(4026, BODY) == "corrupt"


def test_untrusted_directory_is_refused(tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)
    with pytest.raises(JournalUnavailable, match="journal-dir-untrusted"):
        FileTaskRequestJournal(str(loose), task_id="t")
    target = tmp_path / "real"
    target.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(target)
    with pytest.raises(JournalUnavailable, match="journal-dir-untrusted"):
        FileTaskRequestJournal(str(tmp_path / "link"), task_id="t")


def test_concurrent_threads_produce_exactly_one_winner(tmp_path):
    results, barrier = [], threading.Barrier(16)

    def worker(i):
        j = journal(tmp_path, f"task-{i}")
        barrier.wait()
        results.append(j.claim(4026, BODY))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results, key=lambda r: (r is None, r)) == [0] + [None] * 15


def _claim_in_process(directory: str, barrier, queue) -> None:
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal as J
    journal = J(directory, task_id=f"p{os.getpid()}")
    barrier.wait(timeout=30)
    queue.put(journal.claim(4026, BODY))


def test_concurrent_processes_produce_exactly_one_winner(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    directory = str(tmp_path / "j")
    FileTaskRequestJournal(directory, task_id="init")
    barrier = ctx.Barrier(6)
    procs = [ctx.Process(target=_claim_in_process, args=(directory, barrier, queue))
             for _ in range(6)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    got = [queue.get(timeout=10) for _ in procs]
    assert got.count(0) == 1 and got.count(None) == 5


def test_journal_holds_kernel_lock_through_critical_section(tmp_path):
    j = journal(tmp_path)
    assert j.state(4026, BODY) == "absent"
    with (tmp_path / "j" / ".journal.lock").open("rb") as other:
        with j._locked():
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


CRASH_SCRIPT = textwrap.dedent("""
    import os, sys
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
    directory, stage, posts = sys.argv[1], sys.argv[2], sys.argv[3]
    j = FileTaskRequestJournal(directory, task_id="crash")
    won = j.claim(4026, sys.argv[4])
    if won != 0:
        print("claim", won); sys.exit(3)
    if stage == "after-claim":
        os._exit(9)                        # killed before posting
    with open(posts, "a") as fh:           # the one GitHub POST
        fh.write("post\\n"); fh.flush(); os.fsync(fh.fileno())
    if stage == "after-post":
        os._exit(9)                        # killed between post and record
    j.record(4026, sys.argv[4], 4242)
    if stage == "after-record":
        os._exit(9)
""")


@pytest.mark.parametrize("stage", ["after-claim", "after-post", "after-record"])
def test_kill_between_claim_post_record_then_restart_never_duplicates_a_post(tmp_path, stage):
    directory, posts = str(tmp_path / "j"), tmp_path / "posts.log"
    script = tmp_path / "crash.py"
    script.write_text(CRASH_SCRIPT)
    source_root = Path(__file__).resolve().parents[1] / "src"
    pythonpath = os.pathsep.join(filter(None, (str(source_root), os.environ.get("PYTHONPATH"))))
    proc = subprocess.run([sys.executable, str(script), directory, stage, str(posts), BODY],
                          capture_output=True, text=True, env={**os.environ, "PYTHONPATH": pythonpath})
    assert proc.returncode == 9, proc.stderr
    before = posts.read_text().count("post") if posts.exists() else 0
    restarted = FileTaskRequestJournal(directory, task_id="crash")  # restart
    outcome = restarted.claim(4026, BODY)
    if stage == "after-record":
        assert outcome == 4242      # known request: resume, never post
    else:
        assert outcome is None      # uncertain: STOP, never a new write
    after = posts.read_text().count("post") if posts.exists() else 0
    assert after == before and before == (0 if stage == "after-claim" else 1)


def _trusted(comment):
    return comment.get("user", {}).get("id") == 32861845


def test_reconcile_adopts_exactly_one_existing_request_and_never_posts(tmp_path):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    j = FileTaskRequestJournal(str(tmp_path / "j"), task_id="t", clock=lambda: now)
    assert j.claim(4026, BODY) == 0
    created = now.isoformat()
    owner = {"login": "Blummer92", "id": 32861845}
    comments = [{"id": 11, "body": "other", "user": owner, "created_at": created},
                {"id": 12, "body": BODY, "user": {"login": "x", "id": 1}, "created_at": created}]
    assert j.reconcile(4026, BODY, comments, is_trusted_request=_trusted, max_clock_skew_seconds=120) is None
    assert j.claim(4026, BODY) is None
    dup = comments + [{"id": 13, "body": BODY, "user": owner, "created_at": created},
                      {"id": 14, "body": BODY, "user": owner, "created_at": created}]
    assert j.reconcile(4026, BODY, dup, is_trusted_request=_trusted, max_clock_skew_seconds=120) is None
    old = comments + [{"id": 15, "body": BODY, "user": owner, "created_at": "2000-01-01T00:00:00Z"}]
    assert j.reconcile(4026, BODY, old, is_trusted_request=_trusted, max_clock_skew_seconds=120) is None
    one = comments + [{"id": 13, "body": BODY, "user": owner, "created_at": created}]
    assert j.reconcile(4026, BODY, one, is_trusted_request=_trusted, max_clock_skew_seconds=120) == 13
    assert j.claim(4026, BODY) == 13


TRAILER = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_"


@pytest.mark.parametrize("stored,adopted", [
    (BODY + TRAILER, 13), (BODY + TRAILER + "\n", 13), (BODY + "\nmore", None),
    (BODY + TRAILER + "\nmore", None), (TRAILER + BODY, None), (None, None),
])
def test_reconcile_accepts_only_the_documented_host_trailer(tmp_path, stored, adopted):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    j = FileTaskRequestJournal(str(tmp_path / "j"), task_id="t", clock=lambda: now)
    assert j.claim(4026, BODY) == 0
    comments = [{"id": 13, "body": stored, "user": {"login": "Blummer92", "id": 32861845},
                 "created_at": now.isoformat()}]
    assert j.reconcile(4026, BODY, comments, is_trusted_request=_trusted,
                       max_clock_skew_seconds=120) == adopted


def test_entry_is_opened_nonblocking_and_checked_before_read(tmp_path, monkeypatch):
    from types import SimpleNamespace

    j = journal(tmp_path)
    assert j.claim(4026, BODY) == 0
    real_open, real_fstat, real_read = os.open, os.fstat, os.read
    entry_fds = set()

    def checked_open(path, flags, *args, **kwargs):
        is_entry = str(path).endswith(".json")
        if is_entry:
            assert flags & os.O_NONBLOCK and flags & os.O_NOFOLLOW
        fd = real_open(path, flags, *args, **kwargs)
        if is_entry:
            entry_fds.add(fd)
        return fd

    def rejected_descriptor(fd):
        if fd in entry_fds:
            return SimpleNamespace(st_mode=stat.S_IFDIR)
        return real_fstat(fd)

    def unexpected_entry_read(fd, size):
        assert fd not in entry_fds, "untrusted descriptor must not be read"
        return real_read(fd, size)

    monkeypatch.setattr(os, "open", checked_open)
    monkeypatch.setattr(os, "fstat", rejected_descriptor)
    monkeypatch.setattr(os, "read", unexpected_entry_read)
    assert j.state(4026, BODY) == "corrupt"
    assert entry_fds
    for fd in entry_fds:
        with pytest.raises(OSError):
            real_fstat(fd)


@pytest.mark.parametrize(("claim_offset", "comment_offset", "expected"), [
    (0, -120, 17),
    (0, 120, 17),
    (0, 121, None),
    (121, 120, None),
])
def test_recovery_obeys_the_inclusive_clock_window(tmp_path, claim_offset, comment_offset, expected):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    time = [now + timedelta(seconds=claim_offset)]
    j = FileTaskRequestJournal(str(tmp_path / "j"), task_id="t", clock=lambda: time[0])
    assert j.claim(4026, BODY) == 0
    entry, = (tmp_path / "j").glob("*.json")
    before = entry.read_bytes()
    time[0] = now
    comment = {
        "id": 17, "body": BODY, "user": {"id": 32861845},
        "created_at": (now + timedelta(seconds=comment_offset)).isoformat(),
    }
    assert j.reconcile(4026, BODY, [comment], is_trusted_request=_trusted,
                       max_clock_skew_seconds=120) == expected
    assert j.claim(4026, BODY) == expected
    if expected is None:
        assert j.state(4026, BODY) == "pending"
        assert entry.read_bytes() == before


def test_short_journal_writes_persist_the_complete_claim(tmp_path, monkeypatch):
    j = journal(tmp_path)
    real_write = os.write
    with monkeypatch.context() as patched:
        patched.setattr(os, "write", lambda fd, data: real_write(fd, data[:13]))
        assert j.claim(4026, BODY) == 0
    assert j.state(4026, BODY) == "pending"
    assert journal(tmp_path).claim(4026, BODY) is None


def test_learning_staging_reconciles_uncertain_local_ack(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

    slot = "ckr6-learning-v1:" + "a" * 64
    record = {"publication_authorized": False, "activation_authorized": False,
              "outcome": {"status": "reusable-new"}}
    writer = FileTaskRequestJournal(str(tmp_path), task_id="first")

    def failed_sync():
        raise OSError("directory sync unavailable")

    monkeypatch.setattr(writer, "_sync_directory", failed_sync)
    with pytest.raises(OSError):
        writer.stage_learning_once(slot, record)
    restarted = FileTaskRequestJournal(str(tmp_path), task_id="second")
    assert restarted.stage_learning_once(slot, record) is False
    assert restarted.read_staged_learning(slot) == record
    with pytest.raises(JournalUnavailable, match="learning-stage-conflict"):
        restarted.stage_learning_once(slot, {**record, "outcome": {}})
    with pytest.raises(JournalUnavailable, match="learning-stage-payload-invalid"):
        restarted.stage_learning_once(slot, {**record, "activation_authorized": True})


def _stage_learning_in_process(directory: str, barrier, queue) -> None:
    journal = FileTaskRequestJournal(directory, task_id="worker")
    barrier.wait(timeout=30)
    queue.put(journal.stage_learning_once(
        "ckr6-learning-v1:" + "1" * 64,
        {"publication_authorized": False, "activation_authorized": False},
    ))


def test_independent_processes_stage_the_same_event_once(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    barrier = ctx.Barrier(4)
    procs = [ctx.Process(target=_stage_learning_in_process, args=(str(tmp_path), barrier, queue))
             for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    assert sorted(queue.get(timeout=10) for _ in procs) == [False, False, False, True]


def test_learning_replay_requires_exact_json_types_and_rejects_noncanonical_disk_state(tmp_path):
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

    digest = "b" * 64
    key = "ckr6-learning-v1:" + digest
    journal = FileTaskRequestJournal(str(tmp_path), task_id="test")
    payload = {"publication_authorized": False, "activation_authorized": False,
               "outcome": {"check_passed": True}}
    assert journal.stage_learning_once(key, payload)
    with pytest.raises(JournalUnavailable, match="learning-stage-conflict"):
        journal.stage_learning_once(key, {**payload, "outcome": {"check_passed": 1}})
    file = tmp_path / ("learning-" + digest + ".json")
    original = file.read_bytes()
    file.write_bytes(original.replace(b'"check_passed":true', b'"check_passed":true,"check_passed":true'))
    assert file.read_bytes() != original
    with pytest.raises(JournalUnavailable, match="journal-entry-corrupt"):
        journal.read_staged_learning(key)
    with pytest.raises(JournalUnavailable, match="journal-entry-corrupt"):
        journal.stage_learning_once(key, payload)


def test_learning_discovery_after_restart_does_not_need_a_replayed_task(tmp_path):
    directory = str(tmp_path / "learning")
    journal = FileTaskRequestJournal(directory, task_id="first")
    a, b = ("ckr6-learning-v1:" + ch * 64 for ch in ("a", "b"))
    payload = {"publication_authorized": False, "activation_authorized": False}
    assert journal.stage_learning_once(b, payload)
    assert journal.stage_learning_once(a, payload)
    (Path(directory) / (".learning-" + "c" * 64 + ".aborted.tmp")).write_text("incomplete")
    reopened = FileTaskRequestJournal(directory, task_id="recovery")
    assert reopened.staged_learning_keys() == (a, b)
    assert reopened.read_staged_learning(a) == payload
    assert reopened.read_staged_learning(b) == payload


def test_learning_discovery_refuses_matching_symlink(tmp_path):
    journal = FileTaskRequestJournal(str(tmp_path), task_id="recovery")
    (tmp_path / ("learning-" + "a" * 64 + ".json")).symlink_to(tmp_path / "missing.json")
    with pytest.raises(JournalUnavailable, match="learning-stage-corrupt"):
        journal.staged_learning_keys()


def test_learning_discovery_cap_ignores_non_learning_journal_entries(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import journal as journal_module

    journal = FileTaskRequestJournal(str(tmp_path), task_id="recovery")
    key = "ckr6-learning-v1:" + "a" * 64
    payload = {"publication_authorized": False, "activation_authorized": False}
    for i in range(3):
        (tmp_path / f"ordinary-task-{i}.json").touch()
    assert journal.stage_learning_once(key, payload)
    monkeypatch.setattr(journal_module, "_MAX_LEARNING_DISCOVERY_ENTRIES", 1)
    assert journal.staged_learning_keys() == (key,)
    assert journal.read_staged_learning(key) == payload


def test_learning_discovery_refuses_a_truncated_snapshot(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import journal as journal_module

    journal = FileTaskRequestJournal(str(tmp_path), task_id="recovery")
    payload = {"publication_authorized": False, "activation_authorized": False}
    for ch in ("a", "b"):
        journal.stage_learning_once("ckr6-learning-v1:" + ch * 64, payload)
    assert len(journal.staged_learning_keys()) == 2
    monkeypatch.setattr(journal_module, "_MAX_LEARNING_DISCOVERY_ENTRIES", 1)
    with pytest.raises(JournalUnavailable, match="learning-discovery-limit-exceeded"):
        journal.staged_learning_keys()


def _stage_learning_and_interrupt(directory: str, key: str) -> None:
    journal = FileTaskRequestJournal(directory, task_id="stager")
    journal.stage_learning_once(key, {"publication_authorized": False, "activation_authorized": False})
    os._exit(72)  # abruptly end after staging, before any dispatch


def test_learning_discovery_after_process_exits_before_dispatch(tmp_path):
    directory = str(tmp_path / "learning")
    key = "ckr6-learning-v1:" + "d" * 64
    p = multiprocessing.get_context("spawn").Process(
        target=_stage_learning_and_interrupt, args=(directory, key),
    )
    p.start()
    p.join(15)
    try:
        assert p.exitcode == 72
    finally:
        if p.is_alive():
            p.kill()
            p.join(5)
    recovery = FileTaskRequestJournal(directory, task_id="publisher")
    assert recovery.staged_learning_keys() == (key,)
    assert recovery.read_staged_learning(key) == {"publication_authorized": False, "activation_authorized": False}


def test_startup_worker_release_only_exact_own_reservation(tmp_path):
    j = journal(tmp_path)
    assert j.release_startup_worker(77) is False  # nothing reserved
    assert j.reserve_startup_worker(77) is True
    assert j.reserve_startup_worker(77) is False  # already claimed
    other = journal(tmp_path, "task-2")
    assert other.release_startup_worker(77) is False  # not its reservation
    assert j.reserve_startup_worker(77) is False  # still burned
    assert j.release_startup_worker(77) is True
    assert j.release_startup_worker(77) is False  # already released
    assert j.reserve_startup_worker(77) is True  # reusable exactly once
    assert j.reserve_startup_worker(77) is False


def test_unreleased_startup_worker_survives_restart(tmp_path):
    # Crash after reserve, before any release: never resurrectable.
    assert journal(tmp_path).reserve_startup_worker(78) is True
    restarted = journal(tmp_path)
    assert restarted.reserve_startup_worker(78) is False
    assert journal(tmp_path, "task-2").release_startup_worker(78) is False
    assert restarted.reserve_startup_worker(78) is False



@pytest.mark.parametrize("raw", [
    b'{ "task": "task-1" }',                       # non-canonical spacing
    b'{"task":"task-1"}\n',                        # trailing newline
    b'{"task":"task-2","task":"task-1"}',          # duplicate keys
])
def test_startup_worker_release_refuses_noncanonical_own_entry(tmp_path, raw):
    # Each payload parses to this task's exact reservation, but none is the
    # canonical byte form the journal writes: release must refuse (corrupt)
    # and leave the slot burned rather than unlinking on a lenient parse.
    j = journal(tmp_path)
    assert j.reserve_startup_worker(79) is True
    slot = tmp_path / "j" / "startup-79.json"
    slot.write_bytes(raw)
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.release_startup_worker(79)
    assert slot.read_bytes() == raw
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.reserve_startup_worker(79)
    assert slot.read_bytes() == raw


def test_startup_worker_conflicting_task_reserve_is_a_conflict_not_a_release(
        tmp_path):
    # Another task's reservation for the same request is ambiguous state:
    # reserve must conflict (never silently adopt or clear it), and the
    # original owner's slot stays exactly as burned.
    owner = journal(tmp_path)
    assert owner.reserve_startup_worker(80) is True
    with pytest.raises(JournalUnavailable,
                       match="^startup-worker-conflict$"):
        journal(tmp_path, "task-2").reserve_startup_worker(80)
    assert owner.reserve_startup_worker(80) is False
    assert owner.release_startup_worker(80) is True


@pytest.mark.parametrize("raw", [
    b'{"extra":1,"task":"task-1"}',   # canonical JSON, wrong entry shape
    b'{"task":"task-1","task_id":"task-1"}',
    b'{"task":1}',
])
def test_startup_worker_release_refuses_wrong_shape_entry(tmp_path, raw):
    j = journal(tmp_path)
    assert j.reserve_startup_worker(81) is True
    slot = tmp_path / "j" / "startup-81.json"
    slot.write_bytes(raw)
    assert j.release_startup_worker(81) is False
    assert slot.read_bytes() == raw


def test_startup_worker_release_refuses_non_object_entry(tmp_path):
    j = journal(tmp_path)
    assert j.reserve_startup_worker(82) is True
    slot = tmp_path / "j" / "startup-82.json"
    slot.write_bytes(b'["task-1"]')
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.release_startup_worker(82)
    assert slot.read_bytes() == b'["task-1"]' 


@pytest.mark.parametrize("kind", ["worker", "repair"])
def test_worker_and_repair_envelopes_keep_independent_replay_contracts(tmp_path, kind):
    """Reuse shared journal IO without merging two distinct state machines."""
    j = journal(tmp_path)
    request_id = "coding-worker-request:" + "a" * 64
    attempt_id = "ci-9001-attempt-1"
    worker_payload = {"result": {"status": "pass"}}
    repair_payload = {
        "attempt_id": attempt_id, "prompt_sha256": "b" * 64,
        "reason": "repair-stage-executed", "output": "pass",
    }
    if kind == "worker":
        slot, state, payload = j._worker_slot(request_id), "observed", worker_payload
        read = lambda: j.read_worker_output(request_id)
        assert read() is None
        assert j.record_worker_output_once(request_id, payload) is True
    else:
        slot, state, payload = j._ci_repair_slot(attempt_id), "executed", repair_payload
        read = lambda: j.read_ci_repair(attempt_id)
        assert read() is None
        assert j.record_ci_repair_once(attempt_id, payload) is True

    assert read() == payload
    saved = {"version": 1, "key": slot, "state": state, "payload": payload}
    corruptions = [
        {**saved, "version": 2},
        {**saved, "key": "unrelated-slot"},
        {**saved, "state": "executed" if kind == "worker" else "observed"},
        {**saved, "payload": []},
        {**saved, "untrusted": True},
    ]
    if kind == "repair":
        corruptions += [
            {**saved, "payload": {**payload, "attempt_id": "ci-9001-attempt-2"}},
            {**saved, "payload": {**payload, "extra": True}},
        ]
    for malformed in corruptions:
        with j._locked():
            j._write(slot, malformed)
        with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
            read()
    with j._locked():
        j._write(slot, saved)
    assert read() == payload


def test_recorded_id_is_read_only_and_only_for_a_recorded_request(tmp_path):
    j = journal(tmp_path)
    assert j.recorded_id(4026, BODY) is None
    assert j.claim(4026, BODY) == 0  # the lookup above claimed nothing
    assert j.recorded_id(4026, BODY) is None
    j.record(4026, BODY, 77)
    assert j.recorded_id(4026, BODY) == 77
    assert j.recorded_id(4027, BODY) is None
