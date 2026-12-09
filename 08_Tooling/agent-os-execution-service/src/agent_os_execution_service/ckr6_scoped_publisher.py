"""CKR6-bound protected Git publication, separate from coding-worker execution.

Only a trusted publisher with its own credentialed Git-object transport may
call this function. It never grants a write from a CKR6 or worker receipt.
It reuses the existing two-phase, exact-path, non-force Git object writer.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import re
from typing import Any

from .ckr6_actions_prewrite import _pr_binding, prewrite_decision
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .ckr6_scheduler_dispatch import require_protected_scheduler_store
from .coding_worker_contract import (
    CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus,
)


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
    from workflow_scheduler.models import TaskMode, TaskStatus
    from scripts.agent_os_github_git_objects.models import (
        AtomicCommitConfirmation, AtomicCommitRequest, GitTreeEntry,
    )
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs, execute_atomic_commit_from_blobs,
    )

    if not receipt_is_admitted(receipt, event):
        raise PublicationBlocked("ckr6-publish-admission-refused")
    require_protected_scheduler_store(repository)
    if (type(scheduler_claim) is not dict
            or set(scheduler_claim) != {
                "workflow_id", "task_id", "owner", "request_id", "repository",
                "pr_number", "head_sha", "issue_number",
            }
            or type(worker_request) is not CodingWorkerRequest
            or type(worker_result) is not CodingWorkerResult
            or type(atomic_request) is not AtomicCommitRequest
            or type(confirmation) is not AtomicCommitConfirmation
            or not callable(verified_worker_readback)
            or not callable(read_verified_file_bytes)
            or not callable(current_publish_grant)):
        raise PublicationBlocked("ckr6-publish-inputs-untrusted")
    task = repository.get_task(worker_request.task_id)
    output = task.payload.get("result") if task is not None and type(task.payload) is dict else None
    if (task is None or task.status is not TaskStatus.COMPLETED
            or task.mode is not TaskMode.PRODUCTION
            or task.id != scheduler_claim["task_id"]
            or task.workflow_id != scheduler_claim["workflow_id"]
            or task.owner != scheduler_claim["owner"]
            or task.idempotency_key != worker_request.request_id
            or scheduler_claim["request_id"] != worker_request.request_id
            or scheduler_claim["pr_number"] != receipt["pr_number"]
            or scheduler_claim["issue_number"] != receipt["linked_issue_number"]
            or scheduler_claim["repository"] != worker_request.repository
            or scheduler_claim["head_sha"] != receipt["head_sha"]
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
    pr, head = receipt["pr_number"], receipt["head_sha"]
    if (atomic_request.repository != worker_request.repository
            or atomic_request.expected_head_sha != head
            or worker_request.base_sha != head
            or atomic_request.invocation_id != worker_request.request_id
            or atomic_request.branch in {"main", "master"}
            or set(atomic_request.allowed_paths) != set(worker_result.files_changed)
            or len(worker_result.files_changed) == 0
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
            or set(verified_files) != set(atomic_request.allowed_paths)
            or len(verified_files) > 64):
        raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")
    independently_verified_entries = []
    total_size = 0
    for path in atomic_request.allowed_paths:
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
    if tuple(independently_verified_entries) != atomic_request.entries:
        raise PublicationBlocked("ckr6-publish-blob-identity-mismatch")

    authorization_branch = (
        "agent-os/ckr6-grants/"
        + hashlib.sha256(worker_request.request_id.encode("utf-8")).hexdigest()
    )
    authorization_ref = "refs/heads/" + authorization_branch
    initial_authorization_oid: str | None = None

    def fresh() -> None:
        nonlocal initial_authorization_oid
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
        grant = current_publish_grant()
        grant_oid = grant.get("authorization_oid") if type(grant) is dict else None
        if (type(grant_oid) is not str
                or re.fullmatch(r"[0-9a-f]{40}", grant_oid) is None):
            raise PublicationBlocked("ckr6-publish-authorization-ref-unbound")
        expected = {
            "authorized": True,
            "authorization_ref": authorization_ref,
            "authorization_oid": grant_oid,
            "workflow_id": task.workflow_id,
            "task_id": task.id,
            "request_id": worker_request.request_id,
            "worker_result_id": worker_result.result_id,
            "selector_comment_id": receipt["selector_comment_id"],
            "branch": atomic_request.branch,
            "expected_head_sha": head,
            "allowed_paths": tuple(atomic_request.allowed_paths),
        }
        if type(grant) is not dict or grant != expected:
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
    plan, initial = prepare_atomic_commit_from_blobs(atomic_request, guarded_transport)
    if plan is None:
        return initial
    fresh()
    return execute_atomic_commit_from_blobs(plan, confirmation, guarded_transport)
