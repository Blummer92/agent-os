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


class RecordingJournal:
    """One journal fake for kill_neg/kill_pos/kill_pub: overrides are a
    value/exception/callable/list-consumed-in-order, else delegate to
    the real journal; ``calls``/``overrides`` may be shared dicts
    (kill_pub), ``record_calls`` is kill_pos's shape. No real journal:
    record returns "recorded", other methods raise AttributeError."""

    METHODS = ("read_lesson_challenge", "read_challenge_update",
               "claim_challenge_update_once", "release_challenge_update_claim",
               "record_challenge_update")

    def __init__(self, real_journal=None, *, overrides=None, calls=None,
                 record_error=None):
        self._real, self.record_calls = real_journal, []
        self.overrides = {} if overrides is None else overrides
        self.calls = {} if calls is None else calls
        if record_error is not None:
            self.overrides["record_challenge_update"] = record_error

    def _dispatch(self, name, args, kwargs):
        self.calls.setdefault("journal." + name, []).append((args, kwargs))
        if name in self.overrides:
            outcome = self.overrides[name]
            if isinstance(outcome, list):
                outcome = outcome.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome(*args, **kwargs) if callable(outcome) else outcome
        if self._real is None:
            if name == "record_challenge_update":
                return "recorded"
            raise AttributeError(name)
        return getattr(self._real, name)(*args, **kwargs)

    def record_challenge_update(self, slot, *, receipt, audit):
        self.record_calls.append((slot, receipt, audit))
        return self._dispatch("record_challenge_update", (slot,),
                              {"receipt": receipt, "audit": audit})

    def __getattr__(self, name):
        if name not in self.METHODS:
            raise AttributeError(name)
        return lambda *args, **kwargs: self._dispatch(name, args, kwargs)


def install_fake_journal(monkeypatch, journal_module):
    """kill_neg constructor fake: record ``((directory,), kwargs)``."""
    journal, calls = RecordingJournal(), []
    def construct(directory, **kwargs):
        calls.append(((directory,), kwargs))
        return journal
    monkeypatch.setattr(journal_module, "FileTaskRequestJournal", construct)
    return journal, calls
