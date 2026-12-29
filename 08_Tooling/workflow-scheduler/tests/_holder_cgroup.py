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
import sys


def _repository_namespaces(repository_cls):
    """Every module namespace the repository's own code may read its kernel
    paths from. The mutation harness re-imports the package after test
    collection and wraps methods in trampolines, so collect the globals of
    every function on the class (and its bases) plus every loaded copy of
    the repository module, keeping only those that define the paths."""
    found = {}
    candidates = []
    for klass in repository_cls.__mro__:
        for value in vars(klass).values():
            function = getattr(value, "__func__", value)
            if callable(function) and hasattr(function, "__globals__"):
                candidates.append(function.__globals__)
    for name, module in list(sys.modules.items()):
        if name.startswith("workflow_scheduler") and module is not None:
            candidates.append(vars(module))
    candidates.append(vars(importlib.import_module(
        "workflow_scheduler.repository.sqlite_repository")))
    for namespace in candidates:
        if "_CGROUP_V2_ROOT" in namespace and "_PROC_SELF_CGROUP" in namespace:
            found[id(namespace)] = namespace
    assert found, "repository kernel cgroup paths not found"
    return list(found.values())


class FakeHolderCgroup:
    def __init__(self, monkeypatch, tmp_path, repository_cls, relative="/agent-os/holder-1"):
        root = tmp_path / "cgroup2"
        root.mkdir()
        (root / "cgroup.controllers").write_text("", encoding="utf-8")
        self._proc = tmp_path / "proc-self-cgroup"
        self.root = str(root)
        for namespace in _repository_namespaces(repository_cls):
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
        if os.path.isdir(self.path):
            os.rmdir(self.path)

    def revive(self):
        """A live holder: its cgroup directory exists."""
        os.makedirs(self.path, exist_ok=True)
