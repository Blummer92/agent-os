"""Focused source, native-location, and evidence-budget boundary checks."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import jscpd_advisory as scanner

@pytest.mark.parametrize("delta,reason", [
    (-1, "no-eligible-source-input"),
    (0, "no-eligible-source-input"),
    (1, "tree-budget-exceeded"),
], ids=["below-limit", "at-limit-not-over-budget", "above-limit"])
def test_tree_budget_exact_size_boundaries(monkeypatch, tmp_path, delta, reason):
    # Synthetic inventory metadata exercises exact MAX_TREE boundary without
    # allocating 96MB or launching a native scanner.
    item = SimpleNamespace(path="scripts/other.xyz", blob="0" * 40,
                           size=scanner.MAX_TREE + delta,
                           component="scripts", profile="production", language="unsupported")
    monkeypatch.setattr(scanner, "discover", lambda root, sha: SimpleNamespace(files=[item]))
    monkeypatch.setattr(scanner, "classify", lambda *args: (None, "unsupported-format"))
    with pytest.raises(scanner.ScanError, match=f"^{reason}$"):
        scanner._stage(tmp_path, "a" * 40, tmp_path / "stage", "production", {}, 8)

@pytest.mark.parametrize("field", ["min_lines", "min_tokens"])
@pytest.mark.parametrize("bad", [0, -1, True, False, 5.5, "5", None],
                         ids=["zero", "negative", "true", "false", "float", "string", "null"])
def test_threshold_rejects_invalid_value_with_stable_reason(field, bad):
    data = json.loads(scanner.PROFILES.read_bytes())
    data["thresholds"]["balanced"][field] = bad
    try:
        scanner._load_config(json.dumps(data).encode())
    except scanner.ScanError as exc:
        assert str(exc) == "invalid-config-threshold", (
            f"{field}={bad!r} unexpectedly failed a later guard: {exc}"
        )
    except Exception as exc:
        pytest.fail(f"{field}={bad!r}: wrong exception {type(exc).__name__}: {exc}")
    else:
        pytest.fail(f"{field}={bad!r} unexpectedly accepted")

def test_threshold_valid_config_control():
    assert isinstance(scanner._load_config(scanner.PROFILES.read_bytes()), dict)


@pytest.fixture
def profile_config():
    return scanner._load_config(scanner.PROFILES.read_bytes())


def _committed_sources(root, entries):
    root.mkdir()
    scanner._git(root, "init", "-q")
    for location, data in entries.items():
        path = root / location
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    scanner._git(root, "add", "--all")
    scanner._git(
        root, "-c", "user.name=QA", "-c", "user.email=qa@example.test",
        "-c", "core.hooksPath=/dev/null", "commit", "--no-gpg-sign", "-qm", "fixture",
    )
    return scanner._git(root, "rev-parse", "HEAD").decode("ascii").strip()


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_source_physical_line_cap_is_inclusive(tmp_path, profile_config, delta):
    """M0016: an eligible file at MAX_LINES is within the budget."""
    source = "scripts/agent_os_issue_acceptance/upper.py"
    line_count = scanner.MAX_LINES + delta
    data = b"x = 1\n" * line_count
    root = tmp_path / "repo"
    sha = _committed_sources(root, {source: data})
    stage = tmp_path / "stage"
    stage.mkdir()
    if delta > 0:
        with pytest.raises(scanner.ScanError, match="^eligible-file-line-budget-exceeded$"):
            scanner._stage(root, sha, stage, "pilot", profile_config, 8)
    else:
        try:
            files, decisions, reasons = scanner._stage(root, sha, stage, "pilot", profile_config, 8)
        except scanner.ScanError as exc:
            pytest.fail(f"eligible file with {line_count} physical lines refused: {exc}")
        assert reasons == {"eligible": 1}
        assert decisions[0]["physical_lines"] == line_count
        assert files["source-000000.py"]["blob"] == scanner._blob(data)
        assert (stage / "source-000000.py").read_bytes() == data


def _native_report(names, line_count, end):
    first, second = names
    tokens = 80
    return {
        "statistics": {
            "formats": {"python": {"sources": {
                name: {"lines": line_count, "tokens": tokens} for name in names
            }}},
            "total": {
                "sources": len(names), "clones": 1, "lines": len(names) * line_count,
                "tokens": len(names) * tokens, "duplicatedLines": 8,
                "duplicatedTokens": 40,
            },
        },
        "duplicates": [{
            "format": "python", "lines": end - 2 + 1,
            "firstFile": {"name": first, "start": 2, "end": end},
            "secondFile": {"name": second, "start": 2, "end": end},
        }],
    }


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_native_endpoint_can_equal_last_physical_line(tmp_path, delta):
    """M0018: line N exists, while N+1 does not."""
    names = ("source-000000.py", "source-000001.py")
    data = b"x = 1\n" * 10
    files = {}
    for i, name in enumerate(names):
        (tmp_path / name).write_bytes(data)
        files[name] = {"path": f"src/fixture-{i}.py", "blob": scanner._blob(data),
                       "physical_lines": 10}
    end = 10 + delta
    report = _native_report(names, 10, end)
    accepted, _, _, rejected = scanner._normalized(report, files, tmp_path, quarantine=True)
    if delta > 0:
        assert accepted == []
        assert [entry["reason"] for entry in rejected] == ["out-of-range-clone-location"]
    else:
        assert rejected == []
        assert len(accepted) == 1
        assert accepted[0]["firstFile"]["end"] == accepted[0]["secondFile"]["end"] == end


def test_quarantine_size_cap_is_inclusive(monkeypatch, tmp_path):
    """M0019: keep a quarantine exactly at MAX_RAW, but fail closed as before."""
    root = tmp_path / "repo"
    source = b"x = 1\n" * 10
    sha = _committed_sources(root, {
        "scripts/agent_os_issue_acceptance/a.py": source,
        "scripts/agent_os_issue_acceptance/b.py": source,
    })
    orig_run = subprocess.run

    def version_only(args, *pos, **kwargs):
        if args[0] == "/fixture/jscpd":
            assert args[1:] == ["--version"]
            return subprocess.CompletedProcess(args, 0, stdout=scanner.VERSION + "\n")
        return orig_run(args, *pos, **kwargs)

    def fake_scan(args, cwd):
        names = tuple(p.name for p in sorted(Path(args[1]).glob("*.py")))
        grouped = _native_report(names, 10, 11)
        target = cwd / "native" / "jscpd-report.json"
        target.parent.mkdir()
        target.write_text(json.dumps(grouped), encoding="utf-8")
        native_sizes.append(target.stat().st_size)
        return subprocess.CompletedProcess(args, 0)

    def run(out):
        quarantine = out / "raw" / "quarantined-report.json"
        result = scanner.scan(root, out, sha=sha, executable="fixture-jscpd")
        assert result["status"] == "scanner-error"
        assert result["scan_status"] == "incomplete"
        assert result["raw_full"] is False
        assert result["merge_authority"] is False
        assert not (out / "raw" / "jscpd-report.json").exists()
        return result["detail"], quarantine

    native_sizes = []
    monkeypatch.setattr(scanner, "which", lambda _: "/fixture/jscpd")
    monkeypatch.setattr(scanner.subprocess, "run", version_only)
    monkeypatch.setattr(scanner, "_run_scanner", fake_scan)
    detail, reference = run(tmp_path / "reference")
    assert detail == "out-of-range-clone-location"
    cap = reference.stat().st_size
    assert native_sizes[0] < cap - 1  # Isolate the quarantine cap, not the native input cap.

    monkeypatch.setattr(scanner, "MAX_RAW", cap)
    detail, artifact = run(tmp_path / "at-cap")
    assert detail == "out-of-range-clone-location"
    assert artifact.read_bytes() == reference.read_bytes()

    monkeypatch.setattr(scanner, "MAX_RAW", cap - 1)
    detail, artifact = run(tmp_path / "over-cap")
    assert detail == "quarantine-report-budget-exceeded"
    assert not artifact.exists()


@pytest.mark.parametrize("count,reason", [
    (39_999, "no-eligible-source-input"),
    (40_000, "no-eligible-source-input"),
    (40_001, "tree-budget-exceeded"),
])
def test_inventory_entry_cap_is_inclusive(monkeypatch, tmp_path, count, reason):
    """M0021: isolate count from byte budget, with no Git or scanner startup."""
    excluded = SimpleNamespace(path="scripts/ignored.xyz", blob="0" * 40, size=0,
                               component="scripts", profile="excluded", language=None)
    monkeypatch.setattr(scanner, "discover", lambda *_: SimpleNamespace(files=[excluded] * count))
    monkeypatch.setattr(scanner, "classify", lambda *_: (None, "unsupported-format"))
    with pytest.raises(scanner.ScanError, match=f"^{reason}$"):
        scanner._stage(tmp_path, "a" * 40, tmp_path / "stage", "production", {}, 8)


def test_committed_extensionless_bash_uses_bound_staging_format(tmp_path, profile_config):
    """M0024: real policy-classified extensionless Bash stages as .sh."""
    wrapped = "08_Tooling/agent-os-execution-service/scripts/wrapper"
    unrelated = "scripts/not_an_inventoried_wrapper"
    data = b"#!/usr/bin/env bash\nprintf '%s\\n' \"hello\"\n" + b"# appended context\n" * 8
    root = tmp_path / "repo"
    sha = _committed_sources(root, {wrapped: data, unrelated: data})
    stage = tmp_path / "stage"
    stage.mkdir()
    try:
        files, decisions, _ = scanner._stage(root, sha, stage, "production", profile_config, 8)
    except scanner.ScanError as exc:
        pytest.fail(f"eligible extensionless Bash input refused: {exc}")
    assert set(files) == {"source-000000.sh"}
    assert files["source-000000.sh"]["path"] == wrapped
    assert files["source-000000.sh"]["language"] == "bash"
    assert (stage / "source-000000.sh").read_bytes() == data
    assert next(item for item in decisions if item["path"] == unrelated)["reason"] != "eligible"
