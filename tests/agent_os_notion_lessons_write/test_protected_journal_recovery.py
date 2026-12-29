"""Real file journal paging and recovery across process boundaries."""
import multiprocessing
import os
import signal

import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable
from scripts.agent_os_notion_lessons_write import protected_publisher as publisher
from tests.agent_os_notion_lessons_write.test_protected_publisher_runtime import key

ADVISORY = {"publication_authorized": False, "activation_authorized": False}


def journal(path):
    return FileTaskRequestJournal(str(path), task_id="learning-staging")


def stage(path, numbers):
    log = journal(path)
    for n in numbers:
        log.stage_learning_once(key(n), ADVISORY)


def pages(log, after=None):
    while True:
        keys, more = log.staged_learning_page(after)
        yield keys, more
        if not more:
            break
        after = keys[-1]


@pytest.mark.parametrize("count", [0, 1, 127, 128, 129, 4095, 4096, 4097, 8192, 16385])
def test_paginated_production_journal(tmp_path, count):
    log_path = tmp_path / "journal"
    stage(log_path, reversed(range(count)))
    walked = 0
    for keys, more in pages(journal(log_path)):
        expected = min(count - walked, 128)
        assert keys == tuple(map(key, range(walked, walked + expected)))
        assert len(keys) <= 128
        walked += len(keys)
        assert more is (walked < count)
    assert walked == count


def test_late_insertion_and_interrupted_cursor_writer(tmp_path):
    log_path = tmp_path / "journal"
    stage(log_path, range(100, 229))
    log = journal(log_path)
    first, more = log.staged_learning_page()
    assert more
    publisher._save_cursor(str(tmp_path), first[-1], True)

    def interrupted_checkpoint():
        def stop_after_sync(src, dst):
            os.kill(os.getpid(), signal.SIGKILL)
        os.replace = stop_after_sync
        publisher._save_cursor(str(tmp_path), key(228), False)

    ctx = multiprocessing.get_context("fork")
    processes = [
        ctx.Process(target=stage, args=(log_path, [1, 230])),
        ctx.Process(target=stage, args=(log_path, [2, 231])),
        ctx.Process(target=interrupted_checkpoint),
    ]
    for process in processes:
        process.start()
    for process, expected in zip(processes, (0, 0, -signal.SIGKILL), strict=True):
        process.join(10)
        assert process.exitcode == expected

    after, unresolved = publisher._read_cursor(str(tmp_path))
    assert (after, unresolved) == (first[-1], True)
    assert list(pages(journal(log_path), after)) == [((key(228), key(230), key(231)), False)]
    first_after_restart, _ = journal(log_path).staged_learning_page()
    assert first_after_restart[:2] == (key(1), key(2))


@pytest.mark.parametrize("entry_kind", ["symlink", "dangling_symlink", "directory", "fifo"])
def test_nonregular_staged_record_is_listed_but_unreadable(tmp_path, entry_kind):
    """A damaged entry stays in the stream (never silently skipped) but fails
    closed on its own protected read, so it cannot halt discovery of the rest."""
    log = journal(tmp_path)
    stage(tmp_path, [1, 3])
    corrupt = tmp_path / ("learning-" + key(2).split(":")[1] + ".json")
    if entry_kind == "symlink":
        corrupt.symlink_to("/dev/null")
    elif entry_kind == "dangling_symlink":
        corrupt.symlink_to(tmp_path / "not-present")
    elif entry_kind == "directory":
        corrupt.mkdir()
    else:
        os.mkfifo(corrupt)

    assert log.staged_learning_page() == ((key(1), key(2), key(3)), False)
    with pytest.raises(JournalUnavailable):
        log.read_staged_learning(key(2))
    assert log.read_staged_learning(key(3)) == ADVISORY

    if entry_kind == "directory":
        corrupt.rmdir()
    else:
        corrupt.unlink()
    assert log.staged_learning_page() == ((key(1), key(3)), False)
    assert journal(tmp_path).read_staged_learning(key(3)) == ADVISORY


def test_misnamed_learning_file_still_halts_discovery(tmp_path):
    """Unchanged: a learning-*.json name that maps to no key still fails closed."""
    log = journal(tmp_path)
    stage(tmp_path, [1])
    (tmp_path / "learning-not-a-digest.json").write_text("{}")
    with pytest.raises(JournalUnavailable, match="learning-stage-corrupt"):
        log.staged_learning_page()


@pytest.mark.parametrize("replacement", ["symlink", "directory", "fifo"])
def test_stage_swapped_after_page_listing_is_rejected_on_read(tmp_path, replacement):
    """Discovery never trusts a name after another actor replaces its inode."""
    log = journal(tmp_path)
    stage(tmp_path, [1, 3])
    assert log.staged_learning_page() == ((key(1), key(3)), False)
    slot = tmp_path / ("learning-" + key(1).split(":")[1] + ".json")
    original = tmp_path / "quarantined-original-stage"
    slot.rename(original)
    if replacement == "symlink":
        slot.symlink_to(original)
    elif replacement == "directory":
        slot.mkdir()
    else:
        os.mkfifo(slot)
    with pytest.raises(JournalUnavailable):
        log.read_staged_learning(key(1))
    assert log.read_staged_learning(key(3)) == ADVISORY

    if replacement == "directory":
        slot.rmdir()
    else:
        slot.unlink()
    original.rename(slot)
    assert log.read_staged_learning(key(1)) == ADVISORY


def test_corrupt_cursor_is_not_rewound_silently(tmp_path):
    path = tmp_path / publisher._CURSOR_FILE
    path.write_text('{"version":1,"after":null,"unresolved":true}')
    path.chmod(0o600)
    with pytest.raises(ValueError, match="cursor-untrusted"):
        publisher._read_cursor(str(tmp_path))
