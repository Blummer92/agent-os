"""Regression contracts for bounded, fail-closed CKR6 prewrite diagnostics.

This verifies repository workflow structure; no GitHub write or model call.
"""
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/agent-os-ckr6-prewrite.yml"


def test_prewrite_refusal_is_reported_before_exit():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.index("admission_rc=0") < source.index("CKR6 prewrite finite reason:")
    assert source.index("CKR6 prewrite finite reason:") < source.index('test "$admission_rc" -eq 0')
    assert source.index('test "$admission_rc" -eq 0') < source.index(
        "python -m agent_os_execution_service.ckr6_actions_receipt_guard"
    )
    assert "print(record)" not in source
    assert 'cat "$RUNNER_TEMP/ckr6-prewrite-receipt.json"' not in source


def test_diagnostic_cannot_bypass_receipt_guard_or_launch_host():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert 'r"[a-z][a-z0-9-]{0,99}"' in source
    assert "path.stat().st_size <= 4096" in source
    assert 'reason = "prewrite-receipt-unavailable"' in source
    assert 'test "$admission_rc" -eq 0' in source
    assert "ckr6_actions_receipt_guard" in source
    assert "needs.prewrite-admission.result == 'success'" in source
    assert "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED" in source


@pytest.mark.parametrize("reason", ["private token", "line\nsecret", "", "X" * 101])
def test_unbounded_refusal_reason_is_not_displayable(reason):
    import re
    assert re.fullmatch(r"[a-z][a-z0-9-]{0,99}", reason) is None


@pytest.mark.parametrize("reason", ["prewrite-source-unavailable", "prewrite-ckr6-changed",
                                     "prewrite-producer-unproven", "prewrite-receipt-unavailable"])
def test_finite_refusal_reason_is_displayable(reason):
    import re
    assert re.fullmatch(r"[a-z][a-z0-9-]{0,99}", reason) is not None


def test_step_summary_uses_newlines_not_literal_escape_text():
    """The Actions summary must contain real Markdown line breaks."""
    source = WORKFLOW.read_text(encoding="utf-8")
    summary_writes = [line.strip() for line in source.splitlines()
                      if line.strip().startswith("out.write(")]
    assert len(summary_writes) == 4
    assert all(r"\\n" not in line for line in summary_writes)
    assert all(r"\n" in line for line in summary_writes)
