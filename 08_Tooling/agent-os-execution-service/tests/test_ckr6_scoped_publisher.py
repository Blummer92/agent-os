"""Publisher isolation: denied grants/revoked CKR6 cannot reach Git writes.

The qualified host must supply an independent live grant source and a
separate Git transport. A fake publisher here is a composition test only.
"""
import hashlib
import os
from unittest.mock import Mock
import pytest

from agent_os_execution_service import (
    ckr6_scheduler_dispatch as dispatch,
    ckr6_scoped_publisher as publisher,
)
from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
from scripts.agent_os_github_git_objects.models import (
    AtomicCommitConfirmation, AtomicCommitRequest, GitTreeEntry,
)
from _scheduler_coding_worker_fixtures import verified_result
from test_ckr6_scheduler_dispatch import setup, run
from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt


_VERIFIED_BYTES = b"independently verified coding-worker content\\n"


def _verified_git_blob_sha(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + bytes((0,)) + data).hexdigest()


def prepared(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "prewrite_decision",
                        lambda *_a, **_k: admitting_receipt())
    # Coding-stage mechanics under a ``not-needed`` result; material guidance delivery has its own suite.
    monkeypatch.setattr(dispatch, "_authenticated_result", lambda *_a, **_k: {
        "status": "not-needed", "selected_lessons": [], "selected_lesson_ids": []})
    repo, worker_request, claim = setup(tmp_path)
    assert run(repo, worker_request, claim, []).status == "pass"
    # Publish uses the prewrite projection, not the dispatch-only assignment binding.
    claim = {key: value for key, value in claim.items() if key != "assignment_id"}
    result = verified_result(worker_request)
    path = result.files_changed[0]
    atomic = AtomicCommitRequest(
        repository=worker_request.repository,
        branch="agent/2425-test",
        expected_head_sha=worker_request.base_sha,
        allowed_paths=(path,),
        entries=(GitTreeEntry(path, "100644", "blob", _verified_git_blob_sha(_VERIFIED_BYTES)),),
        message="test publication",
        invocation_id=worker_request.request_id,
    )
    confirm = AtomicCommitConfirmation(
        invocation_id=worker_request.request_id,
        operation_fingerprint="c" * 64,
        repository=worker_request.repository,
        branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha,
        confirmed=True,
    )
    return repo, worker_request, claim, result, atomic, confirm


def grant(claim, result, atomic):
    return {
        "authorized": True,
        "authorization_ref": (
            "refs/heads/agent-os/ckr6-grants/"
            + hashlib.sha256(claim["request_id"].encode("utf-8")).hexdigest()
        ),
        "authorization_oid": "e" * 40,
        "workflow_id": claim["workflow_id"],
        "task_id": claim["task_id"],
        "request_id": claim["request_id"],
        "worker_result_id": result.result_id,
        "selector_comment_id": 701,
        "branch": atomic.branch,
        "expected_head_sha": atomic.expected_head_sha,
        "allowed_paths": tuple(atomic.allowed_paths),
    }


def do_publish(repo, request, claim, result, atomic, confirm,
               *, current_grant, github_transport=None):
    reader = type("Reader", (), {"read_pull": lambda *_: {"untested": True}})()
    return publisher.publish_scoped_result(
        admitting_receipt(), event(),
        scheduler_claim=claim, worker_request=request, worker_result=result,
        repository=repo, github_reader=reader, ckr6_reader=object(),
        verified_worker_readback=lambda *_: True,
        read_verified_file_bytes=lambda *_: {e.path: (e.mode, _VERIFIED_BYTES) for e in atomic.entries},
        current_publish_grant=current_grant,
        atomic_request=atomic, confirmation=confirm,
        git_transport=github_transport or Mock(),
    )


def test_missing_publisher_grant_cannot_touch_git_objects(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: {"authorized": True}, github_transport=git)
        git.assert_not_called()
        assert git.mock_calls == []
    finally:
        repo.close()


def test_revoked_ckr6_prevents_git_transport_access(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision",
                        lambda *_a, **_k: {"admitted": False})
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        with pytest.raises(publisher.PublicationBlocked, match="admission-revoked"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: grant(claim, result, atomic),
                       github_transport=git)
        assert git.mock_calls == []
    finally:
        repo.close()


