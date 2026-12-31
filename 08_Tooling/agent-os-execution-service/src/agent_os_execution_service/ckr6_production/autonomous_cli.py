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
  reconcile                         adopt approved host-intake tasks, detect live heads,
                                    request producer runs,
                                    publish independently verified exact-head status
  verify-completed --pr N --head SHA  verify protected completion without a status writer
  trusted-admission --event PATH    evaluate the landing check with protected completion;
                                    no status writes; run only from a pinned trusted install
  publish-admission --event PATH    evaluate as trusted-admission, re-read the live PR
                                    head, then post agent-os/ckr6-admission on that
                                    exact SHA with the status-writer credential only;
                                    posts nothing if the head moved
  produce --pr N --run-id ID --artifact PATH
                                    producer workflow step (GITHUB_RUN_ID); never
                                    receives the status-writer credential
  qa-bootstrap                      create the protected independent-QA record store once
  qa-attest --pr N --head SHA --run-id ID --run-attempt A --job-id J
                                    seal the pinned QA run's own verdict for one
                                    CKR6-verified head and store it once; the
                                    verdict is read from the run's artifact,
                                    never from an argument or task payload
  qa-sweep                          find the pinned QA run for each active verified
                                    head and seal it exactly as qa-attest does
  qa-publish-status --pr N [--dry-run]
                                    project the signed QA verdict onto the exact
                                    head as agent-os/independent-qa-v2 status;
                                    report-only, never gates merging
  qa-approve --pr N [--dry-run]     project a signed QA pass at the exact head
                                    to an approving review (QA-verdict
                                    projection, not human review); report-only
  publish-result                    put the settled coding output on its PR branch
                                    under the owner's separate publication grant;
                                    never launches a worker
  publication-record --request ID   print the record the OWNER must author to grant
                                    publishing one settled result once, and on stderr the
                                    grant ref they must create; grants nothing itself
  host-preflight --qualified-sha SHA
                                    read-only: one result per host requirement, exit 4
                                    unless all pass; run with the reconcile unit's
                                    settings, also while the kill switch is off
  scheduler-bootstrap               create the Scheduler store once
  prepare-assignment --proposal F --worker-request F --packet F
                     --confirm TASK_APPROVAL_ID [--dry-run]
                                    project one current owner approval into the
                                    Scheduler and assignment.json; launches nothing
  recover-claim --task ID --request ID --review REVIEW_ID [--result-unsettled]
                                    end a claim whose reconcile process is gone;
                                    needs the unit and timer stopped, never relaunches;
                                    the flag ends one whose receipt reconcile cannot settle

Environment (trusted host / trusted runner only)
  AGENT_OS_CKR6_AUTONOMY=enabled     kill switch; any other value exits 3
  AGENT_OS_CKR6_STATE_DIR            absolute private (0700) directory
  AGENT_OS_CKR6_WITNESS_FILE         independent durable SQLite commitment file,
                                    on a different filesystem and restore domain
  AGENT_OS_CKR6_APPROVAL_KEY_FILE    32-byte key file (0600)
  AGENT_OS_CKR6_RECEIPT_KEY_FILE     32-byte key file (0600)
  AGENT_OS_CKR6_INTAKE=enabled      opt-in host-owned intake enumeration; default off
  AGENT_OS_CKR6_WEBHOOK_SECRET_FILE  independent 32-byte HMAC key file (0600);
                                    receive-webhook only, never a PR runner secret
  GITHUB_TOKEN                       read credential (+ actions:write to dispatch)
  AGENT_OS_CKR6_ADMISSION_RECONCILE=enabled
                                    opt-in: publish exact-head admission
                                    automatically from the trusted reconcile
                                    timer, retried until the status is recorded
  AGENT_OS_CKR6_STATUS_TOKEN         statuses:write credential (host only)
  AGENT_OS_CKR6_STATUS_WRITER        dedicated bot login (host only)
  AGENT_OS_CKR6_STATUS_WRITER_ID     immutable provider account ID (host only)
  AGENT_OS_QA_SIGNING_KEY_FILE       independent 32-byte QA key file (0600);
                                    qa-attest only, distinct from every other key
  AGENT_OS_QA_WORKFLOW_ID            pinned QA workflow id (decimal)
  AGENT_OS_QA_JOB_NAME               pinned QA job name
  AGENT_OS_QA_DISPATCH_ACTORS        comma-separated logins allowed to start
                                    and re-run the QA dispatch (1 to 10)
  AGENT_OS_QA_STATUS_TOKEN           dedicated QA App installation token
                                    (statuses:write only; qa-publish-status,
                                    host only, distinct from other tokens)
  AGENT_OS_QA_APP_ID / _INSTALLATION_ID / _KEY_FILE / _SLUG /
  _REPOSITORY_ID                    QA status App (agent-os-independent-qa);
                                    when set, qa-publish-status mints its
                                    token host-side instead of the static
                                    token; key file 0600, host only;
                                    repository id (agent-os) is required
                                    so the token is repo-downscoped
  AGENT_OS_QA_APPROVER_APP_ID / _INSTALLATION_ID / _KEY_FILE / _SLUG /
  _REPOSITORY_ID                    approver App (agent-os-qa-approver,
                                    pull_requests:write only); qa-approve
                                    mints its token host-side; key 0600;
                                    repository id required as above
  AGENT_OS_QA_APPROVER_LOGIN         approver bot login identifying own
                                    reviews (default derived from the
                                    approver slug: <slug>[bot])
  AGENT_OS_CKR6_RESULT_PUBLISH=enabled  publish-result only; any other value exits 3
  AGENT_OS_CKR6_PUBLISH_TOKEN        contents:write credential; publish-result only,
                                    and reconcile refuses to start while it is set
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from typing import Callable, Mapping

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..ckr6_mutation_gate import ISSUE_LINK_AMBIGUOUS, ISSUE_LINK_MISSING, GateRun
from ..host_github_read_transport import HostGitHubReadTransport
from .admission_status import CONTEXT, AdmissionStatusWriter, admission_status
from .autonomous_dispatch import DurableHeadDispatcher
from .autonomous_service import Ckr6AutonomyService, ReconcileInventoryIncomplete
from .continuation import ResultPublication, git_objects
from .github_transport import GitHubRestTransport, GitHubTransportError, env_token_source
from .http import UrllibHttpClient
from .owner_authorization import (
    OwnerAuthorizedIntake, owner_authorization_comment, strict_owner_read_json,
)
from .protected_state import ProtectedApprovalState
from .qa_attestation import AuthenticatedQAOutcomeReader
from .qa_producer import (
    ASSESSMENT_ARTIFACT_MEMBER, ASSESSMENT_ARTIFACT_NAME, MAX_ASSESSMENT_BYTES,
    ProtectedQARecordStore, attest_independent_qa, parse_assessment_artifact,
    qa_outcome_reader,
)
from .task_approval import ScopedTaskApproval, approval_from_payload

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


