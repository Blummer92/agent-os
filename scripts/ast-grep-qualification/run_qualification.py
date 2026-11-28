#!/usr/bin/env python3
"""ast-grep qualification harness (DRAFT-ONLY, never tested on GitHub Actions).

Source archive SHA-256:
  3c11d10df368ea8d2f2a1dac88fef726cba492cb3f549a50373075ecbc4a7a7c
Baseline rule/pattern definitions are copied as DATA from
  staging/ckr-analyzer-review/astgrep/adversary.py (TARGETS, lines 19-31;
  CONTROL, lines 32-63). See draft/RULES.md for the inventory with
  file/line references. No new baseline rule is invented here: the four
  RELATIONAL_PROBES below are explicitly labelled draft probes, not
  baseline rules, because adversary.py defines no inside/has/precedes/
  follows rule (see RULES.md section 2).

This harness is new authorship. It is stdlib-only except for the pinned
``ast_grep_py`` import, which happens lazily inside the engine functions so
that a missing/wrong engine is recorded as ``blocked`` instead of crashing
the harness before any output is written.

Contract (see draft/ast-grep-qualification.yml):
  * Inputs are bounded source snapshots supplied as FILES in a scratch
    directory, described by a JSON manifest. Snapshots are read as TEXT
    ONLY: they are never imported, never exec()ed, never passed to a
    shell, and no PR-supplied config or script is ever executed.
  * The harness never invokes a bare ``sg`` binary. The system ``sg`` is a
    group-switching utility, not ast-grep (baseline REPORT.md). A CLI
    outline attempt happens ONLY when an explicit binary path AND a
    verified SHA-256 are supplied, the hash matches, and the resolved
    path is not /usr/bin/sg; even then only ``--version`` is run and the
    outline itself stays ``unobserved`` (its subcommand shape was not
    verified for 0.51.3 in this draft). Otherwise CLI outline is
    ``unobserved`` with the reason recorded.
  * Cold install time is measured by the WORKFLOW, not by this script.
    Accept it as an input file (--install-timing) if present; otherwise
    mark it ``unobserved``. Nothing in performance.json is estimated.
  * Status values used anywhere in outputs are ONLY:
    observed-pass, observed-fail, blocked, unobserved, unsupported.
  * Exit codes: 2 = blocked (the native engine did not genuinely execute:
    version mismatch, import failure, or no SgRoot parse/find succeeded);
    1 = engine executed but at least one observed-fail; 0 = no observed
    failure and no block (observed-pass / unsupported / unobserved only).

Bounded handling: files over --max-bytes (default 120_000, the baseline
CAP) or containing NUL bytes are skipped as ``unsupported`` with the reason
recorded, never crashed on. Findings are capped per file, matched text is
capped, output is streamed, and a soft overall deadline is enforced
between units of work (a single native call cannot be interrupted safely,
so an over-budget unit is flagged after it returns rather than killed).
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import resource
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

HARNESS_VERSION = "draft-20261128-1"
ARCHIVE_SHA256 = "3c11d10df368ea8d2f2a1dac88fef726cba492cb3f549a50373075ecbc4a7a7c"
PINNED_VERSION = "0.51.3"
PINNED_WHEEL_SHA256 = "5074a995399ad6617b2ecae108d7a7ada26b349745c1b6fea8cb554bad97b598"
PINNED_WHEEL_FILENAME = "ast_grep_py-0.51.3-cp312-cp312-manylinux_2_28_x86_64.whl"
DEFAULT_CAP = 120_000
MAX_MATCHED_TEXT = 2000
MAX_FINDINGS_PER_FILE = 1000
MAX_FILES = 10000
STATUSES = {"observed-pass", "observed-fail", "blocked", "unobserved", "unsupported"}

# ---------------------------------------------------------------------------
# Baseline data copied verbatim as frozen fixtures (adversary.py TARGETS /
# CONTROL). These are DATA, not imported code: adversary.py is never imported
# or executed by this harness.
# ---------------------------------------------------------------------------

# adversary.py lines 19-31 (TARGETS). Dict entries are reproduced exactly;
# whether ast-grep-py accepts a dict as find_all(pattern=...) is unobserved
# and is recorded per rule at run time.
TARGETS = {
    "text-guard": "if not $LABEL.strip():\n    return '(blank)'",
    "normalize-label": "normalize_label($LABEL)",
    "preview-label": "preview_label($LABEL)",
    "default-caption": "return '(unavailable)'",
    "validation": "if $OLD != $REQUESTED:\n    return '(different report)'",
    "queued": "mark_display('queued')",
    "done": "mark_display('done')",
    "format-count": "format_count($VALUE)",
    "handler-value-error": {"selector": "except_clause", "context": "try:\n    pass\nexcept ValueError:\n    $BODY"},
    "handler-exception": {"selector": "except_clause", "context": "try:\n    pass\nexcept Exception:\n    $BODY"},
    "selection-call": "_match_candidate($$$ARGS)",
}

# adversary.py lines 32-63 (CONTROL): (before, after, note).
CONTROL = {
    "conditionally-reversed": (
        "def render(label):\n    label = normalize_label(label)\n    return preview_label(label)\n",
        "def render(label, ready):\n    if ready:\n        return preview_label(label)\n    return normalize_label(label)\n",
        "Textual order changes, but paths differ. Do not equate reordering with a behavior proof.",
    ),
    "equivalent-guard-refactor": (
        "def render(label):\n    if not label.strip():\n        return '(blank)'\n    return label\n",
        "def render(label):\n    return label if label.strip() else '(blank)'\n",
        "Lost exact pattern does not mean guard behavior disappeared.",
    ),
    "fallback-added": (
        "def render(value):\n    return format_count(value)\n",
        "def render(value):\n    try:\n        return format_count(value)\n    except ValueError:\n        return '(unavailable)'\n",
        "Added handler and default caption are facts; whether that fallback is appropriate requires policy/context.",
    ),
    "display-transition-label": (
        "def show():\n    mark_display('queued')\n",
        "def show():\n    mark_display('done')\n",
        "Changed state label does not prove a valid state-machine transition.",
    ),
    "exception-broadened": (
        "def render(value):\n    try:\n        return format_count(value)\n    except ValueError:\n        return '(unavailable)'\n",
        "def render(value):\n    try:\n        return format_count(value)\n    except Exception:\n        return '(unavailable)'\n",
        "Caught names differ structurally; actual class binding and effects still need context.",
    ),
    "revision-comparison-withdrawn": (
        "def report(old, requested):\n    if old != requested:\n        return '(different report)'\n    return 'report'\n",
        "def report(old, requested):\n    return 'report'\n",
        "Exact comparison removed in this source pair; proves neither execution nor global absence of checking.",
    ),
}

# Draft probes ONLY (not baseline rules). Each rule dict is derived solely
# from TARGETS patterns / CONTROL pairs above. If the installed engine
# rejects the rule/config calling convention, the probe is recorded
# `unsupported` -- never silently rewritten as a plain pattern match.
RELATIONAL_PROBES = [
    {
        "id": "relational-probe-inside",
        "relation": "inside",
        "provenance": "draft-probe, not a baseline rule",
        "control": "conditionally-reversed",
        "side": "base",
        "rule": {
            "pattern": "normalize_label($LABEL)",
            "inside": {"pattern": "def $NAME($$$ARGS):\n    $$$BODY"},
        },
    },
    {
        "id": "relational-probe-has",
        "relation": "has",
        "provenance": "draft-probe, not a baseline rule",
        "control": "conditionally-reversed",
        "side": "base",
        "rule": {
            "pattern": "def $NAME($$$ARGS):\n    $$$BODY",
            "has": {"pattern": "normalize_label($LABEL)"},
        },
    },
    {
        "id": "relational-probe-precedes",
        "relation": "precedes",
        "provenance": "draft-probe, not a baseline rule",
        "control": "conditionally-reversed",
        "side": "base",
        "rule": {
            "pattern": "normalize_label($LABEL)",
            "precedes": {"pattern": "preview_label($LABEL)"},
        },
    },
    {
        "id": "relational-probe-follows",
        "relation": "follows",
        "provenance": "draft-probe, not a baseline rule",
        "control": "conditionally-reversed",
        "side": "base",
        "rule": {
            "pattern": "preview_label($LABEL)",
            "follows": {"pattern": "normalize_label($LABEL)"},
        },
    },
]

PYTHON_PROBE = "def render(label):\n    return normalize_label(label)\n"
YAML_PROBE = "name: probe\nlabels:\n  - alpha\n  - beta\n"


class DeadlineExceeded(Exception):
    pass


class EngineBlocked(Exception):
    """Raised when the native engine did not genuinely execute."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha1_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def bounded_text(text: str, limit: int = MAX_MATCHED_TEXT) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def span_sha256(source: str, start_line: int, end_line: int) -> str:
    lines = source.splitlines()
    span = "\n".join(lines[start_line - 1 : end_line])
    return sha256_bytes(span.encode("utf-8"))


