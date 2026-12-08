"""Keyless, store-less verification of direct CKR6 evidence for the mutation gate.

The gate job runs pull-request code, so it holds neither the receipt key nor the
protected store. It relies only on reads it can make with its existing token:

* **origin** - a successful ``workflow_dispatch`` run of the producer workflow,
  on a commit contained in ``main``, and the receipt artifact attached to it;
* **authority** - the owner's current ``agent-os-execution-authorization/v1``
  record, which binds the digest of the scope the receipt carries;
* **currentness** - live PR head, issue criteria, lineage and changed files.

The receipt MAC is verified by the trusted host aggregate, not here. This module
reads only. It writes nothing and grants no merge or execution authority.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from ..host_github_read_transport import HostGitHubReadTransport
from .autonomous_aggregate import _SOURCE
from .autonomous_producer import DirectCkr6Blocked, validate_receipt_payload
from .autonomous_run_evidence import RunEvidenceBlocked, _parse_artifact
from .autonomous_service import (
    PRODUCER_WORKFLOW_FILE, RECEIPT_ARTIFACT_MEMBER, RECEIPT_ARTIFACT_NAME, producer_run_title,
)
from .github_transport import GitHubRestTransport, GitHubTransportError
from .http import UrllibHttpClient
from .owner_authorization import require_owner_current, strict_owner_read_json
from .task_approval import (
    TaskApprovalBlocked, approval_from_payload, task_approval_identity, verify_task_head,
)

_MAX_CANDIDATES = 10
_MAX_ARTIFACT = 70000


class DirectEvidenceBlocked(ValueError):
    """Finite reason only; never provider text or record content."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def build_gate_transport(token_source) -> GitHubRestTransport:
    return GitHubRestTransport(
        UrllibHttpClient(timeout=30, max_response_bytes=4 * 1024 * 1024),
        repository=GITHUB_REPOSITORY, token_source=token_source)


def _trusted_producer_run(run: Mapping[str, object], title: str) -> bool:
    repository = run.get("repository")
    return (
        type(run.get("id")) is int
        and isinstance(repository, Mapping) and repository.get("full_name") == GITHUB_REPOSITORY
        and run.get("path") == _SOURCE and run.get("display_title") == title
        and run.get("event") == "workflow_dispatch" and run.get("head_branch") == "main"
        and run.get("status") == "completed" and run.get("conclusion") == "success"
        and type(run.get("head_sha")) is str
    )


def _find_receipt(transport: GitHubRestTransport, pr_number: int, head_sha: str):
    listing = transport.list_workflow_runs(
        PRODUCER_WORKFLOW_FILE, {"branch": "main", "event": "workflow_dispatch", "per_page": "100"})
    title = producer_run_title(pr_number)
    runs = sorted((r for r in listing["workflow_runs"] if _trusted_producer_run(r, title)),
                  key=lambda r: r["id"], reverse=True)
    unreadable = False
    for run in runs[:_MAX_CANDIDATES]:
        run_id = str(run["id"])
        try:
            receipt = _parse_artifact(transport.download_run_artifact(
                run_id, name=RECEIPT_ARTIFACT_NAME, member=RECEIPT_ARTIFACT_MEMBER,
                max_bytes=_MAX_ARTIFACT))
            payload = validate_receipt_payload(receipt.payload)
        except (GitHubTransportError, RunEvidenceBlocked, DirectCkr6Blocked):
            unreadable = True  # e.g. an idle duplicate run with no artifact
            continue
        if (payload["producer_run_id"] == run_id and payload["pr_number"] == pr_number
                and payload["head_sha"] == head_sha):
            return run, payload
    raise DirectEvidenceBlocked(
        "ckr6-gate-direct-evidence-unreadable" if unreadable
        else "ckr6-gate-direct-evidence-missing")


def _require_on_main(transport: GitHubRestTransport, sha: str) -> None:
    """``head_branch == main`` is a ref name; require the commit to be in main."""
    try:
        comparison = transport.read_base_comparison(sha, transport.read_branch_head("main"))
    except GitHubTransportError:
        raise DirectEvidenceBlocked("ckr6-gate-direct-run-not-on-main") from None
    merge = comparison.get("merge_base_commit")
    if (comparison.get("status") not in ("ahead", "identical")
            or not isinstance(merge, Mapping) or merge.get("sha") != sha):
        raise DirectEvidenceBlocked("ckr6-gate-direct-run-not-on-main")


def verify_direct_admission(
    transport: GitHubRestTransport, *, pr_number: int, issue_number: int, head_sha: str,
) -> tuple[str, str]:
    """Return (producer run id, CKR6 status) or raise ``DirectEvidenceBlocked``."""
    try:
        run, payload = _find_receipt(transport, pr_number, head_sha)
        _require_on_main(transport, run["head_sha"])
        approval = approval_from_payload(payload["approval"])
        if (approval.pr_number != pr_number or approval.issue_number != issue_number
                or approval.issue_digest != payload["issue_digest"]
                or payload["issue_number"] != issue_number
                or task_approval_identity(approval) != payload["task_approval_id"]):
            raise DirectEvidenceBlocked("ckr6-gate-direct-approval-mismatch")
        source = HostGitHubReadTransport(read_json=strict_owner_read_json(transport.read_json))

        def require_grant() -> None:
            require_owner_current(
                source, approval, evaluated_at=_now().strftime("%Y-%m-%dT%H:%M:%SZ"))

        try:
            require_grant()
        except TaskApprovalBlocked as exc:
            # A widened or altered scope no longer matches what the owner recorded.
            if str(exc) == "ckr6-owner-authorization-binding-mismatch":
                raise DirectEvidenceBlocked("ckr6-gate-direct-approval-mismatch") from None
            raise
        verify_task_head(transport, approval, head_sha, clock=_now)
        issued = datetime.fromisoformat(payload["issued_at"])
        approved = datetime.fromisoformat(approval.approved_at.replace("Z", "+00:00"))
        if not approved <= issued <= _now() + timedelta(minutes=2):
            raise DirectEvidenceBlocked("ckr6-gate-direct-receipt-stale")
        require_grant()  # a revocation may have landed during the reads above
        if transport.read_pull(pr_number)["head"]["sha"] != head_sha:
            raise DirectEvidenceBlocked("ckr6-task-approval-head-stale")
        return str(run["id"]), payload["status"]
    except DirectEvidenceBlocked:
        raise
    except TaskApprovalBlocked as exc:
        raise DirectEvidenceBlocked(str(exc)) from None
    except Exception:
        raise DirectEvidenceBlocked("ckr6-gate-direct-read-unavailable") from None