def test_publisher_grant_rechecked_after_readonly_planning(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    grants = iter([grant(claim, result, atomic), {"authorized": False}])
    calls = []
    def planner(*_args):
        calls.append("plan")
        return object(), object()
    monkeypatch.setattr(publisher, "prepare_atomic_commit_from_blobs", planner, raising=False)
    # The publisher uses canonical functions imported inside the call; replace
    # only this test's upstream module, never the repository implementation.
    import scripts.agent_os_github_git_objects.atomic_commit as commit
    monkeypatch.setattr(commit, "prepare_atomic_commit_from_blobs", planner)
    monkeypatch.setattr(commit, "execute_atomic_commit_from_blobs",
                        lambda *_: calls.append("publish"))
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: next(grants))
        assert calls == ["plan"]
    finally:
        repo.close()


def test_worker_scope_mismatch_prevents_git_writes(tmp_path, monkeypatch):
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    try:
        wrong = AtomicCommitRequest(
            repository=atomic.repository, branch=atomic.branch,
            expected_head_sha=atomic.expected_head_sha,
            allowed_paths=("README.md",),
            entries=(GitTreeEntry("README.md", "100644", "blob", "b" * 40),),
            message=atomic.message, invocation_id=atomic.invocation_id,
        )
        with pytest.raises(publisher.PublicationBlocked, match="scope-mismatch"):
            do_publish(repo, req, claim, result, wrong, confirm,
                       current_grant=lambda: grant(claim, result, wrong),
                       github_transport=git)
        assert git.mock_calls == []
    finally:
        repo.close()


def test_different_blob_same_path_is_refused(tmp_path, monkeypatch):
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, atomic.branch))
    forged = AtomicCommitRequest(
        repository=atomic.repository, branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha,
        allowed_paths=atomic.allowed_paths,
        entries=(GitTreeEntry(atomic.entries[0].path, "100644", "blob", "f" * 40),),
        message=atomic.message, invocation_id=atomic.invocation_id,
    )
    trusted_entries = atomic.entries
    try:
        with pytest.raises(publisher.PublicationBlocked, match="blob-identity-mismatch"):
            publisher.publish_scoped_result(
                admitting_receipt(), event(),
                scheduler_claim=claim, worker_request=req, worker_result=result,
                repository=repo,
                github_reader=type("Reader", (), {"read_pull": lambda *_: {}})(),
                ckr6_reader=object(),
                verified_worker_readback=lambda *_: True,
                read_verified_file_bytes=lambda *_: {e.path: (e.mode, _VERIFIED_BYTES) for e in trusted_entries},
                current_publish_grant=lambda: grant(claim, result, forged),
                atomic_request=forged, confirmation=confirm,
                git_transport=git,
            )
        assert git.mock_calls == []
    finally:
        repo.close()


def test_changed_mode_same_blob_is_refused(tmp_path, monkeypatch):
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    mode_swapped = AtomicCommitRequest(
        repository=atomic.repository, branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha,
        allowed_paths=atomic.allowed_paths,
        entries=(GitTreeEntry(atomic.entries[0].path, "100755", "blob", atomic.entries[0].sha),),
        message=atomic.message, invocation_id=atomic.invocation_id,
    )
    try:
        with pytest.raises(publisher.PublicationBlocked, match="blob-identity-mismatch"):
            publisher.publish_scoped_result(
                admitting_receipt(), event(),
                scheduler_claim=claim, worker_request=req, worker_result=result,
                repository=repo,
                github_reader=type("Reader", (), {"read_pull": lambda *_: {}})(),
                ckr6_reader=object(), verified_worker_readback=lambda *_: True,
                read_verified_file_bytes=lambda *_: {e.path: (e.mode, _VERIFIED_BYTES) for e in atomic.entries},
                current_publish_grant=lambda: grant(claim, result, mode_swapped),
                atomic_request=mode_swapped, confirmation=confirm,
                git_transport=git,
            )
        assert git.mock_calls == []
    finally:
        repo.close()


def test_revocation_during_git_object_write_does_not_update_ref(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = Mock()
    calls = []
    plan = object()
    from scripts.agent_os_github_git_objects import atomic_commit as commit
    def mock_planner(request, transport):
        calls.append("plan")
        return plan, object()
    def mock_executor(plan_arg, confirmation_arg, transport):
        transport.create_tree(req.repository, base_tree_sha="a" * 40, entries=atomic.entries)
        transport.create_commit(req.repository, tree_sha="b" * 40, parent_sha=req.base_sha, message="test")
        transport.update_ref(req.repository, branch=atomic.branch, commit_sha="c" * 40, force=False)
        return object()
    monkeypatch.setattr(commit, "prepare_atomic_commit_from_blobs", mock_planner)
    monkeypatch.setattr(commit, "execute_atomic_commit_from_blobs", mock_executor)
    # Initial read, post-plan read, pre-tree read, pre-commit read, then
    # revocation before the final ref update.
    checks = iter([True, True, True, True, False])
    def next_grant():
        if next(checks):
            return grant(claim, result, atomic)
        return {"authorized": False}
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=next_grant, github_transport=git)
        assert git.create_tree.call_count == 1
        assert git.create_commit.call_count == 1
        assert git.update_ref.call_count == 0
    finally:
        repo.close()


