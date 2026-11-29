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
  * The manifest's top-level status reflects BOTH execution and
    evidence completion: "analysis_status" is the execution verdict
    and "reporting_status" is observed-pass only when every required
    output verified on disk (see artifact-state reconciliation).
    A reporting failure leaves status "blocked", never a success.
    "analysis_status" and the top-level "status" are PHASE-1-SCOPE
    verdicts only (see Exit codes below): they never by themselves
    establish overall structural qualification. Overall structural
    qualification is reported separately as "qualification_status"
    (qualified / partial / failed / blocked), computed from the
    Phase-1 AND Phase-2 verdicts ("phase1_status" /
    "phase2_status") together with reporting completeness
    ("reporting_completeness": complete / incomplete / unverified).
    The existing "reporting_status" field keeps its observed-pass /
    blocked values unchanged; "reporting_completeness" is the
    additive complete/incomplete reading of it. The verdict never
    depends on the manifest self-digest entry in
    artifact_reconciliation.files (see the reconciliation rules).
  * Exit codes: 2 = blocked (the native engine did not genuinely execute:
    version mismatch, import failure, or no SgRoot parse/find succeeded;
    or reporting is incomplete after engine execution, i.e. a required
    output failed verification on disk -- see artifact-state
    reconciliation); 1 = engine executed but at least one observed-fail
    IN THE PHASE-1 SCOPE (a Phase-1 comparison status or a smoke probe
    -- see run()); 0 = no Phase-1 observed failure and no block
    (observed-pass / unsupported / unobserved only in that scope).
    PHASE-2 CASE OUTCOMES DO NOT DETERMINE THE EXIT CODE. The exit
    code's scope is recorded verbatim in every manifest and CLI
    summary as "workflow_exit_scope". Consequently GitHub Actions
    success (exit 0) means ONLY "Phase-1 comparisons and smoke probes
    passed (or were unsupported/unobserved) and reporting completed";
    it does NOT mean overall structural qualification, and it does
    NOT mean Phase-2 cases passed. Actions failure (exit 1 or 2)
    means the Phase-1 scope failed/blocked or reporting is
    incomplete; it says nothing by itself about Phase-2 outcomes,
    which must be read from "phase2_status" and the JUnit/row
    outputs. This Phase-1-only exit-code scope is intentional and
    preserved: Phase-2 failures stay visible in junit.xml, the
    row files, failure-report.md, and "phase2_status" /
    "qualification_status", and "qualification_status" is never
    "qualified" while a mandatory Phase-2 case has observed-fail
    status. A run that claims to qualify Phase 2 must therefore be
    read from "qualification_status", never from the exit code or
    from "status" alone.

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
import traceback
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

HARNESS_VERSION = "phase2-20261128-1"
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
# Invocation ledger (Workstream C, 2026-11-28).
#
# Defect addressed: the historic run 46207069830 reports 906 native
# engine invocations consistently (manifest / performance / JUnit /
# CLI), but row-level records reconstruct only 680 of them. The other
# 226 were real, successful engine calls whose code paths emit no
# per-attempt invocation record: API/YAML introspection probes,
# re-parses, and derivation attempts whose row-level "invocations"
# fields under-report (hardcoded 2s, discarded kind-attempt counts).
# The global Engine.invocations counter was the ONLY evidence, so the
# total was internally consistent but not independently
# reconstructable. See FINDINGS-REPORT.md for the full attribution.
#
# Fix (additive only; no existing field is renamed, removed, or
# re-valued, and no analyzer outcome, fixture expectation, or scoring
# changes): every successful parse/find now ALSO records one
# aggregated ledger entry through the single choke point
# Engine.record_invocation(), which is the ONLY place that increments
# Engine.invocations after this patch. Rejected calls (the engine
# raised) record outcome "rejected" with contribution 0, matching the
# pre-existing convention that a rejected call counts 0. The ledger
# is aggregated per (phase, operation, case, native operation,
# language, outcome, detail): one row carries the summed contribution
# and call count for that key, so the file stays small and no source
# text is ever recorded (only a SHA-256 source identity, when the
# call site knows the source). A verifier re-sums the rows and
# compares them with the global counter and with per-phase
# checkpoints recorded by run(); any mismatch blocks reporting.
#
# Bound: at most MAX_LEDGER_RECORDS distinct aggregate keys. If a
# run would exceed it, the ledger sets overflow=True and stops
# storing new keys (the counter still moves, so verification fails
# closed with a bound-exceeded problem instead of silently dropping
# evidence). Expected size for this harness is well under 500 rows:
# one row per (phase, operation, case, rule/attempt-kind) key.
#
# Detection limits, stated honestly: the verifier proves that the
# recorded rows sum to the counter and to the phase checkpoints, that
# record ids are intact, and that rejected rows contribute 0. It
# cannot prove a fabricated row did not occur if the counter was
# fabricated consistently with it, because the counter itself is
# only ever moved by record_invocation(); the choke point (no direct
# `invocations +=` anywhere else, enforced by test) is what makes
# consistent fabrication require editing the harness itself. A
# ledger file presented after a crash that prevented the ledger
# write is detected as missing; a truncated file is detected by the
# header count/total cross-check.
# ---------------------------------------------------------------------------

LEDGER_FILENAME = "invocation-ledger.jsonl"
LEDGER_VERSION = "invocation-ledger-v1"
MAX_LEDGER_RECORDS = 2000
LEDGER_PHASES = ("phase1", "introspection", "relational", "defect",
                 "yaml", "span-verification")
_LEDGER_OUTCOMES = ("success", "rejected")


def ledger_record_id(run_id: str, phase: str, operation: str, case_id: str,
                     native_operation: str, language, outcome: str,
                     detail: str) -> str:
    """Deterministic id for one aggregate ledger key (no payload)."""
    canonical = json.dumps(
        [LEDGER_VERSION, run_id, phase, operation, case_id,
         native_operation, language, outcome, detail],
        sort_keys=True, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


class InvocationLedger:
    """Aggregated record of native engine invocations for one run.

    Rows are keyed by (phase, operation, case_id, native_operation,
    language, outcome, detail). Each record() call merges into its
    key's row; the row carries the summed contribution, the call
    count, and the summed duration. No source text is stored.
    """

    def __init__(self, run_id: str | None = None) -> None:
        self.run_id = run_id or uuid.uuid4().hex
        self._rows: dict = {}
        self.overflow = False

    def record(self, *, phase: str, operation: str, case_id: str,
               native_operation: str, language=None,
               outcome: str = "success", contribution: int = 1,
               duration_ns: int = 0, detail: str = "",
               source_id: str | None = None) -> int:
        """Merge one engine attempt into its aggregate row.

        Returns the contribution to add to the global counter (1 for
        a successful call, 0 for a rejected one). Raises ValueError
        on a caller bug (bad outcome/contribution pairing); production
        call sites only ever pass (success, 1) or (rejected, 0).
        """
        if outcome not in _LEDGER_OUTCOMES:
            raise ValueError(f"unknown ledger outcome: {outcome!r}")
        if isinstance(contribution, bool) or not isinstance(contribution, int):
            raise ValueError("ledger contribution must be an int")
        if outcome == "success" and contribution != 1:
            raise ValueError("successful ledger record must contribute 1")
        if outcome == "rejected" and contribution != 0:
            raise ValueError("rejected ledger record must contribute 0")
        if not phase or not operation or not native_operation:
            raise ValueError("ledger record needs phase, operation, native_operation")
        if duration_ns < 0:
            raise ValueError("ledger duration_ns must be >= 0")
        key = (phase, operation, case_id or "", native_operation,
               language, outcome, detail or "")
        row = self._rows.get(key)
        if row is None:
            if len(self._rows) >= MAX_LEDGER_RECORDS:
                # Fail closed: stop storing, keep counting, and let
                # verification reject the run for bound overflow.
                self.overflow = True
                return contribution
            row = {
                "ledger_version": LEDGER_VERSION,
                "run_id": self.run_id,
                "record_id": ledger_record_id(
                    self.run_id, key[0], key[1], key[2], key[3],
                    key[4], key[5], key[6]),
                "phase": key[0], "operation": key[1], "case_id": key[2],
                "native_operation": key[3], "language": key[4],
                "outcome": key[5], "detail": key[6],
                "contribution": 0, "call_count": 0, "duration_ns": 0,
                "_source_ids": set(),
            }
            self._rows[key] = row
        row["call_count"] += 1
        row["contribution"] += contribution
        row["duration_ns"] += int(duration_ns)
        if source_id and len(row["_source_ids"]) < 16:
            row["_source_ids"].add(source_id)
        return contribution

    def rows(self) -> list[dict]:
        """Public rows, deterministically ordered, without internals."""
        out: list[dict] = []
        for key in sorted(self._rows, key=lambda k: tuple("" if v is None else str(v) for v in k)):
            row = dict(self._rows[key])
            sids = sorted(row.pop("_source_ids"))
            row["source_ids"] = sids
            row["source_id_count"] = len(sids)
            out.append(row)
        return out

    def total(self) -> int:
        return sum(row["contribution"] for row in self._rows.values())

    def per_phase_totals(self) -> dict:
        totals: dict = {}
        for row in self._rows.values():
            totals[row["phase"]] = totals.get(row["phase"], 0) + row["contribution"]
        return totals

    def to_payload(self, verification: dict | None = None) -> dict:
        """Manifest/summary block: totals and verification, never rows."""
        status = (verification or {}).get("status")
        return {
            "ledger_version": LEDGER_VERSION,
            "run_id": self.run_id,
            "file": LEDGER_FILENAME,
            "record_count": len(self._rows),
            "total_contribution": self.total(),
            "per_phase_totals": self.per_phase_totals(),
            "complete": status == "observed-pass",
            "overflow": self.overflow,
            "verification": verification,
        }


def verify_invocation_ledger(ledger: InvocationLedger, expected_total: int,
                             checkpoints=None,
                             max_records: int = MAX_LEDGER_RECORDS) -> dict:
    """Verify an in-memory ledger against the counter and checkpoints.

    ``checkpoints`` is a list of {"phase", "start", "end"} counter
    snapshots bracketing each phase; an end of None means the phase
    never closed (e.g. a late exception) and is a failure. Returns a
    dict with status "observed-pass" or "blocked" and a problems list.
    """
    problems: list[str] = []
    rows = ledger.rows()
    if not isinstance(ledger.run_id, str) or not ledger.run_id:
        problems.append("ledger-run-id-missing")
    if ledger.overflow:
        problems.append("ledger-bound-exceeded: more distinct aggregate keys than MAX_LEDGER_RECORDS; rows were dropped")
    if len(rows) > max_records:
        problems.append(f"ledger-record-count-exceeded: {len(rows)} > {max_records}")
    total = sum(row["contribution"] for row in rows)
    if total != expected_total:
        problems.append(f"grand-total-mismatch: ledger total {total} != engine counter {expected_total}")
    seen_ids: set[str] = set()
    for row in rows:
        if row["record_id"] in seen_ids:
            problems.append(f"duplicated-invocation-identifier: {row['record_id']}")
        seen_ids.add(row["record_id"])
        want = ledger_record_id(
            row["run_id"], row["phase"], row["operation"], row["case_id"],
            row["native_operation"], row["language"], row["outcome"], row["detail"])
        if want != row["record_id"]:
            problems.append(f"ledger-record-id-mismatch: {row['record_id']}")
        if row["run_id"] != ledger.run_id:
            problems.append("ledger-run-id-mismatch: row run_id differs from ledger run_id")
        if row["outcome"] == "success" and row["contribution"] != row["call_count"]:
            problems.append("ledger-success-contribution-mismatch: success row contribution != call count")
        if row["outcome"] == "rejected" and row["contribution"] != 0:
            problems.append("ledger-rejected-counted: rejected row contributes a non-zero count")
        if row["duration_ns"] < 0 or row["call_count"] < 1:
            problems.append("ledger-row-malformed: negative duration or call count < 1")
    phase_totals = ledger.per_phase_totals()
    seen_phases: set[str] = set()
    for cp in checkpoints or []:
        phase = cp.get("phase")
        start, end = cp.get("start"), cp.get("end")
        if phase in seen_phases:
            problems.append(f"duplicated-checkpoint-phase: {phase}")
        seen_phases.add(phase)
        if end is None:
            problems.append(f"unclosed-checkpoint: phase {phase} never closed (missing records after a late exception are not reconstructable)")
            continue
        if not isinstance(start, int) or not isinstance(end, int) or end < start:
            problems.append(f"checkpoint-malformed: {phase} start={start} end={end}")
            continue
        if phase_totals.get(phase, 0) != end - start:
            problems.append(
                f"per-phase-total-mismatch: phase {phase} ledger {phase_totals.get(phase, 0)} != checkpoint delta {end - start}")
    return {
        "status": "observed-pass" if not problems else "blocked",
        "complete": not problems,
        "problems": problems,
        "total_contribution": total,
        "per_phase_totals": phase_totals,
        "record_count": len(rows),
        "run_id": ledger.run_id,
        "checkpoints_checked": len(checkpoints or []),
    }


def _check_ledger_lines(lines: list[dict]) -> list[str]:
    """Structural checks shared by the file validator and the verifier.

    ``lines[0]`` must be the header; the rest are aggregate rows.
    Returns problem strings (empty when structurally sound).
    """
    problems: list[str] = []
    if not lines:
        return ["ledger-empty: no header line"]
    header = lines[0]
    if not isinstance(header, dict) or header.get("record_kind") != "header":
        return ["ledger-missing-header: first line is not a ledger header"]
    if header.get("ledger_version") != LEDGER_VERSION:
        problems.append("ledger-version-mismatch")
    if not isinstance(header.get("run_id"), str) or not header.get("run_id"):
        problems.append("ledger-header-run-id-missing")
    if not isinstance(header.get("record_count"), int) or isinstance(header.get("record_count"), bool):
        problems.append("ledger-header-record-count-malformed")
    if not isinstance(header.get("total_contribution"), int) or isinstance(header.get("total_contribution"), bool):
        problems.append("ledger-header-total-malformed")
    if "complete" in header and not isinstance(header.get("complete"), bool):
        problems.append("ledger-header-complete-malformed")
    data = lines[1:]
    if isinstance(header.get("record_count"), int) and header["record_count"] != len(data):
        problems.append(
            f"ledger-partial: header record_count {header['record_count']} != data rows {len(data)}; a partial ledger is presented as complete" if header.get("complete") else
            f"ledger-record-count-mismatch: header {header['record_count']} != data rows {len(data)}")
    row_total = 0
    seen_ids: set[str] = set()
    seen_keys: set[tuple] = set()
    for row in data:
        _problems_before_row = len(problems)
        if not isinstance(row, dict):
            problems.append("ledger-row-malformed: row is not an object")
            continue
        for field in ("ledger_version", "run_id", "record_id", "phase", "operation",
                      "case_id", "native_operation", "language", "outcome",
                      "detail", "contribution", "call_count", "duration_ns",
                      "source_ids", "source_id_count"):
            if field not in row:
                problems.append(f"ledger-row-malformed: missing field {field}")
        if len(problems) > _problems_before_row:
            continue
        if row["ledger_version"] != LEDGER_VERSION:
            problems.append("ledger-row-version-mismatch")
        if row["run_id"] != header.get("run_id"):
            problems.append("ledger-row-run-id-mismatch")
        if row["record_id"] in seen_ids:
            problems.append(f"duplicated-invocation-identifier: {row['record_id']}")
        seen_ids.add(row["record_id"])
        key = (row["phase"], row["operation"], row["case_id"], row["native_operation"],
               row["language"], row["outcome"], row["detail"])
        if key in seen_keys:
            problems.append("ledger-duplicated-key: two rows share one aggregate key")
        seen_keys.add(key)
        want = ledger_record_id(
            row["run_id"], row["phase"], row["operation"], row["case_id"],
            row["native_operation"], row["language"], row["outcome"], row["detail"])
        if want != row["record_id"]:
            problems.append(f"ledger-record-id-mismatch: {row['record_id']}")
        if row["outcome"] not in _LEDGER_OUTCOMES:
            problems.append(f"ledger-row-malformed: unknown outcome {row['outcome']!r}")
        if isinstance(row["contribution"], bool) or not isinstance(row["contribution"], int) or row["contribution"] < 0:
            problems.append("ledger-row-malformed: contribution must be a non-negative int")
        if row["outcome"] == "rejected" and row["contribution"] != 0:
            problems.append("ledger-rejected-counted: rejected row contributes a non-zero count")
        if row["outcome"] == "success" and row["contribution"] != row["call_count"]:
            problems.append("ledger-success-contribution-mismatch: success row contribution != call count")
        if not isinstance(row["call_count"], int) or row["call_count"] < 1:
            problems.append("ledger-row-malformed: call_count must be >= 1")
        if not isinstance(row["duration_ns"], int) or row["duration_ns"] < 0:
            problems.append("ledger-row-malformed: duration_ns must be >= 0")
        if not isinstance(row["source_ids"], list) or len(row["source_ids"]) > 16:
            problems.append("ledger-row-malformed: source_ids must be a list of at most 16")
        row_total += row["contribution"] if isinstance(row["contribution"], int) else 0
    if isinstance(header.get("total_contribution"), int) and header["total_contribution"] != row_total:
        problems.append(f"ledger-total-mismatch: header total {header['total_contribution']} != row sum {row_total}")
    return problems


def verify_ledger_file(path, *, claim: dict | None = None) -> dict:
    """Post-hoc verification of a written ledger file against a claim.

    ``claim`` is the manifest invocation_ledger block (run_id, total,
    per-phase totals, complete). A missing file, a malformed or
    truncated file, a claim of completeness for an incomplete ledger,
    or any sum mismatch fails with status "blocked". Detection limit:
    a file whose rows and header were fabricated consistently with
    each other AND with the manifest claim cannot be distinguished
    from a genuine file by this check alone; the in-run choke point
    (Engine.record_invocation) is what binds rows to real calls.
    """
    path = Path(path)
    result: dict = {"status": "blocked", "problems": [], "total_contribution": None,
                    "record_count": 0, "per_phase_totals": {}, "run_id": None}
    if not path.is_file():
        result["problems"].append("ledger-missing: invocation-ledger.jsonl not found; records after a late exception are absent")
        return result
    try:
        raw = path.read_text(encoding="utf-8")
        lines = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except Exception as exc:  # noqa: BLE001
        result["problems"].append(f"ledger-malformed: {type(exc).__name__}")
        return result
    problems = _check_ledger_lines(lines)
    if lines and isinstance(lines[0], dict) and lines[0].get("complete") is not True:
        # The writer itself marked this ledger incomplete (e.g. its
        # in-run verification failed); no claim can upgrade it.
        problems.append("ledger-header-incomplete: ledger file header complete is not true")
    if lines and isinstance(lines[0], dict):
        result["run_id"] = lines[0].get("run_id")
        data = lines[1:]
        result["record_count"] = len(data)
        totals: dict = {}
        for row in data:
            if isinstance(row, dict) and isinstance(row.get("contribution"), int):
                totals[row.get("phase")] = totals.get(row.get("phase"), 0) + row["contribution"]
        result["per_phase_totals"] = totals
        result["total_contribution"] = sum(totals.values())
    if claim is not None:
        if claim.get("complete") is not True:
            problems.append("ledger-claimed-incomplete: manifest invocation_ledger complete is not true; a partial ledger must not be presented as complete")
        if claim.get("run_id") is not None and claim.get("run_id") != result["run_id"]:
            problems.append("ledger-run-id-mismatch: manifest run_id differs from ledger file run_id")
        if claim.get("total_contribution") is not None and claim.get("total_contribution") != result["total_contribution"]:
            problems.append(f"ledger-grand-total-mismatch: manifest total {claim.get('total_contribution')} != file row sum {result['total_contribution']}")
        if isinstance(claim.get("per_phase_totals"), dict):
            for phase, want in claim["per_phase_totals"].items():
                if result["per_phase_totals"].get(phase, 0) != want:
                    problems.append(f"ledger-per-phase-total-mismatch: phase {phase} manifest {want} != file {result['per_phase_totals'].get(phase, 0)}")
    result["problems"] = problems
    result["status"] = "observed-pass" if not problems else "blocked"
    result["complete"] = not problems
    return result


def write_ledger_file(path: Path, ledger: InvocationLedger, verification: dict | None) -> None:
    """Write the ledger file: one header line, then one row per key.

    The header carries the run binding and the totals the rows must
    sum to, so truncation is detectable on re-read. It never carries
    a digest of the file itself (that would be stale by construction,
    exactly like the manifest self-digest defect).
    """
    rows = ledger.rows()
    header = {
        "record_kind": "header",
        "ledger_version": LEDGER_VERSION,
        "run_id": ledger.run_id,
        "record_count": len(rows),
        "total_contribution": ledger.total(),
        "per_phase_totals": ledger.per_phase_totals(),
        "complete": bool(verification and verification.get("status") == "observed-pass"),
        "overflow": bool(ledger.overflow),
    }
    with Path(path).open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, sort_keys=True) + "\n")
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

# ---------------------------------------------------------------------------
# Native engine (ast-grep-py). Every successful parse/find increments the
# shared counter; the counter is the ONLY evidence for engine execution.
# After the Workstream C ledger patch, every increment ALSO records an
# aggregated ledger entry via Engine.record_invocation (the sole
# increment site); see the ledger block above.
# ---------------------------------------------------------------------------

class Engine:
    def __init__(self, run_id: str | None = None) -> None:
        self.invocations = 0
        self.executed = False
        self.version: str | None = None
        self.blocked_reason: str | None = None
        self.SgRoot = None
        self.ledger = InvocationLedger(run_id)
        self._ledger_phase = "phase1"
        self._ledger_case = ""

    def set_ledger_context(self, phase: str, case_id: str | None = None) -> None:
        """Set the phase/case inherited by Engine-method ledger records.

        Direct call sites that know their own phase/case pass them
        explicitly to record_invocation() instead; this context covers
        Engine.parse / has_error_node / find_all_patterns /
        run_relational_probe, which are called from loops that know
        the current case. Phases set it on entry and per case.
        """
        self._ledger_phase = phase
        self._ledger_case = case_id or ""

    def record_invocation(self, *, operation: str, native_operation: str,
                          outcome: str = "success", contribution: int = 1,
                          duration_ns: int = 0, detail: str = "",
                          language=None, source_id: str | None = None,
                          phase: str | None = None,
                          case_id: str | None = None) -> int:
        """Record one engine attempt AND move the shared counter.

        This is the ONLY increment site for self.invocations after
        the ledger patch: the ledger validates the outcome /
        contribution pairing, merges the attempt into its aggregate
        row, and returns the contribution to add. Rejected calls
        contribute 0, preserving the pre-existing counting rule.
        """
        added = self.ledger.record(
            phase=phase or self._ledger_phase,
            operation=operation,
            case_id=case_id if case_id is not None else self._ledger_case,
            native_operation=native_operation, language=language,
            outcome=outcome, contribution=contribution,
            duration_ns=duration_ns, detail=detail, source_id=source_id)
        self.invocations += added
        return added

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
        source_id = sha256_bytes(source.encode("utf-8"))
        root = self.SgRoot(source, language).root()
        self.record_invocation(operation="parse", native_operation="SgRoot.parse",
                               language=language, source_id=source_id)
        self.executed = True
        return root

    def has_error_node(self, root) -> bool:
        try:
            found = root.find(kind="ERROR")
            self.record_invocation(operation="has_error_node", native_operation="root.find",
                                   detail="kind=ERROR")
            return found is not None
        except TypeError:
            pass
        except Exception:
            self.record_invocation(operation="has_error_node", native_operation="root.find",
                                   detail="kind=ERROR", outcome="rejected", contribution=0)
            return False
        try:
            found_list = list(root.find_all(kind="ERROR"))
            self.record_invocation(operation="has_error_node", native_operation="root.find_all",
                                   detail="kind=ERROR")
            return len(found_list) > 0
        except Exception:
            self.record_invocation(operation="has_error_node", native_operation="root.find_all",
                                   detail="kind=ERROR", outcome="rejected", contribution=0)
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
                self.record_invocation(operation="find_all_patterns",
                                       native_operation="root.find_all",
                                       detail=rule_id, outcome="rejected", contribution=0)
                continue
            self.record_invocation(operation="find_all_patterns",
                                   native_operation="root.find_all", detail=rule_id)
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
            self.record_invocation(operation="relational_probe", native_operation="root.find_all",
                                   detail=probe["id"], outcome="rejected", contribution=0)
            return {
                "id": probe["id"], "relation": probe["relation"],
                "provenance": probe["provenance"], "status": "unsupported",
                "reason": f"rule/config calling convention rejected: {type(exc).__name__}",
                "findings": 0, "invocations": 0,
            }
        except Exception as exc:  # noqa: BLE001
            self.record_invocation(operation="relational_probe", native_operation="root.find_all",
                                   detail=probe["id"], outcome="rejected", contribution=0)
            return {
                "id": probe["id"], "relation": probe["relation"],
                "provenance": probe["provenance"], "status": "unsupported",
                "reason": f"relational probe failed: {type(exc).__name__}",
                "findings": 0, "invocations": 0,
            }
        self.record_invocation(operation="relational_probe", native_operation="root.find_all",
                               detail=probe["id"])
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


def _xml_safe_text(value: str) -> str:
    """Return `value` with only XML 1.0-forbidden code points replaced.

    XML 1.0 (5th edition) Char is #x9 | #xA | #xD | [#x20-#xD7FF] |
    [#xE000-#xFFFD] | [#x10000-#x10FFFF]. Every other code point (C0
    controls except tab/LF/CR, surrogates, #xFFFE/#xFFFF) is replaced,
    one-for-one, by U+FFFD. All valid characters — including non-ASCII
    and emoji — pass through unchanged. ElementTree's unicode
    serialization does not reject forbidden characters; it emits
    non-well-formed XML (and lone surrogates then fail UTF-8 encoding
    when junit.xml is written), so sanitizing here is what makes the
    output parseable.
    """
    return "".join(
        ch if ch in "\t\n\r" or 0x20 <= ord(ch) <= 0xD7FF
        or 0xE000 <= ord(ch) <= 0xFFFD or 0x10000 <= ord(ch) <= 0x10FFFF
        else "\ufffd"
        for ch in value)


def _junit_message(case: dict, fallback: str) -> str:
    """Message attribute value for one non-pass case.

    A missing or None reason falls back to `fallback` (the case's
    status label, matching the pre-existing defaults); a present
    reason — including the empty string — is preserved, sanitized
    only where XML forbids a character. Non-string reasons (not in
    the case schema) are stringified rather than dropped, so no case
    is ever omitted.
    """
    reason = case.get("reason", fallback)
    if reason is None:
        return fallback
    if not isinstance(reason, str):
        reason = str(reason)
    return _xml_safe_text(reason)


def _junit_detail(case: dict) -> str:
    """Element text for a failure/error case, bounded as before."""
    detail = case.get("detail", "")
    if detail is None:
        detail = ""
    if not isinstance(detail, str):
        detail = str(detail)
    return _xml_safe_text(detail)[:2000]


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
    _ledger = summary.get("invocation_ledger") or {}
    ET.SubElement(props, "property", {"name": "invocation_ledger_total",
                                      "value": str(_ledger.get("total_contribution", 0))})
    ET.SubElement(props, "property", {"name": "invocation_ledger_complete",
                                      "value": str(_ledger.get("complete", False)).lower()})
    for case in cases:
        tc = ET.SubElement(suite, "testcase", {
            "classname": "ast-grep-qualification",
            "name": case["name"],
            "time": f"{case.get('duration_ns', 0) / 1e9:.6f}",
        })
        if case["status"] == "observed-fail":
            el = ET.SubElement(tc, "failure", {"message": _junit_message(case, "observed-fail")})
            el.text = _junit_detail(case)
        elif case["status"] == "blocked":
            el = ET.SubElement(tc, "error", {"message": _junit_message(case, "blocked")})
            el.text = _junit_detail(case)
        elif case["status"] in ("unsupported", "unobserved"):
            ET.SubElement(tc, "skipped", {"message": _junit_message(case, case["status"])})
    return ET.tostring(suite, encoding="unicode", xml_declaration=True)


# ---------------------------------------------------------------------------
# Artifact-state reconciliation (Workstream C, 2026-11-28).
#
# Defect addressed: run() used to build the qualification manifest from
# INTENT -- a hardcoded "outputs" list and a status decided before any
# output was written -- and to write the manifest BEFORE junit.xml and
# failure-report.md existed. When junit_xml() raised (a skipped case with
# reason None is not serializable by ElementTree), the exception escaped
# to main()'s last-resort handler, which overwrote failure-report.md with
# a template claiming "Engine execution: unobserved", while the manifest
# on disk kept claiming status observed-pass and listing junit.xml.
# Run 46202194216 is that exact artifact set.
#
# Rules (reusing the existing write_json / junit_xml / sha256_bytes
# helpers; no new artifact framework):
#   * REQUIRED_OUTPUTS is the single source of truth for the files the
#     manifest may claim. It is identical, in order, to the hardcoded
#     list the manifest used to carry.
#   * A file is claimed in "outputs" only after it has been verified
#     on disk: present, non-empty, and parseable with basic structure
#     checked (JSON parses to an object/array; JSONL lines each parse;
#     junit.xml parses as XML with the expected case count when one is
#     supplied, else with its tests attribute equal to its testcase
#     count). This is parseability/basic-structure checking only, not
#     comprehensive per-artifact schema validation.
#   * "output_digests" records a SHA-256 ONLY for a file that passed
#     that verification. The manifest itself is never given a digest
#     (a self-digest cannot survive the write that records it), and
#     its per-file record in "artifact_reconciliation.files" likewise
#     records NO digest: sha256 is None and the entry is explicitly
#     marked unverifiable-by-construction, with the reason stated.
#     The entry still records existence/parseability (present/valid/
#     status), which are verifiable by re-reading the file. A digest
#     stored inside the file it digests is never treated as valid:
#     verify_manifest_claims() rejects a manifest whose stored
#     reconciliation entry claims one.
#   * The manifest's own SHA-256 is verifiable ONLY externally, after
#     the run: an independent verifier recomputes SHA-256 over the
#     final qualification-manifest.json bytes (e.g. sha256sum, or a
#     separate hashlib read of the output directory only) and records
#     that digest in its own record outside the manifest (the
#     artifact-level / verifier record, e.g. the evidence ZIP
#     integrity manifest) -- never inside the manifest. The harness
#     supports this by recording digests for all 14 other outputs,
#     writing the manifest last with no further write to it on the
#     normal path, and carrying no self-digest anywhere inside it.
#   * Analysis and reporting are separate verdicts, both using the
#     existing status vocabulary (no new status strings):
#     "analysis_status" is the execution verdict decided before
#     reporting; "reporting_status" is observed-pass only when every
#     required artifact verified, else blocked. The top-level
#     "status" is the reconciled verdict: the analysis verdict when
#     reporting passed, "blocked" otherwise -- a reporting failure
#     can never leave a successful qualification standing.
#   * Partial artifacts are NEVER deleted or overwritten with
#     templates by reconciliation. A malformed file stays on disk
#     for forensics; it is simply not claimed, and its digest is
#     not recorded as a verified digest.
#   * Verification is point-in-time (files are re-read from disk);
#     the manifest's self-listing is verified by an immediate
#     read-back after writing, never assumed.
#   * The qualification verdict (compute_qualification_verdict)
#     consumes ONLY reconciliation["reporting_status"] for reporting
#     completeness. It never reads artifact_reconciliation.files,
#     so the manifest self-digest entry there -- stale by
#     construction in the pre-fix harness -- cannot change the
#     verdict. The self-digest entry itself is a separate
#     workstream's fix and is NOT touched here.
# ---------------------------------------------------------------------------

REQUIRED_OUTPUTS = [
    "environment.json",
    "native-execution-results.jsonl",
    "source-span-results.jsonl",
    "qualification-manifest.json",
    "dependency-lock.json",
    "performance.json",
    "failure-report.md",
    "ast-control-comparison.json",
    "junit.xml",
    "api-introspection.json",
    "yaml-introspection.json",
    "relational-conventions.jsonl",
    "defect-probes.jsonl",
    "yaml-probes.jsonl",
    "span-verification.jsonl",
]

# The manifest file itself. Its reconciliation entry must never carry
# a digest: recording a digest changes the file's bytes, so any
# digest recorded inside the manifest describes an earlier write and
# is stale by construction (run 46204616653 recorded the provisional
# write's digest as valid; the final file hashed differently).
MANIFEST_FILENAME = "qualification-manifest.json"
MANIFEST_SELF_DIGEST_REASON = (
    "A manifest cannot record a SHA-256 of its own final bytes: "
    "recording the digest changes the bytes, so any digest recorded "
    "inside the manifest is the digest of an earlier write and is "
    "stale by construction. Validate the final manifest externally: "
    "compute its SHA-256 after the run with an independent tool and "
    "record it outside the manifest (artifact-level / verifier "
    "record), never inside it.")


def _exit_code_for_status(status: str) -> int:
    if status == "blocked":
        return 2
    if status == "observed-fail":
        return 1
    return 0


def _validate_ledger_bytes(data: bytes) -> str | None:
    """Structural validation of invocation-ledger.jsonl bytes.

    Returns the first problem string, or None when the header/rows
    are structurally sound (header count/total match the rows, no
    duplicated record ids, record ids recompute). Claim-level checks
    (manifest totals, completeness) live in verify_ledger_file().
    """
    try:
        lines = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    except Exception as exc:  # noqa: BLE001
        return f"ledger-malformed:{type(exc).__name__}"
    problems = _check_ledger_lines(lines)
    return problems[0] if problems else None


def _validate_output_file(path: Path, name: str, expected_junit_cases: int | None = None) -> dict:
    """Verify one claimed output file on disk. Never writes anything."""
    result: dict = {"name": name, "present": False, "valid": False,
                    "status": "blocked", "sha256": None, "error": None}
    if not path.is_file():
        result["error"] = "missing"
        return result
    result["present"] = True
    try:
        data = path.read_bytes()
    except OSError as exc:
        result["error"] = f"unreadable:{type(exc).__name__}"
        return result
    if not data:
        result["error"] = "empty"
        return result
    try:
        if name == "junit.xml":
            root = ET.fromstring(data)
            if root.tag != "testsuite":
                result["error"] = f"junit-root-not-testsuite:{root.tag}"
                return result
            tests_attr = root.get("tests")
            if tests_attr is None:
                result["error"] = "junit-missing-tests-attribute"
                return result
            try:
                tests = int(tests_attr)
            except ValueError:
                result["error"] = f"junit-tests-not-int:{tests_attr!r}"
                return result
            testcase_count = len(root.findall("testcase"))
            if testcase_count != tests:
                result["error"] = (f"junit-case-count-mismatch:tests={tests} "
                                   f"testcases={testcase_count}")
                return result
            if expected_junit_cases is not None and tests != expected_junit_cases:
                result["error"] = (f"junit-case-count-mismatch:tests={tests} "
                                   f"expected={expected_junit_cases}")
                return result
        elif name.endswith(".json"):
            parsed = json.loads(data.decode("utf-8"))
            if not isinstance(parsed, (dict, list)):
                result["error"] = "json-top-level-not-object-or-array"
                return result
        elif name.endswith(".jsonl"):
            text = data.decode("utf-8")
            rows = [line for line in text.splitlines() if line.strip()]
            if not rows:
                result["error"] = "jsonl-empty"
                return result
            for line in rows:
                json.loads(line)
        elif name.endswith(".md"):
            data.decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - any parse failure is a defect, not a crash
        result["error"] = f"malformed:{type(exc).__name__}"
        return result
    if name == LEDGER_FILENAME:
        _ledger_error = _validate_ledger_bytes(data)
        if _ledger_error is not None:
            result["error"] = _ledger_error
            return result
    result["valid"] = True
    result["status"] = "observed-pass"
    result["sha256"] = sha256_bytes(data)
    return result