def node_span(source: str, node) -> tuple[int, int, int, int, str]:
    """Extract (start_line, end_line, start_col, end_col, matched_text).

    Reproduces the baseline line arithmetic (adversary.py lines 96-100):
    start = range.start.line + 1; end = max(start, range.end.line +
    int(range.end.column != 0)). Columns are the engine-reported values.
    Falls back to the node's text() when a range is unavailable.
    """
    lines = source.splitlines()
    try:
        r = node.range()
        start_line = int(r.start.line) + 1
        start_col = int(r.start.column)
        end_line = max(start_line, int(r.end.line) + int(int(r.end.column) != 0))
        end_col = int(r.end.column)
    except Exception:
        try:
            text = node.text()
        except Exception:
            text = ""
        return 1, max(1, len(lines)), 0, 0, text
    if not (1 <= start_line <= end_line <= max(1, len(lines))):
        raise ValueError("out-of-range-native-finding")
    span = "\n".join(lines[start_line - 1 : end_line])
    try:
        text = node.text()
    except Exception:
        text = span
    if not isinstance(text, str):
        text = span
    return start_line, end_line, start_col, end_col, text


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

def collect_environment() -> dict:
    libc_name, libc_version = platform.libc_ver()
    glibc = "unobserved"
    glibc_detail = None
    ldd_path = shutil.which("ldd")
    if ldd_path:
        try:
            proc = subprocess.run(
                [ldd_path, "--version"],
                capture_output=True, text=True, timeout=10,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            )
            first = (proc.stdout or "").splitlines()
            if first:
                glibc = first[0].strip()[:200]
                glibc_detail = "ldd --version first line"
        except Exception as exc:  # noqa: BLE001 - record, do not crash
            glibc_detail = f"ldd probe failed: {type(exc).__name__}"
    env = {
        "harness_version": HARNESS_VERSION,
        "source_archive_sha256": ARCHIVE_SHA256,
        "python_version": sys.version.split()[0],
        "python_full": sys.version,
        "python_implementation": platform.python_implementation(),
        "os": platform.system(),
        "os_release": platform.release(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "architecture": platform.architecture()[0],
        "processor": platform.processor() or "unobserved",
        "cpu_count": os.cpu_count(),
        "libc": {"name": libc_name, "version": libc_version},
        "glibc_ldd": glibc,
        "glibc_detail": glibc_detail,
        "pinned_ast_grep_py_version": PINNED_VERSION,
        "pinned_wheel_filename": PINNED_WHEEL_FILENAME,
        "pinned_wheel_sha256": PINNED_WHEEL_SHA256,
    }
    try:
        env["installed_ast_grep_py_version"] = importlib.metadata.version("ast-grep-py")
    except importlib.metadata.PackageNotFoundError:
        env["installed_ast_grep_py_version"] = None
    except Exception as exc:  # noqa: BLE001
        env["installed_ast_grep_py_version"] = None
        env["installed_version_error"] = type(exc).__name__
    return env


# ---------------------------------------------------------------------------
# Native engine (ast-grep-py). Every successful parse/find increments the
# shared counter; the counter is the ONLY evidence for engine execution.
# ---------------------------------------------------------------------------

class Engine:
    def __init__(self) -> None:
        self.invocations = 0
        self.executed = False
        self.version: str | None = None
        self.blocked_reason: str | None = None
        self.SgRoot = None

    def verify(self) -> None:
        """Version gate. Raises EngineBlocked; never assumes execution."""
        if importlib.util.find_spec("ast_grep_py") is None:
            self.blocked_reason = "pinned-native-package-unavailable"
            raise EngineBlocked(self.blocked_reason)
        try:
            self.version = importlib.metadata.version("ast-grep-py")
        except Exception as exc:  # noqa: BLE001
            self.blocked_reason = f"version-probe-failed:{type(exc).__name__}"
            raise EngineBlocked(self.blocked_reason) from exc
        if self.version != PINNED_VERSION:
            self.blocked_reason = f"unsupported-version:{self.version}"
            raise EngineBlocked(self.blocked_reason)
        from ast_grep_py import SgRoot  # noqa: PLC0415 - lazy, pinned import only

        self.SgRoot = SgRoot

    def parse(self, source: str, language: str):
        """Parse one snippet. Counts as an invocation ONLY on success."""
        assert self.SgRoot is not None
        root = self.SgRoot(source, language).root()
        self.invocations += 1
        self.executed = True
        return root

    def has_error_node(self, root) -> bool:
        try:
            found = root.find(kind="ERROR")
            self.invocations += 1
            return found is not None
        except TypeError:
            pass
        except Exception:
            return False
        try:
            found_list = list(root.find_all(kind="ERROR"))
            self.invocations += 1
            return len(found_list) > 0
        except Exception:
            return False

    def find_all_patterns(self, root, source: str) -> tuple[list[dict], dict[str, dict]]:
        """Run every TARGETS entry. Returns (findings, per-rule outcomes).

        A rule whose call raises is recorded `unsupported` for that rule;
        other rules still run. Successful find_all calls increment the
        invocation counter; failed calls do not.
        """
        findings: list[dict] = []
        outcomes: dict[str, dict] = {}
        for rule_id, pattern in TARGETS.items():
            try:
                nodes = list(root.find_all(pattern=pattern))
            except Exception as exc:  # noqa: BLE001 - per-rule, recorded
                outcomes[rule_id] = {
                    "status": "unsupported",
                    "reason": f"find_all rejected pattern definition: {type(exc).__name__}",
                    "invocations": 0,
                }
                continue
            self.invocations += 1
            kept = 0
            out_of_range = False
            for node in nodes:
                if kept >= MAX_FINDINGS_PER_FILE:
                    break
                try:
                    s_line, e_line, s_col, e_col, text = node_span(source, node)
                except ValueError:
                    out_of_range = True
                    break
                text, truncated = bounded_text(text)
                findings.append({
                    "rule": rule_id,
                    "line_start": s_line,
                    "line_end": e_line,
                    "start_column": s_col,
                    "end_column": e_col,
                    "span_sha256": span_sha256(source, s_line, e_line),
                    "matched_text": text,
                    "matched_text_truncated": truncated,
                })
                kept += 1
            if out_of_range:
                outcomes[rule_id] = {
                    "status": "unsupported",
                    "reason": "out-of-range-native-finding",
                    "invocations": 1,
                    "findings": kept,
                }
            else:
                outcomes[rule_id] = {"status": "observed-pass", "findings": kept, "invocations": 1}
                if kept >= MAX_FINDINGS_PER_FILE and len(nodes) > MAX_FINDINGS_PER_FILE:
                    outcomes[rule_id]["truncated"] = True
                    outcomes[rule_id]["reason"] = "findings capped at MAX_FINDINGS_PER_FILE"
        findings.sort(key=lambda f: (f["rule"], f["line_start"], f["line_end"], f["start_column"]))
        return findings, outcomes

    def run_relational_probe(self, root, probe: dict, source: str) -> dict:
        """Attempt one relational probe via the rule/config convention.

        If the engine rejects the convention, the probe is `unsupported`
        and no invocation is counted. No fallback to a plain pattern.
        """
        try:
            nodes = list(root.find_all(rule=probe["rule"]))
        except TypeError as exc:
            return {
                "id": probe["id"], "relation": probe["relation"],
                "provenance": probe["provenance"], "status": "unsupported",
                "reason": f"rule/config calling convention rejected: {type(exc).__name__}",
                "findings": 0, "invocations": 0,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "id": probe["id"], "relation": probe["relation"],
                "provenance": probe["provenance"], "status": "unsupported",
                "reason": f"relational probe failed: {type(exc).__name__}",
                "findings": 0, "invocations": 0,
            }
        self.invocations += 1
        spans: list[dict] = []
        for node in nodes[:MAX_FINDINGS_PER_FILE]:
            try:
                s_line, e_line, s_col, e_col, text = node_span(source, node)
            except ValueError:
                continue
            text, truncated = bounded_text(text)
            spans.append({"line_start": s_line, "line_end": e_line,
                          "start_column": s_col, "end_column": e_col,
                          "span_sha256": span_sha256(source, s_line, e_line),
                          "matched_text": text, "matched_text_truncated": truncated})
        return {
            "id": probe["id"], "relation": probe["relation"],
            "provenance": probe["provenance"], "status": "observed-pass",
            "findings": len(nodes), "invocations": 1,
            "finding_spans": spans,
            "truncated": len(nodes) > MAX_FINDINGS_PER_FILE,
        }


# ---------------------------------------------------------------------------
# AST control (stdlib ast only; independent re-implementation of the
# baseline reference() semantics documented in RULES.md section 4).
# ---------------------------------------------------------------------------

def ast_control_findings(source: str) -> tuple[list[dict], str | None]:
    """Returns (findings, error). Findings carry rule/span/digest only."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [], f"syntax-error:{exc.msg}"
    found: list[dict] = []
    lines = source.splitlines()

    def document(node) -> dict:
        start = node.lineno
        end = node.end_lineno or start
        span = "\n".join(lines[start - 1 : end])
        return {
            "line_start": start, "line_end": end,
            "start_column": node.col_offset,
            "end_column": node.end_col_offset or 0,
            "span_sha256": sha256_bytes(span.encode("utf-8")),
        }

    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            key = {"normalize_label": "normalize-label", "preview_label": "preview-label",
                   "format_count": "format-count", "_match_candidate": "selection-call"}.get(n.func.id)
            if n.func.id == "mark_display" and len(n.args) == 1 and isinstance(n.args[0], ast.Constant):
                key = n.args[0].value if n.args[0].value in {"queued", "done"} else None
            if key:
                found.append({"rule": key, **document(n)})
        if isinstance(n, ast.ExceptHandler) and isinstance(n.type, ast.Name):
            key = {"ValueError": "handler-value-error", "Exception": "handler-exception"}.get(n.type.id)
            if key:
                found.append({"rule": key, **document(n)})
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value == "(unavailable)":
            found.append({"rule": "default-caption", **document(n)})
        if isinstance(n, ast.If) and len(n.body) == 1 and isinstance(n.body[0], ast.Return):
            v = n.body[0].value
            if not isinstance(v, ast.Constant):
                continue
            key = None
            if (v.value == "(blank)" and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not)
                    and isinstance(n.test.operand, ast.Call) and isinstance(n.test.operand.func, ast.Attribute)
                    and n.test.operand.func.attr == "strip"):
                key = "text-guard"
            if (v.value == "(different report)" and isinstance(n.test, ast.Compare)
                    and len(n.test.ops) == 1 and isinstance(n.test.ops[0], ast.NotEq)):
                key = "validation"
            if key:
                found.append({"rule": key, **document(n)})
    found.sort(key=lambda f: (f["rule"], f["line_start"], f["line_end"]))
    return found, None


def compare_findings(native: list[dict], control: list[dict]) -> dict:
    """Per-case comparison on IDENTICAL inputs. Neither side is ground truth."""
    def keyset(rows):
        return sorted((r["rule"], r["line_start"], r["line_end"]) for r in rows)

    n_keys, c_keys = keyset(native), keyset(control)
    if n_keys == c_keys:
        return {"status": "observed-pass", "native_count": len(native),
                "control_count": len(control), "only_native": [], "only_control": []}
    n_set, c_set = set(n_keys), set(c_keys)
    return {"status": "observed-fail", "native_count": len(native),
            "control_count": len(control),
            "only_native": [list(k) for k in sorted(n_set - c_set)],
            "only_control": [list(k) for k in sorted(c_set - n_set)]}


# ---------------------------------------------------------------------------
# Snapshot intake (text only, never import/exec)
# ---------------------------------------------------------------------------

_BLOB_RE = re.compile(r"^[a-f0-9]{40}$")
_COMMIT_RE = re.compile(r"^[a-f0-9]{40}$")


def load_manifest(manifest_path: Path, snapshots_dir: Path, max_bytes: int) -> tuple[list[dict], list[dict]]:
    """Validate the manifest and read snapshot bytes. Returns (cases, problems).

    Each case carries its provenance; problems are recorded per snapshot
    with status blocked/unsupported and the snapshot is not analysed.
    """
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [], [{"file": str(manifest_path), "status": "blocked",
                     "reason": f"manifest-unreadable:{type(exc).__name__}"}]
    entries = manifest.get("snapshots")
    if not isinstance(entries, list):
        return [], [{"file": str(manifest_path), "status": "blocked",
                     "reason": "manifest-missing-snapshots-list"}]
    if len(entries) > MAX_FILES:
        return [], [{"file": str(manifest_path), "status": "blocked",
                     "reason": "manifest-exceeds-MAX_FILES"}]
    cases: list[dict] = []
    problems: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append({"status": "blocked", "reason": "manifest-entry-not-object"})
            continue
        rel = entry.get("file")
        if not isinstance(rel, str) or not rel:
            problems.append({**entry, "status": "blocked", "reason": "missing-file-field"})
            continue
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts:
            problems.append({**entry, "status": "blocked", "reason": "unsafe-file-path"})
            continue
        if rel in seen:
            problems.append({**entry, "status": "blocked", "reason": "duplicate-file-entry"})
            continue
        seen.add(rel)
        blob_sha = entry.get("blob_sha")
        if not isinstance(blob_sha, str) or not _BLOB_RE.match(blob_sha):
            problems.append({**entry, "status": "blocked", "reason": "invalid-blob-sha"})
            continue
        for field in ("base", "head", "merge_base"):
            value = entry.get(field)
            if value is not None and (not isinstance(value, str) or not _COMMIT_RE.match(value)):
                problems.append({**entry, "status": "blocked", "reason": f"invalid-{field}-sha"})
                break
        else:
            fpath = snapshots_dir / rel
            try:
                raw = fpath.read_bytes()
            except Exception as exc:  # noqa: BLE001
                problems.append({**entry, "status": "blocked",
                                 "reason": f"snapshot-unreadable:{type(exc).__name__}"})
                continue
            if len(raw) > max_bytes:
                problems.append({**entry, "status": "unsupported",
                                 "reason": f"size-over-bound:{len(raw)}>{max_bytes}",
                                 "bytes": len(raw)})
                continue
            if b"\0" in raw:
                problems.append({**entry, "status": "unsupported",
                                 "reason": "binary-content-nul-byte", "bytes": len(raw)})
                continue
            if sha1_blob(raw) != blob_sha:
                problems.append({**entry, "status": "blocked",
                                 "reason": "pin-mismatch: git blob SHA-1 does not match manifest blob_sha",
                                 "bytes": len(raw)})
                continue
            try:
                source = raw.decode("utf-8")
            except UnicodeDecodeError:
                problems.append({**entry, "status": "unsupported",
                                 "reason": "not-utf8", "bytes": len(raw)})
                continue
            cases.append({**entry, "source": source, "bytes": len(raw),
                          "source_sha256": sha256_bytes(raw)})
    return cases, problems


def changed_lines(base_source: str | None, head_source: str | None) -> dict:
    """Changed-line evidence from difflib (n=0), mirroring the baseline's
    unified-diff hunk headers. Missing side -> unobserved, never invented."""
    if base_source is None or head_source is None:
        return {"status": "unobserved", "reason": "one side absent (added/removed file)",
                "hunks": [], "base_changed_lines": [], "head_changed_lines": []}
    delta = list(difflib.unified_diff(base_source.splitlines(), head_source.splitlines(), n=0, lineterm=""))
    hunks = [ln for ln in delta if ln.startswith("@@")]
    base_lines: list[int] = []
    head_lines: list[int] = []
    for hunk in hunks:
        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", hunk)
        if not m:
            continue
        b_start, b_count = int(m.group(1)), int(m.group(2) or 1)
        h_start, h_count = int(m.group(3)), int(m.group(4) or 1)
        base_lines.extend(range(b_start, b_start + b_count))
        head_lines.extend(range(h_start, h_start + h_count))
    return {"status": "observed-pass", "hunks": hunks,
            "base_changed_lines": base_lines, "head_changed_lines": head_lines}


# ---------------------------------------------------------------------------
# CLI outline (unobserved unless an approved, hash-verified binary is given)
# ---------------------------------------------------------------------------

def cli_outline_probe(cli_path: str | None, cli_sha256: str | None) -> dict:
    base = {"cli_outline_status": "unobserved", "cli_path_supplied": bool(cli_path)}
    if not cli_path:
        return {**base, "reason": "no approved CLI binary path supplied; bare sg never invoked"}
    if cli_path == "/usr/bin/sg" or Path(cli_path).resolve() == Path("/usr/bin/sg"):
        return {**base, "cli_outline_status": "blocked",
                "reason": "refused: /usr/bin/sg is the system group-switching utility, not ast-grep"}
    if not cli_sha256:
        return {**base, "cli_outline_status": "blocked",
                "reason": "CLI path supplied without a verified SHA-256; binary not executed"}
    path = Path(cli_path)
    if not path.is_file():
        return {**base, "cli_outline_status": "blocked", "reason": "CLI path is not a file; binary not executed"}
    try:
        digest = sha256_bytes(path.read_bytes())
    except Exception as exc:  # noqa: BLE001
        return {**base, "cli_outline_status": "blocked", "reason": f"CLI hash unreadable: {type(exc).__name__}"}
    if digest != cli_sha256:
        return {**base, "cli_outline_status": "blocked",
                "reason": "CLI SHA-256 mismatch; binary not executed",
                "observed_sha256": digest}
    # Hash verified: run ONLY --version, read-only, token-free env, timeout.
    try:
        proc = subprocess.run(
            [str(path), "--version"], capture_output=True, text=True, timeout=10,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
        version_out, _trunc = bounded_text((proc.stdout or "") + (proc.stderr or ""), 500)
        return {**base, "cli_outline_status": "unobserved",
                "reason": "outline subcommand shape not verified for 0.51.3 in this draft; "
                          "only --version was run, no outline was executed",
                "cli_version_output": version_out, "cli_exit_code": proc.returncode,
                "cli_sha256_verified": True}
    except Exception as exc:  # noqa: BLE001
        return {**base, "cli_outline_status": "unobserved",
                "reason": f"--version probe failed: {type(exc).__name__}",
                "cli_sha256_verified": True}


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def dir_size_bytes(path: Path) -> int | None:
    if not path.exists():
        return None
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def junit_xml(cases: list[dict], environment: dict, summary: dict) -> str:
    suite = ET.Element("testsuite", {
        "name": "ast-grep-qualification",
        "tests": str(len(cases)),
        "failures": str(sum(1 for c in cases if c["status"] == "observed-fail")),
        "errors": str(sum(1 for c in cases if c["status"] == "blocked")),
        "skipped": str(sum(1 for c in cases if c["status"] in ("unsupported", "unobserved"))),
    })
    props = ET.SubElement(suite, "properties")
    for key in ("python_version", "platform", "machine", "pinned_ast_grep_py_version",
                "installed_ast_grep_py_version"):
        ET.SubElement(props, "property", {"name": key, "value": str(environment.get(key))})
    ET.SubElement(props, "property", {"name": "native_engine_invocations",
                                      "value": str(summary.get("native_engine_invocations", 0))})
    for case in cases:
        tc = ET.SubElement(suite, "testcase", {
            "classname": "ast-grep-qualification",
            "name": case["name"],
            "time": f"{case.get('duration_ns', 0) / 1e9:.6f}",
        })
        if case["status"] == "observed-fail":
            el = ET.SubElement(tc, "failure", {"message": case.get("reason", "observed-fail")})
            el.text = case.get("detail", "")[:2000]
        elif case["status"] == "blocked":
            el = ET.SubElement(tc, "error", {"message": case.get("reason", "blocked")})
            el.text = case.get("detail", "")[:2000]
        elif case["status"] in ("unsupported", "unobserved"):
            ET.SubElement(tc, "skipped", {"message": case.get("reason", case["status"])})
    return ET.tostring(suite, encoding="unicode", xml_declaration=True)


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    started_ns = time.perf_counter_ns()
    deadline_ns = started_ns + int(args.deadline_seconds * 1e9)
    rusage_start = resource.getrusage(resource.RUSAGE_SELF)

    def past_deadline() -> bool:
        return time.perf_counter_ns() > deadline_ns

    environment = collect_environment()
    failures: list[dict] = []
    junit_cases: list[dict] = []
    native_rows: list[dict] = []
    span_rows: list[dict] = []
    comparisons: list[dict] = []
    per_case_perf: list[dict] = []
    total_findings = 0
    unsupported_files = 0
    failed_files = 0

    engine = Engine()
    engine_executed = False
    blocked_reason: str | None = None
    try:
        engine.verify()
    except EngineBlocked as exc:
        blocked_reason = str(exc)

    # --- engine smoke probes: Python + YAML parse (counted invocations) ---
    smoke: dict = {"python_parse": None, "yaml_parse": None}
    if blocked_reason is None:
        for label, source, language in (
            ("python_parse", PYTHON_PROBE, "python"),
            ("yaml_parse", YAML_PROBE, "yaml"),
        ):
            t0 = time.perf_counter_ns()
            try:
                root = engine.parse(source, language)
                has_err = engine.has_error_node(root)
                smoke[label] = {
                    "status": "observed-fail" if has_err else "observed-pass",
                    "reason": "ERROR node present" if has_err else None,
                    "duration_ns": time.perf_counter_ns() - t0,
                }
            except Exception as exc:  # noqa: BLE001
                smoke[label] = {"status": "unsupported",
                                "reason": f"{language} SgRoot parse failed: {type(exc).__name__}",
                                "duration_ns": time.perf_counter_ns() - t0}
            junit_cases.append({"name": f"engine-smoke-{label}", **smoke[label]})
        engine_executed = engine.executed
        if not engine_executed:
            blocked_reason = "engine-did-not-execute: no SgRoot parse succeeded"
    else:
        for label in ("python_parse", "yaml_parse"):
            smoke[label] = {"status": "blocked", "reason": blocked_reason, "duration_ns": 0}
            junit_cases.append({"name": f"engine-smoke-{label}", **smoke[label]})

    # --- snapshots ---
    snapshot_cases: list[dict] = []
    snapshot_problems: list[dict] = []
    if args.snapshots_dir and args.manifest:
        snapshot_cases, snapshot_problems = load_manifest(
            Path(args.manifest), Path(args.snapshots_dir), args.max_bytes)
    elif args.snapshots_dir or args.manifest:
        snapshot_problems.append({"status": "blocked",
                                  "reason": "snapshots-dir and manifest must be supplied together"})
    for problem in snapshot_problems:
        if problem.get("status") == "unsupported":
            unsupported_files += 1
        failures.append({"kind": "snapshot-intake", **{k: v for k, v in problem.items()
                                                       if k in ("status", "reason", "file", "path", "pr", "side", "bytes")}})
        junit_cases.append({"name": f"snapshot-intake-{problem.get('file') or problem.get('path') or 'unknown'}",
                            "status": problem["status"], "reason": problem.get("reason", ""),
                            "duration_ns": 0})

    # Pair base/head sides for changed-line evidence.
    by_pair: dict[tuple, dict[str, dict]] = {}
    for case in snapshot_cases:
        by_pair.setdefault((case.get("pr"), case.get("path")), {})[case.get("side")] = case
    pair_changes: dict[tuple, dict] = {}
    for key, sides in by_pair.items():
        pair_changes[key] = changed_lines(
            sides.get("base", {}).get("source"), sides.get("head", {}).get("source"))

    # --- analyse each snapshot with the native engine + AST control ---
    for case in snapshot_cases:
        if past_deadline():
            failures.append({"kind": "snapshot", "pr": case.get("pr"), "path": case.get("path"),
                             "side": case.get("side"), "status": "unobserved",
                             "reason": "deadline-exceeded"})
            junit_cases.append({"name": f"snapshot-{case.get('pr')}-{case.get('side')}-{case.get('path')}",
                                "status": "unobserved", "reason": "deadline-exceeded", "duration_ns": 0})
            continue
        t0 = time.perf_counter_ns()
        source = case["source"]
        language = case.get("language") or ("yaml" if str(case.get("path", "")).endswith((".yml", ".yaml")) else "python")
        context = {
            "repo": case.get("repo", "Blummer92/agent-os"),
            "pr": case.get("pr"), "merge_base": case.get("merge_base"),
            "base": case.get("base"), "head": case.get("head"),
            "blob_sha": case.get("blob_sha"), "path": case.get("path"),
            "side": case.get("side"),
            "before_after": "before" if case.get("side") == "base" else "after",
            "changed_lines": pair_changes[(case.get("pr"), case.get("path"))],
            "source_sha256": case["source_sha256"],
            "source_bytes": case["bytes"],
            "analyzer_version": engine.version,
            "analyzer": "ast-grep-py",
        }
        if blocked_reason is not None:
            status = "blocked"
            native_findings: list[dict] = []
            rule_outcomes = {rid: {"status": "blocked", "reason": blocked_reason} for rid in TARGETS}
            failed_files += 1
        else:
            try:
                ast.parse(source) if language == "python" else None
            except SyntaxError:
                pass  # AST control reports the syntax error; engine still runs.
            try:
                root = engine.parse(source, language)
            except Exception as exc:  # noqa: BLE001
                status = "blocked"
                native_findings = []
                rule_outcomes = {rid: {"status": "blocked", "reason": f"parse failed: {type(exc).__name__}"} for rid in TARGETS}
                failures.append({"kind": "snapshot", **context, "status": "blocked",
                                 "reason": f"parse failed: {type(exc).__name__}"})
                failed_files += 1
            else:
                if engine.has_error_node(root) and language == "python":
                    status = "unsupported"
                    native_findings = []
                    rule_outcomes = {rid: {"status": "unsupported", "reason": "ERROR parse node"} for rid in TARGETS}
                    unsupported_files += 1
                else:
                    native_findings, rule_outcomes = engine.find_all_patterns(root, source)
                    status = "unsupported" if any(
                        o.get("status") == "unsupported" for o in rule_outcomes.values()) else "observed-pass"
                    if status == "observed-fail":
                        unsupported_files += 1
        duration_ns = time.perf_counter_ns() - t0
        for finding in native_findings:
            row = {**context, **finding, "status": status}
            native_rows.append(row)
            span_rows.append({
                "repo": context["repo"], "pr": context["pr"], "merge_base": context["merge_base"],
                "base": context["base"], "head": context["head"], "blob_sha": context["blob_sha"],
                "path": context["path"], "side": context["side"],
                "rule": finding["rule"], "line_start": finding["line_start"],
                "line_end": finding["line_end"], "start_column": finding["start_column"],
                "end_column": finding["end_column"], "span_sha256": finding["span_sha256"],
                "matched_text": finding["matched_text"],
                "matched_text_truncated": finding["matched_text_truncated"],
                "source_sha256": context["source_sha256"],
                "analyzer_version": context["analyzer_version"], "status": status,
            })
        total_findings += len(native_findings)
        # AST control on IDENTICAL input.
        c_t0 = time.perf_counter_ns()
        control_findings, control_error = ast_control_findings(source) if language == "python" else ([], "ast-control-python-only")
        control_duration = time.perf_counter_ns() - c_t0
        if control_error:
            comparison = {"status": "unsupported", "reason": control_error,
                          "native_count": len(native_findings), "control_count": 0,
                          "only_native": [], "only_control": []}
        elif any(o.get("status") == "unsupported" for o in rule_outcomes.values()):
            comparison = {"status": "unsupported",
                          "reason": "native side has unsupported rule(s); comparison not asserted",
                          "native_count": len(native_findings), "control_count": len(control_findings),
                          "only_native": [], "only_control": []}
        else:
            comparison = compare_findings(native_findings, control_findings)
        comparisons.append({**context, "comparison": comparison,
                            "native_findings": native_findings,
                            "control_findings": control_findings,
                            "control_error": control_error})
        per_case_perf.append({
            "kind": "snapshot", "pr": context["pr"], "path": context["path"], "side": context["side"],
            "status": status, "duration_ns": duration_ns,
            "control_duration_ns": control_duration,
            "findings": len(native_findings), "bytes": case["bytes"],
            "native_invocations_at_case_end": engine.invocations,
        })
        junit_cases.append({"name": f"snapshot-{context['pr']}-{context['side']}-{context['path']}",
                            "status": status,
                            "reason": "; ".join(o.get("reason", "") for o in rule_outcomes.values() if o.get("reason")) or None,
                            "duration_ns": duration_ns})
        junit_cases.append({"name": f"ast-control-{context['pr']}-{context['side']}-{context['path']}",
                            "status": comparison["status"],
                            "reason": comparison.get("reason"),
                            "duration_ns": control_duration})

    # --- benign controls (both backends, identical inputs) ---
    for control_id, (before, after, note) in CONTROL.items():
        for side, source in (("base", before), ("head", after)):
            if past_deadline():
                junit_cases.append({"name": f"control-{control_id}-{side}", "status": "unobserved",
                                    "reason": "deadline-exceeded", "duration_ns": 0})
                continue
            t0 = time.perf_counter_ns()
            context = {"repo": "Blummer92/agent-os", "pr": None, "merge_base": None,
                       "base": None, "head": None, "blob_sha": None, "path": None,
                       "side": side, "before_after": "before" if side == "base" else "after",
                       "changed_lines": {"status": "unobserved", "reason": "control pair has no diff hunk"},
                       "source_sha256": sha256_bytes(source.encode("utf-8")),
                       "source_bytes": len(source.encode("utf-8")),
                       "analyzer_version": engine.version, "analyzer": "ast-grep-py",
                       "case_id": control_id, "control_note": note}
            if blocked_reason is not None:
                status = "blocked"
                native_findings, rule_outcomes = [], {rid: {"status": "blocked", "reason": blocked_reason} for rid in TARGETS}
            else:
                try:
                    root = engine.parse(source, "python")
                    native_findings, rule_outcomes = engine.find_all_patterns(root, source)
                    status = "unsupported" if any(
                        o.get("status") == "unsupported" for o in rule_outcomes.values()) else "observed-pass"
                except Exception as exc:  # noqa: BLE001
                    status = "blocked"
                    native_findings, rule_outcomes = [], {rid: {"status": "blocked", "reason": f"parse failed: {type(exc).__name__}"} for rid in TARGETS}
            duration_ns = time.perf_counter_ns() - t0
            for finding in native_findings:
                row = {**context, **finding, "status": status}
                native_rows.append(row)
                span_rows.append({
                    "repo": context["repo"], "pr": None, "path": None, "side": side,
                    "case_id": control_id, "rule": finding["rule"],
                    "line_start": finding["line_start"], "line_end": finding["line_end"],
                    "start_column": finding["start_column"], "end_column": finding["end_column"],
                    "span_sha256": finding["span_sha256"], "matched_text": finding["matched_text"],
                    "matched_text_truncated": finding["matched_text_truncated"],
                    "source_sha256": context["source_sha256"],
                    "analyzer_version": context["analyzer_version"], "status": status,
                })
            total_findings += len(native_findings)
            control_findings, control_error = ast_control_findings(source)
            if control_error or any(o.get("status") == "unsupported" for o in rule_outcomes.values()):
                comparison = {"status": "unsupported",
                              "reason": control_error or "native side has unsupported rule(s)",
                              "native_count": len(native_findings), "control_count": len(control_findings),
                              "only_native": [], "only_control": []}
            else:
                comparison = compare_findings(native_findings, control_findings)
            comparisons.append({**context, "comparison": comparison,
                                "native_findings": native_findings,
                                "control_findings": control_findings,
                                "control_error": control_error})
            per_case_perf.append({"kind": "control", "case_id": control_id, "side": side,
                                  "status": status, "duration_ns": duration_ns,
                                  "findings": len(native_findings),
                                  "native_invocations_at_case_end": engine.invocations})
            junit_cases.append({"name": f"control-{control_id}-{side}", "status": status,
                                "reason": None, "duration_ns": duration_ns})
            junit_cases.append({"name": f"ast-control-{control_id}-{side}",
                                "status": comparison["status"], "reason": comparison.get("reason"),
                                "duration_ns": duration_ns})

    # --- relational probes (draft probes only; see RULES.md section 2) ---
    relational_results: list[dict] = []
    if blocked_reason is None:
        base_source = CONTROL["conditionally-reversed"][0]
        try:
            root = engine.parse(base_source, "python")
            for probe in RELATIONAL_PROBES:
                t0 = time.perf_counter_ns()
                result = engine.run_relational_probe(root, probe, base_source)
                result["duration_ns"] = time.perf_counter_ns() - t0
                relational_results.append(result)
                junit_cases.append({"name": probe["id"], "status": result["status"],
                                    "reason": result.get("reason"), "duration_ns": result["duration_ns"]})
        except Exception as exc:  # noqa: BLE001
            for probe in RELATIONAL_PROBES:
                relational_results.append({**probe, "status": "blocked",
                                           "reason": f"probe parse failed: {type(exc).__name__}",
                                           "findings": 0, "invocations": 0, "duration_ns": 0})
                junit_cases.append({"name": probe["id"], "status": "blocked",
                                    "reason": f"probe parse failed: {type(exc).__name__}", "duration_ns": 0})
    else:
        for probe in RELATIONAL_PROBES:
            relational_results.append({**probe, "status": "blocked", "reason": blocked_reason,
                                       "findings": 0, "invocations": 0, "duration_ns": 0})
            junit_cases.append({"name": probe["id"], "status": "blocked",
                                "reason": blocked_reason, "duration_ns": 0})

    # --- CLI outline ---
    cli_result = cli_outline_probe(args.cli_path, args.cli_sha256)
    cli_status = cli_result.pop("cli_outline_status")
    junit_cases.append({"name": "cli-outline", "status": cli_status,
                        "reason": cli_result.get("reason"), "duration_ns": 0})

    # --- performance (measured only, never estimated) ---
    rusage_end = resource.getrusage(resource.RUSAGE_SELF)
    total_ns = time.perf_counter_ns() - started_ns
    install_timing: dict = {"status": "unobserved", "reason": "no install-timing input file supplied"}
    if args.install_timing:
        try:
            raw_timing = json.loads(Path(args.install_timing).read_text(encoding="utf-8"))
            if isinstance(raw_timing, dict) and "cold_install_ns" in raw_timing:
                install_timing = {"status": "observed-pass",
                                  "cold_install_ns": int(raw_timing["cold_install_ns"]),
                                  "steps": raw_timing.get("steps", [])}
            elif isinstance(raw_timing, dict) and "started_ns" in raw_timing and "ended_ns" in raw_timing:
                install_timing = {"status": "observed-pass",
                                  "cold_install_ns": int(raw_timing["ended_ns"]) - int(raw_timing["started_ns"]),
                                  "steps": raw_timing.get("steps", [])}
            else:
                install_timing = {"status": "unobserved",
                                  "reason": "install-timing file present but schema unrecognised (needs cold_install_ns or started_ns/ended_ns)"}
        except Exception as exc:  # noqa: BLE001
            install_timing = {"status": "unobserved", "reason": f"install-timing unreadable: {type(exc).__name__}"}
    snapshot_bytes = sum(c["bytes"] for c in snapshot_cases)
    package_dir_size = None
    try:
        spec = importlib.util.find_spec("ast_grep_py")
        if spec and spec.origin:
            package_dir_size = dir_size_bytes(Path(spec.origin).parent)
    except Exception:  # noqa: BLE001
        package_dir_size = None
    performance = {
        "status": "observed-pass",
        "measured_only": True,
        "cold_install": install_timing,
        "warm_execution_ns": total_ns,
        "warm_execution_seconds": total_ns / 1e9,
        "per_case": per_case_perf,
        "per_pr": _per_pr_perf(per_case_perf),
        "totals": {
            "files_analysed": len(snapshot_cases),
            "control_sides_analysed": sum(1 for p in per_case_perf if p["kind"] == "control"),
            "snapshot_bytes": snapshot_bytes,
            "findings": total_findings,
            "unsupported_files": unsupported_files,
            "failed_files": failed_files,
            "native_engine_invocations": engine.invocations,
        },
        "resources": {
            "cpu_count": os.cpu_count(),
            "ru_maxrss_kb_start": rusage_start.ru_maxrss,
            "ru_maxrss_kb_end": rusage_end.ru_maxrss,
            "ru_utime_seconds": rusage_end.ru_utime,
            "ru_stime_seconds": rusage_end.ru_stime,
            "ru_maxrss_delta_kb": rusage_end.ru_maxrss - rusage_start.ru_maxrss,
        },
        "footprint": {
            "snapshot_bytes": snapshot_bytes,
            "ast_grep_py_package_dir_bytes": package_dir_size,
            "ast_grep_py_package_dir_status": "observed-pass" if package_dir_size is not None else "unobserved",
            "output_dir_bytes_at_write": None,  # filled after outputs are written
        },
        "bounds": {"max_bytes_per_file": args.max_bytes,
                   "max_findings_per_file": MAX_FINDINGS_PER_FILE,
                   "max_matched_text_chars": MAX_MATCHED_TEXT,
                   "deadline_seconds": args.deadline_seconds,
                   "deadline_exceeded": past_deadline()},
    }

    # --- overall status ---
    comparison_statuses = [c["comparison"]["status"] for c in comparisons]
    observed_fail = (
        any(s == "observed-fail" for s in comparison_statuses)
        or any(smoke[label]["status"] == "observed-fail" for label in smoke)
    )
    if blocked_reason is not None or not engine_executed:
        overall_status = "blocked"
        exit_code = 2
        if blocked_reason is None:
            blocked_reason = "engine-did-not-execute"
    elif observed_fail:
        overall_status = "observed-fail"
        exit_code = 1
    else:
        overall_status = "observed-pass"
        exit_code = 0
    if blocked_reason is not None:
        failures.append({"kind": "engine", "status": "blocked", "reason": blocked_reason,
                         "native_engine_invocations": engine.invocations})

    summary = {
        "harness_version": HARNESS_VERSION,
        "source_archive_sha256": ARCHIVE_SHA256,
        "status": overall_status,
        "blocked_reason": blocked_reason,
        "engine_executed": engine_executed,
        "native_engine_invocations": engine.invocations,
        "analyzer_version": engine.version,
        "pinned_version": PINNED_VERSION,
        "engine_smoke": smoke,
        "relational_probes": relational_results,
        "cli_outline": {"status": cli_status, **cli_result},
        "semgrep": {"status": "unobserved",
                    "reason": "Semgrep leg not run by this harness; second companion archive missing"},
        "snapshot_problems": snapshot_problems,
        "failures": failures,
        "totals": performance["totals"],
    }

    # --- write outputs (bounded: findings already capped/truncated) ---
    with (out_dir / "native-execution-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in native_rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    with (out_dir / "source-span-results.jsonl").open("w", encoding="utf-8") as fh:
        for row in span_rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    write_json(out_dir / "environment.json", environment)
    write_json(out_dir / "ast-control-comparison.json", {
        "status": overall_status, "cases": comparisons,
        "note": "Comparison on identical inputs; neither backend is ground truth for semantics.",
    })
    write_json(out_dir / "dependency-lock.json", {
        "status": "observed-pass" if engine.version == PINNED_VERSION else "blocked",
        "pinned": {"package": "ast-grep-py", "version": PINNED_VERSION,
                   "wheel_filename": PINNED_WHEEL_FILENAME,
                   "wheel_sha256": PINNED_WHEEL_SHA256,
                   "requirements_file": "astgrep/requirements-linux-cp312-x86_64.txt",
                   "requirements_file_sha256": "c3daddc25cf49315a7bbc8930eb97ffc2d324dc6fc61d35713606ea2b5e0ebe4"},
        "installed_version": engine.version,
        "environment": environment,
        "install_timing": install_timing,
        "note": "Wheel hash verification happens in the workflow BEFORE install; "
                "this file records the installed version only and does not re-prove the wheel hash.",
    })
    manifest = {
        "harness_version": HARNESS_VERSION,
        "source_archive_sha256": ARCHIVE_SHA256,
        "status": overall_status,
        "engine_executed": engine_executed,
        "native_engine_invocations": engine.invocations,
        "analyzer_version": engine.version,
        "pinned_version": PINNED_VERSION,
        "environment": environment,
        "snapshot_count": len(snapshot_cases),
        "snapshot_problems": len(snapshot_problems),
        "control_count": len(CONTROL),
        "rule_count": len(TARGETS),
        "relational_probe_count": len(RELATIONAL_PROBES),
        "outputs": ["environment.json", "native-execution-results.jsonl",
                    "source-span-results.jsonl", "qualification-manifest.json",
                    "dependency-lock.json", "performance.json", "failure-report.md",
                    "ast-control-comparison.json", "junit.xml"],
        "semgrep_status": "unobserved",
        "cli_outline_status": cli_status,
        "summary": summary,
    }
    write_json(out_dir / "qualification-manifest.json", manifest)
    performance["footprint"]["output_dir_bytes_at_write"] = dir_size_bytes(out_dir)
    write_json(out_dir / "performance.json", performance)
    (out_dir / "junit.xml").write_text(
        junit_xml(junit_cases, environment, summary), encoding="utf-8")
    (out_dir / "failure-report.md").write_text(
        failure_report(summary, environment, performance), encoding="utf-8")

    print(json.dumps({"status": overall_status, "blocked_reason": blocked_reason,
                      "engine_executed": engine_executed,
                      "native_engine_invocations": engine.invocations,
                      "exit_code": exit_code}, sort_keys=True))
    return exit_code


def _per_pr_perf(per_case_perf: list[dict]) -> list[dict]:
    grouped: dict = {}
    for item in per_case_perf:
        if item["kind"] != "snapshot":
            continue
        key = item["pr"]
        grouped.setdefault(key, {"pr": key, "duration_ns": 0, "findings": 0, "files": 0})
        grouped[key]["duration_ns"] += item["duration_ns"]
        grouped[key]["findings"] += item["findings"]
        grouped[key]["files"] += 1
    return sorted(grouped.values(), key=lambda g: str(g["pr"]))


def failure_report(summary: dict, environment: dict, performance: dict) -> str:
    lines = [
        "# Failure report — ast-grep qualification (draft harness)",
        "",
        f"Status: `{summary['status']}`",
        f"Engine executed: `{summary['engine_executed']}`",
        f"Native engine invocations (counted from real engine calls only): `{summary['native_engine_invocations']}`",
        f"Blocked reason: `{summary['blocked_reason'] or 'none'}`",
        f"Analyzer version: `{summary['analyzer_version']}` (pinned `{summary['pinned_version']}`)",
        f"Python: `{environment['python_version']}` on `{environment['platform']}`; glibc: `{environment['glibc_ldd']}`",
        "",
        "## Failures / blocks / unsupported / unobserved",
        "",
    ]
    items = list(summary["failures"]) + [
        {"kind": "snapshot-intake", **p} for p in summary["snapshot_problems"]]
    for probe in summary["relational_probes"]:
        if probe["status"] in ("unsupported", "blocked"):
            items.append({"kind": "relational-probe", "id": probe["id"],
                          "status": probe["status"], "reason": probe.get("reason")})
    cli = summary["cli_outline"]
    if cli["status"] != "observed-pass":
        items.append({"kind": "cli-outline", "status": cli["status"], "reason": cli.get("reason")})
    items.append({"kind": "semgrep", "status": "unobserved",
                  "reason": "Semgrep leg not run; second companion archive missing"})
    if not items:
        lines.append("No failures, blocks, unsupported, or unobserved items were recorded.")
    for item in items:
        lines.append(f"- `{item.get('kind')}` status `{item.get('status')}`: {item.get('reason') or item}")
    lines += [
        "",
        "## Performance (measured only)",
        "",
        f"- Warm execution: `{performance['warm_execution_seconds']:.3f}` s (perf_counter_ns).",
        f"- Cold install: `{performance['cold_install']}` (measured by the workflow; unobserved if no input file).",
        f"- Files analysed: `{performance['totals']['files_analysed']}`; "
        f"findings: `{performance['totals']['findings']}`; "
        f"unsupported files: `{performance['totals']['unsupported_files']}`; "
        f"failed files: `{performance['totals']['failed_files']}`.",
        "",
        "No raw source snapshots are embedded in this report. Findings carry "
        "bounded matched text and digests only.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draft ast-grep qualification harness (read snapshots as text only).")
    parser.add_argument("--snapshots-dir", type=Path, default=None,
                        help="Scratch directory holding snapshot files (text only).")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="JSON manifest describing snapshots (see load_manifest).")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory.")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_CAP,
                        help="Per-file byte bound; over-bound files are unsupported, not analysed.")
    parser.add_argument("--deadline-seconds", type=int, default=1200,
                        help="Soft overall deadline; enforced between units of work.")
    parser.add_argument("--install-timing", type=Path, default=None,
                        help="Optional workflow-measured cold-install timing JSON.")
    parser.add_argument("--cli-path", default=None,
                        help="Approved CLI binary path ONLY with --cli-sha256; never bare sg.")
    parser.add_argument("--cli-sha256", default=None,
                        help="Expected SHA-256 of the approved CLI binary; mismatch blocks execution.")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - last-resort: still write a failure report
        try:
            out_dir = Path(args.out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "failure-report.md").write_text(
                "# Failure report — ast-grep qualification (draft harness)\n\n"
                f"Status: `blocked`\n\nHarness failed before completing: "
                f"{type(exc).__name__}: {str(exc)[:500]}\n\n"
                "Engine execution: unobserved. No finding in this run may be "
                "treated as observed.\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        print(json.dumps({"status": "blocked", "blocked_reason": f"harness-error:{type(exc).__name__}",
                          "engine_executed": False, "native_engine_invocations": 0,
                          "exit_code": 2}, sort_keys=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
