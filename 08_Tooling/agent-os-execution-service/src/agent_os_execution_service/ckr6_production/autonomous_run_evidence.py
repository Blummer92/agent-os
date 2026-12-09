"""Provider-owned run and signed-artifact verification for CKR6 aggregate.

GitHub run metadata does not include candidate SHA/result digest. Fetch the
artifact FROM THAT RUN through a trusted provider client and authenticate the
canonical payload before linking it to the default-branch run. No event or
producer claim is ever accepted as the provider's independent proof.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable, Mapping

from .autonomous_producer import (
    DirectCkr6Blocked, DirectCkr6Receipt, _canonical, decode_direct_receipt, verify_direct_receipt,
)
from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPO
from .autonomous_aggregate import _SOURCE, ProducerRunFailed, RunEvidenceRejected

# Only the trusted host dispatches the producer, on the default branch. A
# pull_request_target or repository_dispatch run is never producer evidence.
_EVENTS = frozenset({"workflow_dispatch"})


class RunEvidenceBlocked(RunEvidenceRejected):
    """Evidence was read and REJECTED (terminal). Finite reason, no raw data."""


class RunEvidenceUnavailable(RuntimeError):
    """Evidence could not be read yet (provider error or run in progress); retryable."""


def _parse_artifact(data: object) -> DirectCkr6Receipt:
    try:
        return decode_direct_receipt(data)
    except DirectCkr6Blocked:
        raise RunEvidenceBlocked("ckr6-run-artifact-invalid") from None


def require_run_on_main(transport, sha: str) -> None:
    """Bind the producer workflow commit to provider-read canonical main."""
    if type(sha) is not str or re.fullmatch(r"[0-9a-f]{40}", sha) is None:
        raise RunEvidenceBlocked("ckr6-run-source-not-on-main")
    try:
        comparison = transport.read_base_comparison(sha, transport.read_branch_head("main"))
    except Exception:
        raise RunEvidenceUnavailable("ckr6-run-source-comparison-unavailable") from None
    if not isinstance(comparison, Mapping):
        raise RunEvidenceBlocked("ckr6-run-source-not-on-main")
    base, merge = comparison.get("base_commit"), comparison.get("merge_base_commit")
    if (comparison.get("status") not in ("ahead", "identical")
            or not isinstance(base, Mapping) or base.get("sha") != sha
            or not isinstance(merge, Mapping) or merge.get("sha") != sha):
        raise RunEvidenceBlocked("ckr6-run-source-not-on-main")


def verify_producer_run_artifact(
    *, run_id: str, receipt_key: bytes,
    fetch_provider_run: Callable[[str], Mapping[str, object]],
    fetch_run_artifact: Callable[[str], bytes],
    require_main_revision: Callable[[str], None],
) -> dict[str, object]:
    """Return a verified provider/run/artifact projection for aggregate.

    fetch_provider_run must read the authoritative GitHub workflow-run record,
    while fetch_run_artifact must download the immutable artifact attached to
    THAT exact run ID, not a user-selected URL or PR-supplied file.
    require_main_revision must prove provider ownership of the workflow revision. The caller
    must validate artifact ownership/pagination and content type before bytes
    are returned; no local cache or event assertion substitutes for that read.
    """
    if type(run_id) is not str or not run_id.isdecimal() or not 1 <= len(run_id) <= 20:
        raise RunEvidenceBlocked("ckr6-run-id-invalid")
    try:
        run = fetch_provider_run(run_id)
    except Exception:
        raise RunEvidenceUnavailable("ckr6-run-provider-unavailable") from None
    try:
        if not isinstance(run, Mapping):
            raise ValueError
        repository = run.get("repository")
        if isinstance(repository, Mapping):
            repository = repository.get("full_name")
        if (str(run.get("id")) != run_id
                or repository != _REPO
                or run.get("path") != _SOURCE
                or run.get("head_branch") != "main"
                or run.get("event") not in _EVENTS
                or type(run.get("head_sha")) is not str
                or re.fullmatch(r"[0-9a-f]{40}", run["head_sha"]) is None):
            raise ValueError
        completed = run.get("status") == "completed"
    except Exception:
        raise RunEvidenceBlocked("ckr6-run-provider-untrusted") from None
    if not completed:
        raise RunEvidenceUnavailable("ckr6-run-in-progress")
    if run.get("conclusion") != "success":
        raise ProducerRunFailed("ckr6-run-producer-failed")
    require_main_revision(run["head_sha"])
    try:
        blob = fetch_run_artifact(run_id)
    except Exception:
        raise RunEvidenceUnavailable("ckr6-run-artifact-unavailable") from None
    try:
        receipt = _parse_artifact(blob)
        p = verify_direct_receipt(receipt, receipt_key=receipt_key)
    except RunEvidenceBlocked:
        raise
    except Exception:
        raise RunEvidenceBlocked("ckr6-run-artifact-untrusted") from None
    if p["producer_run_id"] != run_id:
        raise RunEvidenceBlocked("ckr6-run-artifact-run-mismatch")
    return {
        "id": run_id,
        "repository": _REPO,
        "workflow_path": _SOURCE,
        "source_ref": "refs/heads/main",
        "conclusion": "success",
        "candidate_sha": p["head_sha"],
        "result_digest": p["result_digest"],
        "receipt_digest": hashlib.sha256(_canonical(p)).hexdigest(),
    }