def _status_writer_id(env: Mapping[str, str]) -> int:
    raw_id = env.get("AGENT_OS_CKR6_STATUS_WRITER_ID", "")
    if (not raw_id or len(raw_id) > 20 or not raw_id.isascii()
            or not raw_id.isdecimal() or raw_id[0] == "0"):
        raise ConfigError("agent_os_ckr6_status_writer_id-invalid")
    return int(raw_id)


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
    writer_id = _status_writer_id(env) if with_status_writer or verify_status_writer else None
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
    from ..coding_worker_sandbox import SandboxUnavailable
    from .installed_assignment import AssignmentRefused

    try:
        load = getattr(_load_protected_host(), "load_autonomous_continuation", None)
        if not callable(load):
            raise ConfigError("agent_os_ckr6_continuation-bindings-missing")
        load(service)
    except ConfigError:
        raise
    except (SandboxUnavailable, AssignmentRefused) as error:
        raise ConfigError(str(error)) from None  # a fixed reason that names the mistake
    except Exception:
        raise ConfigError("agent_os_ckr6_continuation-unavailable") from None
    if (service._on_verified_head is None or service._scheduler_claim_ready is None
            or service._completion is None
            or not all(callable(getattr(service._completion, name, None))
                       for name in ("after_coding", "terminal"))):
        raise ConfigError("agent_os_ckr6_continuation-not-installed")


def _protected_completion(service: Ckr6AutonomyService) -> Callable[[str, int, int, str], str]:
    def completion(repository: str, pr: int, issue: int, head: str) -> str:
        proof = service.verify_completed(pr, head)
        if (proof.repository, proof.pr_number, proof.issue_number, proof.head_sha) != (
                repository, pr, issue, head):
            raise ValueError("ckr6-aggregate-binding-mismatch")
        return proof.status
    return completion


def _admission_writer(env: Mapping[str, str], *, head_sha: str):
    """Build the status writer only after verification and the live-head check.

    The verifier never holds this credential: the service used to evaluate
    the gate is built without a status writer.
    """
    token = env.get("AGENT_OS_CKR6_STATUS_TOKEN")
    if type(token) is not str or not token.strip():
        raise ConfigError("agent_os_ckr6_status_token-missing")
    read_token = env.get("GITHUB_TOKEN", "")
    if type(read_token) is str and read_token.strip() and token.strip() == read_token.strip():
        raise ConfigError("agent_os_ckr6_status_token-not-distinct")
    http = UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024)
    transport = GitHubRestTransport(http, repository=GITHUB_REPOSITORY,
                                    token_source=env_token_source({"GITHUB_TOKEN": token}))
    return AdmissionStatusWriter(transport, head_sha=head_sha)


def _publish_admission(service: Ckr6AutonomyService, env: Mapping[str, str], event: str) -> int:
    from ..ckr6_mutation_gate import decide as gate_decide

    run = gate_decide(["--event", event, "--repository", GITHUB_REPOSITORY],
                      env=env, protected_completion=_protected_completion(service))
    if run.pr_number is None:
        _emit({"state": "not-published", "reason": "ckr6-admission-event-invalid",
               "decision": run.decision.as_dict()})
        return _EXIT_BLOCKED
    return _publish_verdict(service, env, run)


