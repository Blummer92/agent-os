"""Host-side observation of a coding worker's checkout and a durable record of it.

``ProtectedClaudeCodingWorkerHost`` needs a workspace reader and separate receipt
ports that do not come from the worker. These are those ports.

The worker can write anywhere in its work tree, including a ``.git`` entry. Git
runs commands named in repository configuration, so the host keeps the real Git
directory outside the work tree and never reads configuration from inside it.
"""
from __future__ import annotations

from collections.abc import Mapping
import os
import re
import stat
import subprocess

from .ckr6_production.journal import FileTaskRequestJournal
from .coding_worker_claude_scheduler_host import CodingWorkerWorkspaceReadback
from .coding_worker_contract import CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus

_SHA = re.compile(r"[0-9a-f]{40}")
_MAX_FILE_BYTES = 4 * 1024 * 1024
_GIT_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/nonexistent",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


class WorkspaceUnverified(ValueError):
    """The checkout could not be observed as the exact approved starting point."""


class GitWorkspace:
    """One isolated work tree checked out at the claim head, with a host-owned Git directory."""

    def __init__(self, *, work_tree: str, git_dir: str, repository: str,
                 workspace_identity: str, base_sha: str, head_sha: str) -> None:
        tree, gitdir = os.path.realpath(work_tree), os.path.realpath(git_dir)
        if (tree != work_tree or gitdir != git_dir or not os.path.isdir(tree)
                or not os.path.isdir(gitdir)
                or os.path.commonpath((tree, gitdir)) in (tree, gitdir)
                or any(_SHA.fullmatch(sha) is None for sha in (base_sha, head_sha))):
            raise WorkspaceUnverified("coding-workspace-layout-invalid")
        self.work_tree = tree
        self._git_dir = gitdir
        self._repository = repository
        self._identity = workspace_identity
        self._base, self._head = base_sha, head_sha

    def _git(self, *args: str) -> bytes:
        done = subprocess.run(
            ["git", "--git-dir", self._git_dir, "--work-tree", self.work_tree,
             "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.work_tree, env=_GIT_ENV, capture_output=True, timeout=60, check=False)
        if done.returncode != 0:
            raise WorkspaceUnverified("coding-workspace-git-unavailable")
        return done.stdout

    def __call__(self, request: CodingWorkerRequest) -> CodingWorkerWorkspaceReadback:
        """Every path that differs from the claim head, including ignored files."""
        if self._git("rev-parse", "--verify", "HEAD").decode().strip() != self._head:
            raise WorkspaceUnverified("coding-workspace-head-mismatch")
        self._git("merge-base", "--is-ancestor", self._base, self._head)
        rows = self._git("status", "--porcelain=v1", "-z", "--no-renames",
                         "--untracked-files=all", "--ignored=matching").split(b"\0")
        return CodingWorkerWorkspaceReadback(
            repository=self._repository, base_sha=self._base,
            workspace_identity=self._identity,
            changed_paths=tuple(sorted(os.fsdecode(row[3:]) for row in rows if row)))

    def read(self, path: str) -> tuple[str, bytes]:
        """(Git mode, bytes) of one regular file, never through a symbolic link."""
        parts = path.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise WorkspaceUnverified("coding-workspace-path-invalid")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open(self.work_tree, flags | os.O_DIRECTORY)
        try:
            for index, part in enumerate(parts):
                last = index == len(parts) - 1
                child = os.open(part, flags | (os.O_NONBLOCK if last else os.O_DIRECTORY), dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE_BYTES:
                raise WorkspaceUnverified("coding-workspace-file-unsupported")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                data = stream.read(_MAX_FILE_BYTES + 1)
            if len(data) > _MAX_FILE_BYTES:
                raise WorkspaceUnverified("coding-workspace-file-unsupported")
            return ("100755" if info.st_mode & stat.S_IXUSR else "100644"), data
        except OSError:
            raise WorkspaceUnverified("coding-workspace-file-unavailable") from None
        finally:
            if fd >= 0:
                os.close(fd)


_DIGEST = re.compile(r"[0-9a-f]{64}")
_LESSON_ID = re.compile(r"LL-[0-9]+")


def _lesson_evidence_settles(evidence: object) -> bool:
    """Persisted lesson evidence must re-prove the lock held (F-01).

    Absent evidence is the legacy / signed not-needed path and settles as
    before; present evidence that is refused, malformed, or incomplete
    never settles a completed result on recovery replay.
    """
    if evidence is None:
        return True
    if type(evidence) is not dict or evidence.get("schema") != "agent-os/lesson-session/v1":
        return False
    if evidence.get("outcome") != "sufficient":
        return False
    selected = evidence.get("selected_lesson_ids")
    return (
        type(evidence.get("session_id")) is str and bool(evidence["session_id"])
        and type(evidence.get("model")) is str and bool(evidence["model"])
        and type(evidence.get("packet_id")) is str and bool(evidence["packet_id"])
        and type(selected) is list and bool(selected)
        and all(type(item) is str and _LESSON_ID.fullmatch(item) for item in selected)
        and len(set(selected)) == len(selected)
        and type(evidence.get("guidance_identity_sha256")) is str
        and bool(_DIGEST.fullmatch(evidence["guidance_identity_sha256"]))
        and type(evidence.get("context_sha256")) is str
        and bool(_DIGEST.fullmatch(evidence["context_sha256"]))
        and type(evidence.get("assessment_request_id")) is str
        and bool(evidence["assessment_request_id"])
        and type(evidence.get("receiving_request_id")) is str
        and bool(evidence["receiving_request_id"])
        and evidence["assessment_request_id"] != evidence["receiving_request_id"]
    )


class WorkerOutputReceipts:
    """What the host observed right after the worker exited: its result and each file's identity.

    The same record answers three later questions without asking the worker
    again: recovery after a restart, publication of exactly these bytes, and
    whether a published commit is this output.
    """

    def __init__(self, journal: FileTaskRequestJournal, workspace: GitWorkspace) -> None:
        if type(journal) is not FileTaskRequestJournal or type(workspace) is not GitWorkspace:
            raise TypeError("host-owned journal and workspace are required")
        self._journal = journal
        self._workspace = workspace

    def write(self, request: CodingWorkerRequest, result: CodingWorkerResult,
              lesson_session: Mapping[str, object] | None = None) -> None:
        files: dict[str, list[str]] | None = None
        if result.status is CodingWorkerStatus.COMPLETED:
            from scripts.agent_os_github_git_objects.transport import git_blob_sha

            files = {}
            for path in result.files_changed:
                try:
                    mode, data = self._workspace.read(path)
                except WorkspaceUnverified:
                    # A deletion or an unsupported file settles like any other
                    # result, but leaves nothing that could be published.
                    files = None
                    break
                files[path] = [mode, git_blob_sha(data)]
        self._journal.record_worker_output_once(
            request.request_id, {"result": result.to_dict(), "files": files,
                                 **({} if lesson_session is None else {"lesson_session": dict(lesson_session)})})

    def read(self, request: CodingWorkerRequest) -> CodingWorkerResult | None:
        saved = self._journal.read_worker_output(request.request_id)
        if saved is None:
            return None
        result = CodingWorkerResult.from_dict(saved["result"])
        if (result.status is CodingWorkerStatus.COMPLETED
                and not _lesson_evidence_settles(saved.get("lesson_session"))):
            return None
        return result

    def files(self, request: CodingWorkerRequest) -> Mapping[str, tuple[str, str]]:
        """Recorded (mode, blob SHA) per path; empty when nothing is publishable."""
        saved = self._journal.read_worker_output(request.request_id)
        recorded = None if saved is None else saved["files"]
        return {} if not recorded else {path: (mode, sha) for path, (mode, sha) in recorded.items()}

    def record_published(self, request: CodingWorkerRequest) -> None:
        self._journal.record_worker_publication_once(request.request_id)

    def was_published(self, request: CodingWorkerRequest) -> bool:
        return self._journal.worker_output_was_published(request.request_id)

    def read_recorded_bytes(self, request: CodingWorkerRequest,
                            result: CodingWorkerResult) -> dict[str, tuple[str, bytes]]:
        """Current bytes, only while they are still exactly what was recorded."""
        from scripts.agent_os_github_git_objects.transport import git_blob_sha

        recorded = self.files(request)
        if self.read(request) != result or set(recorded) != set(result.files_changed):
            raise WorkspaceUnverified("coding-output-not-recorded")
        output = {}
        for path, identity in recorded.items():
            mode, data = self._workspace.read(path)
            if (mode, git_blob_sha(data)) != identity:
                raise WorkspaceUnverified("coding-output-changed-after-receipt")
            output[path] = (mode, data)
        return output


__all__ = ["GitWorkspace", "WorkerOutputReceipts", "WorkspaceUnverified"]
