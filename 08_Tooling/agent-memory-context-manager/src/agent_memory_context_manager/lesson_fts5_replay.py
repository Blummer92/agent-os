"""Explicit offline PR-4 replay. Not imported by any production caller."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from .coding_knowledge_selection import CodingKnowledgeRequest, RetrievalEscalation
from .lesson_activation_bridge import (
    _applicability_refused_identity, _continuation_cursor, _without_refused_applicability,
    normalize_lesson_row,
)
from .lesson_fts5_shadow import FTS5ShadowComparison, compare_fts5_shadow
from .lesson_preflight import LessonRecordEvidence, LessonRetrievalStatus, plan_lesson_preflight
from .lesson_retrieval_orchestrator import (
    SNAPSHOT_MAX_PAGES, SNAPSHOT_MAX_ROWS, SNAPSHOT_PAGE_SIZE,
    build_escalation_query, orchestrate_lesson_retrieval, record_retrieval_attempt,
)

_MAX_RECEIPT_BYTES = 32 * 1024
_MAX_PAGE_BYTES = 2 * 1024 * 1024
_MAX_REQUEST_BYTES = 16 * 1024


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate snapshot key")
    return value


def _read_pinned(path: Path, digest: str | None, limit: int):
    # No lookup based on a receipt-supplied filename and no path outside the
    # explicitly supplied snapshot directory. Do not follow page symlinks.
    if path.is_symlink() or not path.is_file():
        raise ValueError("not a regular input")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit or (digest is not None and sha256(raw).hexdigest() != digest):
        raise ValueError("input bound or hash mismatch")
    return json.loads(raw, object_pairs_hook=_unique_object)


def compare_frozen_snapshot(
    request: CodingKnowledgeRequest, directory: Path, *, approved_receipt_sha256: str,
) -> FTS5ShadowComparison:
    """Replay a custodian-pinned canonical capture, never a caller completeness flag.

    The expected digest must come independently from the approving custodian.
    Matching it proves identity of bytes, not who approved or acquired them.
    The caller remains responsible for approving provenance and securing the
    snapshot, request and report. This function neither reads nor writes remotely.
    """
    if type(request) is not CodingKnowledgeRequest:
        raise TypeError("request must be CodingKnowledgeRequest")
    if (request.known_knowledge_refs or request.attempted_retrieval
            or not plan_lesson_preflight(request).retrieval_required):
        return FTS5ShadowComparison("unscorable", "request-not-full-snapshot-route")
    query = build_escalation_query(request, RetrievalEscalation.WORKSPACE_SEARCH)
    try:
        if (type(approved_receipt_sha256) is not str or len(approved_receipt_sha256) != 64
                or any(c not in "0123456789abcdef" for c in approved_receipt_sha256)):
            raise ValueError("receipt pin required")
        receipt = _read_pinned(directory / "receipt.json", approved_receipt_sha256, _MAX_RECEIPT_BYTES)
        entries = receipt["pages"]
        if (receipt["schema"] != "ckr500-canonical-snapshot/v1"
                or receipt["complete"] is not True or receipt["query"] != query
                or type(entries) is not list or not 1 <= len(entries) <= SNAPSHOT_MAX_PAGES):
            raise ValueError("snapshot manifest mismatch")
        pages = {}
        rows = []
        cursor = None
        for index, entry in enumerate(entries):
            filename = f"page_{index:03d}.json"
            if cursor in pages or entry["file"] != filename or type(entry["sha256"]) is not str:
                raise ValueError("snapshot page sequence invalid")
            page = _read_pinned(directory / filename, entry["sha256"], _MAX_PAGE_BYTES)
            page_rows = page["results"]
            if (type(page_rows) is not list or len(page_rows) > SNAPSHOT_PAGE_SIZE
                    or any(type(row) is not dict for row in page_rows)
                    or type(entry["rows"]) is not int or entry["rows"] != len(page_rows)
                    or entry["has_more"] is not page["has_more"]
                    or entry["next_cursor_present"] is not bool(page.get("next_cursor"))):
                raise ValueError("snapshot page receipt mismatch")
            rows.extend(page_rows)
            pages[cursor] = page
            cursor = _continuation_cursor(page, at_row_bound=len(rows) >= SNAPSHOT_MAX_ROWS)
            if (cursor is None) != (index == len(entries) - 1):
                raise ValueError("snapshot chain incomplete or has trailing pages")
        if type(receipt["total_rows"]) is not int or receipt["total_rows"] != len(rows):
            raise ValueError("snapshot row count mismatch")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
        return FTS5ShadowComparison("unscorable", "snapshot-evidence-invalid-or-incomplete")

    calls = []

    def replay(read_query):
        expected = dict(read_query)
        next_cursor = expected.pop("start_cursor", None)
        if expected != query or next_cursor not in pages or next_cursor in calls:
            raise RuntimeError("offline replay query or cursor mismatch")
        calls.append(next_cursor)
        return pages[next_cursor]

    baseline = orchestrate_lesson_retrieval(request, execute_read=replay, independent_assessment=True)
    if calls != list(pages) or baseline.retrieval_diagnostics.get("incomplete_reason_code"):
        return FTS5ShadowComparison("unscorable", "canonical-replay-incomplete")
    baseline_fields = {
        "baseline_ids": baseline.selected_lesson_ids,
        "baseline_status": baseline.lesson_retrieval_status.value,
    }
    if baseline.lesson_retrieval_status is LessonRetrievalStatus.MANUAL_REVIEW:
        return FTS5ShadowComparison("unscorable", "canonical-manual-review", **baseline_fields)
    # A canonical safe fallback is not a completed retrieval/selection.
    # In particular a provider failure without an incomplete-reason diagnostic
    # must not be relabeled as a qualified offline lexical comparison.
    if baseline.lesson_retrieval_status is LessonRetrievalStatus.UNAVAILABLE_SAFE_FALLBACK:
        return FTS5ShadowComparison("unscorable", "canonical-unavailable", **baseline_fields)

    normalized = []
    refused = set()
    for row in rows:
        try:
            evidence = normalize_lesson_row(row)
        except (TypeError, ValueError):
            continue
        if isinstance(evidence, LessonRecordEvidence):
            normalized.append(evidence)
        elif (identity := _applicability_refused_identity(evidence)) is not None:
            refused.add(identity)
    if len(normalized) != baseline.retrieval_diagnostics.get("normalized_rows"):
        return FTS5ShadowComparison("unscorable", "normalized-corpus-mismatch", **baseline_fields)
    usable = _without_refused_applicability(tuple(normalized), refused)
    compared = compare_fts5_shadow(
        record_retrieval_attempt(request, RetrievalEscalation.WORKSPACE_SEARCH),
        usable, snapshot_complete=True,
    )
    return replace(compared, **baseline_fields)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True, help="Private CKR6 issue-start envelope")
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--approved-receipt-sha256", required=True)
    args = parser.parse_args(argv)

    # Usage errors and --help do not require the execution-service package.
    from agent_os_execution_service.ckr6_github_bridge import _request, parse_envelope

    try:
        envelope = parse_envelope(_read_pinned(args.request, None, _MAX_REQUEST_BYTES))
        if envelope.operation != "issue-start":
            raise ValueError("not an issue-start request")
        report = compare_frozen_snapshot(
            _request(envelope), args.snapshot, approved_receipt_sha256=args.approved_receipt_sha256,
        )
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        report = FTS5ShadowComparison("unscorable", "offline-request-invalid")
    print(json.dumps({"mode": "offline-observation-only", **asdict(report)}, sort_keys=True))
    return 0 if report.state == "scored" else 2


if __name__ == "__main__":
    raise SystemExit(main())
