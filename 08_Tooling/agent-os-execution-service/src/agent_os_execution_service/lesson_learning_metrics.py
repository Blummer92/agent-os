"""Read-only Lessons Learned lifecycle metrics from durable GitHub evidence (#3418).

Sources are only the existing bounded marker comments on issues: CKR6 result
comments (`<!-- agent-os-ckr6-result:v1 -->`, posted by the ingress workflow)
and lesson application receipts (`<!-- agent-os-lesson-receipt:v1 -->`).
Output schema v2.0 explicitly retires the v1 snapshot-backed
``accountability`` field; CKR6 evidence remains the lesson eligibility source.
No database, telemetry store, Notion read or write, score, or promotion
authority is created. Unknown stays unknown; causality is never inferred.

Run: ``python -m agent_os_execution_service.lesson_learning_metrics
--repository Blummer92/agent-os --issues 3417,3418`` (HTTP GET only;
``GITHUB_TOKEN`` optional).
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import json
import os
import re
from typing import Iterable, Mapping
from urllib.parse import quote

from .ckr6_github_bridge import CKR6_PRODUCER_ACCOUNT_ID, CKR6_PRODUCER_LOGIN, _utc, parse_ckr6_result_comment
from .ckr6_task_start import TaskStartObservation
from .lesson_learning_loop import (
    LESSON_ID,
    REFINEMENT_SIGNAL_REASONS,
    TRUSTED_RECEIPT_AUTHOR,
    parse_receipt_comment,
    receipt_key,
    verify_receipt_against_result,
)

# v1 was the unversioned snapshot-backed JSON output. v2 explicitly removes
# the static CKR12 accountability field.
METRICS_OUTPUT_SCHEMA_VERSION = "2.0"

# Notion-facing "Applied in PRs" projection schema version (offline only;
# persisting it inside Notion needs its own owner authorization).
APPLIED_PRS_PROJECTION_SCHEMA_VERSION = "1.0"
MAX_APPLIED_PRS_DISPLAYED = 5
_PR_URL = re.compile(r"https://github\.com/Blummer92/agent-os/pull/([1-9][0-9]{0,6})")

MAX_ISSUES = 50
MAX_PAGES_PER_ISSUE = 10


# Server-assigned numeric id of the TRUSTED_RECEIPT_AUTHOR account (GitHub REST users/Blummer92,
# read 2026-11-25). A login can be renamed and re-registered; the numeric id cannot. Pinning it
# mirrors CKR6_PRODUCER_ACCOUNT_ID. Account identity is not workflow/job provenance, and an owner
# receipt remains a self-report, never independently verified use.
TRUSTED_RECEIPT_AUTHOR_ACCOUNT_ID = 32861845


def _trusted_record(comment: Mapping[str, object], *, login: str, account_id: int | None = None) -> bool:
    """Server-assigned author identity plus unedited proof, as the R07 consumer requires.

    An absent ``updated_at`` cannot prove the record is unedited, so it fails
    exactly like an edited record. This is account-level provenance only: it
    does not identify which workflow or job posted a bot comment.
    """
    user = comment.get("user")
    if not isinstance(user, Mapping) or user.get("login") != login:
        return False
    if account_id is not None and (type(user.get("id")) is not int or user.get("id") != account_id):
        return False
    created, updated = comment.get("created_at"), comment.get("updated_at")
    try:
        # Same strict ISO-8601-with-offset rule the R07 consumer applies to result records.
        return _utc(created, "created_at") == _utc(updated, "updated_at") and created == updated
    except (TypeError, ValueError):
        return False


def _collect_results_and_receipts(
    comments_by_issue: Mapping[int, Iterable[Mapping[str, object]]],
) -> tuple[dict[int, dict[str, object]], list[dict[str, object]], Counter]:
    """Parse CKR6 result comments and lesson receipts from acquired comments.

    Pure; shared by the metrics derivation and the applied-PRs projection so
    both agree on what counts as a verified receipt. Malformed markers are
    counted, never silently dropped.
    """
    results: dict[int, dict[str, object]] = {}
    receipts: list[dict[str, object]] = []
    malformed = Counter()
    for issue, comments in comments_by_issue.items():
        for comment in comments:
            body, comment_id = comment.get("body"), comment.get("id")
            if type(body) is not str or type(comment_id) is not int:
                continue
            if body.startswith("<!-- agent-os-ckr6-result:v1 -->"):
                # CKR v2 WP-F: only the CKR6 producer's unedited record is a result;
                # a marker-shaped comment from anyone else is counted, never trusted.
                if not _trusted_record(comment, login=CKR6_PRODUCER_LOGIN, account_id=CKR6_PRODUCER_ACCOUNT_ID):
                    malformed["untrusted-ckr6-result"] += 1
                    continue
                try:
                    results[comment_id] = parse_ckr6_result_comment(body)
                except (TypeError, ValueError):
                    malformed["ckr6-result"] += 1
            elif body.startswith("<!-- agent-os-lesson-receipt:v1 -->"):
                # Receipts are owner-authored claims (same rule as the CKR7 barrier).
                if not _trusted_record(comment, login=TRUSTED_RECEIPT_AUTHOR,
                                       account_id=TRUSTED_RECEIPT_AUTHOR_ACCOUNT_ID):
                    malformed["untrusted-receipt"] += 1
                    continue
                try:
                    receipts.append(parse_receipt_comment(body))
                except (TypeError, ValueError):
                    malformed["receipt"] += 1
    return results, receipts, malformed


def _verify_receipts(
    results: Mapping[int, Mapping[str, object]], receipts: Iterable[dict[str, object]]
) -> tuple[dict[tuple[object, ...], dict[str, object]], Counter, int, int]:
    """Bind each parsed receipt to its trusted CKR6 result.

    Returns (valid-by-receipt-key, invalid reason counts, duplicates ignored,
    conflicting). A receipt is valid only when the referenced result exists,
    is sufficient, and actually selected the exact (lesson_id,
    source_revision) the receipt claims. Forged, missing-result, wrong-lesson,
    wrong-revision, and stale-head receipts land in ``invalid`` and never
    count as applied. A repeat of the same key with the same disposition is
    an idempotent duplicate, never a double count. Receipts for one key that
    disagree on disposition quarantine the whole key: neither side counts,
    in either arrival order, and the conflict is reported instead of an
    order-dependent winner.
    """
    grouped: dict[tuple[object, ...], list[dict[str, object]]] = {}
    invalid = Counter()
    for receipt in receipts:
        result = results.get(receipt["ckr6_result_comment_id"])
        if result is None:
            invalid["receipt-result-not-found"] += 1
            continue
        reason = verify_receipt_against_result(
            receipt, result, result_comment_id=receipt["ckr6_result_comment_id"]
        )
        if reason is not None:
            invalid[reason] += 1
            continue
        grouped.setdefault(receipt_key(receipt), []).append(receipt)
    valid: dict[tuple[object, ...], dict[str, object]] = {}
    duplicates = 0
    conflicting = 0
    for key, group in grouped.items():
        signatures = {(r["disposition"], r["reason_code"]) for r in group}
        duplicates += len(group) - len(signatures)
        if len(signatures) > 1:
            conflicting += len(signatures) - 1
            continue  # quarantined: no usage event, no applied/skipped count
        valid[key] = group[0]
    return valid, invalid, duplicates, conflicting



def verified_lesson_application_events(
    comments_by_issue: Mapping[int, Iterable[Mapping[str, object]]],
) -> tuple[dict[str, object], ...]:
    """Receipt-backed lesson applications, deduplicated once per lesson/task.

    Reuse the existing trusted GitHub author, exact CKR6 result and source-
    revision verifier. An application is not merely a retrieval, selection,
    unsupported model claim, or duplicate comment. This read-only output is a
    safe input to a separately authorized counter reconciler; it grants no
    Notion write and cannot prove causal improvement.
    """
    results, receipts, _malformed = _collect_results_and_receipts(comments_by_issue)
    valid, _invalid, _duplicates, _conflicting = _verify_receipts(results, receipts)
    events: dict[tuple[str, str], dict[str, object]] = {}
    # Sorted so two verified receipts for one lesson/task under different
    # receipt keys emit the same event regardless of comment order.
    for receipt in sorted(valid.values(), key=lambda r: (
            str(r["lesson_id"]), str(r["task_ref"]), str(r["source_revision"]),
            int(r["ckr6_result_comment_id"]), str(r["reason_code"]))):
        if receipt["disposition"] != "applied":
            continue
        lesson_id, task_ref = receipt["lesson_id"], receipt["task_ref"]
        mission_key = (lesson_id, task_ref)
        if mission_key not in events:
            events[mission_key] = {
                "lesson_id": lesson_id,
                "task_ref": task_ref,
                "source_revision": receipt["source_revision"],
                "ckr6_result_comment_id": receipt["ckr6_result_comment_id"],
                "reason_code": receipt["reason_code"],
            }
    return tuple(events[key] for key in sorted(events))


def project_applied_prs(
    lesson_id: str,
    source_revision: str,
    comments_by_issue: Mapping[int, Iterable[Mapping[str, object]]],
    *,
    max_displayed: int = MAX_APPLIED_PRS_DISPLAYED,
) -> dict[str, object]:
    """Notion-facing "Applied in PRs" projection for one lesson revision.

    Pure and offline: consumes only already-acquired GitHub comments and the
    existing receipt verifier. Output is a display projection, not evidence
    and not a write: a PR appears here only when an independently verified
    lesson-use receipt (disposition ``applied``) binds this exact
    (lesson_id, source_revision) to that PR through a trusted CKR6 result
    that selected the same pair. A merged PR with no receipt, a skipped
    receipt, and any forged / wrong-PR / wrong-lesson / wrong-revision /
    stale-head / unknown-result / malformed receipt never appear.

    Applied PRs are NEVER merged into Source Link or Supporting Source Links;
    this projection carries no provenance fields and derives no counts for
    any Notion counter field. When there are no verified applications the
    projection says so explicitly (``display_text``), never "not applied".

    ``applied_prs`` is bounded (``max_displayed``, default 5) and ordered by
    PR number ascending; ``drill_through_url`` is the canonical GitHub
    search for the lesson id, the only route to the full history.
    ``notion_rich_text`` is the display form: one plain-text item per
    displayed PR URL, plus a trailing drill-through item only when more
    verified applications exist than are displayed, or a single
    "No verified applications" item when there are none.
    """
    if type(lesson_id) is not str or LESSON_ID.fullmatch(lesson_id) is None:
        raise ValueError("lesson_id must be a canonical Lesson ID")
    if type(source_revision) is not str or not source_revision:
        raise ValueError("source_revision must be a non-empty string")
    if type(max_displayed) is not int or not 1 <= max_displayed <= MAX_APPLIED_PRS_DISPLAYED:
        raise ValueError("max_displayed must be between 1 and 5")

    results, receipts, malformed = _collect_results_and_receipts(comments_by_issue)
    valid, invalid, _duplicates, _conflicting = _verify_receipts(results, receipts)

    # Exact-revision contract: a receipt verified for an OLDER revision of
    # the same lesson is evidence for that revision's projection only, never
    # for this one. lesson_id alone is not enough.
    lesson_receipts = sorted(
        (r for r in valid.values()
         if r["lesson_id"] == lesson_id and r["source_revision"] == source_revision),
        key=lambda r: (str(r["task_ref"]), int(r["ckr6_result_comment_id"]),
                       str(r["reason_code"])))
    rejected_for_this_lesson = Counter()
    for receipt in receipts:
        if receipt.get("lesson_id") != lesson_id:
            continue
        result = results.get(receipt["ckr6_result_comment_id"])
        if result is None:
            rejected_for_this_lesson["receipt-result-not-found"] += 1
        else:
            reason = verify_receipt_against_result(
                receipt, result, result_comment_id=receipt["ckr6_result_comment_id"]
            )
            if reason is not None:
                rejected_for_this_lesson[reason] += 1

    applied_prs: list[dict[str, object]] = []
    skipped_not_counted = 0
    verified_applied_non_pr = 0
    duplicates_for_this_lesson = 0
    seen_keys: set[tuple[object, ...]] = set()
    for receipt in lesson_receipts:
        key = receipt_key(receipt)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        if receipt["disposition"] == "skipped":
            skipped_not_counted += 1
            continue
        if receipt["disposition"] != "applied":
            continue
        match = _PR_URL.fullmatch(str(receipt["task_ref"]))
        if match is None:
            verified_applied_non_pr += 1  # verified use, but not a PR link
            continue
        applied_prs.append(
            {
                "pr_url": str(receipt["task_ref"]),
                "pr_number": int(match.group(1)),
                "reason_code": str(receipt["reason_code"]),
                # The binding evidence is the trusted CKR6 RESULT comment the
                # receipt was verified against; name the key after what it holds.
                "ckr6_result_comment_id": receipt["ckr6_result_comment_id"],
            }
        )
    applied_prs.sort(key=lambda item: item["pr_number"])
    # Duplicate receipt ids for this lesson/revision never double-count:
    # count repeats of an already-seen receipt key among the parsed receipts
    # naming this exact (lesson_id, source_revision).
    seen_dup_keys: set[tuple[object, ...]] = set()
    duplicates_for_this_lesson = 0
    for receipt in receipts:
        if receipt.get("lesson_id") != lesson_id or receipt.get("source_revision") != source_revision:
            continue
        key = receipt_key(receipt)
        if key in seen_dup_keys:
            duplicates_for_this_lesson += 1
        else:
            seen_dup_keys.add(key)

    total = len(applied_prs)
    displayed = applied_prs[:max_displayed]
    additional = total - len(displayed)
    drill_through_url = (
        "https://github.com/search?q="
        + quote(f"repo:Blummer92/agent-os {lesson_id}", safe="")
        + "&type=issues"
    )
    if total == 0:
        display_text = "No verified applications"
        notion_rich_text: list[dict[str, object]] = [
            {"type": "text", "text": {"content": "No verified applications"}}
        ]
    else:
        display_text = (
            f"Applied in {total} verified PR{'s' if total != 1 else ''}"
            + (f" (showing {len(displayed)})" if additional else "")
        )
        notion_rich_text = [
            {"type": "text", "text": {"content": str(item["pr_url"])}}
            for item in displayed
        ]
        if additional:
            notion_rich_text.append(
                {
                    "type": "text",
                    "text": {
                        "content": (
                            f"+{additional} more verified application"
                            f"{'s' if additional != 1 else ''} — full history: "
                            f"{drill_through_url}"
                        )
                    },
                }
            )
    return {
        "schema_version": APPLIED_PRS_PROJECTION_SCHEMA_VERSION,
        "projection": "applied-in-prs",
        "lesson_id": lesson_id,
        "source_revision": source_revision,
        "applied_prs": displayed,
        "verified_total": total,
        "displayed": len(displayed),
        "additional_count": additional,
        "drill_through_url": drill_through_url,
        "drill_through_label": f"Full GitHub-backed history for {lesson_id}",
        "display_text": display_text,
        "has_verified_applications": total > 0,
        "notion_rich_text": notion_rich_text,
        "rejected_for_this_lesson": dict(sorted(rejected_for_this_lesson.items())),
        "duplicates_ignored": duplicates_for_this_lesson,
        "skipped_not_counted": skipped_not_counted,
        "verified_applied_non_pr": verified_applied_non_pr,
        "malformed_receipt_markers": malformed.get("receipt", 0),
    }


def derive_lesson_metrics(comments_by_issue: Mapping[int, Iterable[Mapping[str, object]]]) -> dict[str, object]:
    """Pure derivation over already-acquired issue comments."""
    results, receipts, malformed = _collect_results_and_receipts(comments_by_issue)
    by_status = Counter()
    materiality = Counter()
    rejections = Counter()
    eligibility_blocks = Counter()
    candidates = Counter()
    candidate_core = Counter()
    refinements = Counter()
    selected: dict[tuple[str, str], int] = {}
    reads = 0
    for result in results.values():
        operation, status = result.get("operation"), result.get("status")
        by_status[f"{operation}:{status}"] += 1
        if result.get("materiality_source"):
            materiality[str(result["materiality_source"])] += 1
        if result.get("notion_read_performed") or status in {"sufficient", "insufficient"}:
            reads += 1
        if status == "rejected":
            for code in result.get("reason_codes", []):
                rejections[str(code)] += 1
        for item in result.get("rejected_candidate_provenance", []) or []:
            eligibility_blocks[f"{item.get('currentness')}:{item.get('provenance')}"] += 1
        for item in result.get("selected_lessons", []) or []:
            key = (item.get("lesson_id"), item.get("source_revision"))
            selected[key] = selected.get(key, 0) + 1
        if operation == "lesson-candidate":
            candidates[str(status)] += 1
            proposal = result.get("lesson_proposal") or {}
            if proposal.get("core_identity"):
                candidate_core[proposal["core_identity"]] += 1
        if operation == "lesson-refinement":
            refinements[str(status)] += 1

    valid, invalid, duplicates, conflicting = _verify_receipts(results, receipts)

    applied = Counter(r["reason_code"] for r in valid.values() if r["disposition"] == "applied")
    skipped = Counter(r["reason_code"] for r in valid.values() if r["disposition"] == "skipped")
    used = {(r["lesson_id"], r["source_revision"]) for r in valid.values()}
    refinement_signals = sorted({
        r["lesson_id"] for r in valid.values()
        if r["disposition"] == "skipped" and r["reason_code"] in REFINEMENT_SIGNAL_REASONS
    })
    return {
        "schema_version": METRICS_OUTPUT_SCHEMA_VERSION,
        "ckr6_results": dict(sorted(by_status.items())),
        "materiality_source": dict(sorted(materiality.items())),
        "notion_retrievals": reads,
        "rejected_requests": dict(sorted(rejections.items())),
        "eligibility_blocks": dict(sorted(eligibility_blocks.items())),
        "lessons_selected": len(selected),
        "selection_events": sum(selected.values()),
        "receipts": {
            "valid": len(valid),
            "applied": dict(sorted(applied.items())),
            "skipped": dict(sorted(skipped.items())),
            "invalid": dict(sorted(invalid.items())),
            "duplicates_ignored": duplicates,
            "conflicting": conflicting,
        },
        "selected_without_receipt": sorted(
            f"{lesson_id}@{revision}" for (lesson_id, revision) in selected if (lesson_id, revision) not in used
        ),
        "lesson_candidates": dict(sorted(candidates.items())),
        "candidate_recurrences": sum(1 for count in candidate_core.values() if count > 1),
        "refinement_proposals": dict(sorted(refinements.items())),
        "refinement_signals": refinement_signals,
        "malformed_markers": dict(sorted(malformed.items())),
        "causality_inferred": False,
        "authority_created": False,
    }


OUTCOME_PROJECTION_SCHEMA_VERSION = "1.0"
OUTCOME_STATES = ("verified-pass", "verified-fail", "conflicted", "stale", "wrong-identity", "incomplete",
                  "not-observed", "unavailable")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_BINDING = ("repository", "pr_number", "head_sha", "attempt_id")
_ATTEMPT_FIELDS = (*_BINDING, "invariant_id")
_PROVENANCE_INTS = ("workflow_run_id", "run_attempt", "job_id")
_PROVENANCE_HASHES = ("artifact_sha256", "verifier_sha256")
_PROVENANCE_FIELDS = _PROVENANCE_INTS + _PROVENANCE_HASHES


@dataclass(frozen=True, slots=True)
class AttemptKey:
    """One invariant observed on one exact head of one attempt of one pull request."""

    repository: str
    pr_number: int
    head_sha: str
    attempt_id: str
    invariant_id: str

    def __post_init__(self) -> None:
        if (type(self.repository) is not str or not self.repository or type(self.pr_number) is not int
                or self.pr_number < 1 or type(self.head_sha) is not str or not _HEX40.fullmatch(self.head_sha)
                or type(self.attempt_id) is not str or not self.attempt_id
                or type(self.invariant_id) is not str or not self.invariant_id):
            raise ValueError("invalid attempt key")

    def bind(self, record: Mapping[str, object], *, with_invariant: bool = False) -> str:
        """``same``; ``stale`` (same attempt, another head); or ``wrong-identity``."""
        fields = _ATTEMPT_FIELDS if with_invariant else _BINDING
        if not isinstance(record, Mapping):
            return "wrong-identity"
        for name in fields:
            if name == "head_sha":
                continue
            expected = getattr(self, name)
            if type(record.get(name)) is not type(expected) or record[name] != expected:
                return "wrong-identity"
        if record.get("head_sha") == self.head_sha:
            return "same"
        return "stale"



def guidance_identity_digest(selected: Iterable[Mapping[str, object]]) -> str:
    """Digest of ``(lesson_id, source_revision, guidance_sha256)`` in selection order (same form as PR-6's audit)."""
    from .ckr6_model_gateway.contract import canonical_json, sha256_text

    fields = ("lesson_id", "source_revision", "guidance_sha256")
    return sha256_text(canonical_json([{name: row[name] for name in fields} for row in selected]))


def _bound_records(key, records, *, empty, with_invariant=False):
    """Return matching records and the fallback state if none match."""
    bindings = [(key.bind(record, with_invariant=with_invariant), record) for record in records]
    same = [record for binding, record in bindings if binding == "same"]
    fallback = "stale" if any(binding == "stale" for binding, _ in bindings) else "wrong-identity" if bindings else empty
    return same, fallback


def _selection(key: AttemptKey, selections: Iterable[Mapping[str, object]]) -> tuple[dict[str, object], list]:
    same, fallback = _bound_records(key, selections, empty="missing")
    if not same:
        return {"state": fallback}, []
    observations = [s.get("observation") for s in same]
    if not all(isinstance(o, TaskStartObservation) for o in observations):
        return {"state": "incomplete"}, []
    observation = observations[0]
    if any(other != observation for other in observations[1:]):
        return {"state": "conflicted"}, []
    result = observation.result
    if (not isinstance(result, Mapping) or observation.reason != "result-consumed"
            or type(observation.request_comment_id) is not int or observation.request_comment_id < 1):
        return {"state": "incomplete"}, []
    if "repository" not in result or type(result.get("request_comment_id")) is not int:
        return {"state": "incomplete"}, []
    if result["repository"] != key.repository or result["request_comment_id"] != observation.request_comment_id:
        return {"state": "wrong-identity"}, []
    if observation.verified_no_match:
        return {"state": "complete-zero-selection", "request_comment_id": observation.request_comment_id}, []
    from .ckr6_fulfillment_ci import _selected_from_result

    selected = _selected_from_result(result)
    if selected is None:
        return {"state": "incomplete"}, []
    return {"state": "selected", "lesson_ids": [item.lesson_id for item in selected],
            "request_comment_id": observation.request_comment_id}, result["selected_lessons"]


def _delivery(key: AttemptKey, selection_state: str, selected: list,
              deliveries: Iterable[Mapping[str, object]]) -> dict[str, object]:
    same = [d for d in deliveries if key.bind(d) == "same"]
    if selection_state != "selected":
        return {"state": "unexpected-delivery" if same else "not-applicable"}
    if not same:
        return {"state": "not-observed"}
    expected = guidance_identity_digest(selected)
    if all(d.get("guidance_identity_sha256") == expected for d in same):
        return {"state": "unavailable"}  # A matching digest does not prove gateway delivery.
    return {"state": "identity-mismatch"}


def _reported_use(key: AttemptKey, receipts: Iterable[Mapping[str, object]]) -> dict[str, object]:
    # The #4122 receipt contract binds a lesson revision to a task and result.
    # Its schema has no head or attempt. Caller-added fields cannot supply that binding.
    same, _ = _bound_records(key, receipts, empty="none")
    comments = {}
    if any(type(r.get("id")) is not int or r["id"] < 1 for r in same):
        return {"state": "invalid", "self_reported": True, "counts_as_outcome": False}
    for record in same:
        comment_id = record.get("id")
        if comments.setdefault(comment_id, record) != record:
            return {"state": "conflicted", "self_reported": True, "counts_as_outcome": False}
    results, parsed, malformed = _collect_results_and_receipts({key.pr_number: comments.values()})
    if not same:
        state = "none"
    elif (malformed or not parsed
          or any(result.get("repository") != key.repository for result in results.values())
          or any(r["task_ref"] != f"https://github.com/{key.repository}/pull/{key.pr_number}" for r in parsed)):
        state = "invalid"
    else:
        _, invalid, _, conflicts = _verify_receipts(results, parsed)
        state = "invalid" if invalid else "conflicted" if conflicts else "unavailable"
    return {"state": state, "self_reported": True, "counts_as_outcome": False}


def _verdict_complete(verdict: Mapping[str, object]) -> bool:
    provenance = verdict.get("provenance")
    return (verdict.get("verdict") in ("passed", "failed") and isinstance(provenance, Mapping)
            and all(type(provenance.get(n)) is int and provenance[n] > 0 for n in _PROVENANCE_INTS)
            and all(type(provenance.get(n)) is str and _HEX64.fullmatch(provenance[n]) for n in _PROVENANCE_HASHES))


def _outcome(key: AttemptKey, verdicts: Iterable[Mapping[str, object]]) -> dict[str, object]:
    same, fallback = _bound_records(key, verdicts, empty="not-observed", with_invariant=True)
    if not same:
        return {"state": fallback}
    # Compare asserted facts only to identify disagreement. No acquiring reader
    # binds these inputs to an authenticated producer, artifact and verifier.
    claims = {(v["verdict"], *(v["provenance"][name] for name in _PROVENANCE_FIELDS))
              for v in same if _verdict_complete(v)}
    incomplete = any(not _verdict_complete(v) for v in same)
    if len(claims) > 1:
        return {"state": "conflicted", "incomplete": incomplete}
    outcome: dict[str, object] = {"state": "incomplete" if incomplete else "unavailable"}
    if claims:
        outcome["unverified_claim"] = list(claims.pop())
    return outcome


def project_attempt_outcome(key: AttemptKey, *, selections: Iterable[Mapping[str, object]] = (),
                            deliveries: Iterable[Mapping[str, object]] = (),
                            receipts: Iterable[Mapping[str, object]] = (),
                            verdicts: Iterable[Mapping[str, object]] = ()) -> dict[str, object]:
    """Project one attempt's selection, delivery, reported use and independent outcome as separate facts."""
    selection, selected = _selection(key, selections)
    outcome = _outcome(key, verdicts)
    identity = asdict(key)
    return {
        "schema_version": OUTCOME_PROJECTION_SCHEMA_VERSION,
        "key": identity,
        "selection": selection,
        "delivery": _delivery(key, selection["state"], selected, deliveries),
        "reported_use": _reported_use(key, receipts),
        "independent_outcome": outcome,
        "gap_review_candidate": None,
        "causality_inferred": False,
        "learning_effectiveness_claimed": False,
        "authority_created": False,
    }


def aggregate_attempt_outcomes(records: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """Counts only; unknown outcomes stay in the denominator and are never folded into pass or fail."""
    by_attempt = {}
    allowed = {
        "selection": {"missing", "stale", "wrong-identity", "incomplete", "conflicted", "complete-zero-selection", "selected"},
        "delivery": {"unavailable", "not-observed", "identity-mismatch", "unexpected-delivery", "not-applicable"},
        "reported_use": {"unavailable", "none", "invalid", "conflicted"},
        "independent_outcome": set(OUTCOME_STATES) - {"verified-pass", "verified-fail"},
    }
    for record in records:
        try:
            if record["schema_version"] != OUTCOME_PROJECTION_SCHEMA_VERSION:
                raise ValueError("invalid projection version")
            key = AttemptKey(**record["key"])
            observations = by_attempt.setdefault(key, {name: set() for name in allowed})
            for name in allowed:
                value = record[name]
                state = value["state"]
                if type(state) is not str:
                    raise ValueError("invalid projection state")
                if state not in allowed[name]:
                    state = "unavailable"
                observations[name].add((state, json.dumps(value, sort_keys=True, allow_nan=False)))
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            raise ValueError("invalid attempt projection") from exc
    totals = {name: Counter() for name in allowed}
    incomplete_attempts = 0
    for observations in by_attempt.values():
        for name, values in observations.items():
            states = {state for state, _ in values}
            state = next(iter(states)) if len(values) == 1 else "conflicted"
            if name == "independent_outcome":
                details = [(observed, json.loads(payload)) for observed, payload in values]
                incomplete = any(
                    observed == "incomplete" or (observed == "conflicted" and detail.get("incomplete") is True)
                    for observed, detail in details
                )
                incomplete_attempts += incomplete
                claims = {json.dumps(detail["unverified_claim"], sort_keys=True)
                          for _, detail in details if "unverified_claim" in detail}
                if "conflicted" in states or len(claims) > 1:
                    state = "conflicted"
                elif states <= {"unavailable", "incomplete"}:
                    state = "incomplete" if incomplete else "unavailable"
            totals[name][state] += 1
    return {
        "schema_version": OUTCOME_PROJECTION_SCHEMA_VERSION,
        "attempts": len(by_attempt),
        "independent_outcomes": {state: totals["independent_outcome"][state] for state in OUTCOME_STATES},
        "independent_incomplete_attempts": incomplete_attempts,
        "verified": 0,
        "unknown": len(by_attempt),
        "selection": dict(sorted(totals["selection"].items())),
        "delivery": dict(sorted(totals["delivery"].items())),
        "reported_use_self_reported": dict(sorted(totals["reported_use"].items())),
        "gap_review_candidates": 0,
        "causality_inferred": False,
        "learning_effectiveness_claimed": False,
        "authority_created": False,
    }


def acquire_issue_comments(repository: str, issues: Iterable[int], *, token: str = "") -> dict[int, list[dict]]:
    """Bounded read-only GET of issue comments. Never writes."""
    import urllib.request

    numbers = list(issues)
    if len(numbers) > MAX_ISSUES or any(type(n) is not int or n < 1 for n in numbers):
        raise ValueError("issues must be a bounded list of positive integers")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "agent-os-lesson-metrics"}
    if token:
        headers["Authorization"] = "Bearer " + token
    acquired: dict[int, list[dict]] = {}
    for number in numbers:
        comments: list[dict] = []
        for page in range(1, MAX_PAGES_PER_ISSUE + 1):
            url = f"https://api.github.com/repos/{repository}/issues/{number}/comments?per_page=100&page={page}"
            request = urllib.request.Request(url, method="GET", headers=headers)
            with urllib.request.urlopen(request, timeout=30) as response:
                batch = json.loads(response.read().decode("utf-8"))
            if type(batch) is not list:
                raise ValueError("unexpected comments payload")
            comments.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
        acquired[number] = comments
    return acquired


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", default="Blummer92/agent-os")
    parser.add_argument("--issues", required=True)
    args = parser.parse_args()
    issues = [int(value) for value in args.issues.split(",") if value.strip()]
    comments = acquire_issue_comments(args.repository, issues, token=os.environ.get("GITHUB_TOKEN", ""))
    print(json.dumps(derive_lesson_metrics(comments), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
