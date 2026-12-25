"""Negative controls for independently replayable Python advisory evidence."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from scripts import agent_os_ci_python_scope as scanner
from scripts.agent_os_ci_source_inventory import discover


@pytest.fixture(autouse=True)
def isolate_git(tmp_path, monkeypatch):
    home = tmp_path / "git-home"
    home.mkdir()
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2020-02-03T04:05:06Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2020-02-03T04:05:06Z")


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
        dest.write_text(body, encoding="utf-8", newline="\n")
    return commit_all(root, "fixture")


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "-A", "--", ".")
    git(root, "add", "--renormalize", "--", ".")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "-c",
        f"core.hooksPath={os.devnull}",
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
            "03_Templates/stage.py": "pass\n",  # Template is not maintained runnable code.
            "pyproject.toml": "[tool.ruff]\n",
        },
    )
    # Worktree-only files cannot contribute to the pinned source manifest.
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
    assert not (tmp_path / "staged" / "03_Templates" / "stage.py").exists()
    for item in (*selected, *cfgs):
        committed = subprocess.check_output(
            ["git", "-C", str(root), "show", f"{head}:{item.path}"]
        )
        assert (tmp_path / "staged" / item.path).read_bytes() == committed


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


def ruff_row(**changes):
    return {
        "filename": "b.py",
        "code": "F401",
        "message": "Unused import",
        "location": {"row": 1, "column": 1},
        **changes,
    }


def test_ruff_report_returns_complete_source_count_and_rule():
    got = scanner.ruff_result(
        ("a.py", "b.py"), "a.py\nb.py", json.dumps([ruff_row()]), 1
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
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["reason"] == "checkout-head-mismatch"
    assert (
        receipt["head_sha"],
        receipt["tool"],
        receipt["profile"],
        receipt["scope"],
    ) == (
        "0" * 40,
        "ruff",
        "current",
        "production",
    )
    assert not (out / "version.log").exists()


@pytest.mark.parametrize("tool", ["ruff", "mypy"])
def test_real_tool_clean_and_findings(tool, tmp_path):
    exe = native_tool(tool)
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


@pytest.mark.parametrize(
    "path",
    [
        "/absolute.py",
        "C:/drive.py",
        "pkg/../file.py",
        "folder\\file.py",
        "pkg//file.py",
        "",
        "pkg/./file.py",
    ],
)
def test_stage_rejects_invalid_inventory_paths_before_file_reads(tmp_path, path):
    from dataclasses import replace

    root = tmp_path / "src"
    head = tree(root, {"a.py": "pass\n"})
    inv = discover(root, head)
    malformed = replace(inv, files=(replace(inv.files[0], path=path),))
    with pytest.raises(scanner.ScopeError, match="unsafe-inventory-path"):
        scanner.stage_sources(root, tmp_path / "staged", malformed)


def test_stage_does_not_follow_destination_alias_outside_private_stage(tmp_path):
    root = tmp_path / "src"
    head = tree(root, {"pkg/a.py": "pass\n"})
    stage, unrelated = tmp_path / "stage", tmp_path / "unrelated"
    stage.mkdir()
    unrelated.mkdir()
    (stage / "pkg").symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(scanner.ScopeError, match="unsafe-stage-destination"):
        scanner.stage_sources(root, stage, discover(root, head))
    assert not list(unrelated.iterdir())


@pytest.mark.parametrize("kind", ["mode", "file-limit"])
def test_stage_rejects_wrong_modes_and_per_file_size(tmp_path, monkeypatch, kind):
    from dataclasses import replace

    root = tmp_path / "src"
    head = tree(root, {"a.py": "pass\n"})
    inv = discover(root, head)
    if kind == "mode":
        inv = replace(inv, files=(replace(inv.files[0], mode="120000"),))
    else:
        monkeypatch.setattr(scanner, "MAX_FILE_BYTES", 4, raising=False)
    with pytest.raises(
        scanner.ScopeError,
        match=("source-mode-invalid" if kind == "mode" else "source-file-over-budget"),
    ):
        scanner.stage_sources(root, tmp_path / "stage", inv)


def test_stage_redaction_covers_bare_stage_and_both_separators(tmp_path):
    stage = tmp_path / "stage"
    windows = str(stage).replace("/", "\\")
    raw = f"{stage}/path.py {windows}\\other.py ({stage}) {windows} {stage}-peer"
    assert scanner._redact(raw, stage, ["ruff"]) == (
        f"path.py other.py (<stage>) <stage> {stage}-peer"
    )


def test_mypy_parses_unredacted_source_then_redacts_tool_env_artifact(
    tmp_path, monkeypatch
):
    stage, output = tmp_path / "stage", tmp_path / "out"
    stage.mkdir()
    output.mkdir()
    tool_dir = tmp_path / "private-venv"
    cmd = [str(tool_dir / "bin" / "mypy")]
    root = tmp_path / "src"
    head = tree(root, {"a.py": "pass\n"})
    sources = discover(root, head).files
    original = scanner.mypy_result
    raw = mypy_log(str(stage / "a.py")) + (
        f"\nLOG: external {tool_dir}/lib/module.py, {tool_dir}\n"
        "Success: no issues found in 1 source file\n"
    )

    def fake_call(args, _stage, **kwargs):
        return 0, "mypy 2.4.1\n" if "--version" in args else raw, 0.1

    def parse(files, text, rc, **kwargs):
        assert str(stage) in text and str(tool_dir) in text
        return original(files, text, rc, **kwargs)

    monkeypatch.setattr(scanner, "call", fake_call)
    monkeypatch.setattr(scanner, "mypy_result", parse)
    receipt = scanner.run_tool(
        "mypy", cmd, "current", 90, stage, output, sources, sources
    )
    assert receipt["status"] == "clean"
    captured = (output / "mypy-000.log").read_text()
    assert "(path='a.py'" in captured
    assert "<tool-env>/lib/module.py, <tool-env>" in captured
    assert str(tool_dir) not in captured and str(stage) not in captured


def test_mypy_mixed_import_and_type_errors_are_findings_with_dependency_note():
    text = (
        mypy_log("a.py") + "\na.py:1: error: Missing dependency [import-not-found]\n"
        "a.py:2: error: Incompatible return value [return-value]\n"
        "Found 2 errors in 1 file (checked 1 source file)\n"
    )
    got = scanner.mypy_result(("a.py",), text, 1)
    assert (got["status"], got["reason"], got["finding_count"]) == (
        "findings",
        "untyped-or-missing-dependencies",
        2,
    )
    assert got["by_rule"] == {"import-not-found": 1, "return-value": 1}


@pytest.mark.parametrize(
    "constraint,expected",
    [
        (">=3.11.4, <3.13", "3.11"),
        (">=3.12.0, <=3.13.2", "3.12"),
        (">=3.10,<4", "3.10"),
        (">=3.11.4", "3.11"),
        (">=3.13,<3.12", None),
        (">=3.11,not-a-bound", None),
    ],
)
def test_target_version_accepts_supported_patch_and_upper_bound(
    tmp_path, constraint, expected
):
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nrequires-python = "{constraint}"\n'
    )
    if expected is None:
        with pytest.raises(scanner.ScopeError, match="python-version-unqualified"):
            scanner.target_version(tmp_path, "package")
    else:
        assert scanner.target_version(tmp_path, "package") == expected


def test_existing_output_and_receipt_handled_without_clobber(tmp_path, capsys):
    root, out = tmp_path / "src", tmp_path / "out"
    tree(root, {"a.py": "pass\n"})
    out.mkdir()
    args = [
        "--root",
        str(root),
        "--head",
        "0" * 40,
        "--tool",
        "ruff",
        "--out",
        str(out),
    ]
    assert scanner.main(args) == 1
    receipt = out / "receipt.json"
    raw = receipt.read_bytes()
    assert json.loads(raw)["reason"] == "checkout-head-mismatch"
    assert scanner.main(args) == 1
    assert receipt.read_bytes() == raw
    assert "receipt-already-exists" in capsys.readouterr().err


def test_running_output_budget_stops_inert_overproducing_child(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_OUTPUT", 64)
    start = time.monotonic()
    with pytest.raises(scanner.ScopeError, match="scanner-output-over-budget"):
        scanner.call(
            [
                sys.executable,
                "-c",
                "import time; print('e' * 100, flush=True); time.sleep(5)",
            ],
            tmp_path,
            timeout=3,
        )
    assert time.monotonic() - start < 2


def test_scanner_timeout_and_invalid_utf8_are_distinct(tmp_path):
    with pytest.raises(scanner.ScopeError, match="scanner-timeout"):
        scanner.call(
            [sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, timeout=0.04
        )
    with pytest.raises(scanner.ScopeError, match="scanner-output-decode-invalid"):
        scanner.call(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff')"],
            tmp_path,
            timeout=2,
        )


def test_tool_environment_clears_overrides(tmp_path, monkeypatch):
    keys = (
        "GIT_DIR",
        "LD_PRELOAD",
        "DYLD_LIBRARY_PATH",
        "LIBRARY_PATH",
        "LIBPATH",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "PYTHONPATH",
        "RUFF_CACHE_DIR",
        "UV_PROJECT",
    )
    for key in keys:
        monkeypatch.setenv(key, "unused-test-value")
    monkeypatch.setenv("PATH", str(tmp_path / "ambient-bin"))
    env = scanner._scanner_env(tmp_path, "verified-imports")
    assert not set(keys) & set(env)
    assert "ambient-bin" not in env["PATH"]
    assert env["MYPYPATH"] == "verified-imports"
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / ".isolated-config")


@pytest.mark.parametrize(
    "changes",
    [
        {"message": ""},
        {"message": None},
        {"location": None},
        {"location": {"row": -1, "column": 1}},
        {"location": {"row": True, "column": 1}},
        {"location": {"row": 1, "column": "2"}},
        {"end_location": {"row": 0, "column": 1}},
        {"filename": []},
        {"code": 17},
        {"code": " "},
    ],
)
def test_ruff_refuses_malformed_message_and_coordinates(changes):
    with pytest.raises(scanner.ScopeError, match="ruff-diagnostics-malformed"):
        scanner.ruff_result(("b.py",), "b.py", json.dumps([ruff_row(**changes)]), 1)


def native_tool(tool):
    exe = os.environ.get(f"CI_SCOPE_TEST_{tool.upper()}")
    if exe is None:
        exe = shutil.which(tool)
    if exe is None or not Path(exe).is_file():
        pytest.skip(f"qualified {tool} executable not supplied")
    version = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, check=False
    )
    if version.returncode or version.stdout.split()[:2] != [
        tool,
        scanner.VERSIONS[tool],
    ]:
        pytest.skip(f"approved {tool} version not installed")
    return str(Path(exe).resolve())



@pytest.mark.parametrize("tool", ["ruff", "mypy"])
def test_native_tool_uses_pinned_ci_installation_without_override(
    tmp_path, monkeypatch, tool
):
    monkeypatch.delenv(f"CI_SCOPE_TEST_{tool.upper()}", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    exe = tmp_path / tool
    exe.touch(mode=0o700)

    def version(args, **kwargs):
        assert args == [str(exe), "--version"]
        return subprocess.CompletedProcess(
            args, 0, stdout=f"{tool} {scanner.VERSIONS[tool]}\n"
        )

    monkeypatch.setattr(subprocess, "run", version)
    try:
        selected = native_tool(tool)
    except pytest.skip.Exception:
        pytest.fail("native contract checks must run when CI has the pinned tools")
    assert selected == str(exe.resolve())


@pytest.mark.parametrize(
    "body,status,rule,reason,exit_code",
    [
        ("def result() -> int:\n    return 1\n", "clean", None, None, 0),
        (
            "def result() -> int:\n    return 'bad'\n",
            "findings",
            "return-value",
            None,
            0,
        ),
        (
            "import dependency_not_present_scope_fixture_1baec\n",
            "incomplete",
            "import-not-found",
            "untyped-or-missing-dependencies",
            1,
        ),
        ("this is not valid Python.\n", "incomplete", "syntax", "mypy-early-abort", 1),
    ],
)
def test_native_mypy_241_output_contract(
    tmp_path, body, status, rule, reason, exit_code
):
    exe = native_tool("mypy")
    root, out = tmp_path / "src", tmp_path / "out"
    head = tree(root, {"a.py": body})
    assert (
        scanner.main(
            [
                "--root",
                str(root),
                "--head",
                head,
                "--tool",
                "mypy",
                "--out",
                str(out),
                "--executable",
                exe,
            ],
        )
        == exit_code
    )
    receipt = json.loads((out / "receipt.json").read_text())
    unit = receipt["executions"]["(root)"]
    assert receipt["status"] == unit["status"] == status, unit
    assert unit.get("reason") == reason
    assert unit["by_rule"] == ({rule: 2 if rule == "syntax" else 1} if rule else {})
    if rule == "syntax":
        assert unit["exit_code"] == 2 and unit["analyzed_files"] is None
    assert unit["target_receipts"] == 1
    assert str(out) not in (out / "mypy-000.log").read_text()


def test_safe_nested_ruff_extend_and_path_settings_use_only_staged_tree(tmp_path):
    root = tmp_path / "src"
    head = tree(
        root,
        {
            "a.py": "pass\n",
            "sub/worker.py": "pass\n",
            "pyproject.toml": '[tool.ruff]\nsrc = [".", "sub/**/*.py"]\n'
            'cache-dir = ".cache/ruff"\n'
            '[tool.ruff.lint.per-file-ignores]\n"!sub/worker.py" = ["F401"]\n',
            "sub/ruff.toml": 'extend = "../pyproject.toml"\n'
            'namespace-packages = ["."]\n'
            '[analyze.include-dependencies]\n"worker.py" = ["data/*.yaml"]\n',
        },
    )
    stage = tmp_path / "stage"
    src, cfg = scanner.stage_sources(root, stage, discover(root, head))
    assert [s.path for s in src] == ["a.py", "sub/worker.py"]
    for s in (*src, *cfg):
        assert (stage / s.path).read_bytes() == (root / s.path).read_bytes()


@pytest.mark.parametrize(
    "cfg",
    [
        'cache-dir = "/outside"',
        'src = ["../outside"]',
        'namespace-packages = ["C:/outside"]',
        'exclude = ["x/{..,inside}/bad.py"]',
        'extend-include = ["$OTHER"]',
        '[format]\nexclude=["~/outside"]',
        '[analyze]\nexclude=["/outside"]',
        '[lint]\nexclude=["/outside"]',
        '[per-file-target-version]\n"../outside.py" = "py311"',
        '[lint.per-file-ignores]\n"!../outside.py" = ["F401"]',
        '[lint.extend-per-file-ignores]\n"/outside.py" = ["F401"]',
        '[analyze.include-dependencies]\n"a.py" = ["/outside.yml"]',
        '[analyze.include-dependencies]\n"/outside.py" = ["local.yml"]',
        "[lint.flake8-bandit]\nhardcoded-tmp-directory = [99]",
    ],
)
def test_pinned_ruff_config_path_key_matrix(tmp_path, cfg):
    root = tmp_path / "src"
    head = tree(root, {"a.py": "pass\n", "ruff.toml": cfg + "\n"})
    with pytest.raises(scanner.ScopeError, match="unbound-ruff-config"):
        scanner.stage_sources(root, tmp_path / "stage", discover(root, head))


def test_extend_cycle_rejected_before_scanner(tmp_path):
    root = tmp_path / "src"
    head = tree(
        root,
        {
            "a.py": "pass\n",
            "ruff.toml": 'extend = ".ruff.toml"\n',
            ".ruff.toml": 'extend = "ruff.toml"\n',
        },
    )
    with pytest.raises(scanner.ScopeError, match="ruff-config-extend-cycle"):
        scanner.stage_sources(root, tmp_path / "stage", discover(root, head))


def test_resource_unavailable_is_portable_and_internal_error_gets_refusal(
    tmp_path, monkeypatch
):
    root, out = tmp_path / "src", tmp_path / "out"
    head = tree(root, {"a.py": "pass\n"})
    monkeypatch.setattr(scanner, "resource", None)

    def crashed(*args):
        raise RuntimeError("absolute internal path must not leak")

    monkeypatch.setattr(scanner, "run_tool", crashed)
    assert (
        scanner.main(
            ["--root", str(root), "--head", head, "--tool", "ruff", "--out", str(out)]
        )
        == 1
    )
    receipt = json.loads((out / "receipt.json").read_text())
    assert (receipt["status"], receipt["reason"]) == (
        "scanner-error",
        "scanner-internal-error: RuntimeError",
    )
    assert receipt["max_child_rss"] is None and receipt["max_child_rss_units"] is None
    assert "absolute internal path" not in (out / "receipt.json").read_text()


def test_ruff_clean_and_deterministic_rule_order():
    files = ("a.py", "b.py")
    assert scanner.ruff_result(files, "./b.py\n./a.py\n", "[]", 0) == {
        "status": "clean",
        "analyzed_files": 2,
        "finding_count": 0,
        "by_rule": {},
    }
    rows = [ruff_row(code="RUF001"), ruff_row(filename="a.py", code="B006"), ruff_row()]
    first = scanner.ruff_result(files, "./b.py\na.py", json.dumps(rows), 1)
    second = scanner.ruff_result(files, "a.py\nb.py", json.dumps(rows[::-1]), 1)
    assert first == second
    assert list(first["by_rule"]) == ["B006", "F401", "RUF001"]


def test_mypy_target_receipts_with_spaces_and_escaped_quotes():
    paths = ("pkg with space/example.py", "pkg/worker's.py", 'pkg/double"quote.py')
    text = mypy_log(*paths) + "\nSuccess: no issues found in 3 source files\n"
    assert scanner.mypy_result(paths, text, 0)["analyzed_files"] == 3


@pytest.mark.parametrize(
    "text,rc,reason",
    [
        ("INTERNAL ERROR: fixture\n", 2, "mypy-runtime-error"),
        ("Reported an unrecognized startup failure\n", 2, "mypy-unexpected-exit"),
    ],
)
def test_mypy_runtime_errors_and_unqualified_exit2(text, rc, reason):
    got = scanner.mypy_result(("a.py",), text, rc)
    assert (got["status"], got["reason"], got["analyzed_files"]) == (
        "scanner-error",
        reason,
        None,
    )


@pytest.mark.parametrize("config", [None, "", "deleted"])
def test_missing_empty_or_deleted_ruff_config(tmp_path, config):
    root = tmp_path / "src"
    files = {"mod.py": "pass\n"}
    if config is not None:
        files["ruff.toml"] = ""
    head = tree(root, files)
    if config == "deleted":
        (root / "ruff.toml").unlink()
        with pytest.raises(scanner.ScopeError, match="unavailable-source"):
            scanner.stage_sources(root, tmp_path / "stage", discover(root, head))
    else:
        srcs, configs = scanner.stage_sources(
            root, tmp_path / "stage", discover(root, head)
        )
        assert [s.path for s in srcs] == ["mod.py"]
        assert [c.path for c in configs] == ([] if config is None else ["ruff.toml"])


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("no-sources", "source-count-invalid-or-over-budget"),
        ("total-limit", "source-bytes-over-budget"),
        ("count-limit", "source-count-invalid-or-over-budget"),
    ],
)
def test_source_limits_are_explicit(tmp_path, monkeypatch, mode, reason):
    root = tmp_path / "src"
    files = (
        {"README.md": "note\n"}
        if mode == "no-sources"
        else {"a.py": "pass\n", "b.py": "pass\n"}
    )
    head = tree(root, files)
    if mode == "total-limit":
        monkeypatch.setattr(scanner, "MAX_SOURCE_BYTES", 6)
    elif mode == "count-limit":
        monkeypatch.setattr(scanner, "MAX_INPUT_FILES", 1)
    with pytest.raises(scanner.ScopeError, match=reason):
        scanner.stage_sources(root, tmp_path / "stage", discover(root, head))


def test_mypy_grouping_identity_and_order(tmp_path):
    root = tmp_path / "src"
    files = {
        name: "pass\n"
        for name in (
            "z.py",
            "scripts/one/x.py",
            "src/project/a.py",
            "novel/demo.py",
            "08_Tooling/component/src/package/core.py",
            "08_Tooling/component/test_b.py",
        )
    }
    inv = discover(root, tree(root, files))
    groups = scanner.mypy_units(inv.files)
    assert list(groups) == ["(root)", "08_Tooling/component", "novel", "scripts", "src"]
    assert groups["08_Tooling/component"] == (
        "08_Tooling/component/src/package/core.py",
        "08_Tooling/component/test_b.py",
    )
    assert groups == scanner.mypy_units(inv.files[::-1])


@pytest.mark.parametrize("kind", ["nonempty", "file"])
def test_other_output_failures_do_not_overwrite(tmp_path, capsys, kind):
    root, out = tmp_path / "src", tmp_path / "out"
    head = tree(root, {"a.py": "pass\n"})
    if kind == "nonempty":
        out.mkdir()
        prior = out / "version.log"
    else:
        prior = out
    prior.write_text("preserve")
    assert (
        scanner.main(
            ["--root", str(root), "--head", head, "--tool", "ruff", "--out", str(out)]
        )
        == 1
    )
    assert "scanner-error" in capsys.readouterr().err
    assert prior.read_text() == "preserve"
    assert not (out / "receipt.json").exists()


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("version", "scanner-version-or-startup-unqualified"),
        ("head-change", "checkout-head-changed"),
        ("scope", "no-eligible-sources"),
    ],
)
def test_real_git_cli_verifies_version_scope_and_post_run_head(
    tmp_path, monkeypatch, failure, reason
):
    root, out = tmp_path / "src", tmp_path / "out"
    head = tree(root, {"a.py": "pass\n"})
    calls = []

    def tool(cmd, stage, **kw):
        calls.append(cmd)
        if "--version" in cmd:
            return 0, "ruff 0.17.60\n" if failure == "version" else "ruff 0.17.6\n", 0
        if "--show-files" in cmd:
            return 0, f"{stage}/a.py\n", 0
        (root / "a.py").write_text("value = 17\n")
        commit_all(root, "new head while scanning the pinned stage")
        return 0, "[]", 0

    monkeypatch.setattr(scanner, "call", tool)
    assert (
        scanner.main(
            [
                "--root",
                str(root),
                "--head",
                head,
                "--tool",
                "ruff",
                "--scope",
                "test" if failure == "scope" else "production",
                "--out",
                str(out),
            ]
        )
        == 1
    )
    receipt = json.loads((out / "receipt.json").read_text())
    assert (receipt["status"], receipt["reason"], receipt["head_sha"]) == (
        "scanner-error",
        reason,
        head,
    )
    assert len(calls) == {"version": 1, "head-change": 3, "scope": 0}[failure]


def test_ruff_capture_redacts_json_before_persisting_but_after_attribution(
    tmp_path, monkeypatch
):
    root, stage, output, external = [
        tmp_path / s for s in ("repo", "stage", "out", "tool-env")
    ]
    head = tree(root, {"b.py": "pass\n"})
    stage.mkdir()
    output.mkdir()
    files = discover(root, head).files
    raw = ruff_row(
        filename=str(stage / "b.py"),
        message=f"stage is {stage}; executable {external}/lib",
    )

    def tool(cmd, _stage, **opts):
        if "--version" in cmd:
            return 0, "ruff 0.17.6\n", 0
        if "--show-files" in cmd:
            return 0, str(stage).replace("/", "\\") + "\\b.py\n", 0
        return 1, json.dumps([raw]), 0

    monkeypatch.setattr(scanner, "call", tool)
    report = scanner.run_tool(
        "ruff", [str(external / "ruff")], "current", 1, stage, output, files, files
    )
    written = json.loads((output / "findings.json").read_text())[0]
    assert report["status"] == "findings"
    assert written["filename"] == "b.py"
    assert written["message"] == "stage is <stage>; executable <tool-env>/lib"


@pytest.mark.parametrize(
    "observed,complete",
    [
        (("nested/b.py", "./a.py"), True),
        ((), False),
        (("a.py",), False),
        (("a.py", "outside.py"), False),
        (("a.py", "nested/b.py", "nested/b.py"), False),
    ],
)
def test_baselines_reconcile_same_roster_with_tool_specific_status(observed, complete):
    files = ("a.py", "nested/b.py")
    listed = "\n".join(observed)
    mypy = mypy_log(*observed) + "\nSuccess: no issues found in 2 source files\n"
    receipt = scanner.mypy_result(files, mypy, 0)
    if complete:
        assert scanner.ruff_result(files, listed, "[]", 0)["analyzed_files"] == 2
        assert (receipt["status"], receipt["analyzed_files"]) == ("clean", 2)
    else:
        with pytest.raises(scanner.ScopeError, match="ruff-file-inventory-mismatch"):
            scanner.ruff_result(files, listed, "[]", 0)
        assert (receipt["status"], receipt["analyzed_files"], receipt["reason"]) == (
            "incomplete",
            None,
            "mypy-target-receipt-incomplete",
        )
