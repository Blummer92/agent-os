"""Canonical serialization/validation primitives for issue acceptance.

Single owner for exact-duplicate helpers. Deliberate distinctions kept:
``merge_authorization._canonical_bytes`` normalizes via ``_json_value``
and rejects NaN; the encoders here do neither, matching their callers'
existing digest identity. ``operating_mode``/``post_pr_state_audit``
``_exact_text`` allows empty text; :func:`exact_text` here does not.
"""
from __future__ import annotations

import json
import re
from typing import Any

__all__ = ["canonical_bytes", "canonical_json", "exact_text", "strict_keys"]

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def canonical_bytes(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()  # Python 3 default encoding is UTF-8


def canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def exact_text(value: object, name: str, maximum: int = 4096) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a built-in string")
    if not value or len(value.encode("utf-8")) > maximum or _CONTROL_RE.search(value):
        raise ValueError(f"{name} is outside bounds")
    return value


def strict_keys(payload: dict[str, Any], expected: frozenset[str], name: str) -> None:
    unknown = set(payload) - expected
    missing = expected - set(payload)
    if unknown:
        raise ValueError(f"{name} contains unknown fields: {sorted(unknown)}")
    if missing:
        raise ValueError(f"{name} is missing fields: {sorted(missing)}")
