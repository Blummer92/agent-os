"""POSIX resource limits — split from test_process_group_containment.py."""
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

# Rlimits: actually applied in the child
# --------------------------------------------------------------------------


@requires_posix_proc
def test_rlimit_cpu_kills_a_spinner() -> None:
    """A tight RLIMIT_CPU must kill a CPU spinner without our terminate()."""
    script = "while True:\n    pass\n"
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script],
        rlimits={"RLIMIT_CPU": (1, 1)},
        invocation_id=_invocation_id(),
    ) as inv:
        # Give the kernel a moment to enforce the CPU limit on its own.
        deadline = time.monotonic() + 10.0
        while _pid_alive(inv.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_alive(inv.pid)
        inv.reap()
        record = inv.containment_record()
        assert "signaled" in record["reap_status"]
        assert record["rlimits_applied"] == {"RLIMIT_CPU": [1, 1]}


def _uid_thread_count() -> int:
    """Threads (tasks), not processes: RLIMIT_NPROC counts threads."""
    uid = os.getuid()
    total = 0
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid != uid:
                continue
            total += len(os.listdir(f"/proc/{entry}/task"))
        except OSError:
            continue
    return total


@requires_posix_proc
def test_rlimit_nproc_caps_fork(tmp_path: Path) -> None:
    """RLIMIT_NPROC must cap how many grandchildren the child can fork."""
    limit = _uid_thread_count() + 10
    result_file = tmp_path / "forks"
    script = (
        "import os, resource, subprocess, time\n"
        "kids = []\n"
        "ok = 0\n"
        "for _ in range(30):\n"
        "    try:\n"
        "        kids.append(subprocess.Popen(['/bin/sleep', '30']))\n"
        "        ok += 1\n"
        "    except OSError:\n"
        "        break\n"
        f"with open({str(result_file.with_suffix('.tmp'))!r}, 'w') as out:\n"
        "    out.write(str(ok) + ':' + str(resource.getrlimit(resource.RLIMIT_NPROC)[0]))\n"
        f"os.replace(out.name, {str(result_file)!r})\n"
        "time.sleep(30)\n"
    )
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script],
        rlimits={resource.RLIMIT_NPROC: (limit, limit)},
        invocation_id=_invocation_id(),
    ) as inv:
        # Wait for the fork loop to finish before __exit__ terminates the
        # group; the count file appears only after the child publishes it.
        deadline = time.monotonic() + 10.0
        while not result_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert result_file.exists(), "child never finished its fork loop"
    successful_text, observed_limit_text = result_file.read_text().split(":", 1)
    successful = int(successful_text)
    # Always prove that the child received the limit, even on a saturated runner.
    assert int(observed_limit_text) == limit
    record = inv.containment_record()
    assert record["rlimits_applied"] == {"RLIMIT_NPROC": [limit, limit]}
    assert record["survivor_scan"] == 0
    if successful == 0:
        pytest.skip("host UID fork quota exhausted: cap effectiveness not demonstrated")
    assert 1 <= successful < 30


@requires_posix_proc
def test_rlimit_names_resolve_to_constants() -> None:
    inv = InvocationProcessGroup.launch(
        ["/bin/true"],
        rlimits={"RLIMIT_AS": (2**30, 2**30), resource.RLIMIT_FSIZE: (2**20, 2**20)},
        invocation_id=_invocation_id(),
    )
    with inv:
        pass
    applied = inv.containment_record()["rlimits_applied"]
    assert applied["RLIMIT_AS"] == [2**30, 2**30]
    assert applied["RLIMIT_FSIZE"] == [2**20, 2**20]


# --------------------------------------------------------------------------
