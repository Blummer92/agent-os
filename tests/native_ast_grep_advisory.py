"""Explicit native lane; default test_*.py discovery does not collect it."""

import json
import os
import subprocess
import sys
from hashlib import sha256
from importlib.metadata import version

import pytest

from .test_agent_os_ast_grep_advisory import (
    REL,
    SCRIPT,
    SOURCE,
    _assert_deleted_lines_only_attribute_interior_definition,
    as_spans,
    git,
    oracle,
    pilot,
    repo,
)


# Keep -P and bind imports to the application checkout, not the scanned repo.
APP_ENV = {"PATH": os.defpath, "PYTHONPATH": str(SCRIPT.parents[1])}


@pytest.fixture(scope="session", autouse=True)
def verify_native_runtime():
    assert sys.version_info[:2] == (3, 12)
    assert version("ast-grep-py") == "0.51.3"


def test_opt_in_real_pinned_engine(repo):
    root, rev = repo
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-B",
            "-m",
            "scripts.agent_os_ast_grep_advisory",
            "--repo-root",
            str(root),
            "--revision",
            rev,
            "--path",
            REL,
        ],
        env=APP_ENV,
        capture_output=True,
        check=True,
        timeout=30,
    )
    report = json.loads(result.stdout)
    assert report["engine"] == {"name": "ast-grep-py", "version": "0.51.3"}
    (item,) = report["files"]
    assert as_spans(item) == oracle(SOURCE)
    rows = {entry["name"]: entry for entry in item["findings"]}
    # The native function span excludes the preceding decorator; columns are code points.
    assert rows["one"]["line_start"] == 5
    assert rows["fé"]["line_end"] == 6
    assert rows["fé"]["column_end"] == len(SOURCE.splitlines()[5])
    assert rows["fé"]["column_end"] < len(SOURCE.splitlines()[5].encode("utf-8"))
    assert git(root, "status", "--porcelain") == ""


def test_opt_in_native_agent_os_sample():
    baseline = "5242aa1b9eb72aa6071b1f604b64a71e3b50bee7"
    root = SCRIPT.parents[1]
    expected = {
        "scripts/agent_os_issue_acceptance/path_contract.py": "dbb1c5ebb6795c2765f0ea3d113ba6cc1acec299",
        "scripts/agent_os_issue_acceptance/parse_issue.py": "6a9ad7e92ab6c6c352621a1e9ccf54bf10eb3d60",
        "scripts/agent_os_issue_acceptance/readiness.py": "c1e63f8ba3a4056c0ac6c0008d9c6b4179231791",
        "src/instructional_workflow_contracts/assessment_experiment_evidence.py": "9359a72ca948fc507c9f70209aa995695dc54eba",
    }
    cmd = [
        sys.executable,
        "-P",
        "-B",
        "-m",
        "scripts.agent_os_ast_grep_advisory",
        "--repo-root",
        str(root),
        "--revision",
        baseline,
        "--allowed-root=scripts/agent_os_issue_acceptance",
        "--allowed-root=src/instructional_workflow_contracts",
    ]

    def invoke(paths):
        path_args = [arg for path in paths for arg in ("--path", path)]
        return subprocess.check_output(cmd + path_args, env=APP_ENV, timeout=30)

    raw = invoke(expected)
    assert raw == invoke(reversed(expected))
    report = json.loads(raw)
    assert report["head_sha"] == baseline
    assert report["tree_sha"] == git(root, "rev-parse", f"{baseline}^{{tree}}")
    assert [item["path"] for item in report["files"]] == sorted(expected)
    for item in report["files"]:
        path = item["path"]
        blob = expected[path]
        contents = subprocess.check_output(
            ["git", "-C", str(root), "cat-file", "blob", blob], timeout=10
        )
        assert (
            item["git_blob_sha1"]
            == blob
            == git(root, "rev-parse", f"{baseline}:{path}")
        )
        assert item["source_sha256"] == sha256(contents).hexdigest()
        assert item["finding_count"] == len(item["findings"])
        assert as_spans(item) == oracle(contents.decode("utf-8"))


def _native_pattern_result(source):
    """sync-function-pattern via the real pinned engine, without a fallback."""
    from ast_grep_py import SgRoot

    return pilot.inspect_python(
        source,
        path=REL,
        blob="a" * 40,
        root_factory=SgRoot,
        operation="sync-function-pattern",
    )


def _assert_pattern_functions(result, source):
    """Pattern findings must be exactly the stdlib-oracle function spans."""
    expected = [row for row in oracle(source) if row[4] == "function_definition"]
    assert as_spans(result) == expected
    assert result["finding_count"] == len(expected)


def test_pattern_matches_return_annotated():
    source = "def plain(a):\n    return a\n\ndef typed(a: int) -> int:\n    return a\n"
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_multiline_signature_and_annotated():
    source = (
        "def multi(\n    a: int,\n    b: str,\n) -> bool:\n    return True\n\n"
        "def plain_multi(\n    a,\n    b,\n):\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_decorated_annotated():
    source = "@dec\ndef typed(a: int) -> int:\n    return a\n"
    result = _native_pattern_result(source)
    _assert_pattern_functions(result, source)
    assert result["findings"][0]["line_start"] == 2


def test_pattern_matches_async_annotated():
    source = "async def typed(a: int) -> int:\n    return a\n"
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_matches_generic_definitions():
    source = (
        "def generic[T](a: T):\n    return a\n\n"
        "def generic_typed[T](a: T) -> T:\n    return a\n\n"
        "def bounded[T: int](a: T) -> T:\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_unannotated_control():
    source = (
        "def plain(a, b):\n    return a\n\n"
        "def annotated_params(a: int, b: str = 'x'):\n    return a\n"
    )
    _assert_pattern_functions(_native_pattern_result(source), source)


def test_pattern_decorated_async_nested_controls():
    source = (
        "@dec\ndef decorated(a):\n    return a\n\n"
        "async def async_plain(a):\n    return a\n\n"
        "def outer():\n    def inner(x: int) -> int:\n        return x\n    return inner\n"
    )
    result = _native_pattern_result(source)
    _assert_pattern_functions(result, source)
    assert [f["name"] for f in result["findings"]] == [
        "decorated",
        "async_plain",
        "outer",
        "inner",
    ]


def test_pattern_class_only_file_does_not_trigger_guard():
    source = "class C:\n    pass\n\nclass D:\n    x = 1\n"
    result = _native_pattern_result(source)
    assert result["findings"] == [] and result["finding_count"] == 0


@pytest.mark.parametrize("source", [
    "def f(): pass",
    "def f(): return 7  # unchanged layout",
    "def f(): ...",
    "def f():\n\tpass",
    "def f():\n  pass",
    "# 😀\r\ndef café():\r\n    return 'é😀'\r\n",
    "async def f(): pass",
])
def test_native_pattern_layout_matrix(source):
    result = _native_pattern_result(source)
    if "# unchanged layout" in source:
        # Tree-sitter includes the trailing inline comment in the def span;
        # the stdlib ast ends at the last expression token instead.
        assert as_spans(result) == [(1, 0, 1, len(source), "function_definition")]
    else:
        _assert_pattern_functions(result, source)


def test_deleted_lines_only_attribute_interior_definition(repo):
    _assert_deleted_lines_only_attribute_interior_definition(repo, native=True)
