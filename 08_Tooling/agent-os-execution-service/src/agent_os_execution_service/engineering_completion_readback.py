"""Read exact engineering-completion observations without granting write authority."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from scripts.agent_os_candidate_packet_live_input import SingleIssueTransportOutcome
from scripts.agent_os_execution_checkpoint.identity import domain_digest
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from scripts.agent_os_issue_acceptance.satisfaction_snapshot import validate_satisfaction_snapshot

VALIDATION_CHECK = "agent-os/engineering-validation-v1"
QA_CHECK = "agent-os/engineering-independent-qa-v1"
_SHA = re.compile(r"[0-9a-f]{40}")
_ACTIONS_APP_ID = 15368
_MAX_CHECKS = 100
# Everything caller-provided that can affect an engineering completion verdict.
# CI/QA verdicts and heads themselves are observations, not input claims.
_CLAIM_DEFAULTS = {
    "branch_exists": False,
    "implementation_commit_count": 0,
    "draft_pr_exists": False,
    "canonical_pr_readback_verified": False,
    "canonical_pr_readback_binding": None,
    "capable_route_available": False,
    "subordinate_writes_only": False,
    "implementation_pr_required": False,
    "live_consumer_required": False,
    "live_consumer_requirement_source": None,
    "live_consumer_reachability_proven": False,
    "live_consumer_identity": None,
    "live_consumer_evidence_source": None,
    "live_consumer_evidence_current": False,
    "live_consumer_evidence_kind": None,
    "live_consumer_observation_binding": None,
    "successor_issue_number": None,
    "successor_current": False,
    "successor_owns_residual_live_acceptance": False,
    "independent_qa_required": True,
}


@dataclass(frozen=True, slots=True)
class EngineeringCheckOwners:
    repository: str
    validation_app_id: int
    qa_app_id: int

    def __post_init__(self) -> None:
        if type(self.repository) is not str or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository
        ):
            raise ValueError("engineering-check-repository-invalid")
        ids = (self.validation_app_id, self.qa_app_id)
        if (
            any(type(i) is not int or not 0 < i <= 2**53 - 1 or i == _ACTIONS_APP_ID for i in ids)
            or ids[0] == ids[1]
        ):
            raise ValueError("engineering-check-owners-invalid")


@dataclass(frozen=True, slots=True)
class EngineeringReadback:
    head_sha: str
    qa_passed: bool
    # The one pinned-owner QA check run observed for the exact subject; set
    # only when ``qa_passed``. A locator for session registration, not authority.
    qa_check_id: int | None = None
    # The subject identity the observation was bound to (never caller-rebound).
    repository: str | None = None
    issue_number: int | None = None
    pr_number: int | None = None
    issue_body_digest: str | None = None


def engineering_completion_subject(repository, issue_number, pr_number, head, base_sha, body, claims):
    """Canonical external_id issued by the independently trusted evidence producers."""
    snapshot = validate_satisfaction_snapshot(claims.get("satisfaction"))
    digest = issue_body_digest(body)
    if (
        snapshot.repository != repository
        or snapshot.issue_number != issue_number
        or snapshot.issue_body_digest != digest
        or not snapshot.complete
        or len(snapshot.criteria) > 128
        or claims.get("current_issue_body_digest") != digest
        or claims.get("satisfaction_head_sha") != head
    ):
        raise ValueError("engineering-criterion-binding-invalid")
    bound = {}
    for key, default in _CLAIM_DEFAULTS.items():
        value = claims.get(key, default)
        if default is None:
            if value is not None and (
                type(value) not in (int, str) or (type(value) is str and len(value) > 1024)
            ):
                raise ValueError("engineering-claim-invalid")
        elif type(value) is not type(default):
            raise ValueError("engineering-claim-invalid")
        bound[key] = value
    return domain_digest("agent-os-engineering-completion", {
        "repository": repository.casefold(),
        "issue_number": issue_number,
        "pr_number": pr_number,
        "head": head,
        "base_sha": base_sha,
        "issue_body_digest": digest,
        "criteria": asdict(snapshot)["criteria"],
        "claims": bound,
    })


def _pr_identity(payload, repository, number):
    if not isinstance(payload, dict) or type(payload.get("number")) is not int:
        return None
    head, base = payload.get("head"), payload.get("base")
    if not isinstance(head, dict) or not isinstance(base, dict):
        return None
    for ref in (head, base):
        repo = ref.get("repo")
        if not isinstance(repo, dict) or not isinstance(repo.get("full_name"), str):
            return None
        if repo["full_name"].casefold() != repository.casefold():
            return None
    sha = head.get("sha")
    base_sha = base.get("sha")
    if (
        payload["number"] != number
        or payload.get("state") != "open"
        or type(sha) is not str or not _SHA.fullmatch(sha)
        or type(base_sha) is not str or not _SHA.fullmatch(base_sha)
    ):
        return None
    return sha, base_sha


def _check_state(rows, name, app_id, repository, sha, external_id):
    matching = []
    for item in rows:
        if type(item) is not dict:
            return "invalid"
        if item.get("name") != name:
            continue
        app = item.get("app")
        if type(app) is not dict or type(app.get("id")) is not int:
            return "invalid"
        if app["id"] == app_id:
            matching.append(item)
    # Refuse multiple provider observations, including stale-success/new-failure.
    # Owners re-run/update their one check per head rather than electing a winner.
    if not matching:
        return "missing"
    if len(matching) != 1:
        return "invalid"
    check = matching[0]
    suite = check.get("check_suite")
    exact = (
        type(check.get("id")) is int
        and check["id"] > 0
        and check.get("url") == f"https://api.github.com/repos/{repository}/check-runs/{check['id']}"
        and type(suite) is dict
        and type(suite.get("id")) is int
        and suite["id"] > 0
        and check.get("head_sha") == sha
        and check.get("external_id") == external_id
        and check.get("status") == "completed"
    )
    if not exact:
        return "invalid"
    return "passed" if check.get("conclusion") == "success" else "not-passed"


def observed_issue_body(observed, issue_number):
    """Decode one current issue, never a PR returned by the issues endpoint."""
    item = observed.item
    if observed.outcome is not SingleIssueTransportOutcome.OK or item is None or "pull_request" in item:
        return None
    number, body = item.get("number"), item.get("body")
    return body if type(number) is int and number == issue_number and type(body) is str else None


def read_engineering_completion(reader, owners, repository, issue_number, body, claims):
    """Take a bounded, authenticated provider observation; never trust draft inputs."""
    if repository.casefold() != owners.repository.casefold():
        return None
    pr_number = claims.get("pr_number")
    claimed_head = claims.get("current_pr_head_sha")
    if type(pr_number) is not int or pr_number < 1:
        return None
    if type(claimed_head) is not str or not _SHA.fullmatch(claimed_head):
        return None
    endpoint = f"/repos/{repository}/pulls/{pr_number}"
    identity = _pr_identity(reader.read_json(endpoint, None), repository, pr_number)
    if identity is None or identity[0] != claimed_head:
        return None
    subject = engineering_completion_subject(repository, issue_number, pr_number, claimed_head, identity[1], body, claims)
    payload = reader.read_json(
        f"/repos/{repository}/commits/{claimed_head}/check-runs",
        {"filter": "all", "per_page": _MAX_CHECKS, "page": 1},
    )
    if type(payload) is not dict:
        return None
    checks = payload.get("check_runs")
    count = payload.get("total_count")
    if type(checks) is not list or type(count) is not int or count != len(checks) or count >= _MAX_CHECKS:
        return None
    validation = _check_state(checks, VALIDATION_CHECK, owners.validation_app_id, repository, claimed_head, subject)
    qa = _check_state(checks, QA_CHECK, owners.qa_app_id, repository, claimed_head, subject)
    if validation != "passed" or (claims.get("independent_qa_required") is False and qa not in {"missing", "passed"}):
        return None
    # Reacquire repository-owned subjects after evidence reads. Neither an
    # edited issue body nor a changed PR head/base retains this observation.
    if _pr_identity(reader.read_json(endpoint, None), repository, pr_number) != identity:
        return None
    if observed_issue_body(reader.get_issue(repository, issue_number), issue_number) != body:
        return None
    qa_check_id = None
    if qa == "passed":
        qa_check_id = next(
            item["id"] for item in checks
            if item.get("name") == QA_CHECK and item["app"]["id"] == owners.qa_app_id
        )
    return EngineeringReadback(
        head_sha=claimed_head, qa_passed=qa == "passed", qa_check_id=qa_check_id,
        repository=repository, issue_number=issue_number, pr_number=pr_number,
        issue_body_digest=issue_body_digest(body),
    )


def qa_record_from_engineering_readback(
    readback, owners, issue_number, body, *, pr_number=None, claims=None,
):
    """Project QA only from a fresh protected GitHub provider observation.

    Caller-constructed readbacks and injected reader callbacks are never
    authority. Reconstruct the GitHub read-only transport from protected host
    configuration on every call, and compare its independently observed
    pinned-App pass to the claimed readback before projecting session QA.
    The host must keep its token/configuration outside the candidate runtime.
    """
    from scripts.agent_os_issue_acceptance.session_closure_adapter import QaRecord

    if (
        type(readback) is not EngineeringReadback
        or type(owners) is not EngineeringCheckOwners
        or readback.qa_passed is not True
        or type(readback.qa_check_id) is not int or readback.qa_check_id < 1
        or type(readback.head_sha) is not str or not _SHA.fullmatch(readback.head_sha)
        or type(issue_number) is not int or issue_number < 1
        or type(body) is not str
        # The observation's own subject must be exactly this issue and body:
        # a QA pass for one issue is never re-labelled as another's.
        or type(readback.repository) is not str
        or readback.repository.casefold() != owners.repository.casefold()
        or readback.issue_number != issue_number
        or readback.issue_body_digest != issue_body_digest(body)
        or type(readback.pr_number) is not int
        or (pr_number is not None and readback.pr_number != pr_number)
    ):
        return None
    if type(claims) is not dict or claims.get("pr_number") != readback.pr_number:
        return None
    if pr_number is not None and claims["pr_number"] != pr_number:
        return None
    # Never accept a caller-provided fake read_json port; the protected
    # environment owns both the GitHub credential and QA-App identity.
    from .host_github_read_transport import (
        HostGitHubTransportUnavailable,
        build_host_github_read_transport_from_environment,
    )

    try:
        transport = build_host_github_read_transport_from_environment()
        if transport.engineering_check_owners != owners:
            return None
        observed = transport.get_engineering_completion(
            owners.repository, issue_number, body, claims,
        )
    except (HostGitHubTransportUnavailable, OSError, RuntimeError,
            ValueError, TypeError, KeyError, AttributeError):
        return None
    if observed != readback:
        return None
    locator = f"github-check-run:{readback.qa_check_id}"
    return QaRecord(
        verdict="pass",
        evidence_id=locator,
        evaluator_id=f"github-app:{owners.qa_app_id}",
        issue_number=issue_number,
        validated_head_sha=readback.head_sha,
        issue_body_digest=issue_body_digest(body),
        delivery_ref=locator,
    )
