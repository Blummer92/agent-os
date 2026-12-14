"""Read-only Black baseline. Not an aggregate/required-check input."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath

from scripts.agent_os_ci_black import MAX_OUTPUT, VERSION, CheckError
from scripts.agent_os_ci_source_inventory import Inventory, Source, discover

DEFAULT_CONFIG = "scripts/ci-python-quality.toml"
LIMIT = 240
BATCH = 256
MAX_PARALLEL = 4
MAX_DIAGNOSTIC = 2048
_HASH = re.compile(r"[0-9a-f]{40}")


def _contained_path(root: Path, value: str) -> Path:
    windows = PureWindowsPath(value)
    if (
        windows.drive
        or windows.root
        or "\\" in value
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise CheckError("input-path-unverified")
    path = root / value
    try:
        if path.resolve() != path or not path.is_relative_to(root):
            raise CheckError("input-path-unverified")
    except (OSError, RuntimeError) as exc:
        raise CheckError("input-path-unverified") from exc
    return path


def _read_exact(root: Path, item: Source) -> bytes:
    p = _contained_path(root, item.path)
    try:
        if p.resolve(strict=True) != p or not p.is_file():
            raise CheckError("input-path-unverified")
        payload = p.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise CheckError("input-path-unverified") from exc
    header = f"blob {len(payload)}\0".encode("ascii")
    if (
        len(payload) != item.size
        or hashlib.sha1(header + payload).hexdigest() != item.blob
    ):
        raise CheckError("input-content-mismatch")
    return payload


def _config(root: Path, item: Source) -> dict:
    try:
        tool = tomllib.loads(_read_exact(root, item).decode("utf-8")).get("tool", {})
    except (UnicodeError, ValueError) as exc:
        raise CheckError("invalid-black-config") from exc
    if not isinstance(tool, dict) or not isinstance(tool.get("black", {}), dict):
        raise CheckError("invalid-black-config")
    return tool


def plan(root: Path, inv: Inventory, mode: str) -> dict[str, tuple[str, ...]]:
    if mode not in {"repo", "package"}:
        raise CheckError("unknown-configuration-mode")
    by_path = {item.path: item for item in inv.files}
    configs = {DEFAULT_CONFIG}
    if DEFAULT_CONFIG not in by_path or inv.files == ():
        raise CheckError("missing-repo-config")
    _config(root, by_path[DEFAULT_CONFIG])
    if mode == "package":
        for item in inv.files:
            if Path(item.path).name != "pyproject.toml" or item.profile not in {
                "excluded",
                "configuration",
            }:
                continue
            if item.reason not in {
                "package-metadata-data-schema-or-unqualified-configuration",
                "maintained-ci-automation-or-governance-configuration",
            }:
                continue
            if "black" in _config(root, item):
                configs.add(item.path)
    groups = defaultdict(list)
    sources = (*inv.select("production", "python"), *inv.select("test", "python"))
    if not sources:
        raise CheckError("empty-python-scope")
    for item in sources:
        config = DEFAULT_CONFIG
        if mode == "package":
            for directory in Path(item.path).parents:
                candidate = str(directory / "pyproject.toml")
                if candidate in configs:
                    config = candidate
                    break
        groups[config].append(item.path)
    return {key: tuple(sorted(value)) for key, value in sorted(groups.items())}


def _stage_sources(
    root: Path, inv: Inventory, groups: dict[str, tuple[str, ...]], stage: Path
) -> None:
    # Keep Black's relative project-root semantics without loading repository
    # Git configuration or importing any analyzed Python source.
    (stage / ".git").mkdir()
    included = set(groups).union(*(set(group) for group in groups.values()))
    for item in inv.files:
        if item.path not in included:
            continue
        copy = _contained_path(stage, item.path)
        copy.parent.mkdir(parents=True, exist_ok=True)
        with copy.open("xb") as stream:
            stream.write(_read_exact(root, item))


class _ScannerError(CheckError):
    def __init__(self, reason: str, raw: bytes = b""):
        super().__init__(reason)
        text = raw[:MAX_DIAGNOSTIC].decode("utf-8", errors="replace")
        text = "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)
        self.diagnostic = text.encode()[:MAX_DIAGNOSTIC].decode(errors="ignore")


def _parse(status: int, raw: bytes, sources: tuple[str, ...]) -> list[str]:
    if status not in (0, 1):
        raise _ScannerError("scanner-exit-unexpected", raw)
    text = raw.decode("utf-8", errors="replace")
    findings = re.findall(r"(?m)^would reformat (.+)$", text)
    total = {
        label: re.findall(rf"([0-9]+) files? {label}", text)
        for label in ("would be reformatted", "would be left unchanged")
    }
    if any(len(group) > 1 for group in total.values()):
        raise CheckError("scanner-incomplete-scope")
    reformatted, unchanged = [int(x[0]) if x else 0 for x in total.values()]
    if (
        reformatted + unchanged != len(sources)
        or reformatted != len(findings)
        or len(set(findings)) != len(findings)
        or not set(findings) <= set(sources)
        or (status == 0) != (reformatted == 0)
    ):
        raise CheckError("scanner-incomplete-scope")
    return findings


def _black_env() -> dict[str, str]:
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")
        if key in os.environ
    }
    return {**env, "PATH": os.defpath, "PYTHONHASHSEED": "0", "TZ": "UTC"}


# -P excludes the working directory and -s excludes user site-packages.
# The filtered environment excludes PYTHONPATH and all other Python options;
# unlike -I, these switches still honor the pinned hash seed.
_BLACK_COMMAND = (sys.executable, "-P", "-s", "-m", "black")


def verify_version() -> str:
    try:
        with tempfile.TemporaryFile() as out:
            result = subprocess.run(
                [*_BLACK_COMMAND, "--version"],
                env=_black_env(),
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=10,
                check=False,
            )
            out.seek(0)
            raw = out.read(MAX_DIAGNOSTIC + 1)
    except subprocess.TimeoutExpired as exc:
        raise CheckError("scanner-version-timeout") from exc
    except OSError as exc:
        raise CheckError("scanner-launch-failed") from exc
    if result.returncode != 0:
        reason = (
            "dependency-missing"
            if b"No module named black" in raw
            else "scanner-version-error"
        )
        raise _ScannerError(reason, raw)
    if len(raw) > MAX_DIAGNOSTIC:
        raise _ScannerError("scanner-version-error", raw)
    first, *_ = raw.decode("utf-8", errors="replace").splitlines() or [""]
    match = re.fullmatch(
        r"(?:python -m )?black, ([0-9]+\.[0-9]+\.[0-9]+)(?: \(.*\))?", first
    )
    if not match:
        raise _ScannerError("scanner-version-error", raw)
    return match[1]


def _run(
    root: Path, config: str, sources: tuple[str, ...], remaining: float
) -> tuple[int, bytes]:
    if remaining <= 0:
        raise CheckError("scanner-timeout")
    command = [
        *_BLACK_COMMAND,
        "--required-version",
        VERSION,
        "--check",
        "--no-color",
        "--no-cache",
        "--workers",
        "1",
        "--config",
        config,
        "--",
        *sources,
    ]
    try:
        with tempfile.TemporaryFile() as out:
            try:
                run = subprocess.run(
                    command,
                    cwd=root,
                    env=_black_env(),
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    timeout=remaining,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                out.seek(0)
                raise _ScannerError(
                    "scanner-timeout", out.read(MAX_DIAGNOSTIC)
                ) from exc
            out.seek(0)
            raw = out.read(MAX_OUTPUT + 1)
    except OSError as exc:
        raise CheckError("scanner-launch-failed") from exc
    if len(raw) > MAX_OUTPUT:
        raise _ScannerError("scanner-output-too-large", raw)
    return run.returncode, raw


def baseline(root: Path, revision: str, mode: str, workers: int = MAX_PARALLEL) -> dict:
    start = time.monotonic()
    root = root.resolve()
    receipt = {
        "schema": "agent-os-black-baseline/1",
        "authority": "advisory-only",
        "requested_head": revision,
        "head_sha": None,
        "tree_sha": None,
        "config_mode": mode,
        "gitignore_copied": False,
        "expected_version": VERSION,
        "observed_version": None,
        "groups": [],
        "planned_files": 0,
        "checked_files": 0,
        "would_reformat": [],
        "status": "scanner-error",
        "reason_code": None,
        "diagnostic": None,
        "batch_workers": workers,
    }
    findings: list[str] = []
    try:
        if type(workers) is not int or not 1 <= workers <= MAX_PARALLEL:
            raise CheckError("invalid-worker-budget")
        if not _HASH.fullmatch(revision):
            raise CheckError("invalid-source-revision")
        inv = discover(root)
        if revision != inv.head_sha:
            raise CheckError("checkout-head-mismatch")
        receipt.update(head_sha=inv.head_sha, tree_sha=inv.tree_sha)
        groups = plan(root, inv, mode)
        by_path = {item.path: item for item in inv.files}
        receipt["groups"] = [
            {
                "config": config,
                "config_blob": by_path[config].blob,
                "files": list(files),
            }
            for config, files in groups.items()
        ]
        receipt["planned_files"] = sum(map(len, groups.values()))
        receipt["observed_version"] = verify_version()
        if receipt["observed_version"] != VERSION:
            raise CheckError("dependency-version-mismatch")
        with tempfile.TemporaryDirectory(prefix="black-baseline-") as scratch:
            stage = Path(scratch)
            _stage_sources(root, inv, groups, stage)
            batches = [
                (config, files[i : i + BATCH])
                for config, files in groups.items()
                for i in range(0, len(files), BATCH)
            ]

            def run_batch(item: tuple[str, tuple[str, ...]]) -> list[str] | CheckError:
                config, batch = item
                try:
                    status, raw = _run(
                        stage, config, batch, start + LIMIT - time.monotonic()
                    )
                    return _parse(status, raw, batch)
                except CheckError as exc:
                    return exc

            failure = None
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for (_, batch), completed in zip(
                    batches, pool.map(run_batch, batches), strict=True
                ):
                    if isinstance(completed, CheckError):
                        if failure is None:
                            failure = completed
                        continue
                    findings.extend(completed)
                    receipt["checked_files"] += len(batch)
            if failure is not None:
                raise failure
        final = discover(root)
        if final.head_sha != revision:
            raise CheckError("checkout-head-mismatch")
        if final.tree_sha != inv.tree_sha:
            raise CheckError("checkout-tree-mismatch")
        receipt["status"] = "findings" if findings else "clean"
    except CheckError as exc:
        if isinstance(exc, _ScannerError):
            receipt["diagnostic"] = exc.diagnostic or None
        receipt["reason_code"] = str(exc)
    except (OSError, ValueError, TypeError) as exc:
        receipt["reason_code"] = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).startswith("git-source-")
            else "input-unverified"
        )
    except KeyboardInterrupt:
        receipt["reason_code"] = "scanner-interrupted"
    receipt["would_reformat"] = sorted(findings)
    receipt["elapsed_ms"] = int(1000 * (time.monotonic() - start))
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--head", required=True)
    parser.add_argument("--config-mode", choices=["repo", "package"], default="repo")
    parser.add_argument(
        "--batch-workers",
        type=int,
        choices=range(1, MAX_PARALLEL + 1),
        default=MAX_PARALLEL,
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        with args.output.open("x", encoding="utf-8") as f:
            result = baseline(
                args.root, args.head, args.config_mode, args.batch_workers
            )
            json.dump(result, f, indent=2, sort_keys=True)
            f.write("\n")
    except FileExistsError:
        print("Black baseline: output-exists", file=sys.stderr)
        return 2
    except OSError:
        print("Black baseline: output-unwritable", file=sys.stderr)
        return 2
    print(f"Black baseline: {result['status']} ({result['reason_code'] or 'ok'})")
    # Findings are not a format gate; status 2 means the requested evidence failed.
    return 2 if result["status"] == "scanner-error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
