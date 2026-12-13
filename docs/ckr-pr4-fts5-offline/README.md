# CKR PR-4: offline SQLite FTS5 qualification

Draft technical evidence only. This is not a live selector, admission gate, or authorization to read a private catalog. Do not run it on private rows without the approval and handling required by #4319 and #4054. Do not publish raw rows, guidance, request text, or private result identities.

## Wiring and reproduction

```text
Existing production, unchanged:
  CKR6 composer / GitHub bridge → request + read route
  → CKR11 orchestrator → canonical normalization → CKR2 preflight
  → existing CKR6 receipt and protected delivery boundary

Explicit offline command only:
  validated saved issue-start envelope + independently approved receipt digest
  → validate receipt, canonical query, page hashes, bounds, cursor chain
  → in-memory replay through existing CKR11 orchestrator → canonical baseline
  → same normalized corpus → canonical CKR2 buckets → in-memory SQLite BM25
  → separate baseline selection, shadow shortlist and unqualified leads
```

With the existing execution-service and memory packages installed, run locally:

```bash
python -m agent_memory_context_manager.lesson_fts5_replay \
  --request /private/request.json \
  --snapshot /private/capture-directory \
  --approved-receipt-sha256 <independently-approved-receipt-digest>
```

The explicit offline command reuses the existing CKR6 envelope parser and request projection, CKR11 read query, pagination and normalization, and CKR2 selection. It rejects previously attempted or known-reference routes rather than modeling a different acquisition process as a full-snapshot comparison. It consumes the existing capture receipt format without changing the frozen #4026 replay, its source hashes, capture tool, workflows, or fixtures. The local replay executor deliberately consumes only the already-validated page chain; no Notion credential or live fetch is required.

The expected receipt digest must come from the approving custodian through an independent channel, **not** from the directory being evaluated. Digest verification establishes byte identity, not provider or reviewer identity. Page filenames/order, per-page digests, canonical query, row counts, size caps, pagination status, unique cursors and terminal completeness are checked before either arm can claim an outcome. This uses frozen synthetic fixtures for technical qualification only. A trusted acquisition and independent relevance labels are separate #4054 requirements.

`baseline_ids` are the canonical selected identities; `baseline_status` shows whether presentation of those IDs was sufficient or refused. `baseline_shortlist_ids` is the separate bounded canonical candidate order. `shadow_ids` are a non-authorizing shortlist, not a second set of approved selections. `unqualified_lexical_leads` are never selected. Explicit applicability exclusions, stale or conflicting rows, and canonical manual review remain protective boundaries. BM25 sees only bounded title, positive applicability cases and keywords. It does not index private guidance or guardrails. The shadow scores the full eligible corpus before taking five, never crosses canonical bucket priority, and reapplies canonical requested-library coverage within each tie. Availability and abstention are distinct from a scored comparison.

## Reproduction and limits

```bash
export PYTHONPATH=08_Tooling/agent-memory-context-manager/src
python -m pytest -q 08_Tooling/agent-memory-context-manager/tests/test_lesson_fts5_shadow.py
python docs/ckr-pr4-fts5-offline/benchmark.py
```

The replay tests require actual SQLite FTS5 execution: a build lacking FTS5 cannot pass the positive synthetic qualification. Benchmark plots are not evidence of better retrieval. See [QA and repair ledger](QA.md) for findings, timings, and remaining release checks.

Do not merge, enable production or start PR-5 from a synthetic pass. To roll back the candidate, revert its offline-only code, tests and docs. There is no persisted DB, migration, production flag, scheduler route, or runtime caller to undo.
