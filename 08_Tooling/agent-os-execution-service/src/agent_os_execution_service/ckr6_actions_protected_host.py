"""Protected GitHub Actions CKR6 -> existing Scheduler Executor integration.

Only an owner-provisioned, credential-isolated host can instantiate these
bindings. GitHub comments, receipt artifacts and workflow inputs never carry
the provider, store path or publication credential. The candidate source
contains no provider implementation or remote Git writer.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import sys
from types import ModuleType
from typing import Any, Callable

from .ckr6_actions_prewrite import (
    GITHUB_REPOSITORY, GitHubRestTransport, UrllibHttpClient,
    prewrite_decision,
)
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .ckr6_scheduler_dispatch import run_admitted_coding_stage
from .ckr6_mutation_gate import PaginatedIssueCommentReader, _EnvTokenProvider

_MAX_JSON_BYTES = 1024 * 1024
_MAX_HOST_SOURCE_BYTES = 64 * 1024
# Never resolve a provider or executable from comment data or from the PR
# checkout. This path is managed by the owner of the protected runner.
_HOST_BINDINGS_FILE = Path("/opt/agent-os/ckr6_host_bindings.py")


class ProtectedHostBlocked(ValueError):
    """No coding launch has been authorized."""


@dataclass(frozen=True, slots=True)
class ExecutionBindings:
    repository: Any
    scheduler_claim: dict[str, object]
    worker_request: Any
    provider_invoke: Callable[..., Any]
    verify_result: Callable[..., bool]
    # Required for a ``sufficient`` CKR6 result; absent ports fail closed there and are unused for ``not-needed``.
    guidance_reader: Callable[[str], Any] | None = None
    guided_launcher: Callable[..., Any] | None = None
    # Host-owned read-only provider receipt used for original-claim recovery.
    read_result: Callable[..., Any] | None = None
    # Explicit owner-installed private GitHub guidance binding, never from PR data.
    private_guidance_binding: Any | None = None


def run_guarded_host(
    event: object,
    receipt: object,
    *,
    transport: Any,
    reader: Any,
    host: Any,
) -> Any:
    """Require fresh canonical CKR6, then one owner-provisioned Scheduler claim.

    This must run in the protected environment, not in a PR-controlled
    Actions job. The host supplies the exact preexisting, owner-approved
    Scheduler record and a qualified non-Claude worker implementation.
    """
    if not receipt_is_admitted(receipt, event):
        raise ProtectedHostBlocked("ckr6-host-receipt-not-admitted")
    # Receipt artifact is not authority: repeat canonical live GitHub reads
    # before calling the privileged host even to fetch a task descriptor.
    if prewrite_decision(event, transport=transport, reader=reader) != receipt:
        raise ProtectedHostBlocked("ckr6-host-current-admission-refused")
    load = getattr(host, "load_admitted_execution", None)
    if not callable(load):
        raise ProtectedHostBlocked("ckr6-host-provider-not-installed")
    # The owner loader may use admitted identity as a lookup key, but cannot
    # mutate the independently checked receipt passed to the Scheduler.
    bindings = load(deepcopy(receipt))
    if (type(bindings) is not ExecutionBindings
            or not callable(bindings.provider_invoke)
            or not callable(bindings.verify_result)):
        raise ProtectedHostBlocked("ckr6-host-bindings-invalid")
    launcher = bindings.guided_launcher
    if bindings.private_guidance_binding is not None:
        from .ckr6_private_coder_delivery import (
            PrivateGuidanceReadBinding, bind_private_guidance_to_coding_worker,
        )
        if (type(bindings.private_guidance_binding) is not PrivateGuidanceReadBinding
                or not callable(launcher) or not callable(bindings.guidance_reader)):
            raise ProtectedHostBlocked("ckr6-private-guidance-bindings-invalid")
        launcher = bind_private_guidance_to_coding_worker(
            event=event, public_transport=transport, public_reader=reader,
            private_binding=bindings.private_guidance_binding,
            guided_launcher=launcher,
        )
    # Coding only. The original assignment resumes through its own completion
    # sweep (``AssignmentCompletion``) when independent QA arrives.
    return run_admitted_coding_stage(
        receipt, event, scheduler_claim=dict(bindings.scheduler_claim)
        if type(bindings.scheduler_claim) is dict else bindings.scheduler_claim,
        worker_request=bindings.worker_request, repository=bindings.repository,
        transport=transport, reader=reader,
        provider_invoke=bindings.provider_invoke,
        verify_result=bindings.verify_result,
        guidance_reader=bindings.guidance_reader,
        guided_launcher=launcher,
        read_result=bindings.read_result,
    )


def _strict_input_json(raw: bytes) -> object:
    """Reject duplicate keys, non-finite numbers, huge integers and deep JSON."""
    def object_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate key")
            value[key] = item
        return value

    def integer(text: str) -> int:
        if len(text) > 64:
            raise ValueError("oversized integer")
        return int(text)

    def constant(_text: str) -> None:
        raise ValueError("non-finite constant")

    try:
        return json.loads(raw, object_pairs_hook=object_pairs,
                          parse_int=integer, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ProtectedHostBlocked("ckr6-host-input-json-invalid") from None


def _read_bounded_json(path: str) -> object:
    file = Path(path)
    # lstat every component: no parent directory may redirect reads through
    # a symlink, including paths below RUNNER_TEMP or GITHUB_EVENT_PATH.
    for parent in (file, *file.parents):
        try:
            if stat.S_ISLNK(os.lstat(parent).st_mode):
                raise ProtectedHostBlocked("ckr6-host-input-symlink")
        except OSError:
            raise ProtectedHostBlocked("ckr6-host-input-unavailable") from None
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        fd = os.open(file, flags)
    except OSError:
        raise ProtectedHostBlocked("ckr6-host-input-unavailable") from None
    try:
        observed = os.fstat(fd)
        if not stat.S_ISREG(observed.st_mode):
            raise ProtectedHostBlocked("ckr6-host-input-not-regular")
        if not 0 < observed.st_size <= _MAX_JSON_BYTES:
            raise ProtectedHostBlocked("ckr6-host-input-size-invalid")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(_MAX_JSON_BYTES + 1)
        if not 0 < len(raw) <= _MAX_JSON_BYTES:
            raise ProtectedHostBlocked("ckr6-host-input-size-invalid")
        return _strict_input_json(raw)
    finally:
        if fd >= 0:
            os.close(fd)


def _load_protected_host() -> Any:
    """The owner-installed CKR6 host bindings."""
    return load_owner_installed_module(_HOST_BINDINGS_FILE)


def require_owner_installed(path: Path) -> None:
    """Check the fixed private host module and every directory ancestor.

    Files with group/other read or execute permission are refused. A file
    owned by the worker process does NOT prove that process isolation exists.
    """
    if type(path) is not Path or path != _HOST_BINDINGS_FILE or not path.is_absolute():
        raise ProtectedHostBlocked("ckr6-host-installation-untrusted")
    try:
        file = os.lstat(path)
        ancestors = [os.lstat(parent) for parent in path.parents]
    except OSError:
        raise ProtectedHostBlocked("ckr6-host-installation-missing") from None
    owners = {0, os.geteuid()}
    if (not stat.S_ISREG(file.st_mode)
            or file.st_uid not in owners
            or file.st_nlink != 1
            or stat.S_IMODE(file.st_mode) & 0o177
            or any(not stat.S_ISDIR(a.st_mode) or a.st_uid not in owners
                   or stat.S_IMODE(a.st_mode) & 0o022 for a in ancestors)):
        raise ProtectedHostBlocked("ckr6-host-installation-untrusted")


def load_owner_installed_module(path: Path) -> Any:
    """Load only the fixed owner-installed module; no checkout or pycache.

    Reading an inode-bound file prevents switching the source between
    ownership validation and execution. Import side effects remain privileged;
    real host isolation must be proved separately at deployment.
    """
    require_owner_installed(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
        try:
            before = os.lstat(path)
            observed = os.fstat(fd)
            if (not stat.S_ISREG(observed.st_mode) or observed.st_ino != before.st_ino
                    or observed.st_dev != before.st_dev or observed.st_nlink != 1
                    or observed.st_uid not in {0, os.geteuid()}
                    or stat.S_IMODE(observed.st_mode) & 0o177
                    or not 0 < observed.st_size <= _MAX_HOST_SOURCE_BYTES):
                raise ProtectedHostBlocked("ckr6-host-installation-untrusted")
            with os.fdopen(fd, "rb") as opened:
                fd = -1
                source = opened.read(_MAX_HOST_SOURCE_BYTES + 1)
        finally:
            if fd >= 0:
                os.close(fd)
        if not 0 < len(source) <= _MAX_HOST_SOURCE_BYTES:
            raise ProtectedHostBlocked("ckr6-host-installation-invalid")
        name = "agent_os_protected_ckr6_bindings"
        if name in sys.modules:
            raise ProtectedHostBlocked("ckr6-host-installation-untrusted")
        module = ModuleType(name)
        module.__file__ = str(path)
        sys.modules[name] = module
        try:
            exec(compile(source, str(path), "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise ProtectedHostBlocked("ckr6-host-installation-invalid") from None
        return module
    except OSError:
        raise ProtectedHostBlocked("ckr6-host-installation-invalid") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    stage_attempted = False
    try:
        if (os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY
                or os.getenv("GITHUB_EVENT_NAME") != "issue_comment"
                or os.getenv("GITHUB_REF") != "refs/heads/main"
                or os.getenv("RUNNER_ENVIRONMENT") != "self-hosted"):
            raise ProtectedHostBlocked("ckr6-host-event-not-trusted")
        event = _read_bounded_json(args.event)
        receipt = _read_bounded_json(args.receipt)
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            raise ProtectedHostBlocked("ckr6-host-github-read-token-missing")
        transport = GitHubRestTransport(
            UrllibHttpClient(timeout=15, max_response_bytes=4 * 1024 * 1024),
            repository=GITHUB_REPOSITORY, token_source=lambda: token,
        )
        reader = PaginatedIssueCommentReader(token_provider=_EnvTokenProvider({"GITHUB_TOKEN": token}))
        # Fail before loading the protected host for an invalid receipt.
        if not receipt_is_admitted(receipt, event):
            raise ProtectedHostBlocked("ckr6-host-receipt-not-admitted")
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            raise ProtectedHostBlocked("ckr6-host-current-admission-refused")
        # Keep the Actions token only for the independently bound read transport.
        # The separate coding provider must run without inherited GitHub
        # credentials; only the owner-installed host can enforce OS isolation.
        # The owner module and provider do not inherit the Actions credential
        # through the process environment. Both read ports retain the one
        # captured token for this job; rotation requires a new invocation.
        os.environ.pop("GITHUB_TOKEN", None)
        # Importing owner code itself can have side effects. Once privileged
        # host loading begins, execution status is no longer provably false.
        stage_attempted = True
        host = _load_protected_host()
        outcome = run_guarded_host(
            deepcopy(event), deepcopy(receipt),
            transport=transport, reader=reader, host=host,
        )
        status = getattr(outcome, "status", None)
        if type(status) is not str or status != "pass":
            raise ProtectedHostBlocked("ckr6-host-execution-not-passed")
        print(json.dumps({"status": "pass", "worker_executed": True,
                          "github_write_authorized": False}, sort_keys=True))
        return 0
    except BaseException:
        # After entering the stage, failure cannot prove no worker started.
        # Report unknown rather than a false negative execution claim.
        print(json.dumps({"status": "blocked",
                          "worker_executed": None if stage_attempted else False,
                          "github_write_authorized": False}, sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
