"""Regression contracts for bounded, fail-closed CKR6 prewrite diagnostics.

These read the repository workflow and the prewrite module, and run the
summary module the workflow calls against local receipts. No GitHub write,
network call or model call happens here.
"""
import ast
import json
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_actions_prewrite as prewrite
from agent_os_execution_service import ckr6_actions_prewrite_summary as summary


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/agent-os-ckr6-prewrite.yml"
MODULE = Path(prewrite.__file__)
UNLISTED = "prewrite-reason-unlisted"
UNAVAILABLE = "prewrite-receipt-unavailable"
SUMMARY_COMMAND = "python -m agent_os_execution_service.ckr6_actions_prewrite_summary"
HEADER = "### CKR6 prewrite admission (non-authorizing)\n\n"
FOOTER = "- A claim is not coding or provider authority.\n"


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


def _summarise(tmp_path: Path, capsys, receipt: bytes | None):
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    out = tmp_path / "summary.md"
    if receipt is not None:
        (runner_temp / "ckr6-prewrite-receipt.json").write_bytes(receipt)
    env = {"RUNNER_TEMP": str(runner_temp), "GITHUB_STEP_SUMMARY": str(out)}
    assert summary.main(env) == 0
    return capsys.readouterr().out, out.read_text(encoding="utf-8")


def _shown_reason(stdout: str) -> str:
    prefix = "CKR6 prewrite finite reason: "
    (line,) = stdout.splitlines()
    assert line.startswith(prefix)
    return line[len(prefix):]


def _expected(admitted: bool, reason: str) -> str:
    claim = "admitted" if admitted else "refused"
    return f"{HEADER}- Receipt claim: {claim}\n- Finite reason: `{reason}`\n{FOOTER}"


def test_allow_list_is_exactly_the_reasons_the_prewrite_module_emits():
    module = _module_reasons()
    assert module, "no reason codes found in the prewrite module"
    assert summary.ALLOWED_REASONS - module == set(), "allows codes the module never emits"
    assert module - summary.ALLOWED_REASONS == set(), "module emits codes the summary would hide"


def test_prewrite_refusal_is_reported_before_exit():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.count(SUMMARY_COMMAND) == 1
    assert source.index("admission_rc=0") < source.index(SUMMARY_COMMAND)
    assert source.index(SUMMARY_COMMAND) < source.index('test "$admission_rc" -eq 0')
    assert source.index('test "$admission_rc" -eq 0') < source.index(
        "python -m agent_os_execution_service.ckr6_actions_receipt_guard"
    )
    admission_step = source.split(
        "      - name: Require authenticated exact-head CKR6 admission", 1
    )[1].split("\n      - name:", 1)[0]
    assert "<<'PY'" not in admission_step
    assert "print(record)" not in source
    assert 'cat "$RUNNER_TEMP/ckr6-prewrite-receipt.json"' not in source


def test_diagnostic_cannot_bypass_receipt_guard_or_launch_host():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert 'test "$admission_rc" -eq 0' in source
    assert "ckr6_actions_receipt_guard" in source
    assert "needs.prewrite-admission.result == 'success'" in source
    assert "AGENT_OS_CKR6_PROTECTED_HOST_ENABLED" in source
    assert summary.MAX_RECEIPT_BYTES == 4096


@pytest.mark.parametrize("reason", sorted(_module_reasons()))
@pytest.mark.parametrize("admitted", [False, True])
def test_every_emitted_reason_is_shown_verbatim(tmp_path, capsys, reason, admitted):
    receipt = json.dumps({"admitted": admitted, "reason": reason}).encode()
    stdout, text = _summarise(tmp_path, capsys, receipt)
    assert stdout == f"CKR6 prewrite finite reason: {reason}\n"
    assert text == _expected(admitted, reason)


@pytest.mark.parametrize("reason", [
    "prewrite-producer-unproven",  # well-formed, but the module never emits it
    "prewrite-made-up",
    "ckr6-producer-result-blocked",
    "private token",
    "line\nsecret",
    "",
    "X" * 101,
    42,
    False,
])
def test_unlisted_reason_is_never_echoed(tmp_path, capsys, reason):
    stdout, text = _summarise(tmp_path, capsys, json.dumps({"reason": reason}).encode())
    assert _shown_reason(stdout) == UNLISTED
    assert text == _expected(False, UNLISTED)
    if isinstance(reason, str) and reason:
        assert reason not in stdout and reason not in text


@pytest.mark.parametrize("receipt", [
    None,
    b"",
    b"not json",
    b"\xff\xfe\x00",
    b"[]",
    b'"prewrite-ckr6-changed"',
    json.dumps({"admitted": True}).encode(),
])
def test_missing_or_unusable_receipt_falls_back(tmp_path, capsys, receipt):
    stdout, text = _summarise(tmp_path, capsys, receipt)
    assert _shown_reason(stdout) == UNAVAILABLE
    admitted = receipt == json.dumps({"admitted": True}).encode()
    assert text == _expected(admitted, UNAVAILABLE)


