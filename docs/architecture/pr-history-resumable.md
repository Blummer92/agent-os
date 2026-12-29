# Resumable PR-history collection (experimental, default-off)

This development increment is consolidated into PR #4460. The original bounded Phase 3 collector remains a legacy qualification seam; the resumable collector is the scalable experimental path.
It is **not** a replacement for CKR6, a lesson selector, or authorization for
production GitHub ingestion. The existing Phase 3 `collect_merged_pr_pages` contract remains unchanged for compatibility and its separate mutation campaign. It is not the intended whole-history ingestion path.

## Limits and coverage

`BatchBudget` bounds work **per invocation**: 2–128 GET requests, 1–100 PRs
per listing page, 1–100 changed files per file page, and response byte size.
It does **not** limit the total number of PRs, pages, or files on one PR.
Collection reports `partial` with a continuation checkpoint when the budget
is reached, and reports `complete` only after a verified short terminal page
or a sorted timestamp below the fixed cutoff. A malformed/oversized page,
unstable resumed page, or invalid identity is an error, never a complete state.

A checkpoint is a versioned, checksummed **replay-detection receipt**, not a
cryptographic authorization. Store it safely. It tracks page/row/file cursor,
path fragments, exact task SHA, the fixed cutoff, per-page fingerprint, counts,
and completion reason. A resumed partially processed page is re-read and its
fingerprint checked before progress. This detects shifted data on that page,
but GitHub's REST pagination offers no repository-wide snapshot isolation;
an incremental refresh or reconciliation sweep is required to detect updates
on earlier, already-consumed pages. Never represent such a sweep as a trusted
complete historical snapshot without an independent source-snapshot protocol.

## Incremental index

Callers may feed each batch's `records` into `merge_history_delta` or
`apply_history_delta_sqlite`. Keys are `(repository, PR number)`, with
newer `updated_at` replacing older records; replay of an identical record
is idempotent. A changed payload at the same version fails closed. The SQLite
writer uses a savepoint and explicit caller-provided connection; it makes no
filesystem choice and performs no network access. Store checkpoint state
**after** committing the data; replay after crashes is safe and idempotent.

The new record schema supports all changed-file paths returned by the injected
GitHub transport, rather than the eight-path Phase 2/3 qualification schema.
The old FTS5 snapshot's 128-record limit is therefore **not** used for the
complete-history index. The new SQLite index is a separate advisory staging
surface and cannot be handed to the existing lesson selection API.

## Example (offline, synthetic HTTP stub)

```python
import sqlite3
from agent_memory_context_manager.pr_history_resumable import (
    BatchBudget, HistoryCheckpoint, apply_history_delta_sqlite,
    collect_history_batch, start_history,
)

budget = BatchBudget(max_requests=32, pr_page_size=50, file_page_size=100)
checkpoint = start_history("demo/repo", "a" * 40, "2020-01-01T00:00:00Z", budget=budget)
with sqlite3.connect(":memory:") as db:
    while not checkpoint.complete:
        result = collect_history_batch(synthetic_get, checkpoint=checkpoint, budget=budget)
        apply_history_delta_sqlite(db, result.records)
        checkpoint = HistoryCheckpoint.from_json(result.checkpoint.to_json())
        # Persist checkpoint JSON after committing index changes in a real caller.
```

The loop above is **illustrative**, not a production scheduler. Use bounded
invocations, explicit retry/backoff, and external state/retention approval
before introducing an actual GitHub connector or filesystem persistence.

## Qualification

`PYTHONPATH=08_Tooling/agent-memory-context-manager/src pytest -q tests/quality_ci/test_pr_history_resumable.py`

An exact-head, read-only CI workflow runs on PR #4460's actual base branch, checks canonical tests and a pinned
`mutmut==3.10.0` campaign over the full new module. All generated mutants are
gating; a skipped, unknown, timeout, or survived mutant is failure. No sampling
or test weakening is permitted. Maintain Draft/HOLD until evidence and scope
approvals are complete.