def _publish_verdict(service: Ckr6AutonomyService, env: Mapping[str, str], run: GateRun) -> int:
    """Post one verdict on the exact head/issue it judged, if still live.

    The final read compares the complete decision binding (PR, open
    state, head and parent issue), not the SHA alone. A link denial with
    a validated identity publishes only while the live link is still
    unusable, superseding any prior success on that head. Publication
    is reported only after an independent readback shows the configured
    writer's stored status equals the verdict; otherwise the write is
    unconfirmed and stays pending reconciliation, never blindly retried.
    """
    binding = {"pr_number": run.pr_number, "head_sha": run.head_sha,
               "issue_number": run.issue_number, "decision": run.decision.as_dict()}
    live_head, live_parent, link_error = service.read_live_binding(run.pr_number)
    if live_head != run.head_sha:
        _emit({"state": "not-published", "reason": "ckr6-admission-head-moved", **binding})
        return _EXIT_BLOCKED
    bound = (run.issue_number is None and not run.decision.admitted
             and run.decision.reason_code in (ISSUE_LINK_MISSING, ISSUE_LINK_AMBIGUOUS)
             and live_parent is None)
    if run.issue_number is not None:
        expected_parent = None if run.issue_number == run.pr_number else run.issue_number
        bound = link_error is None and live_parent == expected_parent
    if not bound:
        _emit({"state": "not-published", "reason": "ckr6-admission-binding-changed", **binding})
        return _EXIT_BLOCKED
    writer = _admission_writer(env, head_sha=run.head_sha)
    try:
        posted = writer.publish(run.decision)
    except GitHubTransportError as exc:
        _emit({"state": "not-published", "reason": "ckr6-admission-" + exc.reason_code, **binding})
        return _EXIT_BLOCKED
    except ValueError:
        _emit({"state": "not-published", "reason": "ckr6-admission-unconfirmed", **binding})
        return _EXIT_BLOCKED
    unconfirmed = True
    try:
        unconfirmed = service.read_admission_status(run.head_sha) != admission_status(run.decision)
    except Exception:
        pass
    if unconfirmed:
        _emit({"state": "not-published", "reason": "ckr6-admission-unconfirmed", **binding})
        return _EXIT_BLOCKED
    _emit({"state": "published", "context": CONTEXT, "status_state": posted, **binding})
    return 0 if run.decision.admitted else _EXIT_BLOCKED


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


def _reconcile_command(service: Ckr6AutonomyService, env: Mapping[str, str]) -> int:
    """Run one ``reconcile`` pass and return its exit code.

    Owner approval is already issued by its canonical source. A protected
    host inventory can enroll it without a second operator register
    command; the existing durable sweep follows.
    """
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
    admission_code = _reconcile_admission(service, env, outcomes)
    return _EXIT_BLOCKED if (admission_code or any(o.state == "blocked" for o in outcomes)) else 0


def _reconcile_admission(service: Ckr6AutonomyService, env: Mapping[str, str],
                         outcomes: tuple[object, ...]) -> int:
    """Keep the exact-head admission status current for every swept PR.

    ``verified-current-head`` is reported once, so acting only on it would
    lose a failed post forever. Every sweep therefore re-evaluates the live
    head and posts when the verdict differs from the recorded status. That
    also replaces an admission whose authorization was withdrawn. A head
    that was never admitted and has no recorded status is still in progress
    and stays silent.

    The event view is a fresh authenticated GitHub PR read, never a PR
    checkout, webhook payload or caller-supplied file. Only the independent
    status writer holds the posting credential.
    """
    mode = env.get("AGENT_OS_CKR6_ADMISSION_RECONCILE") or "disabled"
    if mode == "disabled":
        return 0
    if mode != "enabled":
        raise ConfigError("agent_os_ckr6_admission_reconcile-invalid")
    from ..ckr6_mutation_gate import decide as gate_decide

    code = 0
    for outcome in outcomes:
        pr = outcome.pr_number
        try:
            pull = service._transport.read_pull(pr)
            if pull["state"] != "open":
                continue
            run = gate_decide(["--repository", GITHUB_REPOSITORY], env=env,
                              protected_completion=_protected_completion(service),
                              event_payload={"pull_request": pull})
            if run.pr_number != pr:
                raise ValueError
            if (outcome.state, outcome.head_sha) != ("verified-current-head", run.head_sha):
                try:
                    recorded = service.read_admission_status(run.head_sha)
                except GitHubTransportError as exc:
                    # A bounded status read cannot prove historical absence.
                    # On a verified denial, publish a fresh failure instead of
                    # silently retaining a possibly obscured earlier success.
                    # Never issue a success while prior status is unprovable.
                    if (exc.reason_code == "github-status-history-incomplete"
                            and run.decision.admitted is False):
                        code = _publish_verdict(service, env, run) or code
                        continue
                    raise
                if recorded == admission_status(run.decision) or not (recorded or run.decision.admitted):
                    continue
            code = _publish_verdict(service, env, run) or code
        except Exception:
            # One target must not prevent independent assignments proceeding.
            # Never include private transport diagnostics in host logs.
            _emit({"state": "not-published", "reason": "ckr6-admission-unavailable",
                   "pr_number": pr})
            code = _EXIT_BLOCKED
    return code


def _qa_store(env: Mapping[str, str]) -> ProtectedQARecordStore:
    return ProtectedQARecordStore(_state_dir(env) / "qa_records.db")


def _qa_identity(env: Mapping[str, str]) -> tuple[int, str]:
    raw = env.get("AGENT_OS_QA_WORKFLOW_ID", "")
    name = env.get("AGENT_OS_QA_JOB_NAME", "")
    if (not raw or len(raw) > 20 or not raw.isascii() or not raw.isdecimal()
            or raw[0] == "0"):
        raise ConfigError("agent_os_qa_workflow_id-invalid")
    if not name or len(name) > 256 or name != name.strip() or not name.isprintable():
        raise ConfigError("agent_os_qa_job_name-invalid")
    return int(raw), name


def _qa_dispatch_actors(env: Mapping[str, str]) -> frozenset[str]:
    """Owner-configured logins allowed to start and re-run the QA dispatch."""
    from .qa_dispatch_provenance import valid_dispatch_actor

    names = env.get("AGENT_OS_QA_DISPATCH_ACTORS", "").split(",")
    if not 0 < len(names) <= 10 or not all(valid_dispatch_actor(name) for name in names):
        raise ConfigError("agent_os_qa_dispatch_actors-invalid")
    return frozenset(names)


