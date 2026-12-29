"""Canonical JSON serialization primitives for the execution service.

Single owner for the exact encodings used in evidence digests. Importing this
package must not load ``workflow_scheduler``, so its encoder is not reused
here; both packages' tests pin the same bytes. Note the deliberate distinction
from ``validation_lifecycle_evidence``: that module uses ``ensure_ascii=True``
and its digest identity must not change, so it keeps its own encoder.
"""
from __future__ import annotations

import json

__all__ = ["canonical_bytes", "canonical_json"]

_COMPACT = {"sort_keys": True, "separators": (",", ":"), "ensure_ascii": False}


def canonical_bytes(value: object) -> bytes:
    return json.dumps(value, allow_nan=False, **_COMPACT).encode()  # UTF-8


def canonical_json(payload: object) -> str:
    return json.dumps(payload, **_COMPACT)
