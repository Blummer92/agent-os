"""Unit contracts for committed-source selection (no scanner dependency)."""
from dataclasses import replace
from pathlib import Path
import re
import subprocess

import pytest

from scripts import agent_os_static_scan_scope as scope
from scripts.agent_os_ci_source_inventory import discover
from tests.test_static_scan_profiles import repository


def test_relative_root_is_resolved_and_selected_names_are_posix(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    head = repository(root, {"src/with space.py": "pass\n"})
    monkeypatch.chdir(tmp_path)
    assert scope.tracked_python(Path("repo"), head, "production")[0] == ["src/with space.py"]


def test_profile_is_bound_without_content_change(tmp_path):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    first = scope.tracked_python(tmp_path, head, "production")[1]
    second = scope.tracked_python(tmp_path, head, "production-with-tests")[1]
    assert first != second


def test_executable_mode_is_bound_without_content_change(tmp_path):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    first = scope.tracked_python(tmp_path, head, "production")[1]
    (tmp_path / "src/demo.py").chmod(0o755)
    subprocess.run(["git", "-C", str(tmp_path), "update-index", "--chmod=+x", "src/demo.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Q", "-c",
                    "user.email=q@example.invalid", "commit", "-qm", "mode"], check=True)
    new_head = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()
    assert discover(tmp_path, new_head).files[0].blob == discover(tmp_path, head).files[0].blob
    assert first != scope.tracked_python(tmp_path, new_head, "production")[1]


def test_formats_and_shared_inventory_classification_are_explicit(tmp_path):
    names = ["src/demo.py", "src/demo.pyi", "src/main.pyw", "src/ext.pyx", "src/ext.pxd",
             "src/UPPER.PY", "src/test.py", "src/tests.py", "src/Test_Mixed.py",
             "src/test_unit.py", "e2e/run.py", "testing/probe.py", "tests/fixtures/data.py"]
    head = repository(tmp_path, {name: "pass\n" for name in names})
    counts = {}
    files, digest = scope.tracked_python(tmp_path, head, "production", skipped_counts=counts)
    assert files == sorted(["src/demo.py", "src/test.py", "src/tests.py", "src/Test_Mixed.py", "testing/probe.py"])
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert counts == {"cython-unsupported": 2, "fixture-path": 1, "outside-profile": 2, "python-suffix-unsupported": 3}
    assert sum(counts.values()) + len(files) == len(names)
    assert scope.is_test_path("testing/probe.py") and not scope.is_test_path("e2e/run.py")
    assert not scope.is_test_path("")
    assert scope.tracked_python(tmp_path, head, "production-with-tests")[0] == sorted(files + ["src/test_unit.py", "e2e/run.py"])


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("path", "src//demo.py", "unsafe-python-path"),
        ("path", "src/./demo.py", "unsafe-python-path"),
        ("path", "src/../demo.py", "unsafe-python-path"),
        ("path", "src/demo.py/", "unsafe-python-path"),
        ("path", "src/a\u0085.py", "unsafe-python-path"),
        ("path", "src/a\\demo.py", "unsafe-python-path"),
        ("path", False, "invalid-source-inventory-entry"),
        ("blob", "A" * 40, "invalid-source-inventory-entry"),
        ("blob", 12, "invalid-source-inventory-entry"),
        ("size", False, "invalid-source-inventory-entry"),
        ("component", [], "invalid-source-inventory-entry"),
        ("reason", None, "invalid-source-inventory-entry"),
        ("mode", "100664", "invalid-source-inventory-entry"),
        ("language", "javascript", "inconsistent-python-inventory"),
        ("profile", "review", "inconsistent-python-inventory"),
    ],
)
def test_malformed_inventory_rows_fail_before_scanning(tmp_path, monkeypatch, field, value, reason):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    inv = discover(tmp_path, head)
    monkeypatch.setattr(scope, "discover", lambda *args: replace(inv, files=(replace(inv.files[0], **{field: value}),)))
    with pytest.raises(ValueError, match=reason):
        scope.tracked_python(tmp_path, head, "production")


