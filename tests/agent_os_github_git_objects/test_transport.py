from __future__ import annotations

import base64
import hashlib

from unittest.mock import MagicMock

import pytest
import requests.exceptions
from scripts.agent_os_github_git_objects.models import GitTreeEntry, MutationState
from scripts.agent_os_github_git_objects.transport import (
    GitObjectTransportError,
    GithubException,
    PyGithubGitObjectTransport,
)

REPO = "Blummer92/agent-os"
BRANCH = "agent/test"
SHA = "a" * 40
TREE = "b" * 40
PARENT = "c" * 40
BLOB = "d" * 40


def transport_with(response) -> tuple[PyGithubGitObjectTransport, MagicMock]:
    client = MagicMock()
    client.requester.requestJsonAndCheck.return_value = ({"Status": "200 OK"}, response)
    return PyGithubGitObjectTransport(client), client


def test_get_ref_parses_exact_target() -> None:
    transport, client = transport_with({"ref": "refs/heads/agent/test", "object": {"sha": SHA}})
    result = transport.get_ref(REPO, BRANCH)
    assert result.commit_sha == SHA
    args, kwargs = client.requester.requestJsonAndCheck.call_args
    assert args[:2] == ("GET", f"/repos/{REPO}/git/ref/heads/agent%2Ftest")
    assert kwargs["headers"]["X-GitHub-Api-Version"] == "2026-03-10"


@pytest.mark.parametrize(
    "returned_ref",
    [
        "refs/heads/agent/other",
        None,
        "refs/heads/agent/test-extra",
        "refs/heads/agent",
        "agent/test",
    ],
    ids=["mismatched", "missing", "prefix-extended", "prefix-truncated", "unqualified"],
)
def test_get_ref_rejects_non_exact_ref_identity(returned_ref) -> None:
    payload = {"object": {"sha": SHA}}
    if returned_ref is not None:
        payload["ref"] = returned_ref
    transport, _ = transport_with(payload)
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.get_ref(REPO, BRANCH)
    assert excinfo.value.operation == "get-ref"
    assert excinfo.value.kind == "malformed-response"


def test_get_commit_exposes_tree_and_parents() -> None:
    transport, _ = transport_with(
        {"sha": SHA, "tree": {"sha": TREE}, "parents": [{"sha": PARENT}]}
    )
    result = transport.get_commit(REPO, SHA)
    assert result.sha == SHA
    assert result.tree_sha == TREE
    assert result.parent_shas == (PARENT,)


@pytest.mark.parametrize(
    "payload",
    [
        {"sha": SHA, "parents": [{"sha": PARENT}]},
        {"sha": SHA, "tree": {}, "parents": [{"sha": PARENT}]},
        {"sha": SHA, "tree": {"sha": TREE}, "parents": "bad"},
    ],
)
def test_get_commit_rejects_incomplete_response(payload) -> None:
    transport, _ = transport_with(payload)
    with pytest.raises((GitObjectTransportError, ValueError)):
        transport.get_commit(REPO, SHA)


def test_get_tree_returns_supported_regular_blob_entries_with_exact_modes() -> None:
    """Read-back must retain both supported regular-file modes unchanged (#2468).

    Dropping or rewriting an executable entry here would make a valid ``100755``
    publication fail the atomic created-tree validation and strand the commit.
    """
    transport, _ = transport_with(
        {
            "sha": TREE,
            "truncated": False,
            "tree": [
                {"path": "a.py", "mode": "100644", "type": "blob", "sha": BLOB},
                {"path": "script.sh", "mode": "100755", "type": "blob", "sha": "e" * 40},
                {"path": "folder", "mode": "040000", "type": "tree", "sha": "f" * 40},
                {"path": "link", "mode": "120000", "type": "blob", "sha": "b" * 40},
                {"path": "vendor", "mode": "160000", "type": "commit", "sha": "c" * 40},
            ],
        }
    )
    result = transport.get_tree(REPO, TREE, recursive=True)
    assert result.entries == (
        GitTreeEntry("a.py", "100644", "blob", BLOB),
        GitTreeEntry("script.sh", "100755", "blob", "e" * 40),
    )
    assert result.truncated is False


def test_get_tree_rejects_mismatched_returned_tree_sha() -> None:
    transport, _ = transport_with(
        {
            "sha": "e" * 40,
            "truncated": False,
            "tree": [{"path": "a.py", "mode": "100644", "type": "blob", "sha": BLOB}],
        }
    )
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.get_tree(REPO, TREE)
    assert excinfo.value.operation == "get-tree"
    assert excinfo.value.kind == "malformed-response"


