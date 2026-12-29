"""Bounded PyGithub transport for the Git database endpoints used by GHC1."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from typing import Any, Protocol
from urllib.parse import quote

from github import Github
from github.GithubException import GithubException
from scripts.agent_os_github_issue_provider.request import GitHubRequestError, request_json

from .models import (
    SUPPORTED_BLOB_MODES, GitBlobSnapshot, GitChangedFile, GitCommitSnapshot,
    GitCompareSnapshot, GitRefSnapshot, GitTreeEntry, GitTreeSnapshot,
    MutationState, require_branch, require_repository, require_sha40,
)


# Re-exported for existing callers that catch the provider exception through this
# module; the bounded request primitive now owns raising and classifying it.
__all__ = [
    "GitHubGitObjectTransport",
    "GitObjectTransportError",
    "GithubException",
    "PyGithubGitObjectTransport",
    "git_blob_sha",
]


def git_blob_sha(data: bytes) -> str:
    """The Git object identity of a file's exact bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class GitObjectTransportError(RuntimeError):
    def __init__(self, operation: str, kind: str, *, mutation_state: MutationState = MutationState.NOT_ATTEMPTED) -> None:
        super().__init__(f"{operation}:{kind}")
        self.operation = operation
        self.kind = kind
        self.mutation_state = mutation_state


class GitHubGitObjectTransport(Protocol):
    def get_ref(self, repository: str, branch: str) -> GitRefSnapshot: ...
    def get_commit(self, repository: str, commit_sha: str) -> GitCommitSnapshot: ...
    def get_tree(self, repository: str, tree_sha: str, *, recursive: bool = False) -> GitTreeSnapshot: ...
    def get_blob(self, repository: str, blob_sha: str) -> GitBlobSnapshot: ...
    def create_tree(self, repository: str, *, base_tree_sha: str, entries: tuple[GitTreeEntry, ...]) -> str: ...
    def create_commit(self, repository: str, *, tree_sha: str, parent_sha: str, message: str) -> str: ...
    def compare(self, repository: str, *, base_sha: str, head_sha: str) -> GitCompareSnapshot: ...
    def update_ref(self, repository: str, *, branch: str, commit_sha: str, force: bool = False) -> GitRefSnapshot: ...


