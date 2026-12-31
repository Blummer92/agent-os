"""Confine one coding worker to its checkout, then become it.

The worker runs as the service user, who can read the signing keys. An installed
``claude`` wrapper calls ``main``, which uses Landlock to give the process, and
everything it starts, only: its checkout and a new private home (read and write),
the system's programs and libraries (read), and outgoing TCP to the HTTPS port.
Landlock needs no root, no setuid helper and no user namespace. A process can
never lift it. If any part of it is unavailable, no worker starts.

``require_installed`` is the host's check, before it uses a claim, that the worker
path really is this launcher and not the Claude program itself.

Not covered: the worker holds its own model credential and may send data to any
HTTPS server or by UDP, so this is not an egress firewall. Before Landlock ABI 6
it can also signal other processes of the same user.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import struct
import sys
import tempfile

MINIMUM_ABI = 4  # Linux 6.7: the first with network rules
REFUSED = 126
PROGRAM = "/opt/agent-os/worker/bin/claude"
WORKSPACES = "/var/lib/agent-os/workspaces"
# The whole file the owner installs as ``/opt/agent-os/worker/claude``.
LAUNCHER = f"""\
#!/opt/agent-os/venv/bin/python -I
import sys
from agent_os_execution_service.coding_worker_sandbox import main

sys.exit(main(
    sys.argv[1:],
    executable="{PROGRAM}",
    workspaces="{WORKSPACES}"))
"""
_CREATE, _ADD, _ENFORCE = 444, 445, 446  # landlock_* system call numbers
_RULE_PATH, _RULE_PORT = 1, 2
_EXECUTE, _WRITE, _READ, _LIST, _TRUNCATE = 1 << 0, 1 << 1, 1 << 2, 1 << 3, 1 << 14
_ALL_FILE = (1 << 15) - 1  # every file right known to ABI 4
_FILE_ONLY = _EXECUTE | _WRITE | _READ | _TRUNCATE
_BIND, _CONNECT = 1, 2
_SCOPES = 3  # abstract sockets and signals, ABI 6

_SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/ssl", "/etc/ca-certificates",
           "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/gai.conf", "/etc/localtime",
           "/etc/passwd", "/etc/group", "/dev/zero", "/dev/random", "/dev/urandom")
_PASSED_ON = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_MODEL")


class SandboxUnavailable(RuntimeError):
    """The worker could not be confined, so it was not started."""


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _call(number: int, *args: object) -> int:
    result = _libc().syscall(ctypes.c_long(number), *args)
    if result < 0:
        raise OSError(ctypes.get_errno(), "landlock")
    return result


def landlock_abi() -> int:
    """The kernel's Landlock version, or 0 where it is absent or switched off."""
    try:
        return _call(_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    except (OSError, AttributeError):
        return 0


def _restrict(writable: tuple[str, ...], readable: tuple[str, ...], ports: tuple[int, ...], abi: int) -> None:
    attributes = struct.pack("=QQQ", _ALL_FILE, _BIND | _CONNECT, _SCOPES if abi >= 6 else 0)
    ruleset = _call(_CREATE, attributes, ctypes.c_size_t(len(attributes)), ctypes.c_uint32(0))

    def allow(kind: int, rule: bytes) -> None:
        _call(_ADD, ctypes.c_int(ruleset), ctypes.c_int(kind), rule, ctypes.c_uint32(0))

    def allow_path(path: str, rights: int) -> None:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            allow(_RULE_PATH, struct.pack("=Qi", rights if os.path.isdir(path) else rights & _FILE_ONLY, fd))
        finally:
            os.close(fd)

    for path in writable:
        allow_path(path, _ALL_FILE)
    for path in readable:
        allow_path(path, _READ | _LIST | _EXECUTE)
    allow_path("/dev/null", _READ | _WRITE)
    for port in ports:
        allow(_RULE_PORT, struct.pack("=QQ", _CONNECT, port))
    if _libc().prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "no-new-privs")
    _call(_ENFORCE, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    os.close(ruleset)


def _inside(path: str, root: str) -> bool:
    return path != root and os.path.commonpath((path, root)) == root


def _checked(executable: str, workspaces: str, checkout: str) -> tuple[str, str, int]:
    """The real program, the real checkout and the Landlock version, or no worker at all."""
    program, root, checkout = (os.path.realpath(p) for p in (executable, workspaces, checkout))
    if not _inside(checkout, root):
        raise SandboxUnavailable("coding-worker-sandbox-checkout-invalid")
    if not os.path.isfile(program) or not os.access(program, os.X_OK) or _inside(program, root):
        raise SandboxUnavailable("coding-worker-sandbox-executable-invalid")
    abi = landlock_abi()
    if abi < MINIMUM_ABI:
        raise SandboxUnavailable("coding-worker-sandbox-kernel-unsupported")
    return program, checkout, abi


def require_installed(launcher: str, checkout: str) -> None:
    """Refuse unless ``launcher`` is exactly ``LAUNCHER`` and could confine a worker here.

    The file is compared, never run: at this path the Claude program itself would
    start unconfined.
    """
    from .ckr6_actions_protected_host import ProtectedHostBlocked, require_owner_service_file

    def trusted(path: str, reason: str) -> None:
        try:
            require_owner_service_file(Path(path))
        except ProtectedHostBlocked:
            raise SandboxUnavailable(reason) from None

    trusted(launcher, "coding-worker-sandbox-launcher-untrusted")
    approved = LAUNCHER.encode()
    try:
        with open(launcher, "rb") as file:
            same = file.read(len(approved) + 1) == approved
    except OSError:
        same = False
    if not same or not os.access(launcher, os.X_OK):
        raise SandboxUnavailable("coding-worker-sandbox-launcher-not-approved")
    program, _, _ = _checked(PROGRAM, WORKSPACES, checkout)
    trusted(program, "coding-worker-sandbox-executable-untrusted")


def _launch(argv: list[str], executable: str, workspaces: str, scratch: str, ports: tuple[int, ...]) -> None:
    program, checkout, abi = _checked(executable, workspaces, os.getcwd())
    home = os.path.realpath(tempfile.mkdtemp(prefix="agent-os-worker-", dir=scratch))
    environment = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    environment.update(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=home, TMPDIR=home, CLAUDE_CODE_TMPDIR=home,
                       DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                       # The checkout is pull-request content: its CLAUDE.md,
                       # CLAUDE.local.md and .claude/rules are instructions the
                       # worker must not take. The packet and the assessed
                       # lessons are its instructions.
                       CLAUDE_CODE_DISABLE_CLAUDE_MDS="1")
    _restrict((checkout, home), (program, *filter(os.path.exists, _SYSTEM)), ports, abi)
    # Landlock does not cover files that are already open.
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))
    os.execve(program, [program, *argv], environment)


def main(argv: list[str], *, executable: str, workspaces: str, scratch: str = "/tmp",
         ports: tuple[int, ...] = (443,)) -> int:
    """Run ``executable`` with ``argv`` in the current checkout. Returns only if it was not started."""
    try:
        _launch(argv, executable, workspaces, scratch, ports)
    except SandboxUnavailable as error:
        print(error, file=sys.stderr)
    except OSError:
        print("coding-worker-sandbox-setup-failed", file=sys.stderr)
    return REFUSED


__all__ = ["LAUNCHER", "MINIMUM_ABI", "REFUSED", "SandboxUnavailable", "landlock_abi", "main",
           "require_installed"]
