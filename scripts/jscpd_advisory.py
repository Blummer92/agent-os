"""Report-only jscpd runner for #3688. Git selects inputs; jscpd detects clones."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
import signal
from pathlib import Path
import re
import resource
from shutil import which
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic

if __package__:
    from .agent_os_ci_source_inventory import Source, discover
else:
    from agent_os_ci_source_inventory import Source, discover

SCOPE = ("scripts/agent_os_issue_acceptance", "08_Tooling/agent-os-execution-service/src")
VERSION = "4.0.5"
PROFILES = Path(__file__).with_name("jscpd-advisory-profiles.json")
MAX_RAW = 32_000_000
MAX_INVENTORY = 16_000_000
MAX_TREE = 96_000_000
MAX_FILE = 1_000_000
MAX_LINES = 100_000
SUMMARY_LIMIT = 100
HEX40 = re.compile(r"[a-f0-9]{40}")
LIMITATIONS = "Textual clone candidates only; never deletion or semantic equivalence evidence."


class ScanError(ValueError):
    """Stable reason that can safely be shown in GitHub evidence."""


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git","--no-replace-objects","-C",str(root),*args],
                                   env=_git_env(),timeout=30,stderr=subprocess.PIPE)


def _git_env() -> dict:
    return {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}


def classify(src: Source, profile: str, config: dict) -> tuple[str | None, str]:
    if src.path.endswith(tuple(config["unsupported_staging_suffixes"])):
        return None,"non-executable-declaration-or-generated-output"
    if profile=="pilot" and any(src.path.startswith(root+"/") for root in SCOPE):
        if src.profile=="non-source" and src.path.endswith(".md"):
            return "md","eligible"
        if src.profile!="production":
            return None,src.reason
    elif profile=="pilot" or src.profile!=profile:
        return None,src.reason if src.profile in ("excluded","review","non-source") else "other-profile"
    if profile=="configuration" and src.language not in config["configuration_formats"]:
        return None,"configuration-tokenizer-unqualified"
    ext=config["staging_extensions"].get(src.language)
    return (ext,"eligible") if ext else (None,"unsupported-scanner-format")


def _blob(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def _atomic_json(path: Path, data: object) -> None:
    temp = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            json.dump(data, f, sort_keys=True, indent=2, allow_nan=False)
            f.write("\n")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _stage(root: Path, sha: str, staging: Path, profile: str, config: dict, min_lines: int) -> tuple[dict, list, Counter]:
    entries = discover(root,sha).files
    if len(entries) > 40_000 or sum(x.size or 0 for x in entries) > MAX_TREE:
        raise ScanError("tree-budget-exceeded")
    tracked = {}
    reasons: Counter = Counter()
    files, decisions = {}, []

    def record(item, reason, lines=None):
        reasons[reason] += 1
        entry = {"path":item.path,"blob":item.blob,"bytes":item.size,
                 "physical_lines":lines,"reason":reason,"component":item.component,
                 "profile":item.profile,"language":item.language}
        decisions.append(entry)
        return entry

    for item in entries:
        ext,reason=classify(item,profile,config)
        if ext:
            if item.size is None:
                raise ScanError("missing-eligible-git-blob")
            tracked[item.path] = item
        else:
            record(item,reason)
    if not tracked:
        raise ScanError("no-eligible-source-input")
    if sum(len(p.encode())+1 for p in tracked) > 512_000:
        raise ScanError("archive-argument-budget-exceeded")
    archive=staging.parent/"source.tar"
    with archive.open("wb") as out:
        subprocess.run(["git","--no-replace-objects","-C",str(root),"--literal-pathspecs",
                        "archive","--format=tar",sha,"--",*tracked],
                       env=_git_env(),stdout=out,stderr=subprocess.PIPE,check=True,timeout=45)
    if archive.stat().st_size > MAX_TREE+24_000_000:
        raise ScanError("archive-budget-exceeded")
    seen=set()
    with tarfile.open(archive) as source:
        for m in source:
            if not m.isfile() or m.name not in tracked:
                continue
            if m.name in seen:
                raise ScanError("archive-duplicate-path")
            seen.add(m.name)
            item=tracked[m.name]
            if m.size != item.size or m.size > MAX_FILE:
                raise ScanError("eligible-file-budget-or-size-mismatch")
            stream=source.extractfile(m)
            if stream is None:
                raise ScanError("blob-unreadable")
            data=stream.read(MAX_FILE+1)
            if len(data)!=item.size or _blob(data)!=item.blob:
                raise ScanError("archive-blob-mismatch")
            ext,reason=classify(item,profile,config)
            loc=None
            if ext:
                try:
                    data.decode("utf-8")
                    loc=data.count(b"\n")+int(not data.endswith(b"\n"))
                except UnicodeError:
                    reason="unsupported-encoding"
                else:
                    if b"\0" in data:
                        reason="unsupported-binary"
                    elif loc>MAX_LINES:
                        raise ScanError("eligible-file-line-budget-exceeded")
                    elif not data.strip():
                        reason="empty-source"
                    elif data.count(b"\n")+1<min_lines:
                        # v4 applies min-lines to input files as well as clones.
                        reason="below-engine-minimum-lines"
            ent=record(item,reason,loc)
            if reason=="eligible":
                key=f"source-{len(files):06}.{ext}"
                (staging/key).write_bytes(data)
                files[key]=ent
    if seen!=set(tracked):
        raise ScanError("incomplete-git-archive")
    if not files:
        raise ScanError("no-eligible-nonempty-input")
    return files, sorted(decisions,key=lambda x:x["path"]), reasons


def _integer(value: object, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _file_key(name: str, staging: Path, files: dict) -> str:
    """Accept only the issued synthetic filename, with optional known staging prefix."""
    if not isinstance(name, str):
        raise ScanError("invalid-native-path")
    p = Path(name)
    if p.name not in files or p.parent not in (Path("."), Path(staging.name), staging):
        raise ScanError("unbound-native-path")
    return p.name


def _normalized(report: dict, files: dict, staging: Path, *, quarantine: bool = False
                ) -> tuple[list, dict, dict, list]:
    if not isinstance(report, dict) or not isinstance(report.get("duplicates"), list):
        raise ScanError("invalid-native-report")
    stats = report.get("statistics")
    if not isinstance(stats, dict) or not isinstance(stats.get("formats"), dict):
        raise ScanError("missing-native-coverage")
    sources = {}
    token_total = 0
    for name, fmt in stats["formats"].items():
        if not isinstance(fmt, dict) or not isinstance(fmt.get("sources"), dict):
            raise ScanError("missing-native-coverage")
        for path, detail in fmt["sources"].items():
            key = _file_key(path, staging, files)
            if ((name,key) in sources or not isinstance(detail,dict) or
                    not _integer(detail.get("lines"),1) or not _integer(detail.get("tokens"),1)):
                raise ScanError("bad-native-coverage")
            sources[name,key]=detail["lines"]
            token_total += detail["tokens"]
    # Embedded languages can give more than one token map per physical file.
    if {key for _,key in sources} != files.keys():
        raise ScanError("incomplete-native-coverage")
    total = stats.get("total")
    if (not isinstance(total, dict) or not all(_integer(total.get(k)) for k in
          ("sources","clones","lines","tokens","duplicatedLines","duplicatedTokens")) or
          total["sources"] != len(sources) or total["clones"] != len(report["duplicates"]) or
          total["lines"] != sum(sources.values()) or total["tokens"] != token_total or
          total["duplicatedLines"] > total["lines"] or total["duplicatedTokens"] > total["tokens"]):
        raise ScanError("inconsistent-native-statistics")
    normalized,invalid=[],[]
    source_lines={}
    for index,d in enumerate(report["duplicates"]):
        try:
            if (not isinstance(d,dict) or not _integer(d.get("lines"),1) or
                    not isinstance(d.get("format"),str)):
                raise ScanError("invalid-clone-row")
            row={"format":d["format"],"lines":d["lines"]}
            for name in ("firstFile","secondFile"):
                loc=d.get(name)
                if not isinstance(loc,dict):
                    raise ScanError("invalid-clone-location")
                key=_file_key(loc.get("name"),staging,files)
                ent=files[key]
                if (d["format"],key) not in sources:
                    raise ScanError("unbound-clone-format")
                a,b=loc.get("start"),loc.get("end")
                if not _integer(a,1) or not _integer(b,a) or b>ent["physical_lines"]:
                    raise ScanError("out-of-range-clone-location")
                if key not in source_lines:
                    source_lines[key]=(staging/key).read_bytes().split(b"\n")
                span_hash=hashlib.sha256(b"\n".join(source_lines[key][a-1:b])).hexdigest()
                row[name]={"name":ent["path"],"start":a,"end":b,"blob_sha":ent["blob"],
                           "span_sha256":span_hash}
            if _span(row["firstFile"])==_span(row["secondFile"]):
                raise ScanError("self-clone-location")
        except ScanError as e:
            if not quarantine:
                raise
            invalid.append({"native_row":index,"reason":str(e)})
        else:
            normalized.append(row)
    return normalized,total,sources,invalid


def _span(spot: dict) -> tuple:
    return spot["name"],spot["start"],spot["end"]


def _review(clones: list, files: dict) -> tuple[list, dict, int, int]:
    """Group exact linked endpoints for review, not as an equivalence decision."""
    parents = {}
    owner={r["path"]:r["component"] for r in files.values()}

    def find(k):
        parents.setdefault(k,k)
        while k != parents[k]:
            k, parents[k] = parents[k], parents[parents[k]]
        return k

    for row in clones:
        a,b=sorted(find(_span(row[k])) for k in ("firstFile","secondFile"))
        parents[b]=a
    families = Counter(find(k) for k in tuple(parents))
    deltas: dict = defaultdict(lambda: defaultdict(set))
    for row in clones:
        a,b=(_span(row[k]) for k in ("firstFile","secondFile"))
        row["cross_component"] = owner[a[0]] != owner[b[0]]
        row["linked_source_spans"] = families[find(a)]
        for path,x,y in (a,b):
            deltas[owner[path]][path].add((x,y))
    by_component: dict = defaultdict(Counter)
    for f in files.values():
        c=by_component[f["component"]]
        c["files"]+=1
        c["physical_lines"]+=f["physical_lines"]
    for c,t in by_component.items():
        touched=0
        for intervals in deltas[c].values():
            end=0
            for a,b in sorted(intervals):
                touched+=max(0,b-max(a,end+1)+1)
                end=max(end,b)
        t["touched_lines"]=touched
        t["touched_percent"]=round(100*touched/max(1,t["physical_lines"]),3)
    ranked=sorted(clones,key=lambda r:(not r["cross_component"],-r["linked_source_spans"],-r["lines"],
                                      _span(r["firstFile"]),_span(r["secondFile"])))
    return ranked,dict(by_component),len(families),sum(x["cross_component"] for x in ranked)



def compare_baseline(report: dict, baseline: Path, expected_sha: str, expected_digest: str) -> dict:
    """Compare pair signatures only to a caller-pinned, same-profile artifact."""
    try:
        if not HEX40.fullmatch(expected_sha) or baseline.stat().st_size>MAX_RAW:
            return {"status":"unverified"}
        data=baseline.read_bytes()
        if hashlib.sha256(data).hexdigest()!=expected_digest:
            return {"status":"digest-mismatch"}
        before=json.loads(data)
        keys=("profile","version","thresholds","profile_sha256","source_policy_sha256","mode")
        if (before["head_sha"]!=expected_sha or
                any(before[k]!=report[k] for k in keys) or
                before["statistics"]["total"]["clones"]!=len(before["duplicates"])):
            return {"status":"incompatible"}
        def signatures(rows):
            return Counter((r["format"],*sorted((r[k]["name"],r[k]["span_sha256"])
                           for k in ("firstFile","secondFile"))) for r in rows)
        old,new=signatures(before["duplicates"]),signatures(report["duplicates"])
        return {"status":"compared","base_sha":expected_sha,"new_pairs":sum((new-old).values()),
                "removed_or_changed_pairs":sum((old-new).values()),
                "retained_pairs":sum((old&new).values())}
    except (ValueError,KeyError,TypeError,OSError):
        return {"status":"unverified"}


def _run_scanner(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # Do not forward scanner stdout or untrusted source to workflow commands.
    with subprocess.Popen(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True) as p:
        try:
            return subprocess.CompletedProcess(args, p.wait(timeout=240))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
            raise


def scan(root: Path, output: Path, *, sha: str | None = None, command: str = "npx",
         profile: str = "pilot", sensitivity: str | None = None, executable: str | None = None,
         baseline: tuple[Path, str, str] | None = None) -> dict:
    """Maintain v1 consumer shape. Any missing proof is scanner-error, not a green empty result."""
    output.mkdir(parents=True,exist_ok=True)
    raw_destination=output/"raw"/"jscpd-report.json"
    inventory_destination=output/"raw"/"source-inventory.json"
    quarantine_destination=output/"raw"/"quarantined-report.json"
    if raw_destination.parent.is_symlink():
        raise ScanError("symlink-output-directory")
    raw_destination.parent.mkdir(exist_ok=True)
    # Clear any old success before attempting acquisition or execution.
    for old in (output/"jscpd-advisory.json",output/"jscpd-advisory.md",raw_destination,inventory_destination,quarantine_destination):
        old.unlink(missing_ok=True)
    start=monotonic()
    head="unavailable"
    evidence = {"schema":"agent-os-jscpd-advisory/1","status":"scanner-error","head_sha":head,"tool":"jscpd",
                "version":VERSION,"profile":profile,"scope":list(SCOPE) if profile=="pilot" else [],
                "limitations":LIMITATIONS,"candidate_count":0,"candidates":[],"truncated":False,
                "raw_full":False,"scan_status":"error",
                "baseline":{"status":"unavailable" if baseline else "not-requested"}}
    try:
        text=PROFILES.read_bytes()
        config=json.loads(text)
        setting=sensitivity or config["profiles"][profile]["sensitivity"]
        bounds=config["thresholds"][setting]
        head=_git(root,"rev-parse","--verify","HEAD^{commit}").decode("ascii").strip()
        policy_module=Path(sys.modules[discover.__module__].__file__)
        evidence.update(head_sha=head,requested_sha=sha or head,sensitivity=setting,thresholds=bounds,
                        profile_sha256=hashlib.sha256(text).hexdigest(),
                        source_policy_sha256=hashlib.sha256(policy_module.read_bytes()).hexdigest())
        if not HEX40.fullmatch(head) or (sha is not None and sha!=head):
            raise ScanError("stale-or-invalid-head")
        with TemporaryDirectory(prefix="jscpd-advisory-") as temp:
            stage = Path(temp)/"inputs"
            stage.mkdir()
            files,decisions,reasons=_stage(root,head,stage,profile,config,bounds["min_lines"])
            _atomic_json(inventory_destination,{"head_sha":head,"profile":profile,"entries":decisions})
            if inventory_destination.stat().st_size>MAX_INVENTORY:
                inventory_destination.unlink()
                raise ScanError("inventory-report-budget-exceeded")
            evidence.update(eligible_files=len(files),excluded_files=sum(reasons.values())-len(files),
                            input_totals=dict(reasons))
            if profile!="pilot":
                evidence["scope"]=sorted({d["component"] for d in files.values()})
            prefix=[which(executable or command) or ""]
            if not prefix[0]:
                raise ScanError("scanner-executable-missing")
            if not executable:
                prefix+=["--yes",f"jscpd@{VERSION}"]
            install_start=monotonic()
            check=subprocess.run([*prefix,"--version"],cwd=stage.parent,capture_output=True,
                                 text=True,timeout=120,check=False)
            evidence["dependency_probe_wall_seconds"]=round(monotonic()-install_start,4)
            if check.returncode:
                evidence["dependency_probe_returncode"]=check.returncode
                raise ScanError("dependency-acquisition-or-version-probe-failed")
            if check.stdout.strip()!=VERSION:
                raise ScanError("scanner-version-mismatch")
            evidence["observed_version"]=VERSION
            args=[*prefix,str(stage),"--min-lines",str(bounds["min_lines"]),
                  "--min-tokens",str(bounds["min_tokens"]),"--max-lines",str(MAX_LINES+1),
                  "--max-size","2mb","--mode","mild","--absolute","--reporters","json","--output","native","--silent"]
            scanner_start=monotonic()
            rc=_run_scanner(args,stage.parent).returncode
            evidence["scanner_wall_seconds"]=round(monotonic()-scanner_start,4)
            evidence["scanner_returncode"]=rc
            if rc:
                raise ScanError("scanner-or-install-failed")
            raw=stage.parent/"native"/"jscpd-report.json"
            if not raw.is_file():
                raise ScanError("missing-native-report")
            if raw.stat().st_size>MAX_RAW:
                raise ScanError("native-report-budget-exceeded")
            native=json.loads(raw.read_bytes(),parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
            clones,total,sources,invalid=_normalized(native,files,stage,quarantine=True)
            clones,components,groups,cross=_review(clones,files)
            if _git(root,"rev-parse","--verify","HEAD^{commit}").decode("ascii").strip()!=head:
                raise ScanError("head-changed-during-scan")
            full={"head_sha":head,"profile":profile,"version":VERSION,"thresholds":bounds,"mode":"mild",
                  "profile_sha256":evidence["profile_sha256"],
                  "source_policy_sha256":evidence["source_policy_sha256"],
                  "statistics":{"total":total,"components":components,
                                "covered_sources":[{"path":files[key]["path"],"format":fmt,"native_lines":lines}
                                                   for (fmt,key),lines in sorted(sources.items())]},
                  "duplicates":clones}
            if invalid:
                evidence.update(scan_status="incomplete", scanned_files=len(files),
                                native_report_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                                native_candidate_count=total["clones"],accepted_count=len(clones),
                                invalid_candidate_count=len(invalid))
                _atomic_json(quarantine_destination,{**full,"status":"incomplete","invalid_rows":invalid})
                if quarantine_destination.stat().st_size>MAX_RAW:
                    quarantine_destination.unlink()
                    raise ScanError("quarantine-report-budget-exceeded")
                raise ScanError(invalid[0]["reason"])
            if baseline is not None:
                evidence["baseline"]=compare_baseline(full,*baseline)
            _atomic_json(raw_destination,full)
            if raw_destination.stat().st_size>MAX_RAW:
                raw_destination.unlink()
                raise ScanError("normalized-report-budget-exceeded")
            evidence.update(status="ok",scan_status="complete",scanned_files=len(files),native_token_maps=len(sources),
                            candidate_count=len(clones),candidates=clones[:SUMMARY_LIMIT],
                            truncated=len(clones)>SUMMARY_LIMIT,raw_full=True,linked_span_groups=groups,
                            cross_component_pairs=cross,statistics=total,
                            native_report_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                            full_report_sha256=hashlib.sha256(raw_destination.read_bytes()).hexdigest(),
                            source_inventory_sha256=hashlib.sha256(inventory_destination.read_bytes()).hexdigest())
    except ScanError as e:
        evidence["detail"]=str(e)
    except subprocess.TimeoutExpired:
        evidence["detail"]="dependency-scan-or-git-timeout"
    except subprocess.CalledProcessError:
        evidence["detail"]="git-source-acquisition-failed"
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError):
        evidence["detail"]="unreadable-or-malformed-scan-evidence"
    evidence["elapsed_seconds"]=round(monotonic()-start,4)
    evidence["children_peak_rss"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    evidence["children_peak_rss_units"] = "bytes" if sys.platform=="darwin" else "KiB on Linux"
    _atomic_json(output/"jscpd-advisory.json",evidence)
    (output/"jscpd-advisory.md").write_text(
        f"# jscpd advisory\n\n- SHA: `{head}`\n- Version: {VERSION}\n- Profile: {profile}\n"
        f"- Status: {evidence['scan_status']} ({evidence.get('detail','verified file coverage')})\n"
        f"- Included / scanned: {evidence.get('eligible_files','unknown')} / {evidence.get('scanned_files','unknown')}\n"
        f"- Observed pair findings: {evidence['candidate_count'] if evidence['raw_full'] else 'unknown'}\n"
        f"- Cross-component pairs: {evidence.get('cross_component_pairs','unknown')}\n"
        f"- Complete machine-readable report: {'yes' if evidence['raw_full'] else 'no'}\n\n"
        "Findings require human review under #1729 and #2502; no code deletion is authorized.\n",
        encoding="utf-8")
    return evidence


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("tmp/jscpd-advisory"))
    parser.add_argument("--root",type=Path,default=Path("."))
    parser.add_argument("--sha")
    parser.add_argument("--profile",choices=("pilot","production","test","configuration"),default="pilot")
    parser.add_argument("--sensitivity",choices=("conservative","balanced","sensitive"))
    parser.add_argument("--executable",help="Already-installed trusted jscpd 4.0.5; no install attempt")
    parser.add_argument("--baseline",type=Path,help="Previously qualified full report")
    parser.add_argument("--baseline-sha")
    parser.add_argument("--baseline-digest")
    a=parser.parse_args()
    baseline=(a.baseline,a.baseline_sha,a.baseline_digest)
    if any(baseline) and not all(baseline):
        parser.error("baseline requires path, SHA and report digest")
    result=scan(a.root.resolve(),a.output.resolve(),sha=a.sha,profile=a.profile,sensitivity=a.sensitivity,
                executable=a.executable,baseline=baseline if a.baseline else None)
    print(json.dumps({k:v for k,v in result.items() if k not in ("candidates","scope")},sort_keys=True))
    # Advisory failures are surfaced by the existing separate quality guard.
    return 0


if __name__=="__main__":
    sys.exit(main())