def _qa_key(env: Mapping[str, str]) -> bytes:
    key = _key(env, "AGENT_OS_QA_SIGNING_KEY_FILE")
    others = [env.get(name, "") for name in (
        "AGENT_OS_CKR6_APPROVAL_KEY_FILE", "AGENT_OS_CKR6_RECEIPT_KEY_FILE",
        "AGENT_OS_CKR6_WEBHOOK_SECRET_FILE")]
    for path in others:
        if not path:
            continue
        try:
            if Path(path).read_bytes() == key:
                raise ConfigError("agent_os_qa_signing_key_file-shared")
        except OSError:
            continue
    return key


def _read_transport(env: Mapping[str, str]) -> GitHubRestTransport:
    http = UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024)
    return GitHubRestTransport(http, repository=GITHUB_REPOSITORY,
                               token_source=env_token_source(env))


def _qa_attest(env: Mapping[str, str], service: Ckr6AutonomyService, *, pr: int, head: str,
               run_id: int, run_attempt: int, job_id: int) -> int:
    from ..ckr6_mutation_gate import _pr_parent_issue

    workflow_id, job_name = _qa_identity(env)
    actors = _qa_dispatch_actors(env)
    signing_key = _qa_key(env)
    store = _qa_store(env)
    transport = _read_transport(env)
    task_id = service.assignment(GITHUB_REPOSITORY, pr).task_id
    from .qa_dispatch_provenance import qualified_dispatch_run

    def read_proven_qa_run(requested_run_id: int) -> dict:
        # Before the existing signer sees GitHub's true run object, verify
        # that the PR-ref workflow definition is byte-for-byte identical to
        # the protected main definition. A run ID/job success alone does not
        # prove the PR branch executed independent QA code.
        return qualified_dispatch_run(
            transport, run_id=requested_run_id, workflow_id=workflow_id,
            pr_number=pr, expected_head=head, trusted_actors=actors,
        )

    def read_job(job: int) -> object:
        rows = [row for row in transport.list_run_jobs(str(run_id)) if row.get("id") == job]
        return rows[0] if len(rows) == 1 else None

    def read_authorized_task(task: str) -> object:
        # Only a head that CKR6 verified under a current owner grant is attested.
        proof, approval = service.verify_coding_head(pr, head)
        if approval.task_id != task:
            return None
        return {"assignment_id": approval.task_id, "repository": approval.repository,
                "issue_number": approval.issue_number, "pr_number": approval.pr_number,
                "head_sha": proof.head_sha}

    def read_assessment(_task: str) -> object:
        return parse_assessment_artifact(transport.download_run_artifact(
            str(run_id), name=ASSESSMENT_ARTIFACT_NAME, member=ASSESSMENT_ARTIFACT_MEMBER,
            max_bytes=MAX_ASSESSMENT_BYTES))

    result = attest_independent_qa(
        store=store, task_id=task_id, repository=GITHUB_REPOSITORY, pr_number=pr,
        head_sha=head, qa_run_id=run_id, qa_run_attempt=run_attempt, qa_job_id=job_id,
        trusted_workflow_id=workflow_id, trusted_job_name=job_name,
        read_run=read_proven_qa_run,
        read_job=read_job,
        read_current_head=lambda number: transport.read_pull(number)["head"]["sha"],
        read_assessment=read_assessment,
        read_authorized_task=read_authorized_task,
        read_live_linked_issue=lambda number: _pr_parent_issue(transport.read_pull(number), number),
        signing_key=signing_key,
    )
    _emit({**asdict(result), "execution_authorized": False, "merge_authorized": False})
    return 0


def independent_qa_reader(service: Ckr6AutonomyService,
                          env: Mapping[str, str] | None = None,
                          ) -> AuthenticatedQAOutcomeReader:
    """The completion's QA port: the signed store, re-checked against live GitHub evidence.

    Returns the exact ``AuthenticatedQAOutcomeReader`` (no wrapper): dispatch
    provenance is re-qualified inside the reader through its required
    veto-only port, wired here only to ``qualified_dispatch_run`` with the
    transport and workflow ID pinned at construction. Signature verification
    alone does not prove the PR-selected workflow file was trusted, so the
    reader re-proves it at read time, even for a previously signed record.
    """
    from ..ckr6_mutation_gate import _pr_parent_issue
    from .qa_dispatch_provenance import qualified_dispatch_run

    env = os.environ if env is None else env
    workflow_id, job_name = _qa_identity(env)
    actors = _qa_dispatch_actors(env)
    transport = _read_transport(env)

    def read_authorized_task(task: str) -> object:
        bound = [head for head in map(service.authorized_head, service.active_pull_requests())
                 if head is not None and head["assignment_id"] == task]
        return bound[0] if len(bound) == 1 else None

    def read_qualified_dispatch_run(*, run_id: int, pr_number: int,
                                    head_sha: str) -> dict:
        # Only a closed *merged* PR may still be read back; signing new
        # records (see _qa_attest) keeps requiring a currently open PR.
        return qualified_dispatch_run(
            transport, run_id=run_id, workflow_id=workflow_id,
            pr_number=pr_number, expected_head=head_sha,
            trusted_actors=actors, allow_merged_pr=True)

    return qa_outcome_reader(
        _qa_store(env), qa_key=_qa_key(env), trusted_workflow_id=workflow_id,
        trusted_job_name=job_name, expected_repository=GITHUB_REPOSITORY,
        read_run=lambda run: transport.read_workflow_run(str(run)), read_job=transport.read_job,
        read_current_head=lambda number: transport.read_pull(number)["head"]["sha"],
        read_authorized_task=read_authorized_task,
        read_live_linked_issue=lambda number: _pr_parent_issue(transport.read_pull(number), number),
        read_qualified_dispatch_run=read_qualified_dispatch_run)


