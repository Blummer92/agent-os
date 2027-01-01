"""Keep CKR6 shared fixtures compatible with legacy test imports.

Test collection now lives in six independently sharded test modules.
Keep this module's fixture imports stable for existing test consumers.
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

