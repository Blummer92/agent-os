"""Canonical JSON serialization primitives for the execution service.

``canonical_bytes`` is the workflow scheduler's encoder, re-exported so both
packages derive evidence digests from one definition. Note the deliberate distinction from ``validation_lifecycle_evidence``: that module
uses ``ensure_ascii=True`` and its digest identity must not change, so it
keeps its own encoder.
"""
from __future__ import annotations

import json

from workflow_scheduler.canonical import canonical_bytes

__all__ = ["canonical_bytes", "canonical_json"]


def canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
