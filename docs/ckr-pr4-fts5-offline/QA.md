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

## Hosted mutmut and Desloppify evidence (2026-12-13)

**Evidence identity:** Source-under-test `d9d4ef9afa4ced07f27401d06e220be90d172243` (PR #4320), isolated read-only QA PR #4321, workflow commit `b4d72c3bff5428729641d9434a38770196ffa52c`, Actions run [49071864455](https://github.com/Blummer92/agent-os/actions/runs/49071864455). The QA branch is never-merge. This report is **author-side triage, not independent acceptance**, and must not be used to authorize PR-5.

| ID | Severity | Evidence | Disposition |
|---|---|---|---|
| FTS-M01 | P1, test-quality | Hosted `mutmut==3.10.0` on Python 3.11.18, 697 mutations across two offline PR-4 modules: **478 killed, 137 survived, 82 no-tests, 0 timeout, 0 segfault**. Kill rate = 68.6% generated / 77.7% exercised. | **OPEN:** classify each surviving *behaviorally meaningful* mutant; do not call 137 code defects or merge on a green job status. Evidence artifact `16657874387`. |
| FTS-M02 | P1, campaign configuration | All 82 `no_tests` are in `lesson_fts5_replay.main`, because the scratch mutmut selection ran only the memory-package test file; the existing CKR6 CLI integration test was omitted. | **CI harness repair pushed to QA-only PR #4321:** include the existing execution-service CLI test in the scratch selection, preserve its fixture locator in the isolated copy and collect per-function mutant breakdown and bounded survivor diffs. Follow-up run pending qualification. No production source change warranted by this finding. |
| FTS-M03 | Advisory, triage | Desloppify 1.0 Python `--profile ci` scanner completed, artifact `16657519178`: **91.0 mechanical objective / 100**, 85 open scanner findings across the *entire* memory-context-manager package, including one reported security issue. Overall/strict 22.7 includes 20 *unassessed* subjective dimensions scored zero; this is not a measured 22.7 objective code-quality grade. CI profile explicitly skipped slow duplicate detection. | **OPEN:** inspect individual source spans and classify PR-owned vs pre-existing baseline, including the security item, before modifying or deleting anything. No fixture removal is supported by the summary alone. |
| FTS-M04 | P1, acceptance | Existing CKR6 exact-head mutation gate can remain red without an authoritative current-head request; historical green tests do not replace the gate. | **HOLD:** do not change any protected gate/workflow/status authority; obtain authorized exact-head acceptance. |
| FTS-M05 | P1, external-evidence | Independent #4054 blind quality evaluation and approved full Notion snapshot are still absent. | **HOLD:** synthetic ranking/mutation performance cannot qualify production activation or PR-5. |

The standalone CI run does **not** mutate production CKR6, Notion readers, status writers or frozen #4026 replay. It does not contain a full classification of the 137 survivors. A successful mutation runner merely proves tooling executed; it is not a passing behavioral-coverage verdict.

## Hosted mutmut reconfiguration and first survivor repairs (2026-12-13)

**Reconfigured campaign** from QA-only commit `4b670a72394c55ad65889c56c1db77fc903b9935`, testing the same prior feature source `d9d4ef9afa4ced07f27401d06e220be90d172243`: [Actions run 49072281740](https://github.com/Blummer92/agent-os/actions/runs/49072281740), evidence artifact `16658124440`.

- Baseline `pytest`: **35 passed**, including the real CKR6 offline CLI smoke test. `mutmut 3.10.0` result: **697 generated, 531 killed, 166 survived, 0 no-tests, 0 timeout** (76.2% killed of generated). The increase in survived count reflects CLI coverage now reaching previously untested mutants; no additional production defect is implied solely by counts.
- **FTS-M02 CLI no-test gap — FIXED in QA harness**: including the execution-service test and relocating its existing synthetic fixture reference in a disposable workspace made all 82 formerly untested `main()` mutations executable; 52 were killed, 30 survived. No original fixture was deleted or duplicated in the repository.
- **FTS-M06 review of surviving mutants — PARTIAL REPAIR**: examined the bounded sample of actual `mutmut show` source diffs (included in artifact). `_query` boundary mutations `len(term) >= 2` to `>2`, and `len(terms) > 64` to `>=64`, survived. Added precise two-character and exactly-64-term tests. An unneeded quote replacement branch was unreachable by the canonical `_WORDS` tokenizer and was removed rather than adding artificial tests for an impossible quote within a token.
- **FTS-M07 full-snapshot admission guard — PARTIAL REPAIR**: mutmut changed `known_knowledge_refs or attempted_retrieval` to `and` while tests still passed. Added independent known-identity and attempted-retrieval refusal tests, plus a retrieval-not-required control; all assert refusal occurs *before* any snapshot read.
- **Other survivors — OPEN**: many are changed error-message literals, short-circuit edge cases, and substantive contract checks. Each still needs individual equivalence/behavior classification; these targeted tests and the code simplification are **not** a claim that all 166 are killed. The 2026-12-13 new source is at the evolving PR head; the above mutation counts are pinned to the **prior** source and cannot be advertised as final-head statistics.
- **Desloppify**: the hosted scan was package-wide and CI-profile skipped duplicate detection; **91.0 mechanical objective**, **22.7 combined/strict due to unassessed subjective categories**. The 85 warnings include preexisting modules; no credible file/span-level disposition or safe fixture deletion exists from the downloaded summary alone. Keep the security item open for bounded source inspection.

**Scope and disposition:** only the feature-owned offline scorer, its tests, and this QA ledger were changed in PR #4320. No production CKR2/CKR6 module, Notion writer, existing #4026 replay or workflow, protected state, or permissions were modified. A new independent exact-head mutation run and #4054 blinded relevance evaluation remain required before Ready.

## Follow-up survivor and fail-closed repairs (2026-12-13)

The next bounded inspection reviewed the source diffs in the hosted `mutmut 3.10` report `16658124440` (source SHA `d9d4ef9`). Reported survivors were not treated as production defects without reproduction. Many sampled survivors only alter exception text or argparse help labels; these do not change the supported offline-selection contract.

| ID | Finding and reproduction | Repair / status |
|---|---|---|
| FTS-M08 | P1 defensive boundary: `compare_frozen_snapshot` checked canonical manual review and explicit incomplete diagnostics but not `UNAVAILABLE_SAFE_FALLBACK`. A canonical read failure or fallback with no explicit `incomplete_reason_code` could produce a scored shadow. | **FIXED** in offline `lesson_fts5_replay`: explicit refusal `canonical-unavailable` preserving authoritative baseline status/IDs; regression forces a true canonical fallback and asserts no SQLite use or lexical output. No production selector changes. |
| FTS-M09 | P2 off-by-one input safety: mutations of `_read_pinned` changed bounded read `limit + 1` to `limit - 1`, removed bounds, or rejected exact-size inputs. | **TEST STRENGTHENED**: exact-size successful read, one-byte-over-budget denial, wrong digest, symlink and missing file denials. Evidence guards bounded parsing independently from receipt pagination. |
| FTS-M10 | P2 CLI admission: mutations made `--request`, `--snapshot`, and receipt pin optional while retaining an incidental success path. | **TEST STRENGTHENED**: missing each required argument must fail via `argparse` before file access, independently of canonical operation parsing. |
| FTS-M11 | P1 remaining mutants: 166 survivors on the **old source** include changed diagnostic/help literals and substantive logic toggles not all reviewed. | **OPEN**: obtain a new exact-source mutmut run with CLI coverage; for each source-changing survivor assess contract impact, not the cosmetic string-mutant count. Do not mark resolved from these few fixes. |

**Current evidence boundary:** this entry describes source/test fixes on the PR-4 branch beyond the prior tested commit. No exact-final-head full mutmut verdict, no approved private capture, no blinded #4054 applicability labels, and no CKR6 gate authorization are claimed. Both PRs remain Draft, with QA PR #4321 marked NEVER MERGE.

## Exact-head protected fallback + Desloppify security disposition (2026-12-13)

Feature commit `a652d1cd82da5a7f06de55567d3b99fd46174647` (with offline-only code/tests) passed hosted focused independent QA and the CKR6 exact-ID full-suite baseline comparison; its CKR6 mutation gate remained **red**. The never-merge QA PR #4321 was rebased safely onto this exact source as `41b7f99bdc0c82f16cdaebba0bd2c1ff46d21c89` (one workflow file delta), so the mutation runner tests the repaired feature, not the old snapshot.

- **FTS-M08 fixed**: canonical `UNAVAILABLE_SAFE_FALLBACK` is now explicitly `unscorable` in the *offline evaluator* even when no explicit pagination reason was provided. A focused test verifies the status and prevents any SQLite invocation.
- **FTS-M09/M10 tested**: exact pinned file-size read, oversize refusal, invalid digest, symlink/missing file refusal and independent CLI required-argument checks; no production selectors, readers, state or workflows changed.
- **Third hosted mutmut run on this exact source**: 697 generated, **557 killed**, **140 survived**, **0 no-tests**, 0 timeouts; **44 focused/CLI pytest passed** ([run 49073351031](https://github.com/Blummer92/agent-os/actions/runs/49073351031), artifact 16658907380). This is 79.9% killed, not a passing full mutation acceptance: 140 mutants remain unclassified. The first hosted baseline was 478/697 killed with 82 untested, and the second was 531/697 killed with zero untested.
- **FTS-M03 security finding triaged — FALSE POSITIVE**: verified the source-located Desloppify report on the subsequent QA-only run [49073840962](https://github.com/Blummer92/agent-os/actions/runs/49073840962), artifact 16659062728, `security-bounded.txt`. Its sole T2 `hardcoded_secret_name` finding is `lesson_fts5_shadow.py:156`, the SQL setting `tokenize='unicode61'`. This is the documented **SQLite FTS5 tokenizer configuration**, not a password, token, or secret. Changing it would impair search behavior without remediating a vulnerability; preserve the configuration and classify the finding as a scanner false positive. The other 84 package-wide warnings still need source-location/baseline classification; no supported fixture deletion is implied.
- **Final outstanding**: newly committed QA workflow code is only for evidence capture; it is never mergeable into main. The latest QA run may still have pending mutation/aggregate checks. The remaining substantive survivor classes and #4054 independent blinded relevance evaluation are not resolved. Keep feature PR Draft/HOLD.


## Fourth hosted campaign — high-value surviving boundary controls (2026-12-13)

**Starting source:** `20f197f1746cb09e358d1bbedcddb38b84ae271e`, with prior exact-source 697 mutants / 557 killed / 140 survived / zero untested. The source-located `mutmut show` sample from [QA run 49073351031](https://github.com/Blummer92/agent-os/actions/runs/49073351031) demonstrates three concrete survivor families:

- **FTS-M12, P1, bounded IO audit:** `x__read_pinned__mutmut_10` replaced `handle.read(limit + 1)` with `handle.read(None)`, admitting an unbounded read before the post-read size rejection. **TEST REPAIRED:** `test_pinned_reader_never_uses_unbounded_or_overread_call` audits the actual file-handle `read` count and insists on exactly one-byte lookahead, without allocating a huge fixture. `read(limit + 2)` is separately distinguished. Implementation already used bounded read correctly; no source change was necessary.
- **FTS-M13, P1, custodian pin validation:** `x_compare_frozen_snapshot__mutmut_24` and `_25` change the `or` structure of SHA-256 type/length/alphabet refusal; `_32` widens allowed characters. **TEST REPAIRED:** invalid types, short/long pins, non-hex characters and uppercase pins all refuse **before disk access**, independent of data integrity. Valid approved pins continue through the existing positive replay.
- **FTS-M14, P2, inclusive full-snapshot bound:** `x_compare_fts5_shadow__mutmut_22` changed `len(records) > SNAPSHOT_MAX_ROWS` to `>=`, silently rejecting exactly-full eligible snapshots. **TEST REPAIRED:** focused two-row stand-in for the row cap verifies acceptance at the exact bound and refusal one row over.

**Source/test commit:** `8445e70429f7a27dcf7c6a27c7b39af40d5920aa`, existing PR #4320. Only its offline FTS5 regression test module changed. **Isolated CI PR #4321** was retargeted to this exact source (QA head `d1d950a951743b2f240c75ea828d65a7093ac481`) and hosted [Actions run 49074603827](https://github.com/Blummer92/agent-os/actions/runs/49074603827) was started for real mutmut 3.10 and Desloppify. No final mutation count is asserted until that run completes. No production selector, Notion catalog, workflows in PR #4320, protected gate, or historical frozen replay changed.

**Disposition:** FTS-M12/13/14 targeted test gaps repaired, survivor recheck pending exact-source runner receipt. Other surviving mutants still need a separate substantive-vs-equivalent review. The #4054 blinded evaluation and red CKR6 mutation gate remain independent blockers. Keep both PRs Draft and #4321 NEVER MERGE.

### Fourth-campaign hosted readback

CI QA workflow [49074603827](https://github.com/Blummer92/agent-os/actions/runs/49074603827) completed using source `8445e70429f7a27dcf7c6a27c7b39af40d5920aa` and read-only QA head `d1d950a951743b2f240c75ea828d65a7093ac481`: **697 generated, 562 killed, 135 survived, zero no-tests, zero timeouts, 47 focused/CLI pytest passes**, mutmut 3.10.0 / Python 3.11. This yields 80.6% killed of generated, five additional killed mutants compared with the preceding campaign. Evidence artifact `16659503225`. Desloppify hosted scan also passed; this is advisory scanning, not issue acceptance.

**Survivor classification evidence:** the sampled surviving `_read_pinned` mutations in the new artifact now change *only the wording of raised ValueErrors*, not whether unsafe input is accepted. The earlier `handle.read(None)` and `handle.read(limit + 2)` mutants are no longer in that sampled survivor set. The `_unique_object` survivors similarly change only text on the duplicate-key rejection. Other surviving groups remain subject to targeted examination; no blanket equivalence claim is made. No production behavior was changed for this round.

**Pending acceptance:** exact feature-head CKR6 mutation gate is still red; #4054 blind relevance evaluation and reviewer authorization are pending. The ledger edit itself creates a later feature SHA; mutmut counts belong to the feature code SHA above and remain valid for that unmodified tested code, not for an imagined later implementation. PR #4320 stays Draft; QA PR #4321 is NEVER MERGE.

## Fifth campaign — canonical ranking-order seam (2026-12-13)

In the exact-source hosted fourth campaign, `agent_memory_context_manager.lesson_fts5_shadow.x_compare_fts5_shadow__mutmut_70` **survived**. It replaced `consume_lesson_preflight(..., _ranked_order=baseline_order)` with `_ranked_order=None`. This is an important cross-boundary regression, because CKR2 could silently recompute the candidate order even when the FTS5 comparator claims to preserve the canonical full-pool shortlist.

- **FTS-M15, P1 test gap — REPAIRED:** new `test_canonical_preflight_receives_the_actual_bounded_ranking` audits that the existing selector passes the complete, bounded order to preflight and asserts that the order equals the reported canonical shortlist. This is a test-only change to PR #4320, feature code at `079873ba235f7c95880c669d93d61aefc89688ea`. No production selector changes.
- **Hosted mutmut qualification:** separate NEVER-MERGE QA PR #4321 retargeted to that exact source via QA commit `8fd31cb2b3ed4c330619dd9f4ff49633a820734a`; run [49075358241](https://github.com/Blummer92/agent-os/actions/runs/49075358241). New mutant totals are **pending readback**, not presumed.
- **Other survivors:** the 135 survivors counted on the previous feature head include multiple harmless diagnostic/help-text variants and unresolved substantive variants; do not call the whole group defects. A complete individual verdict remains outstanding.
- **Acceptance:** CKR6 mutation gate remains separately required; #4054 approved snapshot, labels and blind relevance evaluation are pending; #4320 stays Draft/HOLD, QA PR #4321 NEVER MERGE.


## Fifth hosted campaign readback and targeted follow-up (2026-12-13)

The NEVER-MERGE QA PR #4321 hosted run [49075358241](https://github.com/Blummer92/agent-os/actions/runs/49075358241), source feature SHA `079873ba235f7c95880c669d93d61aefc89688ea`, completed with **48 focused/CLI tests passed**, and `mutmut 3.10.0`: **697 generated, 564 killed, 133 survived, zero no-tests, zero timeouts** (80.9% killed). The evidence artifact is `16660445027`. These counts apply to that exact source, not later ledger/test commits. The CKR6 mutation boundary gate on later feature SHA `3257d4a` was red; feature remains Draft/HOLD.

The source-located survivor sample includes `x_compare_frozen_snapshot__mutmut_32`, widening the accepted SHA-256 digest alphabet from `0123456789abcdef` to `XX0123456789abcdefXX`. Earlier invalid-pin tests used `g` and uppercase `A`, so this meaningful mutation survived. **Test-only follow-up:** commit `813b9c94` adds all-`X` and single-`X` invalid digest inputs, retaining the before-I/O refusal oracle. This is intended to kill that specific survivor without changing the valid offline reader. **Pending:** exact-head hosted pytest and mutation recheck after this commit; do not claim the new mutant killed until proven. The bounded read and inclusive corpus boundary regressions already passed in the fifth hosted campaign. Remaining 133 survivors require behavior-vs-equivalence triage. #4054 blind evaluation and authorized CKR6 acceptance remain open.
