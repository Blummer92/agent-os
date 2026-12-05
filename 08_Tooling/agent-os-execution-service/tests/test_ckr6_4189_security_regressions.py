"""Regressions for PR #4189 fail-closed production review findings."""
from __future__ import annotations

import os

import pytest

from agent_os_execution_service.ckr6_production.observability import AlertEvaluator, AuditLog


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