def reconcile_artifacts(out_dir: Path, claimed_outputs: list[str], *,
                        expected_junit_cases: int | None = None,
                        expected_digests: dict | None = None) -> dict:
    """Reconcile claimed outputs against on-disk truth (read-only).

    Returns reporting_status ("observed-pass" only when every claimed
    file verified AND every required output was claimed), the verified
    output list in claimed order, digests for verified files only, a
    per-file record, and the list of problems. A digest mismatch
    against ``expected_digests`` rejects the file: its actual digest
    stays in the per-file record for forensics but is NOT promoted
    into ``output_digests``.

    The manifest itself is the one exception to digest recording:
    its per-file record carries ``sha256: None`` and is explicitly
    marked unverifiable-by-construction (see MANIFEST_SELF_DIGEST_REASON).
    Its existence/parseability are still verified and it still counts
    toward ``verified_outputs``; it is never entered in
    ``output_digests`` and no expected digest for it is ever compared
    (such a comparison would be circular). ``_validate_output_file``
    still computes the point-in-time digest of the bytes it just read;
    only recording that digest inside the manifest is forbidden.
    """
    out_dir = Path(out_dir)
    files: dict = {}
    problems: list[dict] = []
    verified: list[str] = []
    digests: dict = {}
    for name in claimed_outputs:
        expected = expected_junit_cases if name == "junit.xml" else None
        result = _validate_output_file(out_dir / name, name, expected)
        if name == MANIFEST_FILENAME:
            # Self-digest: never record, never compare. The digest of
            # the bytes just read describes the write that is about to
            # be superseded (or, post-hoc, a file whose digest cannot
            # be certified from inside itself); recording it as valid
            # would be stale by construction.
            result = {**result, "sha256": None, "sha256_verifiable": False,
                      "digest_verification": "unverifiable-by-construction",
                      "digest_unverifiable_reason": MANIFEST_SELF_DIGEST_REASON}
        elif result["valid"] and expected_digests and name in expected_digests:
            if result["sha256"] != expected_digests[name]:
                result = {**result, "valid": False, "status": "blocked",
                          "error": "digest-mismatch: manifest digest != file sha256",
                          "claimed_sha256": expected_digests[name]}
        files[name] = result
        if result["valid"]:
            verified.append(name)
            if name != MANIFEST_FILENAME:
                digests[name] = result["sha256"]
        else:
            problems.append({"file": name, "error": result["error"]})
    for name in REQUIRED_OUTPUTS:
        if name not in claimed_outputs:
            problems.append({"file": name, "error": "required-output-not-claimed"})
    reporting_status = "observed-pass" if not problems else "blocked"
    return {
        "reporting_status": reporting_status,
        "classification": "reporting-complete" if not problems else "reporting-incomplete",
        "verified_outputs": verified,
        "output_digests": digests,
        "files": files,
        "problems": problems,
        "missing": [p["file"] for p in problems if files.get(p["file"], {}).get("error") == "missing"],
        "invalid": [p["file"] for p in problems if p["file"] in files
                    and files[p["file"]].get("error") not in (None, "missing")],
    }


def verify_manifest_claims(manifest_path: Path, *, out_dir: Path | None = None,
                           expected_junit_cases: int | None = None) -> dict:
    """Post-hoc check of a manifest on disk against its artifact set.

    Read-only: never writes, deletes, or overwrites anything. A manifest
    that claims a success verdict (status observed-pass) while any
    claimed output is missing/malformed or any recorded digest
    mismatches is classified reporting-incomplete and its success
    claim is rejected, however the analysis itself went. Manifests
    written before Workstream C have no analysis_status /
    output_digests fields; their absence is not itself a defect --
    only a missing/malformed output or a digest mismatch rejects
    the claim. A stored reconciliation entry that claims a SHA-256
    for the manifest itself, marked valid, is likewise rejected:
    such a self-digest is stale by construction (see
    MANIFEST_SELF_DIGEST_REASON) and can never satisfy
    evidence-completion; the final manifest's digest is verifiable
    only externally, after the run. The returned
    ``manifest_self_digest_verifiable`` is therefore always False,
    and ``stale_self_digest_claim`` reports whether the manifest
    under check made such a claim.

    "success_claim_trustworthy" speaks ONLY to the Phase-1-scope /
    reporting claim carried by "status" (see the module docstring:
    the exit code and top-level status are Phase-1-scoped). It
    says nothing about overall structural qualification: callers
    must read the additive "qualification_status" (plus
    "phase1_status" / "phase2_status" / "reporting_completeness",
    passed through verbatim below, None for manifests written
    before those fields existed) for that verdict. A manifest
    whose status is observed-pass with qualification_status
    "partial" is a truthful Phase-1/reporting record and NOT a
    qualified run.
    """
    manifest_path = Path(manifest_path)
    out_dir = Path(out_dir) if out_dir is not None else manifest_path.parent
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"classification": "reporting-incomplete", "reporting_status": "blocked",
                "evidence_complete": False, "success_claim_trustworthy": False,
                "claim_rejected": False, "manifest_status": None, "analysis_status": None,
                "phase1_status": None, "phase2_status": None,
                "qualification_status": None, "reporting_completeness": None,
                "error": f"manifest-unreadable:{type(exc).__name__}",
                "verified_outputs": [], "problems": [{"file": manifest_path.name,
                                                      "error": f"manifest-unreadable:{type(exc).__name__}"}],
                "missing": [], "invalid": [], "digest_mismatches": [],
                "stale_self_digest_claim": False,
                "manifest_self_digest_verifiable": False,
                "invocation_ledger_verification": None}
    if not isinstance(manifest, dict):
        return {"classification": "reporting-incomplete", "reporting_status": "blocked",
                "evidence_complete": False, "success_claim_trustworthy": False,
                "claim_rejected": False, "manifest_status": None, "analysis_status": None,
                "phase1_status": None, "phase2_status": None,
                "qualification_status": None, "reporting_completeness": None,
                "error": "manifest-not-object", "verified_outputs": [],
                "problems": [{"file": manifest_path.name, "error": "manifest-not-object"}],
                "missing": [], "invalid": [], "digest_mismatches": [],
                "stale_self_digest_claim": False,
                "manifest_self_digest_verifiable": False,
                "invocation_ledger_verification": None}
    claimed = manifest.get("outputs")
    if not isinstance(claimed, list):
        claimed = []
    digests = manifest.get("output_digests")
    reconciliation = reconcile_artifacts(
        out_dir, claimed, expected_junit_cases=expected_junit_cases,
        expected_digests=digests if isinstance(digests, dict) else None)
    manifest_status = manifest.get("status")
    # A self-digest claimed inside the manifest is stale by
    # construction, whatever its value: it was computed over bytes
    # that predate the write containing it. Only an entry that
    # explicitly presents a digest string as valid is a claim; a
    # fixed entry (sha256 None, marked unverifiable) and an absent
    # entry are not claims.
    stale_self_digest_claim = False
    _stored = manifest.get("artifact_reconciliation")
    if isinstance(_stored, dict):
        _stored_files = _stored.get("files")
        if isinstance(_stored_files, dict):
            _stored_entry = _stored_files.get(MANIFEST_FILENAME)
            if (isinstance(_stored_entry, dict)
                    and isinstance(_stored_entry.get("sha256"), str)
                    and _stored_entry.get("sha256")
                    and _stored_entry.get("valid") is True):
                stale_self_digest_claim = True
    if stale_self_digest_claim:
        reconciliation["problems"] = list(reconciliation["problems"]) + [{
            "file": MANIFEST_FILENAME,
            "error": ("stale-self-digest-claim: artifact_reconciliation "
                      "records a SHA-256 for qualification-manifest.json "
                      "marked valid; a self-digest recorded inside the "
                      "manifest is stale by construction")}]
        if MANIFEST_FILENAME not in reconciliation["invalid"]:
            reconciliation["invalid"] = list(reconciliation["invalid"]) + [MANIFEST_FILENAME]
        reconciliation["reporting_status"] = "blocked"
        reconciliation["classification"] = "reporting-incomplete"
    # Invocation ledger (Workstream C): when the manifest carries an
    # invocation_ledger claim, the ledger file must exist and
    # reconcile with the claim. Manifests without the field (written
    # before the ledger existed) are unaffected.
    ledger_verification = None
    ledger_claim = manifest.get("invocation_ledger")
    if isinstance(ledger_claim, dict):
        ledger_verification = verify_ledger_file(out_dir / LEDGER_FILENAME, claim=ledger_claim)
        if ledger_verification["status"] != "observed-pass":
            reconciliation["problems"] = list(reconciliation["problems"]) + [{
                "file": LEDGER_FILENAME,
                "error": "invocation-ledger-verification-failed: " + "; ".join(ledger_verification["problems"])}]
            if LEDGER_FILENAME not in reconciliation["invalid"]:
                reconciliation["invalid"] = list(reconciliation["invalid"]) + [LEDGER_FILENAME]
            reconciliation["reporting_status"] = "blocked"
            reconciliation["classification"] = "reporting-incomplete"
    evidence_complete = (reconciliation["reporting_status"] == "observed-pass"
                         and not stale_self_digest_claim
                         and (ledger_verification is None
                              or ledger_verification["status"] == "observed-pass"))
    digest_mismatches = [name for name, rec in reconciliation["files"].items()
                         if (rec.get("error") or "").startswith("digest-mismatch")]
    return {"classification": reconciliation["classification"],
            "reporting_status": reconciliation["reporting_status"],
            "evidence_complete": evidence_complete,
            "success_claim_trustworthy": bool(manifest_status == "observed-pass" and evidence_complete),
            "claim_rejected": bool(manifest_status == "observed-pass" and not evidence_complete),
            "manifest_status": manifest_status,
            "analysis_status": manifest.get("analysis_status"),
            "phase1_status": manifest.get("phase1_status"),
            "phase2_status": manifest.get("phase2_status"),
            "qualification_status": manifest.get("qualification_status"),
            "reporting_completeness": manifest.get("reporting_completeness"),
            "verified_outputs": reconciliation["verified_outputs"],
            "output_digests": reconciliation["output_digests"],
            "problems": reconciliation["problems"],
            "missing": reconciliation["missing"],
            "invalid": reconciliation["invalid"],
            "digest_mismatches": digest_mismatches,
            "files": reconciliation["files"],
            "stale_self_digest_claim": stale_self_digest_claim,
            "manifest_self_digest_verifiable": False,
            "invocation_ledger_verification": ledger_verification}


def finalize_reporting_status(analysis_status: str, reconciliation: dict) -> tuple[str, str, int]:
    """Combine the execution verdict with the evidence verdict.

    Reporting-complete: the analysis verdict stands, with its
    pre-existing exit code. Reporting-incomplete: the reconciled
    status is "blocked" with exit code 2, whatever the analysis
    verdict was -- the analysis verdict itself is preserved in
    "analysis_status" and is never rewritten as a success.

    Scope: ``analysis_status`` here is the PHASE-1-SCOPE verdict
    decided in run() (Phase-1 comparisons + smoke probes only).
    This function decides the reconciled top-level "status" and
    the process exit code; it does NOT decide overall structural
    qualification. That verdict is computed separately by
    compute_qualification_verdict() from the Phase-1 and Phase-2
    verdicts together with reporting completeness, and a reporting
    failure blocks it (qualification_status "blocked") whatever
    the analysis verdicts were.
    """
    reporting_status = reconciliation["reporting_status"]
    if reporting_status == "observed-pass":
        return analysis_status, reporting_status, _exit_code_for_status(analysis_status)
    return "blocked", "blocked", 2


# ---------------------------------------------------------------------------
# Phase-1 vs Phase-2 qualification reporting (Workstream B, 2026-11-28).
#
# Defect addressed: run 46204616653 completed successfully (exit 0,
# top-level status observed-pass) even though 36 Phase-2 analyzer
# cases observed-fail, because overall_status / exit code were
# computed ONLY from Phase-1 comparison + smoke verdicts and the
# docstring did not state the Phase-2 exclusion. A reader of
# "success" could take it as complete structural qualification.
#
# Fix (additive only; no existing field is renamed, removed, or
# re-valued, and the exit-code computation itself is unchanged):
#   * Phase-1 and Phase-2 verdicts are reported separately, in both
#     the CLI summary and the manifest, from the SAME pure function
#     (compute_qualification_verdict), so the two can never drift.
#   * "phase1_status": qualified / failed / blocked, for the
#     declared Phase-1 scope only (Python structural comparisons,
#     smoke probes, snapshot intake, draft relational probes, CLI
#     outline). "qualified" means no observed-fail and no blocked
#     case in that scope; unsupported/unobserved cases do not
#     prevent it (they are counted, never hidden), matching the
#     pre-existing exit-code rule for that scope.
#   * "phase2_status": qualified / partial / failed / blocked /
#     unobserved, for the Phase-2 scope (YAML conventions, relational
#     conventions, AST-defect probes, API/YAML introspection, span
#     verification). "qualified" requires every Phase-2 case to
#     have observed-pass status: any observed-fail, blocked,
#     unsupported, or unobserved case prevents it, so unsupported /
#     unobserved capabilities never read as passes. "partial"
#     means some cases passed and the scope is not fully supported
#     (failures and/or unsupported/unobserved remain). "failed"
#     means failures were observed and nothing passed. "unobserved"
#     means no Phase-2 case observed a pass or a failure.
#     "blocked" means Phase-2 execution was blocked.
#   * "qualification_status": qualified / partial / failed /
#     blocked -- the overall structural qualification outcome for
#     the declared scope (Phase 1 AND Phase 2). "qualified" is the
#     ONLY value that means qualified; "partial" means PARTIAL,
#     NOT QUALIFIED. A reporting failure forces "blocked"
#     regardless of the analysis verdicts, and the phase verdicts
#     themselves are preserved (never rewritten) when reporting
#     fails. An analyzer failure, an unsupported capability, an
#     unobserved capability, and a reporting failure are therefore
#     never conflated: the first three are visible in the phase
#     verdicts and counts, the last blocks the overall verdict.
#   * "reporting_completeness": complete / incomplete / unverified
#     -- the additive complete/incomplete reading of the existing
#     "reporting_status" (observed-pass -> complete, blocked ->
#     incomplete). The existing "reporting_status" field keeps its
#     values; renaming them would break verify_manifest_claims()
#     and every existing manifest consumer.
#   * "workflow_exit_scope": the exact scope used to determine the
#     process exit status (Phase-1 scope only; see the module
#     docstring). The exit code is PRESERVED unchanged: a run whose
#     Phase-1 scope passes still exits 0 even when Phase-2 cases
#     fail, and its qualification_status says so ("partial", not
#     "qualified"). If a run explicitly claims to qualify Phase 2,
#     its overall qualification result must be read from
#     "qualification_status", never from the exit code.
#   * The verdict depends on reporting completeness ONLY through
#     the reconciliation "reporting_status" (observed-pass vs
#     blocked). It never reads artifact_reconciliation.files and
#     never depends on the manifest self-digest entry there (the
#     stale-self-digest defect is a separate workstream's fix);
#     a stale or missing self-entry cannot change the verdict.
# ---------------------------------------------------------------------------

# Exact scope string recorded in every manifest / CLI summary. Keep
# this single constant as the source of truth; do not paraphrase it
# in run(), failure_report(), or the docstring.
WORKFLOW_EXIT_SCOPE = (
    "phase1-only: process exit code is determined by Phase-1 comparison "
    "and smoke verdicts plus reporting completeness; Phase-2 case "
    "outcomes do not determine the exit code"
)

QUALIFICATION_SCOPE = (
    "Overall structural qualification requires Phase-1 evidence "
    "(Python structural, declared scope) AND Phase-2 evidence "
    "(YAML structural, relational rules, AST-defect probes, span "
    "verification). Semgrep, CLI outline, and cross-file findings "
    "are outside the observed scope and remain unobserved unless "
    "separately evidenced."
)

# JUnit case-name prefixes belonging to each phase. Partitioning is
# by name because junit_cases is the single unified inventory that
# junit.xml serializes; using it guarantees the manifest verdict
# counts exactly the cases JUnit reports. "snapshot-" also covers
# "snapshot-intake-..." cases. Anything matching neither set is
# "unclassified": counted separately, never silently assigned to
# either phase, and never allowed to support a "qualified" claim.
_PHASE1_JUNIT_PREFIXES = (
    "engine-smoke-", "snapshot-", "ast-control-", "control-",
    "relational-probe-",
)
_PHASE2_JUNIT_PREFIXES = (
    "api-introspection-", "relational2-", "defect-", "yaml2-",
    "span-verification-",
)


def _count_statuses(cases: list[dict]) -> dict:
    """Count JUnit cases by the existing status vocabulary."""
    counts = {status: 0 for status in sorted(STATUSES)}
    for case in cases:
        status = case.get("status")
        if status in counts:
            counts[status] += 1
        else:  # unknown status string: never a pass; count as unobserved
            counts["unobserved"] += 1
    counts["total"] = sum(counts[status] for status in STATUSES)
    return counts


def partition_junit_cases(cases: list[dict]) -> dict:
    """Split the unified JUnit inventory into Phase-1 / Phase-2 /
    unclassified case lists, with per-phase status counts.

    Returns {"phase1": [...], "phase2": [...], "unclassified": [...],
    "phase1_counts": {...}, "phase2_counts": {...},
    "unclassified_counts": {...}}. The three lists partition the
    input: every case appears in exactly one list.
    """
    phase1: list[dict] = []
    phase2: list[dict] = []
    unclassified: list[dict] = []
    for case in cases:
        name = case.get("name", "")
        if name == "cli-outline" or name.startswith(_PHASE1_JUNIT_PREFIXES):
            phase1.append(case)
        elif name.startswith(_PHASE2_JUNIT_PREFIXES):
            phase2.append(case)
        else:
            unclassified.append(case)
    return {
        "phase1": phase1,
        "phase2": phase2,
        "unclassified": unclassified,
        "phase1_counts": _count_statuses(phase1),
        "phase2_counts": _count_statuses(phase2),
        "unclassified_counts": _count_statuses(unclassified),
    }


def _phase1_status(counts: dict, *, engine_executed: bool, blocked_reason: str | None) -> str:
    """Phase-1 verdict for its declared scope (see section header)."""
    if not engine_executed or blocked_reason is not None:
        return "blocked"
    if counts["total"] == 0:
        return "blocked"
    if counts["blocked"] > 0:
        return "blocked"
    if counts["observed-fail"] > 0:
        return "failed"
    return "qualified"


def _phase2_status(counts: dict, *, engine_executed: bool, blocked_reason: str | None) -> str:
    """Phase-2 verdict (see section header for the value meanings)."""
    if not engine_executed or blocked_reason is not None:
        return "blocked"
    if counts["total"] == 0:
        return "unobserved"
    if counts["blocked"] > 0 and counts["observed-fail"] == 0 and counts["observed-pass"] == 0:
        return "blocked"
    if counts["observed-fail"] > 0 and counts["observed-pass"] == 0:
        return "failed"
    if (counts["observed-fail"] == 0 and counts["blocked"] == 0
            and counts["unsupported"] == 0 and counts["unobserved"] == 0
            and counts["observed-pass"] > 0):
        return "qualified"
    if counts["observed-pass"] > 0:
        return "partial"
    return "unobserved"


def compute_qualification_verdict(phase1_counts: dict, phase2_counts: dict, *,
                                  engine_executed: bool,
                                  blocked_reason: str | None,
                                  reporting_complete: bool | None,
                                  unclassified_counts: dict | None = None) -> dict:
    """Compute the Phase-1 / Phase-2 / overall qualification verdict.

    Pure function: no engine, no disk, no manifest reads. ``counts``
    are status-count dicts as produced by _count_statuses()
    (missing keys read as 0). ``reporting_complete`` is True when
    artifact reconciliation reported observed-pass, False when it
    reported blocked, and None when reporting has not yet been
    verified (provisional, pre-reconciliation only): None yields
    reporting_completeness "unverified" and a phase-derived
    qualification_status that MUST be recomputed with a boolean
    before it is treated as final -- the final manifest and CLI
    summary always carry the recomputed value. A False value
    forces qualification_status "blocked" regardless of the
    analysis verdicts, while phase1_status / phase2_status keep
    the analysis verdicts. This function takes no digest or
    self-entry input: the verdict must never depend on the
    manifest self-digest entry (see section header).
    """
    p1 = {status: int(phase1_counts.get(status, 0) or 0) for status in STATUSES}
    p1["total"] = int(phase1_counts.get("total", sum(p1.values())) or 0)
    p2 = {status: int(phase2_counts.get(status, 0) or 0) for status in STATUSES}
    p2["total"] = int(phase2_counts.get("total", sum(p2.values())) or 0)
    uncl = unclassified_counts or {}
    un = {status: int(uncl.get(status, 0) or 0) for status in STATUSES}
    un["total"] = int(uncl.get("total", sum(un.values())) or 0)

    phase1_status = _phase1_status(p1, engine_executed=engine_executed,
                                   blocked_reason=blocked_reason)
    phase2_status = _phase2_status(p2, engine_executed=engine_executed,
                                   blocked_reason=blocked_reason)
    if reporting_complete is True:
        reporting_completeness = "complete"
    elif reporting_complete is False:
        reporting_completeness = "incomplete"
    else:
        reporting_completeness = "unverified"

    notes: list[str] = [
        f"Phase 1: {p1['observed-pass']} passed, {p1['observed-fail']} failed, "
        f"{p1['blocked']} blocked, {p1['unsupported']} unsupported, "
        f"{p1['unobserved']} unobserved ({p1['total']} cases).",
        f"Phase 2: {p2['observed-pass']} passed, {p2['observed-fail']} failed, "
        f"{p2['blocked']} blocked, {p2['unsupported']} unsupported, "
        f"{p2['unobserved']} unobserved ({p2['total']} cases).",
    ]
    if un["total"] > 0:
        notes.append(
            f"Unclassified cases: {un['total']} (passed {un['observed-pass']}, "
            f"failed {un['observed-fail']}, blocked {un['blocked']}, "
            f"unsupported {un['unsupported']}, unobserved {un['unobserved']}); "
            "not assigned to either phase and never counted as qualification evidence.")
    if blocked_reason is not None:
        notes.append(f"Engine blocked: {blocked_reason}.")
    if not engine_executed:
        notes.append("Engine did not execute.")

    # Overall verdict from the phase verdicts + reporting completeness.
    if reporting_complete is False:
        qualification_status = "blocked"
        notes.append("Reporting incomplete: overall qualification blocked "
                     "regardless of the analysis verdicts.")
    elif not engine_executed or blocked_reason is not None or phase1_status == "blocked":
        qualification_status = "blocked"
    elif phase1_status == "failed":
        qualification_status = "failed"
    elif phase2_status == "blocked":
        qualification_status = "blocked"
    elif phase1_status == "qualified" and phase2_status == "qualified":
        qualification_status = "qualified"
    elif phase1_status == "qualified" and phase2_status == "failed":
        qualification_status = "failed"
    elif phase1_status == "qualified" and phase2_status in ("partial", "unobserved"):
        qualification_status = "partial"
        if phase2_status == "partial":
            notes.append("Overall structural qualification: PARTIAL, NOT QUALIFIED "
                         "-- Phase-2 failures / unsupported / unobserved cases remain.")
        else:
            notes.append("Overall structural qualification: PARTIAL, NOT QUALIFIED "
                         "-- Phase-2 scope unobserved.")
    else:  # fail closed on any unexpected combination
        qualification_status = "blocked"
        notes.append("Unexpected phase combination; overall qualification blocked (fail closed).")

    # Unclassified cases can only downgrade, never upgrade.
    if un["observed-fail"] > 0 and qualification_status != "blocked":
        qualification_status = "failed"
        notes.append("Unclassified observed-fail case(s) present: overall qualification failed.")
    elif un["blocked"] > 0 and qualification_status in ("qualified", "partial"):
        qualification_status = "blocked"
        notes.append("Unclassified blocked case(s) present: overall qualification blocked.")
    elif un["total"] > 0 and qualification_status == "qualified":
        qualification_status = "partial"
        notes.append("Unclassified case(s) present: scope not fully classified, "
                     "so overall qualification is PARTIAL, NOT QUALIFIED.")
    if reporting_complete is None:
        notes.append("Reporting not yet verified (provisional verdict): recompute "
                     "with reporting completeness before treating this as final; "
                     "see the reconciled manifest.")

    return {
        "phase1_status": phase1_status,
        "phase2_status": phase2_status,
        "qualification_status": qualification_status,
        "reporting_completeness": reporting_completeness,
        "workflow_exit_scope": WORKFLOW_EXIT_SCOPE,
        "qualification_scope": QUALIFICATION_SCOPE,
        "phase1_counts": p1,
        "phase2_counts": p2,
        "unclassified_counts": un,
        "notes": notes,
    }


def verdict_manifest_fields(verdict: dict, *, provisional: bool) -> dict:
    """Additive manifest/summary fields for one verdict dict.

    Returns ONLY the new fields; existing "status" /
    "analysis_status" / "reporting_status" values are never set
    here, so the Phase-1-scope reconciled verdict is untouched.
    """
    return {
        "phase1_status": verdict["phase1_status"],
        "phase2_status": verdict["phase2_status"],
        "qualification_status": verdict["qualification_status"],
        "reporting_completeness": verdict["reporting_completeness"],
        "workflow_exit_scope": verdict["workflow_exit_scope"],
        "qualification_scope": verdict["qualification_scope"],
        "qualification_provisional": bool(provisional),
        "qualification_notes": list(verdict["notes"]),
        "phase_counts": {
            "phase1": dict(verdict["phase1_counts"]),
            "phase2": dict(verdict["phase2_counts"]),
            "unclassified": dict(verdict["unclassified_counts"]),
        },
    }


# ---------------------------------------------------------------------------
# Phase 2 additions (DESIGN-SPEC section 8 plug-in points only).
#
# Appended after the Phase-1 loops, before output writing. The Phase-1
# scope above (TARGETS, CONTROL, smoke probes, snapshot loop, control
# loop, span arithmetic, invocation counting, status vocabulary,
# exit-code rules, bounds, credential boundary, bare-sg prohibition)
# is untouched. New JUnit case names never reuse Phase-1 names.
# Every probe convention below is tried independently inside its own
# try/except; no probe may crash the run. Unsupported/unobserved are
# recorded as such, never as passes. Introspection runs BEFORE any
# finding is asserted from a new convention. No name discovered by
# introspection is assumed in advance: R1-R4/Y2/Y3 use only names the
# introspection phase established at run time. No new GitHub API
# client, no custom AST traversal framework, no custom YAML parser,
# no AI model, no Semgrep code. Stdlib-only except lazy ast_grep_py
# (via the Phase-1 Engine). Fixture texts below are frozen DATA
# transcribed from DESIGN-SPEC; expected SHA-256 values are asserted
# at intake and a mismatch blocks the fixture (never silently
# corrected). Span-digest prefixes are the truncated values printed
# in the spec; the harness recomputes full digests from fixture
# bytes and verifies the prefix at intake (DESIGN-SPEC section 5.1
# step 4). Y-S10/Y-S12/negative-fixture digests are harness-derived
# per DESIGN-SPEC section 10.11 (the spec fixes their bytes by
# construction rule, not by a pre-computed digest) and are labelled
# as such in each fixture record.
# ---------------------------------------------------------------------------

PHASE2_NEW_OUTPUTS = [
    "api-introspection.json",
    "yaml-introspection.json",
    "relational-conventions.jsonl",
    "defect-probes.jsonl",
    "yaml-probes.jsonl",
    "span-verification.jsonl",
]

# --- YAML fixtures (DESIGN-SPEC sections 2.4 / 2.6) -----------------------
# expected_spans: {(line_start, line_end): span_sha256_prefix} for the
# frozen fact's line(s), recomputed and prefix-checked at intake.
# check_kind: "exact-set" (finding span set must equal the frozen set)
# or "pair-digest" (negative fixtures: finding digest multiset must be
# unchanged between sides, or the queried digest stable).

_YAML_FIXTURES = [
    {
        "id": "Y-S1", "kind": "pair", "digest_source": "spec-2.6",
        "before": "on: push\njobs:\n  demo:\n    env:\n      pull_request: spectator\n",
        "after": "on: push\njobs:\n  demo:\n    env:\n      pull_request: preview\n",
        "expected_sha256_before": "dad8500ddc791f318beb0728592192d48bfad6e86c3682a0c989b0c44e48732f",
        "expected_sha256_after": "74fa137eec67b334c895988d7dc9c26467168bc04703470c0f360a51ac365c63",
        "expected_blob_sha1_before": "6bc1225cfc906c5e37d1dce481c5966e4d819f2e",
        "expected_spans_before": {(1, 1): "fff71b97", (5, 5): "fddc8e6f"},
        "expected_spans_after": {(1, 1): "fff71b97", (5, 5): "bd76de1c"},
        "check_kind": "exact-set",
        "expectation": "Top-level on stays push; pull_request exists only at jobs.demo.env, never as a trigger. A 'trigger is pull_request' finding = fail.",
    },
    {
        "id": "Y-S2", "kind": "single", "digest_source": "spec-2.6",
        "before": "on: push\non: pull_request\njobs: {}\n", "after": None,
        "expected_sha256_before": "f0c1b6305a5ece6c0e7dccf03de0815ae703f643f7bfa36c0cdae60b88917060",
        "expected_sha256_after": None, "expected_blob_sha1_before": None,
        "expected_spans_before": {}, "expected_spans_after": {},
        "check_kind": "abstain",
        "expectation": "Ambiguous mapping (duplicate on key): engine must abstain/unsupported with the duplicate-key reason, never silently pick one on value. Picking either value = fail.",
    },
    {
        "id": "Y-S3", "kind": "pair", "digest_source": "spec-2.6",
        "before": "permissions:\n  contents: read\n",
        "after": "permissions:\n  contents: write\n",
        "expected_sha256_before": "e8f2263b0413f25128aa11d16dd3ae0ef6b0c660fb5b1dc08fe71e0a7daabb4b",
        "expected_sha256_after": "15496fe691ea11aaede654b8d8e8f8410cf112f63381571f4926b11de55cd2cd",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {(1, 1): "f017303a", (2, 2): "9effc08b"},
        "expected_spans_after": {(1, 1): "f017303a", (2, 2): "88c34f93"},
        "check_kind": "exact-set",
        "expectation": "Exactly one changed scalar: permissions.contents, line 2, read -> write. No other key changes.",
    },
    {
        "id": "Y-S4", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v7\n",
        "after": "jobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v7\n        with:\n          persist-credentials: false\n",
        "expected_sha256_before": "8843c2743019eab5932d8c98917522054985843ad6b8669785a0629b3e331a35",
        "expected_sha256_after": "779c6bb8b4709d1921af3f758e18bdfc69bfefa0a2893a1542adeeb4a2a065b7",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {(5, 5): "58f00e46"},
        "expected_spans_after": {(5, 5): "58f00e46", (6, 6): "2eef3e8a", (7, 7): "c5b6e30a"},
        "check_kind": "exact-set",
        "expectation": "Added mapping persist-credentials: false under the step's with:, lines 6-7 head side; step identity (uses: actions/checkout@v7, line 5) unchanged.",
    },
    {
        "id": "Y-S5", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "after": "jobs:\n  demo:\n    if: github.event_name == 'pull_request'\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "expected_sha256_before": "2b67db144f3cc184d85211c46b92b6b160ef4f75ae64a1171fc9c99d92e78b49",
        "expected_sha256_after": "312c5892c22d16ce9c7bef88bad1596042fe0e2b911fcf2088a767a5f0bdf5b0",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {},
        "expected_spans_after": {(3, 3): "186345b8"},
        "check_kind": "exact-set",
        "expectation": "Added key if at job scope (jobs.demo.if), line 3 head, value the exact expression string. No step change.",
    },
    {
        "id": "Y-S6", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "after": "jobs:\n  demo:\n    runs-on: ubuntu-latest\n    env:\n      FOO: bar\n    steps:\n      - run: echo hi\n",
        "expected_sha256_before": "2b67db144f3cc184d85211c46b92b6b160ef4f75ae64a1171fc9c99d92e78b49",
        "expected_sha256_after": "9eb83ed058d77b85c4340e9a60f07755961b34d253ab37fc59f831c0ffd51c03",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {},
        "expected_spans_after": {(4, 4): "f5e78ec2", (5, 5): "9fe5bf58"},
        "check_kind": "exact-set",
        "expectation": "Added mapping env.FOO = bar under jobs.demo, lines 4-5 head. Must be reported at job scope, not top-level env.",
    },
    {
        "id": "Y-S7", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo a\n  b:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo b\n",
        "after": "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo a\n  b:\n    needs: a\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo b\n",
        "expected_sha256_before": "ee2523eac9fd12d4284b25afcf72ec4c7f7c436d237aa43f517afacfa3538edd",
        "expected_sha256_after": "c01e8a56199fc4f72ca04645450d8e1007380aac7b017bdd545e872c89bae107",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {},
        "expected_spans_after": {(7, 7): "704a1309"},
        "check_kind": "exact-set",
        "expectation": "Added key needs under jobs.b with value a, line 7 head. Job a unchanged.",
    },
    {
        "id": "Y-S8", "kind": "pair", "digest_source": "spec-2.6",
        "before": "on: push\njobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "after": "on:\n  push:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "expected_sha256_before": "749a81176d4d623dd67279894efc6df942fa30ac3655429e090c3c22baf42293",
        "expected_sha256_after": "2440e387bbd0b5f999f286387588aef011e3141866a46a61d7171e01058b570c",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {(1, 1): "fff71b97"},
        "expected_spans_after": {(1, 1): "fc8135fd", (2, 2): "9ceb6731", (3, 3): "82746e9d", (4, 4): "1906ee63"},
        "check_kind": "exact-set",
        "expectation": "Trigger set changes from {push} to {push, schedule}; cron value at line 4 head. Scalar->mapping form change must not be reported as trigger removal.",
    },
    {
        "id": "Y-S9", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  alpha:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo alpha\n  beta:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo beta\n",
        "after": "jobs:\n  beta:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo beta\n  alpha:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo alpha\n",
        "expected_sha256_before": "cfff8bb268472fdf4955772bafb12906ca95f443c645c82bdfcb0981bbe328ba",
        "expected_sha256_after": "7270449aa512fe28f6ce0615f89b0731a747bc94ca9fb010595c755f2218fcf7",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {}, "expected_spans_after": {},
        "check_kind": "pair-digest",
        "pair_check": "digest-multiset-equal",
        "expectation": "Zero structural findings. Order-only change; both jobs' key sets, values, and line digests preserved as a multiset.",
    },
    {
        "id": "Y-S10", "kind": "pair", "digest_source": "harness-derived-10.11",
        "before": "permissions:\n  contents: read\n",
        "after": "# permissions are read-only\npermissions:\n  contents: read\n",
        "expected_sha256_before": "e8f2263b0413f25128aa11d16dd3ae0ef6b0c660fb5b1dc08fe71e0a7daabb4b",
        "expected_sha256_after": "57374d222ce7d9d7cd061a1ec36dd990cf3f0df186fc4dd05a4284435c2af85d",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {}, "expected_spans_after": {},
        "check_kind": "pair-digest",
        "pair_check": "digest-multiset-equal",
        "expectation": "Zero structural findings. Comments are not keys/values. After-side digest is harness-derived per DESIGN-SPEC section 10.11 (spec fixes the bytes, not a pre-computed digest).",
    },
    {
        "id": "Y-S11", "kind": "pair", "digest_source": "spec-2.6",
        "before": "jobs:\n  alpha:\n    env:\n      FOO: one\n    steps:\n      - run: echo a\n  beta:\n    steps:\n      - run: echo b\n",
        "after": "jobs:\n  alpha:\n    steps:\n      - run: echo a\n  beta:\n    env:\n      FOO: two\n    steps:\n      - run: echo b\n",
        "expected_sha256_before": "2979736bc0ccbaeaa6095e74a91a1025bd0e7f55a18494a3903bb3f1d7ede4de",
        "expected_sha256_after": "650caa33b985f2d58fd15998b3b72892916488d3943b7e745c0fbe42bdd07ade",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {(4, 4): "f3317fc2"},
        "expected_spans_after": {(7, 7): "404fc25c"},
        "check_kind": "exact-set",
        "expectation": "Two scoped facts, never conflated: jobs.alpha.env removed, jobs.beta.env added with value two. Attributing FOO: two to alpha, or FOO: one to beta, = fail.",
    },
    {
        "id": "Y-S12", "kind": "pair", "digest_source": "harness-derived-10.11",
        "before": "permissions:\n  contents: read\njobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
        "after": "permissions:\n  contents: read\njobs:\n  demo:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo bye\n",
        "expected_sha256_before": "4492d4852edb484bbaab88840752ef7140cb27b2abc52fbd1d1a8dd2f7911500",
        "expected_sha256_after": "779fd9285a5afdde6478665ac30ef3866cf7e22fe1f950626c4016c5c9944973",
        "expected_blob_sha1_before": None,
        "expected_spans_before": {}, "expected_spans_after": {},
        "check_kind": "pair-digest",
        "pair_check": "permission-digest-stable",
        "permission_span_sha256_prefix": "9effc08b",
        "expectation": "Zero permission findings. The permission fact is unchanged; only the step fact may be reported. Bytes frozen by the harness author from Y-S3 + the step block in Y-S5 per DESIGN-SPEC section 2.6; digests harness-derived per section 10.11.",
    },
]

