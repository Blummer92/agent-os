"""The supervisor sees each publisher status as a log line and an exit status.

These tests run the service entry in a separate process, the way the oneshot
unit's ExecStart does, and observe it from outside: the exit status the
supervisor gets and the JSON line journald would keep. The supervisor decision
(``OnFailure=`` fires or not) is read from the documented unit template.
"""
import ast
import configparser
import io
import json
import multiprocessing
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.agent_os_notion_lessons_write import protected_publisher as runtime
from scripts.agent_os_notion_lessons_write import publisher_service as service
from tests.agent_os_notion_lessons_write.test_protected_publisher_repair import (  # noqa: F401
    EVENT, protected, repo,
)

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "4269-protected-learning-notion-connection.md"
SWITCHES = ("AGENT_OS_LEARNING_PUBLISH_ENABLED", "AGENT_OS_LEARNING_NOVEL_CREATE_ENABLED")


def _publisher_unit():
    text = DOC.read_text(encoding="utf-8")
    block = re.search(r"# agent-os-learning-publisher\.service.*?\n(.*?)```", text, re.S)
    assert block, "publisher unit template missing from the doc"
    # systemd has no trailing comments: "180  # note" is an invalid value that
    # systemd ignores, so parse values the same way, with no inline comments.
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(block.group(1))
    return parser


def _unit_fails(code):
    """Return whether systemd marks the documented oneshot unit failed."""
    unit = _publisher_unit()
    success = {0} | {int(value) for value in unit["Service"].get("SuccessExitStatus", "").split()}
    return code not in success


def _run_service(**ports):
    """Run one wake in a forked process; return (exit status, stdout lines)."""
    read_end, write_end = os.pipe()

    def child():
        os.close(read_end)
        os.dup2(write_end, 1)
        sys.stdout = io.TextIOWrapper(os.fdopen(1, "wb", closefd=False), encoding="utf-8")
        sys.exit(service.run_and_report(**ports))

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    os.close(write_end)
    with os.fdopen(read_end, "rb") as pipe:
        output = pipe.read().decode("utf-8")
    process.join(60)
    assert process.exitcode is not None, "service did not exit"
    return process.exitcode, output.splitlines()


def _state(lines):
    assert len(lines) == 1, lines
    record = json.loads(lines[0])
    assert set(record) == {"component", "state"}
    assert record["component"] == "learning-publisher"
    return record["state"]


def _allow(*_):
    return True


def _current():
    """Every authenticated provider the supervisor must supply, all current."""
    return dict(policy_is_current=_allow, read_novel_qualification=_allow,
                novel_policy_is_current=_allow, novel_grant_is_current=_allow)


def _verified(monkeypatch):
    visited = []
    monkeypatch.setattr(
        runtime, "consume_protected_novel_event",
        lambda config, event_key, **ports: visited.append(event_key)
        or "learning-existing-lesson-verified",
    )
    return visited


