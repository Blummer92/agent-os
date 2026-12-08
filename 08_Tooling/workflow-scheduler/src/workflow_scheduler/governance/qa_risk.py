"""Exact-head, non-authorizing risk escalation for canonical QA planning.

This is a pure decision layer. The remote-validation selector continues to
own fixed command selection; capable governed runners must supply real evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re

_SHA = re.compile(r"[0-9a-f]{40}\\Z")
_SAFE_PATH = re.compile(r"[A-Za-z0-9._/@+-]+\\Z")
_PROTECTED = (
    ".github/", "00_Governance/", "scripts/agent_os_execution_interface/",
    "scripts/agent_os_notion_lessons_write/",
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/",
)
_TESTS = (
    "tests/", "08_Tooling/workflow-scheduler/tests/",
    "08_Tooling/agent-os-execution-service/tests/",
)
_EXEC_SUFFIX = (".py", ".sh", ".js", ".ts", ".tsx", ".yml", ".yaml", ".toml", ".json")
_DOC_SUFFIX = (".md", ".rst", ".txt")
_HIGH = ("regression", "integration", "concurrency", "fault-injection", "mutation",
         "security", "independent-qa")
_MEDIUM = ("regression", "integration", "independent-qa")
_MAX_PATHS = 512


@dataclass(frozen=True, slots=True)
class QaRiskRequest:
    repository: str
    base_sha: str
    head_sha: str
    changed_paths: tuple[str, ...]
    prior_failure_ids: tuple[str, ...] = ()
    mutation_survivors: int = 0


@dataclass(frozen=True, slots=True)
class QaRiskPlan:
    plan_id: str
    repository: str
    base_sha: str
    head_sha: str
    risk: str
    capabilities: tuple[str, ...]
    reasons: tuple[str, ...]
    changed_paths: tuple[str, ...]
    execution_authorized: bool = False
    independent_qa_passed: bool = False
    acceptance_authorized: bool = False


def _paths(values: object) -> tuple[str, ...]:
    if type(values) is not tuple or not values or len(values) > _MAX_PATHS:
        raise ValueError("qa-paths-unavailable")
    seen: set[str] = set()
    for value in values:
        if (
            type(value) is not str or len(value) > 240 or not value
            or value.startswith(("/", "~", "./")) or "//" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
            or _SAFE_PATH.fullmatch(value) is None
        ):
            raise ValueError("qa-path-invalid")
        if value in seen:
            raise ValueError("qa-path-duplicate")
        seen.add(value)
    return tuple(sorted(seen))


def _failures(values: object) -> tuple[str, ...]:
    if type(values) is not tuple or len(values) > 32:
        raise ValueError("qa-prior-evidence-invalid")
    if any(
        type(v) is not str or not 0 < len(v) <= 128
        or re.fullmatch(r"[A-Za-z0-9_.:-]+", v) is None
        for v in values
    ):
        raise ValueError("qa-prior-evidence-invalid")
    return tuple(sorted(set(values)))


def select_qa_risk(request: QaRiskRequest) -> QaRiskPlan:
    """Require stricter QA for protected or previously failing changes.

    A trusted caller must authenticate the inputs; this pure function cannot
    attest their origin or dispatch an executor. A new head yields a new ID.
    """
    if type(request) is not QaRiskRequest or request.repository != "Blummer92/agent-os":
        raise ValueError("qa-repository-unverified")
    if (
        type(request.base_sha) is not str or _SHA.fullmatch(request.base_sha) is None
        or type(request.head_sha) is not str or _SHA.fullmatch(request.head_sha) is None
        or request.base_sha == request.head_sha
    ):
        raise ValueError("qa-head-unverified")
    paths = _paths(request.changed_paths)
    failures = _failures(request.prior_failure_ids)
    if type(request.mutation_survivors) is not int or request.mutation_survivors < 0:
        raise ValueError("qa-mutation-evidence-invalid")

    reasons: set[str] = set()
    if any(p.startswith(_PROTECTED) for p in paths):
        reasons.add("protected-execution-or-governance-surface")
    if any(p.startswith(_TESTS) for p in paths):
        reasons.add("test-contract-changed")
    if failures:
        reasons.add("prior-failure-requires-reverification")
    if request.mutation_survivors:
        reasons.add("surviving-mutations-require-adversarial-qa")
    docs_only = all(p.endswith(_DOC_SUFFIX) for p in paths)
    executable = any(p.endswith(_EXEC_SUFFIX) for p in paths)
    if not docs_only and not executable:
        reasons.add("unknown-file-surface")

    if reasons:
        risk, capabilities = "high", _HIGH
    elif docs_only:
        risk, capabilities = "low", ("static",)
        reasons.add("documentation-only")
    else:
        risk, capabilities = "medium", _MEDIUM
        reasons.add("implementation-change")

    payload = {
        "repository": request.repository, "base_sha": request.base_sha,
        "head_sha": request.head_sha, "changed_paths": paths,
        "prior_failure_ids": failures, "mutation_survivors": request.mutation_survivors,
        "risk": risk, "capabilities": capabilities,
        "reasons": tuple(sorted(reasons)),
    }
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return QaRiskPlan(
        plan_id="agent-os-qa-risk-v1:" + digest,
        repository=request.repository, base_sha=request.base_sha,
        head_sha=request.head_sha, risk=risk, capabilities=capabilities,
        reasons=tuple(sorted(reasons)), changed_paths=paths,
    )
