# PR-4 engineering QA and repair ledger

Starting head: e9a117673da26619d2d988196e825fcd2b33a2ea. Base verified at review: c6eb62580b8056f48a21b8ef320a9148f524a01a. Final exact SHA and hosted status belong in the PR’s QA comment. This is author-side differential QA for the repairs, not independent approval.

| ID | Severity | Reproduction and disposition |
|---|---|---|
| FTS-Q1 | High | No code called the scorer from the offline replay boundary; a Boolean could stand in for complete acquisition. Implemented `lesson_fts5_replay.compare_frozen_snapshot` and an explicit CLI. Two-page synthetic positive, hard negative, wrong pin, changed page bytes and incomplete chain require canonical read/normalization or fail before SQLite. Real approval/provenance remains the custodian’s responsibility. |
| FTS-Q2 | High | BM25 overwrote canonical library coverage: with seven high-scoring SQLite peers and one weaker DuckDB peer the old ordering could omit DuckDB. Reapply canonical coverage after BM25 per full bucket, before the five-ID limit. The library regression catches removal of the reapplication. |
| FTS-Q3 | High | `baseline_ids` meant shortlist rather than selected identities; stale relevant rows could still be returned by the shadow despite canonical manual review. Separate baseline selected IDs, status and shortlist. Abstain on canonical manual review; exclude stale, unverified/conflicting and explicitly excluded rows from lexical output. Preserve duplicate-refusal behavior. |
| FTS-Q4 | Medium | SQLite indexed private recommendation text and labeled any SQLite failure as missing FTS5. Excluded recommendation and guardrail text; distinguish missing FTS5 from operational failure with closed reasons. Connection lifecycle and concurrency tested with eight independent real in-memory connections. |
| FTS-Q5 | Open evidence | Generic hints and corpus shape can still drive lexical matches. They cannot elevate bucket-zero candidates. Relative improvement needs approved blinded labels under #4054, not synthetic timing or a score-only proxy. |
| FTS-Q6 | Open release | Independent final QA, full exact-head hosted results, actual protected snapshot and independently ratified relevance evaluation remain separate. PR-5 is not authorized. |

## Local verification and mutation campaign

24 focused test functions passed with actual Linux SQLite FTS5 (Python 3.12.16 / SQLite 3.53.1). Pytest was unavailable in the local environment, so functions ran directly with isolated temp directories and monkeypatch/raises shims. No full repository or hosted result is inferred from that harness.

Fourteen hand-designed single-change mutants were executed and caught; pristine source was restored and rerun. Families: snapshot flag, manifest page hash, terminal chain, duplicate records, catalog bound, canonical refusal, library coverage, zero bucket, fired exclusion, forbidden guidance, FTS-unavailable handling, free-form task prose, baseline selection vs shortlist, and reversed score ordering. The initial library, baseline-separation and BM25-direction survivors were genuine weak oracles; tests were strengthened with a lexically weak required library, distinct 3/5 cardinalities, and matched strong/weak titles. No survivors in this targeted replay. No broad mutmut or equivalent-mutation percentage is claimed.

## Timing

Local synthetic normalized catalog, 15 iterations each; p50 / p95 milliseconds. At n=15 p95 is the observed maximum; no p99 estimate.

| Rows | Canonical rank + preflight | Baseline + shadow | Connect | Index schema | Populate | Lookup | Build query |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 3.197 / 4.280 | 8.580 / 12.792 | .045 / .102 | .174 / .318 | .211 / .317 | .047 / .105 | .009 / .034 |
| 500 | 16.154 / 25.829 | 40.321 / 199.621 | .088 / .095 | .237 / .277 | 1.095 / 1.252 | .100 / .196 | .015 / .057 |
| 3,200 | 104.572 / 131.686 | 266.001 / 324.152 | .091 / .463 | .241 / .473 | 7.090 / 8.783 | .315 / .657 | .021 / .058 |

Python-traced peak memory (canonical / shadow, KiB): 51/63, 238/276, 1827/2295. Excludes SQLite native allocation and prebuilt input. Cold process medians from 12 trials: 11.0 ms empty, 53.1 ms import, 75.5 ms import plus 100-row input and scoring. Each request builds a fresh index. The measured overhead is mostly the combined comparison, not BM25 lookup. No hosted startup or Notion transfer time measured. Neither speed nor these diagnostic matches justify production changes without independent relevance results.
