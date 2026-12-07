"""Regression proof for DUP-005 shared POSIX inspection primitives.

The two execution surfaces share low-level inspection only. They must retain
independent launch, survivor-failure, cleanup and evidence contracts.
"""

from __future__ import annotations

import io
import os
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
