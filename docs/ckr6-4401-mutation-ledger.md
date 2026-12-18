# PR #4401 mutation / fixture reuse ledger — 2026-12-17

**Status: OPEN — mutation survivors not resolved. No merge, Notion write or activation.**

PR: https://github.com/Blummer92/agent-os/pull/4401

## Evidence and qualification

- First hosted 4-lane run: https://github.com/Blummer92/agent-os/actions/runs/50173800998 on `440cda770a29a2eef005470ff5e068228aae8c41`. Canonical tests passed but the isolated import probe failed because scratch/scripts shadowed scratch/src. Its report incorrectly counted zero mutants because it did not strip indentation from mutmut output. **Do not use its job failure as a production-failure verdict.**
- The corrected run at `84cbe860cf444668a7cc039bc60e44ed455d080c` (https://github.com/Blummer92/agent-os/actions/runs/50186457309) had matched canonical/isolated baselines: 669 qualification tests, 373 positive writer tests and 410 negative writer tests. Its raw artifact inventories give:
  - positive qualification: **235 killed, 57 survived, 0 no-tests** / 292 scoped
  - negative qualification: **417 killed, 133 survived, 0 no-tests** / 550 scoped
  - positive writer: **780 killed, 240 survived, 0 no-tests** / 1,020 scoped
  - negative writer: **904 killed, 205 survived, 35 no-tests** / 1,144 scoped
- These results **overlap**. Independent parsing of full `results.txt` records yielded **2,219 distinct mutant IDs** across the four lanes: **476 distinct survivors**, **35 no-tests mutants**, 1,709 killed in at least one lane, and 1,708 killed in every lane in which they were attempted. Thus summing lane survivors is incorrect. Raw survives are **unclassified**, not proof of 476 defects.
- The follow-on `a288e2fb` campaign (https://github.com/Blummer92/agent-os/actions/runs/50180938578) preserved the failures and showed the harness works after isolating code while retaining the file-based auto-enrollment manifest. This is **not** a mutation PASS.
- The latest series partitions overlapping function targets into one polarity lane each and exports every residual mutant ID with a bounded `mutmut show` diff rather than truncating at 100. Assess the current exact-head hosted run, not historical runs, before quoting any final kill rate.

## Reuse and duplicate decisions

1. **Implementation normalization reuse:** `qualify_unenrolled_create` repeated the collection conversion already implemented by `catalog.entry_values`. The qualifier now calls `entry_values` and keeps the existing `validate_entry` trust boundary. This is a production-code reuse opportunity, not a weakening of admission.
2. **Test redundancy actually removed:** `test_stack_mutation_controls.py` duplicated `test_duplicate_scan_limits.py` for title matching and bounded duplicate snapshots and duplicated its numeric-ID ordering test. Deleted only these duplicate parametrizations and their unnecessary imports. Kept the distinct source-evidence and current-revision readback controls.
3. **Shared fixtures retained:** `test_writer.py` already provides `Client`, `page`, direct-duplicate fixture builders and the admitted request; `test_semantic_snapshot.py` provides `row/snap/client_for/verify_stop`; `test_live.py` exercises owner-comment `verify_current_request`. Reuse those directly. Do not delete the shared fixture implementations or replace them with mutation-specific mocks.
4. **Existing mutation ledgers consulted:** `08_Tooling/agent-os-execution-service/docs/CKR6_4333_PHASE2_SURVIVOR_LEDGER.md`, `CKR6_4334_MUTATION_LEDGER.md`, and `CKR6_4344_MUTATION_LEDGER.md`. They require exact-head matched baselines, full residual identity/diff exports, independently reproduced behavioral regression for each material survivor, and explicit equivalence proof. They warn that a negative-only survivor may be killed by existing positive tests; **do not classify it automatically as a production bug or equivalent mutant**.

## Campaign safeguards

- All four GitHub-hosted lanes are read-only, on an exact PR head, with `mutmut==3.10.0`, isolated disposable source and no Notion/production credentials.
- Verify `pytest` canonical vs isolated inventories, instrumented import guard and at least one real test before counting any kill.
- Do not delete a behavior or weaken authorization simply to eliminate survivors.
- Distinguish **reproduced behavioral defect**, **assertion/fixture coverage gap**, **unreachable or equivalent with proof**, **diagnostic-only change**, and **harness issue**. A mutant killed by an internal pytest error is not necessarily an assertion-proven kill.
- The new 10 lesson entries and their 40 lexical relevance scenarios are data definitions. Mutating existing functions does **not** prove the independent semantic value of each lesson or a live runtime publication.
- Keep this PR in Draft. Do not mark mergeable or authorized from mutation score alone. Current head changes require a fresh exact-head CKR6 request if later preparing to merge.

## Remaining work

1. Download **all** current-head CI artifacts and check each lane for complete, exact-SHA, clean baselines, raw mutmut target states, and full individual survivor diffs.
2. Separate actual PR-changed qualification behavior from pre-existing writer/admission targets; prioritize any fail-open authorization, duplicate-creation, unknown-side-effect and incorrect applicability survivors.
3. Reproduce each material survivor in tests using existing fixtures, confirm a red test before any production repair, and rerun mutation. Refactor only demonstrably redundant or dead code; if equivalence is proven, document it without claiming the mutant was killed.
4. Recheck duplicate fixture inventory after changes and run the exact-head focused QA, baseline comparison and final hosted mutation runs.
5. Final acceptance remains **OPEN** until the exact-head evidence demonstrates zero surviving / no-tests mutants in the requested scope, or a separately reviewed explicit exception to the raw-zero demand.