@dataclass(slots=True)
class PyGithubGitObjectTransport:
    client: Github
    max_read_attempts: int = 3

    def __post_init__(self) -> None:
        if not 1 <= self.max_read_attempts <= 3:
            raise ValueError("max_read_attempts must be from 1 to 3")

    def get_ref(self, repository: str, branch: str) -> GitRefSnapshot:
        repository = require_repository(repository)
        branch = require_branch(branch, allow_protected=True)
        obj = _mapping(self._read("get-ref", f"/repos/{repository}/git/ref/heads/{quote(branch, safe='')}"), "ref response")
        _require_exact_ref(obj.get("ref"), branch, "get-ref")
        target = _mapping(obj.get("object"), "ref object")
        return GitRefSnapshot(repository, branch, _text(target.get("sha"), "ref sha"))

    def get_commit(self, repository: str, commit_sha: str) -> GitCommitSnapshot:
        repository = require_repository(repository)
        commit_sha = require_sha40(commit_sha, "commit_sha")
        obj = _mapping(self._read("get-commit", f"/repos/{repository}/git/commits/{commit_sha}"), "commit response")
        tree = _mapping(obj.get("tree"), "commit tree")
        parents = _list(obj.get("parents"), "commit parents")
        return GitCommitSnapshot(_text(obj.get("sha"), "commit sha"), _text(tree.get("sha"), "tree sha"), tuple(_text(_mapping(parent, "parent").get("sha"), "parent sha") for parent in parents))

    def get_tree(self, repository: str, tree_sha: str, *, recursive: bool = False) -> GitTreeSnapshot:
        repository = require_repository(repository)
        tree_sha = require_sha40(tree_sha, "tree_sha")
        obj = _mapping(self._read("get-tree", f"/repos/{repository}/git/trees/{tree_sha}", parameters={"recursive": "1"} if recursive else None), "tree response")
        entries: list[GitTreeEntry] = []
        for raw in _list(obj.get("tree"), "tree entries"):
            item = _mapping(raw, "tree entry")
            mode = item.get("mode")
            if item.get("type") != "blob" or mode not in SUPPORTED_BLOB_MODES:
                continue
            entries.append(GitTreeEntry(path=_text(item.get("path"), "entry path"), mode=_text(mode, "entry mode"), type="blob", sha=_text(item.get("sha"), "entry sha")))
        truncated = obj.get("truncated", False)
        if type(truncated) is not bool:
            raise GitObjectTransportError("get-tree", "malformed-response")
        returned_sha = _text(obj.get("sha"), "tree sha")
        if returned_sha != tree_sha:
            raise GitObjectTransportError("get-tree", "malformed-response")
        return GitTreeSnapshot(returned_sha, tuple(entries), truncated)

    def get_blob(self, repository: str, blob_sha: str) -> GitBlobSnapshot:
        repository = require_repository(repository)
        blob_sha = require_sha40(blob_sha, "blob_sha")
        obj = _mapping(self._read("get-blob", f"/repos/{repository}/git/blobs/{blob_sha}"), "blob response")
        size, encoding, content = obj.get("size"), obj.get("encoding", "none"), obj.get("content")
        if type(size) is not int or size < 0 or not isinstance(encoding, str) or (content is not None and not isinstance(content, str)):
            raise GitObjectTransportError("get-blob", "malformed-response")
        return GitBlobSnapshot(_text(obj.get("sha"), "blob sha"), size, encoding, content)

    def create_blob(self, repository: str, data: bytes) -> str:
        """Upload exact bytes. Blobs are content-addressed, so a repeat changes nothing."""
        repository = require_repository(repository)
        if type(data) is not bytes:
            raise TypeError("blob data must be bytes")
        expected = git_blob_sha(data)
        payload = self._write("create-blob", "POST", f"/repos/{repository}/git/blobs", {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})
        if not isinstance(payload, dict) or payload.get("sha") != expected:
            raise GitObjectTransportError("create-blob", "malformed-success-response", mutation_state=MutationState.UNCERTAIN)
        return expected

    def create_tree(self, repository: str, *, base_tree_sha: str, entries: tuple[GitTreeEntry, ...]) -> str:
        repository = require_repository(repository)
        base_tree_sha = require_sha40(base_tree_sha, "base_tree_sha")
        if not entries:
            raise ValueError("entries must not be empty")
        payload = self._write("create-tree", "POST", f"/repos/{repository}/git/trees", {"base_tree": base_tree_sha, "tree": [{"path": e.path, "mode": e.mode, "type": e.type, "sha": e.sha} for e in entries]})
        try:
            return require_sha40(_text(_mapping(payload, "tree response").get("sha"), "tree sha"), "tree_sha")
        except Exception as error:
            raise GitObjectTransportError("create-tree", "malformed-success-response", mutation_state=MutationState.UNCERTAIN) from error

    def create_commit(self, repository: str, *, tree_sha: str, parent_sha: str, message: str) -> str:
        repository = require_repository(repository)
        tree_sha, parent_sha = require_sha40(tree_sha, "tree_sha"), require_sha40(parent_sha, "parent_sha")
        payload = self._write("create-commit", "POST", f"/repos/{repository}/git/commits", {"message": message, "tree": tree_sha, "parents": [parent_sha]})
        try:
            return require_sha40(_text(_mapping(payload, "commit response").get("sha"), "commit sha"), "commit_sha")
        except Exception as error:
            raise GitObjectTransportError("create-commit", "malformed-success-response", mutation_state=MutationState.UNCERTAIN) from error

    def compare(self, repository: str, *, base_sha: str, head_sha: str) -> GitCompareSnapshot:
        repository = require_repository(repository)
        base_sha, head_sha = require_sha40(base_sha, "base_sha"), require_sha40(head_sha, "head_sha")
        obj = _mapping(self._read("compare", f"/repos/{repository}/compare/{base_sha}...{head_sha}"), "compare response")
        changed: list[GitChangedFile] = []
        additions = deletions = 0
        for raw in _list(obj.get("files"), "compare files"):
            item = _mapping(raw, "compare file")
            add, delete = item.get("additions"), item.get("deletions")
            if type(add) is not int or type(delete) is not int:
                raise GitObjectTransportError("compare", "malformed-response")
            additions += add; deletions += delete
            changed.append(GitChangedFile(path=_text(item.get("filename"), "filename"), status=_text(item.get("status"), "status"), blob_sha=_text(item.get("sha"), "file sha"), previous_path=item.get("previous_filename")))
        return GitCompareSnapshot(status=_text(obj.get("status"), "status"), ahead_by=_integer(obj.get("ahead_by"), "ahead_by"), behind_by=_integer(obj.get("behind_by"), "behind_by"), total_commits=_integer(obj.get("total_commits"), "total_commits"), changed_files=tuple(changed), additions=additions, deletions=deletions)

    def update_ref(self, repository: str, *, branch: str, commit_sha: str, force: bool = False) -> GitRefSnapshot:
        repository, branch = require_repository(repository), require_branch(branch)
        commit_sha = require_sha40(commit_sha, "commit_sha")
        if force is not False:
            raise ValueError("force ref updates are not supported")
        payload = self._write("update-ref", "PATCH", f"/repos/{repository}/git/refs/heads/{quote(branch, safe='')}", {"sha": commit_sha, "force": False})
        try:
            obj = _mapping(payload, "ref response"); _require_exact_ref(obj.get("ref"), branch, "update-ref")
            return GitRefSnapshot(repository, branch, _text(_mapping(obj.get("object"), "ref object").get("sha"), "ref sha"))
        except Exception as error:
            raise GitObjectTransportError("update-ref", "malformed-success-response", mutation_state=MutationState.UNCERTAIN) from error

    def update_ref_cas(self, repository: str, *, branch: str, commit_sha: str,
                       expected_old_sha: str, guard_branch: str,
                       expected_guard_sha: str, force: bool = False) -> GitRefSnapshot:
        """Atomic exact-old-SHA ref update using GraphQL updateRefs(beforeOid).

        REST update_ref(force=False) is fast-forward-only, not compare-and-swap.
        The authorization ref is also compared with its original OID in the
        SAME atomic mutation, as an unchanged no-op RefUpdate. Revocation must
        advance this ref; publishing with the old grant then fails at GitHub.
        A GraphQL response containing errors or an uncertain post-write read
        must never be treated as a successful or retryable publication.
        """
        repository, branch = require_repository(repository), require_branch(branch)
        commit_sha = require_sha40(commit_sha, "commit_sha")
        expected_old_sha = require_sha40(expected_old_sha, "expected_old_sha")
        guard_branch = require_branch(guard_branch)
        expected_guard_sha = require_sha40(expected_guard_sha, "expected_guard_sha")
        if guard_branch == branch:
            raise ValueError("authorization ref must be separate from publication ref")
        if force is not False:
            raise ValueError("force ref updates are not supported")
        info = self._read("read-repository-node", f"/repos/{repository}")
        repo_id = info.get("node_id") if isinstance(info, dict) else None
        if type(repo_id) is not str or not repo_id:
            raise GitObjectTransportError("read-repository-node", "malformed-response")
        query = (
            "mutation($input: UpdateRefsInput!) { "
            "updateRefs(input: $input) { clientMutationId } }"
        )
        request = {
            "query": query,
            "variables": {"input": {
                "repositoryId": repo_id,
                "refUpdates": [
                    {
                        "name": "refs/heads/" + guard_branch,
                        "beforeOid": expected_guard_sha,
                        "afterOid": expected_guard_sha,
                        "force": False,
                    },
                    {
                        "name": "refs/heads/" + branch,
                        "beforeOid": expected_old_sha,
                        "afterOid": commit_sha,
                        "force": False,
                    },
                ],
            }},
        }
        response = self._write("update-ref-cas", "POST", "/graphql", request)
        payload = response.get("data") if type(response) is dict else None
        if (type(response) is not dict
                or response.get("errors")
                or type(payload) is not dict
                or type(payload.get("updateRefs")) is not dict):
            raise GitObjectTransportError(
                "update-ref-cas", "graphql-outcome-unconfirmed",
                mutation_state=MutationState.UNCERTAIN,
            )
        result = self.get_ref(repository, branch)
        if result.commit_sha != commit_sha:
            raise GitObjectTransportError(
                "update-ref-cas", "post-update-head-unconfirmed",
                mutation_state=MutationState.UNCERTAIN,
            )
        return result

    def _read(self, operation: str, url: str, *, parameters: dict[str, str] | None = None) -> Any:
        try:
            return request_json(self.client, "GET", url, parameters=parameters, max_attempts=self.max_read_attempts, retry_server_errors=True, retry_transport_errors=True).payload
        except GitHubRequestError as error:
            raise GitObjectTransportError(operation, _request_error_kind(error)) from error

    def _write(self, operation: str, method: str, url: str, payload: dict[str, Any]) -> Any:
        try:
            return request_json(self.client, method, url, input_payload=payload).payload
        except GitHubRequestError as error:
            uncertain = error.status is None or (error.status is not None and error.status >= 500)
            kind = "mutation-uncertain" if error.kind in {"transport-unavailable", "internal-error"} else _request_error_kind(error)
            raise GitObjectTransportError(operation, kind, mutation_state=MutationState.UNCERTAIN if uncertain else MutationState.FAILED_BEFORE_SIDE_EFFECT) from error


def _request_error_kind(error: GitHubRequestError) -> str:
    if error.kind == "rate-limited" or error.status == 429: return "rate-limited"
    if error.status in {401, 403}: return "permission-denied"
    if error.status == 404: return "not-found"
    if error.status == 409: return "conflict"
    if error.status == 422: return "invalid-request"
    if error.status is not None and 400 <= error.status < 500: return "api-rejected"
    if error.kind == "internal-error": return "internal-error"
    return "transport-unavailable"


def _require_exact_ref(value: Any, branch: str, operation: str) -> None:
    if not isinstance(value, str) or value != f"refs/heads/{branch}": raise GitObjectTransportError(operation, "malformed-response")

def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict): raise GitObjectTransportError(name, "malformed-response")
    return value

def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list): raise GitObjectTransportError(name, "malformed-response")
    return value

def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value: raise GitObjectTransportError(name, "malformed-response")
    return value

def _integer(value: Any, name: str) -> int:
    if type(value) is not int or value < 0: raise GitObjectTransportError(name, "malformed-response")
    return value
