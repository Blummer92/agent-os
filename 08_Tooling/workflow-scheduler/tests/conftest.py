"""Fixtures shared by the Scheduler test files.

``SQLiteRepository`` is imported when the fixture runs, not at module import:
pytest loads this file before the mutation harness swaps in the instrumented
package at session start, and a module-level import would keep the
uninstrumented class.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def repo(tmp_path):
    """A fresh file-backed repository, closed after the test."""
    from workflow_scheduler.repository import SQLiteRepository

    store = SQLiteRepository(str(tmp_path / "scheduler.sqlite"))
    yield store
    store.close()