def _qa_sweep(env: Mapping[str, str], service: Ckr6AutonomyService) -> int:
    """Attest each active head's newest successful pinned run. One failure never hides another."""
    workflow_id, job_name = _qa_identity(env)
    _qa_dispatch_actors(env)  # Refuse here, not only once a run needs attesting.
    _qa_key(env)
    store = _qa_store(env)
    transport = _read_transport(env)

    def attest(pr: int) -> int:
        pull = transport.read_pull(pr)
        if pull.get("state") != "open":
            _emit({"state": "qa-head-not-open", "pr_number": pr})
            return 0
        head = pull["head"]["sha"]
        task = service.verify_coding_head(pr, head)[1].task_id
        if store.get(task, head) is not None:
            _emit({"state": "qa-already-attested", "pr_number": pr, "head_sha": head})
            return 0
        runs = transport.list_workflow_runs(
            str(workflow_id), {"head_sha": head, "status": "success", "per_page": "1"})["workflow_runs"]
        if not runs:
            _emit({"state": "qa-run-not-found", "pr_number": pr, "head_sha": head})
            return 0
        jobs = [job for job in transport.list_run_jobs(str(runs[0]["id"])) if job.get("name") == job_name]
        if len(jobs) != 1:
            raise ValueError("independent-qa-job-not-found")
        return _qa_attest(env, service, pr=pr, head=head, run_id=runs[0]["id"],
                          run_attempt=runs[0]["run_attempt"], job_id=jobs[0]["id"])

    code = 0
    for pr in service.active_pull_requests():
        try:
            code = max(code, attest(pr))
        except Exception as exc:  # noqa: BLE001 - reported, and retried by the next sweep
            reason = str(exc) if isinstance(exc, ValueError) else ""
            known = reason.startswith(("ckr6-", "independent-qa-"))
            _emit({"state": "blocked", "pr_number": pr,
                   "reason": reason if known else "independent-qa-sweep-unavailable"})
            code = _EXIT_BLOCKED
    return code


def _qa_publish_status(env: Mapping[str, str], service: Ckr6AutonomyService, *,
                       pr: int, dry_run: bool) -> int:
    """Project the signed QA verdict to the report-only QA status context.

    F-01 slice 1: the context is not ruleset-required, so this changes no
    merge behavior. The posting credential is the dedicated QA App's
    installation token (host-injected, statuses:write only); it must differ
    from the read and CKR6 status credentials. Dry-run needs no credential
    and posts nothing.
    """
    from .qa_status_publisher import IndependentQAStatusPublisher

    from .github_app_minter import CAPABILITY_QA_STATUS

    read = _read_transport(env)
    if dry_run:
        def post_status(*_args: object) -> None:
            raise ConfigError("agent_os_qa_status_token-unavailable-dry-run")
    else:
        # Slice 2: prefer minting via the QA App when configured; the
        # static token remains the report-only fallback (D6).
        token = _minted_token(
            env, prefix="AGENT_OS_QA", capability=CAPABILITY_QA_STATUS,
            default_slug="agent-os-independent-qa",
            shared_with=("GITHUB_TOKEN", "AGENT_OS_CKR6_STATUS_TOKEN"))
        if token is None:
            token = env.get("AGENT_OS_QA_STATUS_TOKEN", "").strip()
        if not token:
            raise ConfigError("agent_os_qa_status_token-unavailable")
        if token in (env.get("GITHUB_TOKEN", "").strip(),
                     env.get("AGENT_OS_CKR6_STATUS_TOKEN", "").strip()):
            raise ConfigError("agent_os_qa_status_token-shared")
        status = GitHubRestTransport(
            UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024),
            repository=GITHUB_REPOSITORY,
            token_source=env_token_source({"GITHUB_TOKEN": token}))

        def post_status(head: str, state: str, context: str, description: str) -> None:
            status.create_commit_status(
                head, state=state, context=context, description=description)

    publisher = IndependentQAStatusPublisher(
        **_qa_ports(env, service, read),
        post_status=post_status,
        list_statuses=read.list_commit_statuses)
    result = publisher.publish(pr, dry_run=dry_run)
    _emit({"state": result.state, "reason": result.reason,
           "pr_number": result.pr_number, "head_sha": result.head_sha,
           "posted": result.posted, "dry_run": result.dry_run,
           "report_only": True, "merge_authorized": False})
    return 0 if result.reason not in (
        "post-outcome-unknown", "head-moved", "live-head-unavailable",
        "live-head-malformed", "pr-invalid") else _EXIT_BLOCKED


def _app_key_bytes(env: Mapping[str, str], name: str) -> bytes:
    """Read an App private-key PEM from a trusted 0600 host file.

    The bytes are returned to the minter only; they are never logged,
    emitted, or placed in an error.
    """
    path = Path(env.get(name, ""))
    try:
        info = os.lstat(path)
        if (not path.is_absolute() or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o177):
            raise ConfigError(f"{name.lower()}-untrusted")
        data = path.read_bytes()
    except OSError:
        raise ConfigError(f"{name.lower()}-unavailable") from None
    if not 0 < len(data) <= 64 * 1024:
        raise ConfigError(f"{name.lower()}-invalid")
    return data


