"""Optional exact-source Ruff/mypy baselines. Does not change existing CI jobs."""

from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time
import tomllib

from scripts.agent_os_ci_source_inventory import Inventory, Source, discover

VERSIONS = {"ruff": "0.17.6", "mypy": "2.4.1"}
RUFF_PROFILES = {
    "current": (),
    "correctness": ("F", "B", "E722", "BLE", "PLE", "RUF100"),
    "maintainability": ("I", "UP", "SIM", "C4", "C90"),
    "security-review": ("S",),
}
POLICY_NAMES = {"pyproject.toml", "ruff.toml", ".ruff.toml"}
MAX_OUTPUT = 16_000_000
MAX_SOURCE_BYTES = 64_000_000
MAX_INPUT_FILES = 10_000
MAX_TOOL_SECONDS = 300
MYPY_FOUND = re.compile(
    r"(?m)^LOG: +Found source: +BuildSource\(path=((?:'[^'\\]*(?:\\.[^'\\]*)*'|\"[^\"\\]*(?:\\.[^\"\\]*)*\")),"
)
MYPY_SUMMARY = re.compile(
    r"(?m)^(?:Success: no issues found in |Found (\d+) errors? in \d+ files? \(checked )(\d+) source files?\)?$"
)
MYPY_ERROR = re.compile(
    r"(?m)^([^\n]+?):(\d+)(?::\d+)?: error: .+?(?: +\[([a-z0-9-]+)\])?$"
)


class ScopeError(Exception):
    """An advisory coverage or execution failure."""


