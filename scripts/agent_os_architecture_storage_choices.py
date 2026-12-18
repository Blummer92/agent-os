"""Source-pinned Scheduler storage decision overlay for the existing LikeC4 map.

This is a bounded, read-only architecture investigation. It consumes the same
immutable Git commit as agent_os_architecture_live, performs no cloud/GitHub
writes, and never treats a proposed backend as an installed execution service.
"""
from __future__ import annotations

import ast
from hashlib import sha256
import json
import subprocess
from typing import Callable

from scripts import agent_os_architecture_live as live

SCHEMA = "agent-os-architecture-storage-options/v1"
# Exact existing entrypoints, not a second call graph or a replacement Scheduler.
ANCHORS: dict[str, tuple[str, str, str, str]] = {
    "scheduler": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py",
        "Executor.execute", "python", "Existing Scheduler Executor",
    ),
    "store": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py",
        "SQLiteRepository", "python", "Canonical SQLiteRepository",
    ),
    "claim": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py",
        "SQLiteRepository.try_claim_execution", "python", "Atomic one-use task claim",
    ),
    "launch_reservation": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py",
        "SQLiteRepository.reserve_coding_worker_launch", "python",
        "One-use coding worker reservation",
    ),
    "recovery": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py",
        "SQLiteRepository.read_unconfirmed_coding_worker_claim", "python",
        "Unconfirmed claim readback",
    ),
    "settlement": (
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py",
        "SQLiteRepository.settle_unconfirmed_execution", "python",
        "Original-claim result settlement",
    ),
    "protected_store": (
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py",
        "require_protected_scheduler_store", "python",
        "Protected Scheduler store preflight",
    ),
    "hosted_qa": (
        ".github/workflows/agent-os-actions-qa-runner.yml",
        "runs-on: ubuntu-latest", "line", "Hosted QA runner (temporary filesystem)",
    ),
    "protected_host": (
        ".github/workflows/agent-os-ckr6-prewrite.yml",
        "runs-on: [self-hosted, agent-os-ckr6-protected]", "line",
        "Protected coding job (separately gated)",
    ),
}

CHOICES = (
    {
        "id": "persistent_sqlite",
        "label": "Persistent SQLite on trusted host",
        "status": "deployment-unverified",
        "architecture": "Reuse canonical SQLite claim and recovery methods on one protected persistent store.",
        "reuse": ["store", "claim", "launch_reservation", "recovery", "settlement"],
        "must_prove": ["host installation and restricted identity", "same DB across independent runs",
                       "restart persistence", "no duplicate external launch"],
        "tradeoff": "Additional host, disk, operator and credential maintenance.",
    },
    {
        "id": "managed_database",
        "label": "Managed durable database",
        "status": "design-only",
        "architecture": "Replace the SQLite persistence adapter behind the existing Scheduler interface, not Scheduler policy.",
        "reuse": ["scheduler", "claim", "recovery", "settlement"],
        "must_prove": ["atomic one-winner conditional claims", "transactional settlement fencing",
                       "schema and recovery parity", "least-privilege identity and costs"],
        "tradeoff": "A new reviewed storage adapter/migration is required; no deployed backend established.",
    },
    {
        "id": "github_native",
        "label": "GitHub-native claim state",
        "status": "design-only",
        "architecture": "Evaluate a tightly protected Git ref transactional protocol, not Actions concurrency or artifacts.",
        "reuse": ["scheduler", "claim", "recovery"],
        "must_prove": ["server-enforced conditional claim across concurrent writers",
                       "protected refs and revocation", "uncertain-result readback",
                       "no implicit replay after cancellation", "rate limits and permissions"],
        "tradeoff": "GitHub workflow concurrency is not durable Scheduler ownership; API protocols need adversarial proof.",
    },
)

GATES = (
    "one canonical Scheduler claim owner",
    "independent exact-head owner/CKR6 admission",
    "atomic one-winner reservation and fenced settlement",
    "read-only recovery of ambiguous external outcomes",
    "private provider and publisher credentials",
    "live two-run and restart evidence before activation",
)


def _source_line(source: str, symbol: str, kind: str) -> int | None:
    if kind == "line":
        matches = [n for n, line in enumerate(source.splitlines(), 1) if symbol in line]
        return matches[0] if len(matches) == 1 else None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    parts = symbol.split(".")
    members: list[ast.AST] = list(tree.body)
    found = None
    for index, part in enumerate(parts):
        candidates = [n for n in members
                      if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and n.name == part]
        if len(candidates) != 1:
            return None
        found = candidates[0]
        if index + 1 < len(parts):
            if not isinstance(found, ast.ClassDef):
                return None
            members = list(found.body)
    return getattr(found, "lineno", None)


