"""Stage 2A: restricted claim qualification at ONE existing Scheduler store.

This is an owner-host *integration contract*, not a web server or a GitHub
Actions callable entrypoint. It can reserve only a pre-provisioned synthetic
Gate task marked for local qualification. No coding task, provider call,
publication, settlement, retry, or new Scheduler database is implemented.

The trusted host must supply its own independently authenticated GitHub
metadata reader and admission callback; neither is constructed from PR code.
A separate, approved deployment is required before any live use.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from workflow_scheduler.models import TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

_REPO = "Blummer92/agent-os"
_SHA = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
_ACTION = "read:actions-stage2a-qualification"
_OWNER = "agent-os-stage2a-qualification"
_MARKER = "actions-stage2a-qualification-v1"


class QualificationBlocked(ValueError):
    """Finite refusal: no claim was authorized by this diagnostic."""


@dataclass(frozen=True, slots=True)
class RunIdentity:
    repository: str
    head_sha: str
    run_id: int
    run_attempt: int

    def __post_init__(self) -> None:
        if (type(self.repository) is not str or self.repository != _REPO
                or type(self.head_sha) is not str or _SHA.fullmatch(self.head_sha) is None
                or type(self.run_id) is not int or self.run_id < 1
                or type(self.run_attempt) is not int or self.run_attempt < 1):
            raise QualificationBlocked("hosted-run-identity-invalid")

    def payload(self) -> dict[str, object]:
        return {
            "repository": self.repository,
            "head_sha": self.head_sha,
            "run_id": self.run_id,
            "run_attempt": self.run_attempt,
        }


@dataclass(frozen=True, slots=True)
class QualificationReceipt:
    state: str
    reason: str
    task_id: str
    identity: RunIdentity
    # Explicitly non-authorizing even when the local qualification claim wins.
    execution_authorized: bool = False
    redispatch_authorized: bool = False
    settlement_authorized: bool = False
    publication_authorized: bool = False

    def public(self) -> dict[str, object]:
        return {
            "schema": "agent-os-actions-stage2a-host-claim/1",
            "state": self.state,
            "reason": self.reason,
            "task_id": self.task_id,
            "run": self.identity.payload(),
            "execution_authorized": False,
            "redispatch_authorized": False,
            "settlement_authorized": False,
            "publication_authorized": False,
        }


def reserve_qualification_only(
    *,
    scheduler: SQLiteRepository,
    task_id: str,
    requested_run: RunIdentity,
    read_authenticated_run: Callable[[], RunIdentity],
    verify_original_grant: Callable[[], bool],
) -> QualificationReceipt:
    """Exercise the canonical SQLite claim on an exact pre-approved QA task.

    The callbacks are trusted HOST ports, not user-provided workflow inputs.
    This function is not an authorization mechanism for coding or publication.
    It never returns claim tokens or tries again after an ambiguous result.
    """
    if type(scheduler) is not SQLiteRepository:
        raise QualificationBlocked("scheduler-store-not-canonical")
    if type(task_id) is not str or not 0 < len(task_id) <= 256:
        raise QualificationBlocked("task-identity-invalid")
    if type(requested_run) is not RunIdentity:
        raise QualificationBlocked("requested-run-invalid")
    if not callable(read_authenticated_run) or not callable(verify_original_grant):
        raise QualificationBlocked("trusted-host-ports-unavailable")

    # Read the *provider* identity and original authorization before claiming.
    # Any unavailable or uncertain read fails closed, without duplicate calls.
    try:
        authenticated = read_authenticated_run()
        admitted = verify_original_grant()
    except Exception:
        raise QualificationBlocked("independent-host-verification-unavailable") from None
    if type(authenticated) is not RunIdentity or authenticated != requested_run:
        raise QualificationBlocked("provider-run-identity-mismatch")
    if admitted is not True:
        raise QualificationBlocked("original-grant-not-confirmed")

    try:
        task = scheduler.get_task(task_id)
    except Exception:
        raise QualificationBlocked("scheduler-unavailable") from None
    if task is None:
        raise QualificationBlocked("scheduler-task-not-found")
    if (task.id != task_id or task.owner != _OWNER or task.action != _ACTION
            or task.mode is not TaskMode.GATE or task.production_ready is not False
            or task.approval_required is not False):
        raise QualificationBlocked("scheduler-qualification-task-invalid")
    if task.status is not TaskStatus.APPROVED or task.lease_lock is not None:
        raise QualificationBlocked("scheduler-task-not-claimable")
    # The task's original host-provisioned run binding is durable in the SAME
    # canonical Scheduler row. Do not derive a binding from untrusted input.
    if (type(task.payload) is not dict or set(task.payload) != {"marker", "run"}
            or task.payload["marker"] != _MARKER
            or task.payload["run"] != requested_run.payload()):
        raise QualificationBlocked("scheduler-run-binding-mismatch")
    if not task.idempotency_key or not task.workflow_id:
        raise QualificationBlocked("scheduler-task-identity-invalid")

    # Re-read the authenticated run immediately before the atomic claim.
    # A post-claim loss of the readback leaves the original claim held.
    try:
        latest = read_authenticated_run()
    except Exception:
        raise QualificationBlocked("provider-readback-unavailable") from None
    if type(latest) is not RunIdentity or latest != requested_run:
        raise QualificationBlocked("provider-run-identity-changed")
    try:
        token = scheduler.try_claim_execution(
            task_id, snapshot=getattr(task, "_repository_snapshot", None),
            prearm_external_reconciliation=True,
        )
    except Exception:
        raise QualificationBlocked("scheduler-claim-outcome-uncertain") from None
    if type(token) is not str or not token:
        raise QualificationBlocked("scheduler-claim-not-acquired")
    # The claimed row must be observed independently after the atomic update.
    # Readback failures or races leave the original claim held; NEVER release
    # or retry just because this reporting path failed.
    try:
        claimed = scheduler.get_task(task_id)
    except Exception:
        raise QualificationBlocked("scheduler-claim-readback-uncertain") from None
    # Existing prearm_external_reconciliation deliberately adds one durable
    # recovery marker to the task payload in the SAME atomic claim UPDATE.
    expected_payload = dict(task.payload)
    expected_payload["external_execution_state"] = "unconfirmed"
    if (claimed is None or claimed.id != task_id
            or claimed.status is not TaskStatus.RUNNING
            or claimed.lease_lock is None
            or claimed.payload != expected_payload):
        raise QualificationBlocked("scheduler-claim-readback-uncertain")
    # Token deliberately stays inside the protected Scheduler store. Never
    # release it in response to a workflow retry, timeout or result artifact.
    return QualificationReceipt(
        state="qualification-claim-held",
        reason="synthetic-gate-task-only",
        task_id=task_id,
        identity=requested_run,
    )


def fixture_task_payload(run: RunIdentity) -> dict[str, object]:
    """Synthetic Gate fixtures ONLY; not an owner-grant or coding request."""
    if type(run) is not RunIdentity:
        raise QualificationBlocked("run-invalid")
    return {"marker": _MARKER, "run": run.payload()}
