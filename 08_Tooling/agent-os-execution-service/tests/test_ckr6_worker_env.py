"""Portable check of what ``spawn_isolated_worker`` hands a worker process.

Runs on any host by stubbing only the privileged edges (root probe, uid claim,
process launch). Real Linux isolation (netns, uid drop, no_new_privs) is NOT
exercised here; it needs a privileged Linux host and is covered by the
privileged tests in test_ckr6_model_gateway.py when such a host is available.
"""
from __future__ import annotations

import os
import socket
import sys

import pytest

from agent_os_execution_service.ckr6_model_gateway import supervisor

SENTINELS = {
    "GITHUB_TOKEN": "ghs_SENTINEL_github_token_value",
    "NOTION_TOKEN": "secret_SENTINEL_notion_token_value",
    "ANTHROPIC_API_KEY": "sk-ant-SENTINEL-provider-key",
    "AGENT_OS_CKR6_PROVIDER_CREDENTIAL": "SENTINEL-gateway-provider-credential",
    "LD_PRELOAD": "/tmp/SENTINEL-preload.so",
    "PYTHONPATH": "/tmp/SENTINEL-pythonpath",
}


class StubClaim:
    def __init__(self):
        self._r, self._w = os.pipe()
        self.released = False

    def fileno(self):
        return self._r

    def release(self):
        if not self.released:
            self.released = True
            os.close(self._r)
            os.close(self._w)


class StubAllocator:
    def allocate(self):
        return 3_000_000_123


class Launched:
    pid = 999_999_999
    stdout = stderr = None

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def spawn(monkeypatch):
    for key, value in SENTINELS.items():
        monkeypatch.setenv(key, value)
    claims = []
    seen = {}

    def claim(uid):
        c = StubClaim()
        claims.append(c)
        return c

    def popen(argv, **kwargs):
        seen["argv"], seen["kwargs"] = list(argv), kwargs
        ready_fd = int(argv[4])
        os.write(ready_fd, b"R")
        return Launched()

    monkeypatch.setattr(supervisor, "isolation_available", lambda: True)
    monkeypatch.setattr(supervisor, "claim_uid", claim)
    monkeypatch.setattr(supervisor, "_uid_in_use_by_live_process", lambda uid: False)
    monkeypatch.setattr(supervisor, "_uid_is_unassigned", lambda uid: True)
    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    return seen, claims


def test_worker_environment_is_exactly_path_and_the_gateway_fd(spawn):
    seen, _ = spawn
    a, b = socket.socketpair()
    try:
        fd = b.fileno()
        proc = supervisor.spawn_isolated_worker(["/usr/bin/true"], pass_fds=(fd,),
                                                env={"AOS_GATEWAY_FD": str(fd)}, allocator=StubAllocator())
    finally:
        a.close(); b.close()
    env = seen["kwargs"]["env"]
    assert env == {"PATH": "/usr/bin:/bin", "AOS_GATEWAY_FD": str(fd)}
    blob = repr(env) + repr(seen["argv"])
    for name, value in SENTINELS.items():
        assert value not in blob and name not in env
    argv = seen["argv"]
    assert argv[0] == sys.executable and argv[1] == "-I"  # isolated mode: no env-driven imports
    assert argv[argv.index("--") + 1:] == ["/usr/bin/true"]
    assert fd in seen["kwargs"]["pass_fds"]
    assert seen["kwargs"]["close_fds"] is True and seen["kwargs"]["start_new_session"] is True
    assert proc.aos_uid == 3_000_000_123


def test_worker_without_gateway_fd_gets_only_path(spawn):
    seen, _ = spawn
    supervisor.spawn_isolated_worker(["/usr/bin/true"], allocator=StubAllocator())
    assert seen["kwargs"]["env"] == {"PATH": "/usr/bin:/bin"}


@pytest.mark.parametrize("env", [
    {"AOS_GATEWAY_FD": "3", "GITHUB_TOKEN": "x"},
    {"ANTHROPIC_API_KEY": "x"},
    {"AGENT_OS_CKR6_PROVIDER_CREDENTIAL": "x"},
    {"PATH": "/evil"},
    {"LD_PRELOAD": "x"},
])
def test_extra_env_keys_are_refused_before_any_launch(spawn, env):
    seen, claims = spawn
    with pytest.raises(supervisor.IsolationUnavailable, match="worker-env-not-allowlisted"):
        supervisor.spawn_isolated_worker(["/usr/bin/true"], pass_fds=(3,), env=env, allocator=StubAllocator())
    assert "argv" not in seen and claims == []


@pytest.mark.parametrize("value", ["99", "3x", "-3", "", "٣", "1" * 11])
def test_gateway_fd_must_name_an_inherited_fd(spawn, value):
    seen, _ = spawn
    with pytest.raises(supervisor.IsolationUnavailable, match="worker-env-invalid-gateway-fd"):
        supervisor.spawn_isolated_worker(["/usr/bin/true"], pass_fds=(3,), env={"AOS_GATEWAY_FD": value},
                                         allocator=StubAllocator())
    assert "argv" not in seen
