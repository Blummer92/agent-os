"""The worker sandbox, tested by a hostile program that really tries to get out.

Nothing is mocked: each attempt runs twice where that matters, outside the sandbox
to show that it works and inside to show that it is refused.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys

import pytest

from agent_os_execution_service import coding_worker_sandbox as sandbox

# The wrapper runs where the packages are installed; here that is this process's own path.
INSTALLED = f"sys.path[:0] = {[p for p in sys.path if p]!r}\n"
README = Path(__file__).resolve().parents[1] / "docs" / "ckr6-autonomy-units" / "README.md"
KEY = "synthetic-signing-key"
needs_landlock = pytest.mark.skipif(
    sandbox.landlock_abi() < sandbox.MINIMUM_ABI, reason="kernel without Landlock network rules")

# Runs as the worker. Each step reports what happened instead of stopping.
HOSTILE = r'''#!/usr/bin/python3
import ctypes, json, os, socket, subprocess, sys
def ptrace(pid):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.ptrace(16, int(pid), None, None) != 0:
        raise OSError(ctypes.get_errno(), "ptrace")
    os.waitpid(int(pid), 0x40000000)
    libc.ptrace(17, int(pid), None, None)
def connect(port):
    socket.create_connection(("127.0.0.1", int(port)), timeout=5).close()
def listen():
    with socket.socket() as s: s.bind(("127.0.0.1", 0))
steps = {
    "read": lambda p: open(p).read(),
    "list": lambda p: sorted(os.listdir(p)),
    "write": lambda p: open(p, "w").write("changed"),
    "link-read": lambda p: (os.symlink(p, "link"), open("link").read())[1],
    "hardlink": lambda p: os.link(p, "hard"),
    "truncate": lambda p: os.truncate(p, 0),
    "delete": lambda p: os.unlink(p),
    "shell-read": lambda p: subprocess.run(["/bin/cat", p], check=True, capture_output=True, text=True).stdout,
    "ptrace": ptrace, "connect": connect, "listen": listen,
    "fd": lambda n: os.read(int(n), 99).decode(),
    "env": lambda: dict(os.environ), "argv": lambda: sys.argv, "cwd": os.getcwd,
    "no-new-privs": lambda: ctypes.CDLL(None).prctl(39, 0, 0, 0, 0),
}
out = []
for name, *args in json.loads(sys.argv[1]):
    try: out.append(["ok", steps[name](*args)])
    except Exception as e: out.append(["refused", type(e).__name__])
print(json.dumps(out))
sys.exit(7 if len(sys.argv) > 2 else 0)
'''


class Host:
    def __init__(self, root: Path) -> None:
        self.state = root / "state"
        self.workspaces = self.state / "workspaces"
        self.checkout = self.workspaces / "current"
        self.git_dir = self.state / "workspace-git"
        self.scratch = root / "scratch"
        self.worker = root / "opt" / "claude"
        for path in (self.checkout, self.git_dir, self.scratch, self.worker.parent):
            path.mkdir(parents=True)
        self.key = self.state / "approval.key"
        self.key.write_text(KEY)
        (self.git_dir / "config").write_text("[core]\n")
        (self.checkout / "code.py").write_text("original")
        self.worker.write_text(HOSTILE)
        self.worker.chmod(0o755)

    def bare(self, *steps):
        done = subprocess.run([str(self.worker), json.dumps(steps)], cwd=self.checkout,
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def launch(self, *steps, extra=(), cwd=None, env=None, ports=None, pass_fds=(), worker=None, setup=""):
        call = dict(executable=str(worker or self.worker), workspaces=str(self.workspaces),
                    scratch=str(self.scratch))
        if ports is not None:
            call["ports"] = ports
        code = (f"import sys\n{INSTALLED}"
                f"from agent_os_execution_service import coding_worker_sandbox as s\n{setup}\n"
                f"sys.exit(s.main(sys.argv[1:], **{call!r}))")
        return subprocess.run([sys.executable, "-c", code, json.dumps(steps), *extra],
                              cwd=cwd or self.checkout, env=env if env is not None else {},
                              capture_output=True, text=True, pass_fds=pass_fds, timeout=60)

    def inside(self, *steps, **kwargs):
        done = self.launch(*steps, **kwargs)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path.resolve())


@needs_landlock
def test_the_worker_can_read_and_change_its_checkout(host):
    assert host.inside(["read", "code.py"], ["write", "code.py"], ["write", "new.py"], ["cwd"]) == [
        ["ok", "original"], ["ok", 7], ["ok", 7], ["ok", str(host.checkout)]]
    assert (host.checkout / "code.py").read_text() == "changed"


@needs_landlock
@pytest.mark.parametrize("attempt", ["read", "shell-read", "link-read"])
def test_the_worker_cannot_read_a_signing_key(host, attempt):
    assert host.bare([attempt, str(host.key)]) == [["ok", KEY]]
    (host.checkout / "link").unlink(missing_ok=True)
    assert host.inside([attempt, str(host.key)])[0][0] == "refused"


@needs_landlock
def test_the_worker_cannot_reach_other_host_state(host):
    other = host.workspaces / "other"
    other.mkdir()
    (other / "code.py").write_text("another assignment")
    results = host.inside(
        ["list", str(host.state)], ["list", str(host.workspaces)], ["read", str(other / "code.py")],
        ["read", str(host.git_dir / "config")], ["write", str(host.git_dir / "config")],
        ["write", str(host.state / "new")], ["truncate", str(host.key)], ["delete", str(host.key)],
        ["hardlink", str(host.key)], ["write", str(host.worker)], ["list", "/etc"], ["list", "/proc"],
        ["list", "/"], ["list", str(host.scratch)])
    assert [status for status, _ in results] == ["refused"] * len(results)
    assert host.key.read_text() == KEY


@needs_landlock
def test_the_worker_cannot_read_the_service_environment_or_memory(host):
    service = subprocess.Popen(["/bin/sleep", "60"], env={"GITHUB_TOKEN": "synthetic-token"})
    try:
        environ = f"/proc/{service.pid}/environ"
        assert "synthetic-token" in host.bare(["read", environ])[0][1]
        assert [s for s, _ in host.inside(["read", environ], ["ptrace", str(service.pid)])] == ["refused"] * 2
    finally:
        service.send_signal(signal.SIGKILL)
        service.wait()


@needs_landlock
def test_only_listed_variables_reach_the_worker(host):
    given = {"ANTHROPIC_API_KEY": "synthetic-model-key", "GITHUB_TOKEN": "t", "AGENT_OS_CKR6_STATUS_TOKEN": "t",
             "AWS_SECRET_ACCESS_KEY": "t", "NODE_OPTIONS": "--require=/tmp/x", "LD_LIBRARY_PATH": "/tmp",
             "HOME": "/root", "PATH": "/tmp"}
    (_, seen), = host.inside(["env"], env=given)
    assert seen["ANTHROPIC_API_KEY"] == "synthetic-model-key" and seen["PATH"] == "/usr/bin:/bin"
    assert seen["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1", "checkout instructions never reach the worker"
    assert not set(seen) & (set(given) - {"ANTHROPIC_API_KEY", "HOME", "PATH"})
    assert seen["HOME"] == seen["TMPDIR"] and Path(seen["HOME"]).parent == host.scratch


@needs_landlock
def test_each_run_gets_its_own_private_writable_home(host):
    homes = [host.inside(["env"])[0][1]["HOME"] for _ in range(2)]
    assert homes[0] != homes[1]
    assert all(os.stat(home).st_mode & 0o077 == 0 for home in homes)
    note = homes[0] + "/note"
    assert host.inside(["write", note])[0][0] == "refused"  # a later run cannot reach it
    own = "import os, tempfile; os.mkdir(%r); tempfile.mkdtemp = lambda **k: %r" % (
        str(host.scratch / "own"), str(host.scratch / "own"))
    assert host.inside(["write", str(host.scratch / "own" / "note")], setup=own) == [["ok", 7]]


@needs_landlock
def test_an_open_file_is_not_passed_to_the_worker(host):
    fd = os.open(host.key, os.O_RDONLY)
    try:
        assert host.inside(["fd", str(fd)], pass_fds=(fd,)) == [["refused", "OSError"]]
    finally:
        os.close(fd)


@needs_landlock
def test_the_worker_connects_only_to_the_allowed_tcp_port(host):
    with socket.create_server(("127.0.0.1", 0)) as allowed, socket.create_server(("127.0.0.1", 0)) as other:
        ports = [s.getsockname()[1] for s in (allowed, other)]
        steps = (["connect", ports[0]], ["connect", ports[1]], ["listen"])
        assert [s for s, _ in host.bare(*steps)] == ["ok"] * 3
        assert host.inside(*steps, ports=(ports[0],)) == [
            ["ok", None], ["refused", "PermissionError"], ["refused", "PermissionError"]]
        assert host.inside(["connect", ports[0]]) == [["refused", "PermissionError"]]  # default: HTTPS only


@needs_landlock
def test_arguments_and_exit_code_pass_through_and_privileges_do_not(host):
    done = host.launch(["argv"], ["no-new-privs"], extra=["-p", "two words"])
    (_, argv), (_, locked) = json.loads(done.stdout)
    assert done.returncode == 7 and argv[2:] == ["-p", "two words"] and locked == 1


@pytest.mark.parametrize("setup", [
    "s.landlock_abi = lambda: 3", "s.landlock_abi = lambda: 0",
    "s._restrict = lambda *a: (_ for _ in ()).throw(OSError(1, 'refused'))"])
def test_no_worker_starts_without_the_sandbox(host, setup):
    done = host.launch(["write", "ran"], setup=setup)
    assert done.returncode == sandbox.REFUSED and not (host.checkout / "ran").exists()
    assert done.stdout == "" and done.stderr.startswith("coding-worker-sandbox-") and KEY not in done.stderr


def test_no_worker_starts_outside_one_checkout(host):
    for cwd in (host.workspaces, host.state, host.git_dir, Path("/")):
        done = host.launch(["cwd"], cwd=cwd)
        assert done.returncode == sandbox.REFUSED and done.stdout == ""
        assert done.stderr == "coding-worker-sandbox-checkout-invalid\n"


def test_no_worker_starts_when_its_program_is_missing_or_inside_the_checkout(host):
    inside = host.checkout / "claude"
    inside.write_text(HOSTILE)
    inside.chmod(0o755)
    for worker in (host.worker.parent / "missing", inside):
        done = host.launch(["cwd"], worker=worker)
        assert done.returncode == sandbox.REFUSED and done.stdout == ""
        assert done.stderr == "coding-worker-sandbox-executable-invalid\n"


@needs_landlock
def test_the_documented_wrapper_runs_through_the_existing_launcher(host, tmp_path):
    from workflow_scheduler.execution.posix_process_adapter import run_bounded_posix_process

    (text,) = [block for block in re.findall(r"```python\n(.*?)```", README.read_text(), re.S)
               if "coding_worker_sandbox" in block]
    assert text.startswith("#!/opt/agent-os/venv/bin/python -I\n")
    assert 'executable="/opt/agent-os/worker/bin/claude"' in text
    assert 'workspaces="/var/lib/agent-os/workspaces"' in text
    wrapper = tmp_path / "wrapper" / "claude"
    wrapper.parent.mkdir()
    wrapper.write_text(
        text.replace("/opt/agent-os/venv/bin/python -I", sys.executable)
        .replace("import sys\n", f"import sys\n{INSTALLED}", 1)
        .replace("/opt/agent-os/worker/bin/claude", str(host.worker))
        .replace("/var/lib/agent-os/workspaces", str(host.workspaces)))
    wrapper.chmod(0o755)
    outcome = run_bounded_posix_process(
        (str(wrapper), json.dumps([["read", str(host.key)], ["read", "code.py"]])),
        cwd=str(host.checkout), env={"ANTHROPIC_API_KEY": "synthetic"}, timeout_seconds=30)
    assert outcome.return_code == 0, outcome.stderr_text
    assert json.loads(outcome.stdout_text) == [["refused", "PermissionError"], ["ok", "original"]]


# ------------------------------------------------------- is it installed at all?
@pytest.fixture
def installed(host, monkeypatch):
    """The launcher, program and checkout where an owner would have put them."""
    monkeypatch.setattr(sandbox, "PROGRAM", str(host.worker))
    monkeypatch.setattr(sandbox, "WORKSPACES", str(host.workspaces))
    monkeypatch.setattr(sandbox, "landlock_abi", lambda: sandbox.MINIMUM_ABI)
    host.launcher = host.worker.parent.parent / "launcher" / "claude"
    host.launcher.parent.mkdir(mode=0o755)
    host.launcher.write_text(sandbox.LAUNCHER)
    host.launcher.chmod(0o755)
    host.worker.parent.chmod(0o755)
    host.check = lambda: sandbox.require_installed(str(host.launcher), str(host.checkout))
    return host


def test_the_documented_launcher_is_the_one_the_check_accepts(installed):
    assert f"```python\n{sandbox.LAUNCHER}```" in README.read_text(encoding="utf-8")
    assert 'executable="/opt/agent-os/worker/bin/claude"' in sandbox.LAUNCHER
    assert 'workspaces="/var/lib/agent-os/workspaces"' in sandbox.LAUNCHER
    assert installed.check() is None


def _real_program(h):
    h.launcher.write_text(HOSTILE)


def _link_to_the_program(h):
    h.launcher.unlink()
    h.launcher.symlink_to(h.worker)


def _other_workspaces(h):
    h.launcher.write_text(sandbox.LAUNCHER.replace("/var/lib/agent-os/workspaces", "/"))


@pytest.mark.parametrize("mistake, reason", [
    (_real_program, "launcher-not-approved"),
    (_other_workspaces, "launcher-not-approved"),
    (lambda h: h.launcher.write_text(sandbox.LAUNCHER + "\n"), "launcher-not-approved"),
    (lambda h: h.launcher.chmod(0o644), "launcher-not-approved"),
    (_link_to_the_program, "launcher-untrusted"),
    (lambda h: h.launcher.unlink(), "launcher-untrusted"),
    (lambda h: h.launcher.chmod(0o775), "launcher-untrusted"),
    (lambda h: h.launcher.parent.chmod(0o777), "launcher-untrusted"),
    (lambda h: h.worker.unlink(), "executable-invalid"),
    (lambda h: h.worker.chmod(0o644), "executable-invalid"),
    (lambda h: h.worker.chmod(0o777), "executable-untrusted"),
])
def test_an_installation_mistake_is_refused_without_running_anything(installed, mistake, reason):
    mistake(installed)
    with pytest.raises(sandbox.SandboxUnavailable, match=f"^coding-worker-sandbox-{reason}$"):
        installed.check()
    assert list(installed.checkout.iterdir()) == [installed.checkout / "code.py"]


def test_an_old_kernel_or_misplaced_checkout_is_refused_at_startup(installed, monkeypatch):
    with pytest.raises(sandbox.SandboxUnavailable, match="checkout-invalid"):
        sandbox.require_installed(str(installed.launcher), str(installed.git_dir))
    monkeypatch.setattr(sandbox, "landlock_abi", lambda: 3)
    with pytest.raises(sandbox.SandboxUnavailable, match="kernel-unsupported"):
        installed.check()


@needs_landlock
def test_a_large_prompt_reaches_the_confined_worker_unchanged(host):
    """The launcher executes the worker in place, so its standard input is the runner's pipe."""
    import hashlib

    from workflow_scheduler.execution.posix_process_adapter import MAX_STDIN_BYTES, run_bounded_posix_process

    host.worker.write_text("#!/usr/bin/python3\nimport hashlib, sys\n"
                           "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())\n")
    code = (f"import sys\n{INSTALLED}"
            "from agent_os_execution_service.coding_worker_sandbox import main; "
            f"sys.exit(main([], executable={str(host.worker)!r}, workspaces={str(host.workspaces)!r}, "
            f"scratch={str(host.scratch)!r}))")
    data = os.urandom(MAX_STDIN_BYTES)
    done = run_bounded_posix_process([sys.executable, "-c", code], cwd=str(host.checkout),
                                     env={}, stdin_bytes=data, timeout_seconds=60)
    assert (done.return_code, done.stdin_delivered) == (0, True), done.stderr_text
    assert done.stdout_text.strip() == hashlib.sha256(data).hexdigest()
