"""Regression contracts for bounded, fail-closed CKR6 prewrite diagnostics.

These read the repository workflow and the prewrite module, and run the
workflow's own summary script against local receipts. No GitHub write, network
call or model call happens here.
"""
import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_actions_prewrite as prewrite


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/agent-os-ckr6-prewrite.yml"
MODULE = Path(prewrite.__file__)
UNLISTED = "prewrite-reason-unlisted"
UNAVAILABLE = "prewrite-receipt-unavailable"


def _summary_script() -> str:
    """Return the exact Python heredoc the admission step runs."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines)
                 if line.strip() == "python - <<'PY'")
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "PY")
    return textwrap.dedent("\n".join(lines[start + 1:end])) + "\n"


def _workflow_allowed_reasons() -> frozenset[str]:
    tree = ast.parse(_summary_script())
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "ALLOWED_REASONS"
                        for t in node.targets)):
            call = node.value
            assert isinstance(call, ast.Call) and call.func.id == "frozenset"
            return frozenset(ast.literal_eval(call.args[0]))
    raise AssertionError("ALLOWED_REASONS is missing from the summary script")


def _module_reasons() -> frozenset[str]:
    """Every reason code the prewrite module can place in a receipt."""
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    codes = set()
    for node in ast.walk(tree):
        # raise PrewriteBlocked("...") -> receipt reason str(exc)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "PrewriteBlocked"):
            codes.add(ast.literal_eval(node.args[0]))
        # {"reason": "..."} literals written directly into a receipt
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "reason"
                        and isinstance(value, ast.Constant)):
                    codes.add(value.value)
    return frozenset(codes)


def _summarise(tmp_path: Path, receipt: bytes | None) -> tuple[str, str]:
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    summary = tmp_path / "summary.md"
    if receipt is not None:
        (runner_temp / "ckr6-prewrite-receipt.json").write_bytes(receipt)
    env = {**os.environ, "RUNNER_TEMP": str(runner_temp),
           "GITHUB_STEP_SUMMARY": str(summary)}
    done = subprocess.run([sys.executable, "-I", "-c", _summary_script()],
                          env=env, capture_output=True, text=True, check=True)
    return done.stdout, summary.read_text(encoding="utf-8")


def _shown_reason(stdout: str) -> str:
    prefix = "CKR6 prewrite finite reason: "
    (line,) = [line for line in stdout.splitlines() if line.startswith(prefix)]
    return line[len(prefix):]


def test_allow_list_is_exactly_the_reasons_the_prewrite_module_emits():
    module = _module_reasons()
    allowed = _workflow_allowed_reasons()
    assert module, "no reason codes found in the prewrite module"
    assert allowed - module == set(), "workflow allows codes the module never emits"
    assert module - allowed == set(), "module emits codes the workflow would hide"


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
    assert "path.stat().st_size <= 4096" in source
    assert 'test "$admission_rc" -eq 0' in source
    assert "ckr6_actions_receipt_guard" in source
    assert "needs.prewrite-admission.result == 'success'" in source
    assert "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED" in source


@pytest.mark.parametrize("reason", sorted(_module_reasons()))
def test_every_emitted_reason_is_shown_verbatim(tmp_path, reason):
    receipt = json.dumps({"admitted": False, "reason": reason}).encode()
    stdout, summary = _summarise(tmp_path, receipt)
    assert _shown_reason(stdout) == reason
    assert f"- Finite reason: `{reason}`\n" in summary


@pytest.mark.parametrize("reason", [
    "prewrite-producer-unproven",  # well-formed, but the module never emits it
    "prewrite-made-up",
    "ckr6-producer-result-blocked",
    "private token",
    "line\nsecret",
    "",
    "X" * 101,
    42,
])
def test_unlisted_reason_is_never_echoed(tmp_path, reason):
    stdout, summary = _summarise(tmp_path, json.dumps({"reason": reason}).encode())
    assert _shown_reason(stdout) == UNLISTED
    assert f"`{UNLISTED}`" in summary
    if isinstance(reason, str) and reason:
        assert reason not in stdout
        assert reason not in summary


@pytest.mark.parametrize("receipt", [
    None,
    b"",
    b"not json",
    b"[]",
    json.dumps({"admitted": True}).encode(),
    json.dumps({"reason": "prewrite-ckr6-changed", "pad": "x" * 5000}).encode(),
])
def test_missing_or_unusable_receipt_falls_back(tmp_path, receipt):
    stdout, _ = _summarise(tmp_path, receipt)
    assert _shown_reason(stdout) == UNAVAILABLE


def test_real_cli_refusal_round_trips_to_the_summary(tmp_path, monkeypatch, capsys):
    """The untrusted-event refusal the CLI prints is shown as itself."""
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert prewrite.main() == 1
    stdout, summary = _summarise(tmp_path, capsys.readouterr().out.encode())
    assert _shown_reason(stdout) == "prewrite-event-not-trusted"
    assert "- Receipt claim: refused\n" in summary


def test_real_decision_refusal_round_trips_to_the_summary(tmp_path):
    """A blocked decision from the real evaluator is shown as its code."""
    decision = prewrite.prewrite_decision({}, transport=None, reader=None)
    assert decision["admitted"] is False
    stdout, _ = _summarise(tmp_path, json.dumps(decision, sort_keys=True).encode())
    assert _shown_reason(stdout) == decision["reason"]
    assert decision["reason"] != UNLISTED


def test_step_summary_uses_newlines_not_literal_escape_text():
    """The Actions summary must contain real Markdown line breaks."""
    source = WORKFLOW.read_text(encoding="utf-8")
    summary_writes = [line.strip() for line in source.splitlines()
                      if line.strip().startswith("out.write(")]
    assert len(summary_writes) == 4
    assert all(r"\\n" not in line for line in summary_writes)
    assert all(r"\n" in line for line in summary_writes)
