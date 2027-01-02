"""Preflight and launch contracts for POSIX process-group containment — split from test_process_group_containment.py."""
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

# --------------------------------------------------------------------------
# Preflight: fails closed, honest about cgroup delegation
# --------------------------------------------------------------------------


@requires_posix_proc
def test_preflight_usable_on_this_posix_host() -> None:
    result = preflight_check()
    assert result.usable is True
    assert result.setpgid_available is True
    assert result.rlimit_available is True
    assert result.reason == ""
    # An honest probe, not a gate: this field is a bool either way.
    assert isinstance(result.cgroup_delegation_available, bool)


def test_preflight_fails_closed_on_non_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    # Patch the module's _os_name seam, never the real os.name: pytest
    # itself calls pathlib.Path() while reporting results and Path
    # dispatches on os.name -- a patched "nt" crashes the session with
    # INTERNALERROR: cannot instantiate 'WindowsPath'.
    monkeypatch.setattr(pg_module, "_os_name", lambda: "nt")
    result = preflight_check()
    assert result.usable is False
    assert result.setpgid_available is False
    assert result.reason != ""


def test_preflight_fails_closed_when_resource_module_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pg_module, "_resource", None)
    result = preflight_check()
    assert result.usable is False
    assert result.rlimit_available is False
    assert "resource" in result.reason


def test_preflight_fails_closed_when_proc_unlistable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Patch the module's probe seam, never the global os.listdir: the patch
    # is live while pytest reports the result, and pytest's own machinery
    # must keep working during that window.
    monkeypatch.setattr(
        pg_module, "_proc_filesystem_usable", lambda: (False, "/proc is not listable: no /proc here")
    )
    result = preflight_check()
    assert result.usable is False
    assert "/proc" in result.reason


def test_preflight_result_is_immutable() -> None:
    result = preflight_check()
    with pytest.raises(AttributeError):
        result.usable = False  # type: ignore[misc]


def test_preflight_probes_cgroup_delegation_honestly() -> None:
    """The delegation field must match an independent create/remove probe.

    It is an honest measurement, not a hardcoded value: whatever this
    host allows, the preflight must report the same. (As root on this VM
    the probe genuinely succeeds; in a container venue it reports False.)
    """
    independent = False
    for candidate in ("/sys/fs/cgroup", "/sys/fs/cgroup/unified"):
        if not os.path.isfile(os.path.join(candidate, "cgroup.controllers")):
            continue
        probe = os.path.join(candidate, f".agentos-independent-probe-{os.getpid()}")
        try:
            os.mkdir(probe)
            os.rmdir(probe)
            independent = True
            break
        except OSError:
            continue
    result = preflight_check()
    assert result.cgroup_delegation_available is independent


# --------------------------------------------------------------------------
# Launch: one fresh process group per invocation
# --------------------------------------------------------------------------


@requires_posix_proc
def test_launch_creates_a_fresh_pgid_distinct_from_parent() -> None:
    with InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id()) as inv:
        assert inv.pgid == inv.pid
        assert inv.pgid != os.getpgid(0)
        assert os.getpgid(inv.pid) == inv.pgid


@requires_posix_proc
def test_two_invocations_get_distinct_pgids() -> None:
    with InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id()) as first:
        with InvocationProcessGroup.launch(["/bin/sleep", "30"], invocation_id=_invocation_id()) as second:
            assert first.pgid != second.pgid


def test_launch_rejects_unsafe_invocation_id() -> None:
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch(["/bin/true"], invocation_id="../escape")
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch(["/bin/true"], invocation_id="")


def test_launch_rejects_empty_argv() -> None:
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch([], invocation_id=_invocation_id())


def test_launch_rejects_unknown_rlimit_key() -> None:
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch(
            ["/bin/true"], rlimits={"RLIMIT_NO_SUCH_LIMIT": (1, 1)}, invocation_id=_invocation_id()
        )


def test_launch_rejects_malformed_rlimit_bounds() -> None:
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch(
            ["/bin/true"], rlimits={"RLIMIT_NPROC": (1,)}, invocation_id=_invocation_id()
        )


def test_launch_wraps_spawn_failure() -> None:
    with pytest.raises(ProcessGroupLaunchError):
        InvocationProcessGroup.launch(
            ["/no/such/binary/agent-os"], invocation_id=_invocation_id()
        )


# --------------------------------------------------------------------------
