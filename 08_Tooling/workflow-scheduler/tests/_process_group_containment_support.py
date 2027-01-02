"""Shared POSIX process-group test setup; no executable tests."""
from __future__ import annotations

import os
import resource
import signal
import sys
import time
import uuid
from pathlib import Path
import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCHEDULER_SRC = REPOSITORY_ROOT / "08_Tooling/workflow-scheduler/src"
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(SCHEDULER_SRC) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_SRC))

from workflow_scheduler.execution import process_group_containment as pg_module  # noqa: E402
from workflow_scheduler.execution.process_group_containment import (  # noqa: E402
    GUARANTEES_NOT_CLAIMED, InvocationProcessGroup, ProcessGroupContainmentError,
    ProcessGroupLaunchError, ProcessGroupPreflightError, ProcessGroupReapError,
    ProcessGroupSurvivorError, ProcessGroupTerminateError,
    pgid_live_survivors, preflight_check,
)

requires_posix_proc = pytest.mark.skipif(
    os.name != "posix" or not os.path.isdir("/proc"),
    reason="process-group containment tests need a POSIX host with /proc",
)

def _invocation_id() -> str:
    return f"test-{uuid.uuid4().hex}"


def _pid_alive(pid: int) -> bool:
    """True only if the pid exists and is not a zombie.

    ``os.kill(pid, 0)`` succeeds for zombies, so the state is read from
    ``/proc`` too: a zombie is already dead and must not count as alive.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return True  # exists but unreadable: stay conservative
    tail = text.rsplit(")", 1)
    if len(tail) != 2:
        return True
    fields = tail[1].split()
    return not fields or fields[0] != "Z"


