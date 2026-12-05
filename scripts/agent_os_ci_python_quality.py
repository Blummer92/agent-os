"""Run bounded Python quality checks without granting aggregate or deletion authority."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path, PureWindowsPath

from scripts.agent_os_ci_source_inventory import discover
from scripts.agent_os_static_scan_scope import PROFILES, tracked_python

SCOPE = "08_Tooling/visual-asset-intake/src/visual_asset_intake"
CONFIG = "scripts/ci-python-quality.toml"
REQUIREMENTS = "scripts/ci-python-quality-requirements.txt"
CHECKS = {
    "black": ("--check", "--no-cache", "--no-color"),
    "mypy": ("--no-incremental", "--cache-dir", os.devnull, "--no-color-output"),
    "vulture": (),
}
MAX_LOG_BYTES = 262_144
MAX_TOOL_SECONDS = 60
TOTAL_SECONDS = 180
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([0-9]+(?:\.[0-9]+)*)")
LIMITATIONS = (
    "Advisory only; no merge or deletion authority. Static unused-name candidates can "
    "misclassify plugin registrations, templates, dynamic imports, and callbacks."
)


def _source_path(value: str, root: Path) -> str | None:
    path = Path(value)
    if PureWindowsPath(value).drive and not path.is_absolute():
        return None
    try:
        return (root / path).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _finding_count(
    tool: str,
    code: int,
    lines: list[str],
    sources: list[str],
    root: Path,
) -> int | None:
    expected = set(sources)
    if tool == "vulture":
        if code == 0 and not lines:
            return 0
        matches = [
            re.fullmatch(
                r"(.+?):[1-9][0-9]*: .+ \([0-9]{1,3}% confidence"
                r"(?:, [1-9][0-9]* lines?)?\)",
                line,
            )
            for line in lines
        ]
        if (
            code == 3
            and matches
            and all(
                match is not None and _source_path(match[1], root) in expected
                for match in matches
            )
        ):
            return len(matches)
        return None
    if not lines:
        return None
    if tool == "black":
        summary = re.fullmatch(
            r"(?:(\d+) files? would be reformatted(?:, |\.)|)"
            r"(?:(\d+) files? would be left unchanged\.|)",
            lines[-1],
        )
        if summary is None:
            return None
        changed, unchanged = (int(count or 0) for count in summary.groups())
        rows = [
            row.removeprefix("would reformat ")
            for row in lines[:-1]
            if row.startswith("would reformat ")
        ]
        if any(
            not row.startswith(("would reformat ", "All done!", "Oh no!"))
            for row in lines[:-1]
        ):
            return None
        paths = {_source_path(row, root) for row in rows}
        if (
            changed + unchanged == len(sources)
            and changed == len(rows) == len(paths)
            and paths <= expected
            and code == int(bool(changed))
        ):
            return changed
        return None
    if code == 0:
        summary = re.fullmatch(
            r"Success: no issues found in (\d+) source files?", lines[-1]
        )
        return (
            0
            if len(lines) == 1 and summary and int(summary[1]) == len(sources)
            else None
        )
    summary = re.fullmatch(
        r"Found (\d+) errors? in (\d+) files? \(checked (\d+) source files?\)",
        lines[-1],
    )
    if code != 1 or summary is None:
        return None
    paths = []
    for row in lines[:-1]:
        match = re.fullmatch(
            r"(.+?):[1-9][0-9]*(?::[1-9][0-9]*)?: (error|note): .+", row
        )
        if match is None or (path := _source_path(match[1], root)) not in expected:
            return None
        if match[2] == "error":
            paths.append(path)
    if (len(paths), len(set(paths)), len(sources)) == tuple(map(int, summary.groups())):
        return len(paths) or None
    return None


def run_check(
    tool: str,
    expected_version: str,
    sources: list[str],
    *,
    root: Path | None = None,
    timeout: float = 60,
) -> dict:
    root = Path.cwd().resolve() if root is None else root
    result = {
        "expected_version": expected_version,
        "version": None,
        "exit_code": None,
        "status": "scanner-error",
        "reason_code": "dependency-missing",
        "diagnostics": "",
        "diagnostics_truncated": False,
        "finding_count": None,
    }
    try:
        result["version"] = importlib.metadata.version(tool)
    except importlib.metadata.PackageNotFoundError:
        return result
    if result["version"] != expected_version:
        return dict(result, reason_code="dependency-version-mismatch")
    args = CHECKS[tool]
    config_flag = "--config-file" if tool == "mypy" else "--config"
    command = [
        sys.executable,
        "-P",
        "-s",
        "-B",
        "-m",
        tool,
        *args,
        config_flag,
        CONFIG,
        "--",
        *sources,
    ]
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "FORCE_COLOR"
        and not key.startswith(("BLACK_", "MYPY", "PYTHON", "VULTURE_"))
    }
    env.update(
        LC_ALL="C",
        LANG="C",
        PYTHONHASHSEED="0",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        NO_COLOR="1",
        TERM="dumb",
    )
    try:
        with tempfile.TemporaryFile() as log:
            ran = subprocess.run(
                command,
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
            log.seek(0)
            diagnostics = log.read(MAX_LOG_BYTES + 1)
    except subprocess.TimeoutExpired:
        return dict(result, reason_code="scanner-timeout")
    except (OSError, ValueError):
        return dict(result, reason_code="scanner-launch-failed")

    result["exit_code"] = ran.returncode
    result["diagnostics"] = diagnostics[:MAX_LOG_BYTES].decode(
        "utf-8", errors="replace"
    )
    if len(diagnostics) > MAX_LOG_BYTES:
        return dict(
            result, reason_code="scanner-output-too-large", diagnostics_truncated=True
        )
    if ran.returncode < 0:
        return dict(result, reason_code="scanner-terminated-by-signal")
    lines = [
        line.strip() for line in result["diagnostics"].splitlines() if line.strip()
    ]
    count = _finding_count(tool, ran.returncode, lines, sources, root)
    if count is None:
        return dict(result, reason_code="scanner-exit-unexpected")
    return dict(
        result,
        status="findings" if count else "clean",
        reason_code=None,
        finding_count=count,
    )


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        capture_output=True,
        timeout=10,
        check=False,
    )


def _verify_checkout(root: Path, head: str) -> bool:
    observed = _git(root, "rev-parse", "HEAD")
    top = _git(root, "rev-parse", "--show-toplevel")
    return (
        observed.returncode == top.returncode == 0
        and observed.stdout.decode("ascii").strip() == head
        and Path(os.fsdecode(top.stdout.rstrip(b"\n"))).resolve() == root
    )


def _read_input(root: Path, name: str, inventory: dict) -> bytes:
    source = inventory.get(name)
    path = root / name
    if (
        source is None
        or source.mode not in {"100644", "100755"}
        or path.resolve() != path
        or not path.is_file()
    ):
        raise ValueError("input-not-a-tracked-regular-file")
    data = path.read_bytes()
    if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != source.blob:
        raise ValueError("input-blob-mismatch")
    return data


def _pilot_sources(root: Path, inventory: dict) -> tuple[list[str], str]:
    sources = sorted(
        path
        for path in inventory
        if path.startswith(SCOPE + "/") and path.endswith(".py")
    )
    manifest = hashlib.sha256()
    for source in sources:
        _read_input(root, source, inventory)
        manifest.update(f"{inventory[source].blob}\0{source}\n".encode())
    return sources, manifest.hexdigest()


def _pins(raw: bytes) -> dict[str, str]:
    pins = {}
    for line in raw.decode("utf-8").splitlines():
        if not (line := line.strip()):
            continue
        match = PIN.fullmatch(line)
        if match is None:
            raise ValueError("scanner-pin-invalid")
        name = re.sub(r"[-_.]+", "-", match[1]).lower()
        if name in pins:
            raise ValueError("scanner-pin-duplicate")
        pins[name] = match[2]
    return pins


def build_report(
    head: str,
    run_id: int,
    attempt: int,
    *,
    vulture_profile: str | None = None,
    root: Path | None = None,
) -> dict:
    started = time.monotonic()
    deadline = started + TOTAL_SECONDS
    report = {
        "schema": "agent-os-ci-python-quality/1",
        "head_sha": head,
        "run_id": run_id,
        "attempt": attempt,
        "scope": SCOPE,
        "status": "scanner-error",
        "reason_code": "invalid-checkout",
        "sources": [],
        "tools": {},
        "limitations": LIMITATIONS,
    }
    if vulture_profile is not None:
        report.update(profile=vulture_profile, scope=vulture_profile)

    def finish(**changes):
        return {
            **report,
            "elapsed_seconds": round(time.monotonic() - started, 4),
            **changes,
        }

    requested = CHECKS if vulture_profile is None else ("vulture",)
    inputs = (
        [SCOPE, CONFIG, REQUIREMENTS]
        if vulture_profile is None
        else [CONFIG, REQUIREMENTS]
    )
    try:
        root = (Path.cwd() if root is None else root).resolve(strict=True)
        if not _verify_checkout(root, head):
            return finish()
        discovered = discover(root, head)
        inventory = {source.path: source for source in discovered.files}
        if any(name not in inventory for name in (CONFIG, REQUIREMENTS)):
            return finish(reason_code="tool-config-invalid")
        if vulture_profile is None:
            candidates = [
                root / path
                for path in inventory
                if path.startswith(SCOPE + "/") and path.endswith(".py")
            ]
            if not candidates or any(
                not path.is_file() or path.resolve() != path for path in candidates
            ):
                return finish(reason_code="scope-missing-or-invalid")
        if _git(root, "diff", "--quiet", "HEAD", "--", *inputs).returncode:
            return finish(reason_code="checkout-inputs-changed")
        try:
            cfg_raw = _read_input(root, CONFIG, inventory)
            req_raw = _read_input(root, REQUIREMENTS, inventory)
            pins = _pins(req_raw)
            tables = tomllib.loads(cfg_raw.decode("utf-8")).get("tool", {})
            if not isinstance(tables, dict) or any(
                not pins.get(tool) or not isinstance(tables.get(tool), dict)
                for tool in requested
            ):
                raise ValueError("scanner-tool-config-missing")
        except (OSError, ValueError):
            return finish(reason_code="tool-config-invalid")

        def verified_sources():
            if vulture_profile is None:
                return _pilot_sources(root, inventory)
            return tracked_python(root, head, vulture_profile)

        try:
            sources, manifest = verified_sources()
        except (OSError, ValueError, subprocess.SubprocessError):
            return finish(
                reason_code=(
                    "checkout-inputs-changed"
                    if vulture_profile is None
                    else "invalid-vulture-profile-source"
                )
            )
        report.update(
            sources=sources,
            manifest_sha256=manifest,
            tree_sha=discovered.tree_sha,
            config_sha256=hashlib.sha256(cfg_raw).hexdigest(),
            requirements_sha256=hashlib.sha256(req_raw).hexdigest(),
        )
        tools = {}
        for tool in requested:
            start = time.monotonic()
            remaining = deadline - start
            if remaining <= 0:
                tools[tool] = {
                    "status": "scanner-error",
                    "reason_code": "scanner-total-timeout",
                    "elapsed_seconds": 0.0,
                    "finding_count": None,
                }
                continue
            result = run_check(
                tool,
                pins[tool],
                sources,
                root=root,
                timeout=min(remaining, MAX_TOOL_SECONDS),
            )
            tools[tool] = dict(
                result, elapsed_seconds=round(time.monotonic() - start, 4)
            )
        try:
            if (
                not _verify_checkout(root, head)
                or _git(root, "diff", "--quiet", "HEAD", "--", *inputs).returncode
                or verified_sources() != (sources, manifest)
                or _read_input(root, CONFIG, inventory) != cfg_raw
                or _read_input(root, REQUIREMENTS, inventory) != req_raw
            ):
                raise ValueError("scanner-inputs-changed")
        except (OSError, ValueError, subprocess.SubprocessError):
            return finish(
                reason_code=(
                    "checkout-inputs-changed"
                    if vulture_profile is None
                    else "vulture-profile-source-changed"
                )
            )
        if time.monotonic() > deadline:
            return finish(reason_code="scanner-total-timeout", tools=tools)
    except (OSError, ValueError, subprocess.SubprocessError):
        return finish()
    statuses = {result["status"] for result in tools.values()}
    if "scanner-error" in statuses:
        return finish(reason_code="scanner-error", tools=tools)
    return finish(
        status="findings" if "findings" in statuses else "clean",
        reason_code=None,
        tools=tools,
    )


def _report_path(output: Path, root: Path, profile: str | None) -> Path:
    output = Path(os.path.abspath(output))
    scope = root if profile is not None else root / SCOPE
    if output.resolve() != output or output.is_relative_to(scope):
        raise ValueError("unsafe-report-output")
    output.mkdir(parents=True, exist_ok=True)
    final = output / "python-quality.json"
    if final.exists() or final.is_symlink():
        raise ValueError("report-already-exists")
    return final


def _publish_report(final: Path, report: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=final.parent,
            delete=False,
            prefix=".python-quality-",
        ) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Atomic no-clobber publication. A competing completed receipt wins.
        os.link(temporary, final)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--attempt", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--vulture-profile",
        choices=PROFILES,
        help="Opt-in expanded Vulture-only advisory; Black and mypy pilot unchanged",
    )
    args = parser.parse_args()
    if (
        not re.fullmatch(r"[0-9a-f]{40}", args.head)
        or min(args.run_id, args.attempt) <= 0
    ):
        parser.error("head, run ID, and attempt must be valid")
    try:
        root = args.root.resolve(strict=True)
        final = _report_path(args.output, root, args.vulture_profile)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    report = build_report(
        args.head,
        args.run_id,
        args.attempt,
        vulture_profile=args.vulture_profile,
        root=root,
    )
    try:
        _publish_report(final, report)
    except (OSError, ValueError) as exc:
        parser.error(f"report-publication-failed: {exc}")
    for tool, result in report["tools"].items():
        print(f"{tool}: {result['status']}")
    print(f"Python quality: {report['status']}")
    return int(report["status"] == "scanner-error")


if __name__ == "__main__":
    raise SystemExit(main())