def test_get_blob_validates_size_and_identity() -> None:
    transport, _ = transport_with(
        {"sha": BLOB, "size": 12, "encoding": "base64", "content": "YWJj"}
    )
    result = transport.get_blob(REPO, BLOB)
    assert result.sha == BLOB
    assert result.size == 12
    assert result.encoding == "base64"


def test_create_tree_uses_exact_base_and_entries_once() -> None:
    transport, client = transport_with({"sha": TREE})
    entry = GitTreeEntry("a.py", "100644", "blob", BLOB)
    assert transport.create_tree(REPO, base_tree_sha=SHA, entries=(entry,)) == TREE
    args, kwargs = client.requester.requestJsonAndCheck.call_args
    assert args[:2] == ("POST", f"/repos/{REPO}/git/trees")
    assert kwargs["input"] == {
        "base_tree": SHA,
        "tree": [{"path": "a.py", "mode": "100644", "type": "blob", "sha": BLOB}],
    }
    assert client.requester.requestJsonAndCheck.call_count == 1


def test_create_commit_uses_one_parent() -> None:
    transport, client = transport_with({"sha": SHA})
    assert transport.create_commit(REPO, tree_sha=TREE, parent_sha=PARENT, message="message") == SHA
    _args, kwargs = client.requester.requestJsonAndCheck.call_args
    assert kwargs["input"] == {"message": "message", "tree": TREE, "parents": [PARENT]}


def test_compare_normalizes_file_evidence_and_statistics() -> None:
    transport, _ = transport_with(
        {
            "status": "ahead",
            "ahead_by": 1,
            "behind_by": 0,
            "total_commits": 1,
            "files": [
                {
                    "filename": "a.py",
                    "status": "modified",
                    "sha": BLOB,
                    "additions": 7,
                    "deletions": 2,
                    "previous_filename": None,
                }
            ],
        }
    )
    result = transport.compare(REPO, base_sha=PARENT, head_sha=SHA)
    assert result.status == "ahead"
    assert result.additions == 7
    assert result.deletions == 2
    assert result.changed_files[0].path == "a.py"
    assert result.changed_files[0].blob_sha == BLOB


def test_update_ref_always_submits_force_false() -> None:
    transport, client = transport_with(
        {"ref": "refs/heads/agent/test", "object": {"sha": SHA}}
    )
    result = transport.update_ref(REPO, branch=BRANCH, commit_sha=SHA, force=False)
    assert result.commit_sha == SHA
    args, kwargs = client.requester.requestJsonAndCheck.call_args
    assert args[:2] == ("PATCH", f"/repos/{REPO}/git/refs/heads/agent%2Ftest")
    assert kwargs["input"] == {"sha": SHA, "force": False}
    with pytest.raises(ValueError, match="force"):
        transport.update_ref(REPO, branch=BRANCH, commit_sha=SHA, force=True)


@pytest.mark.parametrize(
    "returned_ref",
    ["refs/heads/agent/other", None, "refs/heads/agent/test-extra"],
    ids=["mismatched", "missing", "prefix-extended"],
)
def test_malformed_update_ref_identity_is_mutation_uncertain(returned_ref) -> None:
    payload = {"object": {"sha": SHA}}
    if returned_ref is not None:
        payload["ref"] = returned_ref
    transport, _ = transport_with(payload)
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.update_ref(REPO, branch=BRANCH, commit_sha=SHA, force=False)
    assert excinfo.value.operation == "update-ref"
    assert excinfo.value.kind == "malformed-success-response"
    assert excinfo.value.mutation_state is MutationState.UNCERTAIN


def test_encoded_slash_branch_round_trips_on_read_and_write() -> None:
    branch = "agent/920-git-object-atomic-commit"
    transport, client = transport_with(
        {"ref": f"refs/heads/{branch}", "object": {"sha": SHA}}
    )
    assert transport.get_ref(REPO, branch).commit_sha == SHA
    read_args, _ = client.requester.requestJsonAndCheck.call_args
    assert read_args[1] == (
        f"/repos/{REPO}/git/ref/heads/agent%2F920-git-object-atomic-commit"
    )

    assert transport.update_ref(REPO, branch=branch, commit_sha=SHA).commit_sha == SHA
    write_args, _ = client.requester.requestJsonAndCheck.call_args
    assert write_args[1] == (
        f"/repos/{REPO}/git/refs/heads/agent%2F920-git-object-atomic-commit"
    )


