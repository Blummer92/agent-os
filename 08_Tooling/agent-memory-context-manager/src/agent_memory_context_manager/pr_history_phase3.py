"""Phase 3: bounded, read-only historical PR discovery (default-off).

History produces unqualified public-metadata leads, never qualified lessons,
selection, approval, execution, or write authority. All network I/O is injected
through the existing GitHub read-only adapter. No persistent index is created.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Sequence

from .pr_history_index import (
    HistoricalPrEvidence, HistoryProbe, _validate, _validate_head,
    _REPO, _TIME, build_synthetic_snapshot, evidence_digest,
    probe_synthetic_snapshot,
)

MAX_PAGES = 4
PAGE_SIZE = 50
MAX_RECORDS = 128
MAX_FILE_PAGES = 4
FILE_PAGE_SIZE = 100
MAX_PR_PATHS = 8
MAX_DISCOVERY_PATHS = 8
MAX_DISCOVERY_SYMBOLS = 8
_MAX_SOURCE_ROWS = MAX_PAGES * PAGE_SIZE


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoricalPage:
    repository: str
    task_head_sha: str
    number: int
    records: tuple[HistoricalPrEvidence, ...]
    has_more: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoricalStage:
    repository: str
    task_head_sha: str
    records: tuple[HistoricalPrEvidence, ...]
    corpus_sha256: str
    complete: bool = True
    authoritative: bool = False


def _identity(repository: object, head: object) -> None:
    _validate_head(head)
    if type(repository) is not str or _REPO.fullmatch(repository) is None:
        raise ValueError("history-repository-invalid")


def _stage_digest(repository: str, head: str,
                  rows: tuple[HistoricalPrEvidence, ...]) -> str:
    payload = {
        "schema": "agent-os-history-stage/v1",
        "repository": repository,
        "head": head,
        "rows": [[row.pr_number, evidence_digest(row)] for row in rows],
    }
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def _verified_stage(stage: HistoricalStage, repository: str, head: str
                    ) -> tuple[HistoricalPrEvidence, ...]:
    if (type(stage) is not HistoricalStage or stage.repository != repository
            or stage.task_head_sha != head
            or stage.complete is not True or stage.authoritative is not False
            or type(stage.records) is not tuple
            or not 0 <= len(stage.records) <= MAX_RECORDS
            or type(stage.corpus_sha256) is not str):
        raise ValueError("history-stage-invalid-or-stale")
    by_id: dict[int, HistoricalPrEvidence] = {}
    for record in stage.records:
        _validate(record)
        if record.repository != repository:
            raise ValueError("history-stage-repository-mismatch")
        if record.pr_number in by_id:
            raise ValueError("history-stage-duplicate")
        by_id[record.pr_number] = record
    if (tuple(by_id[key] for key in sorted(by_id)) != stage.records
            or stage.corpus_sha256 != _stage_digest(repository, head, stage.records)):
        raise ValueError("history-stage-digest-mismatch")
    return stage.records


def stage_history_pages(
    pages: Sequence[HistoricalPage], *, repository: str, task_head_sha: str,
    previous: HistoricalStage | None = None,
) -> HistoricalStage:
    """Validate a fully terminated bounded page chain before returning leads.

    Exactly identical replay is idempotent. A changed PR with the same identity
    fails closed; a new exact-head rebuild must be independently qualified.
    """
    _identity(repository, task_head_sha)
    if type(pages) not in (list, tuple) or not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError("history-page-count-invalid")
    by_id = {}
    if previous is not None:
        by_id = {
            record.pr_number: record
            for record in _verified_stage(previous, repository, task_head_sha)
        }
    for position, page in enumerate(pages, 1):
        if (type(page) is not HistoricalPage
                or page.repository != repository
                or page.task_head_sha != task_head_sha
                or type(page.number) is not int or page.number != position
                or type(page.records) is not tuple
                or len(page.records) > PAGE_SIZE
                or type(page.has_more) is not bool):
            raise ValueError("history-page-invalid-or-stale")
        if page.has_more != (position < len(pages)):
            raise ValueError("history-pages-incomplete")
        for record in page.records:
            _validate(record)
            if record.repository != repository:
                raise ValueError("history-record-repository-mismatch")
            prior = by_id.setdefault(record.pr_number, record)
            if prior != record:
                raise ValueError("history-pr-conflict")
            if len(by_id) > MAX_RECORDS:
                raise ValueError("history-record-limit")
    rows = tuple(by_id[key] for key in sorted(by_id))
    return HistoricalStage(
        repository=repository, task_head_sha=task_head_sha,
        records=rows, corpus_sha256=_stage_digest(repository, task_head_sha, rows),
    )


def _merged_record(repo: str, row: dict, paths: tuple[str, ...]
                   ) -> HistoricalPrEvidence:
    number = row.get("number")
    merge_sha = row.get("merge_commit_sha")
    updated = row.get("updated_at")
    if (type(number) is not int or not 0 < number <= 10_000_000
            or type(merge_sha) is not str
            or type(updated) is not str or _TIME.fullmatch(updated) is None
            or not paths):
        raise ValueError("history-github-pr-invalid")
    record = HistoricalPrEvidence(
        repository=repo, pr_number=number, merge_commit_sha=merge_sha,
        outcome="merged", matched_paths=paths, matched_symbols=(),
        # A merged PR does NOT establish that a review finding was fixed.
        finding_disposition="none",
        canonical_url=f"https://github.com/{repo}/pull/{number}",
        observed_at=updated, source_digest=str(),
    )
    record = replace(record, source_digest=evidence_digest(record))
    _validate(record)
    return record


def collect_merged_pr_pages(
    get_json: Callable[[str], object], *,
    repository: str, task_head_sha: str, updated_since: str,
) -> tuple[HistoricalPage, ...]:
    """Read bounded, complete GitHub REST pages using an injected GET-only seam.

    The caller's existing GitHub requester supplies the authentication and
    HTTP policy. The user-provided cutoff is a fixed ISO-UTC timestamp. Reject
    incomplete pagination: a full last page is never taken as exhaustion.
    No review prose, patch hunks, or private lesson text are retrieved.
    """
    _identity(repository, task_head_sha)
    if type(updated_since) is not str or _TIME.fullmatch(updated_since) is None:
        raise ValueError("history-cutoff-invalid")
    if not callable(get_json):
        raise TypeError("history-get-json-required")
    pages = []
    total = 0
    last_timestamp: str | None = None
    for number in range(1, MAX_PAGES + 1):
        url = (f"/repos/{repository}/pulls?state=closed&sort=updated"
               f"&direction=desc&per_page={PAGE_SIZE}&page={number}")
        raw = get_json(url)
        if type(raw) is not list or len(raw) > PAGE_SIZE:
            raise ValueError("history-github-page-invalid")
        rows = []
        # Preserve the actual cutoff timestamp, not a truthy flag.
        # A None sentinel means no out-of-window item was encountered.
        older_timestamp: str | None = None
        for item in raw:
            if type(item) is not dict:
                raise ValueError("history-github-pr-invalid")
            stamp = item.get("updated_at")
            if type(stamp) is not str or _TIME.fullmatch(stamp) is None:
                raise ValueError("history-github-timestamp-invalid")
            if last_timestamp is not None and stamp > last_timestamp:
                raise ValueError("history-github-order-invalid")
            last_timestamp = stamp
            if stamp < updated_since:
                older_timestamp = stamp
                continue
            if older_timestamp is not None:
                raise ValueError("history-github-order-invalid")
            if item.get("merged_at") is None:
                continue
            pr_number = item.get("number")
            if type(pr_number) is not int or not 0 < pr_number <= 10_000_000:
                raise ValueError("history-github-pr-invalid")
            if total >= MAX_RECORDS:
                raise ValueError("history-record-limit")
            paths = []
            for file_page in range(1, MAX_FILE_PAGES + 1):
                files = get_json(
                    f"/repos/{repository}/pulls/{pr_number}/files"
                    f"?per_page={FILE_PAGE_SIZE}&page={file_page}")
                if type(files) is not list or len(files) > FILE_PAGE_SIZE:
                    raise ValueError("history-github-files-invalid")
                for f in files:
                    if type(f) is not dict or type(f.get("filename")) is not str:
                        raise ValueError("history-github-files-invalid")
                    path = f["filename"]
                    if path not in paths:
                        paths.append(path)
                    if len(paths) > MAX_PR_PATHS:
                        raise ValueError("history-pr-paths-exceed-bound")
                if len(files) < FILE_PAGE_SIZE:
                    break
            else:
                raise ValueError("history-github-files-incomplete")
            rows.append(_merged_record(repository, item, tuple(sorted(paths))))
            total += 1
            if total > MAX_RECORDS:
                raise ValueError("history-record-limit")
        # Store rows, not disposable page flags that would be overwritten.
        pages.append(tuple(rows))
        if older_timestamp is not None or len(raw) < PAGE_SIZE:
            break
    else:
        raise ValueError("history-github-window-incomplete")
    return tuple(
        HistoricalPage(
            repository=repository, task_head_sha=task_head_sha, number=i + 1,
            records=rows, has_more=(i < len(pages) - 1),
        )
        for i, rows in enumerate(pages)
    )


def discover_history(
    stage: HistoricalStage, *, repository: str, task_head_sha: str,
    changed_paths: tuple[str, ...], changed_symbols: tuple[str, ...] = (),
    enabled: bool = False,
) -> HistoryProbe:
    """Default-off, advisory-only FTS5 probe; never qualifies any lesson."""
    if type(enabled) is not bool or not enabled:
        return HistoryProbe("unscorable", "history-discovery-disabled")
    _identity(repository, task_head_sha)
    rows = _verified_stage(stage, repository, task_head_sha)
    if (type(changed_paths) is not tuple or type(changed_symbols) is not tuple
            or len(changed_paths) > MAX_DISCOVERY_PATHS
            or len(changed_symbols) > MAX_DISCOVERY_SYMBOLS):
        return HistoryProbe("unscorable", "history-context-over-bound")
    if not rows:
        return HistoryProbe("unscorable", "history-empty-complete")
    raw = build_synthetic_snapshot(rows, task_head_sha=task_head_sha)
    digest = hashlib.sha256(raw).hexdigest()
    with tempfile.TemporaryDirectory(prefix="agent-os-phase3-discovery-") as tmp:
        path = Path(tmp) / "history.sqlite"
        path.write_bytes(raw)
        response = probe_synthetic_snapshot(
            path, approved_sha256=digest, task_head_sha=task_head_sha,
            repository=repository, changed_paths=changed_paths,
            changed_symbols=changed_symbols,
        )
    if response.state == "scored" and response.snapshot_sha256 != digest:
        return HistoryProbe("unavailable", "history-snapshot-mismatch")
    return response


def collect_and_discover(
    get_json: Callable[[str], object], *,
    repository: str, task_head_sha: str, updated_since: str,
    changed_paths: tuple[str, ...], changed_symbols: tuple[str, ...] = (),
    enabled: bool = False, previous: HistoricalStage | None = None,
) -> tuple[HistoricalStage | None, HistoryProbe]:
    """One explicit integration entrypoint; disabled means *zero* HTTP calls."""
    if type(enabled) is not bool or not enabled:
        return None, HistoryProbe("unscorable", "history-discovery-disabled")
    pages = collect_merged_pr_pages(
        get_json, repository=repository,
        task_head_sha=task_head_sha, updated_since=updated_since,
    )
    stage = stage_history_pages(
        pages, repository=repository, task_head_sha=task_head_sha,
        previous=previous,
    )
    return stage, discover_history(
        stage, repository=repository, task_head_sha=task_head_sha,
        changed_paths=changed_paths, changed_symbols=changed_symbols,
        enabled=True,
    )
