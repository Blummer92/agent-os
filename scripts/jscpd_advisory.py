"""Report-only jscpd runner for #3688. Git selects inputs; jscpd detects clones."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
from io import StringIO
import json
import os
import signal
from pathlib import Path, PurePosixPath
import re
from fnmatch import fnmatchcase
import resource
from shutil import which
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
import tokenize

if __package__:
    from .agent_os_ci_source_inventory import Source, discover
else:
    from agent_os_ci_source_inventory import Source, discover

PROFILE_NAMES = ("pilot", "production", "test", "configuration")
SENSITIVITIES = ("conservative", "balanced", "sensitive")
NATIVE_MODES = ("mild", "strict")
_FORMAT_EXTENSIONS = {
    "python": ("py", "pyi"), "javascript": ("js", "mjs", "cjs", "gs"),
    "typescript": ("ts", "mts", "cts"), "tsx": ("tsx",), "jsx": ("jsx",),
    "bash": ("sh", "bash", "zsh"), "html": ("html",), "css": ("css",),
    "yaml": ("yml", "yaml"),
}
SCOPE = ("scripts/agent_os_issue_acceptance", "08_Tooling/agent-os-execution-service/src")
VERSION = "4.0.5"
PROFILES = Path(__file__).with_name("jscpd-advisory-profiles.json")
MAX_RAW = 32_000_000
MAX_INVENTORY = 16_000_000
MAX_TREE = 96_000_000
MAX_FILE = 1_000_000
MAX_LINES = 100_000
MAX_UNEQUAL_SPAN_BYTES = 64 * 1024
MAX_UNEQUAL_PROOF_BYTES = 8 * 1024 * 1024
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


def _load_config(raw: bytes) -> dict:
    try:
        config = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ScanError("invalid-config-json") from exc
    if not isinstance(config, dict) or config.get("schema") != "agent-os-jscpd-profiles/1":
        raise ScanError("invalid-config-schema")
    expected = {"schema", "profiles", "thresholds", "staging_extensions",
                "extension_match", "threshold_semantics", "configuration_formats",
                "configuration_formats_scope", "unsupported_suffix_match",
                "unsupported_staging_suffixes", "comparison", "report_policy"}
    if set(config) != expected:
        raise ScanError("invalid-config-shape")
    profiles = config.get("profiles")
    if not isinstance(profiles, dict) or set(profiles) != set(PROFILE_NAMES):
        raise ScanError("invalid-config-profile")
    for rule in profiles.values():
        if not isinstance(rule, dict) or rule.get("sensitivity") not in SENSITIVITIES:
            raise ScanError("invalid-config-sensitivity")
        if rule.get("tracked_files_only") is not True:
            raise ScanError("invalid-config-tracked-only")
        for key in ("include_globs", "exclude_globs"):
            globs = rule.get(key)
            if not isinstance(globs, list) or (key == "include_globs" and not globs) or any(
                not isinstance(glob, str) or not glob or glob.startswith("/") or "\\" in glob
                or any(part in ("", ".", "..") for part in glob.split("/"))
                for glob in globs
            ):
                raise ScanError("invalid-config-glob")
    if profiles["test"].get("fixture_policy") != "inventory-classified-executable-test-support-only":
        raise ScanError("invalid-config-test-fixture-policy")
    roles = {"pilot": ["production", "non-source"], "production": ["production"],
             "test": ["test"], "configuration": ["configuration"]}
    if any(rule.get("source_roles") != roles[name] for name, rule in profiles.items()):
        raise ScanError("invalid-config-source-roles")
    thresholds = config.get("thresholds")
    if not isinstance(thresholds, dict) or set(thresholds) != set(SENSITIVITIES):
        raise ScanError("invalid-config-sensitivity")
    fields = ("min_lines", "min_tokens")
    for limits in thresholds.values():
        if not isinstance(limits, dict) or set(limits) != set(fields) or any(
            type(limits[k]) is not int or limits[k] <= 0 for k in fields
        ):
            raise ScanError("invalid-config-threshold")
    for field in fields:
        numbers = [thresholds[s][field] for s in SENSITIVITIES]
        if not numbers[0] > numbers[1] > numbers[2]:
            raise ScanError("invalid-config-threshold-order")
    extensions = config.get("staging_extensions")
    if not isinstance(extensions, dict) or set(extensions) != set(_FORMAT_EXTENSIONS) or any(
        not isinstance(exts, list) or not exts or any(
            not isinstance(ext, str) or not re.fullmatch(r"[a-z0-9]+", ext) or ext not in _FORMAT_EXTENSIONS[lang] for ext in exts
        ) or len(exts) != len(set(exts))
        for lang, exts in extensions.items()
    ):
        raise ScanError("invalid-config-extension")
    if config.get("extension_match") != "case-insensitive":
        raise ScanError("invalid-config-extension-match")
    if config.get("threshold_semantics") != {
        "operator": "and", "mode": "mild", "line_metric": "native-source-span",
        "token_metric": "native-language-tokenizer",
    }:
        raise ScanError("invalid-config-threshold-semantics")
    if config.get("configuration_formats_scope") != "configuration-profile-inputs-only":
        raise ScanError("invalid-config-configuration-scope")
    if config.get("configuration_formats") != ["yaml"]:
        raise ScanError("invalid-config-configuration-formats")
    if config.get("unsupported_suffix_match") != "basename-case-insensitive-ends-with":
        raise ScanError("invalid-config-suffix-match")
    suffixes = config.get("unsupported_staging_suffixes")
    if not isinstance(suffixes, list) or any(
        not isinstance(s, str) or not re.fullmatch(r"(?:\.[A-Za-z0-9]+)+", s) for s in suffixes
    ):
        raise ScanError("invalid-config-unsupported-suffix")
    if config.get("comparison") != {
        "within_selected_profile_only": True,
        "expanded_precedence": ["configuration", "test", "production"],
        "pilot": "independent-explicit-selection",
    }:
        raise ScanError("invalid-config-comparison-policy")
    report = config.get("report_policy")
    if not isinstance(report, dict) or set(report) != {"report_only", "merge_authority"} or (
        report["report_only"] is not True or report["merge_authority"] is not False
    ):
        raise ScanError("invalid-config-report-policy")
    config["unsupported_staging_suffixes"] = sorted({s.casefold() for s in suffixes})
    return config


def _matches_path(path: str, rule: dict) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in rule["include_globs"]) and not any(
        fnmatchcase(path, pattern) for pattern in rule["exclude_globs"]
    )


def classify(src: Source, profile: str, config: dict) -> tuple[str | None, str]:
    if PurePosixPath(src.path).name.casefold().endswith(tuple(config["unsupported_staging_suffixes"])):
        return None,"non-executable-declaration-or-generated-output"
    if profile not in PROFILE_NAMES:
        raise ScanError("invalid-config-profile")
    if profile != "pilot":
        owner = next((name for name in config["comparison"]["expanded_precedence"]
                      if src.profile in config["profiles"][name]["source_roles"]
                      and _matches_path(src.path, config["profiles"][name])), None)
        if owner != profile:
            return None, src.reason if src.profile in ("excluded", "review", "non-source") else "other-profile"
    rule = config["profiles"][profile]
    if not _matches_path(src.path, rule):
        return None, "other-profile"
    if src.profile not in rule["source_roles"]:
        return None, src.reason if src.profile in ("excluded", "review", "non-source") else "other-profile"
    if src.profile == "non-source":
        return ("md", "eligible") if src.path.lower().endswith(".md") else (None, src.reason)
    if profile=="configuration" and src.language not in config["configuration_formats"]:
        return None,"configuration-tokenizer-unqualified"
    ext = PurePosixPath(src.path).suffix.lower().removeprefix(".")
    aliases = config["staging_extensions"].get(src.language, ())
    if ext in aliases or (not ext and src.language == "bash"):
        return _FORMAT_EXTENSIONS[src.language][0], "eligible"
    return None, "unsupported-scanner-format"


def _blob(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def _atomic_write(path: Path, write) -> None:
    temp = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            write(f)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _atomic_json(path: Path, data: object) -> None:
    def write(stream):
        json.dump(data, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    _atomic_write(path, write)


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
    directories = {str(parent) for name in tracked for parent in PurePosixPath(name).parents if str(parent) != "."}
    with tarfile.open(archive, mode="r:") as source:
        for m in source:
            if m.isdir() and m.name in directories:
                continue
            if not m.isfile() or m.name not in tracked:
                raise ScanError("unexpected-git-archive-member")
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
                    elif loc < min_lines:
                        # v4 applies min-lines to input files as well as clones.
                        reason="below-engine-minimum-lines"
            ent=record(item,reason,loc)
            if reason=="eligible":
                if not isinstance(ext, str) or not re.fullmatch(r"[a-z0-9]+", ext):
                    raise ScanError("invalid-staging-extension")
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



def _quarantine_coordinates(clone: object, files: dict, staging: Path) -> dict:
    # Retain bounded, source-bound coordinates without copying native paths or fragments.
    def line(value: object) -> bool:
        return _integer(value, 0) and value <= 2_147_483_647

    details: dict = {}
    if not isinstance(clone, dict):
        return details
    if line(clone.get("lines")):
        details["reported_lines"] = clone["lines"]
    for side in ("firstFile", "secondFile"):
        endpoint = clone.get(side)
        if not isinstance(endpoint, dict):
            continue
        try:
            source = files[_file_key(endpoint.get("name"), staging, files)]
        except ScanError:
            continue
        details[side] = {"name": source["path"], "blob_sha": source["blob"],
                         "physical_lines": source["physical_lines"]}
        for key in ("start", "end"):
            if line(endpoint.get(key)):
                details[side][key] = endpoint[key]
    return details


def _python_span_tokens(source: bytes, start: int, end: int, *,
                        ignore_continuation_newlines: bool = False) -> tuple | None:
    """Use full-source token context; never reinterpret text inside a multiline token."""
    try:
        text = source.decode("utf-8")
        result = []
        for token in tokenize.generate_tokens(StringIO(text).readline):
            if token.start[0] > end:
                break
            if token.end[0] < start:
                continue
            if token.start[0] < start or token.end[0] > end or token.type == tokenize.ERRORTOKEN:
                return None
            if token.type == tokenize.NL and (
                ignore_continuation_newlines or not token.line.strip(" \t\r\n")
            ):
                continue
            result.append((token.type, token.string))
    except (UnicodeError, SyntaxError, tokenize.TokenError):
        return None
    return tuple(result) if any(kind == tokenize.NAME for kind, _ in result) else None


def _verified_unequal_python_spans(left: tuple, right: tuple) -> bool:
    left_bytes, left_range, left_fragment = left
    right_bytes, right_range, right_fragment = right
    if sum(bool(line.strip(b" \t\r")) for line in left_fragment.split(b"\n")) != sum(
        bool(line.strip(b" \t\r")) for line in right_fragment.split(b"\n")
    ):
        return False
    tokens = _python_span_tokens(left_bytes, *left_range)
    return tokens is not None and tokens == _python_span_tokens(right_bytes, *right_range)


def _token_match_proof(left: tuple, right: tuple, min_tokens: int) -> dict | None:
    """Prove a complete bounded Python token match, not equal physical lines."""
    def tokens(side: tuple) -> tuple | None:
        source, coordinates, _ = side
        return _python_span_tokens(source, *coordinates, ignore_continuation_newlines=True)

    observed = tokens(left)
    if observed is None or observed != tokens(right):
        return None
    # Do not let whitespace, indentation events or comments satisfy the token
    # floor. Still compare comments and Python-significant layout above.
    count = sum(kind in {tokenize.NAME, tokenize.NUMBER, tokenize.STRING, tokenize.OP}
                for kind, _ in observed)
    if count < min_tokens:
        return None
    return {
        "token_count": count,
        "token_sha256": hashlib.sha256(
            json.dumps(observed, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        ).hexdigest(),
    }


def _normalized(report: dict, files: dict, staging: Path, *, quarantine: bool = False,
                token_matches: list | None = None, min_tokens: int = 60,
                embedded_matches: list | None = None
                ) -> tuple[list, dict, dict, list]:
    if not isinstance(report, dict) or not isinstance(report.get("duplicates"), list):
        raise ScanError("invalid-native-report")
    stats = report.get("statistics")
    if not isinstance(stats, dict) or not isinstance(stats.get("formats"), dict):
        raise ScanError("missing-native-coverage")
    sources = {}
    clone_sources = set()
    token_total = 0
    for name, fmt in stats["formats"].items():
        if not isinstance(fmt, dict) or not isinstance(fmt.get("sources"), dict):
            raise ScanError("missing-native-coverage")
        for path, detail in fmt["sources"].items():
            key = _file_key(path, staging, files)
            if ((name,key) in sources or not isinstance(detail,dict) or
                    not _integer(detail.get("lines")) or not _integer(detail.get("tokens"))):
                raise ScanError("bad-native-coverage")
            # v4 token maps report last minus first, so a singleton map may
            # have zero extent. It proves presence but cannot substantiate a clone.
            sources[name,key]=detail["lines"]
            if detail["lines"] > 0 and detail["tokens"] > 0:
                clone_sources.add((name, key))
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
    seen_spans = set()
    source_lines={}
    proof_bytes_left = MAX_UNEQUAL_PROOF_BYTES
    for index,d in enumerate(report["duplicates"]):
        try:
            if (not isinstance(d,dict) or not _integer(d.get("lines"),1) or
                    not isinstance(d.get("format"),str)):
                raise ScanError("invalid-clone-row")
            row={"format":d["format"],"lines":d["lines"]}
            fragments = []
            locations = []
            token_proof = None
            embedded = embedded_matches is not None and _is_embedded_row(d, staging, files, clone_sources)
            for name in ("firstFile","secondFile"):
                loc=d.get(name)
                if not isinstance(loc,dict):
                    raise ScanError("invalid-clone-location")
                key=_file_key(loc.get("name"),staging,files)
                ent=files[key]
                if (d["format"],key) not in clone_sources or not (embedded or _format_matches(key,d["format"])):
                    raise ScanError("unbound-clone-format")
                a,b=loc.get("start"),loc.get("end")
                if not _integer(a,1) or not _integer(b,a) or b>ent["physical_lines"]:
                    raise ScanError("out-of-range-clone-location")
                if name == "firstFile" and b - a + 1 != row["lines"]:
                    raise ScanError("clone-span-length-mismatch")
                if key not in source_lines:
                    staged = staging / key
                    if staged.is_symlink() or not staged.is_file():
                        raise ScanError("staged-clone-blob-mismatch")
                    with staged.open("rb") as stream:
                        data = stream.read(MAX_FILE + 1)
                    if len(data) > MAX_FILE or _blob(data) != ent["blob"]:
                        raise ScanError("staged-clone-blob-mismatch")
                    source_lines[key] = data.split(b"\n")
                fragment = b"\n".join(source_lines[key][a-1:b])
                fragments.append(fragment)
                locations.append((key, a, b))
                span_hash=hashlib.sha256(fragment).hexdigest()
                row[name]={"name":ent["path"],"start":a,"end":b,"blob_sha":ent["blob"],
                           "span_sha256":span_hash}
            second = row["secondFile"]
            embedded = embedded and not _same_contiguous_code(*fragments)
            if not embedded and second["end"] - second["start"] + 1 != row["lines"]:
                if row["format"] != "python" or any(
                    len(fragment) > MAX_UNEQUAL_SPAN_BYTES for fragment in fragments
                ):
                    raise ScanError("clone-span-length-mismatch")
                size = sum((staging / key).stat().st_size for key, _, _ in locations)
                if size > proof_bytes_left:
                    raise ScanError("clone-span-length-mismatch")
                proof_bytes_left -= size
                proof = [
                    (b"\n".join(source_lines[key]), (start, end), fragment)
                    for (key, start, end), fragment in zip(locations, fragments, strict=True)
                ]
                if not _verified_unequal_python_spans(*proof):
                    if token_matches is not None:
                        token_proof = _token_match_proof(*proof, min_tokens)
                    if token_proof is None:
                        raise ScanError("clone-span-length-mismatch")
            if _span(row["firstFile"])==_span(row["secondFile"]):
                raise ScanError("self-clone-location")
        except ScanError as e:
            if not quarantine:
                raise
            detail = {"native_row": index, "reason": str(e)}
            if len(invalid) < SUMMARY_LIMIT:
                detail.update(_quarantine_coordinates(d, files, staging))
            invalid.append(detail)
        else:
            signature = tuple(sorted(_span(row[k]) for k in ("firstFile","secondFile")))
            if signature not in seen_spans:
                seen_spans.add(signature)
                if embedded:
                    row["reported_first_lines"] = row.pop("lines")
                    embedded_matches.append(row)
                elif token_proof is None:
                    normalized.append(row)
                else:
                    row["reported_first_lines"] = row.pop("lines")
                    token_matches.append({**row, **token_proof})
    return normalized,total,sources,invalid


def _is_embedded_row(row: dict, staging: Path, files: dict, clone_sources: set) -> bool:
    """A JavaScript row between JSX hosts that the scanner also covered as a whole.

    The engine gives the ``{...}`` expressions of a TSX/JSX file a second token
    map without the markup between them. Such a row can therefore join
    expressions across different markup.
    """
    if row["format"] != "javascript":
        return False
    for side in ("firstFile", "secondFile"):
        if not isinstance(row.get(side), dict):
            return False
        key = _file_key(row[side].get("name"), staging, files)
        host = PurePosixPath(key).suffix.removeprefix(".")
        if host not in ("tsx", "jsx") or (host, key) not in clone_sources:
            return False
    return True


def _same_contiguous_code(left: bytes, right: bytes) -> bool:
    """Whether the lines inside both spans agree; outer lines can be shared with other code."""
    a, b = left.split(b"\n"), right.split(b"\n")
    return len(a) == len(b) and a[1:-1] == b[1:-1]


def _format_matches(key: str, fmt: str) -> bool:
    extension = PurePosixPath(key).suffix.removeprefix(".")
    primary = {options[0]: language for language, options in _FORMAT_EXTENSIONS.items()}
    if extension == "md":
        return fmt == "markdown" or fmt in _FORMAT_EXTENSIONS
    if extension == "html":
        return fmt in {"html", "javascript", "css"}
    return primary.get(extension) == fmt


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



def pair_signature(row: dict) -> tuple:
    """Position-independent identity of one clone pair: format, paths and exact text."""
    return (row["format"],*sorted((row[k]["name"],row[k]["span_sha256"])
                                  for k in ("firstFile","secondFile")))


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
            return Counter(map(pair_signature, rows))
        old,new=signatures(before["duplicates"]),signatures(report["duplicates"])
        return {"status":"compared","base_sha":expected_sha,"new_pairs":sum((new-old).values()),
                "removed_or_changed_pairs":sum((old-new).values()),
                "retained_pairs":sum((old&new).values())}
    except (ValueError,KeyError,TypeError,OSError):
        return {"status":"unverified"}


def _scanner_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items()
            if k in ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "SYSTEMROOT", "WINDIR")}


def _run_scanner(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # Do not forward scanner stdout or untrusted source to workflow commands.
    with subprocess.Popen(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=_scanner_env(),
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
         baseline: tuple[Path, str, str] | None = None, mode: str | None = None) -> dict:
    """Maintain v1 consumer shape. Any missing proof is scanner-error, not a green empty result."""
    raw_destination=output/"raw"/"jscpd-report.json"
    inventory_destination=output/"raw"/"source-inventory.json"
    quarantine_destination=output/"raw"/"quarantined-report.json"
    output_ready = False
    start=monotonic()
    head="unavailable"
    evidence = {"schema":"agent-os-jscpd-advisory/1","status":"scanner-error","head_sha":head,"tool":"jscpd",
                "version":VERSION,"profile":profile,"scope":list(SCOPE) if profile=="pilot" else [],
                "limitations":LIMITATIONS,"candidate_count":0,"candidates":[],"truncated":False,
                "raw_full":False,"scan_status":"error", "report_only":True, "merge_authority":False,
                "baseline":{"status":"unavailable" if baseline else "not-requested"}}
    try:
        if output.is_symlink():
            raise ScanError("symlink-output-directory")
        output.mkdir(parents=True, exist_ok=True)
        if raw_destination.parent.is_symlink():
            raise ScanError("symlink-output-directory")
        raw_destination.parent.mkdir(exist_ok=True)
        # Never leave a previous success at a safe output destination.
        for old in (output/"jscpd-advisory.json",output/"jscpd-advisory.md",
                    raw_destination,inventory_destination,quarantine_destination):
            old.unlink(missing_ok=True)
        output_ready = True
        head=_git(root,"rev-parse","--verify","HEAD^{commit}").decode("ascii").strip()
        evidence.update(head_sha=head, requested_sha=sha or head)
        if not HEX40.fullmatch(head) or (sha is not None and sha != head):
            raise ScanError("stale-or-invalid-head")
        text=PROFILES.read_bytes()
        config=_load_config(text)
        if profile not in PROFILE_NAMES:
            raise ScanError("invalid-config-profile")
        setting=config["profiles"][profile]["sensitivity"] if sensitivity is None else sensitivity
        if setting not in SENSITIVITIES:
            raise ScanError("invalid-config-sensitivity")
        active_mode = config["threshold_semantics"]["mode"] if mode is None else mode
        if active_mode not in NATIVE_MODES:
            raise ScanError("invalid-native-mode")
        evidence["mode"] = active_mode
        bounds=config["thresholds"][setting]
        policy_module=Path(sys.modules[discover.__module__].__file__)
        evidence.update(head_sha=head,requested_sha=sha or head,sensitivity=setting,thresholds=bounds,
                        profile_sha256=hashlib.sha256(text).hexdigest(),
                        source_policy_sha256=hashlib.sha256(policy_module.read_bytes()).hexdigest())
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
                                 text=True,timeout=120,check=False,stdin=subprocess.DEVNULL,env=_scanner_env())
            evidence["dependency_probe_wall_seconds"]=round(monotonic()-install_start,4)
            if check.returncode:
                evidence["dependency_probe_returncode"]=check.returncode
                raise ScanError("dependency-acquisition-or-version-probe-failed")
            observed = check.stdout.strip()
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", observed):
                raise ScanError("invalid-scanner-version-output")
            evidence["observed_version"] = observed
            if observed != VERSION:
                raise ScanError("scanner-version-mismatch")
            args=[*prefix,str(stage),"--min-lines",str(bounds["min_lines"]),
                  "--min-tokens",str(bounds["min_tokens"]),"--max-lines",str(MAX_LINES+1),
                  "--max-size",f"{MAX_FILE}b","--mode",active_mode,"--absolute","--reporters","json","--output","native","--silent"]
            scanner_start=monotonic()
            rc=_run_scanner(args,stage.parent).returncode
            if _git(root,"rev-parse","--verify","HEAD^{commit}").decode("ascii").strip()!=head:
                raise ScanError("head-changed-during-scan")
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
            token_matches = []
            embedded_matches = []
            clones,total,sources,invalid=_normalized(
                native, files, stage, quarantine=True,
                token_matches=token_matches if active_mode == "mild" else None,
                min_tokens=bounds["min_tokens"],
                embedded_matches=embedded_matches if active_mode == "strict" else None,
            )
            clones,components,groups,cross=_review(clones,files)
            full={"head_sha":head,"profile":profile,"version":VERSION,"thresholds":bounds,"mode":active_mode,
                  "profile_sha256":evidence["profile_sha256"],
                  "source_policy_sha256":evidence["source_policy_sha256"],
                  "statistics":{"total":dict(total,clones=len(clones)), "native_total":total, "components":components,
                                "covered_sources":[{"path":files[key]["path"],"format":fmt,"native_lines":lines}
                                                   for (fmt,key),lines in sorted(sources.items())]},
                  "duplicates":clones}
            if token_matches:
                full["verified_token_matches"] = token_matches
                evidence["verified_token_match_count"] = len(token_matches)
            if embedded_matches:
                full["embedded_expression_matches"] = embedded_matches
                evidence["embedded_expression_match_count"] = len(embedded_matches)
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
                            native_candidate_count=total["clones"], duplicate_clone_count=total["clones"]-len(clones)-len(token_matches)-len(embedded_matches),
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
    if not output_ready:
        return evidence
    summary = (
        f"# jscpd advisory\n\n- SHA: `{head}`\n- Version: {VERSION}\n- Profile: {profile}\n"
        f"- Status: {evidence['scan_status']} ({evidence.get('detail','verified file coverage')})\n"
        f"- Included / scanned: {evidence.get('eligible_files','unknown')} / {evidence.get('scanned_files','unknown')}\n"
        f"- Observed pair findings: {evidence['candidate_count'] if evidence['raw_full'] else 'unknown'}\n"
        f"- Verified token-only pairs: {evidence.get('verified_token_match_count', 0)}\n"
        f"- Cross-component pairs: {evidence.get('cross_component_pairs','unknown')}\n"
        f"- Complete machine-readable report: {'yes' if evidence['raw_full'] else 'no'}\n\n"
        "Findings require human review under #1729 and #2502; no code deletion is authorized.\n"
    )
    try:
        _atomic_write(output/"jscpd-advisory.md", lambda stream: stream.write(summary))
        _atomic_json(output/"jscpd-advisory.json",evidence)
    except OSError:
        evidence.update(status="scanner-error", scan_status="error", raw_full=False,
                        detail="advisory-output-write-failed")
    return evidence


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("tmp/jscpd-advisory"))
    parser.add_argument("--root",type=Path,default=Path("."))
    parser.add_argument("--sha")
    parser.add_argument("--profile",choices=PROFILE_NAMES,default="pilot")
    parser.add_argument("--sensitivity",choices=SENSITIVITIES)
    parser.add_argument("--mode", choices=NATIVE_MODES, help="Explicit diagnostic mode; default is the profile mode")
    parser.add_argument("--executable",help="Already-installed trusted jscpd 4.0.5; no install attempt")
    parser.add_argument("--baseline",type=Path,help="Previously qualified full report")
    parser.add_argument("--baseline-sha")
    parser.add_argument("--baseline-digest")
    a=parser.parse_args()
    baseline=(a.baseline,a.baseline_sha,a.baseline_digest)
    if any(baseline) and not all(baseline):
        parser.error("baseline requires path, SHA and report digest")
    result=scan(a.root.resolve(),a.output.absolute(),sha=a.sha,profile=a.profile,sensitivity=a.sensitivity,
                executable=a.executable,baseline=baseline if a.baseline else None,mode=a.mode)
    print(json.dumps({k:v for k,v in result.items() if k not in ("candidates","scope")},sort_keys=True))
    # Advisory failures are surfaced by the existing separate quality guard.
    return 0


if __name__=="__main__":
    sys.exit(main())
