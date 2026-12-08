"""Regression proof for DUP-005 shared POSIX inspection primitives.

The two execution surfaces share low-level inspection only. They must retain
independent launch, survivor-failure, cleanup and evidence contracts.
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCHEDULER_SRC = REPOSITORY_ROOT / "08_Tooling/workflow-scheduler/src"
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(SCHEDULER_SRC) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_SRC))

from workflow_scheduler.execution import (  # noqa: E402
    _posix_process_primitives as common,
    posix_process_adapter as posix,
    process_group_containment as group,
)


def test_proc_stat_and_preflight_use_one_common_implementation() -> None:
    assert posix._read_proc_stat is group._read_proc_stat is common.read_proc_stat
    assert (
        posix._proc_filesystem_usable
        is group._proc_filesystem_usable
        is common.proc_filesystem_usable
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    (
        ("42 (name with ) parens) S 1 900 0 0 0\n", (900, "S")),
        ("42 (zombie) Z 1 900 0 0 0\n", (900, "Z")),
        ("bad-content", None),
        ("42 (bad) S 1 not-a-pgrp 0 0 0", None),
        ("42 (truncated) S 1 900", None),
    ),
)
def test_shared_proc_stat_preserves_parens_zombies_and_malformed_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    expected: tuple[int, str] | None,
) -> None:
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: io.StringIO(body))
    assert posix._read_proc_stat(42) == expected
    assert group._read_proc_stat(42) == expected


@pytest.mark.parametrize("module", (posix, group))
def test_unavailable_proc_stat_remains_non_survivor(
    monkeypatch: pytest.MonkeyPatch, module: object
) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("vanished")

    monkeypatch.setattr("builtins.open", missing)
    assert module._read_proc_stat(4123) is None


@pytest.mark.parametrize(
    ("entries", "usable", "reason"),
    (
        ([], False, "/proc contains no numeric pid entries"),
        (["self", "sys"], False, "/proc contains no numeric pid entries"),
        (["self", "12", "other"], True, ""),
    ),
)
def test_common_proc_listing_preflight_parity(
    monkeypatch: pytest.MonkeyPatch, entries: list[str], usable: bool, reason: str
) -> None:
    monkeypatch.setattr(common.os, "listdir", lambda path: entries)
    assert group._proc_filesystem_usable() == (usable, reason)
    assert posix._proc_filesystem_usable() == (usable, reason)


def test_distinct_survivor_errors_are_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def blocked(path: str) -> None:
        raise OSError("cannot list proc")

    monkeypatch.setattr(common.os, "listdir", blocked)
    with pytest.raises(group.ProcessGroupTerminateError):
        group.pgid_live_survivors(900)
    with pytest.raises(posix.PosixProcessSurvivorError):
        posix._pgid_live_survivors(900)


def test_survivor_semantics_still_exclude_zombies_and_other_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(common.os, "listdir", lambda path: ["3", "2", "1", "self"])
    def fake_stat(pid: int) -> tuple[int, str]:
        return {1: (900, "S"), 2: (900, "Z"), 3: (901, "R")}[pid]
    monkeypatch.setattr(group, "_read_proc_stat", fake_stat)
    monkeypatch.setattr(posix, "_read_proc_stat", fake_stat)
    assert group.pgid_live_survivors(900) == [1]
    assert posix._pgid_live_survivors(900) == [1]


@pytest.mark.parametrize(
    ("rlimits", "fragment"),
    (
        ({"UNKNOWN_RLIMIT": (1, 2)}, "unknown rlimit key"),
        ({"RLIMIT_CPU": (True, 2)}, "must map to a (soft, hard) int pair"),
        ({"RLIMIT_CPU": (2, -2)}, "bounds must be >= -1"),
        ({"RLIMIT_CPU": (1,)}, "must map to a (soft, hard) int pair"),
    ),
)
def test_rlimit_validation_keeps_both_typed_pre_spawn_refusals(
    monkeypatch: pytest.MonkeyPatch,
    rlimits: dict[object, tuple],
    fragment: str,
) -> None:
    def fail_spawn(*args: object, **kwargs: object) -> None:
        raise AssertionError("never spawn on invalid rlimits")
    monkeypatch.setattr(posix.subprocess, "Popen", fail_spawn)
    with pytest.raises(posix.PosixProcessAdapterError) as posix_error:
        posix._validate_rlimits(rlimits)
    with pytest.raises(group.ProcessGroupLaunchError) as group_error:
        group._validate_rlimits(rlimits)
    assert fragment in str(posix_error.value)
    assert fragment in str(group_error.value)


def test_resource_unavailable_preserves_distinct_error_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(posix, "_resource", None)
    monkeypatch.setattr(group, "_resource", None)
    with pytest.raises(posix.PosixProcessAdapterError, match="resource module"):
        posix._resolve_rlimit_key("RLIMIT_CPU")
    with pytest.raises(group.ProcessGroupLaunchError, match="resource module"):
        group._resolve_rlimit_key("RLIMIT_CPU")


def test_shared_cgroup_probe_uses_same_bounded_venue_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(common.os.path, "isfile", lambda path: path.endswith("cgroup.controllers"))
    monkeypatch.setattr(common.os, "mkdir", lambda path: seen.append(("mkdir", path)))
    monkeypatch.setattr(common.os, "rmdir", lambda path: seen.append(("rmdir", path)))
    assert group._cgroup_delegation_available() is True
    assert posix._cgroup_delegation_available() is True
    assert [action for action, _ in seen] == ["mkdir", "rmdir", "mkdir", "rmdir"]


def test_cgroup_probe_refuses_unavailable_venue_without_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(common.os.path, "isfile", lambda path: False)
    monkeypatch.setattr(
        common.os, "mkdir", lambda path: (_ for _ in ()).throw(AssertionError("created"))
    )
    assert group._cgroup_delegation_available() is False
    assert posix._cgroup_delegation_available() is False


def test_distinct_rlimit_preexec_hooks_remain_in_their_original_modules() -> None:
    # No new pre-exec imports/allocations: only direct setrlimit in each hook.
    assert posix._apply_rlimits_in_child is not group._apply_rlimits_in_child
    assert posix._apply_rlimits_in_child.__module__ == posix.__name__
    assert group._apply_rlimits_in_child.__module__ == group.__name__


# --------------------------------------------------------------------------
# Mutation regression: public launch boundaries and actual child enforcement.
# Private validator parity or preexec hook identity alone is insufficient.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rlimits", "message"),
    (
        ({"RLIMIT_NO_SUCH_LIMIT": (1, 2)}, "unknown rlimit key"),
        ({"RLIMIT_CPU": (True, 2)}, "must map to a (soft, hard) int pair"),
        ({"RLIMIT_CPU": (1,)}, "must map to a (soft, hard) int pair"),
        ({"RLIMIT_CPU": (1.5, 2)}, "must map to a (soft, hard) int pair"),
        ({"RLIMIT_CPU": (2, -2)}, "bounds must be >= -1"),
    ),
)
@pytest.mark.parametrize("surface", ("bounded", "invocation"))
def test_public_launch_rejects_invalid_rlimits_before_popen(
    monkeypatch: pytest.MonkeyPatch,
    rlimits: dict[object, tuple],
    message: str,
    surface: str,
) -> None:
    """An invalid limit must fail at each public boundary, before spawning."""
    def unexpected_spawn(*args: object, **kwargs: object) -> None:
        raise AssertionError("Popen reached with invalid rlimits")

    monkeypatch.setattr(posix.subprocess, "Popen", unexpected_spawn)
    if surface == "bounded":
        with pytest.raises(posix.PosixProcessAdapterError, match=re.escape(message)):
            posix.run_bounded_posix_process(
                [sys.executable, "-c", "pass"], rlimits=rlimits
            )
    else:
        with pytest.raises(group.ProcessGroupLaunchError, match=re.escape(message)):
            group.InvocationProcessGroup.launch(
                [sys.executable, "-c", "pass"],
                rlimits=rlimits,
                invocation_id="mutation-boundary-rejection",
            )


@pytest.mark.parametrize("module", (posix, group))
def test_distinct_preexec_hooks_make_exact_setrlimit_calls(
    monkeypatch: pytest.MonkeyPatch, module: object
) -> None:
    """Exercise the hooks, not merely their names or module identities."""
    calls: list[tuple[int, tuple[int, int]]] = []

    class FakeResource:
        def setrlimit(self, key: int, bounds: tuple[int, int]) -> None:
            calls.append((key, bounds))

    monkeypatch.setattr(module, "_resource", FakeResource())
    module._apply_rlimits_in_child({17: (6, 7), 18: (8, 9)})
    assert calls == [(17, (6, 7)), (18, (8, 9))]


@pytest.mark.skipif(
    os.name != "posix" or not os.path.isdir("/proc"),
    reason="requires isolated POSIX child execution and /proc",
)
@pytest.mark.parametrize("surface", ("bounded", "invocation"))
def test_public_launch_child_observes_enforced_nofile_limit(surface: str) -> None:
    """The real exec child must observe the lowered limit, not only a receipt."""
    if posix._resource is None or group._resource is None:
        pytest.skip("POSIX resource module unavailable")
    resource_module = posix._resource
    original = resource_module.getrlimit(resource_module.RLIMIT_NOFILE)
    finite = [value for value in original if value != resource_module.RLIM_INFINITY]
    limit = min([64, *finite])
    if limit < 20:
        pytest.skip("host NOFILE limit too low for a robust Python child")
    if original == (limit, limit):
        limit -= 1  # Ensure the child must receive a changed limit.
    script = (
        "import resource; "
        "print(*resource.getrlimit(resource.RLIMIT_NOFILE), flush=True)"
    )
    argv = [sys.executable, "-c", script]
    if surface == "bounded":
        result = posix.run_bounded_posix_process(
            argv, rlimits={"RLIMIT_NOFILE": (limit, limit)}, timeout_seconds=10.0
        )
        assert result.return_code == 0
        assert result.stdout_text.strip() == f"{limit} {limit}"
        assert result.rlimits_applied == {"RLIMIT_NOFILE": [limit, limit]}
    else:
        with group.InvocationProcessGroup.launch(
            argv,
            rlimits={"RLIMIT_NOFILE": (limit, limit)},
            invocation_id="mutation-child-rlimit",
        ) as invocation:
            invocation.reap()
            invocation.drain()
            assert invocation._reap_status() == "reaped:exited:0"
            assert invocation._stdout_tail.decode("utf-8").strip() == f"{limit} {limit}"
        assert invocation.containment_record()["rlimits_applied"] == {
            "RLIMIT_NOFILE": [limit, limit]
        }
    assert resource_module.getrlimit(resource_module.RLIMIT_NOFILE) == original


# --------------------------------------------------------------------------
# Permanent regression controls from QA4261-deep-mutation-evidence.
# Preserve the valid edge cases and distinct caller diagnostics that the
# selected published tests missed at the independently reviewed head.
# --------------------------------------------------------------------------


def test_mutation_short_valid_proc_stat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Four stat-tail fields suffice; requiring a fifth rejects valid input."""
    monkeypatch.setattr(
        "builtins.open",
        lambda *args, **kwargs: io.StringIO("42 (word) S 1 900 0"),
    )
    assert common.read_proc_stat(42) == (900, "S")


