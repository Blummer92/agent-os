"""Canonical JSON serialization primitives for the execution service.

Single owner for the exact encodings used in evidence digests. Note the
deliberate distinction from ``validation_lifecycle_evidence``: that module
uses ``ensure_ascii=True`` and its digest identity must not change, so it
keeps its own encoder.
"""
from __future__ import annotations

import json

__all__ = ["canonical_bytes", "canonical_json"]


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()  # Python 3 default encoding is UTF-8


def canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
