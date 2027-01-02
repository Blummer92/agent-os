"""Collect CKR6 autonomous behavior under its original exact pytest IDs.

The tests are split by responsibility in ckr6_autonomy_cases. Re-exporting
preserves existing JUnit identities and the independent baseline comparison;
importing the cases directly as new test files would falsely retire coverage.
"""
from __future__ import annotations

from ckr6_autonomy_cases.support import *  # noqa: F401,F403
from ckr6_autonomy_cases.support import (
    _CONTEXT,
    _SOURCE,
    _ts,
    _ancestors,
    _child_reserve_dispatch,
    _protected_coding_fixture,
    _completion_world,
    _states,
    _drive_to_published_b,
    _terminal_lines,
)

from ckr6_autonomy_cases.lifecycle import *  # noqa: F401,F403
from ckr6_autonomy_cases.authorization import *  # noqa: F401,F403
from ckr6_autonomy_cases.producer import *  # noqa: F401,F403
from ckr6_autonomy_cases.recovery import *  # noqa: F401,F403
from ckr6_autonomy_cases.scheduler import *  # noqa: F401,F403
from ckr6_autonomy_cases.completion import *  # noqa: F401,F403
