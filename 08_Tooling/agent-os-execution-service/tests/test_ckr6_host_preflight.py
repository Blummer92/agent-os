"""``host-preflight``: one honest result per requirement, and no way to pass by accident."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import host_preflight as preflight
from agent_os_execution_service.ckr6_production import installed_assignment as installed
from agent_os_execution_service.ckr6_production import protected_state
from agent_os_execution_service.coding_worker_sandbox import SandboxUnavailable
from workflow_scheduler.repository import sqlite_repository

from ckr_v2_fixtures import write_config
import test_ckr6_qa_producer as qa

NAMES = ["installed-source", "worker-sandbox", "own-cgroup", "scheduler-store", "directories",
         "host-bindings", "protected-stores", "keys", "identities", "tokens", "worker-credential",
         "configuration"]


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """A host on which every check passes; each test then breaks one thing."""
    checkout = tmp_path / "checkout"
    package = checkout / "src" / "preflight_probe_package"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")

    def git(*args):
        return subprocess.run(["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (checkout / ".gitignore").write_text("__pycache__/\n")
    git("add", "-A")
    git("commit", "-qm", "qualified")
    for folder, _, files in os.walk(checkout):
        os.chmod(folder, 0o755)
        for name in files:
            os.chmod(os.path.join(folder, name), 0o644)
    # Importing the fixture must not add a cache directory with ambient permissions.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.delitem(sys.modules, "preflight_probe_package", raising=False)
    monkeypatch.syspath_prepend(str(checkout / "src"))
    monkeypatch.setattr(preflight, "CHECKOUT", checkout)
    monkeypatch.setattr(preflight, "_SOURCES", ("preflight_probe_package",))
    environment = tmp_path / "venv"
    environment.mkdir(mode=0o755)
    monkeypatch.setattr(preflight, "ENVIRONMENT", environment)
    monkeypatch.setattr(preflight, "_INSTALLER_UID", os.geteuid())
    # Its own tests cover the trust rule; here only that the answer is reported.
    monkeypatch.setattr(preflight, "require_owner_installed", lambda path: None)
    monkeypatch.setattr(preflight, "landlock_abi", lambda: 4)
    monkeypatch.setattr(preflight, "require_installed", lambda *_: None)

    cgroups, proc = tmp_path / "cgroup2", tmp_path / "proc"
    cgroups.mkdir()
    (cgroups / "cgroup.controllers").write_text("")
    proc.write_text("0::/system.slice/preflight.service\n")
    monkeypatch.setattr(sqlite_repository, "_CGROUP_V2_ROOT", str(cgroups))
    monkeypatch.setattr(sqlite_repository, "_PROC_SELF_CGROUP", str(proc))

    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(installed, "ROOT", root)
    installed.bootstrap_scheduler_store()
    for name in ("workspaces", "workspace-git", "worker-output", "audit"):
        (root / name).mkdir(mode=0o700)

    witness = tmp_path / "witness"
    witness.mkdir(mode=0o700)
    (tmp_path / "config").mkdir()
    env = {**qa._env(tmp_path), **write_config(tmp_path / "config", ceiling="observe", mode="observe"),
           "AGENT_OS_CKR6_WITNESS_FILE": str(witness / "witness.db"),
           "GITHUB_TOKEN": "read", "AGENT_OS_CKR6_STATUS_TOKEN": "status", "NOTION_TOKEN": "notion",
           "AGENT_OS_CKR6_STATUS_WRITER": "status-bot", "AGENT_OS_CKR6_STATUS_WRITER_ID": "77",
           "ANTHROPIC_API_KEY": "model"}
    # One temporary folder is one filesystem, so the comparison itself is simulated.
    monkeypatch.setattr(protected_state, "_device", lambda path: str(path))
    for command in ("bootstrap", "qa-bootstrap"):
        assert cli.main([command], env=env) == 0

    def run(sha=None, **changes):
        results = preflight.host_preflight({**env, **changes}, qualified_sha=sha or git("rev-parse", "HEAD"))
        assert [r["check"] for r in results] == NAMES, "every check reports, whatever failed before it"
        return {r["check"]: r["reason"] for r in results if not r["passed"]}

    run.env, run.checkout, run.git, run.root, run.proc, run.tmp = env, checkout, git, root, proc, tmp_path
    return run


def test_a_ready_host_passes_and_the_command_exits_zero(ready, capsys):
    assert ready() == {}
    capsys.readouterr()
    env = {**ready.env, "AGENT_OS_CKR6_AUTONOMY": "disabled"}  # useful before switching on
    assert cli.main(["host-preflight", "--qualified-sha", ready.git("rev-parse", "HEAD")], env=env) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["check"] for line in lines] == NAMES and all(line["passed"] for line in lines)
    assert cli.main(["host-preflight", "--qualified-sha", "0" * 40], env=env) == 4


def test_the_source_must_be_the_unmodified_qualified_commit(ready, monkeypatch):
    module = ready.checkout / "src" / "preflight_probe_package" / "__init__.py"
    assert ready(sha="0" * 40) == {"installed-source": "checkout-not-qualified-commit"}
    assert ready(sha="main") == {"installed-source": "qualified-sha-invalid"}
    module.write_text("changed = True\n")
    assert ready() == {"installed-source": "checkout-modified"}
    module.write_text("")
    module.chmod(0o666)
    assert ready() == {"installed-source": "checkout-not-installer-owned"}
    module.chmod(0o644)
    with monkeypatch.context() as patch:
        patch.setattr(preflight, "_INSTALLER_UID", os.geteuid() + 1)
        assert ready() == {"installed-source": "checkout-not-installer-owned"}
    with monkeypatch.context() as patch:  # this test process runs from another checkout
        patch.setattr(preflight, "_SOURCES", ("agent_os_execution_service",))
        assert ready() == {"installed-source": "imported-source-outside-checkout"}
    assert ready() == {}


def test_the_sandbox_and_cgroup_must_work_here(ready, monkeypatch):
    monkeypatch.setattr(preflight, "landlock_abi", lambda: 3)
    ready.proc.write_text("0::/\n")
    assert ready() == {"worker-sandbox": "landlock-unsupported", "own-cgroup": "own-cgroup-unknown-or-root"}
    monkeypatch.setattr(preflight, "landlock_abi", lambda: 4)

    def refuse(launcher, checkout):
        assert (launcher, checkout) == (installed.WORKER_LAUNCHER, str(ready.root / "workspaces" / "current"))
        raise SandboxUnavailable("coding-worker-sandbox-launcher-not-approved")

    monkeypatch.setattr(preflight, "require_installed", refuse)
    assert ready()["worker-sandbox"] == "coding-worker-sandbox-launcher-not-approved"


def test_the_stores_must_exist_and_be_private(ready, monkeypatch):
    store = ready.root / "scheduler" / "tasks.sqlite"
    store.chmod(0o640)
    (ready.tmp / "witness" / "witness.db").rename(ready.tmp / "witness" / "gone")
    assert ready() == {"scheduler-store": "ckr6-scheduler-store-untrusted",
                       "protected-stores": "ckr6-protected-witness-unavailable"}
    store.unlink()
    assert ready()["scheduler-store"] == "ckr6-scheduler-store-missing" and not store.exists()
    monkeypatch.setattr(protected_state, "_device", lambda path: "one filesystem")
    assert ready()["protected-stores"] == "ckr6-protected-witness-not-independent"


@pytest.mark.parametrize("name", ["heads.db", "qa_records.db", "approvals.db"])
def test_every_protected_store_is_opened(ready, name):
    (ready.tmp / "state" / name).unlink()
    assert list(ready()) == ["protected-stores"]
    assert not (ready.tmp / "state" / name).exists(), "a check never creates a store"


def test_keys_and_tokens_must_be_private_and_distinct(ready):
    key = ready.env["AGENT_OS_CKR6_APPROVAL_KEY_FILE"]
    assert ready(AGENT_OS_CKR6_RECEIPT_KEY_FILE=key) == {"keys": "keys-shared"}
    assert ready(AGENT_OS_CKR6_WEBHOOK_SECRET_FILE=key) == {"keys": "keys-shared"}
    os.chmod(key, 0o644)
    assert ready() == {"keys": "agent_os_ckr6_approval_key_file-untrusted"}
    os.chmod(key, 0o600)
    assert ready(AGENT_OS_CKR6_PUBLISH_TOKEN="write") == {"tokens": "publish-token-not-allowed"}
    assert ready(AGENT_OS_CKR6_STATUS_TOKEN="read") == {"tokens": "tokens-shared"}
    assert ready(AGENT_OS_CKR6_STATUS_TOKEN="") == {"tokens": "token-missing"}


def test_the_configuration_must_be_on_with_the_observe_ceiling(ready):
    path = ready.env["AGENT_OS_CKR6_CONFIG"]
    value = json.loads(open(path).read())
    with open(path, "w") as file:
        json.dump({**value, "enabled": False}, file)
    assert ready() == {"configuration": "config-disabled"}
    with open(path, "w") as file:
        file.write("{")
    assert ready() == {"configuration": "config-file-unreadable"}


def test_an_enforcing_ceiling_is_refused(ready):
    folder = ready.tmp / "enforcing"
    folder.mkdir()
    changes = write_config(folder, ceiling="enforce", mode="enforce", provider_base="https://127.0.0.1:9/")
    assert ready(**changes) == {"configuration": "config-ceiling-not-observe"}


def test_a_failure_never_prints_paths_or_secrets():
    assert preflight._reason(FileNotFoundError(2, "No such file", "/etc/key")) == "check-unavailable"
    assert preflight._reason(ValueError("token ghp_secret is bad")) == "check-unavailable"


def test_the_scheduler_store_is_read_and_never_written(ready):
    """Q-08: an empty or foreign file is a lost store, and looking at it changes no byte."""
    store = ready.root / "scheduler" / "tasks.sqlite"
    before = (store.read_bytes(), store.stat().st_mtime_ns)
    assert ready() == {} and (store.read_bytes(), store.stat().st_mtime_ns) == before
    assert [path.name for path in store.parent.iterdir()] == ["tasks.sqlite"]
    store.write_bytes(b"")
    assert ready() == {"scheduler-store": "ckr6-scheduler-store-lost"} and store.read_bytes() == b""
    store.write_bytes(b"not a database" * 100)
    assert ready() == {"scheduler-store": "check-unavailable"}


def test_a_store_without_the_installed_assignments_task_is_lost(ready, monkeypatch):
    task = type("Request", (), {"task_id": "stage-b-1"})()
    monkeypatch.setattr(installed, "read_assignment",
                        lambda: type("Assignment", (), {"worker_request": task})())
    assert ready() == {"scheduler-store": "ckr6-scheduler-store-lost"}


@pytest.mark.parametrize("name", ["workspaces", "workspace-git", "worker-output", "audit"])
def test_every_directory_must_exist_and_be_private(ready, name):
    folder = ready.root / name
    folder.chmod(0o750)
    assert list(ready()) == ["directories"]
    folder.rmdir()
    assert ready() == {"directories": f"{name}-missing" if name != "worker-output"
                       else "ckr6-worker-output-missing"}
    assert not folder.exists()


@pytest.mark.parametrize("changes, reason", [
    ({"AGENT_OS_QA_WORKFLOW_ID": ""}, {"identities": "agent_os_qa_workflow_id-invalid"}),
    ({"AGENT_OS_QA_JOB_NAME": ""}, {"identities": "agent_os_qa_job_name-invalid"}),
    ({"AGENT_OS_CKR6_STATUS_WRITER": " "}, {"identities": "agent_os_ckr6_status_writer-missing"}),
    ({"AGENT_OS_CKR6_STATUS_WRITER_ID": "0"}, {"identities": "agent_os_ckr6_status_writer_id-invalid"}),
    ({"ANTHROPIC_API_KEY": ""}, {"worker-credential": "worker-credential-missing"}),
])
def test_what_reconcile_needs_to_start_is_checked(ready, changes, reason):
    assert ready(**changes) == reason


@pytest.mark.parametrize("actors", ["", ",", "not valid!", "Blummer92,"])
def test_preflight_rejects_invalid_qa_dispatch_actor_config(ready, actors):
    assert ready(AGENT_OS_QA_DISPATCH_ACTORS=actors) == {
        "identities": "agent_os_qa_dispatch_actors-invalid"
    }


def test_preflight_accepts_pinned_qa_dispatch_actor(ready):
    assert ready(AGENT_OS_QA_DISPATCH_ACTORS="Blummer92") == {}


def test_either_worker_credential_is_enough(ready):
    assert ready(ANTHROPIC_API_KEY="", CLAUDE_CODE_OAUTH_TOKEN="token") == {}


def test_the_bindings_file_is_checked_by_the_loaders_own_rule(ready, monkeypatch):
    from agent_os_execution_service import ckr6_actions_protected_host as host

    seen = []

    def refuse(path):
        seen.append(path)
        raise host.ProtectedHostBlocked("ckr6-host-installation-missing")

    monkeypatch.setattr(preflight, "require_owner_installed", refuse)
    assert ready() == {"host-bindings": "ckr6-host-installation-missing"}
    assert seen == [host._HOST_BINDINGS_FILE]


def test_nobody_else_can_replace_the_checkout_or_the_environment(ready):
    environment = ready.tmp / "venv"
    planted = environment / "planted.pth"
    planted.write_text("")
    planted.chmod(0o666)
    assert ready() == {"installed-source": "checkout-not-installer-owned"}
    planted.unlink()
    mode = ready.tmp.stat().st_mode & 0o7777
    ready.tmp.chmod(0o777)
    assert ready()["installed-source"] == "checkout-ancestor-untrusted"
    ready.tmp.chmod(mode)
    assert ready() == {}


def test_an_editable_install_placeholder_is_not_a_source_path(ready, monkeypatch, tmp_path):
    """Q-27: the placeholder resolves against the working directory, so it must not count."""
    import preflight_probe_package

    monkeypatch.setattr(preflight_probe_package, "__path__",
                        [*preflight_probe_package.__path__, "__editable__.probe.finder.__path_hook__"])
    monkeypatch.chdir(tmp_path)
    assert ready() == {}
