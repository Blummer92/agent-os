"""Bind an authoritative validation run to the exact committed source tree.

Why (PR #4194 hosted campaign, 2026-12-02): ``ci-local.sh --hosted`` checked
``git status`` before and after validation, and the completeness check compared
the executed JUnit with reference collections taken while the suites ran. Six
fixture scenarios still certified a failing commit:

* a tracked test module or ``conftest.py`` was changed while validation ran and
  restored before the final ``git status`` (the run executed code that is not
  in the commit, and the end check saw a clean tree);
* a test passed only because it read a Git-ignored file that the commit does
  not contain (a fresh checkout of the commit fails);
* an ignored test module appeared after collection (the tree on disk holds a
  test the run never executed).

Start/end observation cannot prove what happened in between. This guard
instead enforces invariants inside every authoritative pytest process (the
suite runs, the root lanes and both reference collections) and checks the one
remaining case at the end:

1. Code provenance. Every Python module under the repository root that the
   process compiles is compiled from bytes whose Git blob id equals the blob
   recorded for that path in ``HEAD``. The bytes that are hashed are the bytes
   that are compiled (the loader's own read), so a restore after import cannot
   hide a substitution. Byte-compiled caches are never used for repository
   files; code compiled from verified bytes is shared between the run's
   processes through a runner-private cache keyed by the HEAD blob id. An
   untracked module, a sourceless ``.pyc`` or an extension module under the
   repository root is a violation.
2. Input provenance. Reading a file that already existed, untracked (ignored
   files included), when the run started is a violation: the commit does not
   contain it. Tool state is exempt (``__pycache__``, ``.pytest_cache``,
   ``.hypothesis``, ``.mypy_cache``, ``.ruff_cache``, ``*.egg-info``,
   ``*.dist-info``, ``.coverage*``) and so are files the run itself creates.
3. Collection provenance. Every collected test item comes from a file tracked
   in ``HEAD``, and every item carries a JUnit property naming the ``HEAD``
   tree it was collected under; the completeness check requires that property
   on every executed reference test.
4. End scan (``verify``): no untracked test module or ``conftest.py`` exists in
   a discoverable location when validation ends (one created after collection
   was never executed), ``HEAD`` is unchanged, and no process recorded a
   violation.

Any violation marks the pytest session failed and is recorded under the
runner-private guard directory; ``validate-all.sh`` fails the aggregate from
those records, so a test that catches an exception cannot hide one. The guard
never raises into the code it observes: it binds the path functions it needs
at import (a test may monkeypatch ``os.path``) and classifies a path lexically
when it cannot be resolved.

Boundary (not covered): processes a test starts itself (they do not load the
plugin), code executed without the import system (``runpy``/``exec`` of a
file), reads of tracked data files whose bytes changed transiently, Ruff and
the structural script (they run before pytest on the checkout), the installed
environment outside the repository root, and a candidate that edits this guard
or its runner. The guard pins pytest's assertion-rewrite internals
(``_rewrite_test(fn, config)``, ``_read_pyc``, ``rewrite_asserts``, ``PYTEST_TAG``); if a pytest
upgrade changes them, the plugin refuses to load and the run fails closed.

Usage: ``prepare --repo DIR --out DIR [--head SHA]`` before validation,
``verify --dir DIR`` after it; ``validate-all.sh`` loads the plugin into each
authoritative pytest process with ``-p agent_os_ci_source_guard`` from the
private copy ``prepare`` extracts from ``HEAD``.

Exit codes (CLI): 0 clean, 1 violations, 2 unusable input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import marshal
import os
import subprocess
import sys
import threading
from pathlib import Path

SCHEMA = "agent-os-ci-source-guard/1"
ENV_DIR = "AGENT_OS_SOURCE_GUARD_DIR"
PROPERTY = "agent_os_source_tree"
PLUGIN = "agent_os_ci_source_guard"
PLUGIN_BLOB_PATH = "scripts/agent_os_ci_source_guard.py"
_TOOL_DIRS = {"__pycache__", ".pytest_cache", ".hypothesis", ".mypy_cache", ".ruff_cache"}
_TOOL_SUFFIXES = (".egg-info", ".dist-info")
# validate-all.sh suite discovery exclusions plus pytest's default norecursedirs.
_SCAN_PRUNE_ROOT = {".git", ".tmp", "03_Templates", "node_modules", "venv"}
_SCAN_PRUNE_ANY = {"node_modules", "build", "dist", "CVS", "_darcs", "{arch}", "venv", "__pycache__"}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
# Bound once: tests monkeypatch these (tests/unit/test_external_repository_governance_validator.py
# makes os.path.realpath raise), and the guard must not change what a test observes.
_abspath, _realpath, _fsdecode, _fspath = os.path.abspath, os.path.realpath, os.fsdecode, os.fspath


def blob_id(data: bytes) -> str:
    """Git's blob object id for ``data`` (what ``git hash-object`` prints)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, timeout=120,
    )
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.decode(errors='replace')[-300:]}")
    return done.stdout


