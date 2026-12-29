"""Regression tests for diagnostic CLI refactoring (no grader behavior changes)."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from diagnostic_cli import required_options, required_paths


def test_paths_keep_argparse_dest_and_path_types():
    with patch.object(sys, "argv", ["cmd", "--model-dir", "/tmp/models", "--output", "/tmp/out"]):
        args = required_paths("model-dir", "output")
    assert args.model_dir == Path("/tmp/models")
    assert args.output == Path("/tmp/out")


def test_mixed_types_and_required_flags():
    with patch.object(sys, "argv", ["cmd", "--manifest", "/tmp/m.json", "--task-index", "9", "--expected-sha", "abc"]):
        args = required_options(paths=("manifest",), integers=("task-index",), texts=("expected-sha",))
    assert args.manifest == Path("/tmp/m.json")
    assert args.task_index == 9
    assert args.expected_sha == "abc"


def test_missing_required_argument_fails_closed():
    with patch.object(sys, "argv", ["cmd"]):
        with pytest.raises(SystemExit) as exc:
            required_paths("manifest")
    assert exc.value.code == 2


def test_invalid_integer_fails_closed():
    with patch.object(sys, "argv", ["cmd", "--task-index", "oops"]):
        with pytest.raises(SystemExit) as exc:
            required_options(integers=("task-index",))
    assert exc.value.code == 2
