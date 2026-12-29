"""Shared helpers for the PR #4519 lesson-challenge tests (#4518).

Only values verified identical across modules live here; SLOT, NOW and
REVISION differ per module (see each definition) and stay local.
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

REPO = "Blummer92/agent-os"
REQUEST = SimpleNamespace(repository=REPO, issue_number=4518)
REF = "https://github.com/Blummer92/agent-os/issues/4518"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def R(status, reason, attempts=0, verified=False):
    """The exact _result dict shape, asserted whole everywhere."""
    return {"status": status, "reason_code": reason,
            "write_attempts": attempts, "readback_verified": verified,
            "activation_authorized": False, "usage_count_authorized": False}


class RecordingEnv(dict):
    """Env mapping recording every .get call as ``(key, args)``.

    ``calls`` is kill_neg's exact-argument-tuple shape;
    ``sentinel_calls`` views it as ``(key, default)`` with
    ``"<omitted>"`` for a missing default (kill_pos's shape).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    def get(self, key, *args):
        self.calls.append((key, args))
        return super().get(key, args[0] if args else None)

    @property
    def sentinel_calls(self):
        return [(key, "<omitted>" if not args else args[0])
                for key, args in self.calls]