def _is_tool_state(rel: str) -> bool:
    parts = rel.split("/")
    if parts[-1].startswith(".coverage"):
        return True
    return any(p in _TOOL_DIRS or p.endswith(_TOOL_SUFFIXES) for p in parts)


def prepare(repo: Path, out: Path, head: str | None) -> dict:
    """Record HEAD's tree and the pre-existing untracked set; extract the plugin."""
    repo = repo.resolve()
    actual = _git(repo, "rev-parse", "HEAD").decode().strip()
    if head and actual != head:
        raise RuntimeError(f"checkout HEAD {actual} is not the certified head {head}")
    tree = _git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
    blobs: dict[str, str] = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        if not entry:
            continue
        meta, _, path = entry.partition(b"\t")
        mode, kind, sha = meta.decode().split()
        if kind == "blob" and mode in ("100644", "100755"):
            blobs[os.fsdecode(path)] = sha
    # Untracked files AND ignored files (no --exclude-standard); whole untracked
    # directories are listed once with a trailing slash.
    untracked = sorted(
        os.fsdecode(p) for p in _git(repo, "ls-files", "--others", "--directory", "-z").split(b"\0") if p
    )
    plugin_dir = out / "plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (out / "violations").mkdir(exist_ok=True)
    (out / "code").mkdir(exist_ok=True)
    # The plugin every pytest process loads is HEAD's own guard, not the checkout file.
    plugin = _git(repo, "cat-file", "blob", f"HEAD:{PLUGIN_BLOB_PATH}")
    (plugin_dir / f"{PLUGIN}.py").write_bytes(plugin)
    record = {
        "schema": SCHEMA, "root": str(repo), "head": actual, "tree": tree,
        "blobs": blobs, "untracked": untracked, "guard_dir": str(out.resolve()),
    }
    temporary = out / "prepared.json.tmp"
    temporary.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temporary, out / "prepared.json")
    return record


def load_prepared(directory: Path) -> dict:
    record = json.loads((directory / "prepared.json").read_text(encoding="utf-8"))
    if record.get("schema") != SCHEMA or not isinstance(record.get("blobs"), dict):
        raise ValueError("source guard record has an unexpected schema")
    return record


def scan_untracked_test_inputs(root: Path, blobs: dict[str, str]) -> list[str]:
    """Test modules and conftest files on disk, in discoverable places, not in HEAD."""
    found: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(current, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        dirnames[:] = [
            d for d in dirnames
            if not (rel_dir == "" and (d in _SCAN_PRUNE_ROOT or d.startswith(".venv")))
            and d not in _SCAN_PRUNE_ANY and not d.startswith(".") and not d.endswith(".egg")
        ]
        in_tests = "tests" in rel_dir.split("/")
        for name in filenames:
            is_test = name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))
            if name == "conftest.py" or (is_test and in_tests):
                rel = f"{rel_dir}/{name}" if rel_dir else name
                if rel not in blobs:
                    found.append(rel)
    return sorted(found)


