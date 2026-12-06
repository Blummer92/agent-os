"""Controls for the pilot runner and its non-gating workflow contract."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import agent_os_ci_python_quality as quality

WORKFLOW = (
    Path(__file__).resolve().parents[1] / ".github/workflows/agent-os-validation.yml"
)
HEAD = "a" * 40


@pytest.mark.parametrize(
    "tool,code,diagnostics,status",
    [
        ("black", 0, "1 file would be left unchanged.", "clean"),
        ("black", 1, "would reformat one.py\n1 file would be reformatted.", "findings"),
        ("black", 1, "No module named black.__main__", "scanner-error"),
        ("black", 123, "would reformat one.py", "scanner-error"),
        ("mypy", 0, "Success: no issues found in 1 source file", "clean"),
        (
            "mypy",
            1,
            "one.py:1: error: Type mismatch\nFound 1 error in 1 file (checked 1 source file)",
            "findings",
        ),
        ("mypy", 1, "Traceback (most recent call last):", "scanner-error"),
        ("mypy", 2, "one.py:1: error: invalid syntax", "scanner-error"),
        ("vulture", 0, "", "clean"),
        ("vulture", 3, "one.py:1: unused import 'os' (90% confidence)", "findings"),
        ("vulture", 3, "", "scanner-error"),
        ("vulture", 1, "Invalid input", "scanner-error"),
    ],
)
def test_exit_classification(tool, code, diagnostics, status, monkeypatch):
    monkeypatch.setattr(quality.importlib.metadata, "version", lambda _: "1.0")
    monkeypatch.setenv("MYPYPATH", "/outside/analysis/scope")

    def scan(cmd, *, stdout, env, **kwargs):
        assert cmd[1:6] == ["-P", "-s", "-B", "-m", tool]
        assert cmd[-3:] == [quality.CONFIG, "--", "one.py"]
        assert "MYPYPATH" not in env
        assert env["LC_ALL"] == "C" and env["PYTHONHASHSEED"] == "0"
        stdout.write(diagnostics.encode())
        return subprocess.CompletedProcess(cmd, code)

    monkeypatch.setattr(quality.subprocess, "run", scan)
    result = quality.run_check(tool, "1.0", ["one.py"])
    assert (result["status"], result["version"], result["exit_code"]) == (
        status,
        "1.0",
        code,
    )
    assert result["diagnostics"] == diagnostics
    assert result["reason_code"] == (
        "scanner-exit-unexpected" if status == "scanner-error" else None
    )


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("missing", "dependency-missing"),
        ("wrong-version", "dependency-version-mismatch"),
        ("timeout", "scanner-timeout"),
        ("launch", "scanner-launch-failed"),
        ("oversize", "scanner-output-too-large"),
    ],
)
def test_scanner_faults_are_not_findings(mode, reason, monkeypatch):
    def version(name):
        if mode == "missing":
            raise quality.importlib.metadata.PackageNotFoundError(name)
        return "2.0" if mode == "wrong-version" else "1.0"

    def scan(cmd, *, stdout, **kwargs):
        assert mode not in {"missing", "wrong-version"}
        if mode == "timeout":
            raise subprocess.TimeoutExpired(cmd, 60)
        if mode == "launch":
            raise OSError("launch failed")
        stdout.write(b"x" * (quality.MAX_LOG_BYTES + 1))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(quality.importlib.metadata, "version", version)
    monkeypatch.setattr(quality.subprocess, "run", scan)
    result = quality.run_check("black", "1.0", ["one.py"])
    assert (result["status"], result["reason_code"]) == ("scanner-error", reason)
    assert result["diagnostics"] == (
        "x" * quality.MAX_LOG_BYTES if mode == "oversize" else ""
    )
    assert result["diagnostics_truncated"] is (mode == "oversize")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    package = tmp_path / quality.SCOPE
    package.mkdir(parents=True)
    (package / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    (package / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    config = tmp_path / quality.CONFIG
    config.parent.mkdir()
    config.write_text("[tool.black]\n[tool.mypy]\n[tool.vulture]\n", encoding="utf-8")
    (tmp_path / quality.REQUIREMENTS).write_text(
        "black==1\nmypy==2\nvulture==3\n", encoding="utf-8"
    )
    subprocess.run(
        [
            "git",
            "add",
            "--",
            str(package / "tracked.py"),
            quality.CONFIG,
            quality.REQUIREMENTS,
        ],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return (
        tmp_path,
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    )


@pytest.mark.parametrize(
    "status,exit_code", [("clean", 0), ("findings", 0), ("scanner-error", 1)]
)
def test_cli_binds_evidence_and_runs_all_scanners(
    checkout, monkeypatch, status, exit_code
):
    root, head = checkout
    expected = f"{quality.SCOPE}/tracked.py"
    seen = []

    def scanner(tool, version, sources, **kwargs):
        assert sources == [expected]
        seen.append((tool, version))
        return {"status": status if tool == "black" else "clean"}

    monkeypatch.setattr(quality, "run_check", scanner)
    out = root / "out"
    monkeypatch.setattr(
        "sys.argv",
        [
            "quality",
            "--head",
            head,
            "--run-id",
            "23",
            "--attempt",
            "2",
            "--output",
            str(out),
        ],
    )
    assert quality.main() == exit_code
    result = json.loads((out / "python-quality.json").read_bytes())
    assert seen == [("black", "1"), ("mypy", "2"), ("vulture", "3")]
    assert (result["head_sha"], result["run_id"], result["attempt"]) == (head, 23, 2)
    assert (result["sources"], result["status"]) == ([expected], status)


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("wrong-head", "invalid-checkout"),
        ("removed-source", "scope-missing-or-invalid"),
        ("dirty-input", "checkout-inputs-changed"),
        ("bad-pins", "tool-config-invalid"),
    ],
)
def test_invalid_inputs_cannot_produce_a_clean_report(
    checkout, monkeypatch, mode, reason
):
    root, head = checkout
    if mode == "removed-source":
        (root / quality.SCOPE / "tracked.py").unlink()
    if mode == "dirty-input":
        (root / quality.SCOPE / "tracked.py").write_text(
            "changed = True", encoding="utf-8"
        )
    if mode == "bad-pins":
        (root / quality.REQUIREMENTS).write_text("black>=1", encoding="utf-8")
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=QA",
                "-c",
                "user.email=qa@example.invalid",
                "-c",
                "core.hooksPath=/dev/null",
                "commit",
                "-qam",
                "bad config",
            ],
            check=True,
        )
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()

    def unexpected_scan(*args):
        pytest.fail("scanner ran before inputs were verified")

    monkeypatch.setattr(quality, "run_check", unexpected_scan)
    result = quality.build_report(HEAD if mode == "wrong-head" else head, 23, 2)
    assert (result["status"], result["reason_code"], result["tools"]) == (
        "scanner-error",
        reason,
        {},
    )


def test_workflow_keeps_quality_advisory_and_publishes_receipt():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    pilot = jobs["python-quality-advisory"]
    assert pilot["permissions"] == {"contents": "read"}
    assert pilot["steps"][0]["with"] == {
        "ref": "${{ env.QUALITY_HEAD }}",
        "persist-credentials": False,
    }
    assert (
        "github.event.pull_request.head.repo.full_name == github.repository"
        in pilot["if"]
    )
    assert (
        "github.event.pull_request.user.login == github.repository_owner" in pilot["if"]
    )
    assert "github.actor == github.repository_owner" in pilot["if"]
    assert "python-quality-advisory" not in jobs["aggregate-gate"]["needs"]
    assert all("continue-on-error" not in step for step in pilot["steps"])
    upload = pilot["steps"][-1]
    assert upload["if"] == "${{ !cancelled() }}"
    assert upload["with"]["name"] == "python-quality-advisory-${{ github.run_attempt }}"
    assert (
        upload["with"]["path"]
        == "${{ runner.temp }}/python-quality/python-quality.json"
    )
    assert upload["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize(
    "tool,code,diagnostics",
    [
        ("black", 0, ""),
        ("black", 1, "would reformat other.py\n1 file would be reformatted."),
        ("black", 1, "would reformat one.py\n2 files would be reformatted."),
        ("mypy", 0, ""),
        (
            "mypy",
            1,
            "other.py:1: error: mismatch\nFound 1 error in 1 file (checked 1 source file)",
        ),
        (
            "mypy",
            1,
            "one.py:1: error: mismatch\nFound 2 errors in 1 file (checked 1 source file)",
        ),
        (
            "mypy",
            1,
            "C:\\private\\one.py:1: error: mismatch\nFound 1 error in 1 file (checked 1 source file)",
        ),
        ("vulture", -9, ""),
    ],
)
def test_incomplete_or_out_of_scope_output_is_not_a_finding(
    tool, code, diagnostics, monkeypatch
):
    monkeypatch.setattr(quality.importlib.metadata, "version", lambda _: "1")

    def scan(cmd, *, stdout, **kwargs):
        stdout.write(diagnostics.encode())
        return subprocess.CompletedProcess(cmd, code)

    monkeypatch.setattr(quality.subprocess, "run", scan)
    result = quality.run_check(tool, "1", ["one.py"])
    assert result["status"] == "scanner-error"
    assert result["finding_count"] is None


def test_pilot_rechecks_checkout_after_tools_run(checkout, monkeypatch):
    root, head = checkout

    def scan(*args, **kwargs):
        (root / quality.SCOPE / "tracked.py").write_text("x = 2\n", encoding="utf-8")
        return {"status": "clean"}

    monkeypatch.setattr(quality, "run_check", scan)
    result = quality.build_report(head, 23, 2)
    assert (result["status"], result["reason_code"], result["tools"]) == (
        "scanner-error",
        "checkout-inputs-changed",
        {},
    )


def test_oversized_report_keeps_bounded_evidence(monkeypatch):
    monkeypatch.setattr(quality.importlib.metadata, "version", lambda _: "1")
    monkeypatch.setattr(quality, "MAX_LOG_BYTES", 12)

    def scan(cmd, *, stdout, **kwargs):
        stdout.write(b"0123456789abcdefghij")
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(quality.subprocess, "run", scan)
    result = quality.run_check("black", "1", ["one.py"])
    assert result["status"] == "scanner-error"
    assert result["diagnostics"] == "0123456789ab"
    assert result["diagnostics_truncated"] is True


def test_existing_report_is_refused_before_scanning(checkout, monkeypatch):
    root, head = checkout
    out = root / "out"
    out.mkdir()
    report_path = out / "python-quality.json"
    report_path.write_text("already here")
    monkeypatch.setattr(
        quality, "build_report", lambda *a, **kw: pytest.fail("scanner started")
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "quality",
            "--head",
            head,
            "--run-id",
            "23",
            "--attempt",
            "2",
            "--output",
            str(out),
        ],
    )
    with pytest.raises(SystemExit) as failure:
        quality.main()
    assert failure.value.code == 2
    assert report_path.read_text() == "already here"


@pytest.mark.parametrize(
    "kind", ["source-scope", "symlink-output", "expanded-in-checkout"]
)
def test_unsafe_report_destinations_do_not_start_scan(checkout, monkeypatch, kind):
    root, head = checkout
    out, extra = root / quality.SCOPE / "out", []
    if kind == "symlink-output":
        (root / "real").mkdir()
        out = root / "link"
        out.symlink_to(root / "real", target_is_directory=True)
    if kind == "expanded-in-checkout":
        out, extra = root / "ci-out", ["--vulture-profile", "production"]
    monkeypatch.setattr(
        quality, "build_report", lambda *a, **kw: pytest.fail("scanner started")
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "quality",
            "--head",
            head,
            "--run-id",
            "23",
            "--attempt",
            "2",
            "--output",
            str(out),
            *extra,
        ],
    )
    with pytest.raises(SystemExit) as failure:
        quality.main()
    assert failure.value.code == 2
    assert not (out / "python-quality.json").exists()


def test_report_publish_rejects_late_concurrent_writer(checkout, monkeypatch):
    root, head = checkout
    out = root / "out"

    def scan(*args, **kwargs):
        (out / "python-quality.json").write_text("late existing report")
        return {"status": "clean", "tools": {}}

    monkeypatch.setattr(quality, "build_report", scan)
    monkeypatch.setattr(
        "sys.argv",
        [
            "quality",
            "--head",
            head,
            "--run-id",
            "23",
            "--attempt",
            "2",
            "--output",
            str(out),
        ],
    )
    with pytest.raises(SystemExit) as failure:
        quality.main()
    assert failure.value.code == 2
    assert list(out.iterdir()) == [out / "python-quality.json"]
    assert (out / "python-quality.json").read_text() == "late existing report"


@pytest.mark.parametrize(
    "line",
    [
        "# comment",
        "black>=1",
        "black==1 # comment",
        "black[a]==1",
        "black==1; python_version > '3'",
        "BLACK==1",
        "black===1",
        "black==",
    ],
)
def test_requirement_parser_refuses_non_exact_or_duplicate_pins(line):
    with pytest.raises(ValueError, match="scanner-pin"):
        quality._pins(f"  black==1  \n{line}\n".encode())
    assert quality._pins(b" \n black==1.2.3 \n  mypy==2.4.1\n") == {
        "black": "1.2.3",
        "mypy": "2.4.1",
    }


@pytest.mark.parametrize("path", [quality.CONFIG, quality.REQUIREMENTS])
def test_committed_symlink_inputs_fail_before_scanning(checkout, monkeypatch, path):
    root, _ = checkout
    real = root / path
    elsewhere = real.with_suffix(".original")
    real.rename(elsewhere)
    real.symlink_to(elsewhere.name)
    subprocess.run(["git", "add", "--", path], check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "invalid tracked input",
        ],
        check=True,
    )
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(
        quality, "run_check", lambda *a, **kw: pytest.fail("scanner started")
    )
    report = quality.build_report(head, 1, 1)
    assert report["reason_code"] == "tool-config-invalid"
    assert report["tools"] == {}


def test_explicit_resolved_root_and_git_environment(checkout, monkeypatch):
    root, head = checkout
    monkeypatch.chdir(root.parent)
    monkeypatch.setenv("GIT_DIR", str(root.parent / "unrelated"))
    calls = []

    def scan(tool, version, sources, *, root, timeout):
        assert root.is_absolute()
        assert sources == [f"{quality.SCOPE}/tracked.py"]
        assert timeout <= quality.MAX_TOOL_SECONDS
        calls.append(tool)
        return {"status": "clean", "finding_count": 0}

    monkeypatch.setattr(quality, "run_check", scan)
    result = quality.build_report(head, 1, 1, root=root / ".")
    assert calls == ["black", "mypy", "vulture"]
    assert result["status"] == "clean"
    assert all(
        len(result[field]) == 64
        for field in (
            "manifest_sha256",
            "config_sha256",
            "requirements_sha256",
        )
    )
    assert len(result["tree_sha"]) == 40
    assert "no merge or deletion authority" in result["limitations"]
    assert result["elapsed_seconds"] >= 0


def test_shared_total_deadline_stops_later_scans(checkout, monkeypatch):
    from types import SimpleNamespace

    _, head = checkout
    clock = SimpleNamespace(seconds=0, monotonic=lambda: clock.seconds)
    monkeypatch.setattr(quality, "time", clock)
    monkeypatch.setattr(quality, "TOTAL_SECONDS", 2)
    called = []

    def scan(tool, *args, timeout, **kwargs):
        called.append(tool)
        assert timeout == 2
        clock.seconds = 3
        return {"status": "clean", "finding_count": 0}

    monkeypatch.setattr(quality, "run_check", scan)
    report = quality.build_report(head, 1, 1)
    assert called == ["black"]
    assert report["status"] == "scanner-error"
    assert report["reason_code"] == "scanner-total-timeout"
    assert report["tools"]["mypy"]["reason_code"] == "scanner-total-timeout"
    assert report["tools"]["vulture"]["finding_count"] is None


def test_incomplete_json_is_not_published(tmp_path, monkeypatch):
    def corrupt(_report, handle, **kwargs):
        handle.write("{")
        raise ValueError("serialization interrupted")

    monkeypatch.setattr(quality.json, "dump", corrupt)
    with pytest.raises(ValueError, match="interrupted"):
        quality._publish_report(tmp_path / "python-quality.json", {})
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "tool,version,bad,rc",
    [
        ("black", "26.10.0", "x=2\n", 1),
        ("mypy", "2.4.1", "def counted() -> int:\n    return 'wrong'\n", 1),
        ("vulture", "2.16", "import os\n", 3),
    ],
)
def test_native_pins_confirm_clean_and_attributed_finding(
    tmp_path, tool, version, bad, rc
):
    try:
        observed = quality.importlib.metadata.version(tool)
    except quality.importlib.metadata.PackageNotFoundError:
        pytest.skip(f"{tool} {version} unavailable")
    if observed != version:
        pytest.skip(f"{tool} {version} unavailable, observed {observed}")
    config = tmp_path / quality.CONFIG
    config.parent.mkdir()
    config.write_bytes((WORKFLOW.parents[2] / quality.CONFIG).read_bytes())
    source = tmp_path / "change.py"
    source.write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("y = 2\n", encoding="utf-8")
    clean = quality.run_check(tool, version, ["change.py", "other.py"], root=tmp_path)
    assert (clean["status"], clean["exit_code"], clean["finding_count"]) == (
        "clean",
        0,
        0,
    )
    source.write_text(bad, encoding="utf-8")
    findings = quality.run_check(
        tool, version, ["change.py", "other.py"], root=tmp_path
    )
    assert (findings["status"], findings["exit_code"], findings["finding_count"]) == (
        "findings",
        rc,
        1,
    ), findings["diagnostics"]
