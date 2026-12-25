"""Read-only #3308 request-triage composition over already-acquired canonical evidence.

This is a host-consumed adapter, not a second search service, registry, classifier,
GitHub client, lifecycle evaluator, or issue-creation authority. The host acquires
bounded complete GitHub issue evidence, #3441 PR lineage, capability registry
matches, and conditional #3307 navigation preflight through their existing owners.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import re

_MAX_MATCHES = 128
_LINEAGE_KEYS = frozenset({
    "issue_number", "state", "match", "state_reason", "lifecycle_stage",
    "successor_issue_number", "successor_state", "successor_lifecycle_stage",
})
_CAPABILITY_KEYS = frozenset({"capability_id", "status"})
_EVIDENCE_KEYS = frozenset({
    "subject", "github_search_complete", "github_issue_evidence_current",
    "pr_lineage_evidence_current", "capability_registry_evidence_current",
    "lineage", "capabilities", "navigation_applicable",
    "navigation_evidence_current", "navigation_outcome",
})


def reconcile_proposed_work_for_host(evidence: dict[str, object]) -> dict[str, object]:
    """Return the classifier disposition or a fail-closed manual-review result.

    Caller-provided source/currentness assertions are *required* but never
    themselves grant any mutation or create authority. A title-keyword search,
    skipped pages, unverified GitHub issue/PR evidence, or missing registry
    acquisition must be represented as incomplete, not as zero matches.
    """
    # #3308: The privileged offline host-installer does not yet install the
    # Navigation Registry wheel. Keep existing MCP tools importable; a call
    # requiring the classifier fails closed instead of taking down the server.
    # This does not establish host activation or package-install authority.
    try:
        from navigation_registry.reconciliation import (
            CapabilityMatch,
            LineageCandidate,
            ReconciliationInput,
            classify_proposed_work,
        )
    except ImportError:
        return {
            "disposition": "manual-review",
            "reason_codes": ["triage.canonical-classifier-unavailable"],
            "owner_issue_number": None,
            "capability_id": None,
            "evidence_issue_numbers": [],
            "input_digest": None,
            "contract_version": "1.0",
            "live_verification_required": True,
            "authorizes_issue_creation": False,
            "authorizes_mutation": False,
            "execution_authorized": False,
            "source_evidence_complete": False,
        }

    subject = evidence.get("subject") if type(evidence) is dict else None
    if type(subject) is not str or not subject.strip() or len(subject) > 2048:
        subject = "unverified-proposed-work"

    def manual(reason: str) -> dict[str, object]:
        projected = classify_proposed_work(
            ReconciliationInput(subject=subject, github_search_complete=False)
        ).to_dict()
        projected["reason_codes"] = [reason, *projected["reason_codes"]]
        projected["source_evidence_complete"] = False
        return projected

    if type(evidence) is not dict or set(evidence) != _EVIDENCE_KEYS:
        return manual("triage.input-shape-incomplete")
    flags = (
        "github_search_complete", "github_issue_evidence_current",
        "pr_lineage_evidence_current", "capability_registry_evidence_current",
        "navigation_applicable", "navigation_evidence_current",
    )
    if any(type(evidence[key]) is not bool for key in flags):
        return manual("triage.source-flags-invalid")
    if not all(evidence[key] for key in flags[:4]):
        return manual("triage.github-or-registry-evidence-unverified")
    if evidence["navigation_applicable"] and not evidence["navigation_evidence_current"]:
        return manual("triage.navigation-evidence-unverified")

    rows, capabilities = evidence["lineage"], evidence["capabilities"]
    if (
        type(rows) is not list or type(capabilities) is not list
        or len(rows) > _MAX_MATCHES or len(capabilities) > _MAX_MATCHES
    ):
        return manual("triage.evidence-population-invalid")
    try:
        lineage = []
        for row in rows:
            if (
                type(row) is not dict
                or not {"issue_number", "state", "match"} <= set(row)
                or not set(row) <= _LINEAGE_KEYS
            ):
                return manual("triage.lineage-row-malformed")
            lineage.append(LineageCandidate(**row))
        matches = []
        for match in capabilities:
            if type(match) is not dict or set(match) != _CAPABILITY_KEYS:
                return manual("triage.capability-row-malformed")
            matches.append(CapabilityMatch(**match))
        result = classify_proposed_work(ReconciliationInput(
            subject=subject,
            github_search_complete=True,
            lineage=tuple(lineage),
            capabilities=tuple(matches),
            navigation_applicable=evidence["navigation_applicable"],
            navigation_outcome=evidence["navigation_outcome"],
        ))
    except (TypeError, ValueError):
        return manual("triage.evidence-conflicting-or-invalid")

    output = result.to_dict()
    output["source_evidence_complete"] = True
    return output


@dataclass(frozen=True, slots=True)
class MainFirstRevision:
    repository: str
    issue_number: int
    main_sha: str
    issue_body_digest: str
    lineage_digest: str


@dataclass(frozen=True, slots=True)
class MainFirstCriterion:
    identity: str
    satisfied: bool
    source: str
    positive_check: str
    distinguishing_check: str


@dataclass(frozen=True, slots=True)
class MainFirstAssessment:
    revision: MainFirstRevision
    request_comment_id: int
    result_digest: str
    criteria: tuple[MainFirstCriterion, ...]


def check_main_first_dispatch(
    assessment: MainFirstAssessment | None,
    *,
    current: MainFirstRevision,
    issue_body: str,
    request_comment_id: int,
    request_created_at: str,
    issue_comments: tuple[object, ...],
    comments_complete: bool,
    reconciliation_evidence: dict[str, object],
    authorized_criteria: frozenset[str],
    verify_current_evidence: Callable[
        [MainFirstRevision, dict[str, object]], frozenset[str] | None
    ] | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Check a first-write handoff before the host dispatches any mutation.

    The trusted host must independently acquire current refs, the canonical issue
    body and full comment/lineage evidence. lineage_digest binds the complete
    material PR/branch identities and heads. The owning host's read-only
    verifier must prove that binding for the supplied reconciliation snapshot
    and return independently satisfied criterion IDs for this exact main and
    issue-body revision, or None. It must not use assessment claims as evidence.
    authorized_criteria comes from existing operation/scope/lease admission.
    Only a nonempty second return value is eligible for this host operation.
    """
    from scripts.agent_os_issue_acceptance.criterion_preservation import (
        parse_criteria_section,
    )
    from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

    from .ckr6_github_bridge import ckr6_result_admits_boundary, select_ckr6_result_comment

    if (
        type(assessment) is not MainFirstAssessment
        or type(current) is not MainFirstRevision
        or assessment.revision != current
        or type(current.main_sha) is not str
        or not re.fullmatch(r"[0-9a-f]{40}", current.main_sha)
        or type(current.lineage_digest) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", current.lineage_digest)
        or type(issue_body) is not str
        or issue_body_digest(issue_body) != current.issue_body_digest
        or assessment.request_comment_id != request_comment_id
        or comments_complete is not True
    ):
        return "needs-evidence", ()

    try:
        result = select_ckr6_result_comment(
            issue_comments,
            expected_request_comment_id=request_comment_id,
            expected_request_created_at=request_created_at,
            expected_issue_number=current.issue_number,
            expected_repository=current.repository,
            expected_operation="issue-start",
        )
    except (TypeError, ValueError):
        return "needs-evidence", ()
    digest = hashlib.sha256(
        json.dumps(result, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if digest != assessment.result_digest or not ckr6_result_admits_boundary(result):
        return "needs-evidence", ()

    entries = parse_criteria_section(issue_body)
    if not entries or any(not item.parsable for item in entries):
        return "needs-evidence", ()
    expected = tuple(item.identity for item in entries)
    if (
        type(assessment.criteria) is not tuple
        or any(
            type(item) is not MainFirstCriterion
            or type(item.satisfied) is not bool
            or not all(
                type(value) is str and value.strip()
                for value in (item.source, item.positive_check, item.distinguishing_check)
            )
            for item in assessment.criteria
        )
        or tuple(item.identity for item in assessment.criteria) != expected
    ):
        return "needs-evidence", ()

    reconciliation = reconcile_proposed_work_for_host(reconciliation_evidence)
    disposition = reconciliation["disposition"]
    if disposition != "candidate-new-work":
        return str(disposition), ()
    if verify_current_evidence is None:
        return "needs-evidence", ()
    try:
        satisfied = verify_current_evidence(current, reconciliation_evidence)
    except (OSError, TypeError, ValueError):
        return "needs-evidence", ()
    if type(satisfied) is not frozenset or satisfied != frozenset(
        item.identity for item in assessment.criteria if item.satisfied
    ):
        return "needs-evidence", ()
    remainder = tuple(identity for identity in expected if identity not in satisfied)
    if not remainder:
        return "already-satisfied-on-main", ()
    if type(authorized_criteria) is not frozenset or not authorized_criteria.issubset(
        remainder
    ):
        return "needs-owner-decision", ()
    if not authorized_criteria:
        return "needs-owner-decision", ()
    return "authorized-remainder", tuple(
        identity for identity in remainder if identity in authorized_criteria
    )
