"""Pure validation shared by owner-installed file readers.

These helpers decide nothing about trust: each caller still owns its file
checks and wraps failures in its own finite reason code. Sharing only the
duplicate-field and absolute-path invariants keeps the copies from drifting
without collapsing the callers' separate trust boundaries. Stdlib-only, so
importing it never drags a package surface into a lazy-imported reader.
"""
from __future__ import annotations

import os
from typing import Any


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``json`` object hook: a repeated field is malformed, never last-wins."""
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate-field")
    return dict(pairs)


def require_absolute_path(path: object) -> str:
    """An owner file is named absolutely or not at all."""
    if type(path) is not str or not os.path.isabs(path):
        raise ValueError("path-not-absolute")
    return path


__all__ = ["require_absolute_path", "unique_json_object"]