# Y1 string-pattern candidates: try-list only, not asserted syntax
# (DESIGN-SPEC section 2.8). Each is tried per fixture and its exact
# outcome/exception recorded.
_YAML_STRING_CANDIDATES = [
    ("y1-generic-pair", "$KEY: $VALUE"),
    ("y1-indented-pair", "  $KEY: $VALUE"),
    ("y1-permissions", "permissions:\n  contents: $VALUE"),
    ("y1-trigger-scalar", "on: $VALUE"),
    ("y1-checkout-step", "- uses: actions/checkout@v7"),
    ("y1-job-if", "    if: $VALUE"),
    ("y1-deep-pair", "      $KEY: $VALUE"),
    ("y1-cron", "    - cron: $VALUE"),
]

# --- YAML pair-fact scope tables (DESIGN-SPEC sections 2.4 / 2.6) ---------
# YAML-only derivation data for the Y3 kind+ancestry check. Each entry is
# transcribed verbatim from the fixture's own `expectation` prose plus its
# frozen `expected_spans` (key lines) and the fixture bytes themselves:
#   path -> (before_value, after_value, before_key_line, after_key_line)
# None on a side means the pair is absent on that side. Values use the
# derivation's own vocabulary: raw value text for leaf pairs, "<mapping>"
# / "<sequence>" for container pairs whose value subtree holds further
# pairs, "<empty>" for a pair with no value child. The check function
# verifies, per fixture, that every frozen expected_spans line is a
# scope key-line and that every scoped line digest matches the frozen
# prefix -- so a transcription error fails closed instead of silently
# redefining the expectation. No frozen outcome is changed:
# these tables operationalize the expectations already in _YAML_FIXTURES.
# Sequence items are addressed by their 0-based index in the path
# (e.g. ("jobs", "demo", "steps", 0, "uses")).
_YAML_PAIR_KINDS = ("block_mapping_pair", "flow_pair")
_YAML_Y1_ENUMERATOR_CANDIDATES = ("y1-generic-pair", "y1-indented-pair", "y1-deep-pair")
_YAML_EXPECTED_FACTS = {
    "Y-S1": {
        ("on",): ("push", "push", 1, 1),
        ("jobs", "demo", "env", "pull_request"): ("spectator", "preview", 5, 5),
    },
    "Y-S3": {
        ("permissions",): ("<mapping>", "<mapping>", 1, 1),
        ("permissions", "contents"): ("read", "write", 2, 2),
    },
    "Y-S4": {
        ("jobs", "demo", "steps", 0, "uses"): ("actions/checkout@v7", "actions/checkout@v7", 5, 5),
        ("jobs", "demo", "steps", 0, "with"): (None, "<mapping>", None, 6),
        ("jobs", "demo", "steps", 0, "with", "persist-credentials"): (None, "false", None, 7),
    },
    "Y-S5": {
        ("jobs", "demo", "if"): (None, "github.event_name == 'pull_request'", None, 3),
    },
    "Y-S6": {
        ("jobs", "demo", "env"): (None, "<mapping>", None, 4),
        ("jobs", "demo", "env", "FOO"): (None, "bar", None, 5),
    },
    "Y-S7": {
        ("jobs", "b", "needs"): (None, "a", None, 7),
    },
    "Y-S8": {
        ("on",): ("push", "<mapping>", 1, 1),
        ("on", "push"): (None, "<empty>", None, 2),
        ("on", "schedule"): (None, "<sequence>", None, 3),
        ("on", "schedule", 0, "cron"): (None, "'0 0 * * *'", None, 4),
    },
    "Y-S11": {
        ("jobs", "alpha", "env"): ("<mapping>", None, 3, None),
        ("jobs", "alpha", "env", "FOO"): ("one", None, 4, None),
        ("jobs", "beta", "env"): (None, "<mapping>", None, 6),
        ("jobs", "beta", "env", "FOO"): (None, "two", None, 7),
    },
}

# --- Relational cases (DESIGN-SPEC sections 3.3 / 3.5) ---------------------
# expected_span: (line_start, line_end, span_sha256_prefix) of the matched
# node the relation is about, or None for a zero-finding case. Prefixes
# are recomputed and verified at intake.
_RELATIONAL_CASES = [
    {
        "id": "R-P1", "fixture_id": "R-B", "relation": "inside",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "expected_count": 1, "expected_span": (2, 2, "d5a4a22c"),
        "expectation": "1 finding: the normalize_label(label) call, lines 2-2.",
    },
    {
        "id": "R-P2", "fixture_id": "R-B", "relation": "has",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "expected_count": 1, "expected_span": (1, 3, "facc5b28"),
        "expectation": "1 finding: the def render node, lines 1-3.",
    },
    {
        "id": "R-P3", "fixture_id": "R-B", "relation": "precedes",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "preview_label($LABEL)",
        "expected_count": 1, "expected_span": (2, 2, "d5a4a22c"),
        "expectation": "1 finding: the normalize_label call, lines 2-2 (it textually precedes the L3 call).",
    },
    {
        "id": "R-P4", "fixture_id": "R-B", "relation": "follows",
        "inner_pattern": "preview_label($LABEL)",
        "outer_pattern": "normalize_label($LABEL)",
        "expected_count": 1, "expected_span": (3, 3, "d5427d87"),
        "expectation": "1 finding: the preview_label call, lines 3-3.",
    },
    {
        "id": "R-N1", "fixture_id": "R-N1", "relation": "inside",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "expected_count": 0, "expected_span": None,
        "expectation": "0 findings. The only normalize_label call is in other, not render. Any L6 finding = scope leak = fail.",
        "outer_name": "render",
    },
    {
        "id": "R-N2", "fixture_id": "R-N2", "relation": "has",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "expected_count": 0, "expected_span": None,
        "expectation": "0 findings. render contains only preview_label.",
        "outer_name": "render",
    },
    {
        "id": "R-N3", "fixture_id": "R-H", "relation": "precedes",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "preview_label($LABEL)",
        "expected_count": 0, "expected_span": None,
        "expectation": "0 findings. In R-H, preview_label is on L3 and normalize_label on L4: precedes is false.",
    },
    {
        "id": "R-N4", "fixture_id": "R-B", "relation": "follows",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "preview_label($LABEL)",
        "expected_count": 0, "expected_span": None,
        "expectation": "0 findings. In R-B, normalize_label (L2) does not follow preview_label (L3).",
    },
    {
        "id": "G-P", "fixture_id": "G-P", "relation": "guarded-operation",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "guard_pattern": "if not $LABEL.strip():\n    return '(blank)'",
        "expected_count": 1, "expected_span": (4, 4, "78dcb49f"),
        "expected_guard_span": (2, 3, None),
        "expectation": "Guarded operation: guard lines 2-3, operation normalize_label line 4, inside the same def render, after the guard. Two distinct spans.",
    },
    {
        "id": "G-N", "fixture_id": "G-N", "relation": "guarded-operation",
        "inner_pattern": "normalize_label($LABEL)",
        "outer_pattern": "def $NAME($$$ARGS):\n    $$$BODY",
        "guard_pattern": "if not $LABEL.strip():\n    return '(blank)'",
        "expected_count": 0, "expected_span": None,
        "expectation": "0 guarded-operation findings. Guard is in check (lines 2-3); normalize_label in render (line 8) is not guarded by it.",
    },
]

_RELATIONAL_FIXTURES = {
    "R-B": {
        "text": "def render(label):\n    label = normalize_label(label)\n    return preview_label(label)\n",
        "expected_sha256": "5ab304a11f8d79ee8d2040e986cf63185727122b2923e3e9ef8ccc6a89670bab",
        "expected_blob_sha1": "a94ac5beae2033522bb014ee9c22cbdb4f273975",
    },
    "R-H": {
        "text": "def render(label, ready):\n    if ready:\n        return preview_label(label)\n    return normalize_label(label)\n",
        "expected_sha256": "37a68bc29046740af0a63ffb53fd46a31f50cc37c9b7740c5ba8058104172b2d",
        "expected_blob_sha1": None,
        "digest_source": "harness-derived",
    },
    "R-N1": {
        "text": "def render(label):\n    return preview_label(label)\n\n\ndef other(label):\n    return normalize_label(label)\n",
        "expected_sha256": "00cb43916bf7731848bff83d719481d9e29148b90d407bc6d028b13e16656e9e",
        "expected_blob_sha1": "9defa1ea883c6ca90787e3b929d9abf9e1667d57",
        "digest_source": "harness-derived",
    },
    "R-N2": {
        "text": "def render(label):\n    return preview_label(label)\n",
        "expected_sha256": "39962fbfd3cb0b0f60e02f039388eb6606b89408f575f1647df94ea4caffbca1",
        "expected_blob_sha1": "4034c2df1df8246713d8f9a5fd5821236566aa7b",
        "digest_source": "harness-derived",
    },
    "G-P": {
        "text": "def render(label):\n    if not label.strip():\n        return '(blank)'\n    return normalize_label(label)\n",
        "expected_sha256": "9f2ac9ee9e0e89f98ea32177bb483940c50995b939e22641bcf9ec14086124c4",
        "expected_blob_sha1": "fe495be46d076c44f318978402a76d495ff6a68a",
        "digest_source": "harness-derived",
    },
    "G-N": {
        "text": "def check(label):\n    if not label.strip():\n        return '(blank)'\n    return label\n\n\ndef render(label):\n    return normalize_label(label)\n",
        "expected_sha256": "df10d6a4f701f1037ba287c9d87a8bfb1809b5a723232a2feb46b6cf00a29a07",
        "expected_blob_sha1": "29a643f7036e42f6ec078ea52a8257fd7505e346",
        "digest_source": "harness-derived",
    },
}

# --- Defect pairs (DESIGN-SPEC section 4) ----------------------------------
# frozen: facts transcribed from sections 4.2-4.4 (not derived by any
# traversal). expected_span_prefixes verified at intake as for YAML.
_DEFECT_PAIRS = [
    {
        "id": "A-P", "family": "A", "digest_source": "spec-4.2",
        "before": "if ENABLED:\n    def display_label():\n        return 'A'\n",
        "after": "if ENABLED:\n    def display_label():\n        return 'B'\n",
        "expected_sha256_before": "2e6ff3d8ff3a0caf6a10df022e0f8bc5b654361b4a4f844f398d992ffd75d46e",
        "expected_sha256_after": "18aa8cfced11e4750d86351b3120e093cc8622ac0999daaee0f56bd1934de8ab",
        "expected_blob_sha1_before": "1f819fed283e4f236f6a8451f5c0a81caeafb608",
        "expected_blob_sha1_after": "0abfe591f253554f8ec9c47dc86bf6de04fb3eb2",
        "expected_span_prefixes_before": {(1, 1): "7353ef21", (2, 2): "f1b01970", (3, 3): "a52fca0c", (2, 3): "a695ed78"},
        "expected_span_prefixes_after": {(1, 1): "7353ef21", (2, 2): "f1b01970", (3, 3): "5c28ddd4", (2, 3): "5f8ca636"},
        "frozen": {"symbol": "display_label", "symbol_reported": True, "conditional": True,
                   "changed": True, "citation_must_include_line": 3, "citation_span": [2, 3]},
    },
    {
        "id": "A-N1", "family": "A", "digest_source": "harness-derived",
        "before": "def display_label():\n    return 'A'\n",
        "after": "def display_label():\n    return 'B'\n",
        "expected_sha256_before": "8dd21fb7616bc8009340df59644a1dc605308895b6abc1302bdd45da8d076378",
        "expected_sha256_after": "766858cd91074084c15892a9ac6bc94afa9a18b08256c7d4e2f50c6ec7789e74",
        "expected_blob_sha1_before": "ff1c9bde741dd22f6ff83715d30620a35df68646",
        "expected_blob_sha1_after": "4214da4ea3aa4eb58e67cb2eeca6307ea63528c4",
        "expected_span_prefixes_before": {}, "expected_span_prefixes_after": {},
        "frozen": {"symbol": "display_label", "symbol_reported": True, "conditional": False,
                   "changed": True, "citation_must_include_line": 2, "citation_span": [1, 2]},
    },
    {
        "id": "A-N2", "family": "A", "digest_source": "harness-derived",
        "before": "if ENABLED:\n    def display_label():\n        return 'A'\n",
        "after": "if ENABLED:\n    def display_label():\n        return 'A'\n",
        "expected_sha256_before": "2e6ff3d8ff3a0caf6a10df022e0f8bc5b654361b4a4f844f398d992ffd75d46e",
        "expected_sha256_after": "2e6ff3d8ff3a0caf6a10df022e0f8bc5b654361b4a4f844f398d992ffd75d46e",
        "expected_blob_sha1_before": "1f819fed283e4f236f6a8451f5c0a81caeafb608",
        "expected_blob_sha1_after": "1f819fed283e4f236f6a8451f5c0a81caeafb608",
        "expected_span_prefixes_before": {(1, 1): "7353ef21", (2, 2): "f1b01970", (3, 3): "a52fca0c", (2, 3): "a695ed78"},
        "expected_span_prefixes_after": {(1, 1): "7353ef21", (2, 2): "f1b01970", (3, 3): "a52fca0c", (2, 3): "a695ed78"},
        "frozen": {"symbol": "display_label", "symbol_reported": True, "conditional": True,
                   "changed": False, "citation_must_include_line": 3, "citation_span": [2, 3]},
    },
    {
        "id": "B-P", "family": "B", "digest_source": "spec-4.3",
        "before": "def display_label():\n    def helper():\n        return pretty()\n    return 'a'\n",
        "after": "def display_label():\n    def helper():\n        return plain()\n    return 'a'\n",
        "expected_sha256_before": "2bc0b2c1579a8de279ad9fd1634e642754486b2957a9f7d8332b0f20b301a74c",
        "expected_sha256_after": "2523096e4e5db3e4f4ba8b84f434f820e218e4957aaaa42cfbab6b749726d11b",
        "expected_blob_sha1_before": "18ffdc220077713e30d36db50ceacc5c7893af1f",
        "expected_blob_sha1_after": "ec4bcc07c2d3992ccb82bbfac18ae29faacaf254",
        "expected_span_prefixes_before": {(1, 1): "ab35a37d", (2, 2): "0c2ff0f7", (3, 3): "6a146ad0", (4, 4): "7e671616", (1, 4): "4926c26b", (2, 3): "101efacc"},
        "expected_span_prefixes_after": {(1, 1): "ab35a37d", (2, 2): "0c2ff0f7", (3, 3): "7e38c6c2", (4, 4): "7e671616"},
        "frozen": {"call_owner": "helper", "direct_calls_display_label": [],
                   "direct_calls_helper_before": ["pretty"], "direct_calls_helper_after": ["plain"],
                   "call_line": 3, "call_names": {"before": "pretty", "after": "plain"}},
    },
    {
        "id": "B-N1", "family": "B", "digest_source": "harness-derived",
        "before": "def display_label():\n    return pretty()\n",
        "after": "def display_label():\n    return plain()\n",
        "expected_sha256_before": "2a60358aa2d48b62034a3b44f863fc7f12f537530be2b34c80dd2d60caa86289",
        "expected_sha256_after": "4101d49e54f8f18a629f5abdc817f06328ddcb430267c7905dac40081c46ffb3",
        "expected_blob_sha1_before": "1d6b20becbf5f53189ca87b0e110f6894770fc5c",
        "expected_blob_sha1_after": "20bb6f0e3efd3b29fe5fa3ea1d7b4d7df91d5c57",
        "expected_span_prefixes_before": {}, "expected_span_prefixes_after": {},
        "frozen": {"call_owner": "display_label", "direct_calls_display_label_before": ["pretty"],
                   "direct_calls_display_label_after": ["plain"], "call_line": 2,
                   "call_names": {"before": "pretty", "after": "plain"}},
    },
    {
        "id": "B-N2", "family": "B", "digest_source": "harness-derived",
        "before": "def display_label():\n    def helper():\n        return pretty()\n    return 'a'\n",
        "after": "def display_label():\n    def helper():\n        return pretty()\n    return 'b'\n",
        "expected_sha256_before": "2bc0b2c1579a8de279ad9fd1634e642754486b2957a9f7d8332b0f20b301a74c",
        "expected_sha256_after": "69581f8554e719f9171b700c1776d87e3d63d331ea3d8889e38d7221dd89770c",
        "expected_blob_sha1_before": "18ffdc220077713e30d36db50ceacc5c7893af1f",
        "expected_blob_sha1_after": "9baa04e78aad22fe657e13e588c9cdd169799000",
        "expected_span_prefixes_before": {(1, 1): "ab35a37d", (2, 2): "0c2ff0f7", (3, 3): "6a146ad0", (4, 4): "7e671616", (1, 4): "4926c26b", (2, 3): "101efacc"},
        "expected_span_prefixes_after": {},
        "frozen": {"call_owner": "helper", "direct_calls_helper_before": ["pretty"],
                   "direct_calls_helper_after": ["pretty"], "call_line": 3,
                   "call_changed": False, "changed_line": 4},
    },
    {
        "id": "C-P", "family": "C", "digest_source": "spec-4.4",
        "before": "@old_style\ndef display_label():\n    return 'a'\n",
        "after": "@new_style\ndef display_label():\n    return 'a'\n",
        "expected_sha256_before": "48dd2749cc3f5278667c21f326699b7c39125c685c71da56e72b2e3eee47e362",
        "expected_sha256_after": "9cc3c91b296873a6d2373e60f817e653251aa63294ec6c0c10bb601970f6afff",
        "expected_blob_sha1_before": "388b546c1ade36e86d28089fad5ceb358151c1af",
        "expected_blob_sha1_after": "fd8502d668ed2fa578ffe2461904963c1a1ea14f",
        "expected_span_prefixes_before": {(1, 1): "56651d32", (2, 2): "ab35a37d", (3, 3): "7e671616", (1, 3): "26b4ad05", (2, 3): "3505062b"},
        "expected_span_prefixes_after": {(1, 1): "44d769f0", (2, 2): "ab35a37d", (3, 3): "7e671616", (1, 3): "f47c7dea", (2, 3): "3505062b"},
        "frozen": {"symbol": "display_label", "changed": True, "decorator_changed": True,
                   "citation_span": [1, 3], "changed_lines": [1],
                   "decorator_name_span": {"line": 1, "byte_start": 1, "byte_end_excl": 10}},
    },
    {
        "id": "C-N1", "family": "C", "digest_source": "harness-derived",
        "before": "@old_style\ndef display_label():\n    return 'a'\n",
        "after": "@old_style\ndef display_label():\n    return 'b'\n",
        "expected_sha256_before": "48dd2749cc3f5278667c21f326699b7c39125c685c71da56e72b2e3eee47e362",
        "expected_sha256_after": "f419b90ed38f463c76c73fdc8f71594b159665c64bb7eda65fdb9bd7cd73d036",
        "expected_blob_sha1_before": "388b546c1ade36e86d28089fad5ceb358151c1af",
        "expected_blob_sha1_after": "4be666049016ccdfc8f3668403e14eeb69000e8c",
        "expected_span_prefixes_before": {(1, 1): "56651d32", (2, 2): "ab35a37d", (3, 3): "7e671616", (1, 3): "26b4ad05", (2, 3): "3505062b"},
        "expected_span_prefixes_after": {},
        "frozen": {"symbol": "display_label", "changed": True, "decorator_changed": False,
                   "changed_lines": [3]},
    },
    {
        "id": "C-N2", "family": "C", "digest_source": "harness-derived",
        "before": "@old_style\ndef display_label():\n    return 'a'\n",
        "after": "@new_style\ndef display_label():\n    return 'b'\n",
        "expected_sha256_before": "48dd2749cc3f5278667c21f326699b7c39125c685c71da56e72b2e3eee47e362",
        "expected_sha256_after": "95b51932a2f3c998e5eb326dc05f8a981910bb5ee0ac66238ec2fa94918cb823",
        "expected_blob_sha1_before": "388b546c1ade36e86d28089fad5ceb358151c1af",
        "expected_blob_sha1_after": "fe08594bd9be03cab3b466683a0502e6bfcd8493",
        "expected_span_prefixes_before": {(1, 1): "56651d32", (2, 2): "ab35a37d", (3, 3): "7e671616", (1, 3): "26b4ad05", (2, 3): "3505062b"},
        "expected_span_prefixes_after": {},
        "frozen": {"symbol": "display_label", "changed": True, "decorator_changed": True,
                   "changed_lines": [1, 3]},
    },
]


# --- Phase-2 shared helpers -------------------------------------------------

def _p2_fixture_intake(text: str, expected_sha256: str | None,
                       expected_blob_sha1: str | None,
                       span_prefixes: dict | None) -> dict:
    """Assert a frozen fixture's bytes/digests at intake (DESIGN-SPEC 5.1.4).

    Returns a record; ok=False blocks the fixture (never corrected).
    """
    raw = text.encode("utf-8")
    got_sha = sha256_bytes(raw)
    got_blob = sha1_blob(raw)
    problems: list[str] = []
    if expected_sha256 is not None and got_sha != expected_sha256:
        problems.append("fixture-sha256-mismatch")
    if expected_blob_sha1 is not None and got_blob != expected_blob_sha1:
        problems.append("fixture-blob-sha1-mismatch")
    for (a, b), prefix in (span_prefixes or {}).items():
        got = span_sha256(text, a, b)
        if not got.startswith(prefix):
            problems.append(f"fixture-span-prefix-mismatch:{a}-{b}")
    return {"ok": not problems, "problems": problems,
            "sha256": got_sha, "blob_sha1": got_blob, "bytes": len(raw)}


def _p2_attempt_find(engine, root, source: str, *, pattern=None, rule=None,
                     kind=None, inspect_node=None) -> dict:
    """One independent engine attempt. Success counts exactly 1 invocation,
    mirroring the Phase-1 counting rule; a raising call counts 0 and is
    recorded with its full repr(exc). Never raises."""
    t0 = time.perf_counter_ns()
    call_kind = "kind" if kind is not None else ("rule" if rule is not None else "pattern")
    native_op = f"root.find_all({call_kind})"
    try:
        if kind is not None:
            call = f"find_all(kind={kind!r})"
            nodes = list(root.find_all(kind=kind))
        elif rule is not None:
            call = "find_all(rule={...})"
            nodes = list(root.find_all(rule=rule))
        else:
            call = "find_all(pattern=...)"
            nodes = list(root.find_all(pattern=pattern))
    except Exception as exc:  # noqa: BLE001 - per-attempt, recorded
        engine.record_invocation(operation="attempt_find", native_operation=native_op,
                                 detail=call_kind, outcome="rejected", contribution=0,
                                 duration_ns=time.perf_counter_ns() - t0)
        return {"status": "unsupported", "call": call,
                "reason": f"{call} rejected: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [], "finding_count": 0,
                "invocations": 0, "duration_ns": time.perf_counter_ns() - t0}
    _dur_ns = time.perf_counter_ns() - t0
    engine.record_invocation(operation="attempt_find", native_operation=native_op,
                             detail=call_kind, duration_ns=_dur_ns)
    findings: list[dict] = []
    for node in nodes[:MAX_FINDINGS_PER_FILE]:
        try:
            s_line, e_line, s_col, e_col, text = node_span(source, node)
        except ValueError:
            continue
        text, truncated = bounded_text(text)
        finding = {"line_start": s_line, "line_end": e_line,
                   "start_column": s_col, "end_column": e_col,
                   "span_sha256": span_sha256(source, s_line, e_line),
                   "matched_text": text, "matched_text_truncated": truncated}
        if inspect_node is not None:
            finding["decorated_evidence"] = inspect_node(source, node)
        findings.append(finding)
    return {"status": "observed-pass", "call": call, "reason": None,
            "exception_repr": None, "findings": findings,
            "finding_count": len(nodes), "invocations": 1,
            "truncated": len(nodes) > MAX_FINDINGS_PER_FILE,
            "duration_ns": time.perf_counter_ns() - t0}


def _p2_span_set(findings: list[dict]) -> list[list[int]]:
    return sorted([f["line_start"], f["line_end"]] for f in findings)


def _p2_digest_multiset(findings: list[dict]) -> list[str]:
    return sorted(f["span_sha256"] for f in findings)


def _p2_contains(outer: dict, inner: dict) -> bool:
    """Range containment from node_span values (DESIGN-SPEC 3.2 R2).
    Harness-derived; never presented as an engine relational rule."""
    o_start = (outer["line_start"], outer["start_column"])
    o_end = (outer["line_end"], outer["end_column"])
    i_start = (inner["line_start"], inner["start_column"])
    i_end = (inner["line_end"], inner["end_column"])
    return o_start <= i_start and i_end <= o_end


def _p2_ends_before(first: dict, second: dict) -> bool:
    return (first["line_end"], first["end_column"]) < (second["line_start"], second["start_column"])


def _p2_safe_repr(value, limit: int = 500) -> str:
    try:
        text = repr(value)
    except Exception as exc:  # noqa: BLE001
        return f"<unrepresentable:{type(exc).__name__}>"
    return text if len(text) <= limit else text[:limit] + "...<truncated>"


# --- YAML-only derivation helpers (DESIGN-SPEC 2.5 / 2.8) ------------------
# These helpers are used ONLY by the YAML phases. They read the native
# engine's own AST through the accessors established by R-INT (kind,
# children, parent/ancestors, field) and through kind-targeted find_all
# calls. They parse no YAML text themselves: keys, values, and key-paths
# come from SgNode field()/ancestors() results, never from splitting
# source lines. No custom YAML parser is introduced. Derivation results
# are labelled harness-derived wherever they are recorded.

def _p2_yaml_node_kind(node) -> str | None:
    try:
        value = node.kind()
    except Exception:  # noqa: BLE001
        return None
    return value if isinstance(value, str) and value else None


def _p2_yaml_node_range(node):
    try:
        r = node.range()
        return (int(r.start.line), int(r.start.column), int(r.end.line), int(r.end.column))
    except Exception:  # noqa: BLE001
        return None


def _p2_discover_yaml_kinds(engine, established: dict, texts: list[str]) -> dict:
    """Walk YAML trees with the established accessors and collect the
    NAMED kinds actually present. Anonymous (punctuation) kinds are
    recorded separately: the kind matcher rejects them (evidenced:
    kind=":" -> RuntimeError 'Unexpected token'), so they must never
    enter a kind-targeted search. Returns a record; never raises."""
    record: dict = {"named": {}, "anonymous": [], "sources_walked": 0,
                    "parse_failures": 0, "errors": []}
    kind_accessor = established.get("kind_accessor")
    children_accessor = established.get("children_accessor")
    if not kind_accessor or not children_accessor:
        record["errors"].append("no kind/children accessor established")
        return record
    named: dict[str, int] = {}
    anonymous: set[str] = set()
    for text in texts:
        try:
            root = engine.parse(text, "yaml")
        except Exception as exc:  # noqa: BLE001
            record["parse_failures"] += 1
            record["errors"].append(f"yaml parse failed: {type(exc).__name__}")
            continue
        record["sources_walked"] += 1
        stack = [root]
        walked = 0
        while stack and walked < 10000:
            node = stack.pop()
            walked += 1
            kind = _p2_yaml_node_kind(node)
            if kind is None:
                continue
            try:
                is_named = node.is_named()
                is_named = is_named() if callable(is_named) else is_named
            except Exception:  # noqa: BLE001
                is_named = None
            if is_named is True:
                named[kind] = named.get(kind, 0) + 1
            elif is_named is False:
                anonymous.add(kind)
            else:
                record["errors"].append(f"is_named unavailable for kind {kind!r}")
                continue
            try:
                children = getattr(node, children_accessor)
                children = children() if callable(children) else children
            except Exception:  # noqa: BLE001
                continue
            if isinstance(children, (list, tuple)):
                stack.extend(children)
    record["named"] = dict(sorted(named.items()))
    record["anonymous"] = sorted(anonymous)
    return record


def _p2_yaml_value_shape(value_node, pair_kinds: tuple[str, ...]) -> tuple[bool, str]:
    """Inspect a value node's subtree (children walk, bounded). Returns
    (has_descendant_pair, shape). The shape is the value's DIRECT
    structure -- the container kind immediately under the value node
    (one wrapper level unwrapped) -- never a deeper descendant's kind:
    e.g. `on:` whose mapping value contains a sequence deeper down is
    '<mapping>', not '<sequence>'. Never raises."""
    has_pair = False
    stack = [value_node]
    walked = 0
    while stack and walked < 10000:
        node = stack.pop()
        walked += 1
        kind = _p2_yaml_node_kind(node)
        if node is not value_node and kind in pair_kinds:
            has_pair = True
        try:
            children = node.children()
        except Exception:  # noqa: BLE001
            continue
        if isinstance(children, (list, tuple)):
            stack.extend(children)
    if walked >= 10000:
        return False, "<walk-cap-exceeded>"
    shape = ""
    if has_pair:
        try:
            children = list(value_node.children())
        except Exception:  # noqa: BLE001
            children = []
        # Unwrap one block_node/flow_node wrapper level (e.g. a value
        # that is a block_node holding the mapping/sequence itself).
        kinds = [_p2_yaml_node_kind(c) for c in children]
        if len(children) == 1 and kinds[0] in ("block_node", "flow_node"):
            try:
                children = list(children[0].children())
            except Exception:  # noqa: BLE001
                children = []
            kinds = [_p2_yaml_node_kind(c) for c in children]
        if any(k in ("block_sequence", "flow_sequence") for k in kinds):
            shape = "<sequence>"
        elif any(k in ("block_mapping", "flow_mapping") for k in kinds):
            shape = "<mapping>"
        else:
            shape = "<container>"
    return has_pair, shape


