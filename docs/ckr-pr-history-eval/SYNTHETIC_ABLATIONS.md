# Phase 2 continuation — synthetic C-history ablations

This is a **development-only**, read-only experiment stacked on PR #4454.
It does not run the blinded #4054 evaluation and does not authorize any
lesson, workflow, coding action, or historical PR ingestion.

## Implementation

`pr_history_synthetic_ablations.evaluate_synthetic_history_ablations()`
reuses the Phase 2 synthetic PR-history SQLite FTS5 index. It compares three
discovery-only probes against identical, caller-supplied synthetic cases:

- `C-paths`: exact changed-path evidence only.
- `C-symbols`: exact code-symbol evidence only.
- `C-full`: both path and symbol evidence.

Each arm returns only `HistoryLead`-derived, explicitly non-authoritative
records. The harness pins the synthetic SQLite snapshot SHA-256, runs ten
deterministic record-order shuffles, requires byte-identical snapshots and
case results, and emits a deterministic receipt digest. Cases and records
are canonicalized independently of input ordering.

Hard negatives intentionally may produce **unqualified** leads: that is a
discovery false lead, not a CKR2 false acceptance. A clean `no match` is
distinct from an unscorable path-only/symbol-only arm, missing FTS5, corrupt
snapshot, or stale head. A failed probe aborts the experiment.

## Local checks

```bash
PYTHONPATH=08_Tooling/agent-memory-context-manager/src \
  python -m pytest -q \
  08_Tooling/agent-memory-context-manager/tests/test_pr_history_index.py \
  08_Tooling/agent-memory-context-manager/tests/test_pr_history_synthetic_ablations.py \
  08_Tooling/agent-memory-context-manager/tests/test_lesson_fts5_shadow.py
```

## Promotion gates

This is **not yet A vs B vs C**: no CKR2 A/B runner or blinded labels are
integrated, and these synthetic development fixtures cannot establish
statistical retrieval improvement. PR #4054 still requires independent
custody, ratified mechanism labels, hard-negative controls, preregistered
acceptance thresholds, and a genuinely held-out cohort before Phase 3.

No GitHub network calls, production index storage, external embeddings,
private lesson text, selector modifications, Scheduler runtime hooks, or
worker launches are introduced.