def test_read_retries_transient_server_error_but_not_not_found() -> None:
    client = MagicMock()
    client.requester.requestJsonAndCheck.side_effect = [
        GithubException(500, {"message": "temporary"}, {}),
        ({}, {"ref": "refs/heads/agent/test", "object": {"sha": SHA}}),
    ]
    transport = PyGithubGitObjectTransport(client, max_read_attempts=2)
    assert transport.get_ref(REPO, BRANCH).commit_sha == SHA
    assert client.requester.requestJsonAndCheck.call_count == 2

    client = MagicMock()
    client.requester.requestJsonAndCheck.side_effect = GithubException(404, {"message": "missing"}, {})
    transport = PyGithubGitObjectTransport(client)
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.get_ref(REPO, BRANCH)
    assert excinfo.value.kind == "not-found"
    assert client.requester.requestJsonAndCheck.call_count == 1


@pytest.mark.parametrize(
    ("operation", "invoke"),
    [
        (
            "create-tree",
            lambda transport: transport.create_tree(
                REPO,
                base_tree_sha=TREE,
                entries=(GitTreeEntry("a.py", "100644", "blob", BLOB),),
            ),
        ),
        (
            "create-commit",
            lambda transport: transport.create_commit(
                REPO, tree_sha=TREE, parent_sha=PARENT, message="message"
            ),
        ),
        (
            "update-ref",
            lambda transport: transport.update_ref(
                REPO, branch=BRANCH, commit_sha=SHA, force=False
            ),
        ),
    ],
)
def test_malformed_write_success_response_is_uncertain(operation, invoke) -> None:
    transport, client = transport_with({})
    with pytest.raises(GitObjectTransportError) as excinfo:
        invoke(transport)
    assert excinfo.value.operation == operation
    assert excinfo.value.kind == "malformed-success-response"
    assert excinfo.value.mutation_state is MutationState.UNCERTAIN
    assert client.requester.requestJsonAndCheck.call_count == 1


def test_write_timeout_is_uncertain_and_never_retried() -> None:
    client = MagicMock()
    client.requester.requestJsonAndCheck.side_effect = requests.exceptions.Timeout("lost")
    transport = PyGithubGitObjectTransport(client)
    entry = GitTreeEntry("a.py", "100644", "blob", BLOB)
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.create_tree(REPO, base_tree_sha=TREE, entries=(entry,))
    assert excinfo.value.kind == "mutation-uncertain"
    assert excinfo.value.mutation_state is MutationState.UNCERTAIN
    assert client.requester.requestJsonAndCheck.call_count == 1


def test_write_client_rejection_is_failed_before_side_effect() -> None:
    client = MagicMock()
    client.requester.requestJsonAndCheck.side_effect = GithubException(422, {"message": "bad"}, {})
    transport = PyGithubGitObjectTransport(client)
    with pytest.raises(GitObjectTransportError) as excinfo:
        transport.create_commit(REPO, tree_sha=TREE, parent_sha=PARENT, message="message")
    assert excinfo.value.mutation_state is MutationState.FAILED_BEFORE_SIDE_EFFECT
    assert client.requester.requestJsonAndCheck.call_count == 1


def test_transport_has_no_generic_request_or_endpoint_parameter() -> None:
    public = {name for name in dir(PyGithubGitObjectTransport) if not name.startswith("_")}
    assert public == {
        "client",
        "compare",
        "create_blob",
        "create_commit",
        "create_tree",
        "get_blob",
        "get_commit",
        "get_ref",
        "get_tree",
        "max_read_attempts",
        "update_ref",
        "update_ref_cas",
    }
    assert "request" not in public
    assert "graphql" not in public