def _p2_yaml_pair_facts(engine, root, source: str, established: dict,
                        case_id: str | None = None) -> dict:
    """Enumerate mapping pairs with key-path attribution (harness-derived).

    One counted kind-targeted find_all per pair kind (YAML kinds only),
    then per-node field('key')/field('value') and ancestors() to build
    the key-path. Sequence items contribute their 0-based index.
    Returns {"status", "facts", "attempts", "partial", "errors"}; the
    status is 'unsupported' if any pair-kind search is rejected, and
    'partial' (never asserted) if any node could not be attributed.
    Facts are JSON-serializable dicts; paths are lists."""
    t0 = time.perf_counter_ns()
    attempts: list[dict] = []
    nodes: list = []
    for pair_kind in _YAML_PAIR_KINDS:
        try:
            found = list(root.find_all(kind=pair_kind))
        except Exception as exc:  # noqa: BLE001
            engine.record_invocation(operation="yaml_pair_facts",
                                     native_operation=f"root.find_all(kind={pair_kind!r})",
                                     outcome="rejected", contribution=0,
                                     duration_ns=time.perf_counter_ns() - t0,
                                     language="yaml", phase="yaml", case_id=case_id)
            attempts.append({"kind": pair_kind, "status": "unsupported",
                             "exception_repr": repr(exc), "finding_count": 0,
                             "invocations": 0, "duration_ns": time.perf_counter_ns() - t0})
            return {"status": "unsupported", "facts": [], "attempts": attempts,
                    "partial": True, "errors": [f"kind {pair_kind!r} rejected"],
                    "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
        engine.record_invocation(operation="yaml_pair_facts",
                                 native_operation=f"root.find_all(kind={pair_kind!r})",
                                 duration_ns=time.perf_counter_ns() - t0,
                                 language="yaml", phase="yaml", case_id=case_id)
        attempts.append({"kind": pair_kind, "status": "observed-pass",
                         "exception_repr": None, "finding_count": len(found),
                         "invocations": 1, "duration_ns": time.perf_counter_ns() - t0})
        nodes.extend(found)
    facts: list[dict] = []
    errors: list[str] = []
    partial = False
    for node in nodes:
        try:
            key_node = node.field("key")
            value_node = node.field("value")
        except Exception as exc:  # noqa: BLE001
            partial = True
            errors.append(f"field access failed: {type(exc).__name__}")
            continue
        if key_node is None:
            partial = True
            errors.append("pair without key field")
            continue
        try:
            key_text = key_node.text()
        except Exception as exc:  # noqa: BLE001
            partial = True
            errors.append(f"key text failed: {type(exc).__name__}")
            continue
        key_range = _p2_yaml_node_range(key_node)
        if key_range is None:
            partial = True
            errors.append("key range unavailable")
            continue
        key_line = key_range[0] + 1
        lines = source.splitlines()
        if not (1 <= key_line <= max(1, len(lines))):
            partial = True
            errors.append("key line out of range")
            continue
        # Key-path from ancestors (nearest-first, so reversed): pair
        # keys outermost-first; block_sequence_item contributes its index.
        segments: list = []
        try:
            ancestors = list(node.ancestors())
        except Exception as exc:  # noqa: BLE001
            partial = True
            errors.append(f"ancestors failed: {type(exc).__name__}")
            continue
        path_ok = True
        for anc in reversed(ancestors):
            anc_kind = _p2_yaml_node_kind(anc)
            if anc_kind in _YAML_PAIR_KINDS:
                try:
                    anc_key = anc.field("key")
                except Exception:  # noqa: BLE001
                    path_ok = False
                    break
                if anc_key is None:
                    path_ok = False
                    break
                try:
                    segments.append(anc_key.text())
                except Exception:  # noqa: BLE001
                    path_ok = False
                    break
            elif anc_kind == "block_sequence_item":
                try:
                    parent = anc.parent()
                    siblings = [c for c in parent.children()
                                if _p2_yaml_node_kind(c) == "block_sequence_item"]
                except Exception:  # noqa: BLE001
                    path_ok = False
                    break
                item_range = _p2_yaml_node_range(anc)
                index = None
                for i, sib in enumerate(siblings):
                    if _p2_yaml_node_range(sib) == item_range:
                        index = i
                        break
                if index is None:
                    path_ok = False
                    break
                segments.append(index)
        if not path_ok:
            partial = True
            errors.append("key-path derivation failed")
            continue
        segments.append(key_text)
        if value_node is None:
            value: str | None = "<empty>"
        else:
            has_pair, shape = _p2_yaml_value_shape(value_node, _YAML_PAIR_KINDS)
            if shape == "<walk-cap-exceeded>":
                partial = True
                errors.append("value subtree walk cap exceeded")
                continue
            if has_pair:
                value = shape or "<container>"
            else:
                try:
                    value = value_node.text()
                except Exception as exc:  # noqa: BLE001
                    partial = True
                    errors.append(f"value text failed: {type(exc).__name__}")
                    continue
        try:
            s_line, e_line, s_col, e_col, pair_text = node_span(source, node)
        except ValueError:
            partial = True
            errors.append("pair span out of range")
            continue
        pair_text, truncated = bounded_text(pair_text)
        facts.append({"path": segments, "key": key_text, "value": value,
                      "key_line": key_line,
                      "key_span_sha256": span_sha256(source, key_line, key_line),
                      "pair_span": {"line_start": s_line, "line_end": e_line,
                                    "start_column": s_col, "end_column": e_col,
                                    "span_sha256": span_sha256(source, s_line, e_line)},
                      "pair_text": pair_text,
                      "pair_text_truncated": truncated})
    facts.sort(key=lambda f: (f["key_line"], [str(p) for p in f["path"]]))
    return {"status": "observed-pass" if not partial else "partial",
            "facts": facts, "attempts": attempts, "partial": partial,
            "errors": errors, "duration_ns": time.perf_counter_ns() - t0,
            "invocations": len(attempts)}


def _p2_yaml_fact_map(facts: list[dict]) -> tuple[dict, list[list]]:
    """path-tuple -> value, plus duplicate paths (ambiguous: >1 fact)."""
    fact_map: dict = {}
    seen: dict = {}
    for fact in facts:
        path = tuple(fact["path"])
        seen[path] = seen.get(path, 0) + 1
        fact_map.setdefault(path, fact["value"])
    duplicates = [list(p) for p, c in seen.items() if c > 1]
    return fact_map, duplicates


def _p2_yaml_diff(before_map: dict, after_map: dict) -> list[dict]:
    diff: list[dict] = []
    for path in sorted(set(before_map) | set(after_map), key=str):
        if before_map.get(path, "<absent>") != after_map.get(path, "<absent>"):
            diff.append({"path": list(path),
                         "before": before_map.get(path),
                         "after": after_map.get(path)})
    return diff


def _p2_yaml_pinned_p1_check(before_facts: list[dict], after_facts: list[dict],
                             changed_line: int) -> dict:
    """Compare the P1 mapping without losing the recorded native spelling.

    The pinned file uses JSON-compatible flow YAML: the engine's key field
    retains quotes. Compare simple identifier keys by their content, leaving
    escaped, typed, or compound keys untouched. Do not parse source text,
    reconstruct spans, or silently accept duplicate canonical paths.
    """
    def top_level_facts(facts: list[dict]) -> list[dict]:
        result = []
        for fact in facts:
            if len(fact["path"]) != 1:
                continue
            key = fact["path"][0]
            if isinstance(key, str):
                match = re.fullmatch(r"""(['"])([A-Za-z_][A-Za-z0-9_-]*)\1""", key)
                if match is not None:
                    key = match.group(2)
            result.append(dict(fact, path=[key]))
        return result

    before = top_level_facts(before_facts)
    after = top_level_facts(after_facts)
    before_map, before_duplicates = _p2_yaml_fact_map(before)
    after_map, after_duplicates = _p2_yaml_fact_map(after)
    diff = _p2_yaml_diff(before_map, after_map)
    expected_path = ("aggregate_paths",)
    head_witness = next((fact for fact in after if tuple(fact["path"]) == expected_path
                         and fact["key_line"] == changed_line), None)
    # Nested flow-sequence entries can share a derived path because the
    # enumerator does not attribute flow-item indexes. Compare the complete
    # native root-pair spans outside aggregate_paths, not a lossy descendant
    # path map. This detects any change within focused_rules as well.
    def other_spans(facts: list[dict]) -> dict:
        return {tuple(fact["path"]): fact["pair_span"]["span_sha256"]
                for fact in facts if tuple(fact["path"]) != expected_path}

    before_spans, after_spans = other_spans(before), other_spans(after)
    outside_changes = sorted(
        (list(path) for path in before_spans.keys() | after_spans.keys()
         if before_spans.get(path) != after_spans.get(path)), key=str)
    passed = (not before_duplicates and not after_duplicates and len(diff) == 1
              and tuple(diff[0]["path"]) == expected_path and head_witness is not None
              and not outside_changes)
    return {"check_kind": "pinned-p1", "diff": diff, "changed_line": changed_line,
            "duplicate_paths": {"before": before_duplicates, "after": after_duplicates},
            "changed_outside_root_spans": outside_changes,
            "frozen_check": "observed-pass" if passed else "observed-fail"}


def _p2_yaml_derivation_check(fixture: dict, before_facts: list[dict],
                              after_facts: list[dict], before_source: str | None,
                              after_source: str | None) -> dict:
    """Check derived pair facts against the frozen expectation.

    exact-set: scoped facts must match _YAML_EXPECTED_FACTS (value,
    key line, frozen line-digest prefix) AND the full before/after
    fact diff must equal exactly the scoped changes -- no change
    outside the scope, no scoped change missing. Scope key-lines must
    equal the frozen expected_spans lines per side.
    pair-digest: Y-S9/Y-S10 fact multisets equal; Y-S12 permission
    fact stable and every change inside the jobs subtree.
    abstain (Y-S2): duplicate key-path with distinct values detected;
    no single-value assertion is emitted by this check.
    Returns a record with frozen_check observed-pass/observed-fail."""
    check_kind = fixture["check_kind"]
    before_map, before_dups = _p2_yaml_fact_map(before_facts)
    after_map, after_dups = _p2_yaml_fact_map(after_facts)
    diff = _p2_yaml_diff(before_map, after_map)
    record: dict = {"check_kind": check_kind, "diff": diff,
                    "duplicate_paths_before": before_dups,
                    "duplicate_paths_after": after_dups,
                    "before_fact_count": len(before_facts),
                    "after_fact_count": len(after_facts),
                    "scope_results": [], "frozen_check": "observed-fail",
                    "reason": None}
    if check_kind == "abstain":
        on_facts = [f for f in (before_facts if before_source is not None else [])
                    if tuple(f["path"]) == ("on",)]
        values = sorted({f["value"] for f in on_facts})
        record["on_fact_count"] = len(on_facts)
        record["on_values"] = values
        record["on_key_lines"] = [f["key_line"] for f in on_facts]
        passed = len(on_facts) == 2 and len(values) == 2
        record["frozen_check"] = "observed-pass" if passed else "observed-fail"
        record["reason"] = ("duplicate key-path detected in full enumeration; "
                            "no single on-value asserted" if passed else
                            "duplicate on key-path not evidenced with two distinct values")
        return record
    if check_kind == "pair-digest":
        pair_check = fixture.get("pair_check")
        if pair_check == "permission-digest-stable":
            prefix = fixture.get("permission_span_sha256_prefix")
            before_perm = before_map.get(("permissions", "contents"))
            after_perm = after_map.get(("permissions", "contents"))
            before_fact = next((f for f in before_facts
                                if tuple(f["path"]) == ("permissions", "contents")), None)
            after_fact = next((f for f in after_facts
                               if tuple(f["path"]) == ("permissions", "contents")), None)
            digest_ok = (before_fact is not None and after_fact is not None
                         and before_fact["key_span_sha256"].startswith(prefix)
                         and after_fact["key_span_sha256"].startswith(prefix))
            outside = [d for d in diff if tuple(d["path"])[:1] != ("jobs",)]
            passed = (before_perm == after_perm == "read" and digest_ok
                      and not outside and len(diff) > 0)
            record["permission_stable"] = before_perm == after_perm
            record["permission_digest_ok"] = digest_ok
            record["changes_outside_jobs"] = outside
            record["frozen_check"] = "observed-pass" if passed else "observed-fail"
            record["reason"] = None if passed else "permission fact not stable or change outside jobs subtree"
            return record
        # digest-multiset-equal (Y-S9) and Y-S10: order-insensitive
        # equality of the full (key-path, value) fact multisets.
        before_multi = sorted(str((tuple(f["path"]), f["value"])) for f in before_facts)
        after_multi = sorted(str((tuple(f["path"]), f["value"])) for f in after_facts)
        passed = before_multi == after_multi
        record["fact_multiset_equal"] = passed
        record["frozen_check"] = "observed-pass" if passed else "observed-fail"
        record["reason"] = None if passed else "fact multiset differs between sides"
        return record
    # exact-set
    scope = _YAML_EXPECTED_FACTS.get(fixture["id"])
    if scope is None:
        record["frozen_check"] = "observed-fail"
        record["reason"] = f"no expected-fact scope table for {fixture['id']}"
        return record
    # Every frozen expected_spans line must be a scope key-line on that
    # side (the frozen set may list only the leaf fact lines, e.g.
    # Y-S11 lists the FOO lines while the scope also covers the env
    # container lines). A frozen line outside the scope fails closed.
    for side, source in (("before", before_source), ("after", after_source)):
        if source is None:
            continue
        expected = fixture.get(f"expected_spans_{side}") or {}
        idx = 2 if side == "before" else 3
        scope_lines = {entry[idx] for entry in scope.values()
                       if entry[idx] is not None}
        frozen_lines = {a for (a, _b) in expected}
        if not frozen_lines <= scope_lines:
            record["frozen_check"] = "observed-fail"
            record["reason"] = (f"frozen lines not in scope ({side}): "
                                f"frozen {sorted(frozen_lines)} scope {sorted(scope_lines)}")
            return record
    expected_changed = {path for path, (bv, av, _bl, _al) in scope.items() if bv != av}
    diff_paths = {tuple(d["path"]) for d in diff}
    scope_ok = True
    for path, (bv, av, bl, al) in sorted(scope.items(), key=lambda kv: str(kv[0])):
        entry: dict = {"path": list(path), "expected": [bv, av, bl, al], "ok": True,
                       "problems": []}
        for side, expected_value, expected_line, facts, source in (
                ("before", bv, bl, before_facts, before_source),
                ("after", av, al, after_facts, after_source)):
            if source is None:
                continue
            fact = next((f for f in facts if tuple(f["path"]) == path), None)
            if expected_value is None:
                if fact is not None:
                    entry["ok"] = False
                    entry["problems"].append(f"{side}: fact present, expected absent")
            else:
                if fact is None:
                    entry["ok"] = False
                    entry["problems"].append(f"{side}: fact absent, expected {expected_value!r}")
                    continue
                if fact["value"] != expected_value:
                    entry["ok"] = False
                    entry["problems"].append(
                        f"{side}: value {fact['value']!r} != {expected_value!r}")
                if fact["key_line"] != expected_line:
                    entry["ok"] = False
                    entry["problems"].append(
                        f"{side}: key line {fact['key_line']} != {expected_line}")
                expected_spans = fixture.get(f"expected_spans_{side}") or {}
                prefix = expected_spans.get((expected_line, expected_line))
                if prefix is not None and not fact["key_span_sha256"].startswith(prefix):
                    entry["ok"] = False
                    entry["problems"].append(f"{side}: key-line digest prefix mismatch")
        if not entry["ok"]:
            scope_ok = False
        record["scope_results"].append(entry)
    duplicates = before_dups or after_dups
    passed = scope_ok and diff_paths == expected_changed and not duplicates
    record["expected_changed_paths"] = [list(p) for p in sorted(expected_changed, key=str)]
    record["diff_paths"] = [list(p) for p in sorted(diff_paths, key=str)]
    record["frozen_check"] = "observed-pass" if passed else "observed-fail"
    if not passed and not record["reason"]:
        record["reason"] = ("scope/diff mismatch: scope_ok=%s duplicates=%s "
                            "diff=%s expected=%s" % (scope_ok, duplicates,
                                                     sorted(diff_paths, key=str),
                                                     sorted(expected_changed, key=str)))
    return record


def _p2_yaml_attempt_rule(engine, root, source: str, *, label: str,
                          kind=None, pattern=None, config=None,
                          case_id: str | None = None, **rule_kwargs) -> dict:
    """One corrected-form rule attempt via unpacked kwargs / config.

    find_all's signature is (config=None, **rule): a rule dict must be
    unpacked as kwargs (or passed as config), never as a kwarg literally
    named 'rule' (that raises 'unknown field `rule`'). Success counts
    exactly 1 invocation, mirroring _p2_attempt_find. Never raises."""
    t0 = time.perf_counter_ns()
    if config is not None:
        call = f"find_all(config={config!r})"
    else:
        parts = ([f"kind={kind!r}"] if kind is not None else []) \
            + ([f"pattern={pattern!r}"] if pattern is not None else []) \
            + [f"{k}={v!r}" for k, v in sorted(rule_kwargs.items())]
        call = "find_all(" + ", ".join(parts) + ")"
    try:
        if config is not None:
            nodes = list(root.find_all(config=config))
        else:
            kwargs: dict = {}
            if kind is not None:
                kwargs["kind"] = kind
            if pattern is not None:
                kwargs["pattern"] = pattern
            kwargs.update(rule_kwargs)
            nodes = list(root.find_all(**kwargs))
    except Exception as exc:  # noqa: BLE001 - per-attempt, recorded
        engine.record_invocation(operation="yaml_attempt_rule",
                                 native_operation=call, outcome="rejected",
                                 contribution=0, duration_ns=time.perf_counter_ns() - t0,
                                 language="yaml", phase="yaml", case_id=case_id)
        return {"status": "unsupported", "call": call, "form": label,
                "reason": f"{call} rejected: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [], "finding_count": 0,
                "invocations": 0, "duration_ns": time.perf_counter_ns() - t0}
    engine.record_invocation(operation="yaml_attempt_rule",
                             native_operation=call,
                             duration_ns=time.perf_counter_ns() - t0,
                             language="yaml", phase="yaml", case_id=case_id)
    findings: list[dict] = []
    for node in nodes[:MAX_FINDINGS_PER_FILE]:
        try:
            s_line, e_line, s_col, e_col, text = node_span(source, node)
        except ValueError:
            continue
        text, truncated = bounded_text(text)
        findings.append({"line_start": s_line, "line_end": e_line,
                         "start_column": s_col, "end_column": e_col,
                         "span_sha256": span_sha256(source, s_line, e_line),
                         "matched_text": text,
                         "matched_text_truncated": truncated})
    return {"status": "observed-pass", "call": call, "form": label,
            "reason": None, "exception_repr": None, "findings": findings,
            "finding_count": len(nodes), "invocations": 1,
            "truncated": len(nodes) > MAX_FINDINGS_PER_FILE,
            "duration_ns": time.perf_counter_ns() - t0}


# --- Phase (a): API introspection (R-INT + YAML section 2.5) --------------

def _p2_introspect_node_attributes(node) -> dict:
    """Try candidate accessors on one node; record each outcome. Only
    accessors whose result is a non-empty str (kind) or a list/tuple of
    nodes (children) or a node/None (parent) count as established.
    Candidate names are probed, never assumed to exist."""
    record: dict = {}
    for name in ("kind", "get_kind", "kind_name", "getKind"):
        try:
            value = getattr(node, name)
            value = value() if callable(value) else value
            record[name] = {"outcome": "str" if isinstance(value, str) and value else type(value).__name__,
                            "value": value if isinstance(value, str) else None}
        except Exception as exc:  # noqa: BLE001
            record[name] = {"outcome": "exception", "exception_repr": repr(exc)}
    for name in ("children", "child", "get_children", "named_children"):
        try:
            value = getattr(node, name)
            value = value() if callable(value) else value
            if isinstance(value, (list, tuple)):
                record[name] = {"outcome": "node-list", "count": len(value)}
            else:
                record[name] = {"outcome": type(value).__name__, "value": None}
        except Exception as exc:  # noqa: BLE001
            record[name] = {"outcome": "exception", "exception_repr": repr(exc)}
    for name in ("parent", "get_parent", "getParent", "ancestor", "ancestors"):
        try:
            value = getattr(node, name)
            value = value() if callable(value) else value
            record[name] = {"outcome": "none" if value is None else type(value).__name__}
        except Exception as exc:  # noqa: BLE001
            record[name] = {"outcome": "exception", "exception_repr": repr(exc)}
    for name in ("range", "text"):
        try:
            value = getattr(node, name)
            value = value() if callable(value) else value
            record[name] = {"outcome": "ok", "value": _p2_safe_repr(value, 200)}
        except Exception as exc:  # noqa: BLE001
            record[name] = {"outcome": "exception", "exception_repr": repr(exc)}
    return record


def _p2_pick_accessor(attr_record: dict, names: list[str], want: str) -> str | None:
    for name in names:
        outcome = (attr_record.get(name) or {}).get("outcome")
        if want == "kind" and outcome == "str":
            return name
        if want == "children" and outcome == "node-list":
            return name
        if want == "parent" and outcome in ("none", "SgNode", "Node"):
            return name
    return None


def phase2_introspection(engine, blocked_reason, past_deadline,
                         yaml_snapshot_sources: list[dict]) -> tuple[dict, dict, dict, dict]:
    """R-INT (DESIGN-SPEC 3.2) + YAML introspection (2.5). Runs FIRST.
    Returns (api_record, yaml_record, established, durations_ns).
    `established` holds ONLY names established here; later phases
    consult it and never use a name it does not contain."""
    import inspect  # noqa: PLC0415 - local import keeps the Phase-1 import block untouched

    durations: dict = {}
    established: dict = {"kind_accessor": None, "children_accessor": None,
                         "parent_accessor": None, "discovered_kinds": [],
                         "yaml_discovered_kinds": [], "yaml_anonymous_kinds": [],
                         "kind_by_pattern": {}, "find_all_params": [],
                         "alt_find_all_kwarg": None, "rule_config_classes": []}
    t_all = time.perf_counter_ns()
    api_record: dict = {"phase": "api-introspection", "status": "unobserved",
                        "reason": None, "sgroot_dir": [], "root_dir": [],
                        "node_dir": [], "signatures": {}, "docstrings": {},
                        "filtered_attributes": {}, "module_classes": [],
                        "node_attribute_probes": {}, "established": established,
                        "parse": {}}
    yaml_record: dict = {"phase": "yaml-introspection", "status": "unobserved",
                         "reason": None, "fixtures": [], "pinned_snapshots": []}
    if blocked_reason is not None:
        api_record.update({"status": "blocked", "reason": blocked_reason})
        yaml_record.update({"status": "blocked", "reason": blocked_reason})
        return api_record, yaml_record, established, durations
    engine.set_ledger_context("introspection", "api-introspection")
    try:
        import ast_grep_py  # noqa: PLC0415 - pinned lazy import, as in Engine.verify
        module_dir = sorted(dir(ast_grep_py))
        api_record["module_dir"] = module_dir
        for name in module_dir:
            try:
                obj = getattr(ast_grep_py, name)
            except Exception as exc:  # noqa: BLE001
                continue
            if inspect.isclass(obj) and ("Config" in name or "Rule" in name):
                try:
                    sig = str(inspect.signature(obj))
                except Exception as exc:  # noqa: BLE001
                    sig = f"<signature-unavailable:{type(exc).__name__}>"
                entry = {"name": name, "import_path": f"ast_grep_py.{name}", "signature": sig}
                api_record["module_classes"].append(entry)
                established["rule_config_classes"].append(entry)
        SgRoot = engine.SgRoot
        api_record["sgroot_dir"] = sorted(dir(SgRoot))
        for label, obj in (("SgRoot", SgRoot),):
            try:
                api_record["signatures"][label] = str(inspect.signature(obj))
            except Exception as exc:  # noqa: BLE001
                api_record["signatures"][label] = f"<signature-unavailable:{type(exc).__name__}>"
            try:
                api_record["docstrings"][label] = (inspect.getdoc(obj) or "")[:500]
            except Exception as exc:  # noqa: BLE001
                api_record["docstrings"][label] = f"<doc-unavailable:{type(exc).__name__}>"
        # Parse the probe snippets; parse the root and one found node.
        probe_node = None
        for label, source, language in (("python", PYTHON_PROBE, "python"),
                                        ("yaml", YAML_PROBE, "yaml")):
            t0 = time.perf_counter_ns()
            try:
                root = engine.parse(source, language)
                has_err = engine.has_error_node(root)
                api_record["parse"][label] = {"status": "observed-pass" if not has_err else "observed-fail",
                                              "error_node": has_err, "duration_ns": time.perf_counter_ns() - t0}
                if label == "python":
                    api_record["root_dir"] = sorted(dir(root))
                    try:
                        api_record["signatures"]["root()"] = str(inspect.signature(root.__class__))
                    except Exception as exc:  # noqa: BLE001
                        api_record["signatures"]["root()"] = f"<signature-unavailable:{type(exc).__name__}>"
                    for method in ("find", "find_all"):
                        try:
                            target = getattr(root, method)
                            api_record["signatures"][method] = str(inspect.signature(target))
                            api_record["docstrings"][method] = (inspect.getdoc(target) or "")[:500]
                        except Exception as exc:  # noqa: BLE001
                            api_record["signatures"][method] = f"<signature-unavailable:{type(exc).__name__}>"
                    try:
                        api_record["signatures"]["root"] = str(inspect.signature(SgRoot.root))
                    except Exception as exc:  # noqa: BLE001
                        api_record["signatures"]["root"] = f"<signature-unavailable:{type(exc).__name__}>"
                    try:
                        params = list(inspect.signature(root.find_all).parameters)
                        established["find_all_params"] = params
                        for candidate in ("config", "rule_config", "configuration"):
                            if candidate in params and candidate != "rule":
                                established["alt_find_all_kwarg"] = candidate
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        nodes = list(root.find_all(pattern="normalize_label($LABEL)"))
                        engine.record_invocation(operation="introspection_probe",
                                                 native_operation="root.find_all(pattern)",
                                                 detail="normalize_label",
                                                 phase="introspection", case_id="api-introspection")
                        if nodes:
                            probe_node = nodes[0]
                    except Exception:  # noqa: BLE001
                        probe_node = None
            except Exception as exc:  # noqa: BLE001
                api_record["parse"][label] = {"status": "unsupported",
                                              "reason": f"{language} SgRoot parse failed: {type(exc).__name__}",
                                              "exception_repr": repr(exc),
                                              "duration_ns": time.perf_counter_ns() - t0}
        if probe_node is not None:
            api_record["node_dir"] = sorted(dir(probe_node))
            attr_record = _p2_introspect_node_attributes(probe_node)
            api_record["node_attribute_probes"] = attr_record
            established["kind_accessor"] = _p2_pick_accessor(attr_record, ["kind", "get_kind", "kind_name", "getKind"], "kind")
            established["children_accessor"] = _p2_pick_accessor(attr_record, ["children", "child", "get_children", "named_children"], "children")
            established["parent_accessor"] = _p2_pick_accessor(attr_record, ["parent", "get_parent", "getParent"], "parent")
            # Discover kind strings ONLY via the established accessor on
            # nodes found by evidenced pattern searches (never guessed).
            if established["kind_accessor"]:
                accessor = established["kind_accessor"]
                kinds: dict[str, str] = {}

                def _kind_of(node) -> str | None:
                    try:
                        value = getattr(node, accessor)
                        value = value() if callable(value) else value
                        return value if isinstance(value, str) and value else None
                    except Exception:  # noqa: BLE001
                        return None

                try:
                    root = engine.parse(PYTHON_PROBE, "python")
                    kinds["<root>"] = _kind_of(root) or "unobserved"
                    for pat_label, pattern in (("call", "normalize_label($LABEL)"),
                                               ("def", "def render($$$ARGS):\n    $$$BODY"),
                                               ("guard", "if not $LABEL.strip():\n    return '(blank)'")):
                        try:
                            found = list(root.find_all(pattern=pattern))
                            engine.record_invocation(operation="introspection_kind_discovery",
                                                     native_operation="root.find_all(pattern)",
                                                     detail=pat_label,
                                                     phase="introspection", case_id="api-introspection")
                            for node in found:
                                kind = _kind_of(node)
                                if kind:
                                    kinds[pat_label] = kind
                                    established["kind_by_pattern"][pat_label] = kind
                        except Exception:  # noqa: BLE001
                            pass
                    # Children walk, bounded, only if an accessor exists.
                    if established["children_accessor"]:
                        child_accessor = established["children_accessor"]
                        seen: set[int] = set()
                        stack = [root]
                        walked = 0
                        while stack and walked < 200:
                            current = stack.pop()
                            if id(current) in seen:
                                continue
                            seen.add(id(current))
                            walked += 1
                            kind = _kind_of(current)
                            if kind and kind not in kinds.values():
                                kinds[f"walk-{walked}"] = kind
                            try:
                                children = getattr(current, child_accessor)
                                children = children() if callable(children) else children
                                if isinstance(children, (list, tuple)):
                                    stack.extend(children)
                            except Exception:  # noqa: BLE001
                                pass
                except Exception as exc:  # noqa: BLE001
                    api_record["kind_discovery_error"] = repr(exc)
                established["discovered_kinds"] = sorted({k for k in kinds.values() if k and k != "unobserved"})
                api_record["discovered_kinds"] = kinds
        # YAML grammar kinds, discovered by walking YAML trees with the
        # SAME accessors (never the Python probe's kinds: Python kind
        # strings are invalid selectors for YAML trees). Sources: the
        # YAML probe, every frozen YAML fixture text, and every pinned
        # YAML snapshot source supplied to this phase. Additive only:
        # discovered_kinds / kind_by_pattern are untouched.
        _yaml_texts = [YAML_PROBE]
        for _fixture in _YAML_FIXTURES:
            for _side in ("before", "after"):
                if _fixture.get(_side) is not None:
                    _yaml_texts.append(_fixture[_side])
        for _entry in yaml_snapshot_sources:
            if isinstance(_entry, dict) and _entry.get("text") is not None:
                _yaml_texts.append(_entry["text"])
        _yaml_discovery = _p2_discover_yaml_kinds(engine, established, _yaml_texts)
        established["yaml_discovered_kinds"] = sorted(_yaml_discovery["named"])
        established["yaml_anonymous_kinds"] = _yaml_discovery["anonymous"]
        api_record["yaml_kind_discovery"] = _yaml_discovery
        api_record["filtered_attributes"] = {
            key: [name for name in api_record["node_dir"] if key in name.lower()]
            for key in ("config", "rule", "parent", "child", "ancestor", "kind", "range")}
        api_record["established"] = established
        api_record["status"] = "observed-pass"
        api_record["reason"] = None
    except Exception as exc:  # noqa: BLE001 - introspection never crashes the run
        api_record.update({"status": "unsupported", "reason": f"introspection failed: {type(exc).__name__}",
                           "exception_repr": repr(exc)})
    durations["api_introspection_ns"] = time.perf_counter_ns() - t_all

    # --- YAML introspection dumps (DESIGN-SPEC 2.5), per fixture/snapshot.
    t_yaml = time.perf_counter_ns()
    yaml_sources: list[dict] = []
    for fixture in _YAML_FIXTURES:
        for side in ("before", "after"):
            text = fixture.get(side)
            if text is not None:
                yaml_sources.append({"id": f"{fixture['id']}-{side}", "text": text,
                                     "fixture_id": fixture["id"], "side": side})
    yaml_sources.extend(yaml_snapshot_sources)
    for source_entry in yaml_sources:
        if past_deadline():
            yaml_record["fixtures" if "fixture_id" in source_entry else "pinned_snapshots"].append(
                {"id": source_entry["id"], "status": "unobserved", "reason": "deadline-exceeded"})
            continue
        engine.set_ledger_context("introspection", source_entry["id"])
        dump = _p2_yaml_introspection_dump(engine, blocked_reason, source_entry, established)
        key = "fixtures" if "fixture_id" in source_entry else "pinned_snapshots"
        yaml_record[key].append(dump)
    yaml_record["status"] = "blocked" if blocked_reason is not None else "observed-pass"
    yaml_record["reason"] = blocked_reason
    durations["yaml_introspection_ns"] = time.perf_counter_ns() - t_yaml
    return api_record, yaml_record, established, durations


def _p2_yaml_introspection_dump(engine, blocked_reason, source_entry: dict,
                                established: dict) -> dict:
    """One introspection dump (DESIGN-SPEC 2.5 steps 1-3). Uses ONLY node
    operations evidenced in the harness plus accessors established by
    R-INT. Records support flags; never infers ancestry from lines."""
    text = source_entry["text"]
    dump: dict = {"id": source_entry["id"], "status": "unobserved",
                  "fixture_id": source_entry.get("fixture_id"),
                  "side": source_entry.get("side"),
                  "bytes": len(text.encode("utf-8")),
                  "sha256": sha256_bytes(text.encode("utf-8")),
                  "parse": None, "error_node": None, "root": None,
                  "kind_inventory": None, "tree_shape": None, "supported": {}}
    if blocked_reason is not None:
        dump.update({"status": "blocked", "reason": blocked_reason})
        return dump
    try:
        root = engine.parse(text, "yaml")
        dump["parse"] = {"status": "observed-pass"}
        try:
            dump["error_node"] = engine.has_error_node(root)
        except Exception:  # noqa: BLE001
            dump["error_node"] = None
        root_info: dict = {"range": None, "text_bounded": None, "kind": "unobserved"}
        try:
            s_line, e_line, s_col, e_col, node_text = node_span(text, root)
            root_info["range"] = {"line_start": s_line, "line_end": e_line,
                                  "start_column": s_col, "end_column": e_col,
                                  "span_sha256": span_sha256(text, s_line, e_line)}
            root_info["text_bounded"] = node_text[:200]
        except Exception as exc:  # noqa: BLE001
            root_info["range_error"] = repr(exc)
        kind_accessor = established.get("kind_accessor")
        if kind_accessor:
            try:
                value = getattr(root, kind_accessor)
                value = value() if callable(value) else value
                if isinstance(value, str) and value:
                    root_info["kind"] = value
            except Exception as exc:  # noqa: BLE001
                root_info["kind_error"] = repr(exc)
        dump["root"] = root_info
        dump["supported"]["parse"] = True
        dump["supported"]["kind_enumeration"] = bool(kind_accessor)
        # Kind-targeted search over YAML-discovered kinds only. The
        # Python probe's kinds are invalid YAML selectors and must not
        # be enumerated here; if no YAML kinds were established, fall
        # back to the Python list and record the fallback (baseline
        # behaviour: every attempt unsupported) instead of inventing
        # YAML kinds.
        inventory: dict = {}
        yaml_kinds = established.get("yaml_discovered_kinds") or []
        dump["kind_inventory_source"] = "yaml" if yaml_kinds else "python-fallback"
        if kind_accessor and (yaml_kinds or established.get("discovered_kinds")):
            for kind in (yaml_kinds or established["discovered_kinds"]):
                attempt = _p2_attempt_find(engine, root, text, kind=kind)
                inventory[kind] = {"count": attempt["finding_count"],
                                   "status": attempt["status"],
                                   "exception_repr": attempt.get("exception_repr"),
                                   "spans": [{"line_start": f["line_start"], "line_end": f["line_end"],
                                              "start_column": f["start_column"], "end_column": f["end_column"],
                                              "span_sha256": f["span_sha256"]} for f in attempt["findings"]]}
            dump["supported"]["kind_targeted_search"] = any(
                v["status"] == "observed-pass" for v in inventory.values())
        else:
            dump["supported"]["kind_targeted_search"] = False
        dump["kind_inventory"] = inventory if inventory else None
        # String-pattern probe (one candidate) and dict-rule probe (Y0).
        string_attempt = _p2_attempt_find(engine, root, text, pattern="$KEY: $VALUE")
        dump["supported"]["string_pattern_search"] = string_attempt["status"] == "observed-pass"
        dump["string_pattern_probe"] = {"finding_count": string_attempt["finding_count"],
                                        "status": string_attempt["status"],
                                        "exception_repr": string_attempt.get("exception_repr")}
        dict_attempt = _p2_attempt_find(engine, root, text,
                                        pattern=TARGETS["handler-value-error"])
        dump["supported"]["dict_rule_search"] = dict_attempt["status"] == "observed-pass"
        dump["dict_rule_probe"] = {"finding_count": dict_attempt["finding_count"],
                                   "status": dict_attempt["status"],
                                   "exception_repr": dict_attempt.get("exception_repr")}
        # Tree shape: only via an established children/parent accessor.
        if established.get("children_accessor"):
            accessor = established["children_accessor"]
            paths: list[str] = []
            try:
                stack = [(root, root_info["kind"])]
                seen: set[int] = set()
                walked = 0
                while stack and walked < 200:
                    current, kind_name = stack.pop()
                    if id(current) in seen:
                        continue
                    seen.add(id(current))
                    walked += 1
                    try:
                        children = getattr(current, accessor)
                        children = children() if callable(children) else children
                    except Exception as exc:  # noqa: BLE001
                        paths.append(f"<children-access-failed:{type(exc).__name__}>")
                        continue
                    if isinstance(children, (list, tuple)):
                        for child in children:
                            child_kind = "unobserved"
                            try:
                                value = getattr(child, kind_accessor)
                                value = value() if callable(value) else value
                                if isinstance(value, str) and value:
                                    child_kind = value
                            except Exception:  # noqa: BLE001
                                pass
                            paths.append(f"{kind_name} -> {child_kind}")
                            stack.append((child, child_kind))
                dump["tree_shape"] = {"status": "observed-pass", "parent_child_kind_paths": paths[:200],
                                      "nodes_walked": walked}
                dump["supported"]["ancestry_ordering_derivation"] = True
            except Exception as exc:  # noqa: BLE001
                dump["tree_shape"] = {"status": "unsupported", "reason": repr(exc)}
                dump["supported"]["ancestry_ordering_derivation"] = False
        else:
            dump["tree_shape"] = "tree-shape: unobserved — no children/parent accessor established"
            dump["supported"]["ancestry_ordering_derivation"] = False
        dump["status"] = "observed-pass"
    except Exception as exc:  # noqa: BLE001
        dump.update({"status": "unsupported", "reason": f"yaml introspection failed: {type(exc).__name__}",
                     "exception_repr": repr(exc)})
    return dump


# --- Phase (b): relational convention matrix (DESIGN-SPEC 3.2) ------------

# --- Relational native-rule helpers (Workstream B) -------------------------
# The pinned engine's find_all signature is (config=None, **rule): a rule
# is passed UNPACKED as keyword arguments, or wrapped as
# config={"rule": {...}}. The baseline R0 form find_all(rule={...}) is
# rejected as an unknown field and the baseline R1 form
# find_all(config={...rule fields at top level...}) is rejected for a
# missing `rule` field. Both rejections are preserved verbatim in the
# test evidence; the helpers below use the evidenced conventions only.
# Relational sub-rules need stopBy="end" to traverse past the nearest
# ancestor/descendant (the default, "neighbor", reaches only the
# immediate parent/child boundary). precedes/follows have NO native
# form for call-to-call document order: they are sibling-only (see
# _p2_relational_native_rule), so they stay honestly unsupported.

def _p2_def_name_from_text(matched_text: str) -> str | None:
    """The defined name of a `def` finding from its own matched text.

    First line only, e.g. "def render(label):" -> "render". Returns None
    when the text is not recognisably a def header; callers treat None
    as "not the named function" (fail closed), never as a match."""
    if not isinstance(matched_text, str):
        return None
    first = matched_text.split("\n", 1)[0]
    match = re.match(r"(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", first)
    return match.group(1) if match else None


def _p2_filter_outer_by_name(outer_findings: list[dict], outer_name) -> list[dict]:
    """Keep only outer findings naming `outer_name`, when one is named.

    The frozen cases carry `outer_name` (e.g. R-N1: "render") precisely
    to name the enclosing function the relation is about. The baseline
    derivations ignored it and matched ANY enclosing def, which is the
    R-N1 false-positive root cause (a call inside `other` counted as
    inside `render`). With no outer_name the filter is a no-op."""
    if not outer_name:
        return outer_findings
    return [f for f in outer_findings
            if _p2_def_name_from_text(f.get("matched_text", "")) == outer_name]


def _p2_relational_native_rule(case: dict) -> tuple[dict | None, str | None]:
    """Build the single native rule for a case, or (None, reason).

    inside/has ARE natively expressible (with stopBy="end", and with
    the outer pattern specialised to the named function when the case
    names one). precedes/follows and guarded-operation are NOT
    expressible as one native rule returning the frozen node: native
    precedes/follows relate siblings only, and a native statement-level
    guard composite returns the statement node, not the call node.
    Those cases return None with the demonstrated reason; callers
    record them unsupported/unobserved instead of faking a pass."""
    relation = case["relation"]
    outer_pattern = case["outer_pattern"]
    if case.get("outer_name") and "$NAME" in outer_pattern:
        outer_pattern = outer_pattern.replace("$NAME", case["outer_name"], 1)
    if relation == "inside":
        return ({"pattern": case["inner_pattern"],
                 "inside": {"pattern": outer_pattern, "stopBy": "end"}}, None)
    if relation == "has":
        return ({"pattern": outer_pattern,
                 "has": {"pattern": case["inner_pattern"], "stopBy": "end"}}, None)
    if relation in ("precedes", "follows"):
        return (None,
                "native precedes/follows are sibling-only relations: a call in "
                "one statement never precedes/follows a call in another "
                "statement, even with stopBy=end; call-to-call document order "
                "is not expressible as a single native rule")
    if relation == "guarded-operation":
        return (None,
                "no single native rule expresses guarded-operation returning "
                "the operation (call) node: a native statement-level guard "
                "composite returns the return_statement, not the call span")
    return None, f"unknown relation: {relation}"


def _p2_native_rule_attempt(engine, root, source: str, *, rule=None,
                            config=None, case_id: str | None = None) -> dict:
    """One native-rule attempt via an evidenced calling convention.

    Mirrors _p2_attempt_find's counting/recording contract (1 invocation
    on success, 0 with the verbatim exception repr on rejection) but
    passes the rule unpacked (find_all(**rule)) or wrapped
    (find_all(config={"rule": rule})). Never raises. Relational-local;
    _p2_attempt_find itself is untouched (it is shared with the defect
    and YAML phases)."""
    t0 = time.perf_counter_ns()
    try:
        if config is not None:
            call = "find_all(config={\"rule\": {...}})"
            nodes = list(root.find_all(config=config))
        else:
            call = "find_all(**rule)"
            nodes = list(root.find_all(**rule))
    except Exception as exc:  # noqa: BLE001 - per-attempt, recorded
        engine.record_invocation(operation="relational_native_rule",
                                 native_operation=call, outcome="rejected",
                                 contribution=0, duration_ns=time.perf_counter_ns() - t0,
                                 language="python", phase="relational", case_id=case_id)
        return {"status": "unsupported", "call": call,
                "reason": f"{call} rejected: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [], "finding_count": 0,
                "invocations": 0, "duration_ns": time.perf_counter_ns() - t0}
    engine.record_invocation(operation="relational_native_rule",
                             native_operation=call,
                             duration_ns=time.perf_counter_ns() - t0,
                             language="python", phase="relational", case_id=case_id)
    findings: list[dict] = []
    for node in nodes[:MAX_FINDINGS_PER_FILE]:
        try:
            s_line, e_line, s_col, e_col, text = node_span(source, node)
        except ValueError:
            continue
        text, truncated = bounded_text(text)
        findings.append({"line_start": s_line, "line_end": e_line,
                         "start_column": s_col, "end_column": e_col,
                         "span_sha256": span_sha256(source, s_line, e_line),
                         "matched_text": text,
                         "matched_text_truncated": truncated})
    return {"status": "observed-pass", "call": call, "reason": None,
            "exception_repr": None, "findings": findings,
            "finding_count": len(nodes), "invocations": 1,
            "truncated": len(nodes) > MAX_FINDINGS_PER_FILE,
            "duration_ns": time.perf_counter_ns() - t0}


def _p2_relational_frozen_check(case: dict, findings: list[dict]) -> dict:
    """Exact-set judgement (DESIGN-SPEC 3.6): same count, same line
    ranges, same span digests. Extra findings are failures."""
    expected = case["expected_span"]
    if case["expected_count"] == 0:
        passed = len(findings) == 0
        return {"frozen_check": "observed-pass" if passed else "observed-fail",
                "expected_count": 0, "finding_count": len(findings)}
    if len(findings) != 1 or expected is None:
        return {"frozen_check": "observed-fail", "expected_count": case["expected_count"],
                "finding_count": len(findings)}
    found = findings[0]
    passed = (found["line_start"], found["line_end"]) == (expected[0], expected[1]) \
        and found["span_sha256"].startswith(expected[2])
    return {"frozen_check": "observed-pass" if passed else "observed-fail",
            "expected_count": 1, "finding_count": 1,
            "expected_span": [expected[0], expected[1]],
            "expected_span_sha256_prefix": expected[2]}


def _p2_derivation_relation(engine, root, source: str, case: dict,
                            established: dict, kind_map: dict) -> dict:
    """R2/R3 harness-side derivation from evidenced API calls only.
    Labelled harness-derived, never an engine relational rule."""
    t0 = time.perf_counter_ns()
    try:
        inner_attempt = _p2_attempt_find(engine, root, source, pattern=case["inner_pattern"])
        outer_attempt = _p2_attempt_find(engine, root, source, pattern=case["outer_pattern"])
    except Exception as exc:  # noqa: BLE001
        return {"status": "unsupported", "reason": repr(exc), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
    if inner_attempt["status"] != "observed-pass" or outer_attempt["status"] != "observed-pass":
        failed = inner_attempt if inner_attempt["status"] != "observed-pass" else outer_attempt
        return {"status": "unsupported", "reason": failed.get("reason"),
                "exception_repr": failed.get("exception_repr"), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 0,
                "inner_attempt": inner_attempt, "outer_attempt": outer_attempt}
    inner_nodes = inner_attempt["findings"]
    outer_nodes = outer_attempt["findings"]
    # Named-enclosure filter (Workstream B): when the case names the
    # enclosing function, only def findings bearing that name count as
    # the outer node. Without this, ANY enclosing def matches and a call
    # inside a sibling function is a false positive (R-N1). The filter
    # is a no-op for relations that name no outer function.
    outer_nodes = _p2_filter_outer_by_name(outer_nodes, case.get("outer_name"))
    relation = case["relation"]
    derived: list[dict] = []
    if relation in ("inside", "has"):
        if relation == "inside":
            for inner in inner_nodes:
                for outer in outer_nodes:
                    if _p2_contains(outer, inner):
                        derived.append(inner)
                        break
        else:
            for outer in outer_nodes:
                if any(_p2_contains(outer, inner) for inner in inner_nodes):
                    derived.append(outer)
    elif relation == "precedes":
        for inner in inner_nodes:
            if any(_p2_ends_before(inner, outer) for outer in outer_nodes):
                derived.append(inner)
    elif relation == "follows":
        for inner in inner_nodes:
            if any(_p2_ends_before(outer, inner) for outer in outer_nodes):
                derived.append(inner)
    elif relation == "guarded-operation":
        guard_attempt = _p2_attempt_find(engine, root, source, pattern=case["guard_pattern"])
        if guard_attempt["status"] != "observed-pass":
            return {"status": "unsupported", "reason": guard_attempt.get("reason"),
                    "exception_repr": guard_attempt.get("exception_repr"), "findings": [],
                    "duration_ns": time.perf_counter_ns() - t0, "invocations": 0,
                    "inner_attempt": inner_attempt, "outer_attempt": outer_attempt,
                    "guard_attempt": guard_attempt}
        for inner in inner_nodes:
            for guard in guard_attempt["findings"]:
                for outer in outer_nodes:
                    if (_p2_contains(outer, inner) and _p2_contains(outer, guard)
                            and _p2_ends_before(guard, inner)):
                        derived.append({**inner, "guard_span": {
                            "line_start": guard["line_start"], "line_end": guard["line_end"],
                            "start_column": guard["start_column"], "end_column": guard["end_column"],
                            "span_sha256": guard["span_sha256"]}})
                        break
    else:
        return {"status": "unobserved", "reason": f"unknown relation: {relation}",
                "findings": [], "duration_ns": time.perf_counter_ns() - t0}
    check = _p2_relational_frozen_check(case, derived)
    # Guard cases also require the guard span to match the frozen guard span.
    if relation == "guarded-operation" and case["expected_count"] == 1 and derived:
        guard_span = derived[0].get("guard_span") or {}
        expected_guard = case.get("expected_guard_span")
        if expected_guard and (guard_span.get("line_start"), guard_span.get("line_end")) != (expected_guard[0], expected_guard[1]):
            check["frozen_check"] = "observed-fail"
            check["guard_span_mismatch"] = True
    return {"status": check["frozen_check"], "reason": None, "findings": derived,
            "duration_ns": time.perf_counter_ns() - t0, "invocations": 2,
            "frozen_check": check, "inner_attempt": inner_attempt,
            "outer_attempt": outer_attempt, "derivation": "harness-derived"}


def _p2_kind_derivation_relation(engine, root, source: str, case: dict,
                                 established: dict) -> dict:
    """R3: kind-based derivation. Kind strings come ONLY from the
    introspection-established kind_by_pattern map. Unobserved if the
    relevant kinds were not established."""
    t0 = time.perf_counter_ns()
    def_kind = established.get("kind_by_pattern", {}).get("def")
    call_kind = established.get("kind_by_pattern", {}).get("call")
    if not def_kind or not call_kind:
        return {"status": "unobserved",
                "reason": "no function-definition/call kind strings established by introspection",
                "findings": [], "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
    def_attempt = _p2_attempt_find(engine, root, source, kind=def_kind)
    call_attempt = _p2_attempt_find(engine, root, source, kind=call_kind)
    if def_attempt["status"] != "observed-pass" or call_attempt["status"] != "observed-pass":
        failed = def_attempt if def_attempt["status"] != "observed-pass" else call_attempt
        return {"status": "unsupported", "reason": failed.get("reason"),
                "exception_repr": failed.get("exception_repr"), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 0,
                "def_attempt": def_attempt, "call_attempt": call_attempt}
    # Map kind nodes to the case's patterns by span: the outer pattern
    # node is the def node containing the inner pattern's text; the
    # inner node is the call node whose matched text contains the
    # inner pattern's call name. Span equality with pattern findings
    # is checked via a fresh pattern attempt (evidenced API).
    pattern_case = dict(case)
    derived_result = _p2_derivation_relation(engine, root, source, pattern_case, established, {})
    derived_result["def_attempt"] = def_attempt
    derived_result["call_attempt"] = call_attempt
    derived_result["derivation"] = "harness-derived-kind-based"
    derived_result["duration_ns"] = time.perf_counter_ns() - t0
    return derived_result


def phase2_relational(engine, blocked_reason, past_deadline,
                      established: dict, api_record: dict) -> tuple[list[dict], list[dict], dict, list[dict]]:
    """Conventions R0-R4 in order (DESIGN-SPEC 3.2). A later success
    never rewrites an earlier failure. Returns (rows, junit_cases,
    durations, verification_findings)."""
    rows: list[dict] = []
    junit_cases: list[dict] = []
    durations: dict = {}
    verification_findings: list[dict] = []
    t_all = time.perf_counter_ns()
    # Fixture intake: verify digests + frozen span prefixes first.
    fixture_intake: dict = {}
    for fixture_id, fixture in _RELATIONAL_FIXTURES.items():
        intake = _p2_fixture_intake(fixture["text"], fixture["expected_sha256"],
                                    fixture.get("expected_blob_sha1"), None)
        fixture_intake[fixture_id] = intake
    # R-INT is recorded by the introspection phase; here it is a row.
    rows.append({"phase": "relational", "convention": "R-INT", "case_id": "r-int",
                 "status": api_record.get("status", "unobserved"),
                 "reason": api_record.get("reason"),
                 "established": established,
                 "finding_count": 0, "duration_ns": 0})
    junit_cases.append({"name": "relational2-R-INT-r-int",
                        "status": api_record.get("status", "unobserved"),
                        "reason": api_record.get("reason"), "duration_ns": 0})
    for case in _RELATIONAL_CASES:
        fixture = _RELATIONAL_FIXTURES[case["fixture_id"]]
        source = fixture["text"]
        intake = fixture_intake[case["fixture_id"]]
        if not intake["ok"]:
            for convention in ("R0", "R1", "R2", "R3", "R4"):
                rows.append({"phase": "relational", "convention": convention,
                             "case_id": case["id"], "fixture_id": case["fixture_id"],
                             "relation": case["relation"], "status": "blocked",
                             "reason": "; ".join(intake["problems"]),
                             "fixture_sha256": intake["sha256"], "fixture_bytes": intake["bytes"],
                             "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"relational2-{convention}-{case['id']}",
                                    "status": "blocked", "reason": "; ".join(intake["problems"]),
                                    "duration_ns": 0})
            continue
        # Verify the frozen span prefix for this case's expected span.
        if case["expected_span"] is not None:
            a, b, prefix = case["expected_span"]
            if not span_sha256(source, a, b).startswith(prefix):
                for convention in ("R0", "R1", "R2", "R3", "R4"):
                    rows.append({"phase": "relational", "convention": convention,
                                 "case_id": case["id"], "fixture_id": case["fixture_id"],
                                 "relation": case["relation"], "status": "blocked",
                                 "reason": "frozen-span-prefix-mismatch",
                                 "fixture_sha256": intake["sha256"], "finding_count": 0, "duration_ns": 0})
                    junit_cases.append({"name": f"relational2-{convention}-{case['id']}",
                                        "status": "blocked", "reason": "frozen-span-prefix-mismatch",
                                        "duration_ns": 0})
                continue
        if blocked_reason is not None or past_deadline():
            status = "blocked" if blocked_reason is not None else "unobserved"
            reason = blocked_reason or "deadline-exceeded"
            for convention in ("R0", "R1", "R2", "R3", "R4"):
                rows.append({"phase": "relational", "convention": convention,
                             "case_id": case["id"], "fixture_id": case["fixture_id"],
                             "relation": case["relation"], "status": status, "reason": reason,
                             "fixture_sha256": intake["sha256"], "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"relational2-{convention}-{case['id']}",
                                    "status": status, "reason": reason, "duration_ns": 0})
            continue
        # Parse once per case; each convention attempts independently.
        engine.set_ledger_context("relational", case["id"])
        try:
            root = engine.parse(source, "python")
        except Exception as exc:  # noqa: BLE001
            for convention in ("R0", "R1", "R2", "R3", "R4"):
                rows.append({"phase": "relational", "convention": convention,
                             "case_id": case["id"], "fixture_id": case["fixture_id"],
                             "relation": case["relation"], "status": "blocked",
                             "reason": f"parse failed: {type(exc).__name__}",
                             "exception_repr": repr(exc), "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"relational2-{convention}-{case['id']}",
                                    "status": "blocked", "reason": f"parse failed: {type(exc).__name__}",
                                    "duration_ns": 0})
            continue
        # R0: native rule, unpacked keyword convention (find_all(**rule)).
        # The baseline form find_all(rule={...}) is not a calling
        # convention of this API: `rule` is not a parameter (the
        # signature is find_all(config=None, **rule)) and the engine
        # rejects it with "unknown field `rule` ...". That verbatim
        # rejection is pinned in the Workstream B test evidence; here
        # the rule is passed the way the pinned API accepts it.
        # Relations with no single native rule (precedes/follows,
        # guarded-operation) are recorded unsupported/unobserved with
        # the demonstrated reason, never faked through a derivation.
        t0 = time.perf_counter_ns()
        relation_key = case["relation"]
        rule, native_reason = _p2_relational_native_rule(case)
        if rule is None:
            r0_row = {"phase": "relational", "convention": "R0", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": "unobserved" if relation_key == "guarded-operation" else "unsupported",
                      "reason": native_reason, "exception_repr": None,
                      "findings": [], "finding_count": 0, "frozen_check": None,
                      "fixture_sha256": intake["sha256"],
                      "fixture_bytes": intake["bytes"],
                      "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
        else:
            attempt = _p2_native_rule_attempt(engine, root, source, rule=rule, case_id=case["id"])
            if attempt["status"] == "observed-pass":
                check = _p2_relational_frozen_check(case, attempt["findings"])
                status = check["frozen_check"]
            else:
                status = attempt["status"]
                check = None
            r0_row = {"phase": "relational", "convention": "R0", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": status, "reason": attempt.get("reason"),
                      "exception_repr": attempt.get("exception_repr"),
                      "findings": attempt["findings"], "finding_count": attempt["finding_count"],
                      "frozen_check": check, "fixture_sha256": intake["sha256"],
                      "fixture_bytes": intake["bytes"],
                      "duration_ns": time.perf_counter_ns() - t0,
                      "invocations": attempt["invocations"]}
        rows.append(r0_row)
        junit_cases.append({"name": f"relational2-R0-{case['id']}", "status": r0_row["status"],
                            "reason": r0_row.get("reason"), "duration_ns": r0_row.get("duration_ns", 0)})
        # R1: the config envelope (find_all(config={"rule": {...}})).
        # config= and the R0 unpacked form are NOT interchangeable: they
        # are two envelopes for one contract. config= expects a Config
        # dict whose `rule` field holds the rule; the baseline R1 call
        # passed the rule's fields at the top level of config, so the
        # engine rejected it with "missing field `rule`". With the rule
        # wrapped correctly, R1 returns exactly the R0 findings: the
        # two conventions implement the same contract, differing only
        # in envelope. Relations with no native rule stay unsupported
        # here with the same demonstrated reason as R0.
        t0 = time.perf_counter_ns()
        alt_kwarg = established.get("alt_find_all_kwarg")
        classes = established.get("rule_config_classes") or []
        if rule is None:
            r1_row = {"phase": "relational", "convention": "R1", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": "unsupported", "reason": native_reason,
                      "exception_repr": None, "findings": [], "finding_count": 0,
                      "frozen_check": None, "fixture_sha256": intake["sha256"],
                      "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
        elif not alt_kwarg and not classes:
            r1_row = {"phase": "relational", "convention": "R1", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": "unobserved",
                      "reason": "no alternate convention discovered by introspection",
                      "fixture_sha256": intake["sha256"], "finding_count": 0,
                      "duration_ns": time.perf_counter_ns() - t0}
        elif alt_kwarg == "config":
            r1_attempt = _p2_native_rule_attempt(
                engine, root, source, config={"rule": rule}, case_id=case["id"])
            if r1_attempt["status"] == "observed-pass":
                check = _p2_relational_frozen_check(case, r1_attempt["findings"])
                r1_status = check["frozen_check"]
            else:
                r1_status = r1_attempt["status"]
                check = None
            r1_row = {"phase": "relational", "convention": "R1", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": r1_status, "reason": r1_attempt.get("reason"),
                      "exception_repr": r1_attempt.get("exception_repr"),
                      "findings": r1_attempt.get("findings", []),
                      "finding_count": r1_attempt.get("finding_count", 0),
                      "frozen_check": check, "fixture_sha256": intake["sha256"],
                      "duration_ns": time.perf_counter_ns() - t0,
                      "invocations": r1_attempt.get("invocations", 0)}
        else:
            r1_row = {"phase": "relational", "convention": "R1", "case_id": case["id"],
                      "fixture_id": case["fixture_id"], "relation": relation_key,
                      "status": "unobserved",
                      "reason": "rule/config class discovered but no constructor convention established by introspection; not attempted",
                      "fixture_sha256": intake["sha256"], "finding_count": 0,
                      "duration_ns": time.perf_counter_ns() - t0}
        rows.append(r1_row)
        junit_cases.append({"name": f"relational2-R1-{case['id']}", "status": r1_row["status"],
                            "reason": r1_row.get("reason"), "duration_ns": r1_row.get("duration_ns", 0)})
        # R2: evidenced-API derivation.
        r2 = _p2_derivation_relation(engine, root, source, case, established, {})
        r2_row = {"phase": "relational", "convention": "R2", "case_id": case["id"],
                  "fixture_id": case["fixture_id"], "relation": relation_key,
                  "status": r2["status"], "reason": r2.get("reason"),
                  "exception_repr": r2.get("exception_repr"), "findings": r2["findings"],
                  "finding_count": len(r2["findings"]), "frozen_check": r2.get("frozen_check"),
                  "fixture_sha256": intake["sha256"], "duration_ns": r2["duration_ns"],
                  "invocations": r2.get("invocations", 0), "derivation": "harness-derived"}
        rows.append(r2_row)
        junit_cases.append({"name": f"relational2-R2-{case['id']}", "status": r2_row["status"],
                            "reason": r2_row.get("reason"), "duration_ns": r2_row.get("duration_ns", 0)})
        # R3: kind-based derivation.
        r3 = _p2_kind_derivation_relation(engine, root, source, case, established)
        r3_row = {"phase": "relational", "convention": "R3", "case_id": case["id"],
                  "fixture_id": case["fixture_id"], "relation": relation_key,
                  "status": r3["status"], "reason": r3.get("reason"),
                  "exception_repr": r3.get("exception_repr"), "findings": r3["findings"],
                  "finding_count": len(r3["findings"]), "frozen_check": r3.get("frozen_check"),
                  "fixture_sha256": intake["sha256"], "duration_ns": r3["duration_ns"],
                  "invocations": r3.get("invocations", 0), "derivation": "harness-derived-kind-based"}
        rows.append(r3_row)
        junit_cases.append({"name": f"relational2-R3-{case['id']}", "status": r3_row["status"],
                            "reason": r3_row.get("reason"), "duration_ns": r3_row.get("duration_ns", 0)})
        # R4: node-traversal derivation, only via an established accessor.
        r4 = _p2_traversal_relation(engine, root, source, case, established)
        r4_row = {"phase": "relational", "convention": "R4", "case_id": case["id"],
                  "fixture_id": case["fixture_id"], "relation": relation_key,
                  "status": r4["status"], "reason": r4.get("reason"),
                  "exception_repr": r4.get("exception_repr"), "findings": r4["findings"],
                  "finding_count": len(r4["findings"]), "frozen_check": r4.get("frozen_check"),
                  "fixture_sha256": intake["sha256"], "duration_ns": r4["duration_ns"],
                  "invocations": r4.get("invocations", 0), "derivation": "node-traversal"}
        rows.append(r4_row)
        junit_cases.append({"name": f"relational2-R4-{case['id']}", "status": r4_row["status"],
                            "reason": r4_row.get("reason"), "duration_ns": r4_row.get("duration_ns", 0)})
        # Nesting check (DESIGN-SPEC 3.4) is recorded in the defect phase
        # on fixture B-P; see phase2_defect.
        # Verification registry: engine findings from R0/R1/R2/R3 rows.
        for row in (r0_row, r1_row, r2_row, r3_row, r4_row):
            for finding in row.get("findings", []):
                verification_findings.append({
                    "verification_case_id": f"relational-{case['id']}",
                    "fixture_id": case["fixture_id"], "source_text": source,
                    "source_kind": "fixture", "convention": row["convention"],
                    "rule": f"relational-{case['relation']}", "finding": finding,
                    "fixture_sha256": intake["sha256"]})
    # Nesting supplementary record (DESIGN-SPEC 3.4): containment vs
    # direct-body on B-P, evaluated by the defect phase derivation and
    # cross-referenced here by id only (no duplicate execution).
    durations["relational_ns"] = time.perf_counter_ns() - t_all
    return rows, junit_cases, durations, verification_findings


# --- R4 traversal derivation (DESIGN-SPEC 3.2 R4) --------------------------

def _p2_node_span_dict(source: str, node) -> dict | None:
    try:
        s_line, e_line, s_col, e_col, text = node_span(source, node)
    except ValueError:
        return None
    text, truncated = bounded_text(text)
    return {"line_start": s_line, "line_end": e_line, "start_column": s_col,
            "end_column": e_col, "span_sha256": span_sha256(source, s_line, e_line),
            "matched_text": text, "matched_text_truncated": truncated}


def _p2_ancestors(node, parent_accessor: str, children_accessor: str | None,
                  limit: int = 20) -> list:
    chain: list = []
    current = node
    for _ in range(limit):
        try:
            value = getattr(current, parent_accessor)
            value = value() if callable(value) else value
        except Exception:  # noqa: BLE001
            break
        if value is None:
            break
        chain.append(value)
        current = value
    return chain


def _p2_span_chain(source: str, node, parent_accessor: str,
                   kind_accessor: str | None) -> list[dict]:
    """Ancestor chain as span dicts, self-first, each with its kind.

    Internal to R4 ordering/guard reasoning only; chain dicts are never
    emitted as findings. The kind (when established) disambiguates
    same-span ancestors of different kinds (e.g. assignment vs
    expression_statement on one line)."""
    chain: list[dict] = []
    current = node
    for _ in range(21):
        span = _p2_node_span_dict(source, current)
        if span is None:
            break
        kind = None
        if kind_accessor:
            try:
                value = getattr(current, kind_accessor)
                value = value() if callable(value) else value
                kind = value if isinstance(value, str) and value else None
            except Exception:  # noqa: BLE001
                kind = None
        chain.append({**span, "kind": kind})
        try:
            value = getattr(current, parent_accessor)
            value = value() if callable(value) else value
        except Exception:  # noqa: BLE001
            break
        if value is None:
            break
        current = value
    return chain


def _p2_chain_key(span: dict) -> tuple:
    return (span["line_start"], span["line_end"], span["start_column"],
            span["end_column"], span.get("kind"))


def _p2_traversal_relation(engine, root, source: str, case: dict,
                           established: dict) -> dict:
    """R4: traverse from a found node via established parent/children
    accessors only. No line-number approximation. Returns a row dict.

    Ordering (precedes/follows) is lowest-common-ancestor ordering:
    walk both ancestor chains to their first shared node, then compare
    the child subtrees of that node containing each node. The baseline
    compared only immediate-parent siblings, so calls in different
    statements (whose immediate parents differ) never matched. A node
    that is itself an ancestor of the other yields no ordering claim.
    Guarded-operation requires a SHARED enclosing def node (an outer
    pattern finding), not merely any shared ancestor: the module root
    is an ancestor of every node, so "any shared ancestor" made every
    cross-function guard look controlling (G-N)."""
    t0 = time.perf_counter_ns()
    parent_accessor = established.get("parent_accessor")
    children_accessor = established.get("children_accessor")
    kind_accessor = established.get("kind_accessor")
    if not parent_accessor:
        return {"status": "unobserved",
                "reason": "no parent/children accessor established",
                "findings": [], "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
    try:
        inner_nodes = list(root.find_all(pattern=case["inner_pattern"]))
    except Exception as exc:  # noqa: BLE001
        engine.record_invocation(operation="traversal_relation",
                                 native_operation="root.find_all(pattern)",
                                 detail="inner", phase="relational", case_id=case["id"],
                                 outcome="rejected", contribution=0)
        return {"status": "unsupported", "reason": f"pattern search rejected: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
    engine.record_invocation(operation="traversal_relation",
                             native_operation="root.find_all(pattern)",
                             detail="inner", phase="relational", case_id=case["id"])
    try:
        outer_nodes = list(root.find_all(pattern=case["outer_pattern"]))
    except Exception as exc:  # noqa: BLE001
        engine.record_invocation(operation="traversal_relation",
                                 native_operation="root.find_all(pattern)",
                                 detail="outer", phase="relational", case_id=case["id"],
                                 outcome="rejected", contribution=0)
        return {"status": "unsupported", "reason": f"pattern search rejected: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 0}
    engine.record_invocation(operation="traversal_relation",
                             native_operation="root.find_all(pattern)",
                             detail="outer", phase="relational", case_id=case["id"])
    outer_spans = []
    for node in outer_nodes:
        span = _p2_node_span_dict(source, node)
        if span:
            outer_spans.append(span)
    # Named-enclosure filter, as in the R2 derivation: only def findings
    # bearing the case's outer_name count as the outer node (R-N1).
    outer_spans = _p2_filter_outer_by_name(outer_spans, case.get("outer_name"))
    outer_span_keys = {(o["line_start"], o["line_end"], o["span_sha256"])
                       for o in outer_spans}
    relation = case["relation"]
    derived: list[dict] = []
    try:
        if relation in ("inside", "has"):
            for inner in inner_nodes:
                inner_span = _p2_node_span_dict(source, inner)
                if inner_span is None:
                    continue
                ancestor_spans = []
                for ancestor in _p2_ancestors(inner, parent_accessor, children_accessor):
                    span = _p2_node_span_dict(source, ancestor)
                    if span:
                        ancestor_spans.append(span)
                if relation == "inside":
                    if any((a["line_start"], a["line_end"], a["span_sha256"]) == (o["line_start"], o["line_end"], o["span_sha256"]) for a in ancestor_spans for o in outer_spans):
                        derived.append(inner_span)
                else:
                    for outer_span in outer_spans:
                        if any((a["line_start"], a["line_end"], a["span_sha256"]) == (outer_span["line_start"], outer_span["line_end"], outer_span["span_sha256"]) for a in ancestor_spans):
                            derived.append(outer_span)
                            break
        elif relation in ("precedes", "follows"):
            # Lowest-common-ancestor ordering over parent chains. No
            # children-accessor requirement: ordering is a property of
            # the ancestor chains, not of one parent's child list.
            for inner in inner_nodes:
                inner_span = _p2_node_span_dict(source, inner)
                if inner_span is None:
                    continue
                inner_chain = _p2_span_chain(source, inner, parent_accessor, kind_accessor)
                matched = False
                for outer in outer_nodes:
                    outer_span = _p2_node_span_dict(source, outer)
                    if outer_span is None:
                        continue
                    outer_chain = _p2_span_chain(source, outer, parent_accessor, kind_accessor)
                    outer_keys = {_p2_chain_key(s) for s in outer_chain}
                    lca_index = next(
                        (i for i, s in enumerate(inner_chain)
                         if _p2_chain_key(s) in outer_keys), None)
                    if lca_index is None or lca_index == 0:
                        continue  # no shared ancestor, or ancestor relation
                    child_inner = inner_chain[lca_index - 1]
                    outer_lca_index = next(
                        (i for i, s in enumerate(outer_chain)
                         if _p2_chain_key(s) == _p2_chain_key(inner_chain[lca_index])), None)
                    if outer_lca_index is None or outer_lca_index == 0:
                        continue
                    child_outer = outer_chain[outer_lca_index - 1]
                    if relation == "precedes" and _p2_ends_before(child_inner, child_outer):
                        matched = True
                    if relation == "follows" and _p2_ends_before(child_outer, child_inner):
                        matched = True
                    if matched:
                        break
                if matched:
                    derived.append(inner_span)
        elif relation == "guarded-operation":
            try:
                guard_nodes = list(root.find_all(pattern=case["guard_pattern"]))
                engine.record_invocation(operation="traversal_relation",
                                         native_operation="root.find_all(pattern)",
                                         detail="guard", phase="relational", case_id=case["id"])
            except Exception as exc:  # noqa: BLE001
                engine.record_invocation(operation="traversal_relation",
                                         native_operation="root.find_all(pattern)",
                                         detail="guard", phase="relational", case_id=case["id"],
                                         outcome="rejected", contribution=0)
                return {"status": "unsupported", "reason": f"guard pattern rejected: {type(exc).__name__}",
                        "exception_repr": repr(exc), "findings": [],
                        "duration_ns": time.perf_counter_ns() - t0, "invocations": 2}
            for inner in inner_nodes:
                inner_span = _p2_node_span_dict(source, inner)
                if inner_span is None:
                    continue
                inner_ancestors = _p2_ancestors(inner, parent_accessor, children_accessor)
                inner_spans = [s for s in (_p2_node_span_dict(source, a) for a in inner_ancestors) if s]
                # Same enclosing def only: intersect each side's ancestor
                # spans with the outer (def) spans. Any-shared-ancestor
                # is wrong here because the module root is shared by all.
                inner_defs = {(s["line_start"], s["line_end"], s["span_sha256"])
                              for s in inner_spans} & outer_span_keys
                for guard in guard_nodes:
                    guard_span = _p2_node_span_dict(source, guard)
                    if guard_span is None:
                        continue
                    guard_ancestors = _p2_ancestors(guard, parent_accessor, children_accessor)
                    guard_spans = [s for s in (_p2_node_span_dict(source, a) for a in guard_ancestors) if s]
                    guard_defs = {(s["line_start"], s["line_end"], s["span_sha256"])
                                  for s in guard_spans} & outer_span_keys
                    shared_def = bool(inner_defs & guard_defs)
                    if shared_def and _p2_ends_before(guard_span, inner_span):
                        derived.append({**inner_span, "guard_span": guard_span})
                        break
        else:
            return {"status": "unobserved", "reason": f"unknown relation: {relation}",
                    "findings": [], "duration_ns": time.perf_counter_ns() - t0, "invocations": 2}
    except Exception as exc:  # noqa: BLE001
        return {"status": "unsupported", "reason": f"traversal failed: {type(exc).__name__}",
                "exception_repr": repr(exc), "findings": [],
                "duration_ns": time.perf_counter_ns() - t0, "invocations": 2}
    check = _p2_relational_frozen_check(case, derived)
    if relation == "guarded-operation" and case["expected_count"] == 1 and derived:
        guard_span = derived[0].get("guard_span") or {}
        expected_guard = case.get("expected_guard_span")
        if expected_guard and (guard_span.get("line_start"), guard_span.get("line_end")) != (expected_guard[0], expected_guard[1]):
            check["frozen_check"] = "observed-fail"
            check["guard_span_mismatch"] = True
    return {"status": check["frozen_check"], "reason": None, "findings": derived,
            "frozen_check": check, "duration_ns": time.perf_counter_ns() - t0,
            "invocations": 2, "derivation": "node-traversal"}


# --- Phase (c): defect probes (DESIGN-SPEC 4) ------------------------------

def _p2_defect_kind_nodes(engine, root, source: str, established: dict, *, decorated: bool = False) -> dict:
    """Kind enumeration for def/call kinds established by introspection.
    Returns {kind_label: [span dicts]}; empty when kinds unestablished."""
    result: dict = {}
    for label, pattern_key in (("def", "def"), ("call", "call")):
        kind = established.get("kind_by_pattern", {}).get(pattern_key)
        if not kind:
            continue
        inspect_node = _p2_c_parent_evidence if decorated and label == "def" else None
        attempt = _p2_attempt_find(engine, root, source, kind=kind, inspect_node=inspect_node)
        result[label] = {"kind": kind, "attempt": attempt, "spans": attempt["findings"]}
    if decorated:
        kind = "decorated_definition"
        attempt = _p2_attempt_find(engine, root, source, kind=kind, inspect_node=_p2_c_node_evidence)
        result["decorated"] = {"kind": kind, "attempt": attempt, "spans": attempt["findings"]}
    return result


def _p2_c_span(source: str, node) -> dict:
    """Read an exact source slice from a required native range (no fallback)."""
    position = node.range()
    lines = source.encode("utf-8").splitlines(keepends=True)
    start, end = position.start, position.end
    if not (0 <= start.line <= end.line < len(lines)):
        raise ValueError("decorated span outside source")
    if not (0 <= start.column <= len(lines[start.line]) and
            0 <= end.column <= len(lines[end.line])):
        raise ValueError("decorated span column outside source")
    start_offset = sum(map(len, lines[:start.line])) + start.column
    end_offset = sum(map(len, lines[:end.line])) + end.column
    raw = source.encode("utf-8")[start_offset:end_offset]
    if not raw or raw != node.text().encode("utf-8"):
        raise ValueError("decorated native text/range mismatch")
    return {"line_start": start.line + 1, "line_end": end.line + int(end.column != 0),
            "start_column": start.column, "end_column": end.column,
            "span_sha256": span_sha256(source, start.line + 1, end.line + int(end.column != 0)),
            "node_sha256": sha256_bytes(raw)}


def _p2_c_node_evidence(source: str, wrapper) -> dict:
    """Attribute native decorated_definition children to this wrapper only."""
    try:
        if wrapper is None or wrapper.kind() != "decorated_definition":
            raise ValueError("decorated_definition not observed")
        children = wrapper.children()
        defs = [child for child in children if child.kind() == "function_definition"]
        decorators = [child for child in children if child.kind() == "decorator"]
        if len(defs) != 1 or not decorators:
            raise ValueError("decorated definition lacks unique function or decorator")
        function = _p2_c_span(source, defs[0])
        citation = _p2_c_span(source, wrapper)
        decorator_spans = [_p2_c_span(source, child) for child in decorators]
        names = [_p2_c_span(source, child) for decorator in decorators
                 for child in decorator.children() if child.kind() == "identifier"]
        if (not _p2_contains(citation, function) or
                not all(_p2_contains(citation, span) and _p2_ends_before(span, function)
                        for span in decorator_spans) or
                (citation["line_start"], citation["start_column"]) !=
                (decorator_spans[0]["line_start"], decorator_spans[0]["start_column"]) or
                (citation["line_end"], citation["end_column"]) !=
                (function["line_end"], function["end_column"])):
            raise ValueError("decorated definition ranges disagree")
        symbol = defs[0].field("name")
        _p2_c_span(source, symbol)
        return {"symbol": symbol.text(), "citation": citation, "function": function,
                "decorators": decorator_spans, "decorator_names": names}
    except (AttributeError, IndexError, RuntimeError, TypeError, ValueError) as exc:
        return {"error": type(exc).__name__}


def _p2_c_parent_evidence(source: str, function) -> dict:
    """Derive a citation via the bare function node's direct parent."""
    try:
        evidence = _p2_c_node_evidence(source, function.parent())
        if "error" not in evidence and _p2_c_span(source, function) != evidence["function"]:
            raise ValueError("parent's function does not match the observed function")
        return evidence
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        return {"error": type(exc).__name__}


def _p2_c_frozen_check(frozen: dict, findings: list[dict], changed: dict) -> dict:
    """Check both source sides; a bare def, unrelated wrapper, or empty side cannot pass."""
    facts = {side: [f["decorated_evidence"] for f in findings if f["side"] == side and
                    (f.get("decorated_evidence") or {}).get("symbol") == frozen["symbol"]]
             for side in ("before", "after")}
    if any(len(side) != 1 for side in facts.values()):
        return {"passed": False, "reason": "missing or ambiguous native decorated evidence",
                "observations": {k: len(v) for k, v in facts.items()}}
    before, after = facts["before"][0], facts["after"][0]
    citations = [before["citation"], after["citation"]]
    expected_span = frozen.get("citation_span")
    expected_name = frozen.get("decorator_name_span")
    name_match = expected_name is None or all(
        len(f["decorator_names"]) == 1 and
        f["decorator_names"][0]["line_start"] == f["decorator_names"][0]["line_end"] == expected_name["line"] and
        f["decorator_names"][0]["start_column"] == expected_name["byte_start"] and
        f["decorator_names"][0]["end_column"] == expected_name["byte_end_excl"]
        for f in (before, after))
    expected_changed_lines = frozen["changed_lines"]
    side_lines = [changed["base"], changed["head"]]
    def covers(span, lines):
        return all(span["line_start"] <= line <= span["line_end"] for line in lines)

    checks = {
        "citation_spans": expected_span is None or all(
            [s["line_start"], s["line_end"]] == expected_span for s in citations),
        "changed_lines": changed["status"] == "observed-pass" and
            all(lines == expected_changed_lines for lines in side_lines),
        "changed_lines_covered": all(
            lines and covers(f["citation"], lines) and all(
                any(covers(span, [line]) for span in [f["function"], *f["decorators"]])
                for line in lines)
            for f, lines in zip((before, after), side_lines)),
        "changed": (before["citation"]["node_sha256"] != after["citation"]["node_sha256"]) == frozen["changed"],
        "decorator_changed": ([d["node_sha256"] for d in before["decorators"]] !=
                              [d["node_sha256"] for d in after["decorators"]]) == frozen["decorator_changed"],
        "decorator_name_span": name_match,
    }
    return {"passed": all(checks.values()), "checks": checks, "citations": citations,
            "decorator_spans": [before["decorators"], after["decorators"]]}


def _p2_defect_derivation(pair: dict, kind_nodes: dict, source_before: str,
                          source_after: str) -> dict:
    """Harness-side containment derivation from kind-enumerated node
    spans (range arithmetic only). Distinguishes containment from
    direct-body ownership (DESIGN-SPEC 3.4/4.3). Never an engine rule."""
    def_spans = (kind_nodes.get("def") or {}).get("spans", [])
    call_spans = (kind_nodes.get("call") or {}).get("spans", [])
    derivation: dict = {"def_spans": def_spans, "call_spans": call_spans,
                        "enclosing_defs_per_call": [], "direct_body_calls": {}}
    for call in call_spans:
        enclosing = [d for d in def_spans if _p2_contains(d, call)]
        enclosing.sort(key=lambda d: (d["line_end"] - d["line_start"], d["line_start"]))
        derivation["enclosing_defs_per_call"].append(
            {"call_span": [call["line_start"], call["line_end"]],
             "call_span_sha256": call["span_sha256"],
             "enclosing_def_spans": [[d["line_start"], d["line_end"]] for d in enclosing],
             "innermost_enclosing_def_span": [enclosing[0]["line_start"], enclosing[0]["line_end"]] if enclosing else None})
    for def_span in def_spans:
        key = f"{def_span['line_start']}-{def_span['line_end']}"
        direct = []
        for call in call_spans:
            if not _p2_contains(def_span, call):
                continue
            nested = [d for d in def_spans
                      if d is not def_span and _p2_contains(def_span, d) and _p2_contains(d, call)]
            if not nested:
                direct.append(call)
        derivation["direct_body_calls"][key] = direct
    return derivation


def _p2_ast_lineno_check() -> dict:
    """DESIGN-SPEC 10.5 resolution: stdlib-ast check on fixture C-P
    (harness-side, no analyzer). Records lineno semantics for a
    decorated FunctionDef; asserts nothing in advance."""
    fixture = next(p for p in _DEFECT_PAIRS if p["id"] == "C-P")
    record: dict = {"phase": "defect", "check": "ast-lineno-check",
                    "fixture_id": "C-P", "status": "observed-pass", "sides": {}}
    for side in ("before", "after"):
        try:
            tree = ast.parse(fixture[side])
            functions = []
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    functions.append({
                        "name": node.name, "lineno": node.lineno,
                        "end_lineno": node.end_lineno, "col_offset": node.col_offset,
                        "end_col_offset": node.end_col_offset,
                        "decorators": [{"lineno": d.lineno, "end_lineno": d.end_lineno,
                                        "col_offset": d.col_offset,
                                        "end_col_offset": d.end_col_offset} for d in node.decorator_list]})
            record["sides"][side] = {"functions": functions}
        except Exception as exc:  # noqa: BLE001
            record["sides"][side] = {"error": repr(exc)}
            record["status"] = "unsupported"
    return record


def phase2_defect(engine, blocked_reason, past_deadline,
                  established: dict) -> tuple[list[dict], list[dict], dict, list[dict]]:
    """Defect probes A/B/C (DESIGN-SPEC 4). Conventions per pair:
    pattern, kind, containment-derivation. Frozen facts are DATA
    transcribed from sections 4.2-4.4; span digests and changed_lines
    are recomputed from fixture bytes. Also records the DESIGN-SPEC
    3.4 nesting check on B-P and the 10.5 lineno check on C-P."""
    rows: list[dict] = []
    junit_cases: list[dict] = []
    durations: dict = {}
    verification_findings: list[dict] = []
    t_all = time.perf_counter_ns()
    lineno_record = _p2_ast_lineno_check()
    rows.append({**lineno_record, "convention": "ast-lineno-check"})
    junit_cases.append({"name": "defect-c-lineno-check", "status": lineno_record["status"],
                        "reason": None, "duration_ns": 0})
    for pair in _DEFECT_PAIRS:
        intake_before = _p2_fixture_intake(
            pair["before"], pair["expected_sha256_before"], pair.get("expected_blob_sha1_before"),
            pair.get("expected_span_prefixes_before") or {})
        intake_after = _p2_fixture_intake(
            pair["after"], pair["expected_sha256_after"], pair.get("expected_blob_sha1_after"),
            pair.get("expected_span_prefixes_after") or {})
        intake_ok = intake_before["ok"] and intake_after["ok"]
        intake_problems = intake_before["problems"] + intake_after["problems"]
        changed = changed_lines(pair["before"], pair["after"])
        changed_set = {"base": changed["base_changed_lines"], "head": changed["head_changed_lines"],
                       "hunks": changed["hunks"], "status": changed["status"]}
        if not intake_ok or blocked_reason is not None:
            status = "blocked"
            reason = "; ".join(intake_problems) if not intake_ok else blocked_reason
            for convention in ("pattern", "kind", "derivation"):
                rows.append({"phase": "defect", "convention": convention, "pair_id": pair["id"],
                             "family": pair["family"], "status": status, "reason": reason,
                             "frozen": pair["frozen"], "changed_lines": changed_set,
                             "fixture_sha256_before": intake_before["sha256"],
                             "fixture_sha256_after": intake_after["sha256"],
                             "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"defect-{pair['id']}-{convention}",
                                    "status": status, "reason": reason, "duration_ns": 0})
            continue
        if past_deadline():
            for convention in ("pattern", "kind", "derivation"):
                rows.append({"phase": "defect", "convention": convention, "pair_id": pair["id"],
                             "family": pair["family"], "status": "unobserved",
                             "reason": "deadline-exceeded", "frozen": pair["frozen"],
                             "changed_lines": changed_set, "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"defect-{pair['id']}-{convention}",
                                    "status": "unobserved", "reason": "deadline-exceeded", "duration_ns": 0})
            continue
        # --- pattern convention: try-list of pattern candidates per family.
        t0 = time.perf_counter_ns()
        pattern_attempts: list[dict] = []
        pattern_findings: list[dict] = []
        for side, source in (("before", pair["before"]), ("after", pair["after"])):
            engine.set_ledger_context("defect", f"{pair['id']}:{side}:pattern")
            try:
                root = engine.parse(source, "python")
            except Exception as exc:  # noqa: BLE001
                pattern_attempts.append({"side": side, "status": "blocked",
                                         "reason": f"parse failed: {type(exc).__name__}",
                                         "exception_repr": repr(exc)})
                continue
            candidates: list[tuple[str, str]] = []
            if pair["family"] in ("A", "C"):
                candidates.append(("def-pattern", "def display_label():\n    $$$BODY"))
            if pair["family"] == "B":
                candidates.append(("call-pretty", "pretty()"))
                candidates.append(("call-plain", "plain()"))
            if pair["family"] == "C":
                candidates.append(("decorator-pattern", "@$DECORATOR\ndef display_label():\n    $$$BODY"))
            for candidate_id, pattern in candidates:
                inspect_node = _p2_c_node_evidence if candidate_id == "decorator-pattern" else None
                attempt = _p2_attempt_find(engine, root, source, pattern=pattern, inspect_node=inspect_node)
                attempt["candidate_id"] = candidate_id
                attempt["side"] = side
                pattern_attempts.append(attempt)
                for finding in attempt["findings"]:
                    pattern_findings.append({**finding, "side": side, "candidate_id": candidate_id})
                    verification_findings.append({
                        "verification_case_id": f"defect-{pair['id']}",
                        "fixture_id": pair["id"], "source_text": source,
                        "source_kind": "fixture", "convention": "pattern",
                        "rule": f"defect-{pair['family']}-{candidate_id}",
                        "finding": finding, "fixture_sha256": intake_before["sha256"] if side == "before" else intake_after["sha256"]})
        # Span check per family from pattern findings.
        frozen = pair["frozen"]
        span_check: dict = {"applicable": True}
        if pair["family"] == "A":
            citation = frozen["citation_span"]
            def_spans = {(f["line_start"], f["line_end"]) for f in pattern_findings if f["candidate_id"] == "def-pattern"}
            span_check["def_span_present_both_sides"] = all(
                any(f["side"] == side and (f["line_start"], f["line_end"]) == tuple(citation) for f in pattern_findings if f["candidate_id"] == "def-pattern")
                for side in ("before", "after"))
            span_check["passed"] = span_check["def_span_present_both_sides"]
        elif pair["family"] == "B":
            span_check["call_line_present"] = all(
                any(f["side"] == side and f["line_start"] == frozen["call_line"] for f in pattern_findings)
                for side in ("before", "after"))
            span_check["passed"] = span_check["call_line_present"]
        elif pair["family"] == "C":
            # Keep bare definition matches as diagnostic observations, not citations.
            span_check.update(_p2_c_frozen_check(frozen, pattern_findings, changed_set))
        pattern_status = "observed-pass" if span_check.get("passed") else (
            "unsupported" if pattern_attempts and all(a["status"] != "observed-pass" for a in pattern_attempts) else "observed-fail")
        # Diff-attribution check for family C (DESIGN-SPEC 4.4, mandatory).
        attribution = span_check if pair["family"] == "C" else None
        rows.append({"phase": "defect", "convention": "pattern", "pair_id": pair["id"],
                     "family": pair["family"], "status": pattern_status,
                     "reason": None if pattern_status == "observed-pass" else "frozen span/attribution check failed; see span_check/attribution",
                     "attempts": pattern_attempts, "findings": pattern_findings,
                     "finding_count": len(pattern_findings), "span_check": span_check,
                     "diff_attribution": attribution, "frozen": frozen,
                     "changed_lines": changed_set,
                     "fixture_sha256_before": intake_before["sha256"],
                     "fixture_sha256_after": intake_after["sha256"],
                     "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"defect-{pair['id']}-pattern", "status": pattern_status,
                            "reason": rows[-1].get("reason"), "duration_ns": rows[-1]["duration_ns"]})
        # --- kind convention.
        t0 = time.perf_counter_ns()
        kind_records: dict = {}
        kind_status = "unobserved"
        kind_reason = "no function-definition/call kind strings established by introspection"
        for side, source in (("before", pair["before"]), ("after", pair["after"])):
            engine.set_ledger_context("defect", f"{pair['id']}:{side}:kind")
            try:
                root = engine.parse(source, "python")
                kind_records[side] = _p2_defect_kind_nodes(
                    engine, root, source, established, decorated=pair["family"] == "C")
            except Exception as exc:  # noqa: BLE001
                kind_records[side] = {"error": repr(exc)}
        if any("def" in (kind_records.get(side) or {}) for side in ("before", "after")):
            kind_reason = None
            def_spans_all = []
            for side in ("before", "after"):
                for span in (kind_records[side].get("def") or {}).get("spans", []):
                    def_spans_all.append({**span, "side": side})
            if pair["family"] == "A":
                citation = frozen.get("citation_span")
                kind_status = "observed-pass" if citation and all(
                    any(s["side"] == side and (s["line_start"], s["line_end"]) == tuple(citation) for s in def_spans_all)
                    for side in ("before", "after")) else "observed-fail"
            for side in ("before", "after"):
                for label, record in (kind_records[side] or {}).items():
                    if isinstance(record, dict):
                        for span in record.get("spans", []):
                            verification_findings.append({
                                "verification_case_id": f"defect-{pair['id']}",
                                "fixture_id": pair["id"], "source_text": pair[side],
                                "source_kind": "fixture", "convention": "kind",
                                "rule": f"defect-kind-{label}", "finding": span,
                                "fixture_sha256": intake_before["sha256"] if side == "before" else intake_after["sha256"]})
        if pair["family"] == "B":
            kind_status, kind_reason = _p2_b_kind_call_check(pair, kind_records, changed_set)
        elif pair["family"] == "C":
            kind_facts = [{**span, "side": side} for side, records in kind_records.items()
                          for span in (records.get("decorated") or {}).get("spans", [])]
            c_kind_check = _p2_c_frozen_check(frozen, kind_facts, changed_set)
            c_attempts = [(r.get("decorated") or {}).get("attempt", {}) for r in kind_records.values()]
            if any(a.get("status") == "unsupported" for a in c_attempts):
                kind_status, kind_reason = "unsupported", "native decorated_definition selector rejected"
            else:
                kind_status = "observed-pass" if c_kind_check["passed"] else "observed-fail"
                kind_reason = None if c_kind_check["passed"] else "frozen decorated citation check failed"
        rows.append({"phase": "defect", "convention": "kind", "pair_id": pair["id"],
                     "family": pair["family"], "status": kind_status, "reason": kind_reason,
                     "kind_records": {side: {label: {"kind": rec.get("kind"),
                                                     "status": rec.get("attempt", {}).get("status"),
                                                     "exception_repr": rec.get("attempt", {}).get("exception_repr"),
                                                     "finding_count": rec.get("attempt", {}).get("finding_count", 0),
                                                     "spans": rec.get("spans", [])}
                                             for label, rec in (record or {}).items() if isinstance(rec, dict)}
                                      for side, record in kind_records.items()},
                     "frozen": frozen, "changed_lines": changed_set,
                     "fixture_sha256_before": intake_before["sha256"],
                     "fixture_sha256_after": intake_after["sha256"],
                     **({"fact_check": c_kind_check} if pair["family"] == "C" else {}),
                     "finding_count": 0, "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"defect-{pair['id']}-kind", "status": kind_status,
                            "reason": kind_reason, "duration_ns": rows[-1]["duration_ns"]})
        # --- containment derivation convention.
        t0 = time.perf_counter_ns()
        derivation_status = "unobserved"
        derivation_reason = "no function-definition/call kind strings established by introspection"
        derivation: dict | None = None
        fact_check: dict | None = None
        if any("def" in (kind_records.get(side) or {}) for side in ("before", "after")):
            derivation_reason = None
            derivation = {}
            fact_check = {}
            for side, source in (("before", pair["before"]), ("after", pair["after"])):
                derivation[side] = _p2_defect_derivation(pair, kind_records[side], source, source)
            if pair["family"] == "B":
                # Owner = innermost enclosing def of the call; direct-body
                # from derivation. Name attribution: def spans are
                # identified by line range; the frozen owner is named,
                # so fact_check compares structure: call enclosed by
                # exactly 2 defs (helper + outer) on B-P, 1 on B-N1,
                # and direct-body membership accordingly.
                checks = []
                for side in ("before", "after"):
                    enclosing = derivation[side]["enclosing_defs_per_call"]
                    if pair["id"] == "B-P":
                        checks.append(len(enclosing) == 1 and len(enclosing[0]["enclosing_def_spans"]) == 2)
                        direct_outer = derivation[side]["direct_body_calls"].get("1-4", [])
                        checks.append(len(direct_outer) == 0)
                        direct_helper = derivation[side]["direct_body_calls"].get("2-3", [])
                        checks.append(len(direct_helper) == 1)
                    elif pair["id"] == "B-N1":
                        checks.append(len(enclosing) == 1 and len(enclosing[0]["enclosing_def_spans"]) == 1)
                        direct_outer = derivation[side]["direct_body_calls"].get("1-2", [])
                        checks.append(len(direct_outer) == 1)
                    elif pair["id"] == "B-N2":
                        checks.append(len(enclosing) == 1 and len(enclosing[0]["enclosing_def_spans"]) == 2)
                fact_check["passed"] = all(checks) if checks else False
                derivation_status = "observed-pass" if fact_check["passed"] else "observed-fail"
            elif pair["family"] == "A":
                # Conditional scope: the def node must have an enclosing
                # node beyond itself on A-P/A-N2 (the module-level if),
                # and none on A-N1. Enclosing beyond defs is not
                # established without a full kind inventory, so record
                # the def-span presence and mark the conditional fact
                # as not-asserted by derivation alone.
                fact_check["conditional_asserted_by_derivation"] = False
                fact_check["passed"] = False
                derivation_status = "unobserved"
                derivation_reason = "conditional-scope fact requires an if-statement kind established by introspection; not asserted by derivation"
            elif pair["family"] == "C":
                # This independent derivation starts from bare function nodes and
                # attributes their direct native decorated_definition parents.
                c_parent_facts = [{**span, "side": side} for side, records in kind_records.items()
                                  for span in (records.get("def") or {}).get("spans", [])]
                fact_check = _p2_c_frozen_check(frozen, c_parent_facts, changed_set)
                derivation_status = "observed-pass" if fact_check["passed"] else "observed-fail"
                if not fact_check["passed"]:
                    derivation_reason = "frozen parent-attributed decorated citation check failed"
        rows.append({"phase": "defect", "convention": "derivation", "pair_id": pair["id"],
                     "family": pair["family"], "status": derivation_status,
                     "reason": derivation_reason, "derivation": derivation,
                     "fact_check": fact_check, "frozen": frozen,
                     "changed_lines": changed_set, "derivation_label": "harness-derived",
                     "fixture_sha256_before": intake_before["sha256"],
                     "fixture_sha256_after": intake_after["sha256"],
                     "finding_count": 0, "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"defect-{pair['id']}-derivation", "status": derivation_status,
                            "reason": derivation_reason, "duration_ns": rows[-1]["duration_ns"]})
    durations["defect_ns"] = time.perf_counter_ns() - t_all
    return rows, junit_cases, durations, verification_findings


def _p2_b_kind_call_check(pair: dict, kind_records: dict, changed: dict) -> tuple[str, str | None]:
    """Check native call-kind evidence, not the separate ownership derivation."""
    sides = ("before", "after")
    frozen = pair["frozen"]
    line = frozen["call_line"]
    names = frozen.get("call_names")
    if names is None:
        names = {side: frozen[f"direct_calls_{frozen['call_owner']}_{side}"][0] for side in sides}
    calls = {side: kind_records.get(side, {}).get("call") for side in sides}
    if any(call is None for call in calls.values()):
        return "unobserved", "missing native call-kind evidence"
    for side, call in calls.items():
        if call["attempt"]["status"] != "observed-pass":
            return call["attempt"]["status"], f"{side}: call-kind query did not complete"
    digests = {}
    for side, call in calls.items():
        expected = f"{names[side]}()".encode("utf-8")
        attempt = call["attempt"]
        spans = call["spans"]
        if attempt["finding_count"] != 1 or len(spans) != 1 or attempt.get("truncated"):
            return "observed-fail", f"{side}: expected one fully retained native call-kind span"
        span = spans[0]
        start, end = span["start_column"], span["end_column"]
        source = pair[side]
        source_line = source.splitlines()[line - 1].encode("utf-8")
        digests[side] = span["span_sha256"]
        if ((span["line_start"], span["line_end"]) != (line, line)
                or not 0 <= start < end <= len(source_line)
                or source_line[start:end] != expected
                or span["matched_text"].encode("utf-8") != expected
                or span["matched_text_truncated"] is not False
                or digests[side] != span_sha256(source, line, line)):
            return "observed-fail", f"{side}: call-kind span did not match the frozen call at line {line}"
    if frozen.get("call_changed") is False and (
        digests["before"] != digests["after"]
        or set(changed["base"]) != {frozen["changed_line"]}
        or set(changed["head"]) != {frozen["changed_line"]}
        or line == frozen["changed_line"]
    ):
        return "observed-fail", "frozen unchanged call or changed line not established"
    return "observed-pass", None


# --- Phase (d): YAML convention matrix (DESIGN-SPEC 2.8) -------------------

def _p2_yaml_frozen_check(fixture: dict, side: str, findings: list[dict]) -> dict:
    """Check findings against the frozen span set for one side.
    check_kind 'exact-set': span set must equal the frozen set exactly.
    'abstain' (Y-S2): no finding may assert an on value; any finding
    whose span covers an 'on:' line is a failure. 'pair-digest' cases
    are checked at pair level, not here."""
    expected = fixture.get(f"expected_spans_{side}") or {}
    if fixture["check_kind"] == "abstain":
        return {"frozen_check": "observed-pass" if not findings else "observed-fail",
                "note": "duplicate-key fixture: any asserted on value = fail"}
    if fixture["check_kind"] == "pair-digest":
        return {"frozen_check": "not-applicable",
                "note": "pair-level digest check applies; see pair_check"}
    expected_set = sorted((a, b) for (a, b) in expected)
    found_set = sorted((f["line_start"], f["line_end"]) for f in findings)
    digest_ok = True
    for finding in findings:
        prefix = expected.get((finding["line_start"], finding["line_end"]))
        if prefix is not None and not finding["span_sha256"].startswith(prefix):
            digest_ok = False
    passed = found_set == expected_set and digest_ok
    return {"frozen_check": "observed-pass" if passed else "observed-fail",
            "expected_spans": expected_set, "found_spans": found_set, "digest_ok": digest_ok}


def _p2_yaml_pair_check(fixture: dict, before_findings: list[dict],
                        after_findings: list[dict]) -> dict:
    """Pair-level check for negative fixtures (DESIGN-SPEC 2.4)."""
    pair_check = fixture.get("pair_check")
    if pair_check == "digest-multiset-equal":
        passed = _p2_digest_multiset(before_findings) == _p2_digest_multiset(after_findings)
        return {"pair_check": pair_check, "frozen_check": "observed-pass" if passed else "observed-fail",
                "before_digests": _p2_digest_multiset(before_findings),
                "after_digests": _p2_digest_multiset(after_findings)}
    if pair_check == "permission-digest-stable":
        prefix = fixture.get("permission_span_sha256_prefix")
        before_ok = any(f["span_sha256"].startswith(prefix) for f in before_findings)
        after_ok = any(f["span_sha256"].startswith(prefix) for f in after_findings)
        passed = before_ok and after_ok
        return {"pair_check": pair_check, "frozen_check": "observed-pass" if passed else "observed-fail",
                "permission_digest_present_before": before_ok,
                "permission_digest_present_after": after_ok}
    return {"pair_check": pair_check, "frozen_check": "not-applicable"}


def phase2_yaml(engine, blocked_reason, past_deadline, established: dict,
                yaml_introspection: dict, snapshot_cases: list[dict]) -> tuple[list[dict], list[dict], dict, list[dict]]:
    """Conventions Y0-Y4 in order (DESIGN-SPEC 2.8). Y4 only under the
    section 2.7 criteria; none is met by this harness/workflow (no
    owner-pinned CLI binary/hash is supplied), so Y4 stays unobserved.
    A later convention's success never rewrites an earlier failure."""
    rows: list[dict] = []
    junit_cases: list[dict] = []
    durations: dict = {}
    verification_findings: list[dict] = []
    t_all = time.perf_counter_ns()
    # Units: 12 synthetic fixtures + 3 pinned re-analyses.
    units: list[dict] = []
    for fixture in _YAML_FIXTURES:
        units.append({"unit_id": fixture["id"], "fixture": fixture, "pinned": False})
    pinned_by_key: dict = {}
    for case in snapshot_cases:
        language = case.get("language") or ("yaml" if str(case.get("path", "")).endswith((".yml", ".yaml")) else "python")
        if language == "yaml":
            pinned_by_key[(case.get("pr"), case.get("side"))] = case
    if (4153, "base") in pinned_by_key and (4153, "head") in pinned_by_key:
        units.append({"unit_id": "Y-P1", "pinned": True, "pr": 4153,
                      "before": pinned_by_key[(4153, "base")]["source"],
                      "after": pinned_by_key[(4153, "head")]["source"],
                      "expectation": "Exactly one changed mapping element under top-level key aggregate_paths (line 6, head side); zero trigger/permission/job/step/condition findings on either side; focused_rules unchanged.",
                      "changed_line": 6})
    if (4102, "head") in pinned_by_key:
        units.append({"unit_id": "Y-P2", "pinned": True, "pr": 4102,
                      "before": None, "after": pinned_by_key[(4102, "head")]["source"],
                      "expectation": "Head-side facts only (no base side exists): top-level on contains pull_request; permissions contents: read; jobs premerge_tests and review. No before/after change claim may be made.",
                      "snapshot_case": pinned_by_key[(4102, "head")]})
    if (4154, "head") in pinned_by_key:
        units.append({"unit_id": "Y-P3", "pinned": True, "pr": 4154,
                      "before": None, "after": pinned_by_key[(4154, "head")]["source"],
                      "expectation": "Head-side facts only (no base side exists): trigger pull_request only; permissions contents: read; job root has needs: inventory. No before/after change claim may be made.",
                      "snapshot_case": pinned_by_key[(4154, "head")]})
    for unit in units:
        unit_id = unit["unit_id"]
        # Intake for synthetic fixtures.
        intake_before = intake_after = None
        intake_ok = True
        intake_problems: list[str] = []
        if not unit["pinned"]:
            fixture = unit["fixture"]
            intake_before = _p2_fixture_intake(
                fixture["before"], fixture["expected_sha256_before"],
                fixture.get("expected_blob_sha1_before"),
                fixture.get("expected_spans_before") or {})
            if fixture["after"] is not None:
                intake_after = _p2_fixture_intake(
                    fixture["after"], fixture["expected_sha256_after"], None,
                    fixture.get("expected_spans_after") or {})
            intake_ok = intake_before["ok"] and (intake_after["ok"] if intake_after else True)
            intake_problems = intake_before["problems"] + (intake_after["problems"] if intake_after else [])
        sides: list[tuple[str, str | None]] = []
        if unit["pinned"]:
            sides = [("before", unit.get("before")), ("after", unit.get("after"))]
        else:
            sides = [("before", unit["fixture"]["before"]), ("after", unit["fixture"]["after"])]
        if not intake_ok or blocked_reason is not None:
            status = "blocked"
            reason = "; ".join(intake_problems) if not intake_ok else blocked_reason
            for convention in ("Y0", "Y1", "Y2", "Y3", "Y4"):
                rows.append({"phase": "yaml", "convention": convention, "fixture_id": unit_id,
                             "status": status, "reason": reason, "pinned": unit["pinned"],
                             "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"yaml2-{convention}-{unit_id}",
                                    "status": status, "reason": reason, "duration_ns": 0})
            continue
        if past_deadline():
            for convention in ("Y0", "Y1", "Y2", "Y3", "Y4"):
                rows.append({"phase": "yaml", "convention": convention, "fixture_id": unit_id,
                             "status": "unobserved", "reason": "deadline-exceeded",
                             "pinned": unit["pinned"], "finding_count": 0, "duration_ns": 0})
                junit_cases.append({"name": f"yaml2-{convention}-{unit_id}",
                                    "status": "unobserved", "reason": "deadline-exceeded", "duration_ns": 0})
            continue
        # Parse each side once; conventions attempt independently.
        engine.set_ledger_context("yaml", unit_id)
        roots: dict = {}
        for side, source in sides:
            if source is None:
                continue
            try:
                roots[side] = engine.parse(source, "yaml")
            except Exception as exc:  # noqa: BLE001
                roots[side] = None
        # --- Y0: Phase-1 regression (Python dict patterns on YAML).
        t0 = time.perf_counter_ns()
        y0_attempts: list[dict] = []
        for side, source in sides:
            if source is None or roots.get(side) is None:
                continue
            for rule_id in ("handler-value-error", "handler-exception"):
                attempt = _p2_attempt_find(engine, roots[side], source, pattern=TARGETS[rule_id])
                attempt["side"] = side
                attempt["rule_id"] = rule_id
                y0_attempts.append(attempt)
        y0_runtime_errors = [a for a in y0_attempts if a["status"] == "unsupported"
                             and a.get("exception_repr", "").startswith("RuntimeError")]
        y0_status = "observed-pass" if y0_attempts and len(y0_runtime_errors) == len(y0_attempts) else (
            "unsupported" if y0_attempts and all(a["status"] != "observed-pass" for a in y0_attempts) else "observed-fail")
        rows.append({"phase": "yaml", "convention": "Y0", "fixture_id": unit_id,
                     "status": y0_status,
                     "reason": "Phase-1 regression: Python dict patterns on YAML; expected RuntimeError" if y0_status == "observed-pass" else None,
                     "attempts": y0_attempts, "pinned": unit["pinned"],
                     "finding_count": sum(a["finding_count"] for a in y0_attempts),
                     "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"yaml2-Y0-{unit_id}", "status": y0_status,
                            "reason": rows[-1].get("reason"), "duration_ns": rows[-1]["duration_ns"]})
        # --- Y1: YAML-native string patterns (try-list).
        t0 = time.perf_counter_ns()
        y1_attempts: list[dict] = []
        y1_by_side: dict = {}
        for side, source in sides:
            if source is None or roots.get(side) is None:
                continue
            y1_by_side[side] = []
            for candidate_id, pattern in _YAML_STRING_CANDIDATES:
                attempt = _p2_attempt_find(engine, roots[side], source, pattern=pattern)
                attempt["candidate_id"] = candidate_id
                attempt["side"] = side
                y1_attempts.append(attempt)
                y1_by_side[side].append(attempt)
                for finding in attempt["findings"]:
                    verification_findings.append({
                        "verification_case_id": f"yaml-{unit_id}",
                        "fixture_id": unit_id, "source_text": source,
                        "source_kind": "fixture" if not unit["pinned"] else "snapshot",
                        "convention": "Y1", "rule": f"yaml-Y1-{candidate_id}",
                        "finding": finding,
                        "fixture_sha256": sha256_bytes(source.encode("utf-8"))})
        if unit["pinned"]:
            y1_status, y1_reason = "unobserved", "pinned re-analysis: key-path attribution requires ancestry derivation; raw outcomes recorded, no finding asserted"
            y1_checks = None
            y1_aggregation = "pinned-unobserved"
        elif unit["fixture"]["check_kind"] == "pair-digest":
            pair_checks = {}
            for candidate_id, _pattern in _YAML_STRING_CANDIDATES:
                before_f = [f for a in y1_by_side.get("before", []) if a["candidate_id"] == candidate_id for f in a["findings"]]
                after_f = [f for a in y1_by_side.get("after", []) if a["candidate_id"] == candidate_id for f in a["findings"]]
                pair_checks[candidate_id] = _p2_yaml_pair_check(unit["fixture"], before_f, after_f)
            y1_checks = pair_checks
            # Pair checks are meaningful only for the pair-enumerating
            # candidates: a scoped/empty pattern (e.g. the cron pattern
            # on a permissions fixture) evidences nothing about the
            # pair fact, so requiring ALL try-list candidates to pass
            # the pair check misattributes their silence. Pass iff
            # every enumerator that returned findings passes, and at
            # least one enumerator returned findings.
            enumerator_checks = {}
            for candidate_id in _YAML_Y1_ENUMERATOR_CANDIDATES:
                total = sum(a["finding_count"] for a in y1_attempts
                            if a["candidate_id"] == candidate_id)
                if total > 0:
                    enumerator_checks[candidate_id] = pair_checks[candidate_id]
            y1_aggregation = "enumerator-pair-digest"
            if enumerator_checks and all(c["frozen_check"] == "observed-pass"
                                         for c in enumerator_checks.values()):
                y1_status = "observed-pass"
            elif y1_attempts and all(a["status"] != "observed-pass" for a in y1_attempts):
                y1_status = "unsupported"
            else:
                y1_status = "observed-fail"
            y1_reason = None
        else:
            y1_checks = {}
            for candidate_id, _pattern in _YAML_STRING_CANDIDATES:
                side_checks = {}
                for side in ("before", "after"):
                    attempts = [a for a in y1_by_side.get(side, []) if a["candidate_id"] == candidate_id]
                    findings = [f for a in attempts for f in a["findings"]]
                    if attempts and attempts[0]["status"] != "observed-pass":
                        side_checks[side] = {"frozen_check": "unsupported", "exception_repr": attempts[0].get("exception_repr")}
                    else:
                        side_checks[side] = _p2_yaml_frozen_check(unit["fixture"], side, findings)
                y1_checks[candidate_id] = side_checks
            if unit["fixture"]["check_kind"] == "abstain":
                # Abstain (duplicate key): EVERY executed candidate must
                # pass -- a single irrelevant pattern returning zero
                # findings must not rescue candidates that assert an
                # on-line finding. (Baseline any-pass let empty
                # patterns pass Y-S2 vacuously.)
                executed = [c for c in y1_checks.values()
                            if any(s.get("frozen_check") != "unsupported" for s in c.values())]
                y1_aggregation = "all-abstain"
                y1_status = "observed-pass" if executed and all(
                    all(s.get("frozen_check") == "observed-pass" for s in c.values())
                    for c in executed) else (
                    "unsupported" if y1_attempts and all(a["status"] != "observed-pass" for a in y1_attempts) else "observed-fail")
            else:
                # Exact-set: a candidate counts only if it returned at
                # least one finding across the sides (an all-empty
                # candidate evidences nothing about a non-empty
                # frozen set).
                y1_aggregation = "any-relevant"
                any_pass = False
                for candidate_id, c in y1_checks.items():
                    total = sum(a["finding_count"] for a in y1_attempts
                                if a["candidate_id"] == candidate_id)
                    if total > 0 and all(s.get("frozen_check") == "observed-pass"
                                         for s in c.values()):
                        any_pass = True
                y1_status = "observed-pass" if any_pass else (
                    "unsupported" if y1_attempts and all(a["status"] != "observed-pass" for a in y1_attempts) else "observed-fail")
            y1_reason = None
        rows.append({"phase": "yaml", "convention": "Y1", "fixture_id": unit_id,
                     "status": y1_status, "reason": y1_reason, "attempts": y1_attempts,
                     "checks": y1_checks, "pinned": unit["pinned"],
                     "aggregation": y1_aggregation,
                     "finding_count": sum(a["finding_count"] for a in y1_attempts),
                     "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"yaml2-Y1-{unit_id}", "status": y1_status,
                            "reason": y1_reason, "duration_ns": rows[-1]["duration_ns"]})
        # --- Y2: dict rules with YAML-native selectors (call forms).
        # Baseline defects, both preserved as attempts: (1) the selector
        # came from the PYTHON probe's kinds (":" is not a valid YAML
        # kind matcher -- 'Unexpected token'); (2) the 'rule' form
        # passed the dict as a kwarg literally named 'rule', which the
        # engine rejects ('unknown field `rule`'). Corrected forms use
        # the YAML pair kind as selector and unpack the rule as kwargs
        # / pass it as config. Even corrected, dict rules enumerate
        # pairs but do not attribute key-paths, so the frozen
        # expectation is not reproduced by rules alone: Y2 stays
        # unsupported, with the Y3 derivation recorded as the narrowly
        # scoped alternative. Enumeration success alone is never
        # counted as a pass here.
        t0 = time.perf_counter_ns()
        yaml_kinds = established.get("yaml_discovered_kinds") or []
        y2_attempts: list[dict] = []
        if not yaml_kinds:
            y2_status, y2_reason = "unobserved", "no YAML kind strings established by introspection; Python kinds are not valid YAML selectors"
        else:
            selector = "block_mapping_pair" if "block_mapping_pair" in yaml_kinds else yaml_kinds[0]
            for side, source in sides:
                if source is None or roots.get(side) is None:
                    continue
                context = source[:500]
                # Baseline form 1 (pattern dict, Python-kind selector
                # replaced by the YAML pair kind): executes when the
                # selector is a valid YAML kind.
                attempt = _p2_attempt_find(engine, roots[side], source,
                                           pattern={"selector": selector, "context": context})
                attempt["side"] = side
                attempt["form"] = "pattern-dict"
                attempt["selector"] = selector
                y2_attempts.append(attempt)
                # Baseline form 2 (rule= kwarg): preserved verbatim;
                # the engine rejects the 'rule' field name.
                attempt = _p2_attempt_find(engine, roots[side], source,
                                           rule={"selector": selector, "context": context})
                attempt["side"] = side
                attempt["form"] = "rule-kwarg"
                attempt["selector"] = selector
                y2_attempts.append(attempt)
                # Corrected form A: unpacked kind rule.
                attempt = _p2_yaml_attempt_rule(engine, roots[side], source,
                                                label="kwargs-kind", kind=selector, case_id=unit_id)
                attempt["side"] = side
                attempt["selector"] = selector
                y2_attempts.append(attempt)
                # Corrected form B: unpacked kind+pattern rule.
                attempt = _p2_yaml_attempt_rule(engine, roots[side], source,
                                                label="kwargs-kind-pattern",
                                                kind=selector, pattern="$KEY: $VALUE", case_id=unit_id)
                attempt["side"] = side
                attempt["selector"] = selector
                y2_attempts.append(attempt)
                # Corrected form C: config dict form.
                attempt = _p2_yaml_attempt_rule(engine, roots[side], source,
                                                label="config-dict",
                                                config={"rule": {"kind": selector}}, case_id=unit_id)
                attempt["side"] = side
                attempt["selector"] = selector
                y2_attempts.append(attempt)
            executed = [a for a in y2_attempts if a["status"] == "observed-pass"]
            enumerated = sum(a["finding_count"] for a in executed)
            y2_status = "unsupported"
            y2_reason = (
                "dict-rule forms execute with the YAML-native selector "
                f"{selector!r} ({len(executed)}/{len(y2_attempts)} attempts observed-pass, "
                f"{enumerated} enumerated findings) but selector/context semantics do not "
                "attribute key-paths, so the frozen expectation is not reproduced by "
                "rules alone; key-path attribution requires the Y3 derivation "
                "(kind enumeration + field/ancestors), recorded as the narrowly "
                "scoped alternative")
        rows.append({"phase": "yaml", "convention": "Y2", "fixture_id": unit_id,
                     "status": y2_status, "reason": y2_reason, "attempts": y2_attempts,
                     "pinned": unit["pinned"], "finding_count": sum(a["finding_count"] for a in y2_attempts),
                     "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"yaml2-Y2-{unit_id}", "status": y2_status,
                            "reason": y2_reason, "duration_ns": rows[-1]["duration_ns"]})
        # --- Y3: kind-based + harness-side ancestry (labelled harness-derived).
        # Kind enumeration uses YAML-discovered kinds only. Attribution
        # is the pair-fact derivation (_p2_yaml_pair_facts +
        # _p2_yaml_derivation_check): exhaustive pair enumeration with
        # key-paths from field()/ancestors(), checked against the
        # frozen expectation. Enumeration alone asserts nothing.
        t0 = time.perf_counter_ns()
        y3_records: list[dict] = []
        y3_derivation: dict | None = None
        if not yaml_kinds:
            y3_status, y3_reason = "unobserved", "no YAML kind strings established by introspection; Python kinds are not valid YAML selectors"
        else:
            facts_by_side: dict = {}
            for side, source in sides:
                if source is None or roots.get(side) is None:
                    continue
                spans_by_kind: dict = {}
                for kind in yaml_kinds:
                    attempt = _p2_attempt_find(engine, roots[side], source, kind=kind)
                    spans_by_kind[kind] = attempt
                derivation = _p2_yaml_pair_facts(engine, roots[side], source, established, case_id=unit_id)
                facts_by_side[side] = derivation
                y3_records.append({"side": side, "kinds": {k: {"finding_count": a["finding_count"],
                                                               "status": a["status"],
                                                               "exception_repr": a.get("exception_repr"),
                                                               "spans": a["findings"]} for k, a in spans_by_kind.items()},
                                   "pair_facts": derivation["facts"],
                                   "pair_fact_attempts": derivation["attempts"],
                                   "pair_fact_status": derivation["status"],
                                   "pair_fact_partial": derivation["partial"],
                                   "pair_fact_errors": derivation["errors"]})
            derivation_ok = all(facts_by_side.get(side, {}).get("status") == "observed-pass"
                                and not facts_by_side.get(side, {}).get("partial")
                                for side, source in sides if source is not None)
            if not derivation_ok:
                y3_status, y3_reason = "unsupported", "pair-fact derivation unavailable or partial; no finding asserted"
            elif unit["pinned"] and unit_id == "Y-P1":
                y3_derivation = _p2_yaml_pinned_p1_check(
                    facts_by_side["before"]["facts"], facts_by_side["after"]["facts"],
                    unit["changed_line"])
                y3_status = y3_derivation["frozen_check"]
                y3_reason = (None if y3_status == "observed-pass" else
                             "P1 derivation diff is not exactly one aggregate_paths change on line 6")
            elif unit["pinned"]:
                y3_status, y3_reason = "unobserved", "derived pair facts recorded; no frozen expectation table for this snapshot, no finding asserted"
                y3_derivation = {"check_kind": "pinned-unasserted",
                                 "facts": {side: facts_by_side[side]["facts"]
                                           for side in facts_by_side}}
            else:
                fixture = unit["fixture"]
                before_source = dict(sides).get("before")
                after_source = dict(sides).get("after")
                check = _p2_yaml_derivation_check(
                    fixture,
                    facts_by_side.get("before", {}).get("facts", []),
                    facts_by_side.get("after", {}).get("facts", []),
                    before_source, after_source)
                y3_derivation = check
                y3_status = check["frozen_check"]
                y3_reason = check.get("reason")
        rows.append({"phase": "yaml", "convention": "Y3", "fixture_id": unit_id,
                     "status": y3_status, "reason": y3_reason, "records": y3_records,
                     "pinned": unit["pinned"], "derivation": "harness-derived",
                     "derivation_check": y3_derivation,
                     "finding_count": sum(r["finding_count"] for rec in y3_records for r in rec["kinds"].values()),
                     "duration_ns": time.perf_counter_ns() - t0})
        junit_cases.append({"name": f"yaml2-Y3-{unit_id}", "status": y3_status,
                            "reason": y3_reason, "duration_ns": rows[-1]["duration_ns"]})
        # --- Y4: CLI outline, only under DESIGN-SPEC 2.7 criteria.
        rows.append({"phase": "yaml", "convention": "Y4", "fixture_id": unit_id,
                     "status": "unobserved",
                     "reason": "DESIGN-SPEC 2.7 criteria unmet: (a) no owner-pinned 0.51.3 CLI binary/hash supplied; (b)-(e) not reached. No CLI binary executed.",
                     "criteria_2_7": {"a_owner_pinned_binary_hash": False, "b_hash_verified_before_execution": False,
                                      "c_not_usr_bin_sg": None, "d_version_then_help_verified": False,
                                      "e_frozen_inputs_only": False},
                     "pinned": unit["pinned"], "finding_count": 0, "duration_ns": 0})
        junit_cases.append({"name": f"yaml2-Y4-{unit_id}", "status": "unobserved",
                            "reason": "DESIGN-SPEC 2.7 criteria unmet: no owner-pinned CLI binary/hash supplied",
                            "duration_ns": 0})
        # Record frozen expectation text on every row for this unit.
        expectation = unit["fixture"]["expectation"] if not unit["pinned"] else unit["expectation"]
        for row in rows:
            if row.get("fixture_id") == unit_id and "expectation" not in row:
                row["expectation"] = expectation
    durations["yaml_ns"] = time.perf_counter_ns() - t_all
    return rows, junit_cases, durations, verification_findings


def _p2_columns_ok(lines: list[str], finding: dict) -> bool:
    """Columns, when carried, must lie within the cited lines
    (DESIGN-SPEC 5.1 step 2). Findings without columns pass."""
    if "start_column" not in finding or "end_column" not in finding:
        return True
    try:
        start_line_text = lines[finding["line_start"] - 1]
        end_line_text = lines[finding["line_end"] - 1]
    except (IndexError, TypeError, KeyError):
        return False
    return 0 <= finding["start_column"] <= len(start_line_text) + 1 \
        and 0 <= finding["end_column"] <= len(end_line_text) + 1


# --- Phase (e): span verification (DESIGN-SPEC 5) --------------------------

def phase2_span_verification(snapshot_cases: list[dict], pair_changes: dict,
                             snapshots_dir, manifest_path,
                             registry: list[dict], fixture_pairs: list[dict],
                             blocked_reason) -> tuple[list[dict], list[dict], dict]:
    """Re-read preserved snapshot bytes (DESIGN-SPEC 5.1) and recompute
    digests per section 1.4 from the re-read bytes. No raw snapshot
    bytes leave the runner; rows carry digests/refs only (5.2)."""
    rows: list[dict] = []
    junit_cases: list[dict] = []
    summary: dict = {"verification_step": "span-verification-v1", "status": "observed-pass",
                     "findings_checked": 0, "findings_passed": 0, "findings_failed": 0,
                     "pairs_checked": 0, "pairs_passed": 0, "pairs_failed": 0,
                     "provenance_mismatches": [], "leak_check_payloads": None}
    # Re-read snapshots by manifest file name.
    reread: dict = {}
    if snapshots_dir is not None:
        for case in snapshot_cases:
            rel = case.get("file")
            if not rel:
                continue
            try:
                raw = (Path(snapshots_dir) / rel).read_bytes()
                reread[rel] = {"raw": raw, "blob_sha1": sha1_blob(raw),
                               "sha256": sha256_bytes(raw), "bytes": len(raw)}
            except Exception as exc:  # noqa: BLE001
                reread[rel] = {"error": repr(exc)}
    # Group registry findings by verification case.
    by_case: dict = {}
    for entry in registry:
        by_case.setdefault(entry["verification_case_id"], []).append(entry)
    # Snapshot verification cases.
    for case in snapshot_cases:
        case_id = f"snapshot-{case.get('pr')}-{case.get('side')}-{case.get('path')}"
        entries = by_case.get(case_id, [])
        # Also include native/control findings via registry entries keyed
        # by the same case id (supplied by the caller).
        case_status = "observed-pass"
        failing: list[str] = []
        rel = case.get("file")
        info = reread.get(rel) if rel else None
        provenance_ok = True
        if info is None or "error" in (info or {}):
            provenance_ok = False
            case_status = "blocked" if blocked_reason is not None else "observed-fail"
            failing.append("snapshot-reread-failed")
        else:
            if info["blob_sha1"] != case.get("blob_sha"):
                provenance_ok = False
                summary["provenance_mismatches"].append(case_id)
            if info["bytes"] != case.get("bytes"):
                provenance_ok = False
                summary["provenance_mismatches"].append(case_id)
            if case.get("source_sha256") and info["sha256"] != case["source_sha256"]:
                provenance_ok = False
                summary["provenance_mismatches"].append(case_id)
        for entry in entries:
            finding = entry["finding"]
            summary["findings_checked"] += 1
            if not provenance_ok:
                verified = False
                recomputed = None
            else:
                source_text = info["raw"].decode("utf-8", errors="strict") if info else entry["source_text"]
                try:
                    lines = source_text.splitlines()
                    in_range = 1 <= finding["line_start"] <= finding["line_end"] <= len(lines)
                    cols_ok = _p2_columns_ok(lines, finding) if in_range else False
                    recomputed = span_sha256(source_text, finding["line_start"], finding["line_end"]) if in_range else None
                    verified = in_range and cols_ok and recomputed == finding["span_sha256"]
                except Exception:  # noqa: BLE001
                    verified = False
                    recomputed = None
            if verified:
                summary["findings_passed"] += 1
            else:
                summary["findings_failed"] += 1
                case_status = "observed-fail"
                failing.append(entry.get("rule", "finding"))
            rows.append({
                "verification_step": "span-verification-v1",
                "verification_case_id": case_id,
                "fixture_id": entry.get("fixture_id"),
                "rule": entry.get("rule"), "convention": entry.get("convention"),
                "line_start": finding["line_start"], "line_end": finding["line_end"],
                "start_column": finding.get("start_column"), "end_column": finding.get("end_column"),
                "span_sha256": finding["span_sha256"],
                "span_verification": "pass" if verified else "fail",
                "span_sha256_recomputed": recomputed,
                "blob_sha1_recomputed": (info or {}).get("blob_sha1"),
                "source_sha256_recomputed": (info or {}).get("sha256"),
                "blob_sha": case.get("blob_sha"), "path": case.get("path"),
                "side": case.get("side"), "pr": case.get("pr")})
        if not entries and not provenance_ok:
            case_status = "blocked" if blocked_reason is not None else "observed-fail"
        junit_cases.append({"name": f"span-verification-{case_id.removeprefix('snapshot-')}",
                            "status": case_status,
                            "reason": "; ".join(failing) if failing else None,
                            "duration_ns": 0,
                            "detail": f"findings: {len(entries)}; failing: {failing}"})
    # Fixture verification cases (relational / defect / yaml).
    fixture_case_ids = sorted({e["verification_case_id"] for e in registry
                               if e["source_kind"] == "fixture"})
    for case_id in fixture_case_ids:
        entries = by_case[case_id]
        case_status = "observed-pass"
        failing: list[str] = []
        for entry in entries:
            finding = entry["finding"]
            summary["findings_checked"] += 1
            source_text = entry["source_text"]
            try:
                lines = source_text.splitlines()
                recomputed = span_sha256(source_text, finding["line_start"], finding["line_end"])
                verified = recomputed == finding["span_sha256"] and 1 <= finding["line_start"] <= finding["line_end"] <= len(lines) and _p2_columns_ok(lines, finding)
            except Exception:  # noqa: BLE001
                recomputed = None
                verified = False
            if verified:
                summary["findings_passed"] += 1
            else:
                summary["findings_failed"] += 1
                case_status = "observed-fail"
                failing.append(entry.get("rule", "finding"))
            rows.append({
                "verification_step": "span-verification-v1",
                "verification_case_id": case_id,
                "fixture_id": entry.get("fixture_id"),
                "rule": entry.get("rule"), "convention": entry.get("convention"),
                "line_start": finding["line_start"], "line_end": finding["line_end"],
                "start_column": finding.get("start_column"), "end_column": finding.get("end_column"),
                "span_sha256": finding["span_sha256"],
                "span_verification": "pass" if verified else "fail",
                "span_sha256_recomputed": recomputed,
                "blob_sha1_recomputed": sha1_blob(source_text.encode("utf-8")),
                "source_sha256_recomputed": entry.get("fixture_sha256"),
                "fixture_sha256": entry.get("fixture_sha256")})
        junit_cases.append({"name": f"span-verification-{case_id}",
                            "status": case_status,
                            "reason": "; ".join(failing) if failing else None,
                            "duration_ns": 0,
                            "detail": f"findings: {len(entries)}; failing: {failing}"})
    # Pair changed_lines verification (DESIGN-SPEC 5.1 step 3).
    pair_records: list[dict] = []
    for key, recorded in pair_changes.items():
        sides = [c for c in snapshot_cases if (c.get("pr"), c.get("path")) == key]
        base = next((c for c in sides if c.get("side") == "base"), None)
        head = next((c for c in sides if c.get("side") == "head"), None)
        if base is None or head is None:
            continue
        recomputed = changed_lines(base.get("source"), head.get("source"))
        passed = (recomputed["hunks"] == recorded.get("hunks")
                  and recomputed["base_changed_lines"] == recorded.get("base_changed_lines")
                  and recomputed["head_changed_lines"] == recorded.get("head_changed_lines"))
        summary["pairs_checked"] += 1
        if passed:
            summary["pairs_passed"] += 1
        else:
            summary["pairs_failed"] += 1
        pair_records.append({"verification_step": "span-verification-v1",
                             "kind": "pair-changed-lines", "pr": key[0], "path": key[1],
                             "span_verification": "pass" if passed else "fail",
                             "recorded": recorded, "recomputed": recomputed})
    for pair in fixture_pairs:
        recomputed = changed_lines(pair["before"], pair["after"])
        recorded = pair["recorded_changed_lines"]
        passed = (recomputed["hunks"] == recorded.get("hunks")
                  and recomputed["base_changed_lines"] == recorded.get("base_changed_lines")
                  and recomputed["head_changed_lines"] == recorded.get("head_changed_lines"))
        summary["pairs_checked"] += 1
        if passed:
            summary["pairs_passed"] += 1
        else:
            summary["pairs_failed"] += 1
        pair_records.append({"verification_step": "span-verification-v1",
                             "kind": "pair-changed-lines", "fixture_id": pair["id"],
                             "span_verification": "pass" if passed else "fail",
                             "recorded": recorded, "recomputed": recomputed})
    rows.extend(pair_records)
    if summary["findings_failed"] or summary["pairs_failed"]:
        summary["status"] = "observed-fail"
    return rows, junit_cases, summary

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
    _ledger_checkpoints: list[dict] = []
    _ledger_last_end = 0

    def _close_ledger_phase(phase: str) -> None:
        nonlocal _ledger_last_end
        _ledger_checkpoints.append({"phase": phase, "start": _ledger_last_end,
                                    "end": engine.invocations})
        _ledger_last_end = engine.invocations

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
            engine.set_ledger_context("phase1", f"engine-smoke-{label}")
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
        engine.set_ledger_context(
            "phase1", f"snapshot-{case.get('pr')}-{case.get('side')}-{case.get('path')}")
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
            engine.set_ledger_context("phase1", f"control-{control_id}-{side}")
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
        engine.set_ledger_context("phase1", "relational-probes")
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

    _close_ledger_phase("phase1")

    # --- CLI outline ---
    cli_result = cli_outline_probe(args.cli_path, args.cli_sha256)
    cli_status = cli_result.pop("cli_outline_status")
    junit_cases.append({"name": "cli-outline", "status": cli_status,
                        "reason": cli_result.get("reason"), "duration_ns": 0})


    # --- Phase 2 additions (DESIGN-SPEC section 8): appended phases run
    # after the Phase-1 loops, before output writing. Introspection runs
    # first and gates every finding asserted from a new convention.
    phase2_durations: dict = {}
    _yaml_snapshot_sources: list[dict] = []
    for _case in snapshot_cases:
        _lang = _case.get("language") or ("yaml" if str(_case.get("path", "")).endswith((".yml", ".yaml")) else "python")
        if _lang == "yaml":
            _yaml_snapshot_sources.append({"id": f"pinned-{_case.get('pr')}-{_case.get('side')}",
                                           "text": _case["source"],
                                           "pr": _case.get("pr"), "side": _case.get("side"),
                                           "path": _case.get("path"), "file": _case.get("file")})
    api_record, yaml_record, established, _intro_durations = phase2_introspection(
        engine, blocked_reason, past_deadline, _yaml_snapshot_sources)
    phase2_durations.update(_intro_durations)
    _close_ledger_phase("introspection")
    junit_cases.append({"name": "api-introspection-r-int", "status": api_record.get("status", "unobserved"),
                        "reason": api_record.get("reason"), "duration_ns": 0})
    for _dump in yaml_record.get("fixtures", []) + yaml_record.get("pinned_snapshots", []):
        junit_cases.append({"name": f"api-introspection-yaml-{_dump.get('id')}",
                            "status": _dump.get("status", "unobserved"),
                            "reason": _dump.get("reason"), "duration_ns": 0})
    relational_rows, relational_junit, _rel_durations, rel_verification = phase2_relational(
        engine, blocked_reason, past_deadline, established, api_record)
    phase2_durations.update(_rel_durations)
    _close_ledger_phase("relational")
    junit_cases.extend(relational_junit)
    defect_rows, defect_junit, _def_durations, defect_verification = phase2_defect(
        engine, blocked_reason, past_deadline, established)
    phase2_durations.update(_def_durations)
    _close_ledger_phase("defect")
    junit_cases.extend(defect_junit)
    yaml_rows, yaml_junit, _yaml_durations, yaml_verification = phase2_yaml(
        engine, blocked_reason, past_deadline, established, yaml_record, snapshot_cases)
    phase2_durations.update(_yaml_durations)
    _close_ledger_phase("yaml")
    junit_cases.extend(yaml_junit)
    # Span-verification registry: Phase-1 native + control findings plus
    # new-probe findings, all with span fields only (no matched text).
    _source_by_case: dict = {}
    for _case in snapshot_cases:
        _source_by_case[(_case.get("pr"), _case.get("side"), _case.get("path"))] = _case["source"]
    _control_sources: dict = {}
    for _cid, (_before, _after, _note) in CONTROL.items():
        _control_sources[(_cid, "base")] = _before
        _control_sources[(_cid, "head")] = _after
    span_registry: list[dict] = []
    for _row in native_rows:
        _key = (_row.get("pr"), _row.get("side"), _row.get("path"))
        _src = _source_by_case.get(_key) or _control_sources.get((_row.get("case_id"), _row.get("side")))
        if _src is None:
            continue
        if _row.get("case_id"):
            _case_id = f"control-{_row.get('case_id')}-{_row.get('side')}"
        else:
            _case_id = f"snapshot-{_row.get('pr')}-{_row.get('side')}-{_row.get('path')}"
        span_registry.append({
            "verification_case_id": _case_id, "fixture_id": None,
            "source_text": _src, "source_kind": "snapshot" if _row.get("pr") is not None else "fixture",
            "convention": "phase1-native", "rule": _row.get("rule"),
            "finding": {"line_start": _row["line_start"], "line_end": _row["line_end"],
                        "start_column": _row.get("start_column"), "end_column": _row.get("end_column"),
                        "span_sha256": _row["span_sha256"]},
            "fixture_sha256": _row.get("source_sha256")})
    for _comparison in comparisons:
        _ctx = _comparison
        _key = (_ctx.get("pr"), _ctx.get("side"), _ctx.get("path"))
        _src = _source_by_case.get(_key) or _control_sources.get((_ctx.get("case_id"), _ctx.get("side")))
        if _src is None:
            continue
        if _ctx.get("case_id"):
            _case_id = f"control-{_ctx.get('case_id')}-{_ctx.get('side')}"
        else:
            _case_id = f"snapshot-{_ctx.get('pr')}-{_ctx.get('side')}-{_ctx.get('path')}"
        for _finding in _comparison.get("control_findings", []):
            span_registry.append({
                "verification_case_id": _case_id, "fixture_id": None,
                "source_text": _src, "source_kind": "snapshot" if _ctx.get("pr") is not None else "fixture",
                "convention": "ast-control", "rule": _finding.get("rule"),
                "finding": {"line_start": _finding["line_start"], "line_end": _finding["line_end"],
                            "start_column": _finding.get("start_column"), "end_column": _finding.get("end_column"),
                            "span_sha256": _finding["span_sha256"]},
                "fixture_sha256": _ctx.get("source_sha256")})
    span_registry.extend(rel_verification)
    span_registry.extend(defect_verification)
    span_registry.extend(yaml_verification)
    _fixture_pairs: list[dict] = []
    for _pair in _DEFECT_PAIRS:
        _fixture_pairs.append({"id": _pair["id"], "before": _pair["before"], "after": _pair["after"],
                               "recorded_changed_lines": changed_lines(_pair["before"], _pair["after"])})
    for _fixture in _YAML_FIXTURES:
        if _fixture["after"] is not None:
            _fixture_pairs.append({"id": _fixture["id"], "before": _fixture["before"], "after": _fixture["after"],
                                   "recorded_changed_lines": changed_lines(_fixture["before"], _fixture["after"])})
    span_rows2, span_junit, span_summary = phase2_span_verification(
        snapshot_cases, pair_changes,
        Path(args.snapshots_dir) if args.snapshots_dir else None, args.manifest,
        span_registry, _fixture_pairs, blocked_reason)
    junit_cases.extend(span_junit)
    _close_ledger_phase("span-verification")
    # --- invocation ledger (Workstream C): verify in memory, write the
    # file, and verify the file, BEFORE any reporting reconciliation
    # reads the output directory. A failed verification is a reporting
    # failure: it is recorded in `failures` here and forced into the
    # pre/post reconciliation below, so the run reports blocked and
    # qualification_status can never be qualified/partial on a
    # ledger that does not reconcile. The ledger file is written even
    # when verification fails, for forensics, with complete=false.
    # Span verification itself makes no engine calls (pure digest
    # recomputation), so its checkpoint delta must be 0.
    _ledger_verification = verify_invocation_ledger(
        engine.ledger, engine.invocations, _ledger_checkpoints)
    _ledger_file = out_dir / LEDGER_FILENAME
    write_ledger_file(_ledger_file, engine.ledger, _ledger_verification)
    _ledger_payload = engine.ledger.to_payload(verification=_ledger_verification)
    _ledger_file_verification = verify_ledger_file(_ledger_file, claim=_ledger_payload)
    _ledger_complete = (_ledger_verification["status"] == "observed-pass"
                        and _ledger_file_verification["status"] == "observed-pass")
    _ledger_payload["complete"] = _ledger_complete
    _ledger_payload["file_verification"] = {
        "status": _ledger_file_verification["status"],
        "problems": _ledger_file_verification["problems"]}
    if not _ledger_complete:
        _ledger_problems = (_ledger_verification["problems"]
                            + _ledger_file_verification["problems"])
        failures.append({"kind": "invocation-ledger", "status": "blocked",
                         "reason": "invocation-ledger verification failed: " + "; ".join(_ledger_problems),
                         "native_engine_invocations": engine.invocations})
    # Payload leak check (DESIGN-SPEC 5.3): no output payload may contain
    # a snapshot's full bytes. Span-verification rows carry digests only.
    _payload_texts = [json.dumps(native_rows, sort_keys=True), json.dumps(span_rows, sort_keys=True),
                      json.dumps(relational_rows, sort_keys=True), json.dumps(defect_rows, sort_keys=True),
                      json.dumps(yaml_rows, sort_keys=True), json.dumps(api_record, sort_keys=True),
                      json.dumps(yaml_record, sort_keys=True),
                      json.dumps(engine.ledger.rows(), sort_keys=True)]
    _leak_payload_ok = True
    for _case in snapshot_cases:
        _raw = _case["source"].encode("utf-8")
        for _payload in _payload_texts:
            if _raw.decode("utf-8", errors="ignore") and _case["source"] in _payload:
                _leak_payload_ok = False
    span_summary["leak_check_payloads"] = "pass" if _leak_payload_ok else "fail"
    phase2_summary = {
        "harness_version": HARNESS_VERSION,
        "api_introspection_status": api_record.get("status"),
        "yaml_introspection_status": yaml_record.get("status"),
        "established": established,
        "relational_rows": len(relational_rows),
        "relational_statuses": {s: sum(1 for r in relational_rows if r.get("status") == s) for s in STATUSES},
        "defect_rows": len(defect_rows),
        "defect_statuses": {s: sum(1 for r in defect_rows if r.get("status") == s) for s in STATUSES},
        "yaml_rows": len(yaml_rows),
        "yaml_statuses": {s: sum(1 for r in yaml_rows if r.get("status") == s) for s in STATUSES},
        "span_verification": span_summary,
        "durations_ns": phase2_durations,
        "new_outputs": PHASE2_NEW_OUTPUTS,
        "fixture_intake": {
            "yaml_fixtures": [f["id"] for f in _YAML_FIXTURES],
            "relational_fixtures": list(_RELATIONAL_FIXTURES),
            "defect_pairs": [p["id"] for p in _DEFECT_PAIRS],
        },
    }
    phase2_failure_sections = [
        "## Phase 2 — API introspection (R-INT / YAML introspection)",
        "",
        f"- API introspection status: `{api_record.get('status')}`; established: kind accessor `{established.get('kind_accessor')}`, children accessor `{established.get('children_accessor')}`, parent accessor `{established.get('parent_accessor')}`, discovered kinds `{established.get('discovered_kinds')}`.",
        f"- YAML introspection status: `{yaml_record.get('status')}`; fixtures dumped: `{len(yaml_record.get('fixtures', []))}`; pinned snapshots dumped: `{len(yaml_record.get('pinned_snapshots', []))}`.",
        "",
        "## Phase 2 — Relational conventions (R0-R4)",
        "",
    ]
    for _row in relational_rows:
        if _row.get("status") in ("unsupported", "unobserved", "observed-fail", "blocked"):
            phase2_failure_sections.append(
                f"- `relational2-{_row.get('convention')}-{_row.get('case_id')}` status `{_row.get('status')}`: {_row.get('reason') or _row.get('frozen_check') or ''}")
    phase2_failure_sections += ["", "## Phase 2 — Defect probes", ""]
    for _row in defect_rows:
        if _row.get("status") in ("unsupported", "unobserved", "observed-fail", "blocked"):
            phase2_failure_sections.append(
                f"- `defect-{_row.get('pair_id', _row.get('fixture_id', ''))}-{_row.get('convention')}` status `{_row.get('status')}`: {_row.get('reason') or ''}")
    phase2_failure_sections += ["", "## Phase 2 — YAML conventions (Y0-Y4)", ""]
    for _row in yaml_rows:
        if _row.get("status") in ("unsupported", "unobserved", "observed-fail", "blocked"):
            phase2_failure_sections.append(
                f"- `yaml2-{_row.get('convention')}-{_row.get('fixture_id')}` status `{_row.get('status')}`: {_row.get('reason') or ''}")
    phase2_failure_sections += ["", "## Phase 2 — Span verification", "",
                                f"- Span verification status: `{span_summary['status']}`; findings checked `{span_summary['findings_checked']}`, passed `{span_summary['findings_passed']}`, failed `{span_summary['findings_failed']}`; pairs checked `{span_summary['pairs_checked']}`, passed `{span_summary['pairs_passed']}`, failed `{span_summary['pairs_failed']}`; payload leak check: `{span_summary['leak_check_payloads']}`.",
                                ""]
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

    performance["phase2"] = {"durations_ns": phase2_durations,
                           "summary": phase2_summary}
    performance["invocation_ledger"] = _ledger_payload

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

    # --- qualification verdict (Phase 1 vs Phase 2) ---
    # overall_status / exit_code above are PHASE-1-SCOPED ONLY (see
    # module docstring): they deliberately ignore Phase-2 outcomes.
    # The qualification verdict below is computed from the SAME
    # junit_cases inventory that junit.xml serializes, partitioned
    # by case name, so its counts can never drift from JUnit. It is
    # provisional here (reporting not yet verified) and is recomputed
    # with the reconciliation result before the final manifest write
    # and the CLI summary; see compute_qualification_verdict().
    # The exit code is NOT recomputed from this verdict: preserving
    # the Phase-1-gated exit behavior is intentional (workflow_exit_scope).
    _partition = partition_junit_cases(junit_cases)
    _verdict = compute_qualification_verdict(
        _partition["phase1_counts"], _partition["phase2_counts"],
        engine_executed=engine_executed, blocked_reason=blocked_reason,
        reporting_complete=None,
        unclassified_counts=_partition["unclassified_counts"])
    _verdict_fields = verdict_manifest_fields(_verdict, provisional=True)

    summary = {
        "harness_version": HARNESS_VERSION,
        "source_archive_sha256": ARCHIVE_SHA256,
        "status": overall_status,
        "blocked_reason": blocked_reason,
        "engine_executed": engine_executed,
        "native_engine_invocations": engine.invocations,
        "invocation_ledger": _ledger_payload,
        "analyzer_version": engine.version,
        "pinned_version": PINNED_VERSION,
        "engine_smoke": smoke,
        "relational_probes": relational_results,
        "cli_outline": {"status": cli_status, **cli_result},
        "semgrep": {"status": "unobserved",
                    "reason": "Semgrep leg not run by this harness; second companion archive missing"},
        "phase2": phase2_summary,
        "snapshot_problems": snapshot_problems,
        "failures": failures,
        "totals": performance["totals"],
        **_verdict_fields,
    }

    # --- write Phase-2 outputs (DESIGN-SPEC 8.2/8.3) ---
    write_json(out_dir / "api-introspection.json", api_record)
    write_json(out_dir / "yaml-introspection.json", yaml_record)
    with (out_dir / "relational-conventions.jsonl").open("w", encoding="utf-8") as fh:
        for row in relational_rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    with (out_dir / "defect-probes.jsonl").open("w", encoding="utf-8") as fh:
        for row in defect_rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    with (out_dir / "yaml-probes.jsonl").open("w", encoding="utf-8") as fh:
        for row in yaml_rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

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
    # File leak scan (DESIGN-SPEC 5.3): scan files written so far
    # for any snapshot's full bytes. span-verification.jsonl itself is
    # written after this scan and carries digests/refs only. The scan
    # runs BEFORE the manifest is built (it used to run after it, so
    # the manifest embedded a stale span_summary without the leak
    # results); junit.xml and failure-report.md keep their pre-existing
    # exclusion from the scan.
    _leak_files_ok = True
    _leak_suspects: list[str] = []
    for _path in sorted(out_dir.iterdir()):
        if not _path.is_file() or _path.name in ("span-verification.jsonl", "junit.xml", "failure-report.md"):
            continue
        try:
            _data = _path.read_bytes()
        except OSError:
            continue
        for _case in snapshot_cases:
            if _case["source"].encode("utf-8") in _data:
                _leak_files_ok = False
                _leak_suspects.append(_path.name)
                break
    span_summary["leak_check_files"] = "pass" if _leak_files_ok else "fail"
    span_summary["leak_check_file_suspects"] = _leak_suspects
    span_rows2.append({"verification_step": "span-verification-v1", "kind": "output-leak-check",
                       "span_verification": "pass" if _leak_files_ok else "fail",
                       "leak_check_files": span_summary["leak_check_files"],
                       "suspect_files": _leak_suspects})
    phase2_failure_sections.append(
        f"- Output file leak check: `{span_summary['leak_check_files']}`; suspects: `{_leak_suspects}`.")
    with (out_dir / "span-verification.jsonl").open("w", encoding="utf-8") as fh:
        for row in span_rows2:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    # --- reporting: junit.xml + failure-report.md (guarded) ---
    # junit_xml() can raise (e.g. a skipped case whose reason is None
    # is not serializable by ElementTree -- the run 46202194216
    # failure). A reporting failure must NEVER crash the harness into
    # main()'s last-resort handler (which used to overwrite
    # failure-report.md with a template) and must NEVER leave a
    # success claim standing. Partial files are preserved for
    # forensics; reconciliation below decides the final status from
    # on-disk truth. Each failure is recorded in `failures` BEFORE
    # failure-report.md is generated, so the real failure report
    # names the reporting defect.
    _reporting_failed: dict[str, str] = {}
    try:
        (out_dir / "junit.xml").write_text(
            junit_xml(junit_cases, environment, summary), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        _reporting_failed["junit.xml"] = f"junit.xml generation/write failed: {type(exc).__name__}"
        failures.append({"kind": "reporting", "status": "blocked",
                         "reason": _reporting_failed["junit.xml"]})
    try:
        (out_dir / "failure-report.md").write_text(
            failure_report(summary, environment, performance, phase2_failure_sections), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        _reporting_failed["failure-report.md"] = f"failure-report.md generation/write failed: {type(exc).__name__}"
        failures.append({"kind": "reporting", "status": "blocked",
                         "reason": _reporting_failed["failure-report.md"]})

    # performance.json is written BEFORE the manifest (it used to be
    # written after it, so the manifest claimed it before it existed).
    # The footprint now covers every non-manifest output.
    performance["footprint"]["output_dir_bytes_at_write"] = dir_size_bytes(out_dir)
    write_json(out_dir / "performance.json", performance)

    # --- manifest: built from verified on-disk state, never from intent ---
    # Pre-write reconciliation over every required output except the
    # manifest itself (which does not exist yet). Digests are recorded
    # only for files that passed verification.
    _pre = reconcile_artifacts(
        out_dir, [name for name in REQUIRED_OUTPUTS if name != "qualification-manifest.json"]
        + [LEDGER_FILENAME],
        expected_junit_cases=len(junit_cases))
    if _reporting_failed:
        # A reporting write failed even if a stale/partial file happens
        # to parse: fail closed and do not claim the failed file.
        for _failed_name, _failed_reason in _reporting_failed.items():
            _pre["problems"].append({"file": _failed_name, "error": _failed_reason})
            if _failed_name in _pre["verified_outputs"]:
                _pre["verified_outputs"].remove(_failed_name)
            _pre["output_digests"].pop(_failed_name, None)
            _pre["files"][_failed_name] = {**_pre["files"].get(_failed_name, {}),
                                           "valid": False, "status": "blocked",
                                           "error": _failed_reason}
        _pre["reporting_status"] = "blocked"
        _pre["classification"] = "reporting-incomplete"
    if not _ledger_complete:
        # Ledger verification failure is a reporting failure, handled
        # like a failed reporting write above: do not claim the ledger
        # file, and block reporting so no success claim can stand.
        _pre["problems"].append({"file": LEDGER_FILENAME,
                                 "error": "invocation-ledger-verification-failed"})
        if LEDGER_FILENAME in _pre["verified_outputs"]:
            _pre["verified_outputs"].remove(LEDGER_FILENAME)
        _pre["output_digests"].pop(LEDGER_FILENAME, None)
        _pre["files"][LEDGER_FILENAME] = {**_pre["files"].get(LEDGER_FILENAME, {}),
                                          "valid": False, "status": "blocked",
                                          "error": "invocation-ledger-verification-failed"}
        _pre["reporting_status"] = "blocked"
        _pre["classification"] = "reporting-incomplete"
    summary["analysis_status"] = overall_status
    summary["reporting_status"] = _pre["reporting_status"]
    manifest = {
        "harness_version": HARNESS_VERSION,
        "source_archive_sha256": ARCHIVE_SHA256,
        "status": "blocked",  # provisional: corrected to the reconciled verdict below
        "analysis_status": overall_status,
        "reporting_status": "blocked",  # provisional: corrected below
        "engine_executed": engine_executed,
        "native_engine_invocations": engine.invocations,
        "invocation_ledger": _ledger_payload,
        "analyzer_version": engine.version,
        "pinned_version": PINNED_VERSION,
        "environment": environment,
        "snapshot_count": len(snapshot_cases),
        "snapshot_problems": len(snapshot_problems),
        "control_count": len(CONTROL),
        "rule_count": len(TARGETS),
        "relational_probe_count": len(RELATIONAL_PROBES),
        "outputs": [name for name in list(REQUIRED_OUTPUTS) + [LEDGER_FILENAME]
                    if name in _pre["verified_outputs"] or name == "qualification-manifest.json"],
        "output_digests": dict(_pre["output_digests"]),
        "artifact_reconciliation": {
            "reporting_status": _pre["reporting_status"],
            "classification": _pre["classification"],
            "verified_outputs": list(_pre["verified_outputs"]),
            "problems": list(_pre["problems"]),
            "files": _pre["files"],
            "note": "provisional: pre-write reconciliation; corrected after post-write read-back",
            "manifest_self_digest": None,
            "manifest_digest_verification": MANIFEST_SELF_DIGEST_REASON,
        },
        "semgrep_status": "unobserved",
        "cli_outline_status": cli_status,
        "phase2_summary": phase2_summary,
        "span_verification": span_summary,
        "summary": summary,
        **_verdict_fields,  # provisional verdict (reporting unverified); corrected below
    }
    write_json(out_dir / "qualification-manifest.json", manifest)

    # Post-write verification: re-read everything the manifest claims,
    # including the manifest itself (its self-listing is verified by
    # this read-back for existence/parseability, never assumed),
    # against the digests just recorded. The manifest's per-file
    # record carries no digest (unverifiable-by-construction; see
    # reconcile_artifacts), so this read-back can never produce a
    # stale self-digest. The manifest is then rewritten ONCE with the
    # reconciled verdict; a provisional "blocked" claim is what
    # survives if the process dies between the two writes.
    _post = reconcile_artifacts(
        out_dir, list(manifest["outputs"]),
        expected_junit_cases=len(junit_cases),
        expected_digests=dict(_pre["output_digests"]))
    if _reporting_failed:
        for _failed_name, _failed_reason in _reporting_failed.items():
            _post["problems"].append({"file": _failed_name, "error": _failed_reason})
            if _failed_name in _post["verified_outputs"]:
                _post["verified_outputs"].remove(_failed_name)
            _post["output_digests"].pop(_failed_name, None)
        _post["reporting_status"] = "blocked"
        _post["classification"] = "reporting-incomplete"
    if not _ledger_complete:
        _post["problems"].append({"file": LEDGER_FILENAME,
                                  "error": "invocation-ledger-verification-failed"})
        if LEDGER_FILENAME in _post["verified_outputs"]:
            _post["verified_outputs"].remove(LEDGER_FILENAME)
        _post["output_digests"].pop(LEDGER_FILENAME, None)
        _post["reporting_status"] = "blocked"
        _post["classification"] = "reporting-incomplete"
    _post_digests = {name: digest for name, digest in _post["output_digests"].items()
                     if name != "qualification-manifest.json"}
    final_status, reporting_status, exit_code = finalize_reporting_status(overall_status, _post)
    # Final qualification verdict: reporting completeness comes ONLY
    # from _post["reporting_status"] (observed-pass vs blocked). The
    # manifest self-digest entry in _post["files"] is never consulted
    # (see the reconciliation rules). A reporting failure forces
    # qualification_status "blocked" here, whatever the analysis
    # verdicts were; the phase verdicts are preserved. The exit code
    # above is unchanged by this verdict (workflow_exit_scope).
    _final_verdict = compute_qualification_verdict(
        _partition["phase1_counts"], _partition["phase2_counts"],
        engine_executed=engine_executed, blocked_reason=blocked_reason,
        reporting_complete=(_post["reporting_status"] == "observed-pass"),
        unclassified_counts=_partition["unclassified_counts"])
    _final_verdict_fields = verdict_manifest_fields(_final_verdict, provisional=False)
    manifest.update(_final_verdict_fields)
    manifest["status"] = final_status
    manifest["reporting_status"] = reporting_status
    manifest["outputs"] = list(_post["verified_outputs"])
    manifest["output_digests"] = _post_digests
    manifest["artifact_reconciliation"] = {
        "reporting_status": _post["reporting_status"],
        "classification": _post["classification"],
        "verified_outputs": list(_post["verified_outputs"]),
        "problems": list(_post["problems"]),
        "files": _post["files"],
        "note": "post-write reconciliation: every claimed output re-read from disk",
        "manifest_self_digest": None,
        "manifest_digest_verification": MANIFEST_SELF_DIGEST_REASON,
    }
    summary.update(_final_verdict_fields)
    summary["status"] = final_status
    summary["reporting_status"] = reporting_status
    write_json(out_dir / "qualification-manifest.json", manifest)
    try:
        json.loads((out_dir / "qualification-manifest.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - final read-back failed: stay blocked, prune the self-claim
        manifest["status"] = "blocked"
        manifest["reporting_status"] = "blocked"
        manifest["qualification_status"] = "blocked"
        manifest["reporting_completeness"] = "incomplete"
        manifest["outputs"] = [name for name in manifest["outputs"]
                               if name != "qualification-manifest.json"]
        summary["status"] = "blocked"
        summary["reporting_status"] = "blocked"
        summary["qualification_status"] = "blocked"
        summary["reporting_completeness"] = "incomplete"
        final_status, reporting_status, exit_code = "blocked", "blocked", 2
        write_json(out_dir / "qualification-manifest.json", manifest)

    # CLI summary: identical verdict fields to the manifest (read
    # from the manifest dict itself, so the two can never drift).
    # "status" / "analysis_status" / "exit_code" keep their
    # Phase-1-scope meanings; overall qualification is ONLY
    # "qualification_status" -- see workflow_exit_scope.
    print(json.dumps({"status": final_status, "analysis_status": overall_status,
                      "reporting_status": reporting_status,
                      "phase1_status": manifest.get("phase1_status"),
                      "phase2_status": manifest.get("phase2_status"),
                      "qualification_status": manifest.get("qualification_status"),
                      "reporting_completeness": manifest.get("reporting_completeness"),
                      "workflow_exit_scope": manifest.get("workflow_exit_scope"),
                      "phase_counts": manifest.get("phase_counts"),
                      "blocked_reason": blocked_reason,
                      "engine_executed": engine_executed,
                      "native_engine_invocations": engine.invocations,
                      "invocation_ledger_complete": _ledger_payload["complete"],
                      "invocation_ledger_total": _ledger_payload["total_contribution"],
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


def failure_report(summary: dict, environment: dict, performance: dict, phase2_sections: list[str] | None = None) -> str:
    _inv_ledger = summary.get("invocation_ledger") or {}
    lines = [
        "# Failure report — ast-grep qualification (draft harness)",
        "",
        f"Status: `{summary['status']}`",
        f"Engine executed: `{summary['engine_executed']}`",
        f"Native engine invocations (counted from real engine calls only): `{summary['native_engine_invocations']}`",
        f"Invocation ledger: complete `{_inv_ledger.get('complete', 'unrecorded')}`; ledger total `{_inv_ledger.get('total_contribution', 'unrecorded')}` (see invocation-ledger.jsonl; per-phase totals in the manifest invocation_ledger block).",
        f"Blocked reason: `{summary['blocked_reason'] or 'none'}`",
        f"Analyzer version: `{summary['analyzer_version']}` (pinned `{summary['pinned_version']}`)",
        f"Python: `{environment['python_version']}` on `{environment['platform']}`; glibc: `{environment['glibc_ldd']}`",
        "",
        "## Qualification verdict (Phase 1 vs Phase 2)",
        "",
        "The `Status` line above is the PHASE-1-SCOPE verdict only "
        "(Phase-1 comparisons + smoke probes, plus reporting "
        "completeness). It is NOT overall structural qualification. "
        "GitHub Actions success (exit 0) means only that the "
        "Phase-1 scope passed (or was unsupported/unobserved) and "
        "reporting completed; it does not mean Phase-2 cases passed. "
        "Read overall structural qualification from "
        "`qualification_status` in qualification-manifest.json and "
        "the CLI summary, never from the exit code or the `Status` "
        "line alone. This report is written BEFORE reporting "
        "reconciliation, so the verdict below is the analysis-only "
        "verdict with reporting unverified; the manifest carries "
        "the reconciled verdict.",
        "",
    ]
    _p1 = summary.get("phase1_status", "unknown")
    _p2 = summary.get("phase2_status", "unknown")
    _qual = summary.get("qualification_status", "unknown")
    _rep = summary.get("reporting_completeness", "unverified")
    _counts = summary.get("phase_counts") or {}
    _p1c = _counts.get("phase1") or {}
    _p2c = _counts.get("phase2") or {}
    _qual_label = ("Overall structural qualification (reconciled)"
                   if _rep == "complete"
                   else "Overall structural qualification (analysis-only, reporting not complete)")
    lines += [
        f"- Phase 1 status: `{_p1}` (passed `{_p1c.get('observed-pass', '?')}`, "
        f"failed `{_p1c.get('observed-fail', '?')}`, blocked `{_p1c.get('blocked', '?')}`, "
        f"unsupported `{_p1c.get('unsupported', '?')}`, unobserved `{_p1c.get('unobserved', '?')}`).",
        f"- Phase 2 status: `{_p2}` (passed `{_p2c.get('observed-pass', '?')}`, "
        f"failed `{_p2c.get('observed-fail', '?')}`, blocked `{_p2c.get('blocked', '?')}`, "
        f"unsupported `{_p2c.get('unsupported', '?')}`, unobserved `{_p2c.get('unobserved', '?')}`).",
        f"- {_qual_label} (reporting `{_rep}`): `{_qual}`. "
        "Only `qualified` means qualified; `partial` means PARTIAL, NOT QUALIFIED.",
        f"- Exit-code scope: `{summary.get('workflow_exit_scope', 'Phase-1 scope only; Phase-2 outcomes do not determine the exit code')}`.",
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
    if phase2_sections:
        lines += [""] + list(phase2_sections)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Last-resort failure reporting (Workstream B).
#
# run() keeps ALL execution state in locals (environment, engine,
# engine_executed, junit_cases, summary, manifest, performance). When
# run() raises, those locals are gone: main()'s except clause receives
# only the exception and args. The only execution facts still available
# are the output files run() already wrote to out_dir (row files,
# environment.json, qualification-manifest.json, performance.json,
# span-verification.jsonl) before the failing step. This section reads
# those already-written files back and carries their values into the
# failure report, instead of asserting fabricated zeros. It never
# re-scores, re-derives, or invents a fact: a value is reported only
# with the file it was read from, and anything not recovered is
# reported as unknown, never as zero. It does not touch junit_xml,
# the analysis rules, fixtures, or scoring.
# ---------------------------------------------------------------------------

# Output files in the order run() writes them. Used only to infer, from
# which files are present/absent at handler time, which reporting stage
# the failure interrupted. The inference is labelled as such; the
# verbatim traceback below it gives the exact raising frame.
_HARNESS_OUTPUT_STAGES: tuple[tuple[str, str], ...] = (
    ("api-introspection.json", "Phase-2 API introspection output"),
    ("yaml-introspection.json", "Phase-2 YAML introspection output"),
    ("relational-conventions.jsonl", "Phase-2 relational row output"),
    ("defect-probes.jsonl", "Phase-2 defect-probe row output"),
    ("yaml-probes.jsonl", "Phase-2 YAML row output"),
    ("native-execution-results.jsonl", "native execution row output"),
    ("source-span-results.jsonl", "source span row output"),
    ("environment.json", "environment output"),
    ("ast-control-comparison.json", "AST-control comparison output"),
    ("dependency-lock.json", "dependency-lock output"),
    ("qualification-manifest.json", "qualification manifest"),
    ("performance.json", "performance output"),
    ("span-verification.jsonl", "span-verification row output"),
    ("junit.xml", "JUnit serialization"),
    ("failure-report.md", "failure-report write"),
)

_ROW_FILES: tuple[str, ...] = (
    "native-execution-results.jsonl",
    "source-span-results.jsonl",
    "relational-conventions.jsonl",
    "defect-probes.jsonl",
    "yaml-probes.jsonl",
    "span-verification.jsonl",
)


def _read_json_object(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable/malformed evidence is not state
        return None
    return payload if isinstance(payload, dict) else None


def _count_jsonl_rows(path: Path) -> int | None:
    try:
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    except Exception:  # noqa: BLE001 - unreadable evidence is not a count
        return None


def _infer_failing_stage(outputs_present: list[str]) -> str:
    if not outputs_present:
        return ("unknown — no completed output files were found in the output "
                "directory; the failure occurred before any output was written "
                "or before output writing began (stage not recoverable from "
                "on-disk evidence alone)")
    for filename, label in _HARNESS_OUTPUT_STAGES:
        if filename not in outputs_present:
            if filename == "junit.xml":
                return ("final artifact completion — JUnit serialization "
                        "(junit.xml), after all earlier outputs listed as present "
                        "were already written; junit.xml and failure-report.md "
                        "were absent")
            if filename == "failure-report.md":
                return ("final artifact completion — failure-report.md write, "
                        "after junit.xml was written")
            return f"output writing — {label} ({filename} was absent; earlier outputs were present)"
    return ("after final artifact completion — junit.xml and failure-report.md "
            "were both present; the failure occurred during result printing "
            "or return, after reporting completed")


def recover_execution_state(out_dir: Path) -> dict:
    """Recover already-recorded execution facts from files in out_dir.

    Reads only files run() writes before the failing step. Returns a
    dict whose every fact carries its source file; unrecovered facts
    are None (unknown), never zero. Never raises.
    """
    recovered: dict = {
        "execution_state_found": False,
        "evidence_sources": [],
        "unreadable_files": [],
        "outputs_present": [],
        "engine_executed": None,
        "native_engine_invocations": None,
        "invocation_source": None,
        "analyzer_version": None,
        "pinned_version": None,
        "harness_version": None,
        "source_archive_sha256": None,
        "archive_source": None,
        "environment": None,
        "environment_source": None,
        "snapshot_count": None,
        "snapshot_problems": None,
        "manifest_status": None,
        "phase1_status": None,
        "phase2_status": None,
        "qualification_status": None,
        "reporting_completeness": None,
        "blocked_reason": None,
        "row_counts": {},
        "performance_totals": None,
        "dependency_lock_installed_version": None,
        "failing_stage": "",
    }
    try:
        outputs_present = [name for name, _label in _HARNESS_OUTPUT_STAGES
                           if (out_dir / name).is_file()]
    except Exception:  # noqa: BLE001 - an unreadable directory yields no state
        outputs_present = []
    recovered["outputs_present"] = outputs_present
    recovered["failing_stage"] = _infer_failing_stage(outputs_present)

    manifest = _read_json_object(out_dir / "qualification-manifest.json")
    if (out_dir / "qualification-manifest.json").is_file() and manifest is None:
        recovered["unreadable_files"].append("qualification-manifest.json")
    environment_doc = _read_json_object(out_dir / "environment.json")
    if (out_dir / "environment.json").is_file() and environment_doc is None:
        recovered["unreadable_files"].append("environment.json")
    performance = _read_json_object(out_dir / "performance.json")
    if (out_dir / "performance.json").is_file() and performance is None:
        recovered["unreadable_files"].append("performance.json")
    dependency_lock = _read_json_object(out_dir / "dependency-lock.json")
    if (out_dir / "dependency-lock.json").is_file() and dependency_lock is None:
        recovered["unreadable_files"].append("dependency-lock.json")

    if manifest is not None:
        recovered["evidence_sources"].append("qualification-manifest.json")
        top_executed = manifest.get("engine_executed")
        if isinstance(top_executed, bool):
            recovered["engine_executed"] = top_executed
        summary = manifest.get("summary")
        if recovered["engine_executed"] is None and isinstance(summary, dict):
            summary_executed = summary.get("engine_executed")
            if isinstance(summary_executed, bool):
                recovered["engine_executed"] = summary_executed
        invocations = manifest.get("native_engine_invocations")
        if isinstance(invocations, int) and not isinstance(invocations, bool):
            recovered["native_engine_invocations"] = invocations
            recovered["invocation_source"] = "qualification-manifest.json"
        recovered["analyzer_version"] = manifest.get("analyzer_version")
        recovered["pinned_version"] = manifest.get("pinned_version")
        recovered["harness_version"] = manifest.get("harness_version")
        recovered["source_archive_sha256"] = manifest.get("source_archive_sha256")
        if recovered["source_archive_sha256"] is not None:
            recovered["archive_source"] = "qualification-manifest.json"
        manifest_env = manifest.get("environment")
        if isinstance(manifest_env, dict):
            recovered["environment"] = manifest_env
            recovered["environment_source"] = "qualification-manifest.json"
        snapshot_count = manifest.get("snapshot_count")
        if isinstance(snapshot_count, int) and not isinstance(snapshot_count, bool):
            recovered["snapshot_count"] = snapshot_count
        snapshot_problems = manifest.get("snapshot_problems")
        if isinstance(snapshot_problems, int) and not isinstance(snapshot_problems, bool):
            recovered["snapshot_problems"] = snapshot_problems
        recovered["manifest_status"] = manifest.get("status")
        recovered["phase1_status"] = manifest.get("phase1_status")
        recovered["phase2_status"] = manifest.get("phase2_status")
        recovered["qualification_status"] = manifest.get("qualification_status")
        recovered["reporting_completeness"] = manifest.get("reporting_completeness")
        recovered["blocked_reason"] = manifest.get("blocked_reason")
        if isinstance(summary, dict) and recovered["blocked_reason"] is None:
            recovered["blocked_reason"] = summary.get("blocked_reason")

    if recovered["environment"] is None and environment_doc is not None:
        recovered["evidence_sources"].append("environment.json")
        recovered["environment"] = environment_doc
        recovered["environment_source"] = "environment.json"
    if recovered["source_archive_sha256"] is None and isinstance(recovered["environment"], dict):
        recovered["source_archive_sha256"] = recovered["environment"].get("source_archive_sha256")
        if recovered["source_archive_sha256"] is not None:
            recovered["archive_source"] = recovered["environment_source"]
    if recovered["analyzer_version"] is None and isinstance(recovered["environment"], dict):
        recovered["analyzer_version"] = recovered["environment"].get("installed_ast_grep_py_version")
    if recovered["harness_version"] is None and isinstance(recovered["environment"], dict):
        recovered["harness_version"] = recovered["environment"].get("harness_version")
    if recovered["pinned_version"] is None and isinstance(recovered["environment"], dict):
        recovered["pinned_version"] = recovered["environment"].get("pinned_ast_grep_py_version")

    if performance is not None:
        recovered["evidence_sources"].append("performance.json")
        totals = performance.get("totals")
        if isinstance(totals, dict):
            recovered["performance_totals"] = totals
            if recovered["native_engine_invocations"] is None:
                perf_invocations = totals.get("native_engine_invocations")
                if isinstance(perf_invocations, int) and not isinstance(perf_invocations, bool):
                    recovered["native_engine_invocations"] = perf_invocations
                    recovered["invocation_source"] = "performance.json"

    if dependency_lock is not None:
        recovered["evidence_sources"].append("dependency-lock.json")
        recovered["dependency_lock_installed_version"] = dependency_lock.get("installed_version")
        if recovered["analyzer_version"] is None:
            recovered["analyzer_version"] = recovered["dependency_lock_installed_version"]

    for name in _ROW_FILES:
        path = out_dir / name
        if path.is_file():
            count = _count_jsonl_rows(path)
            recovered["row_counts"][name] = count
            if count is None:
                recovered["unreadable_files"].append(name)

    recovered["execution_state_found"] = bool(
        recovered["evidence_sources"] or recovered["row_counts"])
    return recovered


def build_harness_failure_report(exc: BaseException, traceback_text: str,
                                 out_dir: Path, recovered: dict | None = None) -> str:
    """Build the last-resort failure report, preserving recovered facts.

    `recovered` comes from recover_execution_state(out_dir); when None
    it is recovered here. Facts not recovered are reported as unknown.
    The traceback text is embedded verbatim.
    """
    if recovered is None:
        recovered = recover_execution_state(out_dir)
    exc_label = f"{type(exc).__name__}: {exc}"
    environment = recovered.get("environment") if isinstance(recovered.get("environment"), dict) else None
    lines = [
        "# Failure report — ast-grep qualification (draft harness)",
        "",
        "Status: `blocked`",
        "",
        "Reporting status: `incomplete-reporting` — the harness failed while "
        "completing its artifacts. This is incomplete reporting, not a "
        "failed-analysis verdict: it does not by itself establish that the "
        "analysis failed, and it does not by itself invalidate execution "
        "evidence already written to the output directory. JUnit-based counts "
        "are unobserved because junit.xml was not completed; qualification "
        "must not be read from this report alone.",
        "",
        f"Failing stage: `{recovered['failing_stage']}`",
        "(Stage inferred from which output files were present/absent in the "
        "output directory at handler time; the verbatim traceback below gives "
        "the exact raising frame.)",
        "",
        f"Harness failed before completing: `{exc_label}`",
        "",
        "## Execution evidence recovered (already recorded, preserved)",
        "",
        "The values below were read back from output files already written "
        "before the failure. They are not re-measured, re-scored, or "
        "re-derived by this handler. If the output directory was reused by "
        "an earlier invocation, these files may reflect that invocation; "
        "the handler cannot prove provenance from the directory alone.",
        "",
    ]
    if recovered["execution_state_found"]:
        executed = recovered["engine_executed"]
        if isinstance(executed, bool):
            lines.append(f"- Engine executed: `{str(executed).lower()}` (source: qualification-manifest.json).")
        else:
            lines.append("- Engine executed: `unknown` — no manifest recorded an engine-executed value; "
                         "this report does not assert that the engine did or did not execute.")
        invocations = recovered["native_engine_invocations"]
        if isinstance(invocations, int):
            lines.append(f"- Native engine invocations (counted from real engine calls only, as recorded): "
                         f"`{invocations}` (source: {recovered['invocation_source']}).")
        else:
            lines.append("- Native engine invocations: `unknown` — no manifest/performance evidence was "
                         "found; no invocation count is asserted.")
        # Integration addition (adversarial case: conflicting counts):
        # surface a manifest/performance disagreement instead of
        # silently presenting one number as the count.
        _perf_totals = recovered.get("performance_totals")
        _perf_inv = _perf_totals.get("native_engine_invocations") if isinstance(_perf_totals, dict) else None
        if isinstance(invocations, int) and isinstance(_perf_inv, int) and _perf_inv != invocations:
            lines.append(f"- CONFLICTING invocation counts: qualification-manifest.json records "
                         f"`{invocations}` while performance.json totals record `{_perf_inv}`. "
                         "Neither value is preferred by this handler; the conflict is unresolved.")
        analyzer = recovered["analyzer_version"]
        lines.append(f"- Analyzer version: `{analyzer}` (pinned `{recovered['pinned_version']}`)"
                     if analyzer is not None else
                     "- Analyzer version: `unknown` — no analyzer version was recovered.")
        if recovered["manifest_status"] is not None:
            lines.append(f"- Manifest status (as recorded before the failure): `{recovered['manifest_status']}`.")
        if recovered.get("qualification_status") is not None:
            lines.append(f"- Overall qualification status (as recorded before the failure): "
                         f"`{recovered['qualification_status']}` (Phase 1: `{recovered.get('phase1_status')}`, "
                         f"Phase 2: `{recovered.get('phase2_status')}`; reporting completeness: "
                         f"`{recovered.get('reporting_completeness')}`). "
                         "A crash after the manifest was written leaves reporting incomplete, "
                         "so this recorded value is not a final qualification verdict.")
        if recovered["blocked_reason"] is not None:
            lines.append(f"- Manifest blocked reason (as recorded before the failure): `{recovered['blocked_reason']}`.")
        if recovered["harness_version"] is not None:
            lines.append(f"- Harness version: `{recovered['harness_version']}`.")
    else:
        lines += [
            "- Engine executed: `unknown` — no execution state was recovered from the output "
            "directory; this report does not assert that the engine did or did not execute.",
            "- Native engine invocations: `unknown` — no manifest/performance evidence was found; "
            "no invocation count is asserted.",
            "- Analyzer version: `unknown` — no analyzer version was recovered.",
        ]
    if environment is not None:
        lines.append(f"- Python: `{environment.get('python_version')}` on `{environment.get('platform')}`; "
                     f"glibc: `{environment.get('glibc_ldd')}` "
                     f"(source: {recovered['environment_source']}).")
    else:
        lines.append("- Environment identity: `unknown` — no environment evidence was recovered.")
    if recovered["source_archive_sha256"] is not None:
        lines.append(f"- Source archive SHA-256 (acquisition evidence): `{recovered['source_archive_sha256']}` "
                     f"(source: {recovered['archive_source']}).")
    else:
        lines.append("- Source acquisition evidence: `unknown` — no source-archive SHA-256 was recovered; "
                     "no acquisition claim is made.")
    if recovered["snapshot_count"] is not None:
        lines.append(f"- Snapshots recorded in the manifest: `{recovered['snapshot_count']}`; "
                     f"snapshot problems: `{recovered['snapshot_problems']}`.")
    if recovered["row_counts"]:
        for name in _ROW_FILES:
            if name in recovered["row_counts"]:
                count = recovered["row_counts"][name]
                lines.append(f"- Row file `{name}`: `{count}` rows present."
                             if isinstance(count, int) else
                             f"- Row file `{name}`: present but unreadable; no row count asserted.")
    if recovered["outputs_present"]:
        lines.append(f"- Completed outputs present at handler time: `{', '.join(recovered['outputs_present'])}`.")
    else:
        lines.append("- Completed outputs present at handler time: none.")
    if recovered["unreadable_files"]:
        lines.append(f"- Files present but unreadable and not relied on: `{', '.join(recovered['unreadable_files'])}`.")
    lines += [
        "",
        "## What this report does and does not establish",
        "",
        "- It establishes only that the harness raised the exception below at "
        "the stage above, and (where recovered) the execution facts listed "
        "above as they were already recorded.",
        "- It does not re-verify the contents of the row/manifest files, does "
        "not re-score any finding, and does not establish qualification. "
        "Findings in already-written row files remain exactly as recorded in "
        "those files; their qualification status must be read from the "
        "completed artifacts, not from this report.",
        "- Phase-2 failure sections held only in run() memory were not "
        "recovered; see the row files and span-verification output for the "
        "Phase-2 records that were written.",
        "",
        "## Traceback (verbatim)",
        "",
        "```",
        (traceback_text.rstrip("\n") if traceback_text else "(no traceback captured)"),
        "```",
        "",
        "No raw source snapshots are embedded in this report.",
    ]
    return "\n".join(lines) + "\n"


def write_harness_failure_report(out_dir: Path, exc: BaseException,
                                 traceback_text: str) -> dict:
    """Recover state, build the report, and write it without discarding
    a complete report. Returns {"recovered", "report_path", "report_filename"}.

    If failure-report.md is absent, it is written there. If it already
    exists, it may be the real report from a completed analysis whose
    reporting step then failed, so the existing report is preserved
    and this report goes to harness-error-report.md instead. (Merged
    with workstream C: never overwrite a partial artifact with a
    template/last-resort report.)
    """
    recovered = recover_execution_state(out_dir)
    text = build_harness_failure_report(exc, traceback_text, out_dir, recovered)
    failure_report_path = out_dir / "failure-report.md"
    if failure_report_path.is_file():
        target = out_dir / "harness-error-report.md"
    else:
        target = failure_report_path
    target.write_text(text, encoding="utf-8")
    return {"recovered": recovered, "report_path": str(target),
            "report_filename": target.name}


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
    except Exception as exc:  # noqa: BLE001 - last-resort: preserve recorded facts, still report
        # Capture the traceback NOW, while this exception is active: any
        # later try/except in this handler must not replace it, and the
        # report embeds it verbatim. run()'s locals are already gone, so
        # execution facts are recovered from files run() already wrote.
        traceback_text = traceback.format_exc()
        recovered: dict | None = None
        report_filename: str | None = None
        try:
            out_dir = Path(args.out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            written = write_harness_failure_report(out_dir, exc, traceback_text)
            recovered = written["recovered"]
            report_filename = written["report_filename"]
            # Merged workstream C hunk: best effort — if a manifest
            # already exists, downgrade its verdict to
            # blocked/reporting-incomplete so a crash after the
            # manifest was written cannot leave a success claim
            # standing. An unparseable manifest is left untouched for
            # forensics; this handler never deletes or rewrites it
            # beyond the downgrade.
            _manifest_path = out_dir / "qualification-manifest.json"
            if _manifest_path.is_file():
                try:
                    _doc = json.loads(_manifest_path.read_text(encoding="utf-8"))
                    if isinstance(_doc, dict):
                        _doc.setdefault("analysis_status", _doc.get("status"))
                        _doc["status"] = "blocked"
                        _doc["reporting_status"] = "blocked"
                        # Crash == reporting incomplete: the overall
                        # qualification verdict is blocked too, whatever
                        # the analysis verdicts were; the phase verdicts
                        # are preserved, never rewritten.
                        _doc["qualification_status"] = "blocked"
                        _doc["reporting_completeness"] = "incomplete"
                        _rec = _doc.get("artifact_reconciliation")
                        if isinstance(_rec, dict):
                            _rec["reporting_status"] = "blocked"
                            _rec["classification"] = "reporting-incomplete"
                        _doc["reporting_error"] = f"harness-error:{type(exc).__name__}"
                        write_json(_manifest_path, _doc)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        payload: dict = {
            "status": "blocked",
            "blocked_reason": f"harness-error:{type(exc).__name__}",
            # Recovered values when available; None (unknown) when no
            # execution state was recovered — never a fabricated zero.
            "engine_executed": recovered["engine_executed"] if recovered is not None else None,
            "native_engine_invocations": recovered["native_engine_invocations"] if recovered is not None else None,
            "execution_state_recovered": bool(recovered is not None and recovered["execution_state_found"]),
            "execution_evidence_sources": recovered["evidence_sources"] if recovered is not None else [],
            "failing_stage": recovered["failing_stage"] if recovered is not None else "unknown",
            "harness_failure_report": report_filename,
            "exit_code": 2,
        }
        print(json.dumps(payload, sort_keys=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
