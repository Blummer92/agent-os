"""CKR6-bound protected Git publication, separate from coding-worker execution.

Only a trusted publisher with its own credentialed Git-object transport may
call this module. It never grants a write from a CKR6 or worker receipt.
It reuses the existing two-phase, exact-path, non-force Git object writer.

Two admission routes reach one publication body, as in the Scheduler dispatch:
``publish_scoped_result`` for an owner-comment prewrite receipt, and
``publish_verified_head_result`` for the original owner-approved assignment.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import re
from typing import Any

from .ckr6_actions_prewrite import _pr_binding, prewrite_decision
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .ckr6_scheduler_dispatch import (
    SCHEDULER_CLAIM_KEYS, CodingDispatchBlocked, require_protected_scheduler_store,
    verified_head_binding,
)
from .coding_worker_contract import (
    CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus,
)


# The prewrite claim is the canonical Scheduler claim minus the assignment
# binding only the verified-head route carries.
_CLAIM_KEYS = SCHEDULER_CLAIM_KEYS - {"assignment_id"}


class PublicationBlocked(ValueError):
    """No Git write authority was established."""


def publish_scoped_result(
    receipt: object,
    event: object,
    *,
    scheduler_claim: object,
    worker_request: object,
    worker_result: object,
    repository: Any,
    github_reader: Any,
    ckr6_reader: Any,
    verified_worker_readback: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_verified_file_bytes: Callable[[CodingWorkerRequest, CodingWorkerResult], object],
    current_publish_grant: Callable[[], object],
    atomic_request: Any,
    confirmation: Any,
    git_transport: Any,
) -> Any:
    """Publish only after Scheduler settlement AND a separate fresh grant.

    Worker-supplied data never establishes publish authority. The Git
    publisher must run in a process without the provider's credentials,
    independently verify candidate blob identities and current grants, and
    protect its own Git token from worker-controlled code.
    """
    from scripts.agent_os_github_git_objects.models import (
        AtomicCommitConfirmation, AtomicCommitRequest,
    )

    if not receipt_is_admitted(receipt, event):
        raise PublicationBlocked("ckr6-publish-admission-refused")
    require_protected_scheduler_store(repository)
    if (type(scheduler_claim) is not dict
            or set(scheduler_claim) != _CLAIM_KEYS
            or type(worker_request) is not CodingWorkerRequest
            or type(worker_result) is not CodingWorkerResult
            or type(atomic_request) is not AtomicCommitRequest
            or type(confirmation) is not AtomicCommitConfirmation
            or not callable(verified_worker_readback)
            or not callable(read_verified_file_bytes)
            or not callable(current_publish_grant)):
        raise PublicationBlocked("ckr6-publish-inputs-untrusted")
    pr, head = receipt["pr_number"], receipt["head_sha"]
    if worker_request.base_sha != head:
        raise PublicationBlocked("ckr6-publish-scope-mismatch")

    def admission() -> None:
        from .ckr6_actions_prewrite import PrewriteBlocked
        decision = prewrite_decision(
            event, transport=github_reader, reader=ckr6_reader,
        )
        if decision != receipt:
            raise PublicationBlocked("ckr6-publish-admission-revoked")
        try:
            issue, branch = _pr_binding(github_reader.read_pull(pr), pr, head)
        except (PrewriteBlocked, TypeError, ValueError):
            raise PublicationBlocked("ckr6-publish-head-unavailable") from None
        if (issue != receipt["linked_issue_number"]
                or branch != atomic_request.branch):
            raise PublicationBlocked("ckr6-publish-head-mismatch")

    return _publish_settled_result(
        repository=repository, scheduler_claim=scheduler_claim,
        worker_request=worker_request, worker_result=worker_result,
        pr=pr, head=head, issue=receipt["linked_issue_number"],
        admission=admission,
        admission_identity={"selector_comment_id": receipt["selector_comment_id"]},
        verified_worker_readback=verified_worker_readback,
        read_verified_file_bytes=read_verified_file_bytes,
        current_publish_grant=current_publish_grant,
        branch=atomic_request.branch, git_transport=git_transport,
        atomic_request=atomic_request, confirmation=confirmation,
    )


def publish_verified_head_result(
    *,
    service: Any,
    scheduler_claim: object,
    worker_request: object,
    worker_result: object,
    repository: Any,
    verified_worker_readback: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_verified_file_bytes: Callable[[CodingWorkerRequest, CodingWorkerResult], object],
    current_publish_grant: Callable[[], object],
    git_transport: Any,
) -> Any:
    """Publish the original assignment's settled output as one commit on its claim head.

    Admission is the same live check the coding launch used: a verified CKR6
    head under the owner's current grant. It is still not permission to push.
    ``current_publish_grant`` stays a separate, independently read decision,
    and GitHub compares its ref in the same atomic mutation that moves the head.

    The verified bytes are uploaded here, because the Git writer only references
    blobs GitHub already holds. A missing grant stops this before any write.
    """
    if (type(scheduler_claim) is not dict or type(worker_request) is not CodingWorkerRequest
            or type(worker_result) is not CodingWorkerResult
            or not callable(verified_worker_readback)
            or not callable(read_verified_file_bytes)
            or not callable(current_publish_grant)
            or not callable(getattr(git_transport, "create_blob", None))):
        raise PublicationBlocked("ckr6-publish-inputs-untrusted")
    try:
        claim, require_current = verified_head_binding(
            service=service, pr_number=scheduler_claim.get("pr_number"),
            head_sha=scheduler_claim.get("head_sha"),
            scheduler_claim=scheduler_claim, worker_request=worker_request)
        require_protected_scheduler_store(repository)
        admitted = require_current()
    except CodingDispatchBlocked as exc:
        raise PublicationBlocked(str(exc)) from None

    def admission() -> None:
        try:
            current = require_current()
        except CodingDispatchBlocked:
            raise PublicationBlocked("ckr6-publish-admission-revoked") from None
        if current != admitted:
            raise PublicationBlocked("ckr6-publish-admission-revoked")

    return _publish_settled_result(
        repository=repository, scheduler_claim=claim,
        worker_request=worker_request, worker_result=worker_result,
        pr=claim["pr_number"], head=claim["head_sha"], issue=claim["issue_number"],
        admission=admission,
        admission_identity={"task_approval_id": admitted[0].task_approval_id},
        verified_worker_readback=verified_worker_readback,
        read_verified_file_bytes=read_verified_file_bytes,
        current_publish_grant=current_publish_grant,
        branch=admitted[1].head_ref, git_transport=git_transport,
    )


def publish_verified_repair_result(
    *,
    service: Any,
    scheduler_claim: object,
    worker_request: object,
    worker_result: object,
    repository: Any,
    verified_worker_readback: Callable[[CodingWorkerRequest, CodingWorkerResult], bool],
    read_verified_file_bytes: Callable[[CodingWorkerRequest, CodingWorkerResult], object],
    current_publish_grant: Callable[[], object],
    read_verified_failure: Callable[[str], object],
    task_metadata: object,
    git_transport: Any,
) -> Any:
    """Publish one settled CI REPAIR through the existing protected Git writer.

    The original owner grant, the current CKR6 head and the *current* failed
    CI attempt are separate inputs. A ModelGateway proof, worker reply or
    completed Scheduler row is never, on its own, publication authority.

    The protected publisher independently re-reads all three immediately
    before every mutating Git operation; failed or uncertain reads stop.
    """
    from .ckr6_production.autonomous_service import Ckr6AutonomyService
    from .ckr6_production.autonomous_aggregate import AggregateReceipt
    from .ckr6_production.task_approval import ScopedTaskApproval, task_approval_identity
    from .ckr6_production.debugging import VerifiedDebuggingFailure
    from .ckr6_production.host import TrustedTaskMetadata
    from .coding_worker_contract import CodingWorkerOperation
    from .ckr_guidance_delivery import LAUNCH_BOUND, NO_APPLICABLE_LESSON, guidance_identity_sha256

    expected_claim_keys = SCHEDULER_CLAIM_KEYS
    if (type(service) is not Ckr6AutonomyService
            or type(scheduler_claim) is not dict
            or set(scheduler_claim) != expected_claim_keys
            or type(worker_request) is not CodingWorkerRequest
            or worker_request.operation is not CodingWorkerOperation.REPAIR
            or type(worker_result) is not CodingWorkerResult
            or type(task_metadata) is not TrustedTaskMetadata
            or not callable(verified_worker_readback)
            or not callable(read_verified_file_bytes)
            or not callable(current_publish_grant)
            or not callable(read_verified_failure)
            or not callable(getattr(git_transport, "create_blob", None))):
        raise PublicationBlocked("ckr6-repair-publish-inputs-untrusted")

    try:
        task_metadata.validate()
    except Exception:
        raise PublicationBlocked("ckr6-repair-publish-task-metadata-invalid") from None

    attempt_id = worker_request.normalized_failure_evidence_id_or_none
    if (type(attempt_id) is not str
            or re.fullmatch(r"ci-[1-9][0-9]{0,18}-attempt-[1-9][0-9]*", attempt_id) is None):
        raise PublicationBlocked("ckr6-repair-publish-attempt-unbound")

    def current():
        try:
            failure = read_verified_failure(attempt_id)
        except Exception:
            raise PublicationBlocked("ckr6-repair-publish-failure-unavailable") from None
        if type(failure) is not VerifiedDebuggingFailure:
            raise PublicationBlocked("ckr6-repair-publish-failure-unverified")
        try:
            failure.validate()
            proof, approval = service.verify_coding_head(
                scheduler_claim["pr_number"], scheduler_claim["head_sha"])
            metadata = service.assignment(
                scheduler_claim["repository"], scheduler_claim["pr_number"])
        except Exception:
            raise PublicationBlocked("ckr6-repair-publish-current-head-unverified") from None
        if (type(proof) is not AggregateReceipt or type(approval) is not ScopedTaskApproval
                or proof.status not in {"sufficient", "not-needed"}
                or proof.task_approval_id != task_approval_identity(approval)
                or approval.task_id != scheduler_claim["assignment_id"]
                or proof.repository != approval.repository
                or proof.issue_number != approval.issue_number
                or proof.pr_number != approval.pr_number
                or proof.head_sha != scheduler_claim["head_sha"]
                or failure.repair_context != "ci-diagnosis"
                or failure.attempt_id != attempt_id
                or failure.task_id != approval.task_id
                or failure.task_reference != task_metadata.task_reference
                or dict(failure.hints) != dict(task_metadata.hints)
                or task_metadata.task_id != approval.task_id
                or task_metadata.repository != approval.repository
                or task_metadata.linked_issue_numbers != (approval.issue_number,)
                or metadata.task_id != approval.task_id
                or metadata.linked_issue_numbers != (approval.issue_number,)
                or failure.repository != approval.repository
                or failure.pr_number != approval.pr_number
                or failure.issue_number != approval.issue_number
                or failure.head_sha != proof.head_sha
                or scheduler_claim["repository"] != approval.repository
                or scheduler_claim["pr_number"] != approval.pr_number
                or scheduler_claim["issue_number"] != approval.issue_number
                or scheduler_claim["head_sha"] != failure.head_sha
                or scheduler_claim["task_id"] != worker_request.task_id
                or scheduler_claim["request_id"] != worker_request.request_id
                or worker_request.repository != approval.repository
                or worker_request.base_sha != failure.head_sha
                or worker_request.issue_or_handoff_identity not in {
                    str(approval.issue_number), f"issue:{approval.issue_number}"}
                or not set(worker_request.allowed_paths) <= set(approval.allowed_paths)):
            raise PublicationBlocked("ckr6-repair-publish-binding-mismatch")

        # Do not publish an ordinary or advisory-only model result as CI REPAIR.
        # This is additional to the normal settled task and receipt checks
        # in the shared publisher; it does not itself authorize a Git write.
        task = repository.get_task(worker_request.task_id)
        output = task.payload.get("result") if task is not None and type(task.payload) is dict else None
        delivered = output.get("guidance_delivery") if type(output) is dict else None
        if (task is None or task.action != "coding-worker:repair"
                or type(delivered) is not dict
                # Host-written: lessons bound into the launch, or a complete
                # search that found none to bind.
                or delivered.get("classification") not in (LAUNCH_BOUND, NO_APPLICABLE_LESSON)
                or (delivered.get("classification") == NO_APPLICABLE_LESSON
                    and guidance_identity_sha256([]) != delivered.get("guidance_identity_sha256"))
                or any(type(delivered.get(key)) is not str
                       or re.fullmatch(r"[0-9a-f]{64}", delivered[key]) is None
                       for key in ("guidance_identity_sha256", "launch_context_sha256"))):
            raise PublicationBlocked("ckr6-repair-publish-guidance-unverified")
        return (failure, proof, approval)

    original = current()

    def admission() -> None:
        if current() != original:
            raise PublicationBlocked("ckr6-repair-publish-admission-revoked")

    return _publish_settled_result(
        repository=repository, scheduler_claim=scheduler_claim,
        worker_request=worker_request, worker_result=worker_result,
        pr=scheduler_claim["pr_number"], head=scheduler_claim["head_sha"],
        issue=scheduler_claim["issue_number"], admission=admission,
        admission_identity={"task_approval_id": original[1].task_approval_id,
                            "failed_attempt_id": attempt_id},
        verified_worker_readback=verified_worker_readback,
        read_verified_file_bytes=read_verified_file_bytes,
        current_publish_grant=current_publish_grant,
        branch=original[2].head_ref, git_transport=git_transport,
    )


def published_output_matches(
    git_reader: Any, *, repository: str, start: str, head: str,
    files: Mapping[str, tuple[str, str]],
) -> bool:
    """True only when ``head`` is one commit on ``start`` holding exactly these files.

    ``files`` maps each path to the (mode, blob SHA) the host recorded from the
    worker's output. Git's content identities decide, never a commit SHA the
    worker reports: a worker without Git access cannot know one.
    """
    if not files:
        return False
    commit = git_reader.get_commit(repository, head)
    if commit.sha != head or commit.parent_shas != (start,):
        return False
    delta = git_reader.compare(repository, base_sha=start, head_sha=head)
    if (delta.status != "ahead" or delta.total_commits != 1
            or len(delta.changed_files) != len(files)
            or any(item.status not in ("added", "modified")
                   or item.path not in files
                   or files[item.path][1] != item.blob_sha
                   for item in delta.changed_files)):
        return False
    tree = git_reader.get_tree(repository, commit.tree_sha, recursive=True)
    published = {entry.path: (entry.mode, entry.sha) for entry in tree.entries}
    return not tree.truncated and all(published.get(path) == tuple(identity)
                                      for path, identity in files.items())


def _publish_settled_result(
    *, repository: Any, scheduler_claim: dict,
    worker_request: CodingWorkerRequest, worker_result: CodingWorkerResult,
    pr: int, head: str, issue: int,
    admission: Callable[[], None], admission_identity: dict[str, object],
    verified_worker_readback: Callable[..., bool],
    read_verified_file_bytes: Callable[..., object],
    current_publish_grant: Callable[[], object],
    branch: str, git_transport: Any,
    atomic_request: Any = None, confirmation: Any = None,
) -> Any:
    """The one publication body, after an admission route has admitted the result.

    A caller that supplies ``atomic_request`` has already uploaded its blobs and
    confirmed an exact plan. Otherwise both are derived here from the bytes this
    process verified, under the same checks before each write.
    """
    from workflow_scheduler.models import TaskMode, TaskStatus
    from scripts.agent_os_github_git_objects.models import (
        AtomicCommitConfirmation, AtomicCommitRequest, GitTreeEntry,
    )
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs, execute_atomic_commit_from_blobs,
    )

    task = repository.get_task(worker_request.task_id)
    output = task.payload.get("result") if task is not None and type(task.payload) is dict else None
    if (task is None or task.status is not TaskStatus.COMPLETED
            or task.mode is not TaskMode.PRODUCTION
            or task.id != scheduler_claim["task_id"]
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != worker_request.request_id
            or scheduler_claim["request_id"] != worker_request.request_id
            or scheduler_claim["pr_number"] != pr
            or scheduler_claim["issue_number"] != issue
            or scheduler_claim["repository"] != worker_request.repository
            or scheduler_claim["head_sha"] != head
            or type(output) is not dict
            or output.get("coding_worker_request_id") != worker_request.request_id
            or output.get("coding_worker_result_id") != worker_result.result_id
            or output.get("external_write_authorized") is not False
            or output.get("parent_acceptance_verified") is not False
            or worker_result.request_id != worker_request.request_id
            or worker_result.task_id != worker_request.task_id
            or worker_result.repository != worker_request.repository
            or worker_result.base_sha != worker_request.base_sha
            or worker_result.status is not CodingWorkerStatus.COMPLETED):
        raise PublicationBlocked("ckr6-publish-claim-not-settled")
    if verified_worker_readback(worker_request, worker_result) is not True:
        raise PublicationBlocked("ckr6-publish-worker-unverified")
    paths = tuple(sorted(worker_result.files_changed))
    if (branch in {"main", "master"}
            or (atomic_request is not None and (
                atomic_request.repository != worker_request.repository
                or atomic_request.expected_head_sha != head
                or atomic_request.invocation_id != worker_request.request_id
                or atomic_request.allowed_paths != paths))
            or not paths
            or any(not any(
                path == root or path.startswith(root + "/")
                for root in worker_request.allowed_paths
            ) or any(
                path == forbidden or path.startswith(forbidden + "/")
                or forbidden.startswith(path + "/")
                for forbidden in worker_request.forbidden_paths
            ) for path in worker_result.files_changed)):
        raise PublicationBlocked("ckr6-publish-scope-mismatch")

    # Independently read the actual bytes and modes from a protected,
    # immutable workspace snapshot. Calculate Git object SHA-1 in this
    # trusted process; never accept the worker/caller's claimed blob IDs.
    try:
        verified_files = read_verified_file_bytes(worker_request, worker_result)
    except Exception:
        raise PublicationBlocked("ckr6-publish-blob-evidence-unavailable") from None
    if (type(verified_files) is not dict
            or set(verified_files) != set(paths)
            or len(verified_files) > 64):
        raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
    independently_verified_entries = []
    total_size = 0
    for path in paths:
        item = verified_files[path]
        if type(item) is not tuple or len(item) != 2:
            raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
        mode, data = item
        if (mode not in ("100644", "100755") or type(data) is not bytes
                or len(data) > 4 * 1024 * 1024):
            raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
        total_size += len(data)
        if total_size > 16 * 1024 * 1024:
            raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
        git_data = b"blob " + str(len(data)).encode("ascii") + bytes((0,)) + data
        independently_verified_entries.append(
            GitTreeEntry(path, mode, "blob", hashlib.sha1(git_data).hexdigest())
        )
    entries = tuple(independently_verified_entries)
    upload = atomic_request is None
    if upload:
        atomic_request = AtomicCommitRequest(
            repository=worker_request.repository, branch=branch, expected_head_sha=head,
            allowed_paths=paths, entries=entries, invocation_id=worker_request.request_id,
            message=f"Publish verified coding result for issue {issue} ({worker_result.result_id})")
    elif entries != atomic_request.entries:
        raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")

    authorization_branch = (
        "agent-os/ckr6-grants/"
        + hashlib.sha256(worker_request.request_id.encode("utf-8")).hexdigest()
    )
    authorization_ref = "refs/heads/" + authorization_branch
    initial_authorization_oid: str | None = None

    def fresh() -> None:
        nonlocal initial_authorization_oid
        admission()
        grant = current_publish_grant()
        grant_oid = grant.get("authorization_oid") if type(grant) is dict else None
        if (type(grant_oid) is not str
                or re.fullmatch(r"[0-9a-f]{40}", grant_oid) is None):
            raise PublicationBlocked("ckr6-publish-owner-grant-missing")
        expected = {
            "authorized": True,
            "authorization_ref": authorization_ref,
            "authorization_oid": grant_oid,
            "workflow_id": task.workflow_id,
            "task_id": task.id,
            "request_id": worker_request.request_id,
            "worker_result_id": worker_result.result_id,
            **admission_identity,
            "branch": atomic_request.branch,
            "expected_head_sha": head,
            "allowed_paths": tuple(atomic_request.allowed_paths),
        }
        if type(grant) is not dict or grant != expected or grant["authorized"] is not True:
            raise PublicationBlocked("ckr6-publish-owner-grant-missing")
        if initial_authorization_oid is None:
            initial_authorization_oid = grant_oid
        elif grant_oid != initial_authorization_oid:
            raise PublicationBlocked("ckr6-publish-authorization-ref-changed")

    # A Git writer can perform multiple requests after planning. Require
    # admission AND an independent publish grant immediately before EACH
    # mutating Git API call, including the final ref update. This narrows the
    # revocation window; it does not magically create a cross-service atomic
    # transaction with GitHub's ref API.
    class GuardedGitTransport:
        def __init__(self, upstream: Any):
            self._upstream = upstream

        def get_ref(self, *args: Any, **kwargs: Any) -> Any:
            return self._upstream.get_ref(*args, **kwargs)

        def get_commit(self, *args: Any, **kwargs: Any) -> Any:
            return self._upstream.get_commit(*args, **kwargs)

        def get_tree(self, *args: Any, **kwargs: Any) -> Any:
            return self._upstream.get_tree(*args, **kwargs)

        def get_blob(self, *args: Any, **kwargs: Any) -> Any:
            return self._upstream.get_blob(*args, **kwargs)

        def compare(self, *args: Any, **kwargs: Any) -> Any:
            return self._upstream.compare(*args, **kwargs)

        def create_tree(self, *args: Any, **kwargs: Any) -> Any:
            fresh()
            return self._upstream.create_tree(*args, **kwargs)

        def create_commit(self, *args: Any, **kwargs: Any) -> Any:
            fresh()
            return self._upstream.create_commit(*args, **kwargs)

        def update_ref(self, repository_name: str, *, branch: str,
                       commit_sha: str, force: bool = False) -> Any:
            fresh()
            # REST force=false only checks fast-forward, not exact old SHA.
            # Protected publication requires a host transport implementing
            # GitHub GraphQL updateRefs(beforeOid=expected_head_sha) or an
            # equivalent exact-compare-and-swap. Never silently downgrade
            # to the ordinary REST update_ref method.
            if (repository_name != atomic_request.repository
                    or branch != atomic_request.branch or force is not False):
                raise PublicationBlocked("ckr6-publish-ref-scope-mismatch")
            cas = getattr(self._upstream, "update_ref_cas", None)
            if not callable(cas):
                raise PublicationBlocked("ckr6-publish-atomic-ref-update-unavailable")
            return cas(
                repository_name, branch=branch, commit_sha=commit_sha,
                expected_old_sha=atomic_request.expected_head_sha,
                guard_branch=authorization_branch,
                expected_guard_sha=initial_authorization_oid,
                force=False,
            )

    guarded_transport = GuardedGitTransport(git_transport)
    fresh()
    if upload:
        for entry in entries:
            fresh()
            if git_transport.create_blob(
                    atomic_request.repository, verified_files[entry.path][1]) != entry.sha:
                raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
    plan, initial = prepare_atomic_commit_from_blobs(atomic_request, guarded_transport)
    if plan is None:
        return initial
    if upload:
        # The grant already names this exact request, result, head and path set;
        # the confirmation binds the writer to the plan derived from them.
        confirmation = AtomicCommitConfirmation(
            invocation_id=atomic_request.invocation_id,
            operation_fingerprint=plan.operation_fingerprint,
            repository=atomic_request.repository, branch=atomic_request.branch,
            expected_head_sha=atomic_request.expected_head_sha, confirmed=True)
    fresh()
    return execute_atomic_commit_from_blobs(plan, confirmation, guarded_transport)