class InMemoryGitWriter:
    """Exercise the real two-phase atomic writer against a finite Git model."""

    def __init__(self, request):
        self.head = request.expected_head_sha
        self.authorization_oid = "e" * 40
        self.branch = request.branch
        self.parent_tree = "1" * 40
        self.tree_sha = "2" * 40
        self.commit_sha = "3" * 40
        self.entries = request.entries
        self.mutations = []

    def get_ref(self, repo, branch):
        from scripts.agent_os_github_git_objects.models import GitRefSnapshot
        assert branch == self.branch
        return GitRefSnapshot(repo, branch, self.head)

    def get_commit(self, repo, sha):
        from scripts.agent_os_github_git_objects.models import GitCommitSnapshot
        return GitCommitSnapshot(sha, self.parent_tree, ("4" * 40,))

    def get_blob(self, repo, sha):
        from scripts.agent_os_github_git_objects.models import GitBlobSnapshot
        assert sha in {e.sha for e in self.entries}
        return GitBlobSnapshot(sha, 17, "none")

    def get_tree(self, repo, sha, *, recursive=False):
        from scripts.agent_os_github_git_objects.models import GitTreeSnapshot
        assert sha == self.tree_sha
        return GitTreeSnapshot(sha, self.entries, False)

    def create_tree(self, repo, *, base_tree_sha, entries):
        assert base_tree_sha == self.parent_tree
        assert tuple(entries) == self.entries
        self.mutations.append("create_tree")
        return self.tree_sha

    def create_commit(self, repo, *, tree_sha, parent_sha, message):
        assert tree_sha == self.tree_sha
        assert parent_sha != self.commit_sha
        self.mutations.append("create_commit")
        return self.commit_sha

    def compare(self, repo, *, base_sha, head_sha):
        from scripts.agent_os_github_git_objects.models import (
            GitCompareSnapshot, GitChangedFile,
        )
        assert head_sha == self.commit_sha
        return GitCompareSnapshot(
            status="ahead", ahead_by=1, behind_by=0, total_commits=1,
            changed_files=tuple(
                GitChangedFile(e.path, "modified", e.sha) for e in self.entries
            ),
            additions=1, deletions=0,
        )

    def update_ref(self, repo, *, branch, commit_sha, force=False):
        raise AssertionError("protected publisher must not fall back to REST update_ref")

    def update_ref_cas(self, repo, *, branch, commit_sha,
                       expected_old_sha, guard_branch, expected_guard_sha,
                       force=False):
        from scripts.agent_os_github_git_objects.models import (
            GitRefSnapshot, MutationState,
        )
        from scripts.agent_os_github_git_objects.transport import GitObjectTransportError
        assert branch == self.branch and force is False
        assert commit_sha == self.commit_sha
        assert guard_branch.startswith("agent-os/ckr6-grants/")
        if (expected_old_sha != self.head
                or expected_guard_sha != self.authorization_oid):
            raise GitObjectTransportError(
                "update-ref-cas", "authorization-ref-changed",
                mutation_state=MutationState.FAILED_BEFORE_SIDE_EFFECT,
            )
        self.mutations.append("update_ref")
        self.head = commit_sha
        return GitRefSnapshot(repo, branch, self.head)


def test_exact_blob_successfully_publishes_one_scoped_commit(tmp_path, monkeypatch):
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs,
    )
    from scripts.agent_os_github_git_objects.models import AtomicCommitStatus
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, _ = prepared(tmp_path, monkeypatch)
    git = InMemoryGitWriter(atomic)
    plan, _ = prepare_atomic_commit_from_blobs(atomic, git)
    assert plan is not None
    confirm = AtomicCommitConfirmation(
        invocation_id=atomic.invocation_id, operation_fingerprint=plan.operation_fingerprint,
        repository=atomic.repository, branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha, confirmed=True,
    )
    try:
        output = do_publish(
            repo, req, claim, result, atomic, confirm,
            current_grant=lambda: grant(claim, result, atomic),
            github_transport=git,
        )
        assert output.status is AtomicCommitStatus.REF_UPDATED
        assert git.mutations == ["create_tree", "create_commit", "update_ref"]
        assert git.head == git.commit_sha
    finally:
        repo.close()


