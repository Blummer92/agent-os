"""Bounded, read-only contract for an independently authenticated CKR5 finding.

The workflow_run event and a green validation job do NOT authenticate a
learning finding. The two ports below must be installed by a separate trusted
issuer, which verifies original owner authority, signed independent QA, live
run/job and exact PR head before returning True. Neither a GitHub artifact,
a worker claim, a JSON flag nor an Actions environment variable is that issuer.

No issuer is configured in the existing GitHub-hosted readiness probe.
Consequently its default result remains unavailable. This module performs no
GitHub or Notion mutation and grants neither publication nor activation.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable

_REPO = "Blummer92/agent-os"
_SCHEMA = "agent-os-independent-learning-finding-v1"
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_QA = re.compile(r"qa-run:[1-9][0-9]*\.[1-9][0-9]*:[1-9][0-9]*\Z")
_FIELDS = frozenset({
    "schema_version", "repository", "assignment_id", "event_id",
    "issue_number", "pr_number", "head_sha", "validation_run_id",
    "validation_run_attempt", "qa_evidence_id", "qa_verdict",
    "decision", "proposal_digest", "existing_set_complete",
    "publication_authorized", "activation_authorized",
})
_DECISIONS = frozenset({
    "new-lesson-candidate", "revise-existing-lesson",
    "link-existing-lesson", "no-lesson-warranted", "hold",
})


@dataclass(frozen=True, slots=True)
class HandoffReview:
    """Non-authorizing disposition. A key is only a deterministic review locator."""

    disposition: str
    review_key: str | None = None


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def _shape(record: object, *, repository: str, pr: int, head: str,
           run_id: int, attempt: int) -> bool:
    if type(record) is not dict or set(record) != _FIELDS:
        return False
    return (
        record["schema_version"] == _SCHEMA
        and repository == _REPO and record["repository"] == repository
        and type(record["assignment_id"]) is str
        and _ID.fullmatch(record["assignment_id"]) is not None
        and type(record["event_id"]) is str
        and _ID.fullmatch(record["event_id"]) is not None
        and _positive(record["issue_number"])
        and type(record["pr_number"]) is int and record["pr_number"] == pr
        and type(record["head_sha"]) is str and record["head_sha"] == head
        and type(record["validation_run_id"]) is int
        and record["validation_run_id"] == run_id
        and type(record["validation_run_attempt"]) is int
        and record["validation_run_attempt"] == attempt
        and type(record["qa_evidence_id"]) is str
        and _QA.fullmatch(record["qa_evidence_id"]) is not None
        and type(record["qa_verdict"]) is str
        and record["qa_verdict"] in ("pass", "fail")
        and type(record["decision"]) is str
        and record["decision"] in _DECISIONS
        and type(record["proposal_digest"]) is str
        and _DIGEST.fullmatch(record["proposal_digest"]) is not None
        and type(record["existing_set_complete"]) is bool
        and record["publication_authorized"] is False
        and record["activation_authorized"] is False
    )


def evaluate_read_only_finding(
    *, expected_repository: str, expected_pr_number: int,
    expected_head_sha: str, validation_run_id: int,
    validation_run_attempt: int,
    read_attested: Callable[[int, str], object] | None = None,
    authenticate_attested: Callable[[object], bool] | None = None,
) -> HandoffReview:
    """Accept only a separate authenticated QA/CKR5 reader's complete finding.

    authenticate_attested MUST perform independent signature/issuer, grant,
    QA run/job and head readbacks. It must not read a "verified" field from
    the record or trust the triggering validation run as learning evidence.
    The production Actions job intentionally installs neither port yet.
    """
    unavailable = HandoffReview("independent-lesson-finding-unavailable")
    unverified = HandoffReview("independent-lesson-finding-unverified")
    if not callable(read_attested) or not callable(authenticate_attested):
        return unavailable
    if (expected_repository != _REPO or not _positive(expected_pr_number)
            or type(expected_head_sha) is not str
            or _SHA.fullmatch(expected_head_sha) is None
            or not _positive(validation_run_id)
            or not _positive(validation_run_attempt)):
        return unverified
    try:
        original = read_attested(expected_pr_number, expected_head_sha)
        record = deepcopy(original)
        # No record may grant publication, even if its signature is valid.
        if (not _shape(
                record, repository=expected_repository, pr=expected_pr_number,
                head=expected_head_sha, run_id=validation_run_id,
                attempt=validation_run_attempt)
                or authenticate_attested(deepcopy(record)) is not True):
            return unverified
        # Re-read after verification. A moving signed finding is not eligible.
        current = read_attested(expected_pr_number, expected_head_sha)
        if (type(current) is not dict or current != original
                or authenticate_attested(deepcopy(current)) is not True):
            return HandoffReview("independent-lesson-finding-changed")
        if record["qa_verdict"] != "pass":
            return HandoffReview("independent-qa-not-passed")
        if record["decision"] != "new-lesson-candidate":
            return HandoffReview("no-new-lesson-to-review")
        if record["existing_set_complete"] is not True:
            return HandoffReview("independent-lesson-catalog-incomplete")
        identity = {
            "assignment_id": record["assignment_id"],
            "event_id": record["event_id"],
            "issue_number": record["issue_number"],
            "pr_number": record["pr_number"],
            "head_sha": record["head_sha"],
            "qa_evidence_id": record["qa_evidence_id"],
            "proposal_digest": record["proposal_digest"],
        }
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("ascii")
        key = "ckr5-review-" + hashlib.sha256(encoded).hexdigest()
        return HandoffReview("independent-lesson-candidate-reviewable", key)
    except Exception:
        return unavailable


__all__ = ["HandoffReview", "evaluate_read_only_finding"]
