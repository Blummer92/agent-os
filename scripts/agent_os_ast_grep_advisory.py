"""Opt-in, read-only AST-GREP Python structural inventory.

This tool does not feed CKR, decide a gate, fix code, or analyze YAML.
It reads committed Git blobs, never working-tree source or PR programs.

The sync-function-pattern operation uses four pinned patterns (unannotated,
return-annotated, PEP-695 generic unannotated, and PEP-695 generic
return-annotated) reconciled with the native kind scan. A coverage guard
refuses the operation (pattern-coverage-incomplete, no findings) when any
function definition found by the kind scan matches none of the four
patterns, instead of reporting an incomplete observed result. Class
definitions are not covered by the patterns and never trigger the guard.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from difflib import SequenceMatcher
from hashlib import sha1, sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

SCHEMA = "agent-os-ast-grep-advisory/1"
ENGINE_VERSION = "0.51.3"
ENGINE_PACKAGE = "ast-grep-py"
KINDS = ("function_definition", "class_definition")
DEFAULT_ALLOWED_ROOTS = (
    "scripts/agent_os_issue_acceptance",
    "08_Tooling/agent-os-execution-service/src",
)
MAX_ROOTS = 16
_ROOT_SEGMENT = re.compile(r"[A-Za-z0-9_.-]+")
MAX_FILES = 10
MAX_BYTES = 128 * 1024
MAX_FINDINGS = 100
OPERATIONS = frozenset({"definitions", "sync-function-pattern", "changed-definitions"})
HEX40 = re.compile(r"[a-f0-9]{40}\Z")


class PilotBlocked(ValueError):
    """Known, content-free error; safe to place in public result."""


def validate_roots(values: tuple[str, ...]) -> tuple[str, ...]:
    """Host policy only: no repository-wide or wildcard grant."""
    if (
        not 1 <= len(values) <= MAX_ROOTS
        or any(
            not isinstance(v, str)
            or not 1 <= len(v) <= 240
            or any(
                not _ROOT_SEGMENT.fullmatch(part) or part in {".", ".."}
                for part in v.split("/")
            )
            for v in values
        )
        or len(set(values)) != len(values)
    ):
        raise PilotBlocked("invalid-allowed-roots")
    return tuple(sorted(values))


def safe_path(
    path: str, *, allowed_roots: tuple[str, ...] = DEFAULT_ALLOWED_ROOTS
) -> str:
    if not isinstance(path, str) or not path or "\\" in path:
        raise PilotBlocked("invalid-path")
    if (
        len(path) > 512
        or path.startswith("/")
        or any(p in ("", ".", "..") for p in path.split("/"))
        or any(ord(c) < 32 or ord(c) > 126 for c in path)
        or not path.endswith(".py")
        or not any(path.startswith(root + "/") for root in allowed_roots)
    ):
        raise PilotBlocked("out-of-scope-path")
    return path


def git(root: Path, *args: str) -> bytes:
    # No hook, worktree filter, shell, network transport, or Git CLI alias is used.
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    try:
        return subprocess.check_output(
            ["git", "--no-pager", "-C", str(root), *args],
            env=env,
            timeout=5,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PilotBlocked("git-read-failed") from exc


def git_identity(root: Path, rev: str) -> tuple[str, str]:
    if not HEX40.fullmatch(rev):
        raise PilotBlocked("invalid-revision")
    full = git(root, "rev-parse", "--show-toplevel").decode("utf-8").strip()
    if Path(full).resolve() != root.resolve():
        raise PilotBlocked("repository-root-mismatch")
    commit = (
        git(root, "rev-parse", "--verify", f"{rev}^{{commit}}").decode("ascii").strip()
    )
    tree = (
        git(root, "rev-parse", "--verify", f"{commit}^{{tree}}").decode("ascii").strip()
    )
    if commit != rev or not HEX40.fullmatch(tree):
        raise PilotBlocked("invalid-object-id")
    return commit, tree


def committed_source(
    root: Path,
    commit: str,
    path: str,
    *,
    allowed_roots: tuple[str, ...] = DEFAULT_ALLOWED_ROOTS,
) -> tuple[str, str]:
    path = safe_path(path, allowed_roots=validate_roots(allowed_roots))
    if not HEX40.fullmatch(commit):
        raise PilotBlocked("invalid-revision")
    rows = git(root, "--literal-pathspecs", "ls-tree", "-z", commit, "--", path)
    if not rows or not rows.endswith(b"\0"):
        raise PilotBlocked("missing-source")
    entries = rows[:-1].split(b"\0")
    if len(entries) != 1:
        raise PilotBlocked("ambiguous-source")
    header, sep, name = entries[0].partition(b"\t")
    if not sep or name != path.encode("ascii"):
        raise PilotBlocked("source-identity-mismatch")
    try:
        mode, kind, oid = header.decode("ascii").split()
    except ValueError as exc:
        raise PilotBlocked("source-entry-malformed") from exc
    if mode not in ("100644", "100755") or kind != "blob" or not HEX40.fullmatch(oid):
        raise PilotBlocked("unsupported-source-mode")
    # Load the app checkout's canonical policy, never a module from the scanned checkout.
    # The MCP wrapper starts this runner with a sanitized app-only Python path.
    from scripts.agent_os_ci_source_inventory import classify_source_path

    language, profile, _ = classify_source_path(path, mode)
    if language != "python" or profile not in {"production", "test"}:
        raise PilotBlocked("excluded-source")
    try:
        size = int(git(root, "cat-file", "-s", oid))
    except ValueError as exc:
        raise PilotBlocked("source-size-unavailable") from exc
    if size < 1 or size > MAX_BYTES:
        raise PilotBlocked("source-size-limit")
    raw = git(root, "cat-file", "blob", oid)
    if (
        len(raw) != size
        or sha1(b"blob " + str(size).encode() + b"\0" + raw).hexdigest() != oid
    ):
        raise PilotBlocked("source-hash-mismatch")
    try:
        source = raw.decode("utf-8")
        if (
            source.startswith("\ufeff")
            or "\x00" in source
            or "\r" in source.replace("\r\n", "")
        ):
            raise PilotBlocked("unsupported-source-text")
        return source, oid
    except UnicodeDecodeError as exc:
        raise PilotBlocked("non-utf8-source") from exc


def inspect_python(
    source: str,
    *,
    path: str,
    blob: str,
    root_factory,
    operation: str = "definitions",
    allowed_roots: tuple[str, ...] = DEFAULT_ALLOWED_ROOTS,
) -> dict:
    """Inspect Python definitions using the bounded native queries."""
    if type(operation) is not str or operation not in OPERATIONS:
        raise PilotBlocked("unsupported-operation")
    if type(blob) is not str or not HEX40.fullmatch(blob):
        raise PilotBlocked("invalid-blob")
    safe_path(path, allowed_roots=allowed_roots)
    root = root_factory(source, "python").root()
    if root.find(kind="ERROR") is not None:
        raise PilotBlocked("native-parse-error")
    lines = source.split("\n")
    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    spans: dict[tuple[int, int, int, int, str], str] = {}
    for kind in KINDS:
        nodes = root.find_all(kind=kind)
        if len(nodes) > MAX_FINDINGS:
            raise PilotBlocked("finding-limit")
        for node in nodes:
            point = node.range()
            sl, sc = point.start.line, point.start.column
            el, ec = point.end.line, point.end.column
            if (
                node.kind() != kind
                or any(type(i) is not int for i in (sl, sc, el, ec))
                or not (0 <= sl <= el < len(lines))
                or not (0 <= sc <= len(lines[sl]) and 0 <= ec <= len(lines[el]))
                or (sl, sc) >= (el, ec)
            ):
                raise PilotBlocked("invalid-native-range")
            start, end = offsets[sl] + sc, offsets[el] + ec
            span = (sl + 1, sc, el + 1, ec, kind)
            if (
                span in spans
                or (start, end) != (point.start.index, point.end.index)
                or source[start:end] != node.text()
            ):
                raise PilotBlocked("native-span-mismatch")
            name_field = node.field("name")
            name = name_field.text() if name_field is not None else ""
            if not name.isidentifier() or len(name) > 128:
                raise PilotBlocked("invalid-native-name")
            np = name_field.range()
            ni, nj = np.start.index, np.end.index
            if (
                type(ni) is not int
                or type(nj) is not int
                or not (start < ni < nj <= end)
                or source[ni:nj] != name
            ):
                raise PilotBlocked("native-name-span-mismatch")
            if len(spans) >= MAX_FINDINGS:
                raise PilotBlocked("finding-limit")
            spans[span] = name
    if operation == "sync-function-pattern":
        # Four pinned repository-owned AST-grep patterns; callers cannot
        # supply patterns. Verified against ast-grep-py 0.51.3: the
        # return-annotation slot covers typed definitions and the PEP-695
        # type-parameter slots cover generic definitions. Spans are
        # unioned with set semantics: a span matching more than one
        # pattern is deduplicated, not an error.
        matched = set()
        for pattern in (
            "def $NAME($$$ARGS):\n    $$$BODY",
            "def $NAME($$$ARGS) -> $RET:\n    $$$BODY",
            "def $NAME[$$$TPARAMS]($$$ARGS):\n    $$$BODY",
            "def $NAME[$$$TPARAMS]($$$ARGS) -> $RET:\n    $$$BODY",
        ):
            for node in root.find_all(pattern=pattern):
                p = node.range()
                span = (
                    p.start.line + 1,
                    p.start.column,
                    p.end.line + 1,
                    p.end.column,
                    node.kind(),
                )
                if span not in spans:
                    raise PilotBlocked("unbound-pattern-span")
                if span not in matched:
                    if len(matched) >= MAX_FINDINGS:
                        raise PilotBlocked("finding-limit")
                    matched.add(span)
        # Coverage guard (fail-closed): every function definition found
        # by the kind scan must match at least one pinned pattern. Class
        # spans are not covered by the def-only patterns and must not
        # trigger this guard.
        for span in spans:
            if span[4] == "function_definition" and span not in matched:
                raise PilotBlocked("pattern-coverage-incomplete")
    else:
        matched = spans
    findings = [
        {
            "line_start": sl,
            "column_start": sc,
            "line_end": el,
            "column_end": ec,
            "kind": kind,
            "name": spans[(sl, sc, el, ec, kind)],
        }
        for sl, sc, el, ec, kind in sorted(spans)
    ]
    # The enclosing location derives from verified same-file intervals only.
    # A method here means a function whose nearest enclosing definition is a class.
    stack: list[dict] = []
    for f in findings:
        start = f["line_start"], f["column_start"]
        end = f["line_end"], f["column_end"]
        while stack and start >= (stack[-1]["line_end"], stack[-1]["column_end"]):
            stack.pop()
        if stack:
            parent = stack[-1]
            if start <= (parent["line_start"], parent["column_start"]) or end > (
                parent["line_end"],
                parent["column_end"],
            ):
                raise PilotBlocked("overlapping-native-spans")
            f["enclosing_definition"] = {
                k: parent[k] for k in ("kind", "name", "line_start", "column_start")
            }
        stack.append(f)
    findings = [
        f
        for f in findings
        if (
            f["line_start"],
            f["column_start"],
            f["line_end"],
            f["column_end"],
            f["kind"],
        )
        in matched
    ]
    return {
        "path": path,
        "git_blob_sha1": blob,
        "source_sha256": sha256(source.encode("utf-8")).hexdigest(),
        "finding_count": len(findings),
        "findings": findings,
    }


def run(
    root: Path,
    revision: str,
    paths: list[str],
    *,
    operation: str = "definitions",
    base_revision: str | None = None,
    allowed_roots: tuple[str, ...] = DEFAULT_ALLOWED_ROOTS,
) -> dict:
    if type(operation) is not str or operation not in OPERATIONS:
        raise PilotBlocked("unsupported-operation")
    if (operation == "changed-definitions") != (base_revision is not None):
        raise PilotBlocked("invalid-base-revision")
    if not paths or len(paths) > MAX_FILES or len(set(paths)) != len(paths):
        raise PilotBlocked("invalid-path-inventory")
    allowed_roots = validate_roots(allowed_roots)
    for path in paths:
        safe_path(path, allowed_roots=allowed_roots)
    commit, tree = git_identity(root, revision)
    base, base_tree = (
        git_identity(root, base_revision) if base_revision is not None else (None, None)
    )
    try:
        installed = version(ENGINE_PACKAGE)
    except PackageNotFoundError as exc:
        raise PilotBlocked("engine-unavailable") from exc
    if installed != ENGINE_VERSION:
        raise PilotBlocked("engine-version-mismatch")
    try:
        from ast_grep_py import SgRoot
    except (ImportError, OSError) as exc:
        raise PilotBlocked("engine-import-failed") from exc
    records = []
    total_findings = 0
    for path in sorted(paths):
        source, oid = committed_source(root, commit, path, allowed_roots=allowed_roots)
        try:
            records.append(
                inspect_python(
                    source,
                    path=path,
                    blob=oid,
                    root_factory=SgRoot,
                    operation=operation,
                    allowed_roots=allowed_roots,
                )
            )
            if base is not None:
                previous, base_blob = committed_source(
                    root, base, path, allowed_roots=allowed_roots
                )
                base_lines = previous.split("\n")
                head_lines = source.split("\n")
                if max(len(base_lines), len(head_lines)) > 5000:
                    raise PilotBlocked("diff-line-limit")
                edits = SequenceMatcher(
                    None, base_lines, head_lines, autojunk=False
                ).get_opcodes()
                affected = [
                    [j1 + 1, j2]
                    for tag, _, _, j1, j2 in edits
                    if tag in {"replace", "insert"} and j1 < j2
                ]
                deletions = [
                    {"base_lines": [i1 + 1, i2], "head_after_line": j1}
                    for tag, i1, i2, j1, _ in edits if tag == "delete"
                ]
                record = records[-1]
                record["base_git_blob_sha1"] = base_blob
                record["base_source_sha256"] = sha256(previous.encode("utf-8")).hexdigest()
                record["head_changed_lines"] = affected
                record["deletion_gaps"] = deletions
                # A deletion has no head span. Attribute only when both head
                # neighbors lie inside a surviving same-kind, same-name definition
                # and the deleted base range lay inside that base definition.
                base_definitions: dict[tuple[str, str], list[tuple[int, int]]] = {}
                if deletions:
                    previous_findings = inspect_python(
                        previous, path=path, blob=base_blob, root_factory=SgRoot,
                        allowed_roots=allowed_roots,
                    )["findings"]
                    for b in previous_findings:
                        base_definitions.setdefault((b["kind"], b["name"]), []).append(
                            (b["line_start"], b["line_end"])
                        )
                record["findings"] = [
                    f for f in record["findings"]
                    if any(
                        start <= f["line_end"] and f["line_start"] <= end
                        for start, end in affected
                    ) or any(
                        f["line_start"] <= gap["head_after_line"] < f["line_end"]
                        and any(
                            start < gap["base_lines"][0] <= gap["base_lines"][1] < end
                            for start, end in base_definitions.get((f["kind"], f["name"]), ())
                        )
                        for gap in deletions
                    )
                ]
                record["finding_count"] = len(record["findings"])
            total_findings += records[-1]["finding_count"]
            if total_findings > MAX_FINDINGS:
                raise PilotBlocked("finding-limit")
        except PilotBlocked:
            raise
        except Exception as exc:
            raise PilotBlocked("native-lookup-failed") from exc
    return {
        "schema": SCHEMA,
        "status": "observed",
        "qualification_scope": "bounded-python-structure-only",
        "operation": operation,
        "base_sha": base,
        "base_tree_sha": base_tree,
        "advisory_only": True,
        "merge_authority": False,
        "ckr_integration": False,
        "engine": {"name": ENGINE_PACKAGE, "version": installed},
        "head_sha": commit,
        "tree_sha": tree,
        "files": records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument(
        "--revision", required=True, help="Exact 40-character Git commit SHA"
    )
    parser.add_argument("--path", action="append", required=True)
    parser.add_argument("--operation", default="definitions")
    parser.add_argument("--base-revision")
    parser.add_argument("--allowed-root", action="append")
    args = parser.parse_args(argv)
    try:
        report = run(
            Path(args.repo_root).resolve(),
            args.revision,
            args.path,
            operation=args.operation,
            base_revision=args.base_revision,
            allowed_roots=tuple(args.allowed_root)
            if args.allowed_root is not None
            else DEFAULT_ALLOWED_ROOTS,
        )
        exit_code = 0
    except (PilotBlocked, OSError, UnicodeError) as exc:
        report = {
            "schema": SCHEMA,
            "status": (
                "unsupported" if str(exc) == "unsupported-operation" else "blocked"
            ),
            "advisory_only": True,
            "merge_authority": False,
            "ckr_integration": False,
            "reason_code": str(exc)
            if isinstance(exc, PilotBlocked)
            else "input-unavailable",
        }
        exit_code = 2
    # stdout only: no output path that could overwrite source or follow a symlink.
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
