"""Verify the lifecycle architecture package against the repository, offline.

Hard failures (``error``) mean a claim is now false or unsupported: a symbol
vanished, a TEST_ONLY symbol gained a production caller, a PROPOSED symbol
landed on main, a generated file was hand-edited, an evidence record is
malformed. Soft findings (``warn``) mean only that a pinned line number moved;
``--strict`` promotes them. ``--write`` refreshes observed line numbers and
regenerates the LikeC4 files; it never changes a classification.

Usage: python -m scripts.agent_os_lifecycle_architecture.check [--package DIR]
       [--strict] [--write] [--rebaseline] [--compiled-model FILE] [--git-pin]
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from . import astindex as A
from .render import GAP_CLASSES, VERIFIED_CLASSES, kind_of, render_model, render_views

SCHEMA = "agent-os-lifecycle-architecture/1"
DEFAULT_PACKAGE = "08_Tooling/agent-os-execution-service/docs/unified_lifecycle"
EDGE_CLASSES = (
    "VERIFIED_STATIC",
    "VERIFIED_RUNTIME",
    "TEST_ONLY",
    "PROPOSED",
    "MISSING",
    "UNVERIFIED",
)
NODE_STATUSES = ("SOURCE_REACHABLE", "TEST_ONLY", "PROPOSED", "MISSING", "EXTERNAL")
VIEW_IDS = (
    "production_architecture",
    "issue_to_pr_sequence",
    "ci_debugging_loop",
    "lesson_writing_lifecycle",
    "deployment_trust_boundaries",
    "gap_analysis",
)
PROVENANCE = (
    "REAL_PROVIDER_EXECUTION",
    "REAL_GITHUB_EXECUTION",
    "LOCAL_REPLAY",
    "MOCKED_TEST",
    "STATIC_INSPECTION",
    "NOT_VERIFIED",
)
REAL = ("REAL_PROVIDER_EXECUTION", "REAL_GITHUB_EXECUTION")
VERIFICATION = ("VERIFIED", "PARTIAL", "NOT_VERIFIED")
RECORD_FIELDS = (
    "id",
    "task_id",
    "execution_id",
    "attempt_number",
    "repository",
    "commit_sha",
    "source_reference",
    "timestamp",
    "producer",
    "verification_status",
    "provenance",
)
ABSENCE_TYPES = (
    "absent_symbol",
    "file_absent",
    "no_production_reference",
    "callers_exact",
    "workflow_refs",
)
TEXT_SOURCE_SUFFIXES = (".py", ".yml", ".yaml", ".sh", ".toml", ".json", ".c4")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MODEL_FILE, VIEWS_FILE = "model.generated.c4", "views.generated.c4"


@dataclass(frozen=True)
class Finding:
    severity: str  # "error" | "warn"
    code: str
    where: str
    message: str

    def __str__(self) -> str:
        return (
            f"{self.severity.upper():5s} {self.code:28s} {self.where}: {self.message}"
        )


class Checker:
    def __init__(self, repo: Path, package: Path, *, strict: bool = False) -> None:
        self.repo, self.package, self.strict = repo, package, strict
        self.findings: list[Finding] = []
        self.manifest: dict[str, Any] = {}
        self.records: dict[str, Mapping[str, Any]] = {}

    # ------------------------------------------------------------ plumbing
    def add(self, severity: str, code: str, where: str, message: str) -> None:
        if severity == "warn" and self.strict:
            severity = "error"
        self.findings.append(Finding(severity, code, where, message))

    def error(self, code: str, where: str, message: str) -> None:
        self.add("error", code, where, message)

    def warn(self, code: str, where: str, message: str) -> None:
        self.add("warn", code, where, message)

    @property
    def roots(self) -> tuple[str, ...]:
        return tuple(self.manifest.get("production_roots", ()))

    # ------------------------------------------------------------ loading
    def load(self) -> bool:
        path = self.package / "evidence-manifest.json"
        try:
            self.manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.error("MANIFEST_UNREADABLE", str(path), str(exc))
            return False
        index_path = self.package / "evidence" / "evidence-index.json"
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
            self.records = {
                r.get("id"): r for r in index.get("records", []) if isinstance(r, dict)
            }
        except (OSError, ValueError) as exc:
            self.error("EVIDENCE_INDEX_UNREADABLE", str(index_path), str(exc))
        return True

    # ------------------------------------------------------------ structure
    def check_structure(self) -> None:
        m = self.manifest
        if m.get("schema") != SCHEMA:
            self.error("SCHEMA", "manifest", f"schema must be {SCHEMA}")
        base = m.get("baseline", {})
        if not HEX40.match(str(base.get("commit_sha", ""))):
            self.error(
                "BASELINE_SHA", "baseline", "commit_sha must be a full 40-hex SHA"
            )
        if not ISO_UTC.match(str(base.get("captured_utc", ""))):
            self.error("BASELINE_TIME", "baseline", "captured_utc must be ISO-8601 UTC")
        if tuple(m.get("classifications", ())) != EDGE_CLASSES:
            self.error("VOCAB", "classifications", "classification vocabulary changed")
        if tuple(m.get("views", ())) != VIEW_IDS:
            self.error("VOCAB", "views", f"views must be exactly {list(VIEW_IDS)}")
        symbols = {s["id"]: s for s in m.get("symbols", [])}
        if len(symbols) != len(m.get("symbols", [])):
            self.error("DUP_SYMBOL", "symbols", "duplicate symbol ids")
        node_ids = [n["id"] for n in m.get("nodes", [])]
        if len(set(node_ids)) != len(node_ids):
            self.error("DUP_NODE", "nodes", "duplicate node ids")
        edge_ids = [e["id"] for e in m.get("edges", [])]
        if len(set(edge_ids)) != len(edge_ids):
            self.error("DUP_EDGE", "edges", "duplicate edge ids")
        pairs: set[tuple[str, str]] = set()
        for edge in m.get("edges", []):
            where = edge["id"]
            for end in ("from", "to"):
                if edge[end] not in node_ids:
                    self.error(
                        "EDGE_ENDPOINT", where, f"{end}={edge[end]} is not a node"
                    )
            if (edge["from"], edge["to"]) in pairs:
                self.error(
                    "DUP_EDGE_PAIR",
                    where,
                    "two edges share endpoints; LikeC4 steps would be ambiguous",
                )
            pairs.add((edge["from"], edge["to"]))
            if edge["classification"] not in EDGE_CLASSES:
                self.error(
                    "EDGE_CLASS",
                    where,
                    f"unknown classification {edge['classification']}",
                )
            for view in edge.get("views", []):
                if view not in VIEW_IDS:
                    self.error("EDGE_VIEW", where, f"unknown view {view}")
            for step in edge.get("steps", []):
                if step["view"] not in edge.get("views", []):
                    self.error(
                        "STEP_VIEW",
                        where,
                        f"step view {step['view']} missing from edge views",
                    )
            in_prod = "production_architecture" in edge.get("views", [])
            in_gap = "gap_analysis" in edge.get("views", [])
            if (
                edge["classification"] in VERIFIED_CLASSES
                and not in_prod
                or edge["classification"] not in VERIFIED_CLASSES
                and in_prod
            ):
                self.error(
                    "VIEW_CLASS",
                    where,
                    "production_architecture holds exactly the VERIFIED_* edges",
                )
            if (
                edge["classification"] in GAP_CLASSES
                and not in_gap
                or edge["classification"] not in GAP_CLASSES
                and in_gap
            ):
                self.error(
                    "VIEW_CLASS",
                    where,
                    "gap_analysis holds exactly the MISSING/PROPOSED/TEST_ONLY/UNVERIFIED edges",
                )
        for view in (
            "issue_to_pr_sequence",
            "ci_debugging_loop",
            "lesson_writing_lifecycle",
        ):
            orders = [
                s["order"]
                for e in m.get("edges", [])
                for s in e.get("steps", [])
                if s["view"] == view
            ]
            if len(orders) != len(set(orders)):
                self.error("STEP_ORDER", view, "duplicate step order")
            if not orders:
                self.error("STEP_ORDER", view, "sequence view has no steps")
        for node in m.get("nodes", []):
            if node["kind"] != "system" and node.get("status") not in NODE_STATUSES:
                self.error(
                    "NODE_STATUS", node["id"], f"unknown status {node.get('status')}"
                )
            for sid in node.get("symbols", []):
                if sid not in symbols:
                    self.error("NODE_SYMBOL", node["id"], f"unknown symbol {sid}")

    # ------------------------------------------------------------ symbols
    def check_symbols(self) -> None:
        for sym in self.manifest.get("symbols", []):
            where = f"{sym['id']} {sym['path']}::{sym['qualname']}"
            if not (self.repo / sym["path"]).is_file():
                self.error("SYMBOL_FILE_MISSING", where, "file does not exist")
                continue
            try:
                facts = A.index_symbols(self.repo, sym["path"])
            except SyntaxError as exc:
                self.error("SYMBOL_PARSE", where, str(exc))
                continue
            fact = facts.get(sym["qualname"])
            if fact is None:
                self.error("SYMBOL_MISSING", where, "definition no longer exists")
                continue
            if fact.signature_sha256 != sym["signature_sha256"]:
                self.error("SYMBOL_SIGNATURE_CHANGED", where, f"now: {fact.signature}")
            if fact.line != sym["line"]:
                self.warn(
                    "SYMBOL_STALE_LINE",
                    where,
                    f"pinned line {sym['line']}, now {fact.line}",
                )

    # ------------------------------------------------------------ evidence
    def verify_evidence(self, ev: Mapping[str, Any], where: str, *, key: str) -> None:
        kind = ev.get("type")
        symbols = {s["id"]: s for s in self.manifest.get("symbols", [])}
        if kind == "symbol":
            if ev.get("symbol") not in symbols:
                self.error(
                    "EVIDENCE_SYMBOL", where, f"unknown symbol {ev.get('symbol')}"
                )
        elif kind == "call_site":
            self._call_site(ev, where)
        elif kind == "text_line":
            self._text_line(ev, where)
        elif kind == "workflow_refs":
            found = sorted(
                p.relative_to(self.repo).as_posix()
                for p in sorted((self.repo / ".github" / "workflows").glob("*.y*ml"))
                if ev["needle"] in p.read_text(encoding="utf-8")
            )
            if found != sorted(ev["files"]):
                self.error(
                    "WORKFLOW_REFS",
                    where,
                    f"{ev['needle']!r} found in {found}, manifest says {sorted(ev['files'])}",
                )
        elif kind == "no_production_reference":
            refs = A.references(self.repo, self.roots, ev["name"])
            if refs:
                self.error(
                    "NOREF_VIOLATED",
                    where,
                    f"{ev['name']} now referenced in production at {refs[:3]}",
                )
        elif kind == "absent_symbol":
            defs = A.definitions(self.repo, self.roots, ev["name"])
            if defs:
                self.error(
                    "ABSENT_VIOLATED", where, f"{ev['name']} now defined at {defs[:3]}"
                )
        elif kind == "file_absent":
            if (self.repo / ev["path"]).exists():
                self.error("FILE_ABSENT_VIOLATED", where, f"{ev['path']} now exists")
        elif kind == "callers_exact":
            got = sorted(
                {
                    (p, q)
                    for p, q, _ in A.callers_of(self.repo, self.roots, ev["callee"])
                }
            )
            want = sorted(tuple(x) for x in ev["callers"])
            if got != want:
                self.error(
                    "CALLERS_CHANGED",
                    where,
                    f"{ev['callee']}: production callers now {got}",
                )
        elif kind == "test_ref":
            self._test_ref(ev, where)
        elif kind == "runtime_record":
            record = self.records.get(ev.get("evidence_id"))
            if record is None:
                self.error(
                    "EVIDENCE_RECORD",
                    where,
                    f"no evidence record {ev.get('evidence_id')}",
                )
            else:
                self._bound(record, key, where)
                if (
                    record.get("provenance") not in REAL
                    or record.get("verification_status") != "VERIFIED"
                ):
                    self.error(
                        "RUNTIME_NOT_REAL",
                        where,
                        f"{record.get('id')} is {record.get('provenance')}/{record.get('verification_status')}, not a verified real execution",
                    )
        elif kind == "external_ref":
            record = self.records.get(ev.get("evidence_id"))
            if record is None:
                self.error(
                    "EVIDENCE_RECORD",
                    where,
                    f"no evidence record {ev.get('evidence_id')}",
                )
            else:
                self._bound(record, key, where)
        else:
            self.error("EVIDENCE_TYPE", where, f"unknown evidence type {kind!r}")

    def _bound(self, record: Mapping[str, Any], key: str, where: str) -> None:
        """A record only supports the claims it names; citing it elsewhere is unsupported."""
        if key not in record.get("supports", []):
            self.error(
                "EVIDENCE_UNBOUND",
                where,
                f"record {record.get('id')} does not list {key} in supports",
            )

    def _call_site(self, ev: Mapping[str, Any], where: str) -> None:
        path = ev["path"]
        if not (self.repo / path).is_file():
            self.error("CALL_SITE_FILE", where, f"{path} does not exist")
            return
        if not A.is_production_path(path):
            self.error("CALL_SITE_TEST_PATH", where, f"{path} is not production code")
        lines = A.call_lines(self.repo, path, ev["caller"], ev["callee"])
        if not lines:
            self.error(
                "CALL_SITE_MISSING",
                where,
                f"{ev['caller']} no longer calls {ev['callee']}",
            )
        elif ev["line"] not in lines:
            self.warn(
                "CALL_SITE_MOVED", where, f"pinned line {ev['line']}, now {lines}"
            )

    def _text_line(self, ev: Mapping[str, Any], where: str) -> None:
        if (
            not A.is_production_path(ev["path"])
            or Path(ev["path"]).suffix.lower() not in TEXT_SOURCE_SUFFIXES
        ):
            self.error(
                "TEXT_NOT_SOURCE",
                where,
                f"{ev['path']} is a test, fixture or document, not a source or workflow file",
            )
        path = self.repo / ev["path"]
        if not path.is_file():
            self.error("TEXT_FILE", where, f"{ev['path']} does not exist")
            return
        text = path.read_text(encoding="utf-8").splitlines()
        if 1 <= ev["line"] <= len(text) and ev["contains"] in text[ev["line"] - 1]:
            return
        if any(ev["contains"] in line for line in text):
            self.warn(
                "TEXT_MOVED",
                where,
                f"{ev['contains']!r} no longer on line {ev['line']}",
            )
        else:
            self.error(
                "TEXT_MISSING", where, f"{ev['contains']!r} not found in {ev['path']}"
            )

    def _test_ref(self, ev: Mapping[str, Any], where: str) -> None:
        path = self.repo / ev["path"]
        if A.is_production_path(ev["path"]):
            self.error("TEST_REF_PATH", where, f"{ev['path']} is not a test file")
        if not path.is_file():
            self.error("TEST_REF_FILE", where, f"{ev['path']} does not exist")
            return
        node = A.find_def_node(self.repo, ev["path"], ev["test"])
        if node is None:
            self.error("TEST_REF_MISSING", where, f"test {ev['test']} not found")
            return
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                func = inner.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute) else None
                )
                if name == ev["calls"]:
                    return
        self.error(
            "TEST_REF_NO_CALL", where, f"{ev['test']} does not call {ev['calls']}"
        )

    # ------------------------------------------------------------ claims
    def check_claim(
        self, claim: Mapping[str, Any], status: str, where: str, key: str
    ) -> None:
        evidence = claim.get("evidence", [])
        types = {e.get("type") for e in evidence}
        for ev in evidence:
            try:
                self.verify_evidence(ev, where, key=key)
            except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
                self.error("PARSE_ERROR", where, f"cited file cannot be parsed: {exc}")
        if status in ("VERIFIED_STATIC", "SOURCE_REACHABLE"):
            if not types & {"call_site", "text_line"}:
                self.error(
                    "RULE_STATIC", where, f"{status} needs a call_site or text_line"
                )
            if (
                status == "VERIFIED_STATIC"
                and types & {"runtime_record"}
                and not types & {"call_site", "text_line"}
            ):
                self.error(
                    "RULE_STATIC",
                    where,
                    "VERIFIED_STATIC cannot rest on a runtime record",
                )
        elif status == "VERIFIED_RUNTIME":
            if "runtime_record" not in types:
                self.error(
                    "RULE_RUNTIME",
                    where,
                    "VERIFIED_RUNTIME needs a runtime_record with real provenance",
                )
        elif status == "TEST_ONLY":
            if "test_ref" not in types or "no_production_reference" not in types:
                self.error(
                    "RULE_TEST_ONLY",
                    where,
                    "TEST_ONLY needs test_ref and no_production_reference",
                )
        elif status == "PROPOSED":
            if "absent_symbol" not in types or "external_ref" not in types:
                self.error(
                    "RULE_PROPOSED",
                    where,
                    "PROPOSED needs absent_symbol and external_ref",
                )
        elif status == "MISSING":
            if not types & set(ABSENCE_TYPES):
                self.error("RULE_MISSING", where, "MISSING needs an absence assertion")
            if not claim.get("owner") or not claim.get("next_action"):
                self.error("RULE_MISSING", where, "MISSING needs owner and next_action")
        elif status in ("UNVERIFIED", "EXTERNAL"):
            if not str(claim.get("reason", "")).strip():
                self.error("RULE_REASON", where, f"{status} needs a reason")

    def _names(self, node_id: str) -> set[str]:
        """Last segments of the qualnames of a node's symbols; the names its code answers to."""
        symbols = {s["id"]: s for s in self.manifest["symbols"]}
        node = next((n for n in self.manifest["nodes"] if n["id"] == node_id), {})
        return {
            symbols[i]["qualname"].split(".")[-1]
            for i in node.get("symbols", [])
            if i in symbols
        }

    def check_anchors(
        self, claim: Mapping[str, Any], where: str, *, source: str, target: str
    ) -> None:
        """A call site must touch the claim it supports.

        A hop of a multi-step chain may sit between the two nodes, so the rule is
        that its caller or its callee is one of the names the edge's own endpoints
        answer to. A call site that touches neither endpoint is unrelated evidence.
        """
        anchors = self._names(source) | self._names(target)
        for ev in claim.get("evidence", []):
            if ev.get("type") != "call_site":
                continue
            if not (set(ev["caller"].split(".")) & anchors or ev["callee"] in anchors):
                self.error(
                    "EVIDENCE_NOT_ANCHORED",
                    where,
                    f"call_site {ev['caller']} -> {ev['callee']} touches neither endpoint's symbols ({sorted(anchors)})",
                )

    def check_claims(self) -> None:
        for node in self.manifest.get("nodes", []):
            if node["kind"] != "system":
                key = f"node:{node['id']}"
                self.check_claim(node, node["status"], f"node {node['id']}", key)
                self.check_anchors(
                    node, f"node {node['id']}", source=node["id"], target=node["id"]
                )
        for edge in self.manifest.get("edges", []):
            self.check_claim(
                edge, edge["classification"], f"edge {edge['id']}", edge["id"]
            )
            self.check_anchors(
                edge, f"edge {edge['id']}", source=edge["from"], target=edge["to"]
            )
        node_ids = {n["id"] for n in self.manifest.get("nodes", [])}
        for env in self.manifest.get("deployment", []):
            self.check_claim(
                env, env["status"], f"deployment {env['id']}", f"dep:{env['id']}"
            )
            for inst in env.get("instances", []):
                self.check_claim(
                    inst,
                    inst["status"],
                    f"deployment {env['id']}.{inst['id']}",
                    f"dep:{env['id']}.{inst['id']}",
                )
                for target in inst.get("of", []):
                    if target not in node_ids:
                        self.error(
                            "DEPLOY_TARGET",
                            f"{env['id']}.{inst['id']}",
                            f"unknown node {target}",
                        )

    def claim_keys(self) -> set[str]:
        keys = {
            f"node:{n['id']}"
            for n in self.manifest.get("nodes", [])
            if n["kind"] != "system"
        }
        keys |= {e["id"] for e in self.manifest.get("edges", [])}
        for env in self.manifest.get("deployment", []):
            keys.add(f"dep:{env['id']}")
            keys |= {f"dep:{env['id']}.{i['id']}" for i in env.get("instances", [])}
        return keys

    # ------------------------------------------------------------ generated files
    def check_rendered(self) -> None:
        for name, render in ((MODEL_FILE, render_model), (VIEWS_FILE, render_views)):
            path = self.package / name
            try:
                committed = path.read_text(encoding="utf-8")
            except OSError:
                self.error("RENDER_MISSING", name, "generated file missing")
                continue
            if committed != render(self.manifest):
                self.error(
                    "RENDER_DRIFT",
                    name,
                    "differs from render(manifest); run with --write",
                )
        text = (
            (self.package / VIEWS_FILE).read_text(encoding="utf-8")
            if (self.package / VIEWS_FILE).is_file()
            else ""
        )
        declared = set(
            re.findall(
                r"^\s*(?:dynamic view|deployment view|view)\s+([A-Za-z_][\w-]*)",
                text,
                re.M,
            )
        )
        if declared != set(VIEW_IDS):
            self.error(
                "VIEWS_DECLARED",
                "views",
                f"declared {sorted(declared)} != required {sorted(VIEW_IDS)}",
            )

    # ------------------------------------------------------------ evidence index
    def check_index(self) -> None:
        base = self.manifest.get("baseline", {})
        for rid, record in self.records.items():
            where = f"record {rid}"
            missing = [f for f in RECORD_FIELDS if f not in record]
            if missing:
                self.error("RECORD_FIELDS", where, f"missing {missing}")
                continue
            if record["provenance"] not in PROVENANCE:
                self.error(
                    "RECORD_PROVENANCE",
                    where,
                    f"unknown provenance {record['provenance']}",
                )
            if record["verification_status"] not in VERIFICATION:
                self.error(
                    "RECORD_STATUS",
                    where,
                    f"unknown verification_status {record['verification_status']}",
                )
            if not HEX40.match(str(record["commit_sha"])) or not ISO_UTC.match(
                str(record["timestamp"])
            ):
                self.error("RECORD_FORMAT", where, "commit_sha or timestamp malformed")
            if (
                type(record["attempt_number"]) is not int
                or record["attempt_number"] < 1
            ):
                self.error(
                    "RECORD_FORMAT", where, "attempt_number must be a positive int"
                )
            receipt = record.get("provider_receipt") or {}
            if record["provenance"] == "REAL_PROVIDER_EXECUTION" and not (
                receipt.get("response_id") and receipt.get("provider")
            ):
                self.error(
                    "PROVIDER_RECEIPT",
                    where,
                    "REAL_PROVIDER_EXECUTION requires provider_receipt.response_id and .provider; never fabricate",
                )
            if record["provenance"] == "NOT_VERIFIED":
                if record["verification_status"] == "VERIFIED":
                    self.error(
                        "RECORD_CONTRADICTION",
                        where,
                        "NOT_VERIFIED provenance cannot be VERIFIED",
                    )
                if record["execution_id"] != "NOT_EXECUTED" or record.get(
                    "provider_receipt"
                ):
                    self.error(
                        "RECORD_CONTRADICTION",
                        where,
                        "a NOT_VERIFIED record has no execution and no receipt",
                    )
            unknown = set(record.get("supports", [])) - self.claim_keys()
            if unknown:
                self.error(
                    "SUPPORTS_UNKNOWN",
                    where,
                    f"supports names claims that do not exist: {sorted(unknown)}",
                )
            if (
                record["provenance"]
                in ("STATIC_INSPECTION", "LOCAL_REPLAY", "MOCKED_TEST")
                and record["verification_status"] == "VERIFIED"
                and not record.get("limitations")
            ):
                self.error(
                    "RECORD_LIMITS", where, "local evidence must state its limitations"
                )
            if base and record["repository"] != base.get("repository"):
                self.error("RECORD_REPO", where, "repository differs from baseline")
            if base and record["commit_sha"] != base.get("commit_sha"):
                self.error(
                    "RECORD_SHA",
                    where,
                    "commit_sha differs from the manifest baseline; evidence is never reused across SHAs",
                )
            artifact = record.get("artifact")
            if not artifact:
                self.error("RECORD_ARTIFACT", where, "record has no artifact payload")
                continue
            target = (self.package / "evidence" / artifact).resolve()
            if (self.package / "evidence").resolve() not in target.parents:
                self.error(
                    "RECORD_ARTIFACT",
                    where,
                    "artifact path escapes the evidence directory",
                )
            elif not target.is_file():
                self.error("RECORD_ARTIFACT", where, f"artifact {artifact} is missing")
            elif hashlib.sha256(target.read_bytes()).hexdigest() != record.get(
                "artifact_sha256"
            ):
                self.error(
                    "RECORD_DIGEST",
                    where,
                    f"artifact {artifact} does not match artifact_sha256",
                )

    # ------------------------------------------------------------ git pin
    def check_git_pin(self) -> None:
        sha = self.manifest["baseline"]["commit_sha"]
        probe = subprocess.run(
            ["git", "-C", str(self.repo), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True,
        )
        if probe.returncode != 0:
            self.error(
                "PIN_UNAVAILABLE",
                "baseline",
                f"commit {sha[:12]} is not in this clone, so the pinned links cannot be verified; fetch it or omit --git-pin",
            )
            return
        for sym in self.manifest["symbols"]:
            blob = subprocess.run(
                ["git", "-C", str(self.repo), "show", f"{sha}:{sym['path']}"],
                capture_output=True,
                text=True,
            )
            if blob.returncode != 0:
                self.error("PIN_FILE", sym["id"], f"{sym['path']} absent at {sha[:12]}")
                continue
            try:
                tree = ast.parse(blob.stdout)
            except SyntaxError:
                self.error(
                    "PIN_PARSE",
                    sym["id"],
                    f"{sym['path']} does not parse at {sha[:12]}",
                )
                continue
            lines = {q: n.lineno for q, n in A._walk_defs(tree)}
            if lines.get(sym["qualname"]) != sym["line"]:
                self.error(
                    "PIN_LINE",
                    sym["id"],
                    f"{sym['qualname']} is at {lines.get(sym['qualname'])} in {sha[:12]}, link says {sym['line']}",
                )

    # ------------------------------------------------------------ compiled model
    def check_compiled(self, model: Mapping[str, Any]) -> None:
        check_compiled_model(self.manifest, model, self)

    def run(
        self, *, git_pin: bool = False, compiled: Mapping[str, Any] | None = None
    ) -> list[Finding]:
        if not self.load():
            return self.findings
        self.check_structure()
        self.check_index()
        self.check_symbols()
        self.check_claims()
        self.check_rendered()
        if git_pin:
            self.check_git_pin()
        if compiled is not None:
            self.check_compiled(compiled)
        return self.findings


def check_compiled_model(
    manifest: Mapping[str, Any], model: Mapping[str, Any], sink: "Checker | None" = None
) -> list[Finding]:
    """Compare ``likec4 export json`` output with the manifest (edges, kinds, endpoints, views)."""
    findings: list[Finding] = []

    def fail(code: str, where: str, message: str) -> None:
        finding = Finding("error", code, where, message)
        findings.append(finding)
        if sink is not None:
            sink.findings.append(finding)

    compiled = {}
    for rel in model.get("relations", {}).values():
        meta = rel.get("metadata") or {}
        if meta.get("edge_id"):
            compiled[meta["edge_id"]] = rel
    for edge in manifest["edges"]:
        rel = compiled.pop(edge["id"], None)
        if rel is None:
            fail(
                "COMPILED_EDGE_MISSING",
                edge["id"],
                "edge not present in compiled model",
            )
            continue
        meta = rel.get("metadata") or {}
        if (
            rel.get("kind") != kind_of(edge["classification"])
            or meta.get("classification") != edge["classification"]
        ):
            fail(
                "COMPILED_EDGE_KIND",
                edge["id"],
                f"compiled kind {rel.get('kind')} / {meta.get('classification')}",
            )
        if (
            rel["source"]["model"] != edge["from"]
            or rel["target"]["model"] != edge["to"]
        ):
            fail(
                "COMPILED_EDGE_ENDS",
                edge["id"],
                f"compiled {rel['source']['model']} -> {rel['target']['model']}",
            )
    for edge_id in compiled:
        fail("COMPILED_EDGE_EXTRA", edge_id, "compiled edge has no manifest entry")
    elements = model.get("elements", {})
    for node in manifest["nodes"]:
        if node["id"] not in elements:
            fail(
                "COMPILED_NODE_MISSING",
                node["id"],
                "node not present in compiled model",
            )
    views = set(model.get("views", {})) - {
        "index"
    }  # LikeC4 adds an implicit overview view
    if views != set(manifest["views"]):
        fail(
            "COMPILED_VIEWS",
            "views",
            f"compiled {sorted(views)} != manifest {sorted(manifest['views'])}",
        )
    return findings


# ---------------------------------------------------------------- write mode
def write_package(repo: Path, package: Path, *, rebaseline: bool = False) -> list[str]:
    """Refresh observed fields and regenerate the LikeC4 files. Classifications are never touched."""
    path = package / "evidence-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    notes: list[str] = []
    for sym in manifest["symbols"]:
        fact = A.index_symbols(repo, sym["path"]).get(sym["qualname"])
        if fact is None:
            raise SystemExit(
                f"{sym['path']}::{sym['qualname']} no longer exists; edit the manifest by hand"
            )
        if fact.signature_sha256 != sym["signature_sha256"]:
            if not rebaseline:
                raise SystemExit(
                    f"signature of {sym['qualname']} changed; review it, then use --rebaseline"
                )
            sym["signature"], sym["signature_sha256"] = (
                fact.signature,
                fact.signature_sha256,
            )
        if fact.line != sym["line"]:
            notes.append(f"{sym['id']} {sym['qualname']}: {sym['line']} -> {fact.line}")
            sym["line"] = fact.line

    def refresh(evidence: list[dict[str, Any]]) -> None:
        for ev in evidence:
            if ev["type"] == "call_site":
                lines = A.call_lines(repo, ev["path"], ev["caller"], ev["callee"])
                if lines and ev["line"] not in lines:
                    notes.append(
                        f"call {ev['caller']}->{ev['callee']}: {ev['line']} -> {lines[0]}"
                    )
                    ev["line"] = lines[0]
            elif ev["type"] == "text_line":
                text = (repo / ev["path"]).read_text(encoding="utf-8").splitlines()
                if not (
                    1 <= ev["line"] <= len(text)
                    and ev["contains"] in text[ev["line"] - 1]
                ):
                    hits = [
                        i for i, line in enumerate(text, 1) if ev["contains"] in line
                    ]
                    if hits:
                        notes.append(f"text {ev['path']}: {ev['line']} -> {hits[0]}")
                        ev["line"] = hits[0]

    for collection in (manifest["nodes"], manifest["edges"]):
        for item in collection:
            refresh(item.get("evidence", []))
    for env in manifest["deployment"]:
        refresh(env.get("evidence", []))
        for inst in env["instances"]:
            refresh(inst.get("evidence", []))
    if rebaseline:
        head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        manifest["baseline"]["commit_sha"] = head
        notes.append(f"baseline -> {head}")
    path.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    (package / MODEL_FILE).write_text(render_model(manifest), encoding="utf-8")
    (package / VIEWS_FILE).write_text(render_views(manifest), encoding="utf-8")
    return notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", default=".", help="repository root (default: cwd)")
    parser.add_argument("--package", default=DEFAULT_PACKAGE)
    parser.add_argument(
        "--strict", action="store_true", help="treat moved line numbers as errors"
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="refresh observed lines and regenerate LikeC4 files",
    )
    parser.add_argument(
        "--rebaseline",
        action="store_true",
        help="with --write: accept signature changes and move the pin to HEAD",
    )
    parser.add_argument(
        "--git-pin",
        action="store_true",
        help="re-read pinned lines from the baseline commit when available",
    )
    parser.add_argument(
        "--compiled-model", help="JSON from `likec4 export json` to cross-check"
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    package = (repo / args.package).resolve()
    if args.write:
        for note in write_package(repo, package, rebaseline=args.rebaseline):
            print("updated", note)
    compiled = (
        json.loads(Path(args.compiled_model).read_text(encoding="utf-8"))
        if args.compiled_model
        else None
    )
    checker = Checker(repo, package, strict=args.strict)
    findings = checker.run(git_pin=args.git_pin, compiled=compiled)
    for finding in findings:
        print(finding)
    errors = sum(1 for f in findings if f.severity == "error")
    warns = len(findings) - errors
    manifest = checker.manifest
    print(
        f"lifecycle-architecture: {len(manifest.get('nodes', []))} nodes, {len(manifest.get('edges', []))} edges, "
        f"{len(manifest.get('symbols', []))} symbols, {errors} error(s), {warns} warning(s)"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
