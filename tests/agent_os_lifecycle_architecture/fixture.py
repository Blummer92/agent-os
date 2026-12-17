"""A tiny, self-contained repository plus architecture package for exercising the checker.

The fixture is built from scratch in a temp directory so that no test depends on
the line numbers of the real tree. Every classification is represented once.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from scripts.agent_os_lifecycle_architecture import astindex as A
from scripts.agent_os_lifecycle_architecture.check import (
    EDGE_CLASSES,
    MODEL_FILE,
    NODE_STATUSES,
    SCHEMA,
    VIEW_IDS,
    VIEWS_FILE,
    Checker,
)
from scripts.agent_os_lifecycle_architecture.render import render_model, render_views

SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "example/fixture"
PKG = "docs/lc"

MOD_A = """\
def helper():
    return 1


def entry():
    return helper()


def target_in_tests():
    return 2


class Widget:
    def run(self):
        return entry()
"""

TEST_A = """\
from pkg.mod_a import target_in_tests


def test_target():
    assert target_in_tests() == 2
"""

WORKFLOW = (
    "name: wf\non: push\njobs:\n  j:\n    steps:\n      - run: python -m pkg.mod_a\n"
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _record(
    rid: str, provenance: str, status: str, artifact: str, **extra: Any
) -> dict[str, Any]:
    rec = {
        "id": rid,
        "task_id": "fixture-task",
        "execution_id": "fixture-exec",
        "attempt_number": 1,
        "repository": REPO,
        "commit_sha": SHA,
        "source_reference": "fixture",
        "timestamp": "2026-12-15T00:00:00Z",
        "producer": "fixture",
        "verification_status": status,
        "provenance": provenance,
        "summary": "fixture",
        "limitations": ["fixture only"],
        "artifact": artifact,
    }
    rec.update(extra)
    return rec


def build(tmp: Path) -> tuple[Path, Path]:
    repo = tmp / "repo"
    (repo / "pkg" / "tests").mkdir(parents=True)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "pkg" / "mod_a.py").write_text(MOD_A)
    (repo / "pkg" / "tests" / "test_a.py").write_text(TEST_A)
    (repo / ".github" / "workflows" / "wf.yml").write_text(WORKFLOW)
    package = repo / PKG
    (package / "evidence").mkdir(parents=True)

    facts = A.index_symbols(repo, "pkg/mod_a.py")
    symbols = []
    for n, qual in enumerate(("entry", "helper"), 1):
        f = facts[qual]
        symbols.append(
            {
                "id": f"S{n:03d}",
                "path": "pkg/mod_a.py",
                "qualname": qual,
                "kind": f.kind,
                "line": f.line,
                "signature": f.signature,
                "signature_sha256": f.signature_sha256,
            }
        )
    call = {
        "type": "call_site",
        "path": "pkg/mod_a.py",
        "caller": "entry",
        "callee": "helper",
        "line": A.call_lines(repo, "pkg/mod_a.py", "entry", "helper")[0],
    }
    text = {
        "type": "text_line",
        "path": ".github/workflows/wf.yml",
        "line": 6,
        "contains": "python -m pkg.mod_a",
    }
    steps = lambda *pairs: [{"view": v, "order": o} for v, o in pairs]  # noqa: E731

    def node(nid, status, evidence, **extra):
        base = {
            "id": nid,
            "kind": "component",
            "title": nid.upper(),
            "description": f"node {nid}",
            "status": status,
            "evidence": evidence,
            "symbols": extra.pop("symbols", []),
        }
        base.update(extra)
        return base

    nodes = [
        node("a", "SOURCE_REACHABLE", [call], symbols=["S001"]),
        node("b", "SOURCE_REACHABLE", [text]),
        node("c", "SOURCE_REACHABLE", [call], symbols=["S002"]),
        node(
            "d",
            "TEST_ONLY",
            [
                {
                    "type": "test_ref",
                    "path": "pkg/tests/test_a.py",
                    "test": "test_target",
                    "calls": "target_in_tests",
                },
                {"type": "no_production_reference", "name": "target_in_tests"},
            ],
        ),
        node(
            "e",
            "PROPOSED",
            [
                {"type": "absent_symbol", "name": "proposed_thing"},
                {"type": "external_ref", "evidence_id": "EV-2"},
            ],
        ),
    ]
    prod, gap = "production_architecture", "gap_analysis"
    seq = list(VIEW_IDS[1:4])
    edges = [
        {
            "id": "E001",
            "from": "a",
            "to": "b",
            "classification": "VERIFIED_STATIC",
            "label": "a calls b",
            "evidence": [call],
            "views": sorted([prod, *seq]),
            "steps": steps((seq[0], 1), (seq[1], 1), (seq[2], 1)),
        },
        {
            "id": "E002",
            "from": "b",
            "to": "c",
            "classification": "VERIFIED_RUNTIME",
            "label": "b runs c",
            "evidence": [{"type": "runtime_record", "evidence_id": "EV-1"}],
            "views": sorted([prod, seq[0]]),
            "steps": steps((seq[0], 2)),
        },
        {
            "id": "E003",
            "from": "c",
            "to": "d",
            "classification": "TEST_ONLY",
            "label": "c reaches d in tests",
            "evidence": [
                {
                    "type": "test_ref",
                    "path": "pkg/tests/test_a.py",
                    "test": "test_target",
                    "calls": "target_in_tests",
                },
                {"type": "no_production_reference", "name": "target_in_tests"},
            ],
            "views": [gap],
        },
        {
            "id": "E004",
            "from": "d",
            "to": "e",
            "classification": "PROPOSED",
            "label": "d feeds e",
            "evidence": [
                {"type": "absent_symbol", "name": "proposed_thing"},
                {"type": "external_ref", "evidence_id": "EV-2"},
            ],
            "views": [gap],
        },
        {
            "id": "E005",
            "from": "e",
            "to": "a",
            "classification": "MISSING",
            "label": "e must reach a",
            "evidence": [{"type": "file_absent", "path": "pkg/missing_join.py"}],
            "views": [gap],
            "owner": "Owner",
            "next_action": "write the join",
        },
        {
            "id": "E006",
            "from": "a",
            "to": "c",
            "classification": "UNVERIFIED",
            "label": "a may reach c",
            "evidence": [],
            "views": [gap],
            "reason": "not observable from source",
        },
    ]
    deployment = [
        {
            "id": "env1",
            "title": "Env",
            "status": "UNVERIFIED",
            "reason": "not observed",
            "evidence": [],
            "instances": [
                {
                    "id": "rt1",
                    "title": "Runtime",
                    "status": "UNVERIFIED",
                    "reason": "not observed",
                    "evidence": [],
                    "of": ["a"],
                }
            ],
        }
    ]
    manifest = {
        "schema": SCHEMA,
        "baseline": {
            "repository": REPO,
            "commit_sha": SHA,
            "ref": "main",
            "captured_utc": "2026-12-15T00:00:00Z",
        },
        "production_roots": ["pkg"],
        "classifications": list(EDGE_CLASSES),
        "node_statuses": list(NODE_STATUSES),
        "views": list(VIEW_IDS),
        "symbols": symbols,
        "nodes": nodes,
        "edges": edges,
        "deployment": deployment,
    }
    artifacts = {"ev1.json": "{}\n", "ev2.json": "{}\n", "ev3.json": "{}\n"}
    for name, body in artifacts.items():
        (package / "evidence" / name).write_text(body)
    records = [
        _record(
            "EV-1", "REAL_GITHUB_EXECUTION", "VERIFIED", "ev1.json", supports=["E002"]
        ),
        _record(
            "EV-2",
            "NOT_VERIFIED",
            "NOT_VERIFIED",
            "ev2.json",
            execution_id="NOT_EXECUTED",
            supports=["node:e", "E004"],
        ),
        _record("EV-3", "LOCAL_REPLAY", "VERIFIED", "ev3.json"),
    ]
    for rec in records:
        rec["artifact_sha256"] = _digest(artifacts[rec["artifact"]])
    save(package, manifest, records)
    return repo, package


def save(
    package: Path,
    manifest: dict[str, Any],
    records: list[dict[str, Any]] | None = None,
    *,
    render: bool = True,
) -> None:
    (package / "evidence-manifest.json").write_text(
        json.dumps(manifest, indent=1) + "\n"
    )
    if records is not None:
        index = {"schema": "agent-os-lifecycle-evidence/1", "records": records}
        (package / "evidence" / "evidence-index.json").write_text(
            json.dumps(index, indent=1) + "\n"
        )
    if render:
        (package / MODEL_FILE).write_text(render_model(manifest))
        (package / VIEWS_FILE).write_text(render_views(manifest))


def load(package: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    manifest = json.loads((package / "evidence-manifest.json").read_text())
    records = json.loads((package / "evidence" / "evidence-index.json").read_text())[
        "records"
    ]
    return manifest, records


def mutate(
    package: Path,
    change: Callable[[dict[str, Any], list[dict[str, Any]]], None],
    *,
    render: bool = True,
) -> None:
    manifest, records = load(package)
    manifest, records = copy.deepcopy(manifest), copy.deepcopy(records)
    change(manifest, records)
    save(package, manifest, records, render=render)


def run(
    repo: Path,
    package: Path,
    *,
    strict: bool = False,
    compiled: dict[str, Any] | None = None,
):
    return Checker(repo, package, strict=strict).run(compiled=compiled)


def codes(findings, severity: str | None = None) -> set[str]:
    return {f.code for f in findings if severity is None or f.severity == severity}
