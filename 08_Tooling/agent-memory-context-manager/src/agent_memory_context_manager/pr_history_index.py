"""Synthetic-only, offline PR-history discovery experiment (Phase 2).

No network, credential, Notion, production selector, Scheduler or worker imports.
FTS5 ranks *unqualified* leads; no output from this module is an approval,
an applicable lesson, or evidence that an issuer or GitHub record is trusted.
Private review prose is never a field in the schema.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

_SCHEMA = "agent-os-pr-history-synthetic/v1"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9])?/"
                   r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9])?\Z")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_TIME = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_WORD = re.compile(r"[A-Za-z0-9_]{2,64}")
_OUTCOMES = frozenset(("merged", "closed-unmerged", "reverted"))
_DISPOSITIONS = frozenset(("fixed", "dismissed", "unresolved", "none"))
_MAX_ROWS = 128
_MAX_LINKS = 8
_MAX_LEADS = 10
_MAX_BYTES = 2 * 1024 * 1024
_STOP = frozenset(("src", "py", "tests", "test", "docs", "md"))


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoricalPrEvidence:
    """Public, finite synthetic record; never a trusted VerifiedObservation."""

    repository: str
    pr_number: int
    merge_commit_sha: str | None
    outcome: Literal["merged", "closed-unmerged", "reverted"]
    matched_paths: tuple[str, ...]
    matched_symbols: tuple[str, ...]
    finding_disposition: Literal["fixed", "dismissed", "unresolved", "none"]
    canonical_url: str
    observed_at: str
    source_digest: str
    authoritative: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class HistoryLead:
    """Diagnostic discovery lead only; never passed into selected lessons."""

    pr_number: int
    canonical_url: str
    outcome: str
    finding_disposition: str
    matched_paths: tuple[str, ...]
    matched_symbols: tuple[str, ...]
    source_digest: str
    authoritative: Literal[False] = False


@dataclass(frozen=True, slots=True)
class HistoryProbe:
    state: Literal["scored", "unscorable", "unavailable"]
    reason: str
    leads: tuple[HistoryLead, ...] = ()
    snapshot_sha256: str | None = None


def _path(value: object) -> bool:
    return (
        type(value) is str and 1 <= len(value) <= 192
        # Split validation rejects absolute, empty and dot segments; the
        # character allowlist independently excludes backslash and NUL.
        # Repeating those checks created semantically equivalent guards.
        and all(part not in ("", ".", "..") for part in value.split("/"))
        and re.fullmatch(r"[A-Za-z0-9_./-]+", value) is not None
    )


def _links(values: object, validator) -> bool:
    return (
        type(values) is tuple and len(values) <= _MAX_LINKS
        and len(set(values)) == len(values)
        and all(validator(item) for item in values)
    )


def _canonical_record(row: HistoricalPrEvidence) -> dict[str, object]:
    return {
        "repository": row.repository,
        "pr_number": row.pr_number,
        "merge_commit_sha": row.merge_commit_sha,
        "outcome": row.outcome,
        "matched_paths": list(row.matched_paths),
        "matched_symbols": list(row.matched_symbols),
        "finding_disposition": row.finding_disposition,
        "canonical_url": row.canonical_url,
        "observed_at": row.observed_at,
    }


def evidence_digest(row: HistoricalPrEvidence) -> str:
    """Checksum of bounded fields only. NOT an authenticated source signature."""
    # All accepted record fields are ASCII-only and contain no floating-point
    # values; avoid redundant JSON options with equivalent mutation branches.
    raw = json.dumps(_canonical_record(row), sort_keys=True,
                     separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _validate(row: HistoricalPrEvidence) -> None:
    if type(row) is not HistoricalPrEvidence:
        raise ValueError("record-type-invalid")
    if (type(row.repository) is not str or not _REPO.fullmatch(row.repository)
            or type(row.pr_number) is not int or not 0 < row.pr_number <= 10_000_000
            or (row.merge_commit_sha is not None
                and (type(row.merge_commit_sha) is not str
                     or not _SHA.fullmatch(row.merge_commit_sha)))
            or row.outcome not in _OUTCOMES
            or row.finding_disposition not in _DISPOSITIONS
            or not _links(row.matched_paths, _path)
            or not _links(row.matched_symbols,
                          lambda s: type(s) is str and _NAME.fullmatch(s) is not None)
            or not (row.matched_paths or row.matched_symbols)
            or type(row.observed_at) is not str or not _TIME.fullmatch(row.observed_at)
            or type(row.canonical_url) is not str
            or row.canonical_url !=
               f"https://github.com/{row.repository}/pull/{row.pr_number}"
            or type(row.source_digest) is not str
            or not _DIGEST.fullmatch(row.source_digest)
            or row.source_digest != evidence_digest(row)
            or row.authoritative is not False):
        raise ValueError("record-invalid")
    if (row.outcome == "merged" and row.merge_commit_sha is None
            or row.outcome == "closed-unmerged" and row.merge_commit_sha is not None):
        raise ValueError("record-outcome-conflict")


def _validate_head(head: object) -> None:
    if type(head) is not str or not _SHA.fullmatch(head):
        raise ValueError("task-head-invalid")


def _terms(paths: tuple[str, ...], symbols: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted({
        term.lower() for value in (*paths, *symbols) for term in _WORD.findall(value)
        if term.lower() not in _STOP
    }))


def build_synthetic_snapshot(
    records: Sequence[HistoricalPrEvidence], *, task_head_sha: str,
) -> bytes:
    """Build a disposable FTS5 + relational SQLite snapshot entirely in memory.

    Caller supplies explicitly synthetic public-metadata fixtures. No filesystem
    store, ingest, GitHub reads or production integrations are performed.
    """
    _validate_head(task_head_sha)
    if type(records) not in (list, tuple) or not 0 < len(records) <= _MAX_ROWS:
        raise ValueError("record-count-invalid")
    by_identity: dict[tuple[str, int], HistoricalPrEvidence] = {}
    for row in records:
        _validate(row)
        key = (row.repository, row.pr_number)
        old = by_identity.setdefault(key, row)
        if old != row:
            raise ValueError("conflicting-pr-identity")
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO meta VALUES ('schema', ?)", (_SCHEMA,))
        con.execute("INSERT INTO meta VALUES ('task_head_sha', ?)", (task_head_sha,))
        con.execute("""CREATE TABLE history (
            id INTEGER PRIMARY KEY, repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
            outcome TEXT NOT NULL, finding_disposition TEXT NOT NULL,
            canonical_url TEXT NOT NULL, source_digest TEXT NOT NULL,
            UNIQUE(repository, pr_number))""")
        con.execute("CREATE TABLE paths (history_id INTEGER NOT NULL, path TEXT NOT NULL, UNIQUE(history_id, path))")
        con.execute("CREATE TABLE symbols (history_id INTEGER NOT NULL, symbol TEXT NOT NULL, UNIQUE(history_id, symbol))")
        con.execute("CREATE INDEX paths_by_name ON paths(path)")
        con.execute("CREATE INDEX symbols_by_name ON symbols(symbol)")
        con.execute("CREATE VIRTUAL TABLE history_fts USING fts5(path_terms, symbol_terms, tokenize='unicode61')")
        for idx, row in enumerate(sorted(by_identity.values(),
                                         key=lambda x: (x.repository, x.pr_number)), 1):
            con.execute("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?)", (
                idx, row.repository, row.pr_number, row.outcome, row.finding_disposition,
                row.canonical_url, row.source_digest,
            ))
            con.executemany("INSERT INTO paths VALUES (?, ?)",
                            ((idx, name) for name in row.matched_paths))
            con.executemany("INSERT INTO symbols VALUES (?, ?)",
                            ((idx, name) for name in row.matched_symbols))
            con.execute("INSERT INTO history_fts(rowid, path_terms, symbol_terms) VALUES (?, ?, ?)",
                        (idx, " ".join(row.matched_paths), " ".join(row.matched_symbols)))
        con.commit()
        if not hasattr(con, "serialize"):
            raise ValueError("sqlite-serialization-unavailable")
        snapshot = con.serialize()
        if len(snapshot) > _MAX_BYTES:
            raise ValueError("snapshot-too-large")
        return snapshot
    finally:
        con.close()


def _regular_bytes(path: Path) -> bytes:
    if path.is_symlink():
        raise ValueError("snapshot-symlink")
    # O_NONBLOCK: opening a FIFO O_RDONLY blocks until a writer appears, so
    # without it the fstat regular-file check below is never reached and the
    # caller hangs indefinitely. It is a no-op for regular files.
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0))
    try:
        fd = os.open(path, flags)
    except (OSError, ValueError) as exc:
        raise ValueError("snapshot-unavailable") from exc
    # Validate descriptor identity before creating a buffered stream:
    # fdopen raises IsADirectoryError otherwise, bypassing the refusal code.
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_BYTES:
            raise ValueError("snapshot-not-regular-or-bounded")
        with os.fdopen(fd, "rb") as stream:
            fd = -1  # Buffered stream closes its descriptor.
            data = stream.read(_MAX_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)
    if not 0 < len(data) <= _MAX_BYTES:
        raise ValueError("snapshot-size-invalid")
    return data

def probe_synthetic_snapshot(
    path: Path,
    *,
    approved_sha256: str,
    task_head_sha: str,
    repository: str,
    changed_paths: tuple[str, ...],
    changed_symbols: tuple[str, ...] = (),
) -> HistoryProbe:
    """Read a hash-pinned synthetic SQLite file as data, not authority.

    The SHA pin proves byte equality, not reviewer approval. A real blinded
    custodian, issuer and scorer remain required by #4054 before promotion.
    """
    try:
        _validate_head(task_head_sha)
        if (type(approved_sha256) is not str or not _DIGEST.fullmatch(approved_sha256)
                or type(repository) is not str or not _REPO.fullmatch(repository)
                or not _links(changed_paths, _path)
                or not _links(changed_symbols,
                              lambda s: type(s) is str and _NAME.fullmatch(s) is not None)):
            return HistoryProbe("unscorable", "request-invalid")
        if not (changed_paths or changed_symbols):
            return HistoryProbe("unscorable", "context-empty")
        raw = _regular_bytes(path)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != approved_sha256:
            return HistoryProbe("unavailable", "snapshot-sha256-mismatch")
        con = sqlite3.connect(":memory:")
        try:
            if not hasattr(con, "deserialize"):
                return HistoryProbe("unavailable", "sqlite-deserialization-unavailable")
            con.deserialize(raw)
            if con.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                return HistoryProbe("unavailable", "history-index-corrupt")
            meta = dict(con.execute("SELECT key, value FROM meta"))
            if meta.get("schema") != _SCHEMA:
                return HistoryProbe("unavailable", "snapshot-schema-invalid")
            if meta.get("task_head_sha") != task_head_sha:
                return HistoryProbe("unscorable", "context-head-mismatch")
            # Validate relational + FTS5 objects exist before returning any leads.
            for table in ("history", "paths", "symbols", "history_fts"):
                con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            tokens = _terms(changed_paths, changed_symbols)
            if not tokens or len(tokens) > 64:
                return HistoryProbe("unscorable", "search-hints-absent-or-oversized")
            query = " OR ".join('"' + term + '"' for term in tokens)
            hits = con.execute(
                """SELECT h.id, h.pr_number, h.canonical_url, h.outcome,
                          h.finding_disposition, h.source_digest,
                          bm25(history_fts) AS rank
                   FROM history_fts JOIN history h ON h.id = history_fts.rowid
                   WHERE h.repository = ? AND history_fts MATCH ?
                   ORDER BY rank, h.pr_number, h.id""",
                (repository, query),
            ).fetchall()
            leads = []
            for index, number, url, outcome, disposition, source_digest, _score in hits:
                # Lexical similarity is insufficient: require at least one
                # exact current path or symbol overlap in relational tables.
                row_paths = {x[0] for x in con.execute(
                    "SELECT path FROM paths WHERE history_id = ?", (index,))}
                row_symbols = {x[0] for x in con.execute(
                    "SELECT symbol FROM symbols WHERE history_id = ?", (index,))}
                overlap_paths = tuple(sorted(row_paths.intersection(changed_paths)))
                overlap_symbols = tuple(sorted(row_symbols.intersection(changed_symbols)))
                if not overlap_paths and not overlap_symbols:
                    continue
                if (type(number) is not int or type(url) is not str
                        or url != f"https://github.com/{repository}/pull/{number}"
                        or outcome not in _OUTCOMES or disposition not in _DISPOSITIONS
                        or type(source_digest) is not str
                        or not _DIGEST.fullmatch(source_digest)):
                    return HistoryProbe("unavailable", "history-row-invalid")
                leads.append(HistoryLead(
                    pr_number=number, canonical_url=url, outcome=outcome,
                    finding_disposition=disposition, matched_paths=overlap_paths,
                    matched_symbols=overlap_symbols, source_digest=source_digest,
                ))
                if len(leads) == _MAX_LEADS:
                    break
            return HistoryProbe("scored", "unqualified-pr-history-only",
                                tuple(leads), digest)
        finally:
            con.close()
    except (sqlite3.Error, ValueError, OSError) as exc:
        if isinstance(exc, sqlite3.Error):
            return HistoryProbe(
                "unavailable", "sqlite-fts5-unavailable" if "fts5" in str(exc)
                else "history-index-corrupt")
        return HistoryProbe("unavailable", "snapshot-rejected")