@pytest.mark.parametrize("case_change", [False, True])
def test_duplicate_or_case_fold_collision_refuses(tmp_path, monkeypatch, case_change):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    inv = discover(tmp_path, head)
    second = replace(inv.files[0], path="src/Demo.py" if case_change else "src/demo.py")
    monkeypatch.setattr(scope, "discover", lambda *args: replace(inv, files=(*inv.files, second)))
    with pytest.raises(ValueError, match="duplicate-or-casefold-path"):
        scope.tracked_python(tmp_path, head, "production")


@pytest.mark.parametrize("field", ["HEAD", "--show-toplevel"])
def test_post_read_identity_checks_reject_drift(tmp_path, monkeypatch, field):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    original = subprocess.check_output
    counts = {"HEAD": 0, "--show-toplevel": 0}
    def result(args, **kwargs):
        if args[-1] in counts:
            counts[args[-1]] += 1
            if args[-1] == field and counts[field] == 2:
                return (b"f" * 40 if field == "HEAD" else b"/different/root") + b"\n"
        return original(args, **kwargs)
    monkeypatch.setattr(scope.subprocess, "check_output", result)
    with pytest.raises(ValueError, match="checkout-(head|root)-mismatch"):
        scope.tracked_python(tmp_path, head, "production")


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("git", 20), subprocess.CalledProcessError(1, "git")])
def test_git_failures_are_structured(tmp_path, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(scope.subprocess, "check_output", fail)
    with pytest.raises(ValueError, match="git-source-check-failed"):
        scope.tracked_python(tmp_path, "a" * 40, "production")


def test_git_uses_explicit_absolute_checkout_and_neutral_environment(tmp_path, monkeypatch):
    head = repository(tmp_path, {"src/demo.py": "pass\n"})
    inv = discover(tmp_path, head)
    monkeypatch.setattr(scope, "discover", lambda *args: inv)
    monkeypatch.setenv("GIT_DIR", "/different/root")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    original = subprocess.check_output
    commands = []
    def observed(args, **kwargs):
        commands.append(args)
        assert args[:4] == ["git", "--no-pager", "-C", str(tmp_path)]
        assert kwargs["env"]["LC_ALL"] == "C"
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert "GIT_DIR" not in kwargs["env"] and "GIT_CONFIG_COUNT" not in kwargs["env"]
        return original(args, **kwargs)
    monkeypatch.setattr(scope.subprocess, "check_output", observed)
    assert scope.tracked_python(tmp_path, head, "production")[0] == ["src/demo.py"]
    assert len(commands) == 4


def test_utf8_bom_gets_explicit_refusal(tmp_path):
    head = repository(tmp_path, {"src/bom.py": "\ufeffpass\n"})
    with pytest.raises(ValueError, match="unsupported-python-encoding"):
        scope.tracked_python(tmp_path, head, "production")


def test_growing_source_gets_explicit_post_read_refusal(tmp_path, monkeypatch):
    head = repository(tmp_path / "growing", {"src/demo.py": "pass\n"})
    root = tmp_path / "growing"
    monkeypatch.setattr(scope, "MAX_SOURCE_BYTES", 8)
    real_open = Path.open
    def growth(path, *args, **kwargs):
        if path == root / "src/demo.py":
            import io
            return io.BytesIO(b"pass\npass\n")
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", growth)
    with pytest.raises(ValueError, match="missing-or-unsupported-python-source"):
        scope.tracked_python(root, head, "production")


def test_legacy_test_names_and_case_are_recognized():
    for name in ("src/test.py", "src/Tests.PY", "src/Tests/handler.py", "src/TEST_API.py"):
        assert scope.is_test_path(name)
    assert not scope.is_test_path("src/context.py")


def test_selected_source_rows_do_not_change_roster_or_digest(tmp_path):
    head = repository(tmp_path, {"src/demo.py": "pass\n", "e2e/case.py": "pass\n",
                                 "testing/production.py": "pass\n", "tests/fixtures/data.py": "pass\n"})
    rows = {"obsolete": None}
    both = scope.tracked_python(tmp_path, head, "production-with-tests")
    assert scope.tracked_python(tmp_path, head, "production-with-tests", selected_sources=rows) == both
    assert list(rows) == both[0]
    assert {name for name, row in rows.items() if row.profile == "test"} == {"e2e/case.py"}
    assert scope.tracked_python(tmp_path, head, "production", selected_sources=rows) == scope.tracked_python(
        tmp_path, head, "production"
    )
    assert set(rows) == {"src/demo.py", "testing/production.py"}
