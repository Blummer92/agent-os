"""The host's own view of a coding worker's checkout, against a real Git repository."""
from __future__ import annotations

import os
import subprocess

import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable
from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
from agent_os_execution_service.coding_worker_workspace import (
    GitWorkspace, WorkerOutputReceipts, WorkspaceUnverified,
)
from scripts.agent_os_github_git_objects.transport import git_blob_sha
from _scheduler_coding_worker_fixtures import verified_result, worker_request

REPO = "Blummer92/agent-os"


def checkout(folder):
    """A work tree at a claim head, with the Git directory outside it. Returns (tree, git dir, base, head)."""
    folder.mkdir(parents=True)
    tree, gitdir = folder / "tree", folder / "host-git"
    tree.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "--git-dir", str(gitdir), "--work-tree", str(tree),
             "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=tree, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (tree / "src").mkdir()
    (tree / "src" / "a.py").write_text("a = 1\n")
    (tree / "src" / "b.py").write_text("b = 1\n")
    (tree / ".gitignore").write_text("*.log\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tree / "src" / "a.py").write_text("a = 2\n")
    git("commit", "-qam", "head")
    return tree, gitdir, base, git("rev-parse", "HEAD")


@pytest.fixture
def place(tmp_path):
    return checkout(tmp_path / "worker")


def workspace(place, **changes):
    tree, gitdir, base, head = place
    return GitWorkspace(**{**dict(
        work_tree=str(tree), git_dir=str(gitdir), repository=REPO,
        workspace_identity="workspace:4267", base_sha=base, head_sha=head), **changes})


def test_every_kind_of_change_is_seen(place):
    tree = place[0]
    observed = workspace(place)(None)
    assert observed.changed_paths == () and observed.base_sha == place[2]
    (tree / "src" / "b.py").write_text("b = 2\n")
    (tree / "new dir").mkdir()
    (tree / "new dir" / "é.py").write_text("x")
    (tree / "hidden.log").write_text("ignored files count too")
    (tree / "src" / "a.py").unlink()
    assert workspace(place)(None).changed_paths == (
        "hidden.log", "new dir/é.py", "src/a.py", "src/b.py")


def test_a_staged_rename_is_two_changes(place):
    tree, gitdir = place[:2]
    subprocess.run(["git", "--git-dir", str(gitdir), "--work-tree", str(tree), "mv", "src/b.py", "src/c.py"],
                   cwd=tree, check=True)
    assert workspace(place)(None).changed_paths == ("src/b.py", "src/c.py")


def test_a_moved_head_or_unrelated_base_is_refused(place):
    tree, gitdir, base, head = place
    with pytest.raises(WorkspaceUnverified, match="head-mismatch"):
        workspace(place, head_sha=base)(None)
    with pytest.raises(WorkspaceUnverified, match="git-unavailable"):
        workspace(place, base_sha="f" * 40)(None)


def test_a_git_directory_the_worker_can_write_is_refused(place, tmp_path):
    tree, gitdir, *_ = place
    inside = tree / "nested-git"
    inside.mkdir()
    for changes in ({"git_dir": str(inside)}, {"git_dir": str(tree)}, {"work_tree": str(gitdir.parent)}):
        with pytest.raises(WorkspaceUnverified, match="layout-invalid"):
            workspace(place, **changes)
    link = tmp_path / "link"
    link.symlink_to(tree)
    with pytest.raises(WorkspaceUnverified, match="layout-invalid"):
        workspace(place, work_tree=str(link))


def test_configuration_planted_by_the_worker_never_runs(place, tmp_path):
    tree, marker = place[0], tmp_path / "ran"
    hook = tree / "hook"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    (tree / ".git").mkdir()
    (tree / ".git" / "config").write_text(f"[core]\n\tfsmonitor = {hook}\n\tworktree = /\n")
    (tree / ".gitattributes").write_text("* filter=evil\n")
    assert "hook" in workspace(place)(None).changed_paths
    assert not marker.exists()


def test_files_are_read_exactly_and_never_through_a_link(place, tmp_path):
    tree = place[0]
    view = workspace(place)
    (tree / "src" / "b.py").write_bytes(b"\x00b\r\n")
    assert view.read("src/b.py") == ("100644", b"\x00b\r\n")
    (tree / "src" / "b.py").chmod(0o755)
    assert view.read("src/b.py")[0] == "100755"

    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("private")
    (tree / "src" / "link").symlink_to(secret / "key")
    (tree / "dir").symlink_to(secret)
    os.mkfifo(tree / "pipe")
    for path in ("src/link", "dir/key", "pipe", "src", "missing", "../secret/key", "/etc/passwd", "src//b.py"):
        with pytest.raises(WorkspaceUnverified):
            view.read(path)


# --------------------------------------------------------------- receipts
@pytest.fixture
def recorded(place, tmp_path):
    folder = tmp_path / "receipts"
    folder.mkdir(mode=0o700)
    journal = lambda: FileTaskRequestJournal(str(folder), task_id="coding-worker-output")  # noqa: E731
    request = worker_request()
    (place[0] / "src" / "b.py").write_text("b = 2\n")
    result = verified_result(request, files_changed=("src/b.py",), result_sha_or_none=None)
    receipts = WorkerOutputReceipts(journal(), workspace(place))
    return receipts, request, result, journal


def test_a_receipt_survives_a_restart_and_serves_exactly_the_recorded_bytes(recorded, place):
    receipts, request, result, journal = recorded
    assert receipts.read(request) is None and receipts.files(request) == {}
    receipts.write(request, result)
    receipts.write(request, result)  # a replay after a lost acknowledgement
    again = WorkerOutputReceipts(journal(), workspace(place))
    assert again.read(request) == result
    assert again.files(request) == {"src/b.py": ("100644", git_blob_sha(b"b = 2\n"))}
    assert again.read_recorded_bytes(request, result) == {"src/b.py": ("100644", b"b = 2\n")}


def test_a_second_different_output_is_a_conflict_never_a_replacement(recorded, place):
    receipts, request, result, _ = recorded
    receipts.write(request, result)
    (place[0] / "src" / "b.py").write_text("b = 3\n")
    with pytest.raises(JournalUnavailable, match="worker-output-conflict"):
        receipts.write(request, result)
    with pytest.raises(JournalUnavailable, match="worker-output-conflict"):
        receipts.write(request, verified_result(request, files_changed=(), result_sha_or_none=None))
    assert receipts.files(request)["src/b.py"][1] == git_blob_sha(b"b = 2\n")


@pytest.mark.parametrize("tamper", [
    lambda f: f.write_text("b = 3\n"), lambda f: f.chmod(0o755), lambda f: f.unlink(),
], ids=["content", "mode", "removed"])
def test_bytes_changed_after_the_receipt_are_not_served(recorded, place, tamper):
    receipts, request, result, _ = recorded
    receipts.write(request, result)
    tamper(place[0] / "src" / "b.py")
    with pytest.raises(WorkspaceUnverified):
        receipts.read_recorded_bytes(request, result)


def test_a_deletion_or_a_failure_settles_but_offers_nothing_to_publish(recorded, place):
    receipts, request, _, _ = recorded
    (place[0] / "src" / "a.py").unlink()
    result = verified_result(request, files_changed=("src/a.py", "src/b.py"), result_sha_or_none=None)
    receipts.write(request, result)
    assert receipts.read(request) == result and receipts.files(request) == {}
    with pytest.raises(WorkspaceUnverified, match="not-recorded"):
        receipts.read_recorded_bytes(request, result)


def test_a_failed_worker_offers_nothing_to_publish(recorded):
    receipts, request, _, _ = recorded
    receipts.write(request, verified_result(
        request, files_changed=("src/b.py",), status=CodingWorkerStatus.EXECUTION_FAILURE))
    assert receipts.files(request) == {}


def test_a_corrupt_receipt_is_refused(recorded, tmp_path):
    receipts, request, result, _ = recorded
    receipts.write(request, result)
    (path,) = (tmp_path / "receipts").glob("worker-*.json")
    path.write_text(path.read_text().replace("100644", "100755").replace(":", ": ", 1))
    with pytest.raises(JournalUnavailable):
        receipts.read(request)
    with pytest.raises(JournalUnavailable, match="worker-output-key-invalid"):
        receipts._journal.read_worker_output("../escape")
