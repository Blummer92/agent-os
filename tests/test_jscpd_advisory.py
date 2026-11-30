"""Contract tests. Fake CLI emits fixtures; an optional test invokes real jscpd."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts import jscpd_advisory as scanner
from tests.jscpd_fake_cli import (
    EXPECTED_THRESHOLDS, NPX_PREFIX, PIN, native_fixture_report, scan_inputs, write_fixture_report,
)

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"

CODE = """def validate_amount(amount):
    if amount is None:
        return False
    if isinstance(amount, bool):
        return False
    if not isinstance(amount, int):
        return False
    if amount < 0:
        return False
    if amount > 10000:
        return False
    return True
"""


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", f"core.hooksPath={os.devnull}", *args],
        env=env, encoding="utf-8", timeout=20, stderr=subprocess.PIPE,
    ).strip()


def write(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def commit(root, message):
    git(root, "add", "-A")
    git(root, "-c", "user.name=QA", "-c", "user.email=qa@example.test", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "--initial-branch=main")
    write(root, "src/core/validate.py", CODE)
    write(root, "outside/new_tool/validate.py", CODE)
    write(root, "src/core/other.py", CODE.replace("amount < 0", "amount == 0"))
    write(root, "generated/validate.py", CODE)
    write(root, "vendored/validate.py", CODE)
    write(root, "tests/fixtures/builders.py", CODE)
    write(root, "08_Tooling/sample/tests/test_other.py", CODE)
    write(root, "src/core/__init__.py", "# comment only\n")
    write(root, ".github/workflows/check.yml", "\n".join(f"field{i}: value" for i in range(12)))
    write(root, "notes.md", "# note\n")
    write(root, ".jscpd.json", '{"threshold": 0, "ignore": ["**/*"]}')
    commit(root, "fixture source")
    return root


def simulate_native(monkeypatch, *, error=None, pairs=0, bad=None, observe=None,
                    sensitivity="conservative", clone_pairs=None):
    def fake(args, cwd):
        assert args[0] == "/example/npx"
        paths, out = scan_inputs(args[1:], cwd, EXPECTED_THRESHOLDS[sensitivity], use_npx=True)
        if observe:
            observe(paths, args, cwd)
        if error == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if error == "missing":
            return subprocess.CompletedProcess(args, 0)
        if error == "failure":
            return subprocess.CompletedProcess(args, 1)
        endpoints = clone_pairs if clone_pairs is not None else [
            ((0, 1), (1, i + 1)) for i in range(pairs)
        ]
        report = native_fixture_report(
            paths, [((paths[a], x), (paths[b], y)) for (a, x), (b, y) in endpoints],
            lines=12, tokens=75, span_lines=8, clone_tokens=61,
        )
        if bad:
            bad(report, paths)
        write_fixture_report(out, report)
        return subprocess.CompletedProcess(args, 0)
    original_run=subprocess.run

    def wrapper(args,*pos,**kw):
        if args[-1] == "--version" and str(args[0]).endswith("npx"):
            assert args == ["/example/npx", *NPX_PREFIX, "--version"]
            return subprocess.CompletedProcess(args, 0, stdout=f"{PIN}\n", stderr="")
        return original_run(args,*pos,**kw)
    monkeypatch.setattr(scanner,"which",lambda value:"/example/npx")
    monkeypatch.setattr(scanner.subprocess,"run",wrapper)
    monkeypatch.setattr(scanner,"_run_scanner",fake)


def test_cross_directory_stage_and_actual_provenance(checkout, tmp_path, monkeypatch):
    def observe(paths,args,cwd):
        assert not (cwd / ".jscpd.json").exists()
        # The scanner sees only these bytes under synthetic names, not the checkout.
        assert {p.name: p.read_text() for p in paths} == {
            "source-000000.py": CODE,
            "source-000001.py": CODE.replace("amount < 0", "amount == 0"),
            "source-000002.py": CODE,
        }

    write(checkout,"outside/new_tool/validate.py","! working-tree override\n")
    write(checkout,"outside/new_tool/untracked.py",CODE)
    simulate_native(monkeypatch,pairs=1,observe=observe)
    result=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert result["status"]=="ok" and result["scanned_files"]==3
    row=result["candidates"][0]
    assert row["cross_component"]
    assert row["firstFile"]["name"]=="outside/new_tool/validate.py"
    assert row["firstFile"]["blob_sha"]==git(checkout,"rev-parse","HEAD:outside/new_tool/validate.py")
    assert result["input_totals"]["below-engine-minimum-lines"]==1
    full=(tmp_path/"out/raw/jscpd-report.json").read_bytes()
    assert {entry["path"] for entry in json.loads(full)["statistics"]["covered_sources"]} == {
        "outside/new_tool/validate.py", "src/core/other.py", "src/core/validate.py",
    }
    assert result["full_report_sha256"]==hashlib.sha256(full).hexdigest()


def test_distinct_pairs_group_by_linked_span_and_rank_cross_component(checkout, tmp_path, monkeypatch):
    write(checkout, "src/core/other.py", CODE)
    commit(checkout, "identical code across three distinct files")
    # Stage order: outside/new_tool/validate.py, src/core/other.py, src/core/validate.py.
    # Supply the same-component pair first to challenge preview ranking.
    simulate_native(monkeypatch, clone_pairs=[((1, 1), (2, 1)), ((0, 1), (2, 1))])
    result = scanner.scan(checkout, tmp_path / "out", profile="production")
    assert result["status"] == "ok"
    assert result["native_candidate_count"] == result["candidate_count"] == 2
    assert result["duplicate_clone_count"] == 0
    assert result["linked_span_groups"] == result["cross_component_pairs"] == 1
    rows = result["candidates"]
    assert [row["cross_component"] for row in rows] == [True, False]
    assert [row["linked_source_spans"] for row in rows] == [3, 3]
    assert [(row["firstFile"]["name"], row["secondFile"]["name"]) for row in rows] == [
        ("outside/new_tool/validate.py", "src/core/validate.py"),
        ("src/core/other.py", "src/core/validate.py"),
    ]

@pytest.mark.parametrize("profile,count",[("test",2),("configuration",1)])
def test_separate_profiles(checkout,tmp_path,monkeypatch,profile,count):
    simulate_native(monkeypatch)
    r=scanner.scan(checkout,tmp_path/"out",profile=profile)
    assert r["status"]=="ok" and r["scanned_files"]==count and r["candidate_count"]==0


@pytest.mark.parametrize("profile,count", [
    ("pilot", 1), ("production", 4), ("test", 2), ("configuration", 1),
])
@pytest.mark.parametrize("sensitivity", [None, "conservative", "balanced", "sensitive"])
def test_every_profile_sensitivity_pins_cli_and_evidence(checkout, tmp_path, monkeypatch,
                                                        profile, count, sensitivity):
    write(checkout, "scripts/agent_os_issue_acceptance/validate.py", CODE)
    commit(checkout, "provide a pilot input")
    expected = sensitivity or "conservative"
    seen = []
    simulate_native(monkeypatch, sensitivity=expected,
                    observe=lambda paths, args, cwd: seen.append((len(paths), args)))
    result = scanner.scan(checkout, tmp_path / "out", profile=profile, sensitivity=sensitivity)
    assert len(seen) == 1
    actual_count, args = seen[0]
    assert result["status"] == "ok", result
    assert result["profile"] == profile and result["sensitivity"] == expected
    assert result["eligible_files"] == result["scanned_files"] == actual_count == count
    lines, tokens = EXPECTED_THRESHOLDS[expected]
    assert result["thresholds"] == {"min_lines": lines, "min_tokens": tokens}
    assert int(args[args.index("--min-lines") + 1]) == lines
    assert int(args[args.index("--min-tokens") + 1]) == tokens

@pytest.mark.parametrize("profile", ["production", "test", "configuration"])
def test_inventory_roles_and_exclusion_reasons(checkout, tmp_path, monkeypatch, profile):
    write(checkout, "src/untracked.py", CODE)
    simulate_native(monkeypatch)
    out = tmp_path / "out"
    result = scanner.scan(checkout, out, profile=profile)
    assert result["status"] == "ok", result
    inv = json.loads((out / "raw/source-inventory.json").read_bytes())
    assert inv["head_sha"] == git(checkout, "rev-parse", "HEAD")
    assert inv["profile"] == profile
    entries = {entry["path"]: entry for entry in inv["entries"]}
    assert "src/untracked.py" not in entries
    assert {path: (entries[path]["profile"], entries[path]["reason"]) for path in (
        "generated/validate.py",
        "vendored/validate.py",
        "tests/fixtures/builders.py",
        "08_Tooling/sample/tests/test_other.py",
        "src/core/__init__.py",
        ".github/workflows/check.yml",
        "notes.md",
    )} == {
        "generated/validate.py": ("excluded", "dependency-generated-vendor-cache-lock-or-output"),
        "vendored/validate.py": ("excluded", "dependency-generated-vendor-cache-lock-or-output"),
        "tests/fixtures/builders.py": ("test", "eligible" if profile == "test" else "other-profile"),
        "08_Tooling/sample/tests/test_other.py": ("test", "eligible" if profile == "test" else "other-profile"),
        "src/core/__init__.py": ("production", "below-engine-minimum-lines" if profile == "production"
                                 else "other-profile"),
        ".github/workflows/check.yml": ("configuration", "eligible" if profile == "configuration"
                                         else "other-profile"),
        "notes.md": ("non-source", "no-known-analyzer-format"),
    }

def test_production_ignores_repository_config_and_non_scannable_files(checkout, tmp_path,
                                                                     monkeypatch):
    write(checkout, "src/long.md", "# Note\n" * 12)
    write(checkout, "src/binary.py", "# binary payload\x00\n" * 12)
    write(checkout, "src/empty.py", "")
    write(checkout, "src/short.py", "value = 1\n")
    commit(checkout, "non-scannable inputs")

    def observe(paths, args, cwd):
        assert not (cwd / ".jscpd.json").exists()
        assert not (Path(args[3]) / ".jscpd.json").exists()
        assert len(paths) == 3 and all(p.suffix == ".py" for p in paths)

    simulate_native(monkeypatch, observe=observe)
    out = tmp_path / "out"
    result = scanner.scan(checkout, out, profile="production")
    assert result["status"] == "ok" and result["scanned_files"] == 3
    inv = json.loads((out / "raw/source-inventory.json").read_bytes())
    reasons = {entry["path"]: entry["reason"] for entry in inv["entries"]}
    assert {path: reasons[path] for path in (
        ".jscpd.json", "src/long.md", "src/binary.py", "src/empty.py", "src/short.py",
    )} == {
        ".jscpd.json": "package-metadata-data-schema-or-unqualified-configuration",
        "src/long.md": "no-known-analyzer-format",
        "src/binary.py": "unsupported-binary",
        "src/empty.py": "empty-source",
        "src/short.py": "below-engine-minimum-lines",
    }

@pytest.mark.parametrize("error,expected",[("failure","scanner-or-install-failed"),
   ("timeout","dependency-scan-or-git-timeout"),("missing","missing-native-report")])
def test_nonzero_timeout_no_report_cannot_accept_stale(checkout,tmp_path,monkeypatch,error,expected):
    output=tmp_path/"out"
    write(output,"raw/jscpd-report.json",'{"duplicates": []}')
    write(output,"jscpd-advisory.json",'{"status":"ok","stale":true}')
    write(output, "jscpd-advisory.md", "stale successful summary")
    write(output, "raw/quarantined-report.json", '{"status":"incomplete","stale":true}')
    simulate_native(monkeypatch,error=error)
    r=scanner.scan(checkout,output,profile="production")
    assert r["status"]=="scanner-error" and r["detail"]==expected and not r["raw_full"]
    assert json.loads((output / "jscpd-advisory.json").read_bytes()) == r
    markdown = (output / "jscpd-advisory.md").read_text()
    assert f"- Status: error ({expected})" in markdown
    assert "stale successful summary" not in markdown
    assert not (output/"raw/jscpd-report.json").exists()
    assert not (output / "raw/quarantined-report.json").exists()


def mutate_python_coverage(report, paths, *, duplicate):
    sources = report["statistics"]["formats"]["python"]["sources"]
    name = paths[0].name if duplicate else "source-999999.py"
    sources[name] = {"lines": 12, "tokens": 75}

@pytest.mark.parametrize("bad,expected,quarantined", [
    pytest.param(lambda r, p: r.pop("duplicates"), "invalid-native-report", False,
                 id="missing-duplicates"),
    pytest.param(lambda r, p: r.update(duplicates={}), "invalid-native-report", False,
                 id="duplicates-not-list"),
    pytest.param(lambda r, p: r.pop("statistics"), "missing-native-coverage", False,
                 id="missing-statistics"),
    pytest.param(lambda r, p: r.update(statistics=[]), "missing-native-coverage", False,
                 id="statistics-not-dict"),
    pytest.param(lambda r, p: r["statistics"].pop("total"), "inconsistent-native-statistics",
                 False, id="missing-total"),
    pytest.param(lambda r, p: r["statistics"].pop("formats"), "missing-native-coverage",
                 False, id="missing-formats"),
    pytest.param(lambda r, p: r["statistics"]["formats"]["python"]["sources"].pop(str(p[0])),
                 "incomplete-native-coverage", False, id="missing-covered-file"),
    pytest.param(lambda r, p: r["statistics"]["formats"]["python"]["sources"].update(
        {"../" + p[0].name: {"lines": 12, "tokens": 75}}
    ), "unbound-native-path", False, id="unbound-coverage-path"),
    pytest.param(lambda r, p: r["statistics"]["total"].update(clones=0),
                 "inconsistent-native-statistics", False, id="inconsistent-clone-total"),
    pytest.param(lambda r, p: r["statistics"]["total"].update(tokens=1_000),
                 "inconsistent-native-statistics", False, id="inconsistent-token-total"),
    pytest.param(lambda r, p: r["statistics"]["total"].update(tokens=float("nan")),
                 "unreadable-or-malformed-scan-evidence", False, id="nonfinite-token-total"),
    pytest.param(lambda r, p: r["statistics"]["formats"]["python"]["sources"][str(p[0])].update(
        tokens=-1
    ), "bad-native-coverage", False, id="negative-file-tokens"),
    pytest.param(lambda r, p: mutate_python_coverage(r, p, duplicate=True),
                 "bad-native-coverage", False, id="duplicate-coverage-alias"),
    pytest.param(lambda r, p: mutate_python_coverage(r, p, duplicate=False),
                 "unbound-native-path", False, id="extra-coverage"),
    pytest.param(lambda r, p: r["duplicates"][0]["firstFile"].update(end=10001),
                 "out-of-range-clone-location", True, id="out-of-range-clone"),
    pytest.param(lambda r, p: r["duplicates"][0].update(format="yaml"),
                 "unbound-clone-format", True, id="unbound-clone-format"),
    pytest.param(lambda r, p: r["duplicates"][0].update(
        secondFile=deepcopy(r["duplicates"][0]["firstFile"])
    ), "self-clone-location", True, id="self-clone"),
])
def test_invalid_or_incomplete_native_evidence_is_red(checkout, tmp_path, monkeypatch,
                                                       bad, expected, quarantined):
    simulate_native(monkeypatch, pairs=1, bad=bad)
    out = tmp_path / "out"
    r = scanner.scan(checkout, out, profile="production")
    assert r["status"] == "scanner-error" and r["detail"] == expected
    assert not r["raw_full"] and r["candidates"] == []
    assert not (out / "raw/jscpd-report.json").exists()
    quarantine = out / "raw/quarantined-report.json"
    if quarantined:
        assert r["scan_status"] == "incomplete" and quarantine.is_file()
        assert r["native_candidate_count"] == r["invalid_candidate_count"] == 1
        assert r["accepted_count"] == 0
        partial = json.loads(quarantine.read_bytes())
        assert partial["status"] == "incomplete" and partial["duplicates"] == []
        assert [(row["native_row"], row["reason"]) for row in partial["invalid_rows"]] == [(0, expected)]
    else:
        assert r["scan_status"] == "error" and not quarantine.exists()


def test_stale_requested_sha_rejected_without_tool(checkout,tmp_path,monkeypatch):
    monkeypatch.setattr(scanner,"_run_scanner",lambda *_:pytest.fail("unexpected scanner launch"))
    r=scanner.scan(checkout,tmp_path/"out",sha="f"*40,profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="stale-or-invalid-head"
    assert r["head_sha"]==git(checkout,"rev-parse","HEAD")


@pytest.mark.parametrize("options,detail", [
    ({"profile": "unknown"}, "invalid-config-profile"),
    ({"sensitivity": "unknown"}, "invalid-config-sensitivity"),
    ({"sha": "not-a-commit-sha"}, "stale-or-invalid-head"),
])
def test_invalid_inputs_fail_before_scanner_resolution(checkout, tmp_path, monkeypatch,
                                                       options, detail):
    monkeypatch.setattr(scanner, "which", lambda *_: pytest.fail("unexpected tool lookup"))
    out = tmp_path / "out"
    r = scanner.scan(checkout, out, **({"profile": "production"} | options))
    assert (r["status"], r["scan_status"], r["detail"]) == ("scanner-error", "error", detail)
    assert r["head_sha"] == git(checkout, "rev-parse", "HEAD")
    assert r["requested_sha"] == options.get("sha", r["head_sha"])
    assert not r["raw_full"] and not (out / "raw/jscpd-report.json").exists()


def test_missing_explicit_executable_does_not_fall_back_to_npx(checkout, tmp_path, monkeypatch):
    lookups = []
    monkeypatch.setattr(scanner, "which", lambda name: lookups.append(name))
    monkeypatch.setattr(scanner, "_run_scanner", lambda *_: pytest.fail("unexpected scanner launch"))
    r = scanner.scan(checkout, tmp_path / "out", profile="production",
                     executable="/missing/jscpd")
    assert lookups == ["/missing/jscpd"]
    assert r["status"] == "scanner-error" and r["detail"] == "scanner-executable-missing"
    assert not r["raw_full"] and "observed_version" not in r


def test_omitted_sha_uses_committed_head(checkout, tmp_path, monkeypatch):
    simulate_native(monkeypatch)
    head = git(checkout, "rev-parse", "HEAD")
    r = scanner.scan(checkout, tmp_path / "out", profile="production")
    assert r["status"] == "ok" and r["requested_sha"] == r["head_sha"] == head


def test_unavailable_head_does_not_become_success(tmp_path, monkeypatch):
    empty = tmp_path / "repo"
    empty.mkdir()
    git(empty, "init", "-q", "--initial-branch=main")
    monkeypatch.setattr(scanner, "which", lambda *_: pytest.fail("unexpected tool lookup"))
    r = scanner.scan(empty, tmp_path / "out", profile="production")
    assert r["status"] == "scanner-error" and r["head_sha"] == "unavailable"
    assert r["detail"] == "git-source-acquisition-failed" and not r["raw_full"]

def test_head_changes_during_scan(checkout,tmp_path,monkeypatch):
    def switch(*_):
        write(checkout,"fresh.py",CODE)
        commit(checkout,"concurrent new head")
    simulate_native(monkeypatch,observe=switch)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="head-changed-during-scan"


def test_display_truncation_retains_full_findings(checkout,tmp_path,monkeypatch):
    write(checkout, "src/core/other.py", CODE * 12)
    commit(checkout, "distinct span fixture")
    simulate_native(monkeypatch,pairs=112)
    out=tmp_path/"out"
    r=scanner.scan(checkout,out,profile="production")
    assert r["status"]=="ok" and r["candidate_count"]==112
    assert len(r["candidates"])==100 and r["truncated"] and r["raw_full"]
    assert len(json.loads((out/"raw/jscpd-report.json").read_bytes())["duplicates"])==112


def test_report_budget_is_failure_not_truncation(checkout,tmp_path,monkeypatch):
    simulate_native(monkeypatch,pairs=8)
    monkeypatch.setattr(scanner,"MAX_RAW",50)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="native-report-budget-exceeded"


def test_git_export_ignore_cannot_hide_source(checkout,tmp_path,monkeypatch):
    write(checkout,".gitattributes","outside/new_tool/validate.py export-ignore\n")
    commit(checkout,"control export ignore")
    simulate_native(monkeypatch)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="incomplete-git-archive"


def test_summary_compatible_with_canonical_guard(checkout,tmp_path,monkeypatch):
    from scripts.advisory_evidence_guard import classify
    monkeypatch.delenv("AGENT_OS_CI_GUARD_SOURCE", raising=False)
    simulate_native(monkeypatch)
    out=tmp_path/"out"
    a=scanner.scan(checkout,out,profile="production")
    assert classify("jscpd",out/"jscpd-advisory.json",a["head_sha"])[0]=="ok-zero-findings"
    simulate_native(monkeypatch,error="missing")
    a=scanner.scan(checkout,out,profile="production")
    assert classify("jscpd",out/"jscpd-advisory.json",a["head_sha"])[0]=="scanner-error"


def test_same_profile_baseline_preserves_shifted_pair_contract(checkout,tmp_path,monkeypatch):
    simulate_native(monkeypatch,pairs=1)
    out=tmp_path/"out"
    a=scanner.scan(checkout,out,profile="production")
    report=out/"raw/jscpd-report.json"
    before=json.loads(report.read_bytes())
    after=deepcopy(before)
    after["duplicates"][0]["firstFile"]["start"]+=1
    assert scanner.compare_baseline(after,report,a["head_sha"],a["full_report_sha256"])["retained_pairs"]==1
    after=deepcopy(before)
    after["duplicates"][0]["firstFile"]["span_sha256"]="0"*64
    assert scanner.compare_baseline(after,report,a["head_sha"],a["full_report_sha256"])["new_pairs"]==1
    after=deepcopy(before)
    assert scanner.compare_baseline(after,report,a["head_sha"],"f"*64)["status"]=="digest-mismatch"
    after=deepcopy(before)
    after["thresholds"]={"min_lines":3,"min_tokens":25}
    assert scanner.compare_baseline(after,report,a["head_sha"],a["full_report_sha256"])["status"]=="incompatible"


def test_end_to_end_baseline_reports_retained_new_and_removed(checkout, tmp_path, monkeypatch):
    write(checkout, "src/core/other.py", CODE)
    base_head = commit(checkout, "base clone sources")
    simulate_native(monkeypatch, clone_pairs=[((0, 1), (1, 1)), ((0, 1), (2, 1))])
    out = tmp_path / "out"
    old = scanner.scan(checkout, out, sha=base_head, profile="production")
    assert old["status"] == "ok" and old["candidate_count"] == 2
    baseline = tmp_path / "baseline.json"
    baseline.write_bytes((out / "raw/jscpd-report.json").read_bytes())

    write(checkout, "src/core/z_new.py", CODE)
    new_head = commit(checkout, "update clone sources")
    assert new_head != base_head
    simulate_native(monkeypatch, clone_pairs=[((0, 1), (1, 1)), ((2, 1), (3, 1))])
    result = scanner.scan(
        checkout, out, sha=new_head, profile="production",
        baseline=(baseline, base_head, old["full_report_sha256"]),
    )
    assert result["status"] == "ok" and result["head_sha"] == new_head
    assert result["scanned_files"] == 4 and result["candidate_count"] == 2
    assert result["baseline"] == {
        "status": "compared", "base_sha": base_head, "retained_pairs": 1,
        "new_pairs": 1, "removed_or_changed_pairs": 1,
    }
    assert json.loads((out / "jscpd-advisory.json").read_bytes())["baseline"] == result["baseline"]
    assert hashlib.sha256(baseline.read_bytes()).hexdigest() == old["full_report_sha256"]

def test_complete_advisory_uses_pinned_evidence_shape(checkout, tmp_path, monkeypatch):
    simulate_native(monkeypatch, pairs=1)
    out = tmp_path / "out"
    result = scanner.scan(checkout, out, profile="production")
    receipt = json.loads((out / "jscpd-advisory.json").read_bytes())
    assert receipt == result
    head = git(checkout, "rev-parse", "HEAD")
    expected_bindings = {
        "schema": "agent-os-jscpd-advisory/1",
        "tool": "jscpd",
        "version": "4.0.5",
        "observed_version": "4.0.5",
        "head_sha": head,
        "requested_sha": head,
        "profile": "production",
        "profile_sha256": hashlib.sha256((SCRIPT_DIR / "jscpd-advisory-profiles.json")
                                         .read_bytes()).hexdigest(),
        "source_policy_sha256": hashlib.sha256((SCRIPT_DIR / "agent_os_ci_source_inventory.py")
                                               .read_bytes()).hexdigest(),
        "status": "ok",
        "scan_status": "complete",
        "baseline": {"status": "not-requested"},
        "report_only": True,
        "merge_authority": False,
        "raw_full": True,
        "truncated": False,
    }
    assert {key: receipt[key] for key in expected_bindings} == expected_bindings
    inventory = (out / "raw/source-inventory.json").read_bytes()
    assert receipt["source_inventory_sha256"] == hashlib.sha256(inventory).hexdigest()
    raw = json.loads((out / "raw/jscpd-report.json").read_bytes())
    assert raw["profile_sha256"] == receipt["profile_sha256"]
    assert raw["source_policy_sha256"] == receipt["source_policy_sha256"]
    assert raw["statistics"]["total"]["clones"] == receipt["candidate_count"] == 1
    summary = (out / "jscpd-advisory.md").read_text().splitlines()
    assert summary[0] == "# jscpd advisory"
    assert {
        f"- SHA: `{head}`",
        "- Version: 4.0.5",
        "- Profile: production",
        "- Status: complete (verified file coverage)",
        "- Included / scanned: 3 / 3",
        "- Observed pair findings: 1",
        "- Cross-component pairs: 1",
        "- Complete machine-readable report: yes",
        "Findings require human review under #1729 and #2502; no code deletion is authorized.",
    } <= set(summary)

def _native_jscpd_executable():
    override = os.environ.get("JSCPD_V4_EXECUTABLE")
    return shutil.which("jscpd") if override is None else override


def test_native_lookup_defaults_to_installed_jscpd_and_respects_override(tmp_path, monkeypatch):
    monkeypatch.delenv("JSCPD_V4_EXECUTABLE", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _native_jscpd_executable() is None
    installed = tmp_path / "jscpd"
    installed.touch(mode=0o700)
    assert _native_jscpd_executable() == str(installed)
    override = str(tmp_path / "explicit-jscpd")
    monkeypatch.setenv("JSCPD_V4_EXECUTABLE", override)
    assert _native_jscpd_executable() == override


@pytest.mark.integration
def test_native_cross_directory_control(checkout,tmp_path):
    native=_native_jscpd_executable()
    if not native:
        pytest.skip("jscpd 4.0.5 executable not supplied")
    r=scanner.scan(checkout,tmp_path/"out",profile="production",sensitivity="balanced",executable=native)
    assert r["status"]=="ok",r
    assert r["observed_version"] == "4.0.5" and r["sensitivity"] == "balanced"
    assert r["thresholds"] == {"min_lines": 5, "min_tokens": 40}
    assert r["eligible_files"] == r["scanned_files"] == 3
    raw=json.loads((tmp_path/"out/raw/jscpd-report.json").read_bytes())
    assert {row["path"] for row in raw["statistics"]["covered_sources"]} == {
        "outside/new_tool/validate.py", "src/core/other.py", "src/core/validate.py",
    }
    pairs=[{row["firstFile"]["name"],row["secondFile"]["name"]} for row in raw["duplicates"]]
    assert {"outside/new_tool/validate.py","src/core/validate.py"} in pairs
    assert all(not any("generated/" in x or "tests/" in x for x in pair) for pair in pairs)


def test_large_source_index_thresholds(checkout,tmp_path,monkeypatch):
    for i in range(450):
        write(checkout,f"scripts/tool_{i}/handler.py",CODE)
    commit(checkout,"large source fixture")
    simulate_native(monkeypatch, sensitivity="sensitive")
    r=scanner.scan(checkout,tmp_path/"out",profile="production",sensitivity="sensitive")
    assert r["status"]=="ok" and r["scanned_files"]==453
    assert r["thresholds"]=={"min_lines":3,"min_tokens":25}


def test_reversed_native_span_quarantines_only_bad_row(checkout,tmp_path,monkeypatch):
    def mutate(report,_):
        spot=report["duplicates"][0]["secondFile"]
        spot["start"],spot["end"]=8,2
    simulate_native(monkeypatch,pairs=2,bad=mutate)
    out=tmp_path/"out"
    r=scanner.scan(checkout,out,profile="production")
    assert r["status"]=="scanner-error" and r["scan_status"]=="incomplete"
    assert r["native_candidate_count"]==2 and r["accepted_count"]==1
    assert not r["raw_full"] and not (out/"raw/jscpd-report.json").exists()
    partial=json.loads((out/"raw/quarantined-report.json").read_bytes())
    rejected, = partial["invalid_rows"]
    assert (rejected["native_row"], rejected["reason"]) == (0, "out-of-range-clone-location")
    assert (rejected["secondFile"]["start"], rejected["secondFile"]["end"]) == (8, 2)
    assert len(partial["duplicates"])==1


def test_dependency_install_failure_not_a_clean_scan(checkout,tmp_path,monkeypatch):
    original=subprocess.run
    def fail_probe(args,*a,**kw):
        if args[-1]=="--version":
            return subprocess.CompletedProcess(args,1,stdout="",stderr="npm E403")
        return original(args,*a,**kw)
    monkeypatch.setattr(scanner,"_run_scanner",lambda *_:pytest.fail("scanner must not start"))
    monkeypatch.setattr(scanner,"which",lambda *_:"/test/npx")
    monkeypatch.setattr(scanner.subprocess,"run",fail_probe)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="dependency-acquisition-or-version-probe-failed"
    assert r["eligible_files"]==3 and "observed_version" not in r


def test_real_prior_report_cannot_be_relabelled_with_new_head(checkout,tmp_path,monkeypatch):
    output=tmp_path/"out"
    simulate_native(monkeypatch,pairs=1)
    prior=scanner.scan(checkout,output,profile="production")
    assert prior["status"]=="ok" and prior["candidate_count"]==1
    write(checkout,"feature.py",CODE)
    head=commit(checkout,"new source revision")
    assert head!=prior["head_sha"]
    simulate_native(monkeypatch,error="missing")
    current=scanner.scan(checkout,output,sha=head,profile="production")
    assert current["head_sha"]==head and current["status"]=="scanner-error"
    assert current["detail"]=="missing-native-report" and not current["candidates"]
    assert not (output/"raw/jscpd-report.json").exists()


@pytest.mark.parametrize("fault,reason", [
    ("profile", "invalid-config-profile"),
    ("sensitivity", "invalid-config-sensitivity"),
    ("extension", "invalid-config-extension"),
    ("threshold", "invalid-config-threshold-order"),
])
def test_executable_config_refuses_invalid_settings(fault, reason):
    data = json.loads(scanner.PROFILES.read_bytes())
    if fault == "profile":
        data["profiles"]["other"] = data["profiles"]["pilot"]
    if fault == "sensitivity":
        data["profiles"]["test"]["sensitivity"] = "other"
    if fault == "extension":
        data["staging_extensions"]["python"].append("../py")
    if fault == "threshold":
        data["thresholds"]["balanced"]["min_lines"] = 10
    with pytest.raises(scanner.ScanError, match=reason):
        scanner._load_config(json.dumps(data).encode())


def test_config_routes_yaml_generated_and_overlapping_paths(checkout):
    cfg = scanner._load_config(scanner.PROFILES.read_bytes())
    for path in (".github/workflows/extra.yaml", "src/frontend.MIN.JS",
                 "scripts/agent_os_issue_acceptance/overlap.py", "tests/__snapshots__/snap.py",
                 "tests/fixtures/helper.py", "src/extra.mts", "src/run.zsh"):
        write(checkout, path, CODE)
    head = commit(checkout, "config routing fixture")
    rows = {item.path: item for item in scanner.discover(checkout, head).files}
    assert scanner.classify(rows[".github/workflows/extra.yaml"], "configuration", cfg)[0] == "yml"
    assert scanner.classify(rows[".github/workflows/extra.yaml"], "production", cfg)[0] is None
    assert scanner.classify(rows["src/frontend.MIN.JS"], "production", cfg)[0] is None
    overlap = rows["scripts/agent_os_issue_acceptance/overlap.py"]
    assert scanner.classify(overlap, "pilot", cfg)[0] == scanner.classify(overlap, "production", cfg)[0] == "py"
    assert scanner.classify(overlap, "test", cfg)[0] is None
    assert scanner.classify(rows["tests/__snapshots__/snap.py"], "test", cfg)[0] is None
    assert scanner.classify(rows["tests/fixtures/helper.py"], "test", cfg)[0] == "py"
    assert scanner.classify(rows["src/extra.mts"], "production", cfg)[0] == "ts"
    assert scanner.classify(rows["src/run.zsh"], "production", cfg)[0] == "sh"


@pytest.mark.parametrize("flag, value, registry, supported", [
    ("--profile", "production", "PROFILE_NAMES", ("pilot",)),
    ("--sensitivity", "balanced", "SENSITIVITIES", ("conservative",)),
])
def test_cli_choices_use_the_same_config_registry(monkeypatch, capsys, flag, value, registry, supported):
    import sys

    monkeypatch.setattr(scanner, registry, supported)
    monkeypatch.setattr(sys, "argv", ["jscpd_advisory", flag, value])
    monkeypatch.setattr(scanner, "scan", lambda *args, **kw: pytest.fail("CLI accepted an unregistered choice"))
    with pytest.raises(SystemExit) as error:
        scanner.main()
    assert error.value.code == 2
    assert f"argument {flag}: invalid choice:" in capsys.readouterr().err


def test_strict_trial_changes_only_mode_and_keeps_span_validation(checkout, tmp_path, monkeypatch):
    def reverse_span(report, _paths):
        spot = report["duplicates"][0]["secondFile"]
        spot["start"], spot["end"] = 8, 2

    simulate_native(monkeypatch, pairs=1, bad=reverse_span)
    fake = scanner._run_scanner
    modes = []

    def observe(args, cwd):
        args = list(args)
        position = args.index("--mode") + 1
        modes.append(args[position])
        args[position] = "mild"  # existing fixture validates the other flags
        return fake(args, cwd)

    monkeypatch.setattr(scanner, "_run_scanner", observe)
    first = scanner.scan(checkout, tmp_path / "mild", profile="production")
    second = scanner.scan(checkout, tmp_path / "strict", profile="production", mode="strict")
    assert modes == ["mild", "strict"]
    assert first["mode"] == "mild" and second["mode"] == "strict"
    assert first["head_sha"] == second["head_sha"]
    assert first["eligible_files"] == second["eligible_files"]
    for label, receipt in (("mild", first), ("strict", second)):
        assert receipt["status"] == "scanner-error"
        assert receipt["scan_status"] == "incomplete"
        assert receipt["detail"] == "out-of-range-clone-location"
        quarantine = json.loads((tmp_path / label / "raw/quarantined-report.json").read_bytes())
        assert quarantine["mode"] == label


@pytest.mark.parametrize("case", ["unequal-second-span", "unbound-second-span"])
def test_quarantine_cites_only_bound_coordinates(checkout, tmp_path, monkeypatch, case):
    def bad(report, paths):
        row = report["duplicates"][0]
        row["fragment"] = "not published as diagnostic evidence"
        if case == "unequal-second-span":
            row["secondFile"]["end"] = 7
        else:
            row["secondFile"]["name"] = "/outside/stage/private.py"

    simulate_native(monkeypatch, pairs=1, bad=bad)
    output = tmp_path / "out"
    result = scanner.scan(checkout, output, profile="production")
    assert result["status"] == "scanner-error" and result["scan_status"] == "incomplete"
    assert not result["raw_full"]
    assert not (output / "raw/jscpd-report.json").exists()
    artifact = (output / "raw/quarantined-report.json").read_text()
    row, = json.loads(artifact)["invalid_rows"]
    assert row["reported_lines"] == 8
    assert row["firstFile"] == {
        "name": "outside/new_tool/validate.py", "start": 1, "end": 8,
        "physical_lines": 12, "blob_sha": git(checkout, "rev-parse", "HEAD:outside/new_tool/validate.py"),
    }
    if case == "unequal-second-span":
        assert row["reason"] == "clone-span-length-mismatch"
        assert row["secondFile"] == {
            "name": "src/core/other.py", "start": 1, "end": 7,
            "physical_lines": 12, "blob_sha": git(checkout, "rev-parse", "HEAD:src/core/other.py"),
        }
    else:
        assert row["reason"] == "unbound-native-path"
        assert "secondFile" not in row
    assert "/outside/stage/private.py" not in artifact
    assert "not published as diagnostic evidence" not in artifact
    assert str(tmp_path) not in artifact


def test_quarantine_keeps_all_rejections_but_bounds_coordinates(checkout, tmp_path, monkeypatch):
    def bad(report, paths):
        invalid = report["duplicates"][0]
        invalid["secondFile"]["end"] = 7
        report["duplicates"] *= scanner.SUMMARY_LIMIT + 1
        report["statistics"]["total"]["clones"] = len(report["duplicates"])

    simulate_native(monkeypatch, pairs=1, bad=bad)
    output = tmp_path / "out"
    result = scanner.scan(checkout, output, profile="production")
    assert result["status"] == "scanner-error" and result["scan_status"] == "incomplete"
    rows = json.loads((output / "raw/quarantined-report.json").read_bytes())["invalid_rows"]
    assert [row["native_row"] for row in rows] == list(range(scanner.SUMMARY_LIMIT + 1))
    assert all(row["reason"] == "clone-span-length-mismatch" for row in rows)
    assert sum("firstFile" in row for row in rows) == scanner.SUMMARY_LIMIT
    assert rows[-1] == {"native_row": scanner.SUMMARY_LIMIT, "reason": "clone-span-length-mismatch"}