def _app_minter(env: Mapping[str, str], *, prefix: str, capability: str,
                default_slug: str):
    """Build the capability's token minter, or None when unconfigured.

    Partial configuration is a config error, never a silent fallback.
    """
    from .github_app_minter import (
        AppTokenError, GitHubAppConfig, GitHubAppTokenMinter)

    names = {suffix: f"{prefix}_{suffix}" for suffix in
             ("APP_ID", "INSTALLATION_ID", "KEY_FILE", "SLUG",
              "REPOSITORY_ID")}
    if not any(env.get(name, "").strip() for name in names.values()):
        return None
    ids = {}
    # Repository id is required when an App is configured: without it
    # the minted token covers every repo in the installation and the
    # documented downscoping never happens (QA P2-2).
    for suffix in ("APP_ID", "INSTALLATION_ID", "REPOSITORY_ID"):
        raw = env.get(names[suffix], "").strip()
        if (not raw or len(raw) > 20 or not raw.isascii()
                or not raw.isdecimal() or raw[0] == "0"):
            raise ConfigError(f"{names[suffix].lower()}-invalid")
        ids[suffix] = int(raw)
    key = _app_key_bytes(env, names["KEY_FILE"])
    try:
        config = GitHubAppConfig(
            capability=capability, app_id=ids["APP_ID"],
            installation_id=ids["INSTALLATION_ID"],
            repository_id=ids["REPOSITORY_ID"],
            slug=env.get(names["SLUG"], "").strip() or default_slug)
    except AppTokenError as exc:
        raise ConfigError(str(exc)) from None
    return GitHubAppTokenMinter(
        config,
        http=UrllibHttpClient(timeout=30, max_response_bytes=1024 * 1024),
        key_provider=lambda: key)


def _minted_token(env: Mapping[str, str], *, prefix: str, capability: str,
                  default_slug: str, shared_with: tuple[str, ...]) -> str | None:
    """Mint via the capability's App, refusing shared credentials."""
    from .github_app_minter import AppTokenError

    minter = _app_minter(env, prefix=prefix, capability=capability,
                         default_slug=default_slug)
    if minter is None:
        return None
    try:
        token = minter.token(capability)
    except AppTokenError as exc:
        raise ConfigError(str(exc)) from None
    if token in tuple(env.get(name, "").strip() for name in shared_with):
        raise ConfigError("github-app-token-shared")
    return token


def _qa_ports(env: Mapping[str, str], service: Ckr6AutonomyService,
              read: GitHubRestTransport):
    """Host ports shared by qa-publish-status and qa-approve."""
    def resolve_assignment(number: int) -> str | None:
        try:
            return service.assignment(GITHUB_REPOSITORY, number).task_id
        except Exception:
            return None  # no host assignment: explicit pending/withheld

    return {
        "resolve_assignment": resolve_assignment,
        "read_outcome": independent_qa_reader(service, env),
        "read_live_head": lambda number: read.read_pull(number)["head"]["sha"],
    }


def _approver_login(env: Mapping[str, str]) -> str:
    """Own-review login: explicit env, else derived from the App slug.

    A suffix-variant slug (E2, name taken) must identify its own
    reviews without a second env var to forget (QA P2-5).
    """
    explicit = env.get("AGENT_OS_QA_APPROVER_LOGIN", "").strip()
    if explicit:
        return explicit
    slug = env.get("AGENT_OS_QA_APPROVER_SLUG", "").strip().lower() \
        or "agent-os-qa-approver"
    return f"{slug}[bot]"


def _qa_approve(env: Mapping[str, str], service: Ckr6AutonomyService, *,
                pr: int, dry_run: bool) -> int:
    """Project a signed QA pass to an approving review (report-only).

    F-01 slice 2 (D2/E1): the credential is minted host-side by the
    separate approver App (pull_requests:write only) and must differ
    from the read, CKR6 status, and QA status credentials. Dry-run
    needs no key and posts nothing. The ruleset does not require
    approvals yet (E5 soak), so this changes no merge behavior.
    """
    from .github_app_minter import CAPABILITY_QA_APPROVER
    from .qa_approver import IndependentQAApprover

    read = _read_transport(env)
    if dry_run:
        def post_review(*_args: object) -> None:
            raise ConfigError("agent_os_qa_approver-unavailable-dry-run")

        def dismiss_review(*_args: object) -> None:
            raise ConfigError("agent_os_qa_approver-unavailable-dry-run")
    else:
        token = _minted_token(
            env, prefix="AGENT_OS_QA_APPROVER", capability=CAPABILITY_QA_APPROVER,
            default_slug="agent-os-qa-approver",
            shared_with=("GITHUB_TOKEN", "AGENT_OS_CKR6_STATUS_TOKEN",
                         "AGENT_OS_QA_STATUS_TOKEN"))
        if token is None:
            raise ConfigError("agent_os_qa_approver_app-unconfigured")
        approver = GitHubRestTransport(
            UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024),
            repository=GITHUB_REPOSITORY,
            token_source=env_token_source({"GITHUB_TOKEN": token}))

        def post_review(number: int, commit_id: str, event: str, body: str) -> int:
            return approver.create_pull_review(
                number, commit_id=commit_id, event=event, body=body)

        def dismiss_review(number: int, review_id: int, message: str) -> None:
            approver.dismiss_pull_review(number, review_id, message=message)

    login = _approver_login(env)
    try:
        approver_module = IndependentQAApprover(
            **_qa_ports(env, service, read),
            list_reviews=read.list_pull_reviews,
            post_review=post_review, dismiss_review=dismiss_review,
            approver_login=login)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    result = approver_module.approve(pr, dry_run=dry_run)
    _emit({"action": result.action, "reason": result.reason,
           "pr_number": result.pr_number, "head_sha": result.head_sha,
           "posted": result.posted, "dry_run": result.dry_run,
           "report_only": True, "merge_authorized": False})
    return 0 if result.action in (
        "approved", "already-approved", "withheld", "dismissed",
        "would-approve", "would-dismiss") else _EXIT_BLOCKED


