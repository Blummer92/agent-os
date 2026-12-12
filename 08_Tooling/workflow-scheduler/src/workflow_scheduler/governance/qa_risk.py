"""Exact-head, non-authorizing risk escalation for canonical QA planning.

This is a pure decision layer. The remote-validation selector continues to
own fixed command selection; capable governed runners must supply real evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import re

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_PROTECTED = (
    ".github/", "00_Governance/", "01_Shared_Standards/",
    "02_Agent_Overlays/", "04_Registry/",
    "scripts/agent_os_execution_interface/",
    "scripts/agent_os_notion_lessons_write/",
    "scripts/agent_os_remote_validation/",
    "scripts/agent_os_issue_acceptance/",
    "08_Tooling/workflow-scheduler/src/workflow_scheduler/",
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/",
)
_TESTS = (
    "tests/", "08_Tooling/workflow-scheduler/tests/",
    "08_Tooling/agent-os-execution-service/tests/",
)
_EXEC_SUFFIX = (".py", ".sh", ".js", ".ts", ".tsx", ".yml", ".yaml", ".toml", ".json")
_DOC_SUFFIX = (".md", ".rst", ".txt")
# Standalone fallback; the existing canonical rule map owns aggregate paths
# when the validation projection composes the two selectors.
_CONFIGURATION_PATHS = frozenset({
    "AGENTS.md", "requirements-dev.txt",
    "scripts/ci-python-quality-requirements.txt",
    "pyproject.toml", "pytest.ini", "cloudbuild.yaml",
})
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
    # Authenticated Git diff rename records: (previous_filename, filename).
    # The caller must retain both names; this pure selector cannot query Git.
    renames: tuple[tuple[str, str], ...] = ()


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
    renames: tuple[tuple[str, str], ...] = ()
    execution_authorized: bool = field(default=False, init=False)
    independent_qa_passed: bool = field(default=False, init=False)
    acceptance_authorized: bool = field(default=False, init=False)


def _paths(values: object) -> tuple[str, ...]:
    if type(values) is not tuple or not values or len(values) > _MAX_PATHS:
        raise ValueError("qa-paths-unavailable")
    seen: set[str] = set()
    for value in values:
        if (
            type(value) is not str or not value
            or not value.isprintable() or len(value.encode("utf-8")) > 4096
            or value.startswith(("/", "~", "./")) or "//" in value
            or "\\" in value
            or any(
                part in {"", ".", "..", ".git"}
                or len(part.encode("utf-8")) > 255
                for part in value.split("/")
            )
        ):
            raise ValueError("qa-path-invalid")
        if value in seen:
            raise ValueError("qa-path-duplicate")
        seen.add(value)
    return tuple(sorted(seen))


def _renames(values: object, paths: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Require complete, bound Git rename evidence (previous, current)."""
    if type(values) is not tuple or len(values) > _MAX_PATHS:
        raise ValueError("qa-renames-invalid")
    if any(
        type(item) is not tuple or len(item) != 2
        or any(type(v) is not str for v in item)
        for item in values
    ):
        raise ValueError("qa-renames-invalid")
    sources = _paths(tuple(item[0] for item in values)) if values else ()
    targets = tuple(item[1] for item in values)
    if (
        len(set(targets)) != len(targets)
        or any(dst not in paths or src == dst for src, dst in values)
        or len(paths) + len(sources) > _MAX_PATHS
    ):
        raise ValueError("qa-renames-invalid")
    return tuple(sorted(values))


def _is_test_path(path: str) -> bool:
    return (
        path.startswith(_TESTS) or "/tests/" in path
        or "/__tests__/" in path or path.startswith("__tests__/")
    )


def _is_configuration(path: str, rule_map: dict[str, object] | None) -> bool:
    filename = path.rsplit("/", 1)[-1]
    if (
        path in _CONFIGURATION_PATHS or filename == "AGENTS.md"
        or (filename.startswith("requirements") and filename.endswith(".txt"))
        or filename.endswith(("-requirements.txt", "_requirements.txt"))
    ):
        return True
    if rule_map is None:
        return False
    if type(rule_map) is not dict:
        raise ValueError("qa-canonical-rule-map-invalid")
    exact, prefixes = rule_map.get("aggregate_paths"), rule_map.get("aggregate_prefixes")
    if (
        type(exact) is not list or type(prefixes) is not list
        or any(type(v) is not str for v in exact + prefixes)
    ):
        raise ValueError("qa-canonical-rule-map-invalid")
    return path in exact or path.startswith(tuple(prefixes))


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


