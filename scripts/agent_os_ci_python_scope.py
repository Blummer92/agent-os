"""Optional exact-source Ruff/mypy baselines. Does not change existing CI jobs."""

from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from collections.abc import Collection
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from typing import Any

resource: Any
try:
    import resource
except ImportError:  # Not available on Windows.
    resource = None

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
MAX_FILE_BYTES = 8_000_000
REGULAR_MODES = {"100644", "100755"}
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


def _inventory_parts(path: str) -> tuple[str, ...]:
    if (
        not isinstance(path, str)
        or "\\" in path
        or PureWindowsPath(path).drive
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in path)
    ):
        raise ScopeError("unsafe-inventory-path")
    return tuple(path.split("/"))


def stage_sources(
    root: Path, stage: Path, inv: Inventory
) -> tuple[tuple[Source, ...], tuple[Source, ...]]:
    """Stage only committed Python and applicable configuration, rejecting partial materialization."""
    paths = {item.path: _inventory_parts(item.path) for item in inv.files}
    if len(paths) != len(inv.files):
        raise ScopeError("duplicate-inventory-path")
    sources = tuple(
        x
        for x in inv.files
        if x.language == "python" and x.profile in {"production", "test"}
    )
    source_parents = {
        parent for source in sources for parent in Path(source.path).parents
    }
    cfgs = tuple(
        x
        for x in inv.files
        if paths[x.path][-1] in POLICY_NAMES and Path(x.path).parent in source_parents
    )
    if not sources or len(sources + cfgs) > MAX_INPUT_FILES:
        raise ScopeError("source-count-invalid-or-over-budget")
    root, stage = root.resolve(), stage.resolve()
    total = 0
    for item in sources + cfgs:
        if item.mode not in REGULAR_MODES:
            raise ScopeError(f"source-mode-invalid: {item.path}")
        src = root.joinpath(*paths[item.path])
        dest = stage.joinpath(*paths[item.path])
        if dest.resolve() != dest or not dest.is_relative_to(stage):
            raise ScopeError(f"unsafe-stage-destination: {item.path}")
        if src.resolve() != src or not src.is_file():
            raise ScopeError(f"unavailable-source: {item.path}")
        size = src.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ScopeError(f"source-file-over-budget: {item.path}")
        if size > MAX_SOURCE_BYTES - total:
            raise ScopeError("source-bytes-over-budget")
        with src.open("rb") as stream:
            data = stream.read(min(MAX_FILE_BYTES, MAX_SOURCE_BYTES - total) + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ScopeError(f"source-file-over-budget: {item.path}")
        total += len(data)
        if total > MAX_SOURCE_BYTES:
            raise ScopeError("source-bytes-over-budget")
        if blob_id(data) != item.blob:
            raise ScopeError(f"source-blob-mismatch: {item.path}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    _validate_ruff_configs(stage, cfgs)
    return sources, cfgs


# Ruff 0.17.6's path-bearing settings (from its pinned CLI schema).
_RUFF_PATH_LISTS = {
    "analyze.exclude",
    "exclude",
    "extend-exclude",
    "extend-include",
    "format.exclude",
    "include",
    "lint.exclude",
    "namespace-packages",
    "src",
}
_RUFF_PATH_MAPS = {
    "lint.extend-per-file-ignores",
    "lint.per-file-ignores",
    "per-file-target-version",
    # Deprecated top-level aliases accepted by Ruff.
    "extend-per-file-ignores",
    "per-file-ignores",
}
_RUFF_CODE_LITERAL_LISTS = {
    "lint.flake8-bandit.hardcoded-tmp-directory",
    "lint.flake8-bandit.hardcoded-tmp-directory-extend",
}


def _config_value(
    value: object, cfg: Path, stage: Path, *, extend: bool = False
) -> Path:
    failure = f"unbound-ruff-config: {cfg.relative_to(stage)}"
    if not isinstance(value, str) or not value.strip():
        raise ScopeError(failure)
    if (
        value.startswith(("/", "~"))
        or PureWindowsPath(value).drive
        or "\\" in value
        or "$" in value
        or "%" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise ScopeError(failure)
    # Other fields can carry globs. Do not accept parent segments hidden in a
    # glob alternative; an explicit extends link can traverse only within stage.
    if (
        not extend
        and re.search(r"(?:^|[/,{])\.\.(?:$|[/,}])", value)
        or extend
        and any(flag in value for flag in "*?{[]")
    ):
        raise ScopeError(failure)
    resolved = (cfg.parent / value).resolve()
    if not resolved.is_relative_to(stage):
        raise ScopeError(failure)
    return resolved


def _validate_ruff_configs(stage: Path, cfgs: tuple[Source, ...]) -> None:
    cfg_paths = {stage / cfg.path for cfg in cfgs}
    extends: dict[Path, Path] = {}

    def inspect(section: dict[str, Any], path: Path, prefix: str = "") -> None:
        for key, value in section.items():
            setting = prefix + key
            failure = f"unbound-ruff-config: {path.relative_to(stage)} ({setting})"
            if setting == "extend":
                destination = _config_value(value, path, stage, extend=True)
                if destination not in cfg_paths:
                    raise ScopeError(failure)
                extends[path] = destination
            elif setting == "cache-dir":
                _config_value(value, path, stage)
            elif setting in _RUFF_PATH_LISTS:
                if not isinstance(value, list):
                    raise ScopeError(failure)
                for item in value:
                    _config_value(item, path, stage)
            elif (
                setting in _RUFF_PATH_MAPS or setting == "analyze.include-dependencies"
            ):
                if not isinstance(value, dict):
                    raise ScopeError(failure)
                for pattern, mapped in value.items():
                    _config_value(
                        (
                            pattern.removeprefix("!")
                            if setting in _RUFF_PATH_MAPS
                            else pattern
                        ),
                        path,
                        stage,
                    )
                    if setting == "analyze.include-dependencies":
                        if not isinstance(mapped, list):
                            raise ScopeError(failure)
                        for item in mapped:
                            _config_value(item, path, stage)
            elif setting in _RUFF_CODE_LITERAL_LISTS:
                # These match strings in source code; they never open those paths.
                if not isinstance(value, list) or any(
                    not isinstance(item, str)
                    or not item.strip()
                    or any(ord(char) < 32 for char in item)
                    for item in value
                ):
                    raise ScopeError(failure)
            elif isinstance(value, dict):
                inspect(value, path, setting + ".")

    for path in sorted(cfg_paths):
        doc: Any = tomllib.loads(path.read_text(encoding="utf-8"))
        if path.name == "pyproject.toml":
            tool = doc.get("tool", {})
            doc = tool.get("ruff", {}) if isinstance(tool, dict) else None
        if not isinstance(doc, dict):
            raise ScopeError(f"unbound-ruff-config: {path.relative_to(stage)}")
        inspect(doc, path)

    checked: set[Path] = set()
    for path in extends:
        chain: set[Path] = set()
        here = path
        while here in extends and here not in checked:
            if here in chain:
                raise ScopeError(f"ruff-config-extend-cycle: {path.relative_to(stage)}")
            chain.add(here)
            here = extends[here]
        checked.update(chain)


def _scanner_env(stage: Path, mypy_path: str) -> dict[str, str]:
    blocked_prefixes = (
        "RUFF_",
        "MYPY",
        "PYTHON",
        "XDG_",
        "LD_",
        "DYLD_",
        "VIRTUAL_ENV",
        "CONDA_",
        "PYENV_",
        "UV_",
        "GIT_",
    )
    blocked_keys = {
        "PATH",
        "LIBRARY_PATH",
        "LIBPATH",
        "SHLIB_PATH",
        "FORCE_COLOR",
        "__PYVENV_LAUNCHER__",
    }
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in blocked_keys
        and not key.upper().startswith(blocked_prefixes)
    }
    env.update(
        PATH=os.pathsep.join(
            part for part in os.defpath.split(os.pathsep) if os.path.isabs(part)
        ),
        XDG_CONFIG_HOME=str(stage / ".isolated-config"),
        XDG_CACHE_HOME=str(stage / ".isolated-cache"),
        MYPYPATH=mypy_path,
        NO_COLOR="1",
        LC_ALL="C.UTF-8",
    )
    if os.name == "nt":
        env["APPDATA"] = env["XDG_CONFIG_HOME"]
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    return env


def call(
    command: list[str], stage: Path, *, timeout: float, mypy_path: str = ""
) -> tuple[int, str, float]:
    start = time.monotonic()
    limit = start + timeout
    chunks: queue.Queue[bytes | OSError] = queue.Queue(maxsize=2)
    stop = threading.Event()
    raw = bytearray()
    try:
        process = subprocess.Popen(
            command,
            cwd=stage,
            env=_scanner_env(stage, mypy_path),
            bufsize=0,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, ValueError) as exc:
        raise ScopeError("scanner-unavailable") from exc
    assert process.stdout is not None
    output = process.stdout

    def deliver(chunk: bytes | OSError) -> None:
        while not stop.is_set():
            try:
                chunks.put(chunk, timeout=0.05)
                return
            except queue.Full:
                pass

    def read() -> None:
        try:
            while not stop.is_set():
                chunk = output.read(min(65_536, MAX_OUTPUT + 1))
                deliver(chunk)
                if not chunk:
                    return
        except (OSError, ValueError) as exc:
            deliver(OSError(str(exc)))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        while True:
            remaining = limit - time.monotonic()
            if remaining <= 0:
                raise ScopeError("scanner-timeout")
            try:
                chunk = chunks.get(timeout=remaining)
            except queue.Empty as exc:
                raise ScopeError("scanner-timeout") from exc
            if isinstance(chunk, OSError):
                raise ScopeError("scanner-output-read-error") from chunk
            if not chunk:
                break
            if len(raw) + len(chunk) > MAX_OUTPUT:
                raise ScopeError("scanner-output-over-budget")
            raw.extend(chunk)
        try:
            rc = process.wait(timeout=max(0, limit - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise ScopeError("scanner-timeout") from exc
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ScopeError("scanner-output-decode-invalid") from exc
        return rc, text, round(time.monotonic() - start, 4)
    finally:
        stop.set()
        try:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired as exc:
                    raise ScopeError("scanner-cleanup-timeout") from exc
        finally:
            reader.join(timeout=0.2)
            output.close()


def _slash(path: str) -> str:
    return path.replace("\\", "/")


def _target_path(path: str, stage: Path | None) -> str:
    normalized = _slash(path)
    if stage is not None:
        normalized = normalized.removeprefix(_slash(str(stage)).rstrip("/") + "/")
    return normalized.removeprefix("./")


def _redact(text: str, stage: Path, command: list[str]) -> str:
    executable = Path(command[0])
    roots = (
        ()
        if not executable.is_absolute()
        else (
            str(
                executable.parent.parent
                if executable.parent.name.lower() in {"bin", "scripts"}
                else executable.parent
            ),
        )
    )
    prefixes = [(str(stage), "<stage>")]
    prefixes.extend(
        (item, "<tool-env>")
        for item in sorted({sys.prefix, sys.base_prefix, *roots}, key=len, reverse=True)
    )
    for prefix, marker in prefixes:
        # Across mixed Windows/Unix separators, match whole paths, not a peer
        # whose basename happens to start with the staging/environment name.
        parts = _slash(prefix).rstrip("/").split("/")
        if not any(parts):
            continue
        root_match = r"[/\\]+".join(map(re.escape, parts))
        leading = "" if marker == "<stage>" else "<tool-env>/"
        text = re.sub(root_match + r"[/\\]+", leading, text)
        text = re.sub(
            root_match + r"(?=$|[\s'\":;),\]\}])",
            marker,
            text,
        )
    return text


def _capture(
    path: Path, data: str, stage: Path, command: list[str], *, json_data: bool = False
) -> None:
    if json_data:

        def visit(value: Any) -> Any:
            if isinstance(value, str):
                return _redact(value, stage, command)
            if isinstance(value, list):
                return [visit(item) for item in value]
            if isinstance(value, dict):
                return {key: visit(item) for key, item in value.items()}
            return value

        data = json.dumps(visit(json.loads(data)), indent=2, sort_keys=True) + "\n"
    else:
        data = _redact(data, stage, command)
    path.write_text(data, encoding="utf-8")


def _matches_source_roster(
    expected: Collection[str], observed: Collection[str]
) -> bool:
    # Set equality alone misses duplicate source receipts in scanner output.
    return len(observed) == len(expected) and set(observed) == set(expected)


def _require_ruff_files(expected: tuple[str, ...], shown: list[str]) -> None:
    if not _matches_source_roster(expected, shown):
        raise ScopeError("ruff-file-inventory-mismatch")


def _ruff_location(value: object) -> tuple[int, int] | None:
    if not isinstance(value, dict):
        return None
    row, column = value.get("row"), value.get("column")
    if type(row) is int and row > 0 and type(column) is int and column > 0:
        return row, column
    return None


def ruff_result(
    files: tuple[str, ...],
    listed: str,
    diagnostics: str,
    rc: int,
    *,
    stage: Path | None = None,
) -> dict[str, Any]:
    shown = [_target_path(x, stage) for x in listed.splitlines()]
    _require_ruff_files(files, shown)
    expected = set(files)
    try:
        rows = json.loads(diagnostics)
    except ValueError as exc:
        raise ScopeError("ruff-diagnostics-malformed") from exc
    if not isinstance(rows, list) or rc != int(bool(rows)):
        raise ScopeError("ruff-diagnostics-malformed")
    for row in rows:
        if not isinstance(row, dict):
            raise ScopeError("ruff-diagnostics-malformed")
        path, code, message = map(row.get, ("filename", "code", "message"))
        start = _ruff_location(row.get("location"))
        if (
            not isinstance(path, str)
            or _target_path(path, stage) not in expected
            or not isinstance(code, str)
            or not code.strip()
            or not isinstance(message, str)
            or not message.strip()
            or start is None
        ):
            raise ScopeError("ruff-diagnostics-malformed")
        if "end_location" in row:
            end = _ruff_location(row["end_location"])
            if end is None or end < start:
                raise ScopeError("ruff-diagnostics-malformed")
    return {
        "status": "findings" if rows else "clean",
        "analyzed_files": len(shown),
        "finding_count": len(rows),
        "by_rule": dict(sorted(Counter(x["code"] for x in rows).items())),
    }


def mypy_result(
    files: tuple[str, ...],
    text: str,
    rc: int,
    *,
    stage: Path | None = None,
) -> dict[str, Any]:
    target_rows = [
        _target_path(ast.literal_eval(x), stage) for x in MYPY_FOUND.findall(text)
    ]
    shown = set(target_rows)
    counts = [(int(e or 0), int(n)) for e, n in MYPY_SUMMARY.findall(text)]
    errors = MYPY_ERROR.findall(text)
    result: dict[str, Any] = {
        "status": "incomplete",
        "analyzed_files": None,
        "target_receipts": len(shown),
        "finding_count": len(errors),
        "by_rule": dict(
            sorted(Counter(code or "unclassified" for _, _, code in errors).items())
        ),
    }
    expected = {x.removeprefix("./") for x in files}
    roster_matches = _matches_source_roster(expected, target_rows)
    if "Traceback (most recent call last):" in text or "INTERNAL ERROR" in text:
        return dict(result, status="scanner-error", reason="mypy-runtime-error")
    abort = re.findall(
        r"(?m)^Found (\d+) errors? in \d+ files? \(errors prevented further checking\)$",
        text,
    )
    if (
        rc in {1, 2}
        and len(abort) == 1
        and int(abort[0]) == len(errors) > 0
        and not counts
        and roster_matches
    ):
        # Native mypy 2.4.1 uses exit 2 for a verified early parser abort.
        return dict(result, reason="mypy-early-abort")
    if rc not in {0, 1}:
        return dict(result, status="scanner-error", reason="mypy-unexpected-exit")
    if not roster_matches or len(counts) != 1 or counts[0][1] != len(expected):
        return dict(result, reason="mypy-target-receipt-incomplete")
    if rc != int(bool(errors)) or counts[0][0] != len(errors):
        return dict(
            result, status="scanner-error", reason="mypy-diagnostic-receipt-mismatch"
        )
    import_errors = {"import-untyped", "import-not-found"}
    rules = set(result["by_rule"])
    if rules & import_errors:
        return dict(
            result,
            analyzed_files=len(shown),
            reason="untyped-or-missing-dependencies",
            status="incomplete" if rules <= import_errors else "findings",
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
        if not p.resolve().is_relative_to(stage.resolve()):
            raise ScopeError(f"python-version-unqualified: {unit}")
        if p.is_file():
            req = (
                tomllib.loads(p.read_text(encoding="utf-8"))
                .get("project", {})
                .get("requires-python")
            )
            if req is not None:
                version = r"([0-9]+(?:\.[0-9]+){0,2})"
                spec = (
                    r"\s*>=\s*(3\.[0-9]+(?:\.[0-9]+)?)(?:\s*,\s*(<=?)\s*"
                    + version
                    + r")?\s*"
                )
                match = re.fullmatch(spec, req) if isinstance(req, str) else None
                if match is None:
                    raise ScopeError(f"python-version-unqualified: {unit}")
                lower, op, upper = match.groups()
                if upper is not None:
                    a, b = (
                        tuple(map(int, (v + ".0.0").split(".")[:3]))
                        for v in (lower, upper)
                    )
                    if a > b or (a == b and op == "<"):
                        raise ScopeError(f"python-version-unqualified: {unit}")
                return ".".join(lower.split(".")[:2])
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
) -> dict[str, Any]:
    rc, version, seconds = call([*cmd, "--version"], stage, timeout=min(15, timeout))
    expected = VERSIONS[tool]
    matching_version = not rc and re.match(
        rf"^{tool} {re.escape(expected)}(?:\s|$)",
        version,
    )
    _capture(output / "version.log", version, stage, cmd)
    if not matching_version:
        raise ScopeError("scanner-version-or-startup-unqualified")
    result: dict[str, Any] = {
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
            [*args, "--show-files", "--", *files], stage, timeout=timeout
        )
        try:
            if rc:
                raise ScopeError("ruff-discovery-error")
            _require_ruff_files(
                files, [_target_path(path, stage) for path in listed.splitlines()]
            )
        finally:
            _capture(output / "show-files.log", listed, stage, cmd)
        rc, log, seconds = call(
            [*args, "--output-format", "json", "--", *files],
            stage,
            timeout=timeout,
        )
        result_rows = ruff_result(files, listed, log, rc, stage=stage)
        _capture(output / "findings.json", log, stage, cmd, json_data=True)
        runs[profile] = dict(
            result_rows,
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
                    timeout=min(remaining, timeout),
                    mypy_path=os.pathsep.join(sorted(imports)),
                )
                try:
                    outcome = mypy_result(files, log, rc, stage=stage)
                finally:
                    _capture(output / f"mypy-{i:03}.log", log, stage, cmd)
                runs[unit] = dict(
                    outcome,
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


def _write_receipt(output: Path, report: dict[str, Any]) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output,
            prefix=".receipt-",
            delete=False,
        ) as file:
            temporary = Path(file.name)
            json.dump(report, file, indent=2, sort_keys=True)
            file.write("\n")
        os.link(temporary, output / "receipt.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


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
    started = time.monotonic()
    report = {
        "schema": "agent-os-python-scope-advisory/1",
        "head_sha": a.head,
        "tool": a.tool,
        "profile": a.profile,
        "scope": a.scope,
        "status": "scanner-error",
    }
    output_ready = False
    try:
        a.out.mkdir(parents=True, exist_ok=True)
        if (a.out / "receipt.json").exists() or (a.out / "receipt.json").is_symlink():
            raise ScopeError("receipt-already-exists")
        if any(a.out.iterdir()):
            raise ScopeError("output-directory-not-empty")
        output_ready = True
        report["runner_sha256"] = hashlib.sha256(
            Path(__file__).read_bytes()
        ).hexdigest()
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
    except (ScopeError, ValueError) as exc:
        report.update(status="scanner-error", reason=str(exc))
    except OSError as exc:
        report.update(
            status="scanner-error",
            reason=f"scanner-filesystem-error: {type(exc).__name__}",
        )
    except Exception as exc:
        # The advisory runner still emits a refusal on unexpected local errors.
        # Do not expose exception arguments (they can contain ambient paths).
        report.update(
            status="scanner-error",
            reason=f"scanner-internal-error: {type(exc).__name__}",
        )
    try:
        rss = (
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss if resource else None
        )
    except (AttributeError, OSError):
        rss = None
    report.update(
        elapsed_seconds=round(time.monotonic() - started, 4),
        max_child_rss=rss,
        max_child_rss_units=(
            None if rss is None else "bytes" if sys.platform == "darwin" else "KiB"
        ),
    )
    if not output_ready:
        print(
            f"{a.tool} {a.scope}: scanner-error ({report.get('reason', 'output-unavailable')})",
            file=sys.stderr,
        )
        return 1
    try:
        _write_receipt(a.out, report)
    except (OSError, ValueError, TypeError) as exc:
        print(
            f"{a.tool} {a.scope}: scanner-error (receipt-publication-failed: {type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
    print(f"{a.tool} {a.scope}: {report['status']}")
    return int(report["status"] in {"scanner-error", "incomplete"})


if __name__ == "__main__":
    raise SystemExit(main())
