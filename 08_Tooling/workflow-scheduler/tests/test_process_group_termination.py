"""Termination, escalation, and survivor scans — split from test_process_group_containment.py."""
from __future__ import annotations

from _process_group_containment_support import (
    os, resource, signal, sys, time, Path, pytest, pg_module,
    GUARANTEES_NOT_CLAIMED, InvocationProcessGroup,
    ProcessGroupContainmentError, ProcessGroupLaunchError,
    ProcessGroupPreflightError, ProcessGroupReapError,
    ProcessGroupSurvivorError, ProcessGroupTerminateError,
    pgid_live_survivors, preflight_check, requires_posix_proc,
    _invocation_id, _pid_alive,
)

# Termination: SIGTERM grace, SIGKILL escalation, survivor scan
# --------------------------------------------------------------------------


@requires_posix_proc
def test_graceful_sigterm_kills_a_multiprocess_group(tmp_path: Path) -> None:
    """Child spawns a grandchild; SIGTERM to the pgid must kill both."""
    grandchild_pid_file = tmp_path / "grandchild.pid"
    script = (
        "import os, subprocess, time\n"
        "grandchild = subprocess.Popen(['/bin/sleep', '30'])\n"
        f"open({str(grandchild_pid_file)!r}, 'w').write(str(grandchild.pid))\n"
        "time.sleep(30)\n"
    )
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script], invocation_id=_invocation_id()
    ) as inv:
        deadline = time.monotonic() + 5.0
        while not grandchild_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        grandchild_pid = int(grandchild_pid_file.read_text())
        inv.terminate(grace_seconds=2.0)
        record = inv.containment_record()
        assert record["survivor_scan"] == 0
        assert record["sigkill_ts"] is None  # SIGTERM was enough
        assert not _pid_alive(grandchild_pid)
        assert not _pid_alive(inv.pid)


@requires_posix_proc
def test_sigkill_escalation_for_a_sigterm_ignorer(tmp_path: Path) -> None:
    """A child that ignores SIGTERM must still die via the bounded escalation.

    The child signals readiness only after installing SIG_IGN, so the
    SIGTERM cannot race interpreter startup and hit the default disposition.
    """
    ready_file = tmp_path / "ready"
    script = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(ready_file)!r}, 'w').write('ready')\n"
        "time.sleep(30)\n"
    )
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script], invocation_id=_invocation_id()
    ) as inv:
        deadline = time.monotonic() + 5.0
        while not ready_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready_file.exists(), "child never installed its SIGTERM handler"
        inv.terminate(grace_seconds=1.0)
        record = inv.containment_record()
        assert record["sigkill_ts"] is not None
        assert record["survivor_scan"] == 0
        assert not _pid_alive(inv.pid)
        assert record["reap_status"] == "reaped:signaled:9"


@requires_posix_proc
def test_sigkill_escalation_reaches_a_lingering_grandchild(tmp_path: Path) -> None:
    """Child exits at once; a SIGTERM-ignoring grandchild must still die.

    The SIGTERM grace finds the direct child already gone but the pgid
    still populated, so terminate() must escalate to SIGKILL rather than
    declare victory. The grandchild handshakes readiness after installing
    SIG_IGN so the first SIGTERM cannot race interpreter startup.
    """
    grandchild_pid_file = tmp_path / "grandchild.pid"
    grandchild_ready = tmp_path / "grandchild.ready"
    grandchild_code = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(grandchild_ready)!r}, 'w').write('ready')\n"
        "time.sleep(30)\n"
    )
    script = (
        "import subprocess, sys\n"
        f"grandchild = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
        f"open({str(grandchild_pid_file)!r}, 'w').write(str(grandchild.pid))\n"
    )
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script], invocation_id=_invocation_id()
    ) as inv:
        deadline = time.monotonic() + 5.0
        while not grandchild_ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert grandchild_ready.exists(), "grandchild never installed its SIGTERM handler"
        grandchild_pid = int(grandchild_pid_file.read_text())
        inv.terminate(grace_seconds=1.0)
        record = inv.containment_record()
        assert record["sigkill_ts"] is not None
        assert record["survivor_scan"] == 0
        assert not _pid_alive(grandchild_pid)


@requires_posix_proc
def test_terminate_is_idempotent() -> None:
    with InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id()) as inv:
        inv.terminate(grace_seconds=1.0)
        inv.terminate(grace_seconds=1.0)  # second call must not raise
        assert inv.containment_record()["survivor_scan"] == 0


@requires_posix_proc
def test_terminate_rejects_negative_grace() -> None:
    with InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id()) as inv:
        with pytest.raises(ProcessGroupTerminateError):
            inv.terminate(grace_seconds=-1.0)


@requires_posix_proc
def test_survivor_scan_returns_zero_after_clean_exit() -> None:
    inv = InvocationProcessGroup.launch(["/bin/true"], invocation_id=_invocation_id())
    with inv:
        # Deterministic: reap the clean exit here. Otherwise __exit__'s
        # SIGTERM could race the child's startup and signal it first.
        inv.reap()
    assert pgid_live_survivors(inv.pgid) == []
    assert inv.containment_record()["survivor_scan"] == 0
    assert inv.containment_record()["reap_status"] == "reaped:exited:0"


def test_fail_closed_on_survivor(monkeypatch: pytest.MonkeyPatch) -> None:
    """A survivor after SIGKILL raises ProcessGroupSurvivorError -- never ignored."""
    monkeypatch.setattr(pg_module, "pgid_live_survivors", lambda _pgid: [424242])
    inv = InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id())
    try:
        with pytest.raises(ProcessGroupSurvivorError) as excinfo:
            inv.terminate(grace_seconds=0.1, settle_seconds=0.1)
        assert "424242" in str(excinfo.value)
    finally:
        # The monkeypatched scan lied; really clean up.
        monkeypatch.undo()
        try:
            os.killpg(inv.pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        inv.reap()
        inv.drain()


# --------------------------------------------------------------------------
