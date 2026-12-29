"""Resumable, bounded-per-batch public PR history collection (experimental).

The caller owns checkpoint persistence and optional SQLite state. Nothing here
opens a network connection, writes a file, selects a lesson, or grants authority.
An injected GET-only callable provides public GitHub REST metadata. Pagination
continues across batch boundaries rather than failing at a global PR/path cap.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, replace
from typing import Callable

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_TIME = re.compile(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
_VERSION = "agent-os-history-resume/v1"


class HistoryBoundaryError(ValueError):
    """Explicit refusal; callers must not claim collection completeness."""


def _identity(repository: str, head: str, cutoff: str) -> None:
    if type(repository) is not str or not _REPO.fullmatch(repository):
        raise HistoryBoundaryError("history-repository-invalid")
    if type(head) is not str or not _SHA.fullmatch(head):
        raise HistoryBoundaryError("history-head-invalid")
    if type(cutoff) is not str or not _TIME.fullmatch(cutoff):
        raise HistoryBoundaryError("history-cutoff-invalid")


def _path(value: object) -> bool:
    return (type(value) is str and 0 < len(value) <= 4096
            and not value.startswith("/") and "\\" not in value
            and all(part not in ("", ".", "..") for part in value.split("/"))
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True,
             separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


@dataclass(frozen=True, kw_only=True)
class BatchBudget:
    """Resource budget for ONE call, not a lifetime history cap."""
    max_requests: int = 32
    pr_page_size: int = 50
    file_page_size: int = 100
    max_response_bytes: int = 4 * 1024 * 1024

    def validate(self) -> None:
        if (type(self.max_requests) is not int or not 2 <= self.max_requests <= 128
                or type(self.pr_page_size) is not int or not 1 <= self.pr_page_size <= 100
                or type(self.file_page_size) is not int or not 1 <= self.file_page_size <= 100
                or type(self.max_response_bytes) is not int
                or not 4096 <= self.max_response_bytes <= 16 * 1024 * 1024):
            raise HistoryBoundaryError("history-batch-budget-invalid")


@dataclass(frozen=True, kw_only=True)
class HistoricalRecord:
    repository: str
    pr_number: int
    updated_at: str
    merge_commit_sha: str
    paths: tuple[str, ...]
    source_digest: str

    def verify(self) -> None:
        if (type(self.repository) is not str or not _REPO.fullmatch(self.repository)
                or type(self.pr_number) is not int or not 0 < self.pr_number <= 10_000_000
                or type(self.updated_at) is not str or not _TIME.fullmatch(self.updated_at)
                or type(self.merge_commit_sha) is not str or not _SHA.fullmatch(self.merge_commit_sha)
                or type(self.paths) is not tuple or not self.paths
                or tuple(sorted(set(self.paths))) != self.paths
                or not all(_path(p) for p in self.paths)
                or type(self.source_digest) is not str
                or self.source_digest != _digest(self._data())):
            raise HistoryBoundaryError("history-record-invalid")

    def _data(self) -> dict:
        return {"repository": self.repository, "pr_number": self.pr_number,
                "updated_at": self.updated_at, "merge_commit_sha": self.merge_commit_sha,
                "paths": list(self.paths)}


def _record(repo: str, number: int, stamp: str, sha: str, paths: tuple[str, ...]) -> HistoricalRecord:
    item = HistoricalRecord(repository=repo, pr_number=number, updated_at=stamp,
                            merge_commit_sha=sha, paths=tuple(sorted(set(paths))),
                            source_digest="")
    item = replace(item, source_digest=_digest(item._data()))
    item.verify()
    return item


@dataclass(frozen=True, kw_only=True)
class PendingFiles:
    pr_number: int
    updated_at: str
    merge_commit_sha: str
    next_file_page: int
    paths: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class HistoryCheckpoint:
    repository: str
    task_head_sha: str
    updated_since: str
    pr_page_size: int
    file_page_size: int
    next_pr_page: int = 1
    next_row_index: int = 0
    page_digest: str | None = None
    pending: PendingFiles | None = None
    last_updated_at: str | None = None
    pages_fetched: int = 0
    prs_examined: int = 0
    prs_indexed: int = 0
    prs_unchanged: int = 0
    files_pages_fetched: int = 0
    complete: bool = False
    completion_reason: str | None = None
    integrity_sha256: str = ""

    def _data(self) -> dict:
        value = asdict(self)
        value.pop("integrity_sha256")
        return {"schema": _VERSION, **value}

    def seal(self) -> HistoryCheckpoint:
        return replace(self, integrity_sha256=_digest(self._data()))

    def verify(self) -> None:
        _identity(self.repository, self.task_head_sha, self.updated_since)
        if (type(self.pr_page_size) is not int or not 1 <= self.pr_page_size <= 100
                or type(self.file_page_size) is not int or not 1 <= self.file_page_size <= 100
                or type(self.next_pr_page) is not int or self.next_pr_page < 1
                or type(self.next_row_index) is not int or self.next_row_index < 0
                or (self.page_digest is not None and
                    (type(self.page_digest) is not str or not re.fullmatch("[0-9a-f]{64}", self.page_digest)))
                or (self.last_updated_at is not None and
                    (type(self.last_updated_at) is not str or not _TIME.fullmatch(self.last_updated_at)))
                or any(type(x) is not int or x < 0 for x in
                       (self.pages_fetched, self.prs_examined, self.prs_indexed, self.prs_unchanged, self.files_pages_fetched))
                or type(self.complete) is not bool
                or (self.complete and self.completion_reason not in ("terminal-page", "cutoff-reached"))
                or (not self.complete and self.completion_reason is not None)
                or (self.page_digest is None and self.next_row_index != 0)
                or (self.pending is not None and self.complete)):
            raise HistoryBoundaryError("history-checkpoint-invalid")
        if self.pending is not None:
            p = self.pending
            if (type(p) is not PendingFiles or type(p.pr_number) is not int
                    or not 0 < p.pr_number <= 10_000_000
                    or type(p.updated_at) is not str or not _TIME.fullmatch(p.updated_at)
                    or type(p.merge_commit_sha) is not str or not _SHA.fullmatch(p.merge_commit_sha)
                    or type(p.next_file_page) is not int or p.next_file_page < 1
                    or type(p.paths) is not tuple or not all(_path(x) for x in p.paths)
                    or len(set(p.paths)) != len(p.paths)
                    or self.page_digest is None):
                raise HistoryBoundaryError("history-checkpoint-pending-invalid")
        if self.integrity_sha256 != _digest(self._data()):
            raise HistoryBoundaryError("history-checkpoint-integrity-mismatch")

    def to_json(self) -> str:
        self.verify()
        return json.dumps({**self._data(), "integrity_sha256": self.integrity_sha256},
                          sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, serialized: str) -> HistoryCheckpoint:
        try:
            raw = json.loads(serialized)
            if type(raw) is not dict or raw.pop("schema") != _VERSION:
                raise ValueError()
            if raw.get("pending") is not None:
                p = raw["pending"]
                if type(p) is not dict or type(p.get("paths")) is not list:
                    raise ValueError()
                raw["pending"] = PendingFiles(**{**p, "paths": tuple(p["paths"])})
            value = cls(**raw)
            value.verify()
            return value
        except (ValueError, TypeError, KeyError) as exc:
            raise HistoryBoundaryError("history-checkpoint-parse-invalid") from exc


@dataclass(frozen=True, kw_only=True)
class HistoryBatch:
    records: tuple[HistoricalRecord, ...]
    checkpoint: HistoryCheckpoint
    requests_made: int
    status: str


def start_history(repository: str, task_head_sha: str, updated_since: str,
                  *, budget: BatchBudget = BatchBudget()) -> HistoryCheckpoint:
    _identity(repository, task_head_sha, updated_since)
    budget.validate()
    return HistoryCheckpoint(repository=repository, task_head_sha=task_head_sha,
                             updated_since=updated_since, pr_page_size=budget.pr_page_size,
                             file_page_size=budget.file_page_size).seal()


def collect_history_batch(get_json: Callable[[str], object], *,
                          checkpoint: HistoryCheckpoint,
                          budget: BatchBudget = BatchBudget(),
                          known_versions: dict[int, tuple[str, str]] | None = None) -> HistoryBatch:
    """Fetch at most budget.max_requests; return explicit durable continuation.

    A partial batch is never a complete history. Page-drift during a resumed
    page fails closed instead of silently skipping PRs after reordering.
    """
    budget.validate()
    checkpoint.verify()
    if (budget.pr_page_size != checkpoint.pr_page_size
            or budget.file_page_size != checkpoint.file_page_size):
        raise HistoryBoundaryError("history-pagination-budget-changed")
    if not callable(get_json):
        raise HistoryBoundaryError("history-get-required")
    if (known_versions is not None and
            (type(known_versions) is not dict or
             any(type(k) is not int or not 0 < k <= 10_000_000
                 or type(v) is not tuple or len(v) != 2
                 or type(v[0]) is not str or not _TIME.fullmatch(v[0])
                 or type(v[1]) is not str or not _SHA.fullmatch(v[1])
                 for k, v in known_versions.items()))):
        raise HistoryBoundaryError("history-known-versions-invalid")
    if checkpoint.complete:
        return HistoryBatch(records=(), checkpoint=checkpoint, requests_made=0, status="complete")
    state = checkpoint
    results: list[HistoricalRecord] = []
    calls = 0

    def fetch(url: str) -> list:
        nonlocal calls
        if calls >= budget.max_requests:
            raise AssertionError("request budget exceeded")
        raw = get_json(url)
        calls += 1
        if type(raw) is not list:
            raise HistoryBoundaryError("history-response-not-list")
        if len(json.dumps(raw, ensure_ascii=True).encode()) > budget.max_response_bytes:
            raise HistoryBoundaryError("history-response-too-large")
        return raw

    while calls < budget.max_requests:
        page = state.next_pr_page
        url = (f"/repos/{state.repository}/pulls?state=closed&sort=updated"
               f"&direction=desc&per_page={budget.pr_page_size}&page={page}")
        raw = fetch(url)
        state = replace(state, pages_fetched=state.pages_fetched + 1)
        if len(raw) > budget.pr_page_size:
            raise HistoryBoundaryError("history-pr-page-oversized")
        fingerprint_rows = []
        for item in raw:
            if type(item) is not dict:
                raise HistoryBoundaryError("history-pr-row-not-object")
            fingerprint_rows.append([item.get(k) for k in
                                     ("number", "updated_at", "merged_at", "merge_commit_sha")])
        fingerprint = _digest({"page": page, "rows": fingerprint_rows})
        if state.page_digest is not None and state.page_digest != fingerprint:
            raise HistoryBoundaryError("history-page-drift-restart-required")
        state = replace(state, page_digest=fingerprint)
        if state.next_row_index > len(raw):
            raise HistoryBoundaryError("history-checkpoint-row-out-of-range")
        while state.next_row_index < len(raw):
            item = raw[state.next_row_index]
            stamp = item.get("updated_at")
            if type(stamp) is not str or not _TIME.fullmatch(stamp):
                raise HistoryBoundaryError("history-timestamp-invalid")
            if state.last_updated_at is not None and stamp > state.last_updated_at:
                raise HistoryBoundaryError("history-order-invalid")
            if stamp < state.updated_since:
                state = replace(state, complete=True, completion_reason="cutoff-reached",
                                pending=None)
                break
            if item.get("merged_at") is None:
                state = replace(state, prs_examined=state.prs_examined + 1,
                                next_row_index=state.next_row_index + 1,
                                last_updated_at=stamp)
                continue
            number = item.get("number")
            sha = item.get("merge_commit_sha")
            if (type(number) is not int or not 0 < number <= 10_000_000
                    or type(sha) is not str or not _SHA.fullmatch(sha)):
                raise HistoryBoundaryError("history-merged-pr-invalid")
            known = known_versions.get(number) if known_versions is not None else None
            if (state.pending is None and known is not None
                    and (stamp < known[0] or (stamp == known[0] and sha == known[1]))):
                # Already indexed at this GitHub update version; avoid
                # re-fetching its entire changed-file history on overlap.
                state = replace(state, prs_examined=state.prs_examined + 1,
                                prs_unchanged=state.prs_unchanged + 1,
                                next_row_index=state.next_row_index + 1,
                                last_updated_at=stamp)
                continue
            if state.pending is not None:
                pending = state.pending
                if (pending.pr_number != number or pending.updated_at != stamp
                        or pending.merge_commit_sha != sha):
                    raise HistoryBoundaryError("history-pending-pr-drift")
            else:
                pending = PendingFiles(pr_number=number, updated_at=stamp,
                                       merge_commit_sha=sha, next_file_page=1)
            while calls < budget.max_requests:
                files = fetch(f"/repos/{state.repository}/pulls/{number}/files"
                              f"?per_page={budget.file_page_size}&page={pending.next_file_page}")
                state = replace(state, files_pages_fetched=state.files_pages_fetched + 1)
                if len(files) > budget.file_page_size:
                    raise HistoryBoundaryError("history-files-page-oversized")
                paths = set(pending.paths)
                for entry in files:
                    if type(entry) is not dict or not _path(entry.get("filename")):
                        raise HistoryBoundaryError("history-file-path-invalid")
                    paths.add(entry["filename"])
                pending = replace(pending, paths=tuple(sorted(paths)),
                                  next_file_page=pending.next_file_page + 1)
                if len(files) < budget.file_page_size:
                    if not pending.paths:
                        raise HistoryBoundaryError("history-merged-pr-no-paths")
                    results.append(_record(state.repository, number, stamp, sha,
                                           pending.paths))
                    state = replace(state, pending=None,
                                    prs_examined=state.prs_examined + 1,
                                    prs_indexed=state.prs_indexed + 1,
                                    next_row_index=state.next_row_index + 1,
                                    last_updated_at=stamp)
                    break
            else:
                state = replace(state, pending=pending)
                break
            if state.pending is not None:  # paused in a changed-files sequence
                break
        if state.complete:
            break
        if state.pending is not None or state.next_row_index < len(raw):
            break  # call budget exhausted, continue this exact page next time
        if len(raw) < budget.pr_page_size:
            state = replace(state, complete=True, completion_reason="terminal-page",
                            page_digest=None, next_row_index=0)
            break
        state = replace(state, next_pr_page=page + 1, next_row_index=0,
                        page_digest=None)
    state = state.seal()
    state.verify()
    return HistoryBatch(records=tuple(results), checkpoint=state,
                        requests_made=calls,
                        status="complete" if state.complete else "partial")


def merge_history_delta(previous: tuple[HistoricalRecord, ...],
                        incoming: tuple[HistoricalRecord, ...]) -> tuple[HistoricalRecord, ...]:
    """Idempotent upsert across batches and overlapping incremental refreshes."""
    if type(previous) is not tuple or type(incoming) is not tuple:
        raise HistoryBoundaryError("history-delta-type-invalid")
    by_id: dict[tuple[str, int], HistoricalRecord] = {}
    for row in (*previous, *incoming):
        row.verify()
        key = (row.repository, row.pr_number)
        old = by_id.get(key)
        if old is None or row.updated_at > old.updated_at:
            by_id[key] = row
        elif row.updated_at == old.updated_at and row != old:
            raise HistoryBoundaryError("history-delta-same-version-conflict")
    return tuple(by_id[k] for k in sorted(by_id))


def apply_history_delta_sqlite(connection: sqlite3.Connection,
                               incoming: tuple[HistoricalRecord, ...]) -> tuple[int, int]:
    """Atomic, caller-managed durable index; no file/path is created by us.

    Return (inserted_or_updated, unchanged_or_stale). The caller decides where
    and whether to persist its SQLite connection and checkpoint JSON.
    """
    if type(incoming) is not tuple:
        raise HistoryBoundaryError("history-delta-type-invalid")
    for row in incoming:
        row.verify()
    connection.execute("SAVEPOINT history_delta")
    try:
        connection.execute("""CREATE TABLE IF NOT EXISTS historical_pr (
            repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
            updated_at TEXT NOT NULL, merge_commit_sha TEXT NOT NULL,
            paths_json TEXT NOT NULL, source_digest TEXT NOT NULL,
            PRIMARY KEY (repository, pr_number))""")
        connection.execute("""CREATE TABLE IF NOT EXISTS historical_pr_path (
            repository TEXT NOT NULL, pr_number INTEGER NOT NULL, path TEXT NOT NULL,
            PRIMARY KEY (repository, pr_number, path))""")
        updated, unchanged = 0, 0
        for row in incoming:
            old = connection.execute(
                "SELECT updated_at, source_digest FROM historical_pr WHERE repository=? AND pr_number=?",
                (row.repository, row.pr_number)).fetchone()
            if old is not None:
                if old[0] > row.updated_at:
                    unchanged += 1
                    continue
                if old[0] == row.updated_at:
                    if old[1] != row.source_digest:
                        raise HistoryBoundaryError("history-delta-same-version-conflict")
                    unchanged += 1
                    continue
            connection.execute("""INSERT INTO historical_pr VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(repository,pr_number) DO UPDATE SET
                updated_at=excluded.updated_at,
                merge_commit_sha=excluded.merge_commit_sha,
                paths_json=excluded.paths_json,
                source_digest=excluded.source_digest""",
                (row.repository, row.pr_number, row.updated_at, row.merge_commit_sha,
                 json.dumps(row.paths), row.source_digest))
            connection.execute("DELETE FROM historical_pr_path WHERE repository=? AND pr_number=?",
                               (row.repository, row.pr_number))
            connection.executemany("INSERT INTO historical_pr_path VALUES (?, ?, ?)",
                                   ((row.repository, row.pr_number, path) for path in row.paths))
            updated += 1
        connection.execute("RELEASE SAVEPOINT history_delta")
        return updated, unchanged
    except Exception:
        connection.execute("ROLLBACK TO SAVEPOINT history_delta")
        connection.execute("RELEASE SAVEPOINT history_delta")
        raise
