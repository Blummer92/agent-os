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
    def __init__(self, monkeypatch, tmp_path, relative="/agent-os/holder-1"):
        # Resolve at call time: the mutation harness may re-import the package.
        module = importlib.import_module("workflow_scheduler.repository.sqlite_repository")
        root = tmp_path / "cgroup2"
        root.mkdir()
        (root / "cgroup.controllers").write_text("", encoding="utf-8")
        self._proc = tmp_path / "proc-self-cgroup"
        self.root = str(root)
        monkeypatch.setattr(module, "_CGROUP_V2_ROOT", self.root)
        monkeypatch.setattr(module, "_PROC_SELF_CGROUP", str(self._proc))
        self.path = self.root + relative
        os.makedirs(self.path)
        self.become(relative)

    def become(self, relative):
        """Make the calling process report another cgroup (another process)."""
        self._proc.write_text(f"0::{relative}\n", encoding="utf-8")

    def terminate(self):
        """The kernel removes an emptied holder cgroup."""
        os.rmdir(self.path)