def _publish_result(env: Mapping[str, str], service: Ckr6AutonomyService) -> int:
    from ..ckr6_actions_protected_host import _load_protected_host
    from .installed_assignment import AssignmentRefused

    token = env.get("AGENT_OS_CKR6_PUBLISH_TOKEN", "").strip()
    if not token:
        raise ConfigError("agent_os_ckr6_publish_token-unavailable")
    if token in (env.get("GITHUB_TOKEN", "").strip(), env.get("AGENT_OS_CKR6_STATUS_TOKEN", "").strip()):
        raise ConfigError("agent_os_ckr6_publish_token-shared")
    try:
        load = getattr(_load_protected_host(), "load_result_publication", None)
        if not callable(load):
            raise ConfigError("agent_os_ckr6_result_publish-bindings-missing")
        publication = load(service)
    except ConfigError:
        raise
    except AssignmentRefused as error:
        raise ConfigError(str(error)) from None
    except Exception:
        raise ConfigError("agent_os_ckr6_result_publish-unavailable") from None
    if type(publication) is not ResultPublication:
        raise ConfigError("agent_os_ckr6_result_publish-bindings-invalid")
    publisher_options = {}
    if publication.read_verified_failed_attempt is not None and not callable(
            publication.read_verified_failed_attempt):
        raise ConfigError("agent_os_ckr6_repair_publish-reader-invalid")
    from ..coding_worker_contract import CodingWorkerOperation, CodingWorkerRequest
    worker_request = getattr(publication.connection, "_request", None)
    if (type(worker_request) is CodingWorkerRequest
            and worker_request.operation is CodingWorkerOperation.REPAIR):
        # Publishing runs in a separate process. Reuse the canonical CI
        # failure source but reconstruct its evidence from live GitHub + the
        # protected owner assignment instead of the coder process's memory.
        from .ci_failure_source import TrustedCIFailureSource
        try:
            source = TrustedCIFailureSource(service._transport)
            current = source.bind_publisher_reader(
                service, pr_number=publication.connection._claim["pr_number"],
                task_metadata=publication.connection._metadata)
        except Exception:
            raise ConfigError("agent_os_ckr6_repair_publish-reader-unavailable") from None
        owner_read = publication.read_verified_failed_attempt
        if owner_read is None:
            publisher_options["read_verified_failed_attempt"] = current
        else:
            # An optional host-owned registered reader may narrow admission,
            # never replace GitHub/owner verification or broaden it.
            def verify_both(attempt_id: str):
                canonical = current(attempt_id)
                if canonical is None:
                    return None
                try:
                    return canonical if owner_read(attempt_id) == canonical else None
                except Exception:
                    return None
            publisher_options["read_verified_failed_attempt"] = verify_both
    elif publication.read_verified_failed_attempt is not None:
        publisher_options["read_verified_failed_attempt"] = publication.read_verified_failed_attempt
    state = publication.connection.publish(
        service, current_publish_grant=publication.current_publish_grant,
        read_transport=_read_transport(env), git_transport=git_objects(token),
        **publisher_options)
    _emit({"state": state, "merge_authorized": False})
    return _EXIT_BLOCKED if state == "result-publication-unconfirmed" else 0


def _proposal(path: str) -> ScopedTaskApproval:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or type(raw.get("allowed_paths")) is not list:
        raise ConfigError("proposal-invalid")
    return ScopedTaskApproval(**{**raw, "allowed_paths": tuple(raw["allowed_paths"])})


