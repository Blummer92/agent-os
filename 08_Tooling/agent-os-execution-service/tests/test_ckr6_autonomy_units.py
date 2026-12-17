"""The shipped unit templates: off, separated by credential, and calling commands that exist."""
from __future__ import annotations

import ast
import configparser
import inspect
from pathlib import Path
import re

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production.continuation import AssignmentConnection, ResultPublication

UNITS = Path(__file__).resolve().parents[1] / "docs" / "ckr6-autonomy-units"
COMMANDS = {"agent-os-ckr6-reconcile": "reconcile", "agent-os-ckr6-publish-result": "publish-result",
            "agent-os-ckr6-qa-sweep": "qa-sweep"}


def _unit(path):
    text = path.read_text(encoding="utf-8")
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(text)
    return parser, text


def test_the_directory_holds_exactly_the_documented_units():
    assert {p.name for p in UNITS.glob("agent-os-*")} == {
        f"{name}.{kind}" for name in COMMANDS for kind in ("service", "timer")
    } | {"agent-os-learning-publisher.timer"}


@pytest.mark.parametrize("name, command", COMMANDS.items())
def test_each_service_runs_one_existing_command_and_ships_off(name, command, capsys):
    unit, text = _unit(UNITS / f"{name}.service")
    service = unit["Service"]
    assert service["ExecStart"].split()[1:] == [
        "-m", "agent_os_execution_service.ckr6_production.autonomous_cli", command]
    assert service["Type"] == "oneshot" and service["SuccessExitStatus"] == "3"
    assert service["TimeoutStartSec"].isdecimal() and service["KillMode"] == "control-group"
    assert service["EnvironmentFile"] == f"/etc/agent-os/{name}.env"
    shipped = dict(re.findall(r"^Environment=(\w+)=(\w+)$", text, re.M))
    assert shipped["AGENT_OS_CKR6_AUTONOMY"] == "disabled" and set(shipped.values()) == {"disabled"}
    assert "enabled" not in text.replace("installed, enabled or verified", "")
    assert cli.main([command], env=shipped) == 3  # what the unit does as shipped
    assert "disabled" in capsys.readouterr().out


def test_the_worker_has_time_to_finish_before_the_hard_kill():
    unit, _ = _unit(UNITS / "agent-os-ckr6-reconcile.service")
    longest_worker = 300  # ProtectedClaudeCodingWorkerHost refuses more
    assert int(unit["Service"]["TimeoutStartSec"]) >= 2 * longest_worker


def test_only_the_launching_process_may_write_the_worker_checkout():
    for name in COMMANDS:
        unit, _ = _unit(UNITS / f"{name}.service")
        read_only = unit["Service"].get("ReadOnlyPaths") == "/var/lib/agent-os/workspaces"
        assert read_only is (name != "agent-os-ckr6-reconcile")


@pytest.mark.parametrize("path", sorted(UNITS.glob("*.timer")), ids=lambda p: p.stem)
def test_each_timer_starts_only_its_own_service(path):
    unit, _ = _unit(path)
    assert unit["Timer"]["Unit"] == f"{path.stem}.service"
    assert unit["Timer"]["OnUnitInactiveSec"]  # measured from the end, so runs never overlap


def test_the_documented_binding_matches_the_code_it_calls():
    (source,) = [block for block in re.findall(
        r"```python\n(.*?)```", (UNITS / "README.md").read_text(encoding="utf-8"), re.S)
        if "def load_autonomous_continuation" in block]
    module = {}
    exec(compile(source, "README binding", "exec"), module)
    assert callable(module["load_autonomous_continuation"])
    calls = {ast.unparse(node.func): {k.arg for k in node.keywords}
             for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)}

    def required(function):
        return {p.name for p in inspect.signature(function).parameters.values()
                if p.kind is p.KEYWORD_ONLY and p.default is p.empty}

    assert required(AssignmentConnection.__init__) <= calls["AssignmentConnection"]
    assert calls["connection(learning).install"] == required(AssignmentConnection.install)
    assert calls["ResultPublication"] < set(ResultPublication.__dataclass_fields__)
