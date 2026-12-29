"""The shared owner-file invariants, tested at the helper they now live in.

Caller suites (lesson review, activation barrier, publication ports) keep
their own duplicate-key/relative-path tests; these pin the helper itself so
a mutation there cannot hide behind a caller's fail-closed wrapper.
"""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service.owner_file_inputs import (
    require_absolute_path, unique_json_object,
)


def test_unique_json_object_preserves_distinct_fields():
    assert unique_json_object([("a", 1), ("b", [2])]) == {"a": 1, "b": [2]}
    assert json.loads('{"a": {"b": 1}}', object_pairs_hook=unique_json_object) == {"a": {"b": 1}}


@pytest.mark.parametrize("raw", [
    '{"a": 1, "a": 2}',
    '{"a": {"b": 1, "b": 2}}',
])
def test_unique_json_object_rejects_duplicate_fields_at_any_depth(raw):
    with pytest.raises(ValueError, match="^duplicate-field$"):
        json.loads(raw, object_pairs_hook=unique_json_object)


def test_require_absolute_path_returns_the_path():
    assert require_absolute_path("/etc/agent-os/activations.json") == "/etc/agent-os/activations.json"


@pytest.mark.parametrize("path", ["activations.json", "", "./x", None, 17, b"/etc/x"])
def test_require_absolute_path_rejects_anything_else(path):
    with pytest.raises(ValueError, match="^path-not-absolute$"):
        require_absolute_path(path)