def _json_file(path: str, name: str) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError
        return value

    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as source:
            data = source.read(256 * 1024 + 1)
        if len(data) > 256 * 1024:
            raise ValueError
        return json.loads(data, object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise ConfigError(f"{name}-invalid") from None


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
    publish = sub.add_parser("publish-admission",
                             help="Post agent-os/ckr6-admission from the protected host only")
    publish.add_argument("--event", required=True)
    produce = sub.add_parser("produce")
    produce.add_argument("--pr", type=int, required=True)
    produce.add_argument("--run-id", required=True)
    produce.add_argument("--artifact", required=True)
    sub.add_parser("qa-bootstrap")
    attest = sub.add_parser("qa-attest", help="Seal one pinned QA run's verdict (trusted host only)")
    attest.add_argument("--pr", type=int, required=True)
    attest.add_argument("--head", required=True)
    attest.add_argument("--run-id", type=int, required=True)
    attest.add_argument("--run-attempt", type=int, required=True)
    attest.add_argument("--job-id", type=int, required=True)
    sub.add_parser("qa-sweep", help="Seal the pinned QA run of every active verified head")
    qa_status = sub.add_parser(
        "qa-publish-status",
        help="Project signed QA verdict to report-only status (trusted host only)")
    qa_status.add_argument("--pr", type=int, required=True)
    qa_status.add_argument("--dry-run", action="store_true")
    qa_approve = sub.add_parser(
        "qa-approve",
        help="Project signed QA pass to approving review (trusted host only)")
    qa_approve.add_argument("--pr", type=int, required=True)
    qa_approve.add_argument("--dry-run", action="store_true")
    sub.add_parser("publish-result", help="Publish one settled coding output (separate process)")
    publication = sub.add_parser("publication-record", help="Print an inert publication record")
    publication.add_argument("--request", required=True)
    preflight = sub.add_parser("host-preflight", help="Read-only host checks")
    preflight.add_argument("--qualified-sha", required=True)
    sub.add_parser("scheduler-bootstrap")
    prepare = sub.add_parser("prepare-assignment", help="Provision one owner-approved task")
    for name in ("--proposal", "--worker-request", "--packet", "--confirm"):
        prepare.add_argument(name, required=True)
    prepare.add_argument("--dry-run", action="store_true")
    recover = sub.add_parser("recover-claim", help="End a claim whose process is gone")
    for name in ("--task", "--request", "--review"):
        recover.add_argument(name, required=True)
    recover.add_argument("--result-unsettled", action="store_true")
    challenge_list = sub.add_parser(
        "lesson-challenge-list",
        help="List private lesson challenges (owner host only, default off)")
    challenge_list.add_argument("--limit", type=int, default=128)
    challenge_list.add_argument("--after")
    challenge_event = sub.add_parser(
        "lesson-challenge-event",
        help="Dispatch one owner lesson-review/challenge-write comment (default off)")
    challenge_event.add_argument("--event", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "owner-record":
            print(owner_authorization_comment(
                _proposal(args.proposal), owner_login=args.owner,
                execution_authorized=not args.revoke))
            return 0
        if args.command == "host-preflight":
            # Read-only, and most useful before the switch below is turned on.
            from .host_preflight import host_preflight

            results = host_preflight(env, qualified_sha=args.qualified_sha)
            for result in results:
                _emit(result)
            return 0 if all(result["passed"] for result in results) else _EXIT_CONFIG
        if args.command in {"lesson-challenge-list", "lesson-challenge-event"}:
            # Own default-off gates (challenge_wiring); not part of the
            # autonomy kill switch and never a second publisher.
            from .challenge_wiring import dispatch_owner_comment, list_lesson_challenges

            if args.command == "lesson-challenge-list":
                outcome = list_lesson_challenges(env, limit=args.limit, after=args.after)
            else:
                outcome = dispatch_owner_comment(_json_file(args.event, "event"), env)
            _emit(outcome)
            return 0 if outcome["state"] in (
                "disabled", "ignored", "listed", "decided", "verified-existing",
                "verified-write") else _EXIT_BLOCKED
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
        if args.command == "qa-bootstrap":
            _qa_store(env).bootstrap()
            _emit({"state": "qa-store-bootstrapped"})
            return 0
        if args.command == "scheduler-bootstrap":
            from .installed_assignment import bootstrap_scheduler_store

            bootstrap_scheduler_store()
            _emit({"state": "scheduler-store-bootstrapped"})
            return 0
        if args.command == "recover-claim":
            # No service and no GitHub: it only stops work, from local evidence.
            from .installed_assignment import recover_claim

            _emit(recover_claim(
                task_id=args.task, request_id=args.request, review_id=args.review,
                result_unsettled=args.result_unsettled))
            return 0
        if args.command in {"prepare-assignment", "publication-record"}:
            # Neither continues an assignment, so neither loads the coding connection.
            env = {**env, "AGENT_OS_CKR6_CONTINUATION": ""}
        if args.command == "publish-result" and env.get("AGENT_OS_CKR6_RESULT_PUBLISH") != "enabled":
            _emit({"state": "disabled"})
            return _EXIT_DISABLED
        if args.command in {"reconcile", "prepare-assignment"} and env.get("AGENT_OS_CKR6_PUBLISH_TOKEN"):
            # What launches or provisions the worker may not hold the write credential.
            raise ConfigError("agent_os_ckr6_publish_token-not-allowed")
        verify_only = args.command in {
            "verify-completed", "trusted-admission", "publish-admission", "qa-attest",
            "qa-sweep", "qa-publish-status", "qa-approve", "publish-result",
            "prepare-assignment", "publication-record"}
        service = build_service(
            env, with_status_writer=not verify_only and args.command != "produce",
            verify_status_writer=verify_only)
        if args.command == "trusted-admission":
            # Invoke only from the pinned trusted host installation. The
            # keyless PR workflow never builds this service or gets its keys.
            from ..ckr6_mutation_gate import main as gate_main

            return gate_main(["--event", args.event, "--repository", GITHUB_REPOSITORY],
                             env=env, protected_completion=_protected_completion(service))
        if args.command == "publish-admission":
            return _publish_admission(service, env, args.event)
        if args.command == "qa-attest":
            # Read-only service: the QA producer never holds the status-writer credential.
            return _qa_attest(env, service, pr=args.pr, head=args.head, run_id=args.run_id,
                              run_attempt=args.run_attempt, job_id=args.job_id)
        if args.command == "qa-sweep":
            return _qa_sweep(env, service)
        if args.command == "qa-publish-status":
            return _qa_publish_status(env, service, pr=args.pr, dry_run=args.dry_run)
        if args.command == "qa-approve":
            return _qa_approve(env, service, pr=args.pr, dry_run=args.dry_run)
        if args.command == "publish-result":
            return _publish_result(env, service)
        if args.command == "prepare-assignment":
            from .installed_assignment import prepare_assignment

            _emit(prepare_assignment(
                service, proposal=approval_from_payload(_json_file(args.proposal, "proposal")),
                worker_request=_json_file(args.worker_request, "worker-request"),
                packet=_json_file(args.packet, "packet"), confirm=args.confirm, dry_run=args.dry_run))
            return 0
        if args.command == "publication-record":
            from .installed_assignment import publication_record

            record, ref = publication_record(service, args.request)
            print(record)
            print(json.dumps(ref, sort_keys=True), file=sys.stderr)
            return 0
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
            return _reconcile_command(service, env)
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
        known = reason.startswith(("ckr6-", "independent-qa-"))
        _emit({"state": "blocked", "reason": reason if known else "ckr6-autonomy-blocked"})
        return _EXIT_BLOCKED
    except (sqlite3.Error, OSError):
        if args.command not in {
                "scheduler-bootstrap", "prepare-assignment", "publication-record", "recover-claim"}:
            raise
        # Busy, damaged or full. Each write is one transaction or one rename, so a repeat is safe.
        _emit({"state": "blocked", "reason": "ckr6-host-store-unavailable"})
        return _EXIT_BLOCKED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