def test_every_publisher_status_has_a_deliberate_exit_status():
    """A new publisher status must be mapped on purpose, not fall into 1 by accident."""
    tree = ast.parse(Path(runtime.__file__).read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "run_protected_publisher")
    returned = set()

    def collect(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue  # nested helpers return their own values, not the status
            if isinstance(child, ast.Return):
                returned.update(leaf.value for leaf in ast.walk(child)
                                if isinstance(leaf, ast.Constant) and type(leaf.value) is str)
            collect(child)

    collect(function)
    expected = {
        "learning-recovery-scan-complete": 0,
        "learning-recovery-window-complete": 0,
        "learning-publication-disabled": 3,
        "learning-recovery-budget-exhausted": 5,
        "learning-publication-unconfirmed": 1,
        "learning-publication-blocked": 1,
        "learning-independent-reader-unavailable": 1,
        "learning-reservation-credential-unavailable": 1,
    }
    assert returned == set(expected)
    assert {status: service.exit_code_for(status) for status in returned} == expected
    for odd in ("", "learning-unknown", None, 5, b"learning-recovery-scan-complete"):
        assert service.exit_code_for(odd) == 1


def test_budget_exhaustion_gets_its_own_exit_status_and_alert(monkeypatch, protected):
    """Listing alone uses the budget: exit 5, a logged stall, and OnFailure fires."""
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    visited = _verified(monkeypatch)
    clock = [0.0]
    real_page = log.staged_learning_page

    def slow_page(*args, **kwargs):
        clock[0] += runtime._PAGE_BUDGET_SECONDS + 1
        return real_page(*args, **kwargs)

    monkeypatch.setattr(log, "staged_learning_page", slow_page)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    for _ in range(2):
        code, lines = _run_service(**_current())
        assert code == service.EXIT_BUDGET_EXHAUSTED == 5
        assert _state(lines) == "learning-recovery-budget-exhausted"
        assert _unit_fails(code)
    # The stall moved nothing: no event attempted, cursor untouched, no provider call.
    assert visited == []
    assert runtime._read_cursor(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"]) == (None, False)
    assert transport.counts() == (0, 0)

    # A fast listing afterwards completes and raises no alert.
    monkeypatch.setattr(log, "staged_learning_page", real_page)
    code, lines = _run_service(**_current())
    assert (code, _state(lines)) == (0, "learning-recovery-scan-complete")
    assert not _unit_fails(code)


def test_success_and_other_failures_stay_distinct(monkeypatch, protected):
    log, receipts, payload, transport = protected
    log.stage_learning_once(EVENT, payload)
    results = {}

    _verified(monkeypatch)
    results["complete"] = _run_service(**_current())

    monkeypatch.setattr(runtime, "consume_protected_novel_event",
                        lambda config, event_key, **ports: "learning-publication-unconfirmed")
    results["unconfirmed"] = _run_service(**_current())

    results["blocked"] = _run_service(**{**_current(), "policy_is_current": lambda *_: False})

    monkeypatch.delenv("AGENT_OS_LEARNING_READBACK_TOKEN")
    results["no-reader"] = _run_service(**_current())

    monkeypatch.setenv("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    results["disabled"] = _run_service(**_current())

    observed = {name: (code, _state(lines)) for name, (code, lines) in results.items()}
    assert observed == {
        "complete": (0, "learning-recovery-scan-complete"),
        "unconfirmed": (1, "learning-publication-unconfirmed"),
        "blocked": (1, "learning-publication-blocked"),
        "no-reader": (1, "learning-independent-reader-unavailable"),
        "disabled": (3, "learning-publication-disabled"),
    }
    assert {name: _unit_fails(code) for name, (code, _) in observed.items()} == {
        "complete": False, "unconfirmed": True, "blocked": True,
        "no-reader": True, "disabled": False,
    }
    assert service.EXIT_BUDGET_EXHAUSTED not in {code for code, _ in observed.values()}


def test_unexpected_exception_reports_unconfirmed(monkeypatch):
    def boom(**_):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(runtime, "run_protected_publisher", boom)
    out = io.StringIO()
    assert service.run_and_report(stream=out, **_current()) == 1
    assert json.loads(out.getvalue()) == {"component": "learning-publisher",
                                          "state": "learning-publication-unconfirmed"}


def test_broken_log_stream_keeps_the_exit_status():
    out = io.StringIO()
    out.close()
    assert service.report("learning-recovery-budget-exhausted", out) == 5


def test_module_entry_point_is_default_off(tmp_path):
    """The ExecStart command itself, as a real process, with the shipped switches."""
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("AGENT_OS_") and key not in ("NOTION_TOKEN",)}

    def run(extra, *args):
        result = subprocess.run(
            [sys.executable, "-m", "scripts.agent_os_notion_lessons_write.publisher_service", *args],
            cwd=ROOT, env={**env, **extra}, capture_output=True, text=True, timeout=120,
        )
        return result.returncode, _state(result.stdout.splitlines())

    assert run({}) == (3, "learning-publication-disabled")
    assert run({"AGENT_OS_LEARNING_PUBLISH_ENABLED": "false"}) == (3, "learning-publication-disabled")
    # Switch on but no providers in the repository: refused, never published.
    assert run({"AGENT_OS_LEARNING_PUBLISH_ENABLED": "true"}) == (1, "learning-publication-blocked")
    assert run({}, "--unexpected") == (1, "learning-publisher-invalid-status")


def test_documented_unit_wires_the_status_and_ships_off():
    unit = _publisher_unit()
    service_section = unit["Service"]
    assert service_section["Type"] == "oneshot"
    # The hard watchdog must be a bare value systemd can parse.
    assert service_section["TimeoutStartSec"] == "180"
    for section in unit.sections():
        for name, value in unit[section].items():
            assert "#" not in value, (section, name, value)
    assert service_section["ExecStart"].endswith(
        "-m scripts.agent_os_notion_lessons_write.publisher_service")
    assert unit["Unit"]["OnFailure"]
    assert service_section["SuccessExitStatus"].split() == ["3"]
    assert service_section["Environment"] == "AGENT_OS_LEARNING_PUBLISH_ENABLED=false"
    assert _unit_fails(service.EXIT_BUDGET_EXHAUSTED)
    assert _unit_fails(service.EXIT_FAILED)
    assert not _unit_fails(service.EXIT_OK)
    assert not _unit_fails(service.EXIT_DISABLED)
    # Nothing in this change turns either publishing switch on.
    for path in (Path(service.__file__), DOC):
        text = path.read_text(encoding="utf-8")
        for switch in SWITCHES:
            assert f"{switch}=true" not in text


@pytest.mark.parametrize("status,code", [
    ("learning-recovery-window-complete", 0),
    ("learning-recovery-budget-exhausted", 5),
])
def test_report_writes_exactly_one_line(status, code):
    out = io.StringIO()
    assert service.report(status, out) == code
    assert out.getvalue() == json.dumps({"component": "learning-publisher", "state": status},
                                        sort_keys=True) + "\n"



# ------------------------------------------------- owner-installed providers
def _install(monkeypatch, tmp_path, body, *, mode=0o600):
    folder = tmp_path / "owner"
    folder.mkdir(mode=0o755, exist_ok=True)
    path = folder / "learning_publisher_bindings.py"
    path.write_text(body)
    path.chmod(mode)
    monkeypatch.setattr(service, "PROVIDERS_FILE", path)
    seen = []
    monkeypatch.setattr(runtime, "run_protected_publisher",
                        lambda **ports: seen.append(ports) or "learning-publication-blocked")
    return seen


_PROVIDERS = """
def load_publication_ports():
    return dict.fromkeys((
        "policy_is_current", "novel_policy_is_current", "novel_grant_is_current",
        "read_novel_qualification"), print)
"""


def test_the_installed_providers_reach_the_publisher_only_when_switched_on(monkeypatch, tmp_path):
    seen = _install(monkeypatch, tmp_path, _PROVIDERS)
    monkeypatch.setenv(SWITCHES[0], "true")
    service.main([])
    assert seen.pop() == {name: print for name in _current()}
    for value in ("false", "", "TRUE", "1"):
        monkeypatch.setenv(SWITCHES[0], value)
        service.main([])
        assert seen.pop() == {"policy_is_current": None}
    monkeypatch.delenv(SWITCHES[0])
    service.main([])
    assert seen.pop() == {"policy_is_current": None}


@pytest.mark.parametrize("body, mode", [
    (_PROVIDERS, 0o620),
    ("pass", 0o600),
    ("raise RuntimeError('broken')", 0o600),
    (_PROVIDERS.replace('"novel_grant_is_current",', ''), 0o600),
    (_PROVIDERS.replace('"policy_is_current",', '"policy_is_current", "window",', 1), 0o600),
    (_PROVIDERS.replace("print", "True"), 0o600),
], ids=["writable-by-group", "empty", "raises", "missing-port", "extra-port", "not-callable"])
def test_an_untrusted_or_incomplete_installation_supplies_nothing(monkeypatch, tmp_path, body, mode):
    seen = _install(monkeypatch, tmp_path, body, mode=mode)
    monkeypatch.setenv(SWITCHES[0], "true")
    assert service.main([]) == 1
    assert seen == [{"policy_is_current": None}]
