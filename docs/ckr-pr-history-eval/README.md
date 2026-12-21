# Phase 2 — PR-history offline qualification (synthetic development only)

**Status:** Experimental, default-off, no runtime consumers. The independent
`#4054` / `#4026` protocol and ownership decisions are **not ratified**.
This folder does not start a blinded test, open a real user-history cache, or
authorize lesson selection or autonomous coding.

## Goal and pre-existing code

Compare three arms before promoting any historical evidence into CKR2:

- **A — Control:** unchanged canonical CKR2 retrieval and eligibility.
- **B — Existing lexical shadow:** `lesson_fts5_shadow.compare_fts5_shadow()`
  over an independently verified complete lesson snapshot; lexically found
  bucket-zero lessons remain explicitly `unqualified_lexical_leads`.
- **C — Offline history discovery:** A/B plus `pr_history_index` relational
  file/symbol overlaps and FTS5 ranking. Track separate `C-paths`,
  `C-symbols`, and `C-full` ablations. Phase 1's verified AST findings
  remain a separate signal; this PR does not turn them into lesson authority.

`docs/ckr-pr5-staging/evaluation.py` already provides the synthetic
`freeze()`, `seal()`, and **ten-shuffle** protocol; reuse it for evaluation
records rather than inventing a new cryptographic label registry. In this PR,
the new index and its tests establish C-history's storage/read fault boundaries
only. The complete A/B/C paired metric runner and any real blinded holdout
are separate promotion-gated follow-on milestones.

## Synthetic-only index contract

`agent_memory_context_manager.pr_history_index` is a stdlib-only offline
library. It has no GitHub transport, Notion reads, Scheduler imports or
production consumers. It accepts bounded **caller-created synthetic**
`HistoricalPrEvidence` metadata: repository/PR ID, merge outcome, review
finding disposition, repository-relative paths, code identifiers, timestamp,
canonical URL and a self-consistency digest. It does **not** accept PR bodies,
diff text, review prose, private lesson text, or raw AI prompts.

`build_synthetic_snapshot(records, task_head_sha=...)` assembles a
disposable in-memory SQLite relational + FTS5 snapshot and returns bytes
without writing to disk. Test harnesses may save those bytes in a disposable
temporary directory; no location is authorized for durable real data.
`probe_synthetic_snapshot(path, approved_sha256=..., task_head_sha=...,
repository=..., changed_paths=..., changed_symbols=...)` reads a bounded
regular-file snapshot with no symlink following, compares the full-byte SHA,
checks SQLite integrity and schema identity, checks task-head binding,
queries lexical matches, **then requires exact path or symbol overlap**.

The result is either `scored`, `unscorable`, or `unavailable`.
`scored` contains at most 10 `HistoryLead` records, always
`authoritative=False`. Findings retain `fixed`, `dismissed`,
`unresolved`, and `none` distinctly. **There are no selected lesson IDs.**
A digest validates bytes; it does not authenticate a provider or ratify a
custodian. No score, path match, or historical outcome passes CKR2's Stage 2
applicability/exclusion/provenance/currentness veto.

Missing FTS5, invalid or truncated SQLite, hash mismatch, stale head,
conflicting duplicated PR identity, malformed path, or oversized data cannot
be relabeled as `no relevant lesson`.

## Run synthetic tests

From the repository root with Python 3.11+ and pytest installed:

```bash
PYTHONPATH=08_Tooling/agent-memory-context-manager/src \
  python -m pytest -q \
  08_Tooling/agent-memory-context-manager/tests/test_pr_history_index.py \
  08_Tooling/agent-memory-context-manager/tests/test_lesson_fts5_shadow.py
```

Host actual CI results at the exact PR SHA; do not claim this command passed
until a runner executes it. This code adds **zero** external Python dependencies.

## Blind holdout and promotion remain blocked

Before a non-synthetic evaluation or Phase 3 integration, the owner must
record the outstanding appointments in `#4054`: separate lesson reviewer
R1, task reviewer R2, independent custodian, trusted issuer and scorer;
ratified `mech-v1` vocabulary and the sealed label custody protocol;
and one owner for `#4319` FTS5 integration. Never publish private gold
labels or provider snapshots in this repository.

Later paired evaluation must use **>=20** reviewed lesson revisions and
**>=24** previously unseen scenarios with **>=8** positives and **>=8**
hard negatives, frozen labels, incident-family separation, exact revision
hashes, ten shuffle invariance, and explicit A/B/C ablations. Gate on
zero exclusion/negation/currentness/provenance escapes and zero hard-negative
false accepts, measured recall/precision and latency, independent QA, and
mutation testing with no unclassified survivors. Historical synthetic
fixtures, `#4375`, `#4416` and prior killed vectors are development
probes, **not a blinded holdout**.

Nothing here activates vector/embedding retrieval, deploys a cache, modifies
`CodingKnowledgeRequest`, or launches any worker.
