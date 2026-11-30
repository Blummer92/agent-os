"""Shared local scanner stub. Its authored reports test plumbing, not detection."""

import json
import os
from pathlib import Path
import re
import sys


PIN = "4.0.5"
EXPECTED_THRESHOLDS = {"conservative": (8, 60), "balanced": (5, 40), "sensitive": (3, 25)}
NPX_PREFIX = ["--yes", f"jscpd@{PIN}"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def scan_inputs(args, cwd, thresholds, *, use_npx, verify_order=False):
    """Validate the entire command tail independently of production constants."""
    if use_npx:
        require(args[:2] == NPX_PREFIX, f"unexpected npx pin: {args[:2]!r}")
        args = args[2:]
    stage = cwd / args[0]
    require(stage.is_dir(), "expected a staged input directory")
    lines, tokens = thresholds
    flags = {
        "--min-lines": str(lines), "--min-tokens": str(tokens), "--max-lines": "100001",
        "--max-size": "1000000b", "--mode": "mild", "--absolute": True,
        "--reporters": "json", "--output": "native", "--silent": True,
    }
    if verify_order:
        expected = [item for key, value in flags.items() for item in ((key,) if value is True else (key, value))]
        require(args[1:] == expected, f"unexpected scanner arguments: {args[1:]!r}")
    else:
        observed = {}
        tail = iter(args[1:])
        for flag in tail:
            require(flag in flags and flag not in observed, f"unexpected or duplicate scanner flag: {flag}")
            observed[flag] = True if flags[flag] is True else next(tail)
        require(observed == flags, f"unexpected scanner flags: {observed!r}")
    return sorted(stage.iterdir()), cwd / flags["--output"]


def native_fixture_report(paths, endpoints, *, lines, tokens, span_lines, clone_tokens, coverage=True, clone_format="python"):
    row_pairs = []
    for (a, x), (b, y) in endpoints:
        row_pairs.append({
            "format": clone_format, "lines": span_lines,
            "firstFile": {"name": str(a), "start": x, "end": x + span_lines - 1},
            "secondFile": {"name": str(b), "start": y, "end": y + span_lines - 1},
        })
    report = {"duplicates": row_pairs}
    if coverage:
        formats = {}
        for path in paths:
            ext = path.suffix[1:]
            fmt = {"py": "python", "js": "javascript", "yml": "yaml", "sh": "bash", "md": "markdown"}.get(ext, ext)
            formats.setdefault(fmt, {"sources": {}})["sources"][str(path)] = {"lines": lines, "tokens": tokens}
        report["statistics"] = {"formats": formats, "total": {
            "sources": len(paths), "clones": len(row_pairs), "lines": lines * len(paths),
            "tokens": tokens * len(paths), "duplicatedLines": span_lines if row_pairs else 0,
            "duplicatedTokens": clone_tokens if row_pairs else 0,
        }}
    return report


def write_fixture_report(path, report):
    path.mkdir()
    (path / "jscpd-report.json").write_text(json.dumps(report), encoding="utf-8")


def _apply_offline_fault(report, fault):
    if fault is None:
        return
    if fault == "duplicate-coverage":
        sources = report["statistics"]["formats"]["python"]["sources"]
        name, detail = next(iter(sources.items()))
        sources[Path(name).name] = detail.copy()
    elif fault == "wrong-totals":
        report["statistics"]["total"]["tokens"] += 1
    else:
        row = report["duplicates"][0]
        if fault == "out-of-range":
            row["secondFile"]["end"] = 122
        elif fault == "self-clone":
            row["secondFile"] = row["firstFile"].copy()
        elif fault == "unbound":
            row["secondFile"]["name"] = "source-999999.py"
        elif fault == "unbound-format":
            row["format"] = "yaml"
        else:
            raise ValueError(f"unknown fixture fault: {fault}")


def _run_executable(case):
    args = sys.argv[1:]
    if case["use_npx"]:
        require(args[:2] == NPX_PREFIX, f"unexpected npx pin: {args[:2]!r}")
    require("JSCPD_TEST_PARENT_ONLY" not in os.environ, "unfiltered subprocess environment")
    is_probe = args == (NPX_PREFIX if case["use_npx"] else []) + ["--version"]
    if case["calls"]:
        with Path(case["calls"]).open("a", encoding="utf-8") as calls:
            calls.write("version\n" if is_probe else "scan\n")
    if is_probe:
        print(case["version"])
        raise SystemExit(case["probe_exit"])
    paths, out = scan_inputs(args, Path.cwd(), case["thresholds"], use_npx=case["use_npx"], verify_order=True)
    if case["observed_args"]:
        Path(case["observed_args"]).write_text(json.dumps(args[3 if case["use_npx"] else 1:]), encoding="utf-8")
    staged = {}
    for p in paths:
        require(p.is_file() and re.fullmatch(r"source-[0-9]{6}\.[a-z0-9]+", p.name),
                f"unexpected staged entry: {p.name}")
        body = p.read_text(encoding="utf-8")
        key = body.splitlines()[0].removeprefix("# fixture: ") if body.startswith("# fixture: ") else p.name
        require(key not in staged and key in case["staged"], f"unexpected staged body: {key}")
        require((p.suffix, body) == case["staged"][key], f"wrong extension or content: {key}")
        staged[key] = p
    require(staged.keys() == case["staged"].keys(), "stage does not match the exact expected file set")
    if case["scan_exit"]:
        raise SystemExit(case["scan_exit"])
    report = native_fixture_report(
        paths, [((staged[a], x), (staged[b], y)) for a, x, b, y in case["pairs"]],
        lines=case["lines"], tokens=case["tokens"], span_lines=9, clone_tokens=30, coverage=case["coverage"],
    )
    _apply_offline_fault(report, case["fault"])
    write_fixture_report(out, report)


def fake_jscpd_executable(folder, *, staged, use_npx=False, **overrides):
    """Create the local process fixture; no imports from the production runner."""
    case = {
        "staged": staged, "use_npx": use_npx, "thresholds": EXPECTED_THRESHOLDS["conservative"],
        "pairs": (), "version": PIN, "probe_exit": 0, "scan_exit": 0, "calls": None,
        "lines": 121, "tokens": 240, "coverage": True, "fault": None, "observed_args": None,
    }
    require(overrides.keys() <= case.keys(), "unexpected executable fixture option")
    case.update(overrides)
    path = folder / ("fake-npx" if use_npx else "scanner-fixture")
    path.write_text(
        f"#!{sys.executable}\nimport runpy\n"
        f"runpy.run_path({str(Path(__file__).resolve())!r})['_run_executable']({case!r})\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return str(path)
