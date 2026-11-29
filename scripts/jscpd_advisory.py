"""Report-only jscpd runner for #3688. Never authorizes code removal."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path, PurePosixPath
import subprocess
import sys

SCOPE = ("scripts/agent_os_issue_acceptance", "08_Tooling/agent-os-execution-service/src")
VERSION = "4.0.5"
EXCLUDE = "**/build/**,**/dist/**,**/node_modules/**,**/__pycache__/**,**/.venv/**,**/tests/**,**/fixtures/**"


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "--no-replace-objects", "-C", str(root), *args],
                                   stderr=subprocess.PIPE, timeout=20)


def _observed_scope(report: dict, allowed: set[str], root: Path) -> int:
    """Prove the native run observed nonempty, approved scope and reconciled counts."""
    clones = report["duplicates"]
    stats = report["statistics"]
    if not isinstance(clones, list) or not isinstance(stats["formats"], dict):
        raise ValueError("invalid-native-scope")
    paths: set[str] = set()
    maps = lines = tokens = 0
    for fmt in stats["formats"].values():
        sources = fmt["sources"]
        if not isinstance(sources, dict):
            raise ValueError("invalid-native-scope")
        for name, detail in sources.items():
            path = PurePosixPath(name)
            if path.is_absolute():
                path = path.relative_to(root)
            if path.as_posix() not in allowed:
                raise ValueError("unbound-native-source")
            if any(type(detail[key]) is not int or detail[key] < 1 for key in ("lines", "tokens")):
                raise ValueError("invalid-native-scope")
            paths.add(path.as_posix())
            maps += 1
            lines += detail["lines"]
            tokens += detail["tokens"]
    expected = {"sources": maps, "lines": lines, "tokens": tokens, "clones": len(clones)}
    if not paths or any(type(stats["total"][k]) is not int or stats["total"][k] != v for k, v in expected.items()):
        raise ValueError("incomplete-native-scope")
    return len(paths)


def scan(root: Path, output: Path, *, sha: str | None = None, command: str = "npx") -> dict:
    """Return evidence even when the scanner is missing or fails."""
    output.mkdir(parents=True, exist_ok=True)
    raw = output / "raw" / "jscpd-report.json"
    status, clones, scanned, detail = "scanner-error", [], 0, None
    result = None
    try:
        if raw.parent.is_symlink():
            raise ValueError("symlink-native-output")
        raw.unlink(missing_ok=True)
        head = _git(root, "rev-parse", "HEAD").decode("ascii").strip()
        sha = sha or head
        if not re.fullmatch(r"[0-9a-f]{40}", head) or sha != head:
            raise ValueError("stale-or-invalid-head")
        if _git(root, "diff", "--name-only", head, "--", *SCOPE) or _git(
            root, "ls-files", "--others", "--", *SCOPE
        ):
            raise ValueError("checkout-inputs-unverified")
        allowed = set(_git(root, "ls-tree", "-r", "-z", "--name-only", head, "--", *SCOPE)
                      .decode("utf-8").split("\0")) - {""}
        args = [command, "--yes", f"jscpd@{VERSION}", *SCOPE,
                "--min-lines", "8", "--min-tokens", "60", "--reporters", "json",
                "--output", str(raw.parent), "--ignore", EXCLUDE, "--silent"]
        result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=240, check=False)
        if result.returncode != 0:
            raise ValueError("scanner-or-install-failed")
        if _git(root, "rev-parse", "HEAD").decode("ascii").strip() != head:
            raise ValueError("head-changed-during-scan")
        if raw.is_symlink() or not raw.is_file():
            raise ValueError("missing-native-report")
        with raw.open("rb") as stream:
            data = stream.read(32_000_001)
        if len(data) > 32_000_000:
            raise ValueError("native-report-budget-exceeded")
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("invalid-native-report")
        scanned = _observed_scope(parsed, allowed, root)
        clones = parsed["duplicates"]
        status = "ok"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        detail = str(exc)[:200] if type(exc) is ValueError else "unreadable-or-incomplete-native-scope"
    evidence = {
        "schema": "agent-os-jscpd-advisory/1",
        "status": status,
        "head_sha": sha or "unavailable",
        "profile": "pilot",
        "scan_status": "complete" if status == "ok" else "error",
        "scanned_files": scanned,
        "scanner_returncode": result.returncode if result else None,
        "detail": detail,
        "tool": "jscpd",
        "version": VERSION,
        "scope": list(SCOPE),
        "limitations": "Textual clone candidates only; never deletion or semantic equivalence evidence.",
        "candidate_count": len(clones),
        "candidates": clones[:100],
        "truncated": len(clones) > 100,
    }
    (output / "jscpd-advisory.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output / "jscpd-advisory.md").write_text(
        "# jscpd advisory\n\n"
        + f"- SHA: `{sha}`\n- Tool: jscpd {VERSION}\n- Status: {status}\n"
        + f"- Candidates: {len(clones)} (first 100 in JSON)\n\n"
        + "Findings require human review under #1729; no code deletion is authorized.\n",
        encoding="utf-8",
    )
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("tmp/jscpd-advisory"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--sha")
    args = parser.parse_args()
    result = scan(args.root.resolve(), args.output.resolve(), sha=args.sha)
    print(json.dumps({k: v for k, v in result.items() if k != "candidates"}, sort_keys=True))
    # Advisory: findings and scanner errors never block other validation.
    return 0


if __name__ == "__main__":
    sys.exit(main())
