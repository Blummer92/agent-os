"""Contract tests. Fake CLI emits fixtures; an optional test invokes real jscpd."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import jscpd_advisory as scanner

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
    return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()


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
    git(root, "init", "-q")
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


def simulate_native(monkeypatch, *, error=None, pairs=0, bad=None, observe=None):
    def fake(args, cwd):
        paths = sorted((cwd / "inputs").iterdir())
        if observe:
            observe(paths, args, cwd)
        if error == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if error == "missing":
            return subprocess.CompletedProcess(args, 0)
        if error == "failure":
            return subprocess.CompletedProcess(args, 1)
        by_format = {}
        for p in paths:
            name = p.suffix[1:]
            native = {"py":"python", "yml":"yaml", "sh":"bash"}.get(name, name)
            by_format.setdefault(native, {})[str(p)] = {"lines":12,"tokens":75}
        stats = {k:{"sources": v} for k,v in by_format.items()}
        clones = [{"format":"python","lines":8,
                   "firstFile":{"name":str(paths[0]),"start":1,"end":8},
                   "secondFile":{"name":str(paths[1]),"start":1,"end":8}} for _ in range(pairs)]
        report = {"duplicates":clones, "statistics":{"formats":stats,"total":{
            "sources":len(paths),"clones":len(clones),"lines":12*len(paths),"tokens":75*len(paths),
            "duplicatedLines":8 if clones else 0,"duplicatedTokens":61 if clones else 0}}}
        if bad:
            bad(report,paths)
        out = cwd / "native"
        out.mkdir()
        (out/"jscpd-report.json").write_text(json.dumps(report))
        return subprocess.CompletedProcess(args, 0)
    original_run=subprocess.run

    def wrapper(args,*pos,**kw):
        if args[-1]=="--version" and str(args[0]).endswith("npx"):
            return subprocess.CompletedProcess(args,0,stdout="4.0.5\n",stderr="")
        return original_run(args,*pos,**kw)
    monkeypatch.setattr(scanner,"which",lambda value:"/example/npx")
    monkeypatch.setattr(scanner.subprocess,"run",wrapper)
    monkeypatch.setattr(scanner,"_run_scanner",fake)


def test_cross_directory_stage_and_actual_provenance(checkout, tmp_path, monkeypatch):
    def observe(paths,args,cwd):
        assert len(paths)==3
        assert "--threshold" not in args and "jscpd@4.0.5" in args
        assert not (cwd / ".jscpd.json").exists()
        # An untracked file and an edited tracked file must not affect source.
        assert any(p.read_text()==CODE for p in paths)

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
    assert result["full_report_sha256"]==hashlib.sha256(full).hexdigest()


@pytest.mark.parametrize("profile,count",[("test",2),("configuration",1)])
def test_separate_profiles(checkout,tmp_path,monkeypatch,profile,count):
    simulate_native(monkeypatch)
    r=scanner.scan(checkout,tmp_path/"out",profile=profile)
    assert r["status"]=="ok" and r["scanned_files"]==count and r["candidate_count"]==0


@pytest.mark.parametrize("error,expected",[("failure","scanner-or-install-failed"),
   ("timeout","dependency-scan-or-git-timeout"),("missing","missing-native-report")])
def test_nonzero_timeout_no_report_cannot_accept_stale(checkout,tmp_path,monkeypatch,error,expected):
    output=tmp_path/"out"
    write(output,"raw/jscpd-report.json",'{"duplicates": []}')
    write(output,"jscpd-advisory.json",'{"status":"ok"}')
    simulate_native(monkeypatch,error=error)
    r=scanner.scan(checkout,output,profile="production")
    assert r["status"]=="scanner-error" and r["detail"]==expected and not r["raw_full"]
    assert not (output/"raw/jscpd-report.json").exists()


@pytest.mark.parametrize("bad,expected",[
    (lambda r,p:r.pop("duplicates"),"invalid-native-report"),
    (lambda r,p:r.pop("statistics"),"missing-native-coverage"),
    (lambda r,p:r["statistics"]["formats"]["python"]["sources"].pop(str(p[0])),"incomplete-native-coverage"),
    (lambda r,p:r["statistics"]["formats"]["python"]["sources"].update({"../"+p[0].name:{"lines":12,"tokens":75}}),
     "unbound-native-path"),
    (lambda r,p:r["statistics"]["total"].__setitem__("clones",0),"inconsistent-native-statistics"),
    pytest.param(lambda r,p:r["statistics"]["total"].__setitem__("tokens",1_000),
                 "inconsistent-native-statistics",id="inconsistent-token-total"),
    (lambda r,p:r["duplicates"][0]["firstFile"].__setitem__("end",10001),"out-of-range-clone-location"),
    (lambda r,p:r["duplicates"][0].__setitem__("format","yaml"),"unbound-clone-format"),
])
def test_invalid_or_incomplete_native_evidence_is_red(checkout,tmp_path,monkeypatch,bad,expected):
    simulate_native(monkeypatch,pairs=1,bad=bad)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]==expected


def test_stale_requested_sha_rejected_without_tool(checkout,tmp_path,monkeypatch):
    monkeypatch.setattr(scanner,"_run_scanner",lambda *_:pytest.fail("unexpected scanner launch"))
    r=scanner.scan(checkout,tmp_path/"out",sha="f"*40,profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="stale-or-invalid-head"
    assert r["head_sha"]==git(checkout,"rev-parse","HEAD")


def test_head_changes_during_scan(checkout,tmp_path,monkeypatch):
    def switch(*_):
        write(checkout,"fresh.py",CODE)
        commit(checkout,"concurrent new head")
    simulate_native(monkeypatch,observe=switch)
    r=scanner.scan(checkout,tmp_path/"out",profile="production")
    assert r["status"]=="scanner-error" and r["detail"]=="head-changed-during-scan"


def test_display_truncation_retains_full_findings(checkout,tmp_path,monkeypatch):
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
    after["duplicates"][0]["firstFile"]["span_sha256"]="0"*64
    assert scanner.compare_baseline(after,report,a["head_sha"],a["full_report_sha256"])["new_pairs"]==1
    assert scanner.compare_baseline(after,report,a["head_sha"],"f"*64)["status"]=="digest-mismatch"
    after["thresholds"]={"min_lines":3,"min_tokens":25}
    assert scanner.compare_baseline(after,report,a["head_sha"],a["full_report_sha256"])["status"]=="incompatible"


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


def test_native_cross_directory_control(checkout,tmp_path):
    native = _native_jscpd_executable()
    if not native:
        pytest.skip("jscpd 4.0.5 executable not supplied or on PATH")
    r=scanner.scan(checkout,tmp_path/"out",profile="production",sensitivity="balanced",executable=native)
    assert r["status"]=="ok",r
    raw=json.loads((tmp_path/"out/raw/jscpd-report.json").read_bytes())
    pairs=[{row["firstFile"]["name"],row["secondFile"]["name"]} for row in raw["duplicates"]]
    assert {"outside/new_tool/validate.py","src/core/validate.py"} in pairs
    assert all(not any("generated/" in x or "tests/" in x for x in pair) for pair in pairs)


def test_large_source_index_thresholds(checkout,tmp_path,monkeypatch):
    for i in range(450):
        write(checkout,f"scripts/tool_{i}/handler.py",CODE)
    commit(checkout,"large source fixture")
    simulate_native(monkeypatch)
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
    assert partial["invalid_rows"]==[{"native_row":0,"reason":"out-of-range-clone-location"}]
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
