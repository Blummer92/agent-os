"""Read-only proof that this host could run ``reconcile`` safely.

Every check names one fact the lifecycle relies on and reports pass or a finite
reason. A pass is evidence about this process: run it as a one-off unit with the
settings of the reconcile unit, because a login shell has another cgroup, other
permissions and other credentials. It changes nothing and authorizes nothing.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import importlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from urllib.parse import quote

from ..ckr6_actions_protected_host import _HOST_BINDINGS_FILE, require_owner_installed
from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..ckr6_scheduler_dispatch import require_protected_store_file
from ..coding_worker_sandbox import MINIMUM_ABI, landlock_abi, require_installed
from . import installed_assignment as installed
from .autonomous_dispatch import DurableHeadDispatcher
from .config import Ckr6Mode, load_config

CHECKOUT = Path("/opt/agent-os/checkout")
ENVIRONMENT = Path(sys.prefix)
_INSTALLER_UID = 0
_SOURCES = ("agent_os_execution_service", "workflow_scheduler", "scripts")
_STORE_TABLES = frozenset({
    "workflows", "tasks", "approval_requests", "audit_log",
    "coding_worker_claim_holders", "coding_worker_dispatch_authorizations"})
_WORKER_CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
_REASON = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}")


class CheckFailed(ValueError):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise CheckFailed(reason)


def _installed_source(qualified_sha: str) -> None:
    """The running code is an unmodified checkout of the qualified commit that only root can change."""
    from ..coding_worker_workspace import _GIT_ENV

    _require(re.fullmatch(r"[0-9a-f]{40}", qualified_sha) is not None, "qualified-sha-invalid")
    root = os.path.realpath(CHECKOUT)
    _require(root == str(CHECKOUT) and os.path.isdir(root), "checkout-missing")
    for name in _SOURCES:
        # An editable install adds a placeholder that is not a path.
        paths = [os.path.realpath(path) for path in importlib.import_module(name).__path__
                 if os.path.isabs(path)]
        _require(bool(paths) and all(path.startswith(root + "/") for path in paths),
                 "imported-source-outside-checkout")

    def owned(path: str) -> None:
        info = os.lstat(path)
        _require(info.st_uid == _INSTALLER_UID
                 and (stat.S_ISLNK(info.st_mode) or not stat.S_IMODE(info.st_mode) & 0o022),
                 "checkout-not-installer-owned")

    def unreadable(error: OSError) -> None:
        raise error

    # The checkout, and the environment whose files decide what is imported.
    for tree in (root, os.path.realpath(ENVIRONMENT)):
        owned(tree)
        for folder, folders, files in os.walk(tree, onerror=unreadable):
            for name in (*folders, *files):
                owned(os.path.join(folder, name))
        for parent in Path(tree).parents:
            info = os.lstat(parent)
            # Whoever can rename an entry of an ancestor can replace the whole tree.
            _require(info.st_uid in (0, _INSTALLER_UID)
                     and (bool(info.st_mode & stat.S_ISVTX) or not stat.S_IMODE(info.st_mode) & 0o022),
                     "checkout-ancestor-untrusted")

    def git(*args: str) -> str:
        # The owner is root, not this user, which Git refuses unless told to trust it.
        return subprocess.run(
            ["git", "-c", f"safe.directory={root}", "-c", "core.fsmonitor=false",
             "-c", "core.hooksPath=/dev/null", "-C", root, *args],
            env=_GIT_ENV, capture_output=True, text=True, timeout=60, check=True).stdout.strip()

    _require(git("rev-parse", "--verify", "HEAD") == qualified_sha, "checkout-not-qualified-commit")
    _require(git("status", "--porcelain=v1", "--untracked-files=all") == "", "checkout-modified")


def _sandbox() -> None:
    _require(landlock_abi() >= MINIMUM_ABI, "landlock-unsupported")
    require_installed(installed.WORKER_LAUNCHER, str(installed.ROOT / "workspaces" / "current"))


def _cgroup() -> None:
    from workflow_scheduler.repository import current_holder_cgroup

    _require(current_holder_cgroup() is not None, "own-cgroup-unknown-or-root")


def _scheduler_store() -> None:
    """Read-only: opening the repository itself would create or migrate the file."""
    path = str(installed._scheduler_file())
    _require(os.path.lexists(path), "ckr6-scheduler-store-missing")
    require_protected_store_file(path)
    assignment = installed.read_assignment()
    connection = sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        _require(_STORE_TABLES <= tables, "ckr6-scheduler-store-lost")
        _require(assignment is None or connection.execute(
            "SELECT 1 FROM tasks WHERE id = ?", (assignment.worker_request.task_id,)).fetchone() is not None,
            "ckr6-scheduler-store-lost")
    finally:
        connection.close()


def _directories() -> None:
    installed._output_journal()  # private, and owned by this user
    for name in ("workspaces", "workspace-git", "audit"):
        try:
            info = os.lstat(installed.ROOT / name)
        except FileNotFoundError:
            raise CheckFailed(f"{name}-missing") from None
        _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                 and not stat.S_IMODE(info.st_mode) & 0o077, f"{name}-untrusted")


def _identities(env: Mapping[str, str]) -> None:
    from .autonomous_cli import _qa_identity, _qa_dispatch_actors, _status_writer_id

    _qa_identity(env)
    # A ready host must have the same authenticated QA dispatch actors
    # that qa-attest later enforces, or its preflight result is misleading.
    _qa_dispatch_actors(env)
    _status_writer_id(env)
    _require(bool(env.get("AGENT_OS_CKR6_STATUS_WRITER", "").strip()), "agent_os_ckr6_status_writer-missing")


def _worker_credential(env: Mapping[str, str]) -> None:
    _require(any(env.get(name, "").strip() for name in _WORKER_CREDENTIALS), "worker-credential-missing")


def _protected_stores(env: Mapping[str, str]) -> None:
    from .autonomous_cli import _protected_store, _qa_store, _state_dir

    state = _state_dir(env)
    # Building the store compares the two filesystems; the page read opens both files.
    _protected_store(state, env, lambda _record: False).active_targets_page(limit=1)
    with DurableHeadDispatcher(state / "heads.db")._connect():
        pass
    _qa_store(env).get("preflight", "0" * 40)


def _keys(env: Mapping[str, str]) -> None:
    from .autonomous_cli import _key, _qa_key

    keys = [_key(env, "AGENT_OS_CKR6_APPROVAL_KEY_FILE"), _key(env, "AGENT_OS_CKR6_RECEIPT_KEY_FILE"),
            _qa_key(env)]
    if env.get("AGENT_OS_CKR6_WEBHOOK_SECRET_FILE"):
        keys.append(_key(env, "AGENT_OS_CKR6_WEBHOOK_SECRET_FILE"))
    _require(len(set(keys)) == len(keys), "keys-shared")


def _tokens(env: Mapping[str, str]) -> None:
    # As in reconcile: the process that launches the worker never holds the write credential.
    _require(not env.get("AGENT_OS_CKR6_PUBLISH_TOKEN"), "publish-token-not-allowed")
    held = [env.get(name, "").strip() for name in
            ("GITHUB_TOKEN", "AGENT_OS_CKR6_STATUS_TOKEN", "NOTION_TOKEN")]
    _require(all(held), "token-missing")
    held += [value for value in (env.get("AGENT_OS_QA_STATUS_TOKEN", "").strip(),) if value]
    _require(len(set(held)) == len(held), "tokens-shared")


def _configuration(env: Mapping[str, str]) -> None:
    config = load_config(env)
    _require(config.enabled, "config-disabled")
    _require(config.ceiling is Ckr6Mode.OBSERVE, "config-ceiling-not-observe")
    _require(config.allowed_repositories == (GITHUB_REPOSITORY,), "config-repository-unexpected")


def _reason(error: Exception) -> str:
    """The check's own finite reason, never a path, a command line or file content."""
    text = str(error)
    return text if isinstance(error, (ValueError, RuntimeError)) and _REASON.fullmatch(text) else "check-unavailable"


def host_preflight(env: Mapping[str, str], *, qualified_sha: str) -> tuple[dict[str, object], ...]:
    """One result per named check. All of them always run."""
    checks: tuple[tuple[str, Callable[[], object]], ...] = (
        ("installed-source", lambda: _installed_source(qualified_sha)),
        ("worker-sandbox", _sandbox),
        ("own-cgroup", _cgroup),
        ("scheduler-store", _scheduler_store),
        ("directories", _directories),
        ("host-bindings", lambda: require_owner_installed(_HOST_BINDINGS_FILE)),
        ("protected-stores", lambda: _protected_stores(env)),
        ("keys", lambda: _keys(env)),
        ("identities", lambda: _identities(env)),
        ("tokens", lambda: _tokens(env)),
        ("worker-credential", lambda: _worker_credential(env)),
        ("configuration", lambda: _configuration(env)),
    )
    results = []
    for name, check in checks:
        try:
            check()
            results.append({"check": name, "passed": True, "reason": None})
        except Exception as error:  # noqa: BLE001 - every failure is a failed check
            results.append({"check": name, "passed": False, "reason": _reason(error)})
    return tuple(results)


__all__ = ["host_preflight"]
