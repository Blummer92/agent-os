"""Protected GitHub Actions CKR6 -> existing Scheduler Executor integration.

Only an owner-provisioned, credential-isolated host can instantiate these
bindings. GitHub comments, receipt artifacts and workflow inputs never carry
the provider, store path or publication credential. The candidate source
contains no provider implementation or remote Git writer.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any, Callable

from .ckr6_actions_prewrite import (
    GITHUB_REPOSITORY, GitHubRestTransport, UrllibHttpClient,
    env_token_source, prewrite_decision,
)
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .ckr6_scheduler_dispatch import run_admitted_coding_stage
from .ckr6_mutation_gate import PaginatedIssueCommentReader, _EnvTokenProvider

_MAX_JSON_BYTES = 1024 * 1024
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
    qa_handoff: VerifiedQAHandoffPorts | None = None
    # Required for a ``sufficient`` CKR6 result; absent ports fail closed there and are unused for ``not-needed``.
    guidance_reader: Callable[[str], Any] | None = None
    guided_launcher: Callable[..., Any] | None = None
    # Host-owned read-only provider receipt used for original-claim recovery.
    read_result: Callable[..., Any] | None = None


@dataclass(frozen=True, slots=True)
class VerifiedQAHandoffPorts:
    """Owner-installed independent QA completion ports, never worker-derived."""

    metadata: Any
    trusted_coder_host: Any
    read_verified_qa: Callable[[str], Any]
    read_current_pr_head: Callable[[int], str]


def run_verified_qa_handoff(event: object, receipt: object, *,
                            task_id: str, stage_result: Any,
                            ports: VerifiedQAHandoffPorts) -> str:
    """Re-enter the original trusted learning intake after authenticated QA.

    Worker PASS is not independent QA. The protected host's installed reader
    must independently authenticate the final run, exact task and PR head.
    The original host then re-reads that source before staging a lesson.
    """
    from .ckr6_production.host import TrustedTaskMetadata
    from .ckr6_production.learning import VerifiedEngineeringOutcome

    if (not receipt_is_admitted(receipt, event)
            or getattr(stage_result, "status", None) != "pass"
            or type(ports) is not VerifiedQAHandoffPorts
            or type(ports.metadata) is not TrustedTaskMetadata
            or not callable(ports.read_verified_qa)
            or not callable(ports.read_current_pr_head)
            or not callable(getattr(ports.trusted_coder_host, "after_verified_qa", None))
            or type(task_id) is not str or not task_id):
        return "learning-qa-handoff-blocked"
    metadata = ports.metadata
    metadata.validate()
    if (metadata.task_id != task_id
            or metadata.repository != GITHUB_REPOSITORY
            or metadata.linked_issue_numbers != (receipt.get("linked_issue_number"),)):
        return "learning-qa-handoff-blocked"
    pr, head = receipt.get("pr_number"), receipt.get("head_sha")
    if type(pr) is not int or pr < 1 or type(head) is not str:
        return "learning-qa-handoff-blocked"
    try:
        if ports.read_current_pr_head(pr) != head:
            return "learning-qa-head-stale"
        outcome = ports.read_verified_qa(task_id)
        if outcome is None:
            return "learning-qa-evidence-unavailable"
        if (type(outcome) is not VerifiedEngineeringOutcome
                or outcome.assignment_id != task_id
                or outcome.repository != metadata.repository
                or outcome.issue_number != metadata.linked_issue_numbers[0]
                or outcome.pr_number != pr or outcome.head_sha != head
                or type(outcome.event_id) is not str or not outcome.event_id
                or type(outcome.candidate) is not dict):
            return "learning-qa-evidence-binding-invalid"
        exact_ref = f"https://github.com/{GITHUB_REPOSITORY}/pull/{pr}/commits/{head}"
        if exact_ref not in outcome.candidate.get("evidence_refs", ()):
            return "learning-qa-head-evidence-missing"
        if (ports.read_verified_qa(task_id) != outcome
                or ports.read_current_pr_head(pr) != head):
            return "learning-qa-evidence-changed"
        return ports.trusted_coder_host.after_verified_qa(metadata, expected_outcome=outcome)
    except Exception:
        return "learning-qa-handoff-unconfirmed"



@dataclass(frozen=True, slots=True)
class CompletedQaRecoveryBindings:
    """Private verified-QA recovery ports for the original Scheduler claim."""

    repository: Any
    scheduler_claim: dict[str, object]
    qa_handoff: VerifiedQAHandoffPorts


def resume_verified_qa_handoff(
    event: object, receipt: object, *, transport: Any, reader: Any, host: Any,
) -> str:
    """Re-enter the original independently verified QA after worker exit.

    The protected #4267 completion producer or its existing recovery controller
    may invoke this only after QA is independently available. Read the original
    durable Scheduler completion. Do NOT redispatch Coder or create a second
    task, Notion writer, authority ledger, queue, or workflow.
    """
    from .ckr6_scheduler_dispatch import require_protected_scheduler_store
    from workflow_scheduler.models import TaskMode, TaskStatus
    from .coding_worker_contract import CodingWorkerOperation
    from types import SimpleNamespace

    if not receipt_is_admitted(receipt, event):
        return "learning-qa-recovery-admission-refused"
    if prewrite_decision(event, transport=transport, reader=reader) != receipt:
        return "learning-qa-recovery-head-stale"
    load = getattr(host, "load_completed_qa_recovery", None)
    if not callable(load):
        return "learning-qa-recovery-producer-not-installed"
    try:
        bound = load(receipt)
        if (type(bound) is not CompletedQaRecoveryBindings
                or type(bound.scheduler_claim) is not dict
                or type(bound.qa_handoff) is not VerifiedQAHandoffPorts):
            return "learning-qa-recovery-bindings-invalid"
        claim = bound.scheduler_claim
        task_id = claim.get("task_id")
        if (type(task_id) is not str or not task_id
                or type(claim.get("workflow_id")) is not str
                or type(claim.get("owner")) is not str
                or type(claim.get("request_id")) is not str):
            return "learning-qa-recovery-bindings-invalid"
        require_protected_scheduler_store(bound.repository)
        task = bound.repository.get_task(task_id)
        if (task is None or task.id != task_id
                or task.workflow_id != claim["workflow_id"]
                or task.owner != claim["owner"]
                or task.idempotency_key != claim["request_id"]
                or task.action not in tuple("coding-worker:" + op.value for op in CodingWorkerOperation)
                or task.mode is not TaskMode.PRODUCTION
                or task.production_ready is not True
                or task.status is not TaskStatus.COMPLETED
                or task.lease_lock is not None
                or type(task.payload) is not dict
                or task.payload.get("coding_worker_request_id") != claim["request_id"]
                or type(task.payload.get("result")) is not dict):
            return "learning-qa-recovery-task-not-verified"
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            return "learning-qa-recovery-head-stale"
        # A completed Scheduler task is only evidence that coding settled.
        # The regular protected handoff still independently verifies QA,
        # same task and exact head, before touching the CKR5 journal.
        return run_verified_qa_handoff(
            event, receipt, task_id=task_id,
            stage_result=SimpleNamespace(status="pass"),
            ports=bound.qa_handoff,
        )
    except Exception:
        return "learning-qa-recovery-unconfirmed"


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
    bindings = load(receipt)
    if (type(bindings) is not ExecutionBindings
            or not callable(bindings.provider_invoke)
            or not callable(bindings.verify_result)):
        raise ProtectedHostBlocked("ckr6-host-bindings-invalid")
    result = run_admitted_coding_stage(
        receipt, event, scheduler_claim=bindings.scheduler_claim,
        worker_request=bindings.worker_request, repository=bindings.repository,
        transport=transport, reader=reader,
        provider_invoke=bindings.provider_invoke,
        verify_result=bindings.verify_result,
        guidance_reader=bindings.guidance_reader,
        guided_launcher=bindings.guided_launcher,
        read_result=bindings.read_result,
    )
    # This is only a wake after a completed coding stage: missing independent
    # QA never creates a candidate. Later QA can invoke this same protected
    # entrypoint with a current independently authenticated outcome.
    if bindings.qa_handoff is not None and getattr(result, "status", None) == "pass":
        run_verified_qa_handoff(
            event, receipt, task_id=bindings.scheduler_claim.get("task_id"),
            stage_result=result, ports=bindings.qa_handoff,
        )
    return result


def _read_bounded_json(path: str) -> object:
    file = Path(path)
    if file.is_symlink():
        raise ProtectedHostBlocked("ckr6-host-input-symlink")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    fd = os.open(file, flags)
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
        return json.loads(raw)
    finally:
        if fd >= 0:
            os.close(fd)


def _load_protected_host() -> Any:
    """Load a fixed, private owner-installed module outside any checkout.

    This is a deployment seam, never an automatic fallback to a PR package.
    No protected runner or provider currently ships with this PR.
    """
    root = _HOST_BINDINGS_FILE.parent
    try:
        parent = os.lstat(root)
        file = os.lstat(_HOST_BINDINGS_FILE)
    except OSError:
        raise ProtectedHostBlocked("ckr6-host-installation-missing") from None
    if (not stat.S_ISDIR(parent.st_mode)
            or not stat.S_ISREG(file.st_mode)
            or parent.st_uid not in {0, os.geteuid()}
            or file.st_uid not in {0, os.geteuid()}
            or stat.S_IMODE(parent.st_mode) & 0o022
            or stat.S_IMODE(file.st_mode) & 0o022):
        raise ProtectedHostBlocked("ckr6-host-installation-untrusted")
    spec = importlib.util.spec_from_file_location("agent_os_protected_ckr6_bindings", _HOST_BINDINGS_FILE)
    if spec is None or spec.loader is None:
        raise ProtectedHostBlocked("ckr6-host-installation-invalid")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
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
            repository=GITHUB_REPOSITORY, token_source=env_token_source(),
        )
        reader = PaginatedIssueCommentReader(token_provider=_EnvTokenProvider())
        # Fail before loading the protected host for an invalid receipt.
        if not receipt_is_admitted(receipt, event):
            raise ProtectedHostBlocked("ckr6-host-receipt-not-admitted")
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            raise ProtectedHostBlocked("ckr6-host-current-admission-refused")
        # Keep the Actions token only for the independently bound read transport.
        # The separate coding provider must run without inherited GitHub
        # credentials; only the owner-installed host can enforce OS isolation.
        host = _load_protected_host()
        outcome = run_guarded_host(
            event, receipt, transport=transport, reader=reader, host=host,
        )
        status = getattr(outcome, "status", None)
        if status != "pass":
            raise ProtectedHostBlocked("ckr6-host-execution-not-passed")
        print(json.dumps({"status": "pass", "worker_executed": True,
                          "github_write_authorized": False}, sort_keys=True))
        return 0
    except (ProtectedHostBlocked, OSError, ValueError, TypeError, KeyError):
        print(json.dumps({"status": "blocked", "worker_executed": False,
                          "github_write_authorized": False}, sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
