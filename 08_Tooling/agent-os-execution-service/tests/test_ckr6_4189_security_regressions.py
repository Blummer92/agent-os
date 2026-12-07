"""Regressions for PR #4189 fail-closed production review findings."""
from __future__ import annotations

import json
import os

import pytest

from agent_os_execution_service.ckr6_production.observability import AlertEvaluator, AuditLog


@pytest.mark.parametrize("untrusted", ["shared", "symlink"])
def test_audit_parent_checked_before_creating_log(tmp_path, untrusted):
    directory = tmp_path / "audit"
    directory.mkdir(mode=0o700)
    if untrusted == "shared":
        directory.chmod(0o770)
        parent = directory
    else:
        parent = tmp_path / "audit-link"
        parent.symlink_to(directory, target_is_directory=True)
    with pytest.raises(PermissionError, match="^audit-directory-untrusted$"):
        AuditLog(str(parent / "audit.jsonl"))
    assert not (directory / "audit.jsonl").exists()


def test_audit_parent_checked_before_append(tmp_path):
    directory = tmp_path / "audit"
    path = directory / "audit.jsonl"
    log = AuditLog(str(path))
    directory.chmod(0o770)
    with pytest.raises(PermissionError, match="^audit-directory-untrusted$"):
        log.write({"kind": "ckr6-gateway"})
    assert path.read_bytes() == b""


def test_existing_world_readable_audit_file_refused(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text("old\n")
    path.chmod(0o644)
    with pytest.raises(PermissionError, match="audit-file-untrusted"):
        AuditLog(str(path))
    assert path.read_text() == "old\n"


def test_audit_file_replacement_cannot_bypass_mode_check(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(str(path))
    path.unlink()
    path.write_text("replacement\n")
    path.chmod(0o644)
    with pytest.raises(PermissionError, match="audit-file-untrusted"):
        log.write({"kind": "ckr6-gateway"})
    assert path.read_text() == "replacement\n"


def test_guidance_digest_mismatch_triggers_stale_binding_alert():
    alerts = AlertEvaluator()
    alerts.record("guidance-digest-mismatch", denied=True)
    assert "ckr6-stale-binding" in alerts.firing


def test_short_audit_writes_produce_one_complete_record(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(str(path))
    real_write = os.write
    with monkeypatch.context() as patched:
        patched.setattr(os, "write", lambda fd, data: real_write(fd, data[:7]))
        audit.write({"event": "gateway", "reason": "many-bytes" * 9})
    lines = path.read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == {"event": "gateway", "reason": "many-bytes" * 9}
