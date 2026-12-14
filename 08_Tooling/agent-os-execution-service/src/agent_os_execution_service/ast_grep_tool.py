"""Opt-in coding-agent structural context; no execution or write authorization."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

PROFILE = "local-ast-grep"
TOOL = "analyze_agent_os_python"
_SCHEMA = "agent-os-ast-grep-advisory/1"
_SHA = re.compile(r"[0-9a-f]{40}")
_OPERATIONS = frozenset({"definitions", "sync-function-pattern", "changed-definitions"})
_MAX_RESPONSE = 512 * 1024


def _refuse(reason: str, *, unsupported: bool = False) -> dict[str, object]:
    return {
        "schema": _SCHEMA,
        "status": "unsupported" if unsupported else "blocked",
        "reason_code": reason,
        "advisory_only": True,
        "merge_authority": False,
        "ckr_integration": False,
    }


def register_ast_grep_tool(server) -> None:
    """Bind the only tool in this profile to operator-selected immutable inputs."""
    app_env = os.environ.get("AGENT_OS_AST_GREP_APPLICATION_ROOT", "")
    repo_env = os.environ.get("AGENT_OS_AST_GREP_REPOSITORY_ROOT", "")
    head = os.environ.get("AGENT_OS_AST_GREP_HEAD", "")
    base = os.environ.get("AGENT_OS_AST_GREP_BASE")
    raw_roots = os.environ.get("AGENT_OS_AST_GREP_ALLOWED_ROOTS")
    roots: list[str] = []
    if raw_roots is not None:
        try:
            if len(raw_roots) > 4096:
                raise ValueError
            parsed = json.loads(raw_roots)
            if (
                not isinstance(parsed, list)
                or not 1 <= len(parsed) <= 16
                or any(not isinstance(x, str) or not 1 <= len(x) <= 240 for x in parsed)
            ):
                raise ValueError
            roots = parsed
        except (ValueError, RecursionError):
            raise RuntimeError(
                "AST-grep profile has invalid operator source roots"
            ) from None
    app, repo = Path(app_env), Path(repo_env)
    if (
        not app.is_absolute()
        or not repo.is_absolute()
        or not _SHA.fullmatch(head)
        or (base is not None and not _SHA.fullmatch(base))
        or not (app / "scripts/agent_os_ast_grep_advisory.py").is_file()
        or not (app / "scripts/agent_os_ci_source_inventory.py").is_file()
        or not repo.is_dir()
    ):
        raise RuntimeError(
            "AST-grep profile requires trusted roots and exact commit IDs"
        )
    app, repo = app.resolve(), repo.resolve()

    @server.tool(name=TOOL)
    def analyze_agent_os_python(
        paths: list[str], operation: str = "definitions"
    ) -> dict[str, object]:
        """Locate Python functions, classes and nested definitions at the bound commit.

        Operations: definitions, sync-function-pattern, changed-definitions (requires
        an operator-bound base). Results are locations to inspect, not change-impact proof.
        """
        if type(operation) is not str or operation not in _OPERATIONS:
            return _refuse("unsupported-operation", unsupported=True)
        if (
            type(paths) is not list
            or not 1 <= len(paths) <= 10
            or any(type(path) is not str or not 1 <= len(path) <= 512 for path in paths)
            or len(set(paths)) != len(paths)
        ):
            return _refuse("invalid-path-inventory")
        if operation == "changed-definitions" and base is None:
            return _refuse("base-not-configured")
        if any(not path.endswith(".py") for path in paths):
            return _refuse("unsupported-language", unsupported=True)
        args = [
            sys.executable,
            "-s",
            "-P",
            "-B",
            "-m",
            "scripts.agent_os_ast_grep_advisory",
            "--repo-root",
            str(repo),
            "--revision",
            head,
            "--operation",
            operation,
        ]
        if operation == "changed-definitions":
            args.extend(("--base-revision", base))
        args.extend(f"--allowed-root={root}" for root in roots)
        args.extend(f"--path={path}" for path in paths)
        try:
            proc = subprocess.run(
                args,
                cwd=app,
                env={"PATH": os.defpath, "PYTHONPATH": str(app), "LC_ALL": "C.UTF-8"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=25,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return _refuse("analysis-timeout")
        except (OSError, ValueError):
            return _refuse("analysis-unavailable")
        if proc.returncode not in {0, 2} or len(proc.stdout) > _MAX_RESPONSE:
            return _refuse("analysis-unavailable")
        try:
            report = json.loads(proc.stdout)
            if (
                not isinstance(report, dict)
                or report.get("schema") != _SCHEMA
                or report.get("advisory_only") is not True
                or report.get("merge_authority") is not False
                or report.get("ckr_integration") is not False
            ):
                return _refuse("analysis-invalid-response")
            if proc.returncode == 2:
                reason = report.get("reason_code")
                if (
                    report.get("status") in {"blocked", "unsupported"}
                    and isinstance(reason, str)
                    and re.fullmatch(r"[a-z0-9-]{1,60}", reason)
                ):
                    return _refuse(
                        reason, unsupported=report["status"] == "unsupported"
                    )
                return _refuse("analysis-invalid-response")
            if (
                report.get("status") != "observed"
                or report.get("head_sha") != head
                or report.get("operation") != operation
                or report.get("base_sha")
                != (base if operation == "changed-definitions" else None)
                or report.get("engine") != {"name": "ast-grep-py", "version": "0.51.3"}
                or [row["path"] for row in report["files"]] != sorted(paths)
            ):
                return _refuse("analysis-invalid-response")
        except (KeyError, TypeError, ValueError, RecursionError):
            return _refuse("analysis-invalid-response")
        return report
