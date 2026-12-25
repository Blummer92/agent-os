"""The shipped unit templates: off, separated by credential, and calling commands that exist."""
from __future__ import annotations

import configparser
from pathlib import Path
import re

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli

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


def test_every_service_has_resource_limits_and_the_worker_keeps_its_full_time():
    from agent_os_execution_service.ckr6_production.installed_assignment import WORKER_TIMEOUT_SECONDS

    for name in COMMANDS:
        service = _unit(UNITS / f"{name}.service")[0]["Service"]
        assert re.fullmatch(r"[1-9][0-9]*G", service["MemoryMax"])
        assert service["TasksMax"].isdecimal() and re.fullmatch(r"[1-9][0-9]*%", service["CPUQuota"])
    unit, _ = _unit(UNITS / "agent-os-ckr6-reconcile.service")
    assert int(unit["Service"]["TimeoutStartSec"]) >= 2 * WORKER_TIMEOUT_SECONDS
    # With systemd's default, a worker killed for memory would take reconcile with it.
    assert unit["Service"]["OOMPolicy"] == "continue"


def test_the_documented_binding_matches_the_code_it_calls():
    from agent_os_execution_service.ckr6_production import installed_assignment

    (source,) = [block for block in re.findall(
        r"```python\n(.*?)```", (UNITS / "README.md").read_text(encoding="utf-8"), re.S)
        if "load_autonomous_continuation" in block]
    module = {}
    exec(compile(source, "README binding", "exec"), module)
    for name in ("load_autonomous_continuation", "load_result_publication"):
        assert module[name] is getattr(installed_assignment, name)


def test_the_documented_layout_and_steps_match_the_code(capsys):
    from agent_os_execution_service import coding_worker_sandbox as sandbox
    from agent_os_execution_service.ckr6_production import installed_assignment

    text = (UNITS / "README.md").read_text(encoding="utf-8")
    assert str(installed_assignment.ROOT / "workspaces") == sandbox.WORKSPACES
    assert installed_assignment.WORKER_LAUNCHER in text
    assert (UNITS / f"{installed_assignment.RECONCILE_UNIT}.timer").is_file()
    for command in ("host-preflight", "scheduler-bootstrap", "prepare-assignment", "publication-record",
                    "recover-claim"):
        assert command in text
        with pytest.raises(SystemExit) as done:
            cli.main([command, "--help"], env={})
        assert done.value.code == 0
    # The pinned QA workflow starts by dispatch only.
    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/agent-os-independent-qa.yml"
    assert "\n  workflow_dispatch:" in workflow.read_text(encoding="utf-8")
    assert "starts only by `workflow_dispatch`" in text and "pull_request_target" not in text
