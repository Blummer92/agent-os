"""Disposable cgroup v2 tree for holder-termination tests (QA #4437 Q-02).

The repository binds each prearmed coding-worker claim to the claiming
process's own cgroup as the kernel reports it, and proves holder
termination only from that cgroup's removal. Tests point the repository's
kernel paths at a temporary tree so a "holder" can be live (its directory
exists) or terminated (its directory removed) without touching the host.
"""
from __future__ import annotations

import importlib
import os


class FakeHolderCgroup:
    def __init__(self, monkeypatch, tmp_path, repository_cls, relative="/agent-os/holder-1"):
        # The mutation harness may re-import the package after the test module
        # imported SQLiteRepository, so patch the namespace that class's own
        # methods read as well as whatever module is current now.
        namespaces = {}
        for namespace in (
            repository_cls.__init__.__globals__,
            importlib.import_module("workflow_scheduler.repository.sqlite_repository").__dict__,
        ):
            namespaces[id(namespace)] = namespace
        root = tmp_path / "cgroup2"
        root.mkdir()
        (root / "cgroup.controllers").write_text("", encoding="utf-8")
        self._proc = tmp_path / "proc-self-cgroup"
        self.root = str(root)
        for namespace in namespaces.values():
            assert "_CGROUP_V2_ROOT" in namespace and "_PROC_SELF_CGROUP" in namespace
            monkeypatch.setitem(namespace, "_CGROUP_V2_ROOT", self.root)
            monkeypatch.setitem(namespace, "_PROC_SELF_CGROUP", str(self._proc))
        self.path = self.root + relative
        os.makedirs(self.path)
        self.become(relative)

    def become(self, relative):
        """Make the calling process report another cgroup (another process)."""
        self._proc.write_text(f"0::{relative}\n", encoding="utf-8")

    def terminate(self):
        """The kernel removes an emptied holder cgroup."""
        os.rmdir(self.path)