def select_qa_risk(
    request: QaRiskRequest, *, rule_map: dict[str, object] | None = None,
) -> QaRiskPlan:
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
    renames = _renames(request.renames, paths)
    risk_paths = tuple(sorted(set(paths + tuple(src for src, _ in renames))))
    failures = _failures(request.prior_failure_ids)
    if type(request.mutation_survivors) is not int or request.mutation_survivors < 0:
        raise ValueError("qa-mutation-evidence-invalid")

    reasons: set[str] = set()
    if any(p.startswith(_PROTECTED) for p in risk_paths):
        reasons.add("protected-execution-or-governance-surface")
    if any(_is_test_path(p) for p in risk_paths):
        reasons.add("test-contract-changed")
    if any(_is_configuration(p, rule_map) for p in risk_paths):
        reasons.add("configuration-or-agent-contract-changed")
    if failures:
        reasons.add("prior-failure-requires-reverification")
    if request.mutation_survivors:
        reasons.add("surviving-mutations-require-adversarial-qa")
    docs_only = all(p.endswith(_DOC_SUFFIX) for p in risk_paths)
    # Unknown files must not be masked by a recognized executable in the same change set.
    if any(not p.endswith(_DOC_SUFFIX + _EXEC_SUFFIX) for p in risk_paths):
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
        "renames": renames,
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
        renames=renames,
    )


@dataclass(frozen=True, slots=True)
class QaValidationProjection:
    """Canonical command plan plus independently required QA capabilities.

    The existing #remote-validation selector owns command selection. This
    projection never upgrades a static or focused plan by inventing commands.
    Missing capabilities remain explicit until a qualified runner reports them.
    """

    risk_plan: QaRiskPlan
    canonical_validation_plan_id: str
    canonical_profile: str
    canonical_commands: tuple[str, ...]
    missing_capabilities: tuple[str, ...]
    blockers: tuple[str, ...]
    execution_authorized: bool = field(default=False, init=False)
    qa_passed: bool = field(default=False, init=False)
    acceptance_authorized: bool = field(default=False, init=False)


def project_qa_validation(
    request: QaRiskRequest,
    *,
    pull_request: int,
    rule_map: dict[str, object],
) -> QaValidationProjection:
    """Reuse the canonical selector and refuse fake risk-coverage claims.

    The caller supplies authenticated exact changed paths, prior outcomes,
    and the already-reviewed canonical validation rule map. This is pure
    planning, not a GitHub read, worker dispatch, or result attestation.
    """
    from scripts.agent_os_remote_validation import (
        SelectionInput,
        select_validation_plan,
        validate_validation_plan,
        validation_plan_id,
    )

    if type(pull_request) is not int or pull_request <= 0:
        raise ValueError("qa-pr-binding-invalid")
    risk = select_qa_risk(request, rule_map=rule_map)
    canonical = select_validation_plan(
        SelectionInput(
            repository=request.repository,
            pull_request=pull_request,
            base_sha=request.base_sha,
            head_sha=request.head_sha,
            changed_files=risk.changed_paths,
        ),
        rule_map,
    )
    if validate_validation_plan(canonical):
        raise ValueError("qa-canonical-validation-plan-invalid")
    if (
        canonical.repository != risk.repository
        or canonical.base_sha != risk.base_sha
        or canonical.head_sha != risk.head_sha
    ):
        raise ValueError("qa-canonical-identity-drift")

    # This selector does not assume which tests actually ran. Even the static
    # and focused profiles are only planned, not executed. Specialized QA is
    # outside the canonical fixed-command plan until a capable provider binds
    # real exact-head execution evidence.
    blockers = []
    if canonical.profile == "manual-review":
        blockers.append("qa-canonical-selection-requires-review")
    if canonical.profile == "static" and risk.risk != "low":
        blockers.append("qa-risk-exceeds-static-validation")
    if risk.risk == "high":
        blockers.append("qa-specialized-capabilities-not-dispatched")
    elif risk.risk == "medium":
        blockers.append("qa-independent-verification-not-dispatched")

    return QaValidationProjection(
        risk_plan=risk,
        canonical_validation_plan_id=validation_plan_id(canonical),
        canonical_profile=canonical.profile,
        canonical_commands=canonical.commands,
        missing_capabilities=risk.capabilities,
        blockers=tuple(blockers),
    )
