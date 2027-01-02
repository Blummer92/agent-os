"""Canonical JSON evidence writer reused by governance transports."""
from __future__ import annotations

import json
from pathlib import Path


def write_json(path: Path, payload: object) -> None:
    """UTF-8, deterministic keys, parent directories and trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
