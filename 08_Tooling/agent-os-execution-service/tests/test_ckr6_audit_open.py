"""Audit descriptor checks must not wait for a file to become usable."""
import json
import os

from agent_os_execution_service.ckr6_production import observability


def test_audit_creation_and_append_open_without_waiting(tmp_path, monkeypatch):
    path = str(tmp_path / "private" / "audit.jsonl")
    real_open = os.open
    seen = []

    def tracked_open(file, flags, *args, **kwargs):
        if file == path:
            seen.append(flags)
        return real_open(file, flags, *args, **kwargs)

    with monkeypatch.context() as scope:
        scope.setattr(observability.os, "open", tracked_open)
        audit = observability.AuditLog(path)
        audit.write({"event": "request-prepared"})

    assert len(seen) == 2 and all(flags & os.O_NONBLOCK for flags in seen)
    assert json.loads((tmp_path / "private" / "audit.jsonl").read_text()) == {"event": "request-prepared"}
