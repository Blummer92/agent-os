"""Private, non-authorizing POSIX inspection and rlimit primitives.

Shared by the legacy process-group containment surface and the bounded POSIX
adapter. This module does not launch, signal, wait for, or authorize a process.
Each caller retains its own typed failures, preexec hook, survivor evidence,
termination, and venue attestation contracts.
"""

from __future__ import annotations

import os
from typing import Callable, Mapping


def resolve_rlimit_key(
    key: object,
    *,
    resource_module: object | None,
    error_type: type[Exception],
) -> int:
    """Resolve exact RLIMIT names/integers without changing caller errors."""
    if resource_module is None:
        raise error_type("the resource module is unavailable")
    if isinstance(key, int) and not isinstance(key, bool):
        try:
            # The OS can support numeric IDs Python does not name.
            resource_module.getrlimit(key)
        except (ValueError, OverflowError, OSError) as exc:
            raise error_type(f"unknown rlimit key: {key!r}") from exc
        return key
    if isinstance(key, str) and key.startswith("RLIMIT_"):
        resolved = getattr(resource_module, key, None)
        if isinstance(resolved, int) and not isinstance(resolved, bool):
            return resolved
    raise error_type(f"unknown rlimit key: {key!r}")


def validate_rlimits(
    rlimits: Mapping[object, tuple] | None,
    *,
    resolve_key: Callable[[object], int],
    error_type: type[Exception],
) -> dict[int, tuple[int, int]]:
    """Validate bounds completely before either caller spawns a child."""
    if rlimits is None:
        return {}
    validated: dict[int, tuple[int, int]] = {}
    for key, bounds in rlimits.items():
        if (
            not isinstance(bounds, (tuple, list))
            or len(bounds) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in bounds)
        ):
            raise error_type(
                f"rlimit {key!r} must map to a (soft, hard) int pair, got {bounds!r}"
            )
        soft, hard = int(bounds[0]), int(bounds[1])
        if soft < -1 or hard < -1:
            raise error_type(
                f"rlimit {key!r} bounds must be >= -1 (RLIM_INFINITY), got {(soft, hard)}"
            )
        if hard != -1 and (soft == -1 or soft > hard):
            raise error_type(
                f"rlimit {key!r} soft bound must not exceed hard bound, got {(soft, hard)}"
            )
        validated[resolve_key(key)] = (soft, hard)
    return validated


def rlimit_display_name(res: int, resource_module: object) -> str:
    """Return the original deterministic best-effort RLIMIT evidence label."""
    for name in dir(resource_module):
        if name.startswith("RLIMIT_") and getattr(resource_module, name) == res:
            return name
    return str(res)


def cgroup_delegation_available(candidates: tuple[str, ...]) -> bool:
    """Perform the original bounded writable-cgroup2 probe."""
    for candidate in candidates:
        controllers = os.path.join(candidate, "cgroup.controllers")
        if not os.path.isfile(controllers):
            continue
        probe = os.path.join(candidate, f".agentos-pg-preflight-{os.getpid()}")
        try:
            os.mkdir(probe)
        except OSError:
            continue
        try:
            os.rmdir(probe)
        except OSError:
            pass
        return True
    return False


def live_group_members(
    entries: list[str],
    pgid: int,
    read_stat: Callable[[int], tuple[int, str] | None],
) -> list[int]:
    """Select live members of one exact pgid; zombies cannot count as survivors."""
    survivors: list[int] = []
    for entry in entries:
        if not entry.isdigit():
            continue
        stat = read_stat(int(entry))
        if stat is None:
            continue
        pgrp, state = stat
        if pgrp == pgid and state != "Z":
            survivors.append(int(entry))
    return sorted(survivors)


def proc_filesystem_usable() -> tuple[bool, str]:
    """/proc must be listable and contain a numeric pid; no fallback."""
    try:
        entries = os.listdir("/proc")
    except OSError as exc:
        return False, f"/proc is not listable: {exc}"
    if not any(entry.isdigit() for entry in entries):
        return False, "/proc contains no numeric pid entries"
    return True, ""


def read_proc_stat(pid: int) -> tuple[int, str] | None:
    """Parse (pgrp, state), tolerating process disappearance and parens in comm."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            text = handle.read()
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return None
    tail = text.rsplit(")", 1)
    if len(tail) != 2:
        return None
    fields = tail[1].split()
    if len(fields) < 4:
        return None
    try:
        return int(fields[2]), fields[0]
    except ValueError:
        return None
