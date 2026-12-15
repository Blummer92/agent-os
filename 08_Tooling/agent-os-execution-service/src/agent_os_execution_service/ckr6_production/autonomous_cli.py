"""Trusted-host entrypoint for direct CKR6 autonomy (not a deployment).

    python -m agent_os_execution_service.ckr6_production.autonomous_cli COMMAND

Commands
  bootstrap                         create the protected SQLite stores once
  owner-record --proposal F --owner LOGIN [--revoke]
                                    print the record the OWNER must author on the
                                    linked issue (no I/O; the owner's act grants)
  register --proposal F             install the approval iff the owner record is current
  receive-webhook --event F --signature HMAC
                                    verify one GitHub PR wake and dispatch the live head;
                                    requires a protected host and owner authorization
  reconcile                         adopt approved host-intake tasks, detect live heads,\n                                    request producer runs,
                                    publish independently verified exact-head status
  verify-completed --pr N --head SHA  verify protected completion without a status writer
  trusted-admission --event PATH    evaluate the landing check with protected completion;
                                    no status writes; run only from a pinned trusted install
  produce --pr N --run-id ID --artifact PATH
                                    producer workflow step (GITHUB_RUN_ID); never
                                    receives the status-writer credential

Environment (trusted host / trusted runner only)
  AGENT_OS_CKR6_AUTONOMY=enabled     kill switch; any other value exits 3
  AGENT_OS_CKR6_STATE_DIR            absolute private (0700) directory
  AGENT_OS_CKR6_WITNESS_FILE         independent durable SQLite commitment file,
                                    on a different filesystem and restore domain
  AGENT_OS_CKR6_APPROVAL_KEY_FILE    32-byte key file (0600)
  AGENT_OS_CKR6_RECEIPT_KEY_FILE     32-byte key file (0600)
  AGENT_OS_CKR6_INTAKE=enabled      opt-in host-owned intake enumeration; default off\n  AGENT_OS_CKR6_WEBHOOK_SECRET_FILE  independent 32-byte HMAC key file (0600);
                                    receive-webhook only, never a PR runner secret
  GITHUB_TOKEN                       read credential (+ actions:write to dispatch)
  AGENT_OS_CKR6_STATUS_TOKEN         statuses:write credential (host only)
  AGENT_OS_CKR6_STATUS_WRITER        dedicated bot login (host only)
  AGENT_OS_CKR6_STATUS_WRITER_ID     immutable provider account ID (host only)
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
from typing import Callable, Mapping

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..host_github_read_transport import HostGitHubReadTransport
from .autonomous_dispatch import DurableHeadDispatcher
from .autonomous_service import Ckr6AutonomyService, ReconcileInventoryIncomplete
from .github_transport import GitHubRestTransport, GitHubTransportError, env_token_source
from .http import UrllibHttpClient
from .owner_authorization import (
    OwnerAuthorizedIntake, owner_authorization_comment, strict_owner_read_json,
)
from .protected_state import ProtectedApprovalState
from .task_approval import ScopedTaskApproval

_EXIT_BLOCKED, _EXIT_DISABLED, _EXIT_CONFIG = 1, 3, 4


class ConfigError(RuntimeError):
    pass


def _key(env: Mapping[str, str], name: str) -> bytes:
    path = Path(env.get(name, ""))
    try:
        info = os.lstat(path)
        if (not path.is_absolute() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o177):
            raise ConfigError(f"{name.lower()}-untrusted")
        data = path.read_bytes()
    except OSError:
        raise ConfigError(f"{name.lower()}-unavailable") from None
    if len(data) != 32:
        raise ConfigError(f"{name.lower()}-invalid")
    return data


def _state_dir(env: Mapping[str, str]) -> Path:
    path = Path(env.get("AGENT_OS_CKR6_STATE_DIR", ""))
    if not path.is_absolute():
        raise ConfigError("agent_os_ckr6_state_dir-invalid")
    return path


def _protected_store(state: Path, env: Mapping[str, str],
                     original_is_active: Callable[[bytes], bool]) -> ProtectedApprovalState:
    witness = Path(env.get("AGENT_OS_CKR6_WITNESS_FILE", ""))
    if not witness.is_absolute() or not witness.name:
        raise ConfigError("ckr6-protected-witness-configuration-required")
    return ProtectedApprovalState(state / "approvals.db", original_is_active=original_is_active,
                                  witness_file=witness)


def _no_credential() -> str:
    raise GitHubTransportError("github-status-credential-not-provided")


def build_service(env: Mapping[str, str], *, with_status_writer: bool,
                  verify_status_writer: bool = False) -> Ckr6AutonomyService:
    state = _state_dir(env)
    approval_key = _key(env, "AGENT_OS_CKR6_APPROVAL_KEY_FILE")
    receipt_key = _key(env, "AGENT_OS_CKR6_RECEIPT_KEY_FILE")
    http = UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024)
    read = GitHubRestTransport(http, repository=GITHUB_REPOSITORY,
                               token_source=env_token_source(env))
    status_source = _no_credential
    if with_status_writer:
        status_source = env_token_source({"GITHUB_TOKEN": env.get("AGENT_OS_CKR6_STATUS_TOKEN", "")})
    status = GitHubRestTransport(http, repository=GITHUB_REPOSITORY, token_source=status_source)
    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    intake = OwnerAuthorizedIntake(
        transport=HostGitHubReadTransport(read_json=strict_owner_read_json(read.read_json)),
        key=approval_key, clock=clock)
    store = _protected_store(state, env, intake.original_is_active)
    writer = env.get("AGENT_OS_CKR6_STATUS_WRITER", "") or "status-writer-not-configured"
    writer_id = None
    if with_status_writer or verify_status_writer:
        raw_id = env.get("AGENT_OS_CKR6_STATUS_WRITER_ID", "")
        if (not raw_id or len(raw_id) > 20 or not raw_id.isascii()
                or not raw_id.isdecimal() or raw_id[0] == "0"):
            raise ConfigError("agent_os_ckr6_status_writer_id-invalid")
        writer_id = int(raw_id)
    service = Ckr6AutonomyService(
        transport=read, status_transport=status, store=store,
        dispatcher=DurableHeadDispatcher(state / "heads.db"), intake=intake,
        approval_key=approval_key, receipt_key=receipt_key, clock=clock,
        status_writer_login=writer, status_writer_id=writer_id)
    _install_continuation(env, service)
    return service


def _install_continuation(env: Mapping[str, str], service: Ckr6AutonomyService) -> None:
    """Default off. Only the fixed owner-installed host bindings may continue.

    The bindings module (never a checkout or PR payload) supplies the existing
    Scheduler claim guard, coding callback and completion ports. A configured
    but missing or invalid installation is a configuration error, never a
    silent fallback to the non-continuing service.
    """
    flag = env.get("AGENT_OS_CKR6_CONTINUATION", "")
    if flag in ("", "disabled"):
        return
    if flag != "enabled":
        raise ConfigError("agent_os_ckr6_continuation-invalid")
    from ..ckr6_actions_protected_host import _load_protected_host

    try:
        load = getattr(_load_protected_host(), "load_autonomous_continuation", None)
        if not callable(load):
            raise ConfigError("agent_os_ckr6_continuation-bindings-missing")
        load(service)
    except ConfigError:
        raise
    except Exception:
        raise ConfigError("agent_os_ckr6_continuation-unavailable") from None
    if (service._on_verified_head is None or service._scheduler_claim_ready is None
            or service._completion is None
            or not all(callable(getattr(service._completion, name, None))
                       for name in ("after_coding", "terminal"))):
        raise ConfigError("agent_os_ckr6_continuation-not-installed")


def _reconcile_owner_intake(service: Ckr6AutonomyService, env: Mapping[str, str]) -> tuple[dict[str, object], ...]:
    """Adopt only authenticated, protected-host proposals; never mint grants.

    Proposals are enumerated by the fixed owner-installed host binding, not
    a PR, webhook, comment, command argument, or untrusted checkout.
    The existing owner authorization reader rechecks each exact proposal.
    """
    mode = env.get("AGENT_OS_CKR6_INTAKE", "disabled")
    if mode in ("", "disabled"):
        return ()
    if mode != "enabled":
        raise ConfigError("ckr6-intake-mode-invalid")
    from ..ckr6_actions_protected_host import _load_protected_host
    try:
        callback = getattr(_load_protected_host(), "list_autonomous_intake_proposals", None)
    except Exception:
        raise ConfigError("ckr6-intake-installation-unavailable") from None
    if not callable(callback):
        raise ConfigError("ckr6-intake-listing-not-installed")
    try:
        proposals = callback()
    except Exception:
        raise ConfigError("ckr6-intake-listing-unavailable") from None
    if type(proposals) not in (tuple, list) or len(proposals) > 100:
        raise ConfigError("ckr6-intake-inventory-invalid")
    unique: dict[int, ScopedTaskApproval] = {}
    task_ids: set[str] = set()
    for proposal in proposals:
        if type(proposal) is not ScopedTaskApproval:
            raise ConfigError("ckr6-intake-proposal-invalid")
        old = unique.get(proposal.pr_number)
        if old is not None and old != proposal:
            raise ConfigError("ckr6-intake-proposal-conflict")
        if old is None and proposal.task_id in task_ids:
            raise ConfigError("ckr6-intake-task-conflict")
        unique[proposal.pr_number] = proposal
        task_ids.add(proposal.task_id)
    results = []
    for pr in sorted(unique):
        state = service.reconcile_owner_intake(unique[pr])
        results.append({
            "pr_number": pr, "state": state,
            "execution_authorized": False, "merge_authorized": False,
        })
    return tuple(results)

def _proposal(path: str) -> ScopedTaskApproval:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or type(raw.get("allowed_paths")) is not list:
        raise ConfigError("proposal-invalid")
    return ScopedTaskApproval(**{**raw, "allowed_paths": tuple(raw["allowed_paths"])})


def _emit(value: object) -> None:
    print(json.dumps(value, sort_keys=True, default=str))


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="ckr6-autonomy")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bootstrap")
    record = sub.add_parser("owner-record")
    record.add_argument("--proposal", required=True)
    record.add_argument("--owner", required=True)
    record.add_argument("--revoke", action="store_true")
    sub.add_parser("register").add_argument("--proposal", required=True)
    wake = sub.add_parser("receive-webhook", help="Authenticated PR wake on the protected host")
    wake.add_argument("--event", required=True)
    wake.add_argument("--signature", required=True)
    sub.add_parser("reconcile")
    verify = sub.add_parser("verify-completed")
    verify.add_argument("--pr", type=int, required=True)
    verify.add_argument("--head", required=True)
    admission = sub.add_parser("trusted-admission", help="Run CKR6 gate on the protected host only")
    admission.add_argument("--event", required=True)
    produce = sub.add_parser("produce")
    produce.add_argument("--pr", type=int, required=True)
    produce.add_argument("--run-id", required=True)
    produce.add_argument("--artifact", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "owner-record":
            print(owner_authorization_comment(
                _proposal(args.proposal), owner_login=args.owner,
                execution_authorized=not args.revoke))
            return 0
        if env.get("AGENT_OS_CKR6_AUTONOMY") != "enabled":
            _emit({"state": "disabled"})
            return _EXIT_DISABLED
        if args.command == "bootstrap":
            state = _state_dir(env)
            if os.path.lexists(state / "heads.db"):
                raise ConfigError("ckr6-protected-existing-state")
            _protected_store(state, env, lambda _: False).bootstrap()
            DurableHeadDispatcher(state / "heads.db").bootstrap()
            _emit({"state": "bootstrapped"})
            return 0
        verify_only = args.command in {"verify-completed", "trusted-admission"}
        service = build_service(
            env, with_status_writer=not verify_only and args.command != "produce",
            verify_status_writer=verify_only)
        if args.command == "trusted-admission":
            # Invoke only from the pinned trusted host installation. The
            # keyless PR workflow never builds this service or gets its keys.
            from ..ckr6_mutation_gate import main as gate_main

            def protected_completion(repository: str, pr: int, issue: int, head: str) -> str:
                proof = service.verify_completed(pr, head)
                if (proof.repository, proof.pr_number, proof.issue_number, proof.head_sha) != (
                        repository, pr, issue, head):
                    raise ValueError("ckr6-aggregate-binding-mismatch")
                return proof.status

            return gate_main(["--event", args.event, "--repository", GITHUB_REPOSITORY],
                             env=env, protected_completion=protected_completion)
        if args.command == "verify-completed":
            proof = service.verify_completed(args.pr, args.head)
            _emit({"state": "protected-completion-verified", "head_sha": proof.head_sha,
                   "pr_number": proof.pr_number, "result": proof.status,
                   "receipt_digest": proof.receipt_digest, "execution_authorized": False,
                   "merge_authorized": False})
            return 0
        if args.command == "register":
            approval = _proposal(args.proposal)
            binding = service.register(approval)
            # No separate publish or authorization step is required for head A.
            # Wake the EXISTING scoped durable queue immediately after the
            # authenticated grant is recorded; failures remain reconciliable.
            dispatch = service.reconcile_registered_pr(approval.pr_number)
            _emit({"state": "registered", "head_sha": binding.head_sha,
                   "task_approval_id": binding.task_approval_id,
                   "ckr6_head_state": dispatch.state,
                   "ckr6_head_sha": dispatch.head_sha,
                   "ckr6_head_reason": dispatch.reason})
            return 0 if dispatch.state in (
                "producer-dispatched", "verified-current-head", "idle",
            ) else _EXIT_BLOCKED
        if args.command == "receive-webhook":
            # This is a trusted-host adapter to the existing HMAC-verifying
            # dispatcher, NOT a new GitHub Action or an owner grant.  Bounded
            # input keeps an untrusted webhook body from exhausting the host.
            secret = _key(env, "AGENT_OS_CKR6_WEBHOOK_SECRET_FILE")
            try:
                with Path(args.event).open("rb") as source:
                    payload = source.read(256 * 1024 + 1)
            except OSError:
                raise ConfigError("ckr6-webhook-event-unavailable") from None
            outcome = service.receive_webhook(
                body=payload, signature=args.signature, webhook_secret=secret)
            _emit(asdict(outcome))
            return 0 if outcome.state in ("queued", "producer-dispatched", "ignored", "idle") else _EXIT_BLOCKED
        if args.command == "reconcile":
            # Owner approval is already issued by its canonical source.
            # A protected host inventory can enroll it without a second
            # operator register command; the existing durable sweep follows.
            for intake in _reconcile_owner_intake(service, env):
                _emit(intake)
            incomplete = None
            try:
                outcomes = service.reconcile()
            except ReconcileInventoryIncomplete as exc:
                outcomes, incomplete = exc.outcomes, exc.reason
            for outcome in outcomes:
                _emit(asdict(outcome))
            if incomplete is not None:
                _emit({"state": "inventory-incomplete", "reason": incomplete})
                return _EXIT_BLOCKED
            return _EXIT_BLOCKED if any(o.state == "blocked" for o in outcomes) else 0
        artifact = Path(args.artifact)
        outcome = service.produce(args.pr, run_id=args.run_id,
                                  write_artifact=lambda data: artifact.write_bytes(data))
        _emit(asdict(outcome))
        return 0 if outcome.state in ("awaiting-independent-aggregate", "idle") else _EXIT_BLOCKED
    except ConfigError as exc:
        _emit({"state": "config-invalid", "reason": str(exc)})
        return _EXIT_CONFIG
    except ValueError as exc:
        reason = str(exc)
        _emit({"state": "blocked", "reason": reason if reason.startswith("ckr6-") else "ckr6-autonomy-blocked"})
        return _EXIT_BLOCKED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
