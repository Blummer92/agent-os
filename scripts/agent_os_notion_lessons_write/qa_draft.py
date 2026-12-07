"""Unregistered offline seam for one independently verified, dormant QA draft.

No event handler, client construction, credential lookup, or production
reservation transport is installed here. Only the protected host may supply
the review reader, verified-default policy, atomic reservation and client.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import re
from typing import Callable

from agent_os_execution_service.lesson_learning_loop import capture_lesson_candidate

from .admission import REPOSITORY, WriteBlocked
from .catalog import MAX_SUPPORTING_REFS, MAX_TEXT, SOURCE_LINK, SUPPORTING_SOURCE_LINKS, validate_entry
from .create_reservation import title_reservation_ref
from .writer import _execute_entry


@dataclass(frozen=True, slots=True)
class VerifiedQAFinding:
    """Provider of this record must independently verify current public evidence.

    A validation-triggered proposal also requires the reader to bind its QA
    evidence to the exact validation run and attempt. These fields are not
    authentication; that remains the protected reader's responsibility.
    """

    repository: str
    pull_request_number: int
    head_sha: str
    finding_id: str
    public_safe: bool
    trigger: str
    near_miss: str
    candidate: dict
    validation_run_id: int | None = None
    validation_run_attempt: int | None = None


def _validate_target(pr_number: int, expected_head: str, finding_id: str) -> None:
    if (
        type(pr_number) is not int or not 0 < pr_number <= 9_999_999
        or type(expected_head) is not str or re.fullmatch(r"[0-9a-f]{40}", expected_head) is None
        or type(finding_id) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", finding_id) is None
    ):
        raise WriteBlocked("qa-draft-binding-invalid")


def require_bound_qa_finding(
    finding: object, *, pr_number: int, expected_head: str, finding_id: str,
) -> VerifiedQAFinding:
    _validate_target(pr_number, expected_head, finding_id)
    if type(finding) is not VerifiedQAFinding or finding.public_safe is not True:
        raise WriteBlocked("qa-draft-independent-evidence-unavailable")
    if (
        finding.repository != REPOSITORY or type(finding.pull_request_number) is not int
        or finding.pull_request_number != pr_number or finding.head_sha != expected_head
        or finding.finding_id != finding_id
    ):
        raise WriteBlocked("qa-draft-evidence-binding-mismatch")
    return finding


def read_bound_qa_finding(
    *, pr_number: int, expected_head: str, finding_id: str,
    read_verified_finding: Callable[[int, str], VerifiedQAFinding | None],
) -> VerifiedQAFinding:
    _validate_target(pr_number, expected_head, finding_id)
    try:
        finding = read_verified_finding(pr_number, finding_id)
    except Exception:
        raise WriteBlocked("qa-draft-independent-evidence-unavailable") from None
    return require_bound_qa_finding(
        finding, pr_number=pr_number, expected_head=expected_head, finding_id=finding_id,
    )


def build_qa_draft(finding: VerifiedQAFinding) -> dict:
    """Project a bound finding through the existing CKR5 draft path; never write."""
    trigger, near_miss = finding.trigger, finding.near_miss
    if any(type(case) is not str or not case.strip() or len(case) > 160 or not case.isprintable()
           for case in (trigger, near_miss)) or trigger.strip().casefold() == near_miss.strip().casefold():
        raise WriteBlocked("qa-draft-applicability-invalid")
    if type(finding.candidate) is not dict or finding.candidate.get("signal") != "substantive-review-finding":
        raise WriteBlocked("qa-draft-finding-not-reusable")
    source = f"https://github.com/{REPOSITORY}/pull/{finding.pull_request_number}"
    evidence = finding.candidate.get("evidence_refs")
    if (
        type(evidence) is not list or not 0 < len(evidence) <= MAX_SUPPORTING_REFS
        or any(type(ref) is not str or SOURCE_LINK.fullmatch(ref) is None or ref == source for ref in evidence)
        or len(set(evidence)) != len(evidence)
    ):
        raise WriteBlocked("qa-draft-evidence-refs-invalid")
    outcome = capture_lesson_candidate({**finding.candidate, "canonical_github_refs": [source]})
    proposal = outcome.get("lesson_proposal") or {}
    entry = proposal.get("catalog_entry_draft") or {}
    if (
        outcome.get("status") != "reusable-new" or proposal.get("operation") != "create"
        or proposal.get("catalog_ready") is not True or entry.get("target_lesson_id") is not None
    ):
        raise WriteBlocked("qa-draft-finding-not-reusable")
    lesson = dict(entry["properties"])
    lesson[SUPPORTING_SOURCE_LINKS] = tuple(evidence)
    lesson["What Happened"] += f" Independently tested commit: {finding.head_sha}."
    lesson["Guardrail"] += f" Apply when: {trigger.strip()}. Do not apply when: {near_miss.strip()}."
    if len(lesson["Guardrail"]) > MAX_TEXT:
        raise WriteBlocked("qa-draft-applicability-invalid")
    validate_entry({"target_lesson_id": None, "properties": lesson})
    return lesson


def capture_dormant_qa_draft(
    *, pr_number: int, expected_head: str, finding_id: str, client,
    read_verified_finding: Callable[[int, str], VerifiedQAFinding | None],
    guarantees_dormant_defaults: Callable[[str], bool],
    reserve_both_once: Callable[[str, str], bool],
) -> dict:
    """Create at most one dormant row through the shared writer, if hosted safely.

    The protected reader must check current PR head, independence/authorship,
    and irreversible public exposure of the exact narrative and evidence.
    The defaults callback must prove New/Surface off for this Notion source,
    not merely inspect allowed option names. Reservation must atomically
    acquire BOTH immutable keys, sharing the manual writer's title namespace.
    The host must also serialize the whole scan-and-create operation across
    automatic and manual writers for the destination, including different titles.
    Unknown/failed checks never authorize a POST; reservations are never released.
    """
    blocked = {"status": "blocked", "write_attempts": 0, "readback_verified": False,
               "draft_disposition": "insufficient-evidence"}
    try:
        finding = deepcopy(read_bound_qa_finding(
            pr_number=pr_number, expected_head=expected_head, finding_id=finding_id,
            read_verified_finding=read_verified_finding,
        ))
        lesson = build_qa_draft(finding)
    except WriteBlocked as exc:
        return {**blocked, "reason_code": str(exc)}
    except (KeyError, TypeError, ValueError):
        return {**blocked, "reason_code": "qa-draft-invalid"}

    finding_key = "qa-draft-v1/" + sha256(f"{REPOSITORY}:{pr_number}:{finding_id}".encode()).hexdigest()
    title_key = title_reservation_ref(lesson["Lesson Learned"])

    def reserve_draft(source_id: str) -> None:
        def recheck() -> None:
            current_finding = read_bound_qa_finding(
                pr_number=pr_number, expected_head=expected_head, finding_id=finding_id,
                read_verified_finding=read_verified_finding,
            )
            if current_finding != finding:
                raise WriteBlocked("qa-draft-evidence-changed")
            try:
                dormant = guarantees_dormant_defaults(source_id)
            except Exception:
                dormant = None
            if dormant is not True:
                raise WriteBlocked("qa-draft-dormant-defaults-unverified")

        recheck()
        try:
            reserved = reserve_both_once(finding_key, title_key)
        except Exception:
            raise WriteBlocked("qa-draft-reservation-unconfirmed") from None
        if reserved is not True:
            raise WriteBlocked("qa-draft-reservation-refused")
        recheck()

    result = _execute_entry(
        client, request_id=finding_key, draft_lesson=lesson, reserve_draft=reserve_draft,
    )
    status, reason = result["status"], result["reason_code"]
    if status == "persisted" and not result.get("create_receipt_recovered"):
        disposition = "created"
    elif status == "unchanged" or reason == "possible-semantic-duplicate":
        disposition = "duplicate"
    elif status in ("uncertain", "persisted") or reason in {
        "qa-draft-reservation-refused", "qa-draft-reservation-unconfirmed",
    }:
        disposition = "write-unconfirmed"
    elif status == "conflict":
        disposition = "conflict"
    else:
        disposition = "insufficient-evidence"
    return {**result, "draft_disposition": disposition}
