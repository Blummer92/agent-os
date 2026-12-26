"""Bounded standard input for one POSIX process: exact bytes, no deadlock, no orphan.

Real child processes; no provider. A passing test proves the pipe contract, not
that any program understood what it read.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import time

import pytest

from workflow_scheduler.execution import posix_process_adapter as adapter
from workflow_scheduler.execution.posix_process_adapter import (
    MAX_ARGUMENT_BYTES, MAX_STDIN_BYTES, PosixProcessAdapterError, run_bounded_posix_process,
)

DIGEST = ("import hashlib, sys\n"
          "data = sys.stdin.buffer.read()\n"
          "print(len(data), hashlib.sha256(data).hexdigest())")


def python(source, *arguments, **options):
    return run_bounded_posix_process([sys.executable, "-c", source, *map(str, arguments)], **options)


def gone(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text()), 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.parametrize("size", [
    1, MAX_ARGUMENT_BYTES, MAX_ARGUMENT_BYTES + 1, 32 * 1024, 64 * 1024, 64 * 1024 + 1, MAX_STDIN_BYTES])
def test_the_child_reads_exactly_the_supplied_bytes_then_end_of_input(size):
    data = os.urandom(size)
    result = python(DIGEST, stdin_bytes=data, timeout_seconds=30)
    assert result.stdout_text.split() == [str(size), hashlib.sha256(data).hexdigest()]
    assert (result.return_code, result.stdin_delivered) == (0, True)
    assert result.communication_completed and result.termination_confirmed


def test_without_input_the_child_still_reads_an_empty_one():
    result = python(DIGEST, timeout_seconds=30)
    assert result.stdout_text.split()[0] == "0"
    assert result.stdin_delivered is None


@pytest.mark.parametrize("bad", ["text", bytearray(b"x"), b"", b"x" * (MAX_STDIN_BYTES + 1)],
                         ids=["str", "bytearray", "empty", "oversized"])
def test_unusable_input_is_refused_before_spawn(monkeypatch, bad):
    monkeypatch.setattr(adapter.subprocess, "Popen", lambda *_a, **_k: pytest.fail("spawned"))
    with pytest.raises(PosixProcessAdapterError, match="stdin_bytes"):
        python(DIGEST, stdin_bytes=bad)


def test_full_pipes_in_both_directions_do_not_deadlock():
    """The child fills stdout and stderr before it reads, while its input exceeds one pipe."""
    source = ("import sys\n"
              "for stream in (sys.stdout, sys.stderr):\n"
              "    stream.write('o' * 300000); stream.flush()\n" + DIGEST)
    data = os.urandom(MAX_STDIN_BYTES)
    result = python(source, stdin_bytes=data, timeout_seconds=30, max_output_bytes=4096)
    assert hashlib.sha256(data).hexdigest() in result.stdout_text
    assert result.stdout_truncated and result.stderr_truncated
    assert (result.return_code, result.stdin_delivered, result.timeout_observed) == (0, True, False)


@pytest.mark.parametrize("code", [0, 3])
def test_a_child_that_exits_without_reading_is_reported_as_undelivered(code):
    result = python(f"raise SystemExit({code})", stdin_bytes=b"x" * MAX_STDIN_BYTES, timeout_seconds=30)
    assert (result.return_code, result.stdin_delivered) == (code, False)
    assert result.child_exit_observed and result.termination_confirmed and not result.timeout_observed


def test_a_child_that_closes_its_input_still_finishes_normally():
    result = python("import os, time; os.close(0); time.sleep(0.3); print('done')",
                    stdin_bytes=b"x" * MAX_STDIN_BYTES, timeout_seconds=30)
    assert (result.stdout_text.strip(), result.return_code, result.stdin_delivered) == ("done", 0, False)


@pytest.mark.parametrize("stop", ["timeout", "cancelled"])
def test_an_unread_input_delays_neither_timeout_nor_cancellation(tmp_path, stop):
    pid = tmp_path / "pid"
    source = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
    options = (dict(timeout_seconds=1.0) if stop == "timeout"
               else dict(timeout_seconds=30, cancelled=lambda: (
                   pid.is_file() and pid.read_text().strip().isdigit())))
    started = time.monotonic()
    result = python(source, pid, stdin_bytes=b"x" * MAX_STDIN_BYTES, grace_period_seconds=2, **options)
    assert time.monotonic() - started < 20
    assert (result.timeout_observed, result.cancellation_requested) == (stop == "timeout", stop != "timeout")
    assert result.stdin_delivered is False and result.termination_confirmed
    assert not pid.exists() or gone(pid)


def test_a_partial_input_is_never_ended_while_the_child_lives(tmp_path):
    """A child that outlives SIGTERM must not take a cut-short input for the whole one."""
    ready, marker = tmp_path / "ready", tmp_path / "read-to-end"
    source = ("import signal, sys, time\n"
              "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
              "open(sys.argv[1], 'w').close()\n"
              "while True:\n"
              "    try: open(sys.argv[3]); break\n"
              "    except OSError: time.sleep(0.02)\n"
              "sys.stdin.buffer.read()\n"
              "open(sys.argv[2], 'w').close()\n")
    release = tmp_path / "release"

    def cancelled():
        if ready.exists():
            release.touch()  # the child starts reading only after feeding has stopped
            return True
        return False

    result = python(source, ready, marker, release, stdin_bytes=b"x" * MAX_STDIN_BYTES,
                    timeout_seconds=30, grace_period_seconds=1.5, cancelled=cancelled)
    assert result.cancellation_requested and result.escalation_dispatched and result.termination_confirmed
    assert result.stdin_delivered is False and not marker.exists()


def test_a_grandchild_holding_the_input_open_is_stopped_with_the_group(tmp_path):
    pid = tmp_path / "pid"
    source = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "open(sys.argv[1], 'w').write(str(child.pid)); time.sleep(60)")
    result = python(source, pid, stdin_bytes=b"x" * MAX_STDIN_BYTES, timeout_seconds=2, grace_period_seconds=2)
    assert result.timeout_observed and result.survivor_count == 0
    deadline = time.monotonic() + 5  # its new parent reaps it
    while pid.exists() and not gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid.exists() or gone(pid)
