"""Canonical JSON serialization primitives for the workflow scheduler.

Single owner for the exact byte encoding used in evidence digests:
sorted keys, compact separators, UTF-8, NaN rejected. Digest values are
evidence identity; changing this encoding changes every derived ID.
"""
from __future__ import annotations

import hashlib
import json

__all__ = ["canonical_bytes", "semantic_digest"]


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def semantic_digest(domain: str, payload: object) -> str:
    return hashlib.sha256(
        f"{domain}:v1".encode("utf-8") + b"\0" + canonical_bytes(payload)
    ).hexdigest()