def test_update_ref_cas_uses_exact_before_oid_not_rest_fast_forward():
    client = MagicMock()
    calls = []

    def respond(method, path, **kwargs):
        calls.append((method, path, kwargs.get("input")))
        if (method, path) == ("GET", f"/repos/{REPO}"):
            return {"Status": "200 OK"}, {"node_id": "R_owned-repository"}
        if (method, path) == ("POST", "/graphql"):
            return {"Status": "200 OK"}, {"data": {"updateRefs": {"clientMutationId": None}}}
        if (method, path) == ("GET", f"/repos/{REPO}/git/ref/heads/agent%2Ftest"):
            return {"Status": "200 OK"}, {"ref": "refs/heads/agent/test", "object": {"sha": TREE}}
        raise AssertionError("unexpected operation: " + method + " " + path)

    client.requester.requestJsonAndCheck.side_effect = respond
    target = PyGithubGitObjectTransport(client)
    result = target.update_ref_cas(
        REPO, branch=BRANCH, commit_sha=TREE, expected_old_sha=SHA,
        guard_branch="agent-os/ckr6-grants/" + "a" * 64,
        expected_guard_sha="e" * 40, force=False,
    )
    assert result.commit_sha == TREE
    assert [call[1] for call in calls] == [
        f"/repos/{REPO}", "/graphql",
        f"/repos/{REPO}/git/ref/heads/agent%2Ftest",
    ]
    payload = calls[1][2]
    assert payload["variables"]["input"] == {
        "repositoryId": "R_owned-repository",
        "refUpdates": [
            {
                "name": "refs/heads/agent-os/ckr6-grants/" + "a" * 64,
                "beforeOid": "e" * 40,
                "afterOid": "e" * 40,
                "force": False,
            },
            {
                "name": "refs/heads/agent/test",
                "beforeOid": SHA,
                "afterOid": TREE,
                "force": False,
            },
        ],
    }
    assert "UpdateRefsInput!" in payload["query"]


def test_update_ref_cas_rejects_graphql_errors_without_optimistic_success():
    client = MagicMock()
    def respond(method, path, **kwargs):
        if path == f"/repos/{REPO}":
            return {"Status": "200 OK"}, {"node_id": "R_owned-repository"}
        if path == "/graphql":
            return {"Status": "200 OK"}, {
                "errors": [{"message": "reference no longer points to beforeOid"}],
                "data": {"updateRefs": None},
            }
        raise AssertionError("readback must not occur after GraphQL errors")
    client.requester.requestJsonAndCheck.side_effect = respond
    with pytest.raises(GitObjectTransportError) as exc:
        PyGithubGitObjectTransport(client).update_ref_cas(
            REPO, branch=BRANCH, commit_sha=TREE, expected_old_sha=SHA,
            guard_branch="agent-os/ckr6-grants/" + "a" * 64,
            expected_guard_sha="e" * 40,
        )
    assert exc.value.operation == "update-ref-cas"
    assert exc.value.mutation_state is MutationState.UNCERTAIN
    assert client.requester.requestJsonAndCheck.call_count == 2


def test_update_ref_cas_refuses_missing_repository_identity():
    target, client = transport_with({"full_name": REPO})
    with pytest.raises(GitObjectTransportError) as exc:
        target.update_ref_cas(
            REPO, branch=BRANCH, commit_sha=TREE, expected_old_sha=SHA,
            guard_branch="agent-os/ckr6-grants/" + "a" * 64,
            expected_guard_sha="e" * 40,
        )
    assert exc.value.operation == "read-repository-node"
    assert client.requester.requestJsonAndCheck.call_count == 1


def test_update_ref_cas_refuses_guard_same_as_publication_branch():
    target, client = transport_with({"node_id": "R_owned-repository"})
    with pytest.raises(ValueError, match="separate"):
        target.update_ref_cas(
            REPO, branch=BRANCH, commit_sha=TREE, expected_old_sha=SHA,
            guard_branch=BRANCH, expected_guard_sha="e" * 40,
        )
    assert client.requester.requestJsonAndCheck.call_count == 0


def test_create_blob_accepts_only_the_identity_computed_from_the_bytes_sent():
    data = b"verified \x00 bytes\n"
    expected = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    target, client = transport_with({"sha": expected})
    assert target.create_blob(REPO, data) == expected
    (method, path), kwargs = client.requester.requestJsonAndCheck.call_args
    assert (method, path) == ("POST", f"/repos/{REPO}/git/blobs")
    assert kwargs["input"] == {"content": base64.b64encode(data).decode(), "encoding": "base64"}

    target, _ = transport_with({"sha": "f" * 40})
    with pytest.raises(GitObjectTransportError) as excinfo:
        target.create_blob(REPO, data)
    assert excinfo.value.mutation_state is MutationState.UNCERTAIN
    with pytest.raises(TypeError):
        target.create_blob(REPO, "text")
