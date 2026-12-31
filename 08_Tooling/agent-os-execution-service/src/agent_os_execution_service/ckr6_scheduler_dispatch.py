"""Canonical CKR6 -> existing durable Scheduler Executor dispatch seam.

The checkout cannot authorize a launch: the protected host supplies current
GitHub reads, protected SQLite state, an actual provider and independent
result verifier. No tokens, shell commands, providers or publisher are
created here. A non-admitted task never enters the Scheduler.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .ckr6_actions_prewrite import prewrite_decision
from .ckr6_actions_receipt_guard import (
    receipt_is_admitted, require_claim_bound_worker,
)
from .ckr_guidance_delivery import (
    LAUNCH_BOUND, NO_APPLICABLE_LESSON, DeliveryRefused, ResolvedGuidance, advisory_context,
    guidance_identity_sha256, resolve_guidance, selection_from_verified_result, verify_launch_guidance,
)
from .ckr6_model_gateway.contract import sha256_text
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult


class CodingDispatchBlocked(ValueError):
    """A bounded refusal, never a substitute for a coding result."""


# A repair launch with lessons assesses them in its own session before it may
# edit, exactly as an ordinary launch must. Set this false to switch CI repair
# off again. Deliberately not a setting.
REPAIR_HAS_LESSON_LOCK = True


def _require_repair_lock() -> None:
    if not REPAIR_HAS_LESSON_LOCK:
        raise CodingDispatchBlocked("ckr6-repair-disabled-without-lesson-lock")


def require_protected_scheduler_store(repository: object) -> None:
    """Use an existing private on-disk SQLite store, never a runner default.

    File ownership/mode establishes local separation only. The deployment
    must independently attest that this path is on durable, protected storage
    shared with the recovery controller; a temporary Actions runner fails
    that *deployment* requirement even if this filesystem check succeeds.
    """
    from workflow_scheduler.repository import SQLiteRepository

    if type(repository) is not SQLiteRepository:
        raise CodingDispatchBlocked("ckr6-scheduler-store-invalid")
    require_protected_store_file(repository.db_path)


def require_protected_store_file(raw: object) -> None:
    """The file half of the check above, for a reader that must not open a repository."""
    if type(raw) is not str or not raw.startswith("/"):
        raise CodingDispatchBlocked("ckr6-scheduler-store-not-persistent")
    path = Path(raw)
    try:
        file_info = os.lstat(path)
        parent_info = os.lstat(path.parent)
        if (str(path) != os.path.realpath(path)
                or not stat.S_ISREG(file_info.st_mode)
                or not stat.S_ISDIR(parent_info.st_mode)
                or file_info.st_uid != os.geteuid()
                or parent_info.st_uid != os.geteuid()
                or stat.S_IMODE(file_info.st_mode) & 0o077
                or stat.S_IMODE(parent_info.st_mode) & 0o077):
            raise CodingDispatchBlocked("ckr6-scheduler-store-untrusted")
    except (OSError, RuntimeError):
        raise CodingDispatchBlocked("ckr6-scheduler-store-unavailable") from None


@dataclass(frozen=True, slots=True)
class GuidanceCarriage:
    """The guidance a material coding launch must carry, resolved from the current authenticated CKR6 result.

    ``sufficient`` carries independently resolved guidance; ``not-needed`` carries none. The text lives only in
    memory (``context``); everything persisted is the text-free identity and digests.
    """

    status: str
    guidance: tuple[ResolvedGuidance, ...] = ()
    identity_sha256: str = ""
    context_sha256: str = ""
    context: str = ""

    def binding(self) -> dict[str, str] | None:
        if not self.guidance:
            return None
        return {"classification": LAUNCH_BOUND, "guidance_identity_sha256": self.identity_sha256,
                "launch_context_sha256": self.context_sha256}


def _carriage(status: object, result: Mapping[str, Any] | None,
              guidance_reader: Callable[[str], Any] | None) -> GuidanceCarriage:
    """Resolve current guidance for a result, or refuse. There is no plain-prompt fallback for ``sufficient``."""
    if status == "not-needed":
        if result is None or result.get("selected_lessons") not in ([], None) \
                or result.get("selected_lesson_ids") not in ([], None, ()):
            raise CodingDispatchBlocked("ckr6-guidance-nonmaterial-selection")
        return GuidanceCarriage("not-needed")
    if status != "sufficient" or result is None:
        raise CodingDispatchBlocked("ckr6-guidance-status-invalid")
    if not callable(guidance_reader):
        raise CodingDispatchBlocked("ckr6-guidance-required")
    try:
        selection = selection_from_verified_result(result)
        guidance = resolve_guidance(selection, guidance_reader)
        context = advisory_context(guidance)
    except DeliveryRefused as exc:
        raise CodingDispatchBlocked("ckr6-guidance-" + exc.reason) from None
    except Exception:
        raise CodingDispatchBlocked("ckr6-guidance-unavailable") from None
    identity = guidance_identity_sha256([(g.lesson_id, g.source_revision, g.digest) for g in guidance])
    return GuidanceCarriage("sufficient", guidance, identity, sha256_text(context), context)


def _guided_invoke(
    carriage_now: Callable[[], GuidanceCarriage],
    preclaim: GuidanceCarriage,
    guided_launcher: Callable[[CodingWorkerRequest, GuidanceCarriage], Any],
    record_launch: Callable[[CodingWorkerRequest, GuidanceCarriage], bool],
    before_provider: Callable[[CodingWorkerRequest], None],
    authorize_dispatch: Callable[[CodingWorkerRequest], None],
) -> Callable[[CodingWorkerRequest], CodingWorkerResult]:
    """A provider invocation that cannot start unless the launch carries exactly the current guidance.

    ``guided_launcher(bound, carriage)`` builds the launch but does not start it, returning ``(prompt, run)``. The
    prompt is checked against independently resolved guidance before ``run`` is called.
    """
    def invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        current = carriage_now()
        if current != preclaim:
            raise CodingDispatchBlocked("ckr6-guidance-changed")
        launch = guided_launcher(bound, current)
        if type(launch) is not tuple or len(launch) != 2 or not callable(launch[1]):
            raise CodingDispatchBlocked("ckr6-guidance-launch-invalid")
        problem = verify_launch_guidance(launch[0], current.guidance, current.context_sha256)
        if problem is not None:
            raise CodingDispatchBlocked("ckr6-guidance-launch-" + problem)
        # Prompt verification alone is not durable evidence. Fence the
        # original reserved claim with text-free evidence before invoking
        # any external provider. An ambiguous acknowledgement blocks launch.
        if record_launch(bound, current) is not True:
            raise CodingDispatchBlocked("ckr6-guidance-launch-record-unconfirmed")
        # Cancellation may arrive AFTER the durable guidance record. Recheck
        # live owner/head authorization, then commit the ONE provider
        # dispatch decision as the very last step before provider I/O (F04).
        before_provider(bound)
        authorize_dispatch(bound)
        return launch[1]()
    return invoke


def _prepared_launcher(
    guided_launcher: Callable[[CodingWorkerRequest, GuidanceCarriage], Any],
    request: CodingWorkerRequest, carriage: GuidanceCarriage,
) -> Callable[[CodingWorkerRequest, GuidanceCarriage], Any]:
    """Build the one launch before the claim, so a launch that cannot be built costs no claim.

    ``_guided_invoke`` still requires the current guidance to equal ``carriage`` and checks this same launch
    under the claim. The refusal names the byte counts and never the lesson text.
    """
    try:
        launch = guided_launcher(request, carriage)
    except ValueError as exc:
        raise CodingDispatchBlocked(
            f"ckr6-guidance-launch-refused: {exc} "
            f"(lessons {len(carriage.guidance)}, lesson context {len(carriage.context.encode('utf-8'))} bytes)"
        ) from None
    return lambda _bound, _current: launch


def _record_guided_launch(repository: Any, scheduler_claim: dict[str, Any],
                          request: CodingWorkerRequest,
                          carriage: GuidanceCarriage) -> bool:
    """Record only the validated launch prompt under the original held claim."""
    if not carriage.guidance or carriage.binding() is None:
        return False
    token = repository.read_unconfirmed_coding_worker_claim(
        request.task_id, request.request_id,
        workflow_id=scheduler_claim["workflow_id"],
        owner=scheduler_claim["owner"],
        operation=request.operation.value,
    )
    return (token is not None and repository.record_coding_worker_guidance_launch(
        request.task_id, request.request_id, token, carriage.binding(),
    ))


def _verified_recovery_identity(result: Mapping[str, Any]) -> str | None:
    """Selection identity from authenticated CKR6 evidence, without a Notion read."""
    if result.get("status") == "not-needed":
        if result.get("selected_lessons") not in (None, []) or result.get("selected_lesson_ids") not in (None, [], ()):
            raise CodingDispatchBlocked("ckr6-guidance-recovery-selection-invalid")
        return None
    if result.get("status") != "sufficient":
        raise CodingDispatchBlocked("ckr6-guidance-recovery-status-invalid")
    try:
        selection = selection_from_verified_result(result)
    except DeliveryRefused:
        raise CodingDispatchBlocked("ckr6-guidance-recovery-selection-invalid") from None
    return guidance_identity_sha256([(s.lesson_id, s.source_revision, s.guidance_sha256)
                                    for s in selection])


def _check_recovery_delivery(repository: Any, request: CodingWorkerRequest,
                             verified_result: Mapping[str, Any]) -> dict[str, str] | None:
    """Compare trusted selection with original launch evidence, never re-resolve Notion."""
    expected_identity = _verified_recovery_identity(verified_result)
    task = repository.get_task(request.task_id)
    payload = task.payload if task is not None and type(task.payload) is dict else {}
    recorded = payload.get("guidance_delivery")
    if expected_identity is None:
        if recorded is not None:
            raise CodingDispatchBlocked("ckr6-guidance-recovery-unexpected-binding")
        return None
    if (type(recorded) is not dict
            or set(recorded) != {
                "classification", "guidance_identity_sha256", "launch_context_sha256",
            }
            or recorded.get("classification") != LAUNCH_BOUND
            or recorded.get("guidance_identity_sha256") != expected_identity
            or not _valid_hash(recorded.get("launch_context_sha256"))):
        raise CodingDispatchBlocked("ckr6-guidance-recovery-binding-unconfirmed")
    return dict(recorded)


def _valid_hash(value: Any) -> bool:
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _result_of(proof: Any) -> dict[str, Any]:
    """The result shape ``selection_from_verified_result`` parses, rebuilt only from the verified aggregate."""
    return {
        "status": proof.status,
        "selected_lessons": [{"lesson_id": a, "source_revision": b, "guidance_sha256": c}
                             for a, b, c in proof.selection],
        "selected_lesson_ids": list(proof.selected_lesson_ids),
    }


def _authenticated_result(receipt: Mapping[str, Any], event: object, transport: Any, reader: Any) -> dict:
    """Re-read the CKR6 result comment the admitted receipt names; never trust a caller-supplied result."""
    from .ckr6_actions_prewrite import GITHUB_REPOSITORY, _event_identity, _request_scope
    from .ckr6_github_bridge import CKR6_RESULT_MARKER, parse_ckr6_result_comment, select_ckr6_result_comment

    try:
        pr, head, issue, request_id, task_hash = _event_identity(event)
        thread, kind, request_at, _body = _request_scope(
            transport, pr=pr, head=head, issue=issue, request_id=request_id,
            task_hash=task_hash, selector_at=event["comment"]["created_at"])  # type: ignore[index]
        comments = reader.read_issue_comments(GITHUB_REPOSITORY, thread)
        payload = select_ckr6_result_comment(
            comments, expected_request_comment_id=request_id, expected_request_created_at=request_at,
            expected_issue_number=thread, expected_repository=GITHUB_REPOSITORY,
            expected_operation="issue-start", expected_target_kind=kind)
        records = [c for c in comments if isinstance(c, Mapping) and type(c.get("body")) is str
                   and c["body"].startswith(CKR6_RESULT_MARKER + "\n") and _parses_to(c["body"], payload,
                                                                                      parse_ckr6_result_comment)]
        if len(records) != 1 or records[0].get("id") != receipt["producer_result_comment_id"]:
            raise ValueError
        return dict(payload)
    except Exception:
        raise CodingDispatchBlocked("ckr6-guidance-result-unavailable") from None


# Public name for the same authenticated read, so the hosted guidance-fetch
# job can resolve the exact selection the coding stage will re-verify,
# without duplicating the comment-selection logic.
authenticated_ckr6_result = _authenticated_result


def _parses_to(body: str, payload: Mapping[str, Any], parse: Callable[[str], Any]) -> bool:
    try:
        return parse(body) == payload
    except (ValueError, TypeError):
        return False


def _run_claimed_stage(
    *, repository: Any, scheduler_claim: dict, worker_request: CodingWorkerRequest,
    require_current: Callable[[], object],
    first_carriage: Callable[[], GuidanceCarriage],
    carriage_now: Callable[[], GuidanceCarriage],
    recovery_result: Callable[[], Mapping[str, Any]],
    build_adapter: Callable[..., Any],
    provider_invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
    verify_result: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_result: Callable[[CodingWorkerRequest], CodingWorkerResult] | None,
    guided_launcher: Callable[[CodingWorkerRequest, GuidanceCarriage], Any] | None,
    before_claim: Callable[[], None] = lambda: None,
    holder_termination: Callable[[CodingWorkerRequest], Any] | None = None,
) -> Any:
    """Launch, or after a restart reconcile, one stage an admission route has already admitted.

    The routes differ only in what proves admission is still current, where the verified CKR6 result is read
    from, and which adapter checks their claim. Those arrive as ports. Everything after admission happens here once.
    """
    from workflow_scheduler.models import TaskStatus

    def running() -> bool:
        task = repository.get_task(worker_request.task_id)
        return task is not None and task.status is TaskStatus.RUNNING

    def before_provider(bound: CodingWorkerRequest) -> None:
        # Owner/head currency is an external GitHub read and cannot be
        # atomic with anything local; the Scheduler stop is fenced below.
        require_current()
        _require_bound_task(repository, scheduler_claim, bound, recovery=True)

    def authorize_dispatch(bound: CodingWorkerRequest) -> None:
        # F04 linearization point: one SQLite transaction commits the
        # provider dispatch decision only while the parent workflow is
        # RUNNING and the latest approval is APPROVED. A cancel committed
        # first refuses it; a cancel committed later is ordered after an
        # authorized launch and keeps the claim held for reconciliation.
        token = repository.read_unconfirmed_coding_worker_claim(
            bound.task_id, bound.request_id,
            workflow_id=scheduler_claim["workflow_id"],
            owner=scheduler_claim["owner"],
            operation=bound.operation.value,
        )
        if token is None or repository.authorize_coding_worker_provider_dispatch(
            bound.task_id, bound.request_id, token,
        ) is not True:
            raise CodingDispatchBlocked("ckr6-scheduler-dispatch-authorization-refused")

    def authorized_provider(bound: CodingWorkerRequest) -> CodingWorkerResult:
        authorize_dispatch(bound)
        return provider_invoke(bound)

    if running():
        # Reconciling an already-launched claim never starts a provider, so it neither needs a launcher nor depends
        # on the lesson still resolving; currentness is still enforced by ``require_current`` below.
        carriage, invoke = GuidanceCarriage("reconcile-only"), authorized_provider
    else:
        carriage = first_carriage()
        if carriage.guidance and not callable(guided_launcher):
            raise CodingDispatchBlocked("ckr6-guided-provider-required")
        invoke = (_guided_invoke(
            carriage_now, carriage, _prepared_launcher(guided_launcher, worker_request, carriage),
            lambda bound, current: _record_guided_launch(
                repository, scheduler_claim, bound, current,
            ),
            before_provider,
            authorize_dispatch,
        ) if carriage.guidance else authorized_provider)

    def guarded_invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        # The Executor has already reserved the one-use launch. A refusal
        # after a provider call leaves its durable claim for reconciliation.
        before_provider(bound)
        result = invoke(bound)
        require_current()
        return result

    def guarded_verify(bound: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        # Verification may outlive the original head/grant. Never accept an
        # independently read result without another currentness check.
        require_current()
        verified = verify_result(bound, result)
        require_current()
        return verified

    adapter = build_adapter(guarded_invoke, guarded_verify, carriage.binding())
    before_claim()
    if not running():
        return _execute_bound_task(repository, scheduler_claim, worker_request, adapter)

    # Never call Executor.execute on an already claimed stage: it would reject
    # RUNNING and strand the one-use claim after a host restart. Recovery is
    # read-only against the provider and settles the SAME held token.
    if holder_termination is not None and _is_prelaunch_claim(
        repository.get_task(worker_request.task_id), scheduler_claim, worker_request,
    ):
        _recover_stranded_claim(
            repository, worker_request, require_current, holder_termination,
        )
    held = _require_bound_task(repository, scheduler_claim, worker_request, recovery=True)
    token = repository.read_unconfirmed_coding_worker_claim(
        worker_request.task_id, worker_request.request_id,
        workflow_id=scheduler_claim["workflow_id"],
        owner=scheduler_claim["owner"],
        operation=worker_request.operation.value,
    )
    if token is None:
        raise CodingDispatchBlocked("ckr6-scheduler-recovery-claim-unavailable")
    # A held claim with no launch reservation is NOT proof that its
    # original worker process has stopped. An overlapping host might still
    # be preparing that launch. Owner/head authorization is necessary but
    # not evidence of holder death. Fail closed without releasing the token
    # until an independent holder-liveness attestation exists.
    if held.payload == {
        "coding_worker_request_id": worker_request.request_id,
        "external_execution_state": "unconfirmed",
    }:
        raise CodingDispatchBlocked("ckr6-scheduler-holder-liveness-unverified")
    if read_result is None or not callable(read_result):
        raise CodingDispatchBlocked("ckr6-scheduler-reconciliation-required")
    require_current()
    adapter = build_adapter(
        guarded_invoke, guarded_verify,
        _check_recovery_delivery(repository, worker_request, recovery_result()),
    )
    return adapter.reconcile(repository, claim_token=token, read_result=read_result)


def _is_prelaunch_claim(task: Any, scheduler_claim: dict,
                        worker_request: CodingWorkerRequest) -> bool:
    """A held pre-reservation claim of this exact bound task, extra keys allowed."""
    from workflow_scheduler.models import TaskMode, TaskStatus

    return (task is not None and task.status is TaskStatus.RUNNING
            and task.lease_lock is not None
            and task.id == worker_request.task_id
            and task.workflow_id == scheduler_claim["workflow_id"]
            and task.owner == scheduler_claim["owner"]
            and task.idempotency_key == worker_request.request_id
            and task.action == "coding-worker:" + worker_request.operation.value
            and task.mode is TaskMode.PRODUCTION
            and task.production_ready is True
            and type(task.payload) is dict
            and task.payload.get("coding_worker_request_id") == worker_request.request_id
            and task.payload.get("external_execution_state") == "unconfirmed"
            and "guidance_delivery" not in task.payload)


def _recover_stranded_claim(repository: Any, worker_request: CodingWorkerRequest,
                            require_current: Callable[[], object],
                            holder_termination: Callable[[CodingWorkerRequest], Any]) -> None:
    """F03: release a provably orphaned pre-reservation claim once, or refuse.

    ``holder_termination`` is the protected host's independent holder-death
    attestation port. Without a proven attestation for THIS exact claim the
    claim stays held. A recovered claim is a terminal governance block, never
    a re-dispatch, so this always ends in a bounded refusal.
    """
    from workflow_scheduler.repository import HolderTerminationAttestation

    require_current()
    try:
        attestation = holder_termination(worker_request)
    except Exception:
        attestation = None
    if type(attestation) is not HolderTerminationAttestation:
        raise CodingDispatchBlocked("ckr6-scheduler-holder-liveness-unverified")
    if repository.recover_stranded_coding_worker_claim(
        worker_request.task_id, worker_request.request_id, attestation=attestation,
    ) is not True:
        raise CodingDispatchBlocked("ckr6-scheduler-holder-liveness-unverified")
    raise CodingDispatchBlocked("ckr6-scheduler-stranded-claim-recovered")


def run_admitted_coding_stage(
    receipt: object,
    event: object,
    *,
    scheduler_claim: object,
    worker_request: object,
    repository: Any,
    transport: Any,
    reader: Any,
    provider_invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
    verify_result: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_result: Callable[[CodingWorkerRequest], CodingWorkerResult] | None = None,
    guidance_reader: Callable[[str], Any] | None = None,
    guided_launcher: Callable[[CodingWorkerRequest, GuidanceCarriage], Any] | None = None,
    holder_termination: Callable[[CodingWorkerRequest], Any] | None = None,
    repair_evidence: object = None,
) -> Any:
    """Execute ONE pre-existing approved Scheduler task under its durable claim.

    A ``sufficient`` CKR6 result is material: it launches only through ``guided_launcher`` with guidance freshly
    resolved by ``guidance_reader`` and verified into the launch; ``provider_invoke`` serves ``not-needed`` only.

    The provider has no GitHub write credentials. Remote publication requires
    a separate independently authorized publisher and is not performed here.
    """
    if not receipt_is_admitted(receipt, event):
        raise CodingDispatchBlocked("ckr6-scheduler-prewrite-refused")
    require_protected_scheduler_store(repository)

    def verified_result() -> dict:
        return _authenticated_result(receipt, event, transport, reader)

    def carriage_now() -> GuidanceCarriage:
        result = verified_result()
        return _carriage(result.get("status"), result, guidance_reader)

    def require_current(refusal: str = "ckr6-scheduler-admission-revoked") -> None:
        # Re-read the owner selector, exact PR head, scope and CKR6 proof.
        # Equality is against the original admitted receipt, not a new grant.
        if prewrite_decision(event, transport=transport, reader=reader) != receipt:
            raise CodingDispatchBlocked(refusal)

    return _run_claimed_stage(
        repository=repository, scheduler_claim=scheduler_claim, worker_request=worker_request,
        require_current=require_current, first_carriage=carriage_now, carriage_now=carriage_now,
        recovery_result=verified_result,
        build_adapter=lambda invoke, verify, delivery: require_claim_bound_worker(
            receipt, event, scheduler_claim=scheduler_claim, worker_request=worker_request,
            provider_invoke=invoke, verify_result=verify, delivery_binding=delivery,
            repair_evidence=repair_evidence),
        provider_invoke=provider_invoke, verify_result=verify_result,
        read_result=read_result, guided_launcher=guided_launcher,
        # Refuse stale admission before a claim is taken.
        before_claim=lambda: require_current("ckr6-scheduler-admission-stale"),
        holder_termination=holder_termination,
    )


def verified_head_binding(
    *, service: Any, pr_number: int, head_sha: str,
    scheduler_claim: object, worker_request: object,
) -> tuple[dict, Callable[[], tuple[Any, Any]]]:
    """Validate one host-owned claim and return the live check that it is still admitted.

    Shared by the coding launch and the publication of that launch's result, so
    both are bound to the same original grant, claim, request, scope and head.
    Each call re-verifies through ``verify_coding_head``; it grants nothing.
    """
    from .ckr6_production.autonomous_aggregate import AggregateReceipt
    from .ckr6_production.autonomous_service import Ckr6AutonomyService
    from .ckr6_production.task_approval import ScopedTaskApproval, task_approval_identity
    from .coding_worker_contract import CodingWorkerOperation

    if (type(service) is not Ckr6AutonomyService
            or type(worker_request) is not CodingWorkerRequest
            or worker_request.operation is CodingWorkerOperation.REPAIR
            or type(scheduler_claim) is not dict
            or set(scheduler_claim) != {
                "workflow_id", "task_id", "owner", "request_id", "repository",
                "pr_number", "head_sha", "issue_number", "assignment_id",
            }):
        raise CodingDispatchBlocked("ckr6-autonomous-worker-unbound")

    scheduler_claim = dict(scheduler_claim)
    if (any(type(scheduler_claim[k]) is not str or not scheduler_claim[k].strip()
            for k in ("workflow_id", "task_id", "owner", "request_id", "repository",
                      "head_sha", "assignment_id"))
            or any(type(scheduler_claim[k]) is not int or scheduler_claim[k] < 1
                   for k in ("pr_number", "issue_number"))):
        raise CodingDispatchBlocked("ckr6-autonomous-worker-unbound")

    def require_current() -> tuple[object, object]:
        try:
            proof, approval = service.verify_coding_head(pr_number, head_sha)
        except Exception:
            raise CodingDispatchBlocked("ckr6-autonomous-head-unverified") from None
        if (type(proof) is not AggregateReceipt
                or type(approval) is not ScopedTaskApproval
                or proof.repository != approval.repository
                or proof.pr_number != approval.pr_number
                or proof.head_sha != head_sha
                or proof.issue_number != approval.issue_number
                or proof.task_approval_id != task_approval_identity(approval)
                or proof.status not in {"sufficient", "not-needed"}
                or approval.task_id != scheduler_claim["assignment_id"]
                or scheduler_claim["repository"] != proof.repository
                or scheduler_claim["pr_number"] != pr_number
                or scheduler_claim["head_sha"] != head_sha
                or scheduler_claim["issue_number"] != proof.issue_number
                or scheduler_claim["task_id"] != worker_request.task_id
                or scheduler_claim["request_id"] != worker_request.request_id
                or not set(worker_request.allowed_paths) <= set(approval.allowed_paths)
                or worker_request.repository != proof.repository
                or worker_request.base_sha != approval.base_sha
                or worker_request.issue_or_handoff_identity not in {
                    str(proof.issue_number), f"issue:{proof.issue_number}",
                }):
            raise CodingDispatchBlocked("ckr6-autonomous-worker-binding-mismatch")
        return proof, approval

    return scheduler_claim, require_current


def run_verified_head_coding_stage(
    *, service: Any, pr_number: int, head_sha: str,
    scheduler_claim: object, worker_request: object, repository: Any,
    provider_invoke: Callable[[CodingWorkerRequest], CodingWorkerResult],
    verify_result: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_result: Callable[[CodingWorkerRequest], CodingWorkerResult] | None = None,
    guidance_reader: Callable[[str], Any] | None = None,
    guided_launcher: Callable[[CodingWorkerRequest, GuidanceCarriage], Any] | None = None,
    holder_termination: Callable[[CodingWorkerRequest], Any] | None = None,
) -> Any:
    """Use the original approved Scheduler claim after protected direct CKR6.

    A ``sufficient`` verified result launches only through ``guided_launcher``, with the signed selection
    re-resolved by ``guidance_reader`` before the claim and again before provider I/O. ``provider_invoke`` serves
    ``not-needed`` only; there is no plain-prompt fallback for a material task.

    This host-only route consumes no GitHub comment or user-authored receipt.
    The existing Ckr6AutonomyService independently verifies signed producer
    evidence, trusted-run origin, the current head, and the live owner grant.
    It cannot create a Scheduler task or approve an unapproved one.
    Failed-repair operations retain their separate exact-attempt preflight.
    """
    from .scheduler_coding_worker_adapter import GovernedCodingWorkerTaskAdapter

    if not callable(provider_invoke) or not callable(verify_result):
        raise CodingDispatchBlocked("ckr6-autonomous-worker-unbound")
    # Snapshot the exact claim before any protected read. Scheduler and the
    # Executor still own every durable approval and single-use reservation.
    scheduler_claim, require_current = verified_head_binding(
        service=service, pr_number=pr_number, head_sha=head_sha,
        scheduler_claim=scheduler_claim, worker_request=worker_request)

    require_protected_scheduler_store(repository)
    preclaim = require_current()

    def carriage_of(proof: Any) -> GuidanceCarriage:
        return _carriage(proof.status, _result_of(proof), guidance_reader)

    def require_same_binding() -> None:
        if require_current() != preclaim:
            raise CodingDispatchBlocked("ckr6-autonomous-worker-binding-mismatch")

    return _run_claimed_stage(
        repository=repository, scheduler_claim=scheduler_claim, worker_request=worker_request,
        require_current=require_same_binding,
        first_carriage=lambda: carriage_of(preclaim[0]),
        carriage_now=lambda: carriage_of(require_current()[0]),
        recovery_result=lambda: _result_of(require_current()[0]),
        build_adapter=lambda invoke, verify, delivery: GovernedCodingWorkerTaskAdapter(
            request=worker_request, workflow_id=scheduler_claim["workflow_id"],
            expected_owner=scheduler_claim["owner"],
            invoke=invoke, verify=verify, delivery_binding=delivery),
        provider_invoke=provider_invoke, verify_result=verify_result,
        read_result=read_result, guided_launcher=guided_launcher,
        holder_termination=holder_termination,
    )


def scheduler_claim_guard(
    *, repository: Any, scheduler_claim: dict,
    worker_request: CodingWorkerRequest,
) -> Callable[[Any], bool]:
    """Build the protected callback guard for a pre-existing Scheduler child.

    This factory captures host-owned claim metadata, never PR/event payload.
    Missing, revoked, blocked or consumed Scheduler stages cannot wake coding.
    It authorizes no dispatch: the execution seam repeats its own checks.
    """
    if (type(scheduler_claim) is not dict
            or set(scheduler_claim) != {
                "workflow_id", "task_id", "owner", "request_id", "repository",
                "pr_number", "head_sha", "issue_number", "assignment_id",
            }
            or type(worker_request) is not CodingWorkerRequest):
        raise CodingDispatchBlocked("ckr6-scheduler-claim-guard-invalid")
    captured = dict(scheduler_claim)

    def ready(proof: Any) -> bool:
        from .ckr6_production.autonomous_aggregate import AggregateReceipt
        from workflow_scheduler.models import TaskStatus

        try:
            if (type(proof) is not AggregateReceipt
                    or proof.status not in {"sufficient", "not-needed"}
                    or proof.repository != captured["repository"]
                    or proof.pr_number != captured["pr_number"]
                    or proof.head_sha != captured["head_sha"]
                    or proof.issue_number != captured["issue_number"]
                    or worker_request.repository != proof.repository
                    or worker_request.task_id != captured["task_id"]
                    or worker_request.request_id != captured["request_id"]):
                return False
            require_protected_scheduler_store(repository)
            task = repository.get_task(worker_request.task_id)
            recovery = task is not None and task.status is TaskStatus.RUNNING
            _require_bound_task(
                repository, captured, worker_request, recovery=recovery,
            )
            if recovery and repository.read_unconfirmed_coding_worker_claim(
                worker_request.task_id, worker_request.request_id,
                workflow_id=captured["workflow_id"],
                owner=captured["owner"],
                operation=worker_request.operation.value,
            ) is None:
                return False
            return True
        except Exception:
            return False

    return ready


def require_completed_coding_task(repository: Any, scheduler_claim: dict) -> Any:
    """Return the original settled Scheduler coding task, or None.

    Used by assignment completion, whichever route did the coding. A COMPLETED
    task proves only that coding settled; it is never QA, validation, merge or
    closure evidence. Never re-dispatches.
    """
    from .coding_worker_contract import CodingWorkerOperation
    from workflow_scheduler.models import TaskMode, TaskStatus

    if type(scheduler_claim) is not dict:
        return None
    task_id = scheduler_claim.get("task_id")
    if (type(task_id) is not str or not task_id
            or type(scheduler_claim.get("workflow_id")) is not str
            or type(scheduler_claim.get("owner")) is not str
            or type(scheduler_claim.get("request_id")) is not str):
        return None
    require_protected_scheduler_store(repository)
    task = repository.get_task(task_id)
    if (task is None or task.id != task_id
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != scheduler_claim["request_id"]
            or task.action not in tuple(
                "coding-worker:" + op.value for op in CodingWorkerOperation)
            or task.mode is not TaskMode.PRODUCTION
            or task.production_ready is not True
            or task.status is not TaskStatus.COMPLETED
            or task.lease_lock is not None
            or type(task.payload) is not dict
            or task.payload.get("coding_worker_request_id") != scheduler_claim["request_id"]
            or type(task.payload.get("result")) is not dict):
        return None
    return task


def _require_bound_task(repository: Any, scheduler_claim: dict,
                        worker_request: CodingWorkerRequest, *,
                        recovery: bool = False) -> Any:
    """Recheck one existing Scheduler child, workflow and original approval."""
    from workflow_scheduler.models import (
        ApprovalDecision, TaskMode, TaskStatus, WorkflowMode, WorkflowStatus,
    )

    task = repository.get_task(worker_request.task_id)
    expected_payload = {"coding_worker_request_id": worker_request.request_id}
    if recovery:
        valid_status = (
            task is not None and task.status is TaskStatus.RUNNING
            and task.lease_lock is not None
            and type(task.payload) is dict
            and set(task.payload) in (
                {"coding_worker_request_id", "external_execution_state"},
                {"coding_worker_request_id", "external_execution_state", "guidance_delivery"},
            )
            and (
                "guidance_delivery" not in task.payload
                or (
                    type(task.payload["guidance_delivery"]) is dict
                    and set(task.payload["guidance_delivery"]) == {
                        "classification", "guidance_identity_sha256", "launch_context_sha256",
                    }
                    and task.payload["guidance_delivery"].get("classification") == LAUNCH_BOUND
                    and _valid_hash(task.payload["guidance_delivery"].get("guidance_identity_sha256"))
                    and _valid_hash(task.payload["guidance_delivery"].get("launch_context_sha256"))
                    and task.payload.get("external_execution_state") == "dispatch_reserved"
                )
            )
            and task.payload.get("coding_worker_request_id") == worker_request.request_id
            and task.payload.get("external_execution_state") in (
                "unconfirmed", "dispatch_reserved",
            )
        )
    else:
        valid_status = (
            task is not None and task.status is TaskStatus.DRAFT
            and task.lease_lock is None and task.payload == expected_payload
        )
    if (not valid_status
            or task.id != worker_request.task_id
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != worker_request.request_id
            or task.action != "coding-worker:" + worker_request.operation.value
            or task.mode is not TaskMode.PRODUCTION
            or task.production_ready is not True):
        raise CodingDispatchBlocked("ckr6-scheduler-task-unbound")
    workflow = repository.get_workflow(task.workflow_id)
    if (workflow is None
            or workflow.mode is not WorkflowMode.PRODUCTION
            or workflow.status is not WorkflowStatus.RUNNING
            or workflow.created_by != task.owner
            or task.id not in workflow.tasks):
        raise CodingDispatchBlocked("ckr6-scheduler-workflow-not-running")
    approval = repository.get_approval_request(task.id)
    if approval is None or approval.decision is not ApprovalDecision.APPROVED:
        raise CodingDispatchBlocked("ckr6-scheduler-owner-approval-missing")
    return task


def _execute_bound_task(repository: Any, scheduler_claim: dict,
                        worker_request: CodingWorkerRequest, adapter: Any) -> Any:
    """The one canonical production task/claim/approval/Executor check."""
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor

    task = _require_bound_task(repository, scheduler_claim, worker_request)
    # Enforce the Executor's original workflow-currentness check at claim time.
    task._require_running_workflow = True
    # Preserve the original Executor -> SQLite claim, atomic launch
    # reservation, crash reconciliation and independent result verification.
    # Do not call execute_claimed(), execute(), or the worker directly.
    return Executor(adapter, repository, AuditLogger(repository)).execute(task)


@dataclass(frozen=True, slots=True)
class ProtectedCIRepairBindings:
    """Owner-installed existing Scheduler claim and Claude host for one CI attempt.

    This is a transport container, not an authorization. The canonical
    Scheduler/Executor rechecks all stored task permissions at launch.
    """
    repository: Any
    scheduler_claim: dict
    worker_request: CodingWorkerRequest
    protected_claude_host: Any


# The owner-installed host reads that a repair needs.
ByAttempt = Callable[[str], Any]
ForFailure = Callable[[Any], Any]
LessonRead = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def run_verified_ci_repair_stage(
    failure: Any, provider_prompt: str, guidance: tuple, admission: Any, *,
    scheduler_claim: dict, worker_request: CodingWorkerRequest,
    repository: Any, protected_claude_host: Any,
    verify_current_failure: ByAttempt,
    guidance_reader: ByAttempt,
    lesson_task: ForFailure,
    execute_lesson_read: LessonRead,
) -> str:
    """Reuse the EXISTING Scheduler REPAIR Executor and Claude guided launcher.

    Called exclusively by ModelGateway's consumed, verified failed-repair
    receipt. This does not create a new claim, Scheduler task or authorization.
    Failures after reserved dispatch stay uncertain, never launch a second
    repair. The protected host owns worker workspace readback and receipts.
    """
    _require_repair_lock()
    from .coding_worker_contract import CodingWorkerOperation
    from .coding_worker_claude_scheduler_host import ProtectedClaudeCodingWorkerHost
    from .ckr6_production.debugging import VerifiedDebuggingFailure
    from .ckr6_model_gateway.contract import AdmissionProof
    from .scheduler_coding_worker_adapter import GovernedCodingWorkerTaskAdapter
    from workflow_scheduler.models import TaskStatus

    # ``not-needed`` is admitted for a repair only after the canonical complete
    # assessment (Ckr6Admitter), and then there is no lesson to carry.
    material = type(admission) is AdmissionProof and admission.result_status == "sufficient"
    if (type(worker_request) is not CodingWorkerRequest
            or worker_request.operation is not CodingWorkerOperation.REPAIR
            or type(protected_claude_host) is not ProtectedClaudeCodingWorkerHost
            or protected_claude_host.request is not worker_request
            or type(admission) is not AdmissionProof
            or admission.operation != "failed-repair"
            or admission.result_status not in ("sufficient", "not-needed")
            or (not material and (admission.selected_lesson_ids or admission.expected_material))
            or type(provider_prompt) is not str or not provider_prompt
            or type(guidance) is not tuple or bool(guidance) is not material
            or any(type(g) is not ResolvedGuidance for g in guidance)
            or not callable(verify_current_failure)
            or not callable(guidance_reader)
            or not callable(lesson_task)
            or not callable(execute_lesson_read)
            or type(failure) is not VerifiedDebuggingFailure
            or admission.attempt_id != failure.attempt_id
            or worker_request.normalized_failure_evidence_id_or_none != failure.attempt_id
            or worker_request.repository != failure.repository
            or worker_request.base_sha != failure.head_sha
            or type(scheduler_claim) is not dict
            or scheduler_claim.get("head_sha") != failure.head_sha
            or scheduler_claim.get("pr_number") != failure.pr_number
            or scheduler_claim.get("issue_number") != failure.issue_number
            or scheduler_claim.get("task_id") != worker_request.task_id
            or scheduler_claim.get("request_id") != worker_request.request_id):
        raise CodingDispatchBlocked("ckr6-repair-runtime-unbound")

    def require_current() -> None:
        if verify_current_failure(admission.attempt_id) != failure:
            raise CodingDispatchBlocked("ckr6-repair-attempt-stale")

    require_protected_scheduler_store(repository)
    require_current()
    # The Scheduler's canonical claim guard binds task, workflow, original
    # approval, scope and one-use launch, without accepting worker assertions.
    task = repository.get_task(worker_request.task_id)
    if task is not None and task.status is TaskStatus.RUNNING:
        # Existing receipt-only reconciliation settles the ORIGINAL held
        # SQLite claim. It never launches the provider or recomputes a grant.
        # Reuse it rather than inventing a retry queue or another executor.
        token = repository.read_unconfirmed_coding_worker_claim(
            worker_request.task_id, worker_request.request_id,
            workflow_id=scheduler_claim["workflow_id"],
            owner=scheduler_claim["owner"],
            operation=worker_request.operation.value,
        )
        if token is None:
            raise CodingDispatchBlocked("ckr6-repair-reconciliation-claim-unavailable")
        require_current()
        if protected_claude_host.reconcile(repository, claim_token=token) is not True:
            raise CodingDispatchBlocked("ckr6-repair-reconciliation-unconfirmed")
        require_current()
        settled = repository.get_task(worker_request.task_id)
        if settled is None or settled.status is not TaskStatus.COMPLETED:
            raise CodingDispatchBlocked("ckr6-repair-reconciliation-not-complete")
        return "pass"

    def before_provider(bound: CodingWorkerRequest) -> None:
        require_current()
        _require_bound_task(repository, scheduler_claim, bound, recovery=True)

    def authorize_dispatch(bound: CodingWorkerRequest) -> None:
        # Same F04 linearization as the claimed stage: commit the provider
        # dispatch decision only while workflow/approval still admit it.
        token = repository.read_unconfirmed_coding_worker_claim(
            bound.task_id, bound.request_id,
            workflow_id=scheduler_claim["workflow_id"],
            owner=scheduler_claim["owner"],
            operation=bound.operation.value,
        )
        if token is None or repository.authorize_coding_worker_provider_dispatch(
            bound.task_id, bound.request_id, token,
        ) is not True:
            raise CodingDispatchBlocked("ckr6-scheduler-dispatch-authorization-refused")

    _require_bound_task(repository, scheduler_claim, worker_request)
    if material:
        invoke, binding = _repair_with_lessons(
            failure, provider_prompt, guidance, admission,
            scheduler_claim=scheduler_claim, worker_request=worker_request, repository=repository,
            protected_claude_host=protected_claude_host, require_current=require_current,
            guidance_reader=guidance_reader, lesson_task=lesson_task,
            execute_lesson_read=execute_lesson_read,
            before_provider=before_provider, authorize_dispatch=authorize_dispatch)
    else:
        try:
            prompt, start = protected_claude_host.unguided_repair_launcher(worker_request, failure)
        except ValueError as exc:
            raise CodingDispatchBlocked(f"ckr6-repair-launch-refused: {exc}") from None

        def invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
            before_provider(bound)
            authorize_dispatch(bound)
            return start()

        binding = {
            "classification": NO_APPLICABLE_LESSON,
            "guidance_identity_sha256": guidance_identity_sha256([]),
            "launch_context_sha256": sha256_text(prompt),
        }

    def guarded_invoke(bound: CodingWorkerRequest) -> CodingWorkerResult:
        require_current()
        result = invoke(bound)
        require_current()
        return result

    def guarded_verify(bound: CodingWorkerRequest, result: CodingWorkerResult) -> bool:
        require_current()
        verified = protected_claude_host._verify(bound, result)
        require_current()
        return verified

    adapter = GovernedCodingWorkerTaskAdapter(
        request=worker_request,
        workflow_id=scheduler_claim["workflow_id"],
        expected_owner=scheduler_claim["owner"],
        invoke=guarded_invoke,
        verify=guarded_verify,
        delivery_binding=binding,
    )
    result = _execute_bound_task(repository, scheduler_claim, worker_request, adapter)
    status = str(getattr(result, "status", "execution-unconfirmed"))
    # The task is now governance-blocked and later ticks cannot say why.
    return f"blocked: {result.error}" if status == "blocked" else status


def _repair_with_lessons(
    failure: Any, provider_prompt: str, guidance: tuple, admission: Any, *,
    scheduler_claim: dict, worker_request: CodingWorkerRequest, repository: Any,
    protected_claude_host: Any, require_current: Callable[[], None],
    guidance_reader: Callable[[str], Any], lesson_task: Callable[[Any], Any],
    execute_lesson_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    before_provider: Callable[[CodingWorkerRequest], None],
    authorize_dispatch: Callable[[CodingWorkerRequest], None],
) -> tuple[Callable[[CodingWorkerRequest], CodingWorkerResult], dict | None]:
    """The repair launch whose edits stay locked until the worker has assessed its lessons."""
    # Reuse the established CKR6 Scheduler carriage, which already
    # authenticates selected identities, independently rereads exact Notion
    # revisions/digests, and builds the canonical text-free launch binding.
    # The gateway's resolved objects must be identical to fresh readback.
    if tuple(g.lesson_id for g in guidance) != admission.selected_lesson_ids:
        raise CodingDispatchBlocked("ckr6-repair-selected-lessons-mismatch")
    selected_result = {
        "status": "sufficient",
        "selected_lesson_ids": list(admission.selected_lesson_ids),
        "selected_lessons": [
            {"lesson_id": g.lesson_id, "source_revision": g.source_revision,
             "guidance_sha256": g.digest} for g in guidance
        ],
    }

    def reread_carriage() -> GuidanceCarriage:
        require_current()
        return _carriage("sufficient", selected_result, guidance_reader)

    carriage = reread_carriage()
    if carriage.guidance != guidance:
        raise CodingDispatchBlocked("ckr6-repair-guidance-changed")
    # ``provider_prompt`` is the text the CKR6 receipt was consumed for; it
    # is not itself sent to Claude. The protected launch rebuilds its prompt
    # from the reread carriage plus the verified failure packet. Bind the
    # two: the consumed prompt must carry exactly the advisory block that
    # the launch will carry, so a receipt for other guidance cannot launch.
    if carriage.context not in provider_prompt:
        raise CodingDispatchBlocked("ckr6-repair-admitted-guidance-mismatch")
    launcher = lambda bound, current: protected_claude_host.guided_launcher(
        bound, current, failure=failure,
        lesson=(lambda: lesson_task(failure), execute_lesson_read),
    )
    invoke = _guided_invoke(
        reread_carriage, carriage, _prepared_launcher(launcher, worker_request, carriage),
        lambda bound, current: _record_guided_launch(
            repository, scheduler_claim, bound, current,
        ),
        before_provider,
        authorize_dispatch,
    )
    return invoke, carriage.binding()


def bind_ci_repair_runner(
    *, read_existing_repair: Callable[[Any], ProtectedCIRepairBindings | None],
    verify_current_failure: ByAttempt,
    guidance_reader: ByAttempt,
    lesson_task: ForFailure,
    execute_lesson_read: LessonRead,
) -> Callable[[Any, str, tuple, Any], str]:
    """Bind the pre-existing protected Scheduler/Claude ports once at startup.

    The owner-installed host supplies the lookup for an *already approved*
    task, not any values from PR files, model output, or GitHub comments.
    This is reused by the sole public CI callback on TrustedCoderHost.
    """
    _require_repair_lock()
    if not all(callable(port) for port in (
        read_existing_repair, verify_current_failure, guidance_reader,
        lesson_task, execute_lesson_read,
    )):
        raise CodingDispatchBlocked("ckr6-repair-bindings-unavailable")

    def run(failure: Any, prompt: str, guidance: tuple, admission: Any) -> str:
        binding = read_existing_repair(failure)
        if type(binding) is not ProtectedCIRepairBindings:
            raise CodingDispatchBlocked("ckr6-repair-task-not-approved")
        return run_verified_ci_repair_stage(
            failure, prompt, guidance, admission,
            scheduler_claim=binding.scheduler_claim,
            worker_request=binding.worker_request,
            repository=binding.repository,
            protected_claude_host=binding.protected_claude_host,
            verify_current_failure=verify_current_failure,
            guidance_reader=guidance_reader,
            lesson_task=lesson_task,
            execute_lesson_read=execute_lesson_read,
        )
    return run
