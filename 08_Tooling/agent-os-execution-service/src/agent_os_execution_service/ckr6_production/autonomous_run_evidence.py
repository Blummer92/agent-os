"""Provider-owned run and signed-artifact verification for CKR6 aggregate.

GitHub run metadata does not include candidate SHA/result digest. Fetch the
artifact FROM THAT RUN through a trusted provider client and authenticate the
canonical payload before linking it to the default-branch run. No event or
producer claim is ever accepted as the provider's independent proof.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Callable, Mapping

from .autonomous_producer import (
    DirectCkr6Blocked, DirectCkr6Receipt, _canonical, verify_direct_receipt,
)
from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPO
from .autonomous_aggregate import _SOURCE, ProducerRunFailed, RunEvidenceRejected

_MAX = 70000
# Only the trusted host dispatches the producer, on the default branch. A
# pull_request_target or repository_dispatch run is never producer evidence.
_EVENTS = frozenset({"workflow_dispatch"})


class RunEvidenceBlocked(RunEvidenceRejected):
    """Evidence was read and REJECTED (terminal). Finite reason, no raw data."""


class RunEvidenceUnavailable(RuntimeError):
    """Evidence could not be read yet (provider error or run in progress); retryable."""


def _parse_artifact(data: object) -> DirectCkr6Receipt:
    if type(data) is not bytes or not 0 < len(data) <= _MAX:
        raise RunEvidenceBlocked("ckr6-run-artifact-invalid")

    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    try:
        obj = json.loads(
            data, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
        if (type(obj) is not dict or set(obj) != {"payload", "mac"}
                or _canonical(obj) != data):
            raise ValueError
        return DirectCkr6Receipt(obj["payload"], obj["mac"])
    except (UnicodeError, TypeError, ValueError, DirectCkr6Blocked):
        raise RunEvidenceBlocked("ckr6-run-artifact-invalid") from None


def verify_producer_run_artifact(
    *, run_id: str, receipt_key: bytes,
    fetch_provider_run: Callable[[str], Mapping[str, object]],
    fetch_run_artifact: Callable[[str], bytes],
) -> dict[str, object]:
    """Return a verified provider/run/artifact projection for aggregate.

    fetch_provider_run must read the authoritative GitHub workflow-run record,
    while fetch_run_artifact must download the immutable artifact attached to
    THAT exact run ID, not a user-selected URL or PR-supplied file. The caller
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