def build(*, head: str, read_committed: Callable[[str], str], repo: str = live.REPO) -> dict:
    """Reject stale/foreign refs. Every source link is pinned to `head`."""
    if (type(head) is not str or live.HEAD.fullmatch(head) is None
            or repo != live.REPO or not callable(read_committed)):
        raise ValueError("storage-options-source-identity-invalid")
    anchors: list[dict[str, object]] = []
    for key, (path, name, kind, label) in ANCHORS.items():
        live.safe_path(path)
        try:
            source = read_committed(path)
            if type(source) is not str or len(source.encode("utf-8")) > live.MAX_SOURCE_BYTES:
                raise ValueError("storage-anchor-source-invalid")
            line = _source_line(source, name, kind)
        except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError):
            line = None
        anchors.append({
            "id": key, "label": label, "file": path,
            "symbol": name, "line": line,
            "status": "source-defined" if line is not None else "not-in-source",
            "url": live.permalink(repo, head, path, line) if line is not None else None,
            "evidence_class": live.SOURCE_DEFINED if line is not None else "unverified",
        })
    # The decision record is also pinned, but a missing design document does
    # not invent a source link in synthetic or incomplete checkouts.
    decision_path = "docs/AGENT_OS_SCHEDULER_STORAGE_LIKEC4.md"
    try:
        decision_text = read_committed(decision_path)
        decision_url = (live.permalink(repo, head, decision_path)
                        if type(decision_text) is str and "Decision matrix" in decision_text
                        else None)
    except (OSError, ValueError, subprocess.CalledProcessError):
        decision_url = None
    result: dict[str, object] = {
        "schema": SCHEMA, "repository": repo, "commit": head,
        "question": "Should Agent OS preserve durable Scheduler claims on a protected host, a managed DB, or GitHub-native state?",
        "decision_url": decision_url,
        "evidence_scope": "exact-commit source anchors only; design alternatives are NOT source/runtime implementations",
        "anchors": anchors,
        "choices": [dict(row) for row in CHOICES],
        "requirements": list(GATES),
        "decision_status": "open-investigation",
        "source_defined_count": sum(row["status"] == "source-defined" for row in anchors),
        "runtime_verified": False, "deployed_host_verified": False,
        "managed_backend_verified": False, "github_native_claim_verified": False,
        "cross_runner_claim_verified": False,
        "execution_authorized": False, "production_activated": False,
        "limitations": [
            "Source-defined claim code is not evidence of live hosted sharing or runtime invocation.",
            "The referenced Stage 2A PR #4419 and host PR #4420 are draft research, not main deployment.",
            "A successful GitHub Actions test is not a scheduler claim or provider receipt.",
            "Design alternatives are deliberately not inserted into the Pyan3 call graph.",
        ],
    }
    canonical = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    result["evidence_sha256"] = sha256(canonical).hexdigest()
    return result


def render_elements(profile: dict) -> tuple[list[str], list[str]]:
    """Add source-linked nodes to the canonical model; separate proposed view."""
    names = {
        "scheduler": "storage_scheduler",
        "store": "storage_sqlite",
        "claim": "storage_claim",
        "launch_reservation": "storage_reserve",
        "recovery": "storage_recovery",
        "settlement": "storage_settlement",
        "protected_store": "storage_guard",
        "hosted_qa": "storage_actions",
        "protected_host": "storage_protected",
    }
    lines: list[str] = []
    shown: list[str] = []
    present = set()
    for row in profile["anchors"]:
        if row["status"] != "source-defined":
            continue
        key = names[row["id"]]
        shown.append(key)
        present.add(row["id"])
        lines.extend([
            f'  {key} = code {json.dumps(row["label"])} {{',
            '    #source_defined',
            f'    link {row["url"]} "Pinned source"',
            '  }',
        ])
    for choice in profile["choices"]:
        identifier = "storage_option_" + choice["id"]
        shown.append(identifier)
        lines.extend([
            f'  {identifier} = option {json.dumps(choice["label"])} {{',
            '    #candidate',
            f'    description {json.dumps(choice["status"] + ": " + choice["tradeoff"])}',
            *([f'    link {profile["decision_url"]} "Decision matrix (pinned)"']
              if profile.get("decision_url") else []),
            '  }',
        ])
    if "hosted_qa" in present and "scheduler" in present:
        lines.append('  storage_actions -> storage_scheduler "PROPOSED binding, NOT deployed"')
    if "scheduler" in present and "store" in present:
        lines.append('  storage_scheduler -> storage_sqlite "SOURCE: Scheduler uses canonical repository"')
    if "store" in present and "claim" in present:
        lines.append('  storage_sqlite -> storage_claim "SOURCE: conditional claim"')
    if "claim" in present and "recovery" in present:
        lines.append('  storage_claim -> storage_recovery "SOURCE: held-claim recovery"')
    for choice in profile["choices"]:
        if "store" in present:
            lines.append(f'  storage_sqlite -> storage_option_{choice["id"]} "CANDIDATE: needs independent qualification"')
    return lines, shown


def render_view(profile: dict, shown: list[str]) -> list[str]:
    lines = [
        '  view scheduler_state_options {',
        '    title "Scheduler durable state - source vs candidates"',
        '    // SOURCE nodes have pinned commit links; CANDIDATE nodes are NOT deployed.',
    ]
    lines.extend(f'    include {key}' for key in shown)
    lines.extend(['    autoLayout LeftRight', '  }'])
    return lines