def _receipt_of_size(size: int) -> bytes:
    base = json.dumps({"admitted": False, "reason": "prewrite-ckr6-changed", "pad": ""}).encode()
    raw = json.dumps({"admitted": False, "reason": "prewrite-ckr6-changed",
                      "pad": "x" * (size - len(base))}).encode()
    assert len(raw) == size
    return raw


def test_receipt_of_exactly_the_limit_is_read(tmp_path, capsys):
    stdout, _ = _summarise(tmp_path, capsys, _receipt_of_size(4096))
    assert _shown_reason(stdout) == "prewrite-ckr6-changed"


def test_receipt_over_the_limit_is_never_parsed(tmp_path, capsys):
    stdout, _ = _summarise(tmp_path, capsys, _receipt_of_size(4097))
    assert _shown_reason(stdout) == UNAVAILABLE


@pytest.mark.parametrize("claim", ["true", 1, "admitted", None])
def test_only_a_literal_true_reads_as_an_admitted_claim(tmp_path, capsys, claim):
    receipt = json.dumps({"admitted": claim, "reason": "prewrite-ckr6-admitted"}).encode()
    _, text = _summarise(tmp_path, capsys, receipt)
    assert text == _expected(False, "prewrite-ckr6-admitted")


def test_summary_is_appended_not_replaced(tmp_path, capsys):
    out = tmp_path / "summary.md"
    out.write_bytes(b"earlier step\n")
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    env = {"RUNNER_TEMP": str(runner_temp), "GITHUB_STEP_SUMMARY": str(out)}
    assert summary.main(env) == 0
    assert out.read_text() == "earlier step\n" + _expected(False, UNAVAILABLE)


def test_main_reads_the_process_environment_by_default(tmp_path, capsys, monkeypatch):
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    (runner_temp / "ckr6-prewrite-receipt.json").write_text(
        json.dumps({"reason": "prewrite-pr-changed"}))
    out = tmp_path / "summary.md"
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(out))
    assert summary.main() == 0
    assert _shown_reason(capsys.readouterr().out) == "prewrite-pr-changed"


def test_real_cli_refusal_round_trips_to_the_summary(tmp_path, monkeypatch, capsys):
    """The untrusted-event refusal the CLI prints is shown as itself."""
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert prewrite.main() == 1
    receipt = capsys.readouterr().out.encode()
    stdout, text = _summarise(tmp_path, capsys, receipt)
    assert _shown_reason(stdout) == "prewrite-event-not-trusted"
    assert text == _expected(False, "prewrite-event-not-trusted")


def test_real_decision_refusal_round_trips_to_the_summary(tmp_path, capsys):
    """A blocked decision from the real evaluator is shown as its code."""
    decision = prewrite.prewrite_decision({}, transport=None, reader=None)
    assert decision["admitted"] is False
    stdout, _ = _summarise(tmp_path, capsys, json.dumps(decision, sort_keys=True).encode())
    assert _shown_reason(stdout) == decision["reason"]
    assert decision["reason"] != UNLISTED

def test_summary_step_is_best_effort_and_gate_ordering_unchanged():
    """A summary crash cannot fail the step; test + guard still decide."""
    source = WORKFLOW.read_text(encoding="utf-8")
    assert source.count(SUMMARY_COMMAND + " || true") == 1
    assert source.index(SUMMARY_COMMAND) < source.index('test "$admission_rc" -eq 0')
    assert source.index('test "$admission_rc" -eq 0') < source.index(
        "python -m agent_os_execution_service.ckr6_actions_receipt_guard"
    )
    # Best-effort applies to the diagnostic only, never to the gate lines.
    for line in source.splitlines():
        if 'test "$admission_rc"' in line or "ckr6_actions_receipt_guard" in line:
            assert "|| true" not in line


@pytest.mark.parametrize("env", [
    {},
    {"RUNNER_TEMP": "/nonexistent-runner-temp"},
    {"GITHUB_STEP_SUMMARY": "/nonexistent-dir/summary.md"},
])
def test_main_never_raises_on_missing_environment(tmp_path, capsys, env):
    env = {k: v.replace("/nonexistent-runner-temp", str(tmp_path / "absent"))
           for k, v in env.items()}
    assert summary.main(env) == 0
    assert _shown_reason(capsys.readouterr().out) == UNAVAILABLE


def test_main_survives_unwritable_summary_path(tmp_path, capsys):
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    (runner_temp / "ckr6-prewrite-receipt.json").write_text(
        json.dumps({"admitted": False, "reason": "prewrite-pr-changed"}))
    # A directory as the summary path makes open() raise IsADirectoryError.
    env = {"RUNNER_TEMP": str(runner_temp), "GITHUB_STEP_SUMMARY": str(tmp_path)}
    assert summary.main(env) == 0
    assert _shown_reason(capsys.readouterr().out) == "prewrite-pr-changed"