def verify(directory: Path) -> tuple[int, list[str]]:
    try:
        record = load_prepared(directory)
    except (OSError, ValueError) as exc:
        return 2, [f"source guard record unusable: {exc}"]
    root = Path(record["root"])
    problems: list[str] = []
    try:
        now = _git(root, "rev-parse", "HEAD").decode().strip()
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return 2, [f"cannot read HEAD: {exc}"]
    if now != record["head"]:
        problems.append(f"head-changed: HEAD moved from {record['head']} to {now} during validation")
    violations_dir = directory / "violations"
    if not violations_dir.is_dir():
        return 2, ["source guard violation directory is missing"]
    seen: set[str] = set()
    for path in sorted(violations_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                item = json.loads(line)
                text = f"{item['kind']}: {item['path']}"
            except (ValueError, KeyError, TypeError):
                text = f"unreadable-violation-record: {path.name}"
            if text not in seen:
                seen.add(text)
                problems.append(text)
    for rel in scan_untracked_test_inputs(root, record["blobs"]):
        problems.append(f"untracked-test-input-at-end: {rel}")
    return (1 if problems else 0), problems


class _Guard:
    """In-process enforcement for one pytest process (see module docstring)."""

    def __init__(self, directory: Path) -> None:
        record = load_prepared(directory)
        self.tree: str = record["tree"]
        self.blobs: dict[str, str] = record["blobs"]
        roots = {record["root"], os.path.realpath(record["root"])}
        self.prefixes = tuple(sorted({r.rstrip(os.sep) + os.sep for r in roots}))
        self.real_prefix = os.path.realpath(record["root"]).rstrip(os.sep) + os.sep
        exempt = {sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix, record["guard_dir"]}
        self.exempt = tuple(sorted({os.path.realpath(p).rstrip(os.sep) + os.sep for p in exempt}))
        self.untracked_files = {u for u in record["untracked"] if not u.endswith("/")}
        self.untracked_dirs = {u for u in record["untracked"] if u.endswith("/")}
        self.violation_file = directory / "violations" / f"{os.getpid()}.jsonl"
        self.code_dir = directory / "code"
        self.salt = f"{SCHEMA}|{sys.version}|{sys.implementation.cache_tag}|{sys.flags.optimize}"
        self.violations: list[tuple[str, str]] = []
        self._reported: set[tuple[str, str]] = set()
        self._local = threading.local()

    def relative(self, path: object) -> str | None:
        """Repository-relative POSIX path, or None outside the root or exempt. Never raises."""
        try:
            text = _fsdecode(path) if isinstance(path, (str, bytes)) else _fspath(path)  # type: ignore[arg-type]
            absolute = _abspath(text) if text else ""
        except Exception:  # not a path, or a test broke a path primitive
            return None
        if not absolute.startswith(self.prefixes):
            return None
        try:
            real = _realpath(absolute)
        except Exception:  # e.g. a test made os.lstat raise: classify the lexical path
            prefix = next(p for p in self.prefixes if absolute.startswith(p))
            real = self.real_prefix + absolute[len(prefix):]
        if not real.startswith(self.real_prefix) or real.startswith(self.exempt):
            return None
        return real[len(self.real_prefix):].replace(os.sep, "/")

    def violation(self, kind: str, rel: str) -> None:
        key = (kind, rel)
        if key in self._reported:
            return
        self._reported.add(key)
        self.violations.append(key)
        self._local.busy = True
        try:
            print(f"AGENT_OS SOURCE PROVENANCE VIOLATION: {kind}: {rel}", file=sys.stderr, flush=True)
            with open(self.violation_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"kind": kind, "path": rel, "pid": os.getpid()}) + "\n")
        finally:
            self._local.busy = False

    def check_module(self, path: object, data: bytes) -> str | None:
        """HEAD's blob id when ``data`` is that blob, else None (after recording why)."""
        rel = self.relative(path)
        if rel is None:
            return None
        expected = self.blobs.get(rel)
        if expected is None:
            self.violation("untracked-module", rel)
        elif blob_id(data) != expected:
            self.violation("module-differs-from-head", rel)
        else:
            return expected
        return None

    def code(self, kind: str, filename: str, blob: str, build):  # type: ignore[no-untyped-def]
        """Code compiled from HEAD blob ``blob``, shared by this run's guarded processes.

        Callers pass ``blob`` only after the bytes they read matched it, so an entry
        holds code compiled from committed bytes. The key binds the interpreter,
        ``kind`` (how it was compiled), the filename (embedded in the code) and the blob.
        """
        key = hashlib.sha256(f"{self.salt}\0{kind}\0{filename}\0{blob}".encode()).hexdigest()
        entry = self.code_dir / f"{key}.code"
        try:
            return marshal.loads(entry.read_bytes())
        except (OSError, ValueError, EOFError, TypeError):
            pass
        code = build()
        temporary = entry.with_name(f"{key}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            temporary.write_bytes(marshal.dumps(code))
            os.replace(temporary, entry)
        except (OSError, ValueError):
            pass  # a cache miss costs time, never correctness
        return code

    def _pre_existing_untracked(self, rel: str) -> bool:
        if rel in self.untracked_files:
            return True
        index = rel.find("/")
        while index != -1:
            if rel[: index + 1] in self.untracked_dirs:
                return True
            index = rel.find("/", index + 1)
        return False

    def audit(self, event: str, args: tuple) -> None:
        if event != "open" or getattr(self._local, "busy", False):
            return
        try:
            self._audit_open(args)
        except Exception:  # an exception here would surface in the audited call
            pass

    def _audit_open(self, args: tuple) -> None:
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        if not isinstance(path, (str, bytes)):
            return
        if isinstance(mode, str):
            if any(c in mode for c in "wax+"):
                return
        elif isinstance(flags, int) and flags & _WRITE_FLAGS:
            return
        rel = self.relative(path)
        if rel is not None and self._pre_existing_untracked(rel) and not _is_tool_state(rel):
            self.violation("pre-existing-untracked-input", rel)


def _install(guard: _Guard) -> None:
    """Route repository module compilation through ``guard`` before any conftest loads."""
    import ast
    import importlib.machinery
    import importlib.util
    import inspect

    from _pytest.assertion import rewrite

    if (
        list(inspect.signature(rewrite._rewrite_test).parameters) != ["fn", "config"]
        or not callable(getattr(rewrite, "_read_pyc", None))
        or not callable(getattr(rewrite, "rewrite_asserts", None))
        or not isinstance(getattr(rewrite, "PYTEST_TAG", None), str)
    ):
        raise ImportError("pytest assertion-rewrite internals changed; source guard refuses to load")

    source_get_code = importlib.machinery.SourceFileLoader.get_code
    sourceless_get_code = importlib.machinery.SourcelessFileLoader.get_code
    extension_create = importlib.machinery.ExtensionFileLoader.create_module
    read_pyc = rewrite._read_pyc

    def get_code(self, fullname):  # type: ignore[no-untyped-def]
        path = self.get_filename(fullname)
        if guard.relative(path) is None:
            return source_get_code(self, fullname)
        data = self.get_data(path)  # the bytes compiled below; never a __pycache__ file
        blob = guard.check_module(path, data)
        if blob is None:
            return self.source_to_code(data, path)
        return guard.code("source", path, blob, lambda: self.source_to_code(data, path))

    def sourceless(self, fullname):  # type: ignore[no-untyped-def]
        rel = guard.relative(self.get_filename(fullname))
        if rel is not None:
            guard.violation("sourceless-module", rel)
        return sourceless_get_code(self, fullname)

    def extension(self, spec):  # type: ignore[no-untyped-def]
        rel = guard.relative(spec.origin) if spec.origin else None
        if rel is not None:
            guard.violation("extension-module", rel)
        return extension_create(self, spec)

    def guarded_read_pyc(source, pyc, trace=lambda x: None):  # type: ignore[no-untyped-def]
        if guard.relative(source) is not None:
            return None  # always rewrite repository files from verified bytes
        return read_pyc(source, pyc, trace)

    def guarded_rewrite_test(fn, config):  # type: ignore[no-untyped-def]
        source = fn.read_bytes()
        strfn = str(fn)

        def build():  # type: ignore[no-untyped-def]
            tree = ast.parse(source, filename=strfn)
            rewrite.rewrite_asserts(tree, source, strfn, config)
            return compile(tree, strfn, "exec", dont_inherit=True)

        blob = guard.check_module(fn, source)
        # The pass hook is the only configuration the rewrite compiles in.
        kind = f"{rewrite.PYTEST_TAG}|{bool(config is not None and config.getini('enable_assertion_pass_hook'))}"
        code = build() if blob is None else guard.code(kind, strfn, blob, build)
        return importlib.util.source_hash(source), code

    importlib.machinery.SourceFileLoader.get_code = get_code
    importlib.machinery.SourcelessFileLoader.get_code = sourceless
    importlib.machinery.ExtensionFileLoader.create_module = extension
    rewrite._read_pyc = guarded_read_pyc
    rewrite._rewrite_test = guarded_rewrite_test
    sys.addaudithook(guard.audit)
    for name, module in list(sys.modules.items()):
        filename = getattr(module, "__file__", None)
        rel = guard.relative(filename) if isinstance(filename, str) else None
        if rel is not None and name != __name__:
            guard.violation("imported-before-guard", rel)


_GUARD: _Guard | None = None
if __name__ != "__main__":
    _directory = os.environ.pop(ENV_DIR, "")  # never inherited by a test's own subprocesses
    if _directory:
        _GUARD = _Guard(Path(_directory))
        _install(_GUARD)

    import pytest

    def pytest_configure(config) -> None:  # type: ignore[no-untyped-def]
        if _GUARD is None:
            raise pytest.UsageError(f"{PLUGIN} loaded without {ENV_DIR}; refusing an unguarded run")

    def pytest_itemcollected(item) -> None:  # type: ignore[no-untyped-def]
        assert _GUARD is not None
        rel = _GUARD.relative(item.path)
        if rel is None or rel not in _GUARD.blobs:
            _GUARD.violation("untracked-test-file", rel or str(item.path))
        item.user_properties.append((PROPERTY, _GUARD.tree))

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
        if _GUARD is not None and _GUARD.violations:
            print(
                f"AGENT_OS SOURCE PROVENANCE: {len(_GUARD.violations)} violation(s); "
                "this run did not execute only the committed source",
                file=sys.stderr, flush=True,
            )
            if session.exitstatus == 0:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--repo", type=Path, required=True)
    prep.add_argument("--out", type=Path, required=True)
    prep.add_argument("--head", default=None, help="required HEAD commit (CI_JUNIT_HEAD_SHA)")
    check = commands.add_parser("verify")
    check.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        try:
            record = prepare(args.repo, args.out, args.head)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"source guard: {exc}", file=sys.stderr)
            return 2
        print(f"source guard: HEAD {record['head']} tree {record['tree']}; "
              f"{len(record['blobs'])} tracked files, {len(record['untracked'])} pre-existing untracked entries")
        return 0
    code, problems = verify(args.dir)
    for problem in problems:
        print(f"source provenance: {problem}", file=sys.stderr if code else sys.stdout)
    print("source provenance: " + ("CLEAN" if code == 0 else "VIOLATIONS" if code == 1 else "ERROR"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