def test_mutation_live_group_members_are_sorted_numerically() -> None:
    entries = ["21", "3", "111", "self"]
    assert common.live_group_members(
        entries, 12, lambda pid: (12, "R")
    ) == [3, 21, 111]


@pytest.mark.parametrize("bounds", ((0, 0), (-1, -1)))
def test_mutation_legal_rlimit_boundaries_are_accepted_by_both_callers(
    bounds: tuple[int, int],
) -> None:
    """Zero and the infinity sentinel are valid on both validation paths."""
    if posix._resource is None or group._resource is None:
        pytest.skip("resource module unavailable")
    key = posix._resource.RLIMIT_CPU
    assert posix._validate_rlimits({key: bounds}) == {key: bounds}
    assert group._validate_rlimits({key: bounds}) == {key: bounds}


def test_mutation_numeric_rlimit_keys_and_named_evidence_are_preserved() -> None:
    if posix._resource is None or group._resource is None:
        pytest.skip("resource module unavailable")
    key = posix._resource.RLIMIT_CPU
    assert common.resolve_rlimit_key(
        key, resource_module=posix._resource, error_type=ValueError
    ) == key
    assert common.rlimit_display_name(key, posix._resource) == "RLIMIT_CPU"


def test_mutation_cgroup_denial_checks_next_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One denied writable venue must not hide a later available venue."""
    attempted: list[str] = []

    def fake_mkdir(path: str) -> None:
        attempted.append(path)
        if len(attempted) == 1:
            raise PermissionError("synthetic denied first venue")

    monkeypatch.setattr(common.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(common.os, "mkdir", fake_mkdir)
    monkeypatch.setattr(common.os, "rmdir", lambda path: None)
    assert common.cgroup_delegation_available(
        ("/synthetic/first", "/synthetic/second")
    ) is True
    assert [
        path.rsplit("/", 1)[0] for path in attempted
    ] == ["/synthetic/first", "/synthetic/second"]


@pytest.mark.parametrize(
    ("changes", "outcome"),
    (
        ({}, "succeeded"),
        ({"cancellation_requested": True}, "cancelled"),
        ({"timeout_observed": True}, "timed-out"),
        ({"return_code": 2}, "failed"),
    ),
)
def test_mutation_pilot_observation_preserves_status_and_diagnostic(
    changes: dict[str, object], outcome: str
) -> None:
    """Cancellation and exact diagnostics survive the public Pilot mapping."""
    fields: dict[str, object] = {
        "started": True,
        "timeout_observed": False,
        "cancellation_requested": False,
        "signal_dispatched": None,
        "escalation_dispatched": False,
        "child_exit_observed": True,
        "communication_completed": True,
        "return_code": 0,
        "stdout_text": "",
        "stdout_truncated": False,
        "stderr_text": "",
        "stderr_truncated": False,
        "termination_confirmed": True,
        "possible_partial_effects": False,
        "reason": "fixture-specific-diagnostic",
    }
    fields.update(changes)
    result = posix.PosixProcessExecutionResult(**fields)
    observation = posix._to_pilot_execution_observation(result)
    assert observation.outcome == outcome
    assert observation.reason == "fixture-specific-diagnostic"


def test_mutation_legacy_terminate_accepts_zero_grace_without_signalling() -> None:
    """An already reaped invocation accepts a zero-grace survivor check."""
    from types import SimpleNamespace

    seen: list[float] = []
    fake = SimpleNamespace(_reaped=True, _assert_no_survivors=seen.append)
    group.InvocationProcessGroup.terminate(
        fake, grace_seconds=0, settle_seconds=0
    )
    assert seen == [0]


def test_mutation_legacy_reap_preserves_os_error_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No real PID is waited on; a synthetic EIO retains typed diagnosis."""
    import errno
    from types import SimpleNamespace

    def fake_waitpid(*args: object) -> None:
        raise OSError(errno.EIO, "fixture wait failed")

    monkeypatch.setattr(group.os, "waitpid", fake_waitpid)
    fake = SimpleNamespace(_reaped=False, _proc=SimpleNamespace(pid=123))
    with pytest.raises(group.ProcessGroupReapError) as caught:
        group.InvocationProcessGroup.reap(fake)
    assert "waitpid(123) failed" in str(caught.value)
    assert "fixture wait failed" in str(caught.value)