def blob_id(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def stage_sources(
    root: Path, stage: Path, inv: Inventory
) -> tuple[tuple[Source, ...], tuple[Source, ...]]:
    """Stage only committed Python and applicable configuration, rejecting partial materialization."""
    sources = tuple(
        x
        for x in inv.files
        if x.language == "python" and x.profile in {"production", "test"}
    )
    cfgs = tuple(
        x
        for x in inv.files
        if x.mode in {"100644", "100755"}
        and Path(x.path).name in POLICY_NAMES
        and any(Path(x.path).parent in Path(y.path).parents for y in sources)
    )
    if not sources or len(sources + cfgs) > MAX_INPUT_FILES:
        raise ScopeError("source-count-invalid-or-over-budget")
    total = 0
    for item in sources + cfgs:
        src = root / item.path
        if src.resolve() != src or not src.is_file():
            raise ScopeError(f"unavailable-source: {item.path}")
        size = src.stat().st_size
        total += size
        if total > MAX_SOURCE_BYTES:
            raise ScopeError("source-bytes-over-budget")
        data = src.read_bytes()
        if blob_id(data) != item.blob:
            raise ScopeError(f"source-blob-mismatch: {item.path}")
        dest = stage / item.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    for cfg in cfgs:
        p = stage / cfg.path
        doc = tomllib.loads(p.read_text(encoding="utf-8"))
        section = (
            doc.get("tool", {}).get("ruff", {}) if p.name == "pyproject.toml" else doc
        )
        extend = section.get("extend")
        if extend is not None:
            if not isinstance(extend, str) or Path(extend).is_absolute():
                raise ScopeError(f"unbound-ruff-config: {cfg.path}")
            destination = (p.parent / extend).resolve()
            cfg_paths = {stage / x.path for x in cfgs}
            # Validate every nested link once; reject paths outside verified configs.
            if destination not in cfg_paths:
                raise ScopeError(f"unbound-ruff-config: {cfg.path}")
    return sources, cfgs


def call(
    command: list[str], stage: Path, *, capture: Path, timeout: int, mypy_path: str = ""
) -> tuple[int, str, float]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("RUFF_", "MYPY", "PYTHON", "XDG_CONFIG_HOME", "XDG_CACHE_HOME")
        )
    }
    env.update(
        XDG_CONFIG_HOME=str(stage / ".isolated-config"),
        XDG_CACHE_HOME=str(stage / ".isolated-cache"),
        MYPYPATH=mypy_path,
        NO_COLOR="1",
        LC_ALL="C.UTF-8",
    )
    start = time.monotonic()
    try:
        with tempfile.TemporaryFile() as f:
            ran = subprocess.run(
                command,
                cwd=stage,
                env=env,
                stdout=f,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            f.seek(0)
            raw = f.read(MAX_OUTPUT + 1)
    except subprocess.TimeoutExpired as exc:
        raise ScopeError("scanner-timeout") from exc
    except OSError as exc:
        raise ScopeError("scanner-unavailable") from exc
    if len(raw) > MAX_OUTPUT:
        raise ScopeError("scanner-output-over-budget")
    # Stable references only: never persist a staging directory path.
    normal = raw.decode("utf-8", errors="strict").replace(str(stage) + os.sep, "")
    if command[-1] != "--show-files" and not any(
        x == "--output-format" for x in command
    ):
        prefixes = sorted({sys.prefix, sys.base_prefix}, key=len, reverse=True)
        for prefix in prefixes:
            normal = normal.replace(prefix + os.sep, "<tool-env>/")
    capture.write_text(normal, encoding="utf-8")
    return ran.returncode, normal, round(time.monotonic() - start, 4)


def ruff_result(files: tuple[str, ...], listed: str, diagnostics: str, rc: int) -> dict:
    shown = tuple(x.removeprefix("./") for x in listed.splitlines())
    expected = set(files)
    if set(shown) != expected or len(shown) != len(files):
        raise ScopeError("ruff-file-inventory-mismatch")
    try:
        rows = json.loads(diagnostics)
    except ValueError as exc:
        raise ScopeError("ruff-diagnostics-malformed") from exc
    if (
        not isinstance(rows, list)
        or rc != int(bool(rows))
        or any(
            not isinstance(x, dict)
            or x.get("filename") not in expected
            or not isinstance(x.get("code"), str)
            or not x["code"]
            for x in rows
        )
    ):
        raise ScopeError("ruff-diagnostics-malformed")
    return {
        "status": "findings" if rows else "clean",
        "analyzed_files": len(shown),
        "finding_count": len(rows),
        "by_rule": dict(sorted(Counter(x["code"] for x in rows).items())),
    }


def mypy_result(files: tuple[str, ...], text: str, rc: int) -> dict:
    target_rows = [
        ast.literal_eval(x).removeprefix("./") for x in MYPY_FOUND.findall(text)
    ]
    shown = set(target_rows)
    counts = [(int(e or 0), int(n)) for e, n in MYPY_SUMMARY.findall(text)]
    errors = MYPY_ERROR.findall(text)
    result = {
        "status": "incomplete",
        "analyzed_files": None,
        "target_receipts": len(shown),
        "finding_count": len(errors),
        "by_rule": dict(
            sorted(Counter(code or "unclassified" for _, _, code in errors).items())
        ),
    }
    expected = {x.removeprefix("./") for x in files}
    if rc not in {0, 1}:
        # With missing launcher dependencies (ImportError) mypy exits 1 with a
        # traceback, so classify that below even though the exit code is familiar.
        return dict(result, status="scanner-error", reason="mypy-unexpected-exit")
    if "Traceback (most recent call last):" in text or "INTERNAL ERROR" in text:
        return dict(result, status="scanner-error", reason="mypy-runtime-error")
    if (
        shown != expected
        or len(target_rows) != len(expected)
        or len(counts) != 1
        or counts[0][1] != len(expected)
    ):
        reason = (
            "mypy-early-abort"
            if "prevented further checking" in text
            else "mypy-target-receipt-incomplete"
        )
        return dict(result, reason=reason)
    if rc != int(bool(errors)) or counts[0][0] != len(errors):
        return dict(
            result, status="scanner-error", reason="mypy-diagnostic-receipt-mismatch"
        )
    if set(result["by_rule"]) & {"import-untyped", "import-not-found"}:
        return dict(
            result, analyzed_files=len(shown), reason="untyped-or-missing-dependencies"
        )
    return dict(
        result, analyzed_files=len(shown), status="findings" if errors else "clean"
    )


def mypy_units(sources: tuple[Source, ...]) -> dict[str, tuple[str, ...]]:
    result: dict[str, list[str]] = defaultdict(list)
    for s in sources:
        parts = Path(s.path).parts
        if parts[0] == "08_Tooling" and len(parts) > 2:
            unit = "/".join(parts[:2])
        elif parts[0] in {"src", "scripts"}:
            unit = parts[0]
        else:
            unit = s.component
        result[unit].append(s.path)
    return {key: tuple(sorted(paths)) for key, paths in sorted(result.items())}


def target_version(stage: Path, unit: str) -> str:
    for base in (unit, "."):
        p = stage / base / "pyproject.toml"
        if p.is_file():
            req = (
                tomllib.loads(p.read_text(encoding="utf-8"))
                .get("project", {})
                .get("requires-python")
            )
            if req:
                low = re.match(r"^\s*>=\s*(3\.\d+)\s*(?:,|$)", req)
                if not low:
                    raise ScopeError(f"python-version-unqualified: {unit}")
                return low.group(1)
    return "3.11"


def run_tool(
    tool: str,
    cmd: list[str],
    profile: str,
    timeout: int,
    stage: Path,
    output: Path,
    src: tuple[Source, ...],
    selected: tuple[Source, ...],
) -> dict:
    rc, version, seconds = call(
        [*cmd, "--version"],
        stage,
        capture=output / "version.log",
        timeout=min(15, timeout),
    )
    expected = VERSIONS[tool]
    if rc or not re.match(rf"^{tool} {re.escape(expected)}(?:\s|$)", version):
        raise ScopeError("scanner-version-or-startup-unqualified")
    result: dict = {
        "version": expected,
        "executions": {},
        "version_check_seconds": seconds,
    }
    runs = result["executions"]
    if tool == "ruff":
        files = tuple(s.path for s in selected)
        args = [
            *cmd,
            "check",
            "--no-cache",
            "--no-fix",
            "--force-exclude",
            "--no-respect-gitignore",
        ]
        if RUFF_PROFILES[profile]:
            args += ["--extend-select", ",".join(RUFF_PROFILES[profile])]
        rc, listed, discovery = call(
            [*args, "--show-files", "--", *files],
            stage,
            capture=output / "show-files.log",
            timeout=timeout,
        )
        if rc:
            raise ScopeError("ruff-discovery-error")
        if set(listed.splitlines()) != set(files) or len(listed.splitlines()) != len(
            files
        ):
            raise ScopeError("ruff-file-inventory-mismatch")
        rc, log, seconds = call(
            [*args, "--output-format", "json", "--", *files],
            stage,
            capture=output / "findings.json",
            timeout=timeout,
        )
        runs[profile] = dict(
            ruff_result(files, listed, log, rc),
            input_count=len(files),
            discovery_seconds=discovery,
            seconds=seconds,
            exit_code=rc,
        )
    else:
        imports = set()
        for s in src:
            parts = Path(s.path).parts
            if "src" in parts[:-1]:
                imports.add(str(stage.joinpath(*parts[: parts.index("src") + 1])))
        deadline = time.monotonic() + MAX_TOOL_SECONDS
        for i, (unit, files) in enumerate(mypy_units(selected).items()):
            try:
                remaining = int(deadline - time.monotonic())
                if remaining < 1:
                    raise ScopeError("aggregate-advisory-time-budget")
                target = target_version(stage, unit)
                args = [
                    *cmd,
                    "--config-file=",
                    "--strict",
                    "--no-incremental",
                    "--cache-dir",
                    os.devnull,
                    "--explicit-package-bases",
                    "--python-version",
                    target,
                    "--python-executable",
                    sys.executable,
                    "--no-color-output",
                    "--verbose",
                    "--",
                    *files,
                ]
                rc, log, seconds = call(
                    args,
                    stage,
                    capture=output / f"mypy-{i:03}.log",
                    timeout=min(remaining, timeout),
                    mypy_path=os.pathsep.join(sorted(imports)),
                )
                runs[unit] = dict(
                    mypy_result(files, log, rc),
                    target_python=target,
                    exit_code=rc,
                    seconds=seconds,
                    input_count=len(files),
                )
            except ScopeError as exc:
                runs[unit] = {
                    "status": "scanner-error",
                    "reason": str(exc),
                    "input_count": len(files),
                }
    statuses = {r["status"] for r in runs.values()}
    return dict(
        result,
        status=next(
            (
                s
                for s in ("scanner-error", "incomplete", "findings", "clean")
                if s in statuses
            ),
            "scanner-error",
        ),
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--head", required=True)
    p.add_argument("--tool", required=True, choices=VERSIONS)
    p.add_argument("--profile", choices=RUFF_PROFILES, default="current")
    p.add_argument(
        "--scope", choices=("production", "test", "all"), default="production"
    )
    p.add_argument("--executable", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--timeout", type=int, default=90)
    a = p.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}", a.head) or not 1 <= a.timeout <= 120:
        p.error("invalid head or timeout")
    if a.tool == "mypy" and a.profile != "current":
        p.error("mypy supports one strict profile")
    a.out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    report = {
        "schema": "agent-os-python-scope-advisory/1",
        "head_sha": a.head,
        "tool": a.tool,
        "profile": a.profile,
        "scope": a.scope,
        "status": "scanner-error",
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    try:
        inv = discover(a.root.resolve())
        if inv.head_sha != a.head:
            raise ScopeError("checkout-head-mismatch")
        report["tree_sha"] = inv.tree_sha
        with tempfile.TemporaryDirectory() as d:
            stage = Path(d).resolve()
            src, cfgs = stage_sources(a.root.resolve(), stage, inv)
            selected = tuple(s for s in src if a.scope in {"all", s.profile})
            report["sources"] = [
                {"path": s.path, "profile": s.profile, "blob": s.blob} for s in selected
            ]
            report["configs"] = [{"path": c.path, "blob": c.blob} for c in cfgs]
            if not selected:
                raise ScopeError("no-eligible-sources")
            cmd = (
                [str(a.executable.resolve())]
                if a.executable
                else [sys.executable, "-I", "-m", a.tool]
            )
            report.update(
                run_tool(
                    a.tool,
                    cmd,
                    a.profile,
                    a.timeout,
                    stage,
                    a.out.resolve(),
                    src,
                    selected,
                )
            )
        if discover(a.root.resolve()).head_sha != a.head:
            raise ScopeError("checkout-head-changed")
    except (ScopeError, ValueError, OSError) as exc:
        report.update(status="scanner-error", reason=str(exc))
    report.update(
        elapsed_seconds=round(time.monotonic() - started, 4),
        max_child_rss=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        max_child_rss_units="bytes" if sys.platform == "darwin" else "KiB",
    )
    with (a.out / "receipt.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"{a.tool} {a.scope}: {report['status']}")
    return int(report["status"] in {"scanner-error", "incomplete"})


if __name__ == "__main__":
    raise SystemExit(main())