def test_revocation_during_real_atomic_writer_before_ref_update(tmp_path, monkeypatch):
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs,
    )
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, _ = prepared(tmp_path, monkeypatch)
    git = InMemoryGitWriter(atomic)
    original_head = git.head
    plan, _ = prepare_atomic_commit_from_blobs(atomic, git)
    confirm = AtomicCommitConfirmation(
        invocation_id=atomic.invocation_id, operation_fingerprint=plan.operation_fingerprint,
        repository=atomic.repository, branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha, confirmed=True,
    )
    def current_grant():
        return {"authorized": False} if "create_commit" in git.mutations else grant(claim, result, atomic)
    try:
        with pytest.raises(publisher.PublicationBlocked, match="grant-missing"):
            do_publish(
                repo, req, claim, result, atomic, confirm,
                current_grant=current_grant, github_transport=git,
            )
        assert git.mutations == ["create_tree", "create_commit"]
        assert git.head == original_head
    finally:
        repo.close()


def test_protected_publisher_refuses_transport_without_exact_cas(tmp_path, monkeypatch):
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs,
    )
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, _ = prepared(tmp_path, monkeypatch)
    git = InMemoryGitWriter(atomic)
    original = git.head
    plan, _ = prepare_atomic_commit_from_blobs(atomic, git)
    assert plan is not None
    confirm = AtomicCommitConfirmation(
        invocation_id=atomic.invocation_id,
        operation_fingerprint=plan.operation_fingerprint,
        repository=atomic.repository, branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha, confirmed=True,
    )
    git.update_ref_cas = None
    try:
        with pytest.raises(publisher.PublicationBlocked,
                           match="atomic-ref-update-unavailable"):
            do_publish(repo, req, claim, result, atomic, confirm,
                       current_grant=lambda: grant(claim, result, atomic),
                       github_transport=git)
        assert git.head == original
        assert git.mutations == ["create_tree", "create_commit"]
    finally:
        repo.close()


def test_atomic_revocation_ref_update_blocks_unchanged_cached_grant(
    tmp_path, monkeypatch,
):
    from scripts.agent_os_github_git_objects.atomic_commit import (
        prepare_atomic_commit_from_blobs,
    )
    from scripts.agent_os_github_git_objects.models import AtomicCommitStatus
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, _ = prepared(tmp_path, monkeypatch)
    git = InMemoryGitWriter(atomic)
    original_head = git.head
    plan, _ = prepare_atomic_commit_from_blobs(atomic, git)
    assert plan is not None
    confirm = AtomicCommitConfirmation(
        invocation_id=atomic.invocation_id,
        operation_fingerprint=plan.operation_fingerprint,
        repository=atomic.repository,
        branch=atomic.branch,
        expected_head_sha=atomic.expected_head_sha,
        confirmed=True,
    )
    # Protected owner revocation advanced the authorization ref between
    # grant lookup and server CAS. A stale-but-still-authorized cached
    # grant must NOT let a previously admitted writer update the branch.
    git.authorization_oid = "f" * 40
    try:
        outcome = do_publish(
            repo, req, claim, result, atomic, confirm,
            current_grant=lambda: grant(claim, result, atomic),
            github_transport=git,
        )
        assert outcome.status is not AtomicCommitStatus.REF_UPDATED
        assert git.head == original_head
        assert git.mutations == ["create_tree", "create_commit"]
    finally:
        repo.close()


def test_owner_revocation_ref_oid_drift_is_refused_before_tree_creation(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(publisher, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    monkeypatch.setattr(publisher, "_pr_binding", lambda *_a: (2425, "agent/2425-test"))
    repo, req, claim, result, atomic, confirm = prepared(tmp_path, monkeypatch)
    git = InMemoryGitWriter(atomic)
    first = grant(claim, result, atomic)
    second = {**first, "authorization_oid": "f" * 40}
    grants = iter([first, second])
    try:
        with pytest.raises(publisher.PublicationBlocked, match="authorization-ref-changed"):
            do_publish(
                repo, req, claim, result, atomic, confirm,
                current_grant=lambda: next(grants), github_transport=git,
            )
        assert git.mutations == []
        assert git.head == atomic.expected_head_sha
    finally:
        repo.close()
