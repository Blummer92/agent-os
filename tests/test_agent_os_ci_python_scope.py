"""Negative controls for independently replayable Python advisory evidence."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from scripts import agent_os_ci_python_scope as scanner
from scripts.agent_os_ci_source_inventory import discover


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


def tree(root: Path, files: dict[str, str]) -> str:
    root.mkdir()
    git(root, "init", "-q")
    for name, body in files.items():
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    return commit_all(root, "fixture")


def commit_all(root: Path, message: str) -> str:
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "commit",
        "--no-gpg-sign",
        "-qm",
        message,
    )
    return git(root, "rev-parse", "HEAD")


def test_stage_includes_new_tracked_component_without_adding_an_allowlist(tmp_path):
    root = tmp_path / "src"
    head = tree(
        root,
        {
            "novel_service/worker.py": "value = 1\n",
            "tests/test_work.py": "pass\n",
            "03_Templates/stage.py": "pass\n",
            "pyproject.toml": "[tool.ruff]\n",
        },
    )
    (root / "untracked.py").write_text("pass\n", encoding="utf-8")
    selected, cfgs = scanner.stage_sources(
        root, tmp_path / "staged", discover(root, head)
    )
    assert [x.path for x in selected] == [
        "novel_service/worker.py",
        "tests/test_work.py",
    ]
    assert [x.path for x in cfgs] == ["pyproject.toml"]
    assert not (tmp_path / "staged" / "untracked.py").exists()


@pytest.mark.parametrize("changed", ["pyproject.toml", "other.py"])
def test_stage_rejects_worktree_bytes_with_wrong_blob(tmp_path, changed):
    root = tmp_path / "src"
    head = tree(root, {"other.py": "pass\n", "pyproject.toml": "[tool.ruff]\n"})
    (root / changed).write_text("changed", encoding="utf-8")
    with pytest.raises(scanner.ScopeError, match="source-blob-mismatch"):
        scanner.stage_sources(root, tmp_path / "staged", discover(root, head))


def test_stage_rejects_missing_checkout_source(tmp_path):
    root = tmp_path / "src"
    head = tree(root, {"package/worker.py": "pass\n"})
    (root / "package/worker.py").unlink()
    with pytest.raises(scanner.ScopeError, match="unavailable-source"):
        scanner.stage_sources(root, tmp_path / "staged", discover(root, head))


@pytest.mark.parametrize(
    "cfg", ['extend = "../../ambient.toml"', 'extend = "/tmp/ambient.toml"']
)
def test_nested_config_cannot_follow_unbound_extend(tmp_path, cfg):
    root = tmp_path / "src"
    head = tree(root, {"sub/worker.py": "pass\n", "sub/ruff.toml": cfg + "\n"})
    with pytest.raises(scanner.ScopeError, match="unbound-ruff-config"):
        scanner.stage_sources(root, tmp_path / "staged", discover(root, head))


@pytest.mark.parametrize("listed", ["", "a.py\n", "a.py\na.py\nb.py", "a.py\nextra.py"])
def test_empty_findings_with_incomplete_discovery_cannot_pass(listed):
    with pytest.raises(scanner.ScopeError, match="ruff-file-inventory-mismatch"):
        scanner.ruff_result(("a.py", "b.py"), listed, "[]", 0)


@pytest.mark.parametrize(
    "result,rc",
    [
        ("[]", 2),
        ("", 0),
        ('{"problems":[]}', 0),
        ('[{"filename":"elsewhere","code":"F401"}]', 1),
        ('[{"filename":"b.py","code":"F401"}]', 0),
    ],
)
def test_reports_cannot_invent_clean_ruff_checks(result, rc):
    with pytest.raises(scanner.ScopeError, match="ruff-diagnostics-malformed"):
        scanner.ruff_result(("a.py", "b.py"), "a.py\nb.py", result, rc)


def test_ruff_report_returns_complete_source_count_and_rule():
    got = scanner.ruff_result(
        ("a.py", "b.py"), "a.py\nb.py", '[{"filename":"b.py","code":"F401"}]', 1
    )
    assert got == {
        "status": "findings",
        "analyzed_files": 2,
        "finding_count": 1,
        "by_rule": {"F401": 1},
    }


def mypy_log(*paths: str) -> str:
    return "\n".join(
        f"LOG:  Found source: BuildSource(path={p!r}, module='other')" for p in paths
    )


def test_mypy_exact_completion_receipt_required_not_exit_only():
    assert scanner.mypy_result(("a.py", "b.py"), "", 0)["status"] == "incomplete"
    text = mypy_log("a.py") + "\nSuccess: no issues found in 2 source files\n"
    assert scanner.mypy_result(("a.py", "b.py"), text, 0)["status"] == "incomplete"
    assert scanner.mypy_result(("a.py",), text, 0)["status"] == "incomplete"
    text = mypy_log("a.py", "b.py") + "\nSuccess: no issues found in 2 source files\n"
    assert scanner.mypy_result(("a.py", "b.py"), text, 0)["status"] == "clean"


def test_mypy_counts_type_errors_but_discloses_missing_imports():
    start = mypy_log("a.py") + "\n"
    end = "\nFound 1 error in 1 file (checked 1 source file)\n"
    missing = "a.py:1: error: Missing library [import-not-found]"
    got = scanner.mypy_result(("a.py",), start + missing + end, 1)
    assert got["status"] == "incomplete"
    assert got["by_rule"] == {"import-not-found": 1}
    typed = "a.py:1: error: Incompatible return value type [return-value]"
    got = scanner.mypy_result(("a.py",), start + typed + end, 1)
    assert got["status"] == "findings"
    assert got["by_rule"] == {"return-value": 1}


def test_mypy_aborted_targets_not_promoted_to_clean_or_completed_findings():
    text = (
        mypy_log("a.py")
        + "\na.py:1: error: syntax\nFound 1 error in 1 file (errors prevented further checking)\n"
    )
    got = scanner.mypy_result(("a.py",), text, 1)
    assert got["status"] == "incomplete"
    assert got["reason"] == "mypy-early-abort"


def test_mypy_failures_and_traceback_are_not_findings():
    assert (
        scanner.mypy_result(("a.py",), "Traceback (most recent call last):\n", 1)[
            "status"
        ]
        == "scanner-error"
    )
    assert scanner.mypy_result(("a.py",), "Killed\n", -9)["status"] == "scanner-error"


def test_cli_rejects_wrong_head_before_run(tmp_path):
    root = tmp_path / "src"
    tree(root, {"a.py": "pass\n"})
    out = tmp_path / "out"
    rc = scanner.main(
        ["--root", str(root), "--head", "0" * 40, "--tool", "ruff", "--out", str(out)]
    )
    assert rc == 1
    assert (
        json.loads((out / "receipt.json").read_text())["reason"]
        == "checkout-head-mismatch"
    )
    assert not (out / "version.log").exists()


@pytest.mark.parametrize("tool", ["ruff", "mypy"])
def test_real_tool_clean_and_findings(tool, tmp_path):
    exe = os.environ.get(f"CI_SCOPE_TEST_{tool.upper()}")
    if exe is None or not Path(exe).is_file():
        pytest.skip(f"qualified {tool} executable not supplied")
    root = tmp_path / "src"
    old = tree(
        root,
        {
            "pyproject.toml": "[tool.ruff.lint]\nselect = ['E9', 'F63', 'F7', 'F82']\n",
            "novel_service/a.py": "def accepts(x: int) -> int:\n    return x\n",
        },
    )
    args = ["--root", str(root), "--tool", tool, "--executable", exe]
    if tool == "ruff":
        args += ["--profile", "correctness"]
    clean = tmp_path / "clean"
    assert scanner.main([*args, "--head", old, "--out", str(clean)]) == 0
    receipt = json.loads((clean / "receipt.json").read_text())
    assert receipt["status"] == "clean"
    file = root / "novel_service/a.py"
    file.write_text(
        "from pathlib import Path\n\ndef accepts(x: int) -> int:\n    return 'a'\n",
        encoding="utf-8",
    )
    new = commit_all(root, "findings")
    out = tmp_path / "findings"
    assert scanner.main([*args, "--head", new, "--out", str(out)]) == 0
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["status"] == "findings"
    assert next(iter(receipt["executions"].values()))["by_rule"] == {
        ("F401" if tool == "ruff" else "return-value"): 1
    }


def test_ruff_runner_refuses_incomplete_inventory_before_lint(tmp_path, monkeypatch):
    root = tmp_path / "src"
    head = tree(root, {"a.py": "pass\n", "b.py": "pass\n"})
    seen = []

    def fake_call(command, _stage, **_kwargs):
        seen.append(command)
        if "--version" in command:
            return 0, "ruff 0.17.6\n", 0.0
        assert "--show-files" in command, "refused inventory must not start linting"
        return 0, "a.py\na.py\n", 0.0

    monkeypatch.setattr(scanner, "call", fake_call)
    out = tmp_path / "out"
    assert (
        scanner.main(
            ["--root", str(root), "--head", head, "--tool", "ruff", "--out", str(out)]
        )
        == 1
    )
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["status"] == "scanner-error"
    assert receipt["reason"] == "ruff-file-inventory-mismatch"
    assert len(seen) == 2


def test_mypy_duplicate_target_receipt_and_mismatched_error_total_are_rejected():
    duplicate = (
        mypy_log("a.py", "a.py") + "\nSuccess: no issues found in 1 source file\n"
    )
    assert scanner.mypy_result(("a.py",), duplicate, 0)["status"] == "incomplete"
    mismatch = mypy_log("a.py") + (
        "\na.py:1: error: Incompatible return value type [return-value]"
        "\nFound 2 errors in 1 file (checked 1 source file)\n"
    )
    assert scanner.mypy_result(("a.py",), mismatch, 1)["status"] == "scanner-error"
