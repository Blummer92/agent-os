"""Reap, drain, attestation, and lifecycle contracts — split from test_process_group_containment.py."""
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

# Reap, drain, record, attestation
# --------------------------------------------------------------------------


@requires_posix_proc
def test_reap_observes_exit_status_and_drain_collects_output() -> None:
    script = "import sys; print('hello-stdout'); print('hello-stderr', file=sys.stderr); sys.exit(3)\n"
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script], invocation_id=_invocation_id()
    ) as inv:
        # Deterministic: reap the child's own exit here, so the record
        # cannot race __exit__'s SIGTERM against interpreter startup.
        inv.reap()
    assert inv.containment_record()["reap_status"] == "reaped:exited:3"
    assert inv.containment_record()["drain_status"] == "complete"
    assert b"hello-stdout" in inv._stdout_tail
    assert b"hello-stderr" in inv._stderr_tail


@requires_posix_proc
def test_attestation_block_states_what_is_not_claimed() -> None:
    with InvocationProcessGroup.launch(["/bin/true"], invocation_id=_invocation_id()) as inv:
        record = inv.containment_record()
    for key in (
        "invocation_id",
        "pgid",
        "pid",
        "rlimits_applied",
        "launch_ts",
        "sigterm_ts",
        "sigkill_ts",
        "survivor_scan",
        "reap_status",
        "drain_status",
        "attestation",
    ):
        assert key in record, f"record missing {key}"
    attestation = record["attestation"]
    assert attestation["venue"] == "process-group"
    assert attestation["cgroup_delegation"] == "unavailable"
    not_claimed = " ".join(attestation["guarantees_not_claimed"]).lower()
    assert "clone3" in not_claimed
    assert "cgroup.events" in not_claimed or "populated" in not_claimed
    assert "cgroup.kill" in not_claimed
    assert attestation["guarantees_not_claimed"] == list(GUARANTEES_NOT_CLAIMED)
    assert len(attestation["guarantees_claimed"]) > 0
    assert record["invocation_id"].startswith("test-")
    assert record["pgid"] == record["pid"]


@requires_posix_proc
def test_exit_runs_terminate_then_reap_then_drain_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    # Patch on the class: instances use __slots__, so per-instance
    # assignment is (correctly) refused.
    monkeypatch.setattr(
        InvocationProcessGroup, "terminate", lambda self, *a, **k: calls.append("terminate")
    )
    monkeypatch.setattr(
        InvocationProcessGroup, "reap", lambda self, *a, **k: calls.append("reap")
    )
    monkeypatch.setattr(
        InvocationProcessGroup, "drain", lambda self, *a, **k: calls.append("drain")
    )
    inv = InvocationProcessGroup.launch(["/bin/true"], invocation_id=_invocation_id())
    try:
        inv.__exit__(None, None, None)
        assert calls == ["terminate", "reap", "drain"]
    finally:
        # The stubbed __exit__ never terminated the real child: clean it up.
        try:
            os.kill(inv.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.waitpid(inv.pid, 0)
        except ChildProcessError:
            pass


@requires_posix_proc
def test_no_cgroup_filesystem_access_during_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lighter variant must never touch the cgroup filesystem at all."""
    real_open = open

    def _guarded_open(path: object, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if isinstance(path, (str, os.PathLike)) and "cgroup" in os.fspath(path):
            raise AssertionError(f"cgroup filesystem access attempted: {path}")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _guarded_open)
    script = "import subprocess, time\nsubprocess.Popen(['/bin/sleep', '2'])\n"
    with InvocationProcessGroup.launch(
        [sys.executable, "-c", script], invocation_id=_invocation_id()
    ) as inv:
        inv.terminate(grace_seconds=2.0)
        record = inv.containment_record()
    assert record["survivor_scan"] == 0


@requires_posix_proc
def test_error_hierarchy_is_typed() -> None:
    for exc in (
        ProcessGroupPreflightError,
        ProcessGroupLaunchError,
        ProcessGroupTerminateError,
        ProcessGroupSurvivorError,
        ProcessGroupReapError,
    ):
        assert issubclass(exc, ProcessGroupContainmentError)
    assert issubclass(ProcessGroupContainmentError, RuntimeError)
    # The unused import of the preflight error keeps the hierarchy honest:
    assert ProcessGroupPreflightError.__name__ == "ProcessGroupPreflightError"

