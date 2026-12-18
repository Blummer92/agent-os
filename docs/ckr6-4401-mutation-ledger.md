# PR #4401 mutation / fixture reuse ledger — 2026-12-18

**Status: zero surviving and zero no-tests mutants in all four lanes at `e5c3a71bb20cfefe7a06fdfc08d05c91c23e1c7c`. No exception requested. Not merge-authorized: no merge, Notion write, lesson publication or activation. PR stays Draft.**

PR: https://github.com/Blummer92/agent-os/pull/4401

## Current remediation (base `b4e5428ed2ed81015123c11bce73a86ac4aaa050`)

### Starting point

Hosted run https://github.com/Blummer92/agent-os/actions/runs/50195675514 on `b4e5428` (all four lanes, exact head). The artifact downloads are not reachable from the review sandbox, so each lane was rebuilt locally from the same harness (`scripts/quality_ci/ckr6_pr4401_mutmut.py`, mutmut 3.10.0, Python 3.11 semantics) at the exact head. Local totals match the hosted summaries lane for lane.

| Lane | Killed | Survived | No tests | Scoped |
|---|---:|---:|---:|---:|
| positive qualification | 228 | 52 | 0 | 280 |
| negative qualification | 240 | 94 | 0 | 334 |
| positive writer | 349 | 112 | 0 | 461 |
| negative writer | 938 | 206 | 0 | 1,144 |

Negative-writer survivors by function: `admit` 75, `_execute_entry` 108, `verify_current_request` 7, `_create_protected_fields_safe` 7, `_possible_same_lesson` 6, `_check_schema` 2, `_find_semantic_duplicates` 1.

### Fresh exact-head campaign on `e5c3a71`

Hosted run https://github.com/Blummer92/agent-os/actions/runs/50207780945: all four lanes succeeded on `e5c3a71bb20cfefe7a06fdfc08d05c91c23e1c7c` (checkout, archive and `source-sha.txt` all checked against the head). The harness `report` step fails the job on any survivor, any non-terminal or no-tests state, or any missing target function, so a green lane means every scoped mutant was killed. The artifact zips (ids 17187067610, 17187272462, 17186517370, 17186913113) cannot be fetched from the review sandbox, so exact counts come from the same harness rerun locally on the same commit:

| Lane | Baseline tests (canonical = isolated) | Killed | Survived | No tests | Scoped |
|---|---:|---:|---:|---:|---:|
| positive qualification | 728 | 279 | 0 | 0 | 279 |
| negative qualification | 728 | 333 | 0 | 0 | 333 |
| positive writer | 583 | 438 | 0 | 0 | 438 |
| negative writer | 650 | 1,114 | 0 | 0 | 1,114 |

Before to after: 1,755 killed, 464 survived of 2,219 scoped, to 2,164 killed, 0 survived of 2,164 scoped. The 55 mutants no longer in scope (1, 1, 23 and 30 by lane) belonged to the deleted redundant code listed under "Equivalent mutants removed"; they were removed, not killed. No target function went missing.

### Result on the working tree before push

| Lane | Killed | Survived | No tests | Scoped |
|---|---:|---:|---:|---:|
| positive qualification | 279 | 0 | 0 | 279 |
| negative qualification | 333 | 0 | 0 | 333 |
| positive writer | 438 | 0 | 0 | 438 |
| negative writer | 1,110 | 7 | 0 | 1,117 |

The last 7 negative-writer survivors (`admit` 41 and 43, `_execute_entry` 159, 162, 223, 226 and 319) were closed afterwards (see below). A filtered rerun of every `admit` and `_execute_entry` mutant on the final tree killed **698 of 698**. The scoped totals fell because redundant code was deleted; those mutants were **removed, not killed**, and are listed below. The hosted campaign above is the acceptance evidence.

### Survivor disposition

Every residual mutant was classified exactly once.

**Behavioral fixes (production code)**

1. `writer._lesson_properties`: a protected activation field in a lesson raised a bare `KeyError`. It now refuses with `WriteBlocked("protected-activation-field-refused")` before building properties. This was never fail-open (`validate_entry` refuses first inside `_execute_entry`); it is an error-type and dead-branch fix.
2. `writer._create_protected_fields_safe(page, *, require_new)`: the policy argument is now a required keyword, and only an explicit `False` lets a new page arrive without Status; any other value fails closed to the stricter `New` requirement. `execute()` still relaxes it only for approved drafts.
3. `writer._execute_entry`: an update keeps its stable page identity unless the receipt names another page; a receipt that is not a JSON object is never trusted and goes to recovery. A receipt naming a different page reports `write-receipt-target-mismatch`.

**Equivalent mutants removed by deleting redundant code (not counted as kills)**

- `writer._values`: a content-differs clause that could never change the result.
- `writer._direct_duplicate`: Source Link now compared through `_values`; the separate exclusion and its post-check collapse to `if primary is None: return False`.
- `writer._reuse_scanned_duplicate`: a `write_attempts=0` assignment the caller already sets.
- `writer._check_schema`: the `{}` default for missing `properties` (an absent value is already refused as drift).
- `writer._execute_entry`: the `precheck-incomplete` placeholder (every return path sets `reason_code`), the redundant `status="blocked"` in the two possible-duplicate updates, and the receipt-mismatch flag and its literal.
- `admission.admit`: the `{}` default for a missing `issue` (a non-dict is refused below).
- `admission`: `.replace("Z", "+00:00")` before `datetime.fromisoformat`; Python 3.11 (the project floor) reads `Z` directly, and the CI lanes run 3.11.
- `relevance_qualification`: `<= set(values)` rewritten as `.issubset(values)` in two places.
- `sanitize_receipt.py` still lists `precheck-incomplete` as an allowed historical code. It is kept so older receipts still sanitize; no current path emits it.

**Testing gaps closed with exact-code regression tests (existing fixtures reused)**

- `test_writer.py` `AdmissionTests`: one table that names the exact refusal for each malformed event or body (action, repository, issue and comment shape, ids 0 and `True`, edited comments, unknown or wrongly shaped requests, `LL-94`, bad revisions, run attempt 2), the 512/513 body bound, first issue and comment, and exact bindings for PR-lesson, create and update requests.
- `test_writer.py` `ExecuteEntryContractTests`: early-refusal receipt, draft route, Status `New` policy, reader-contract switch, finite provider-failure reason, last-scan direct and possible duplicates, title match leaving the scan, exact update reads (`get_page` arguments) and stale revision, changed update identity, identical update receipt, a read of another page (`page-identity-mismatch`), and non-JSON create and update receipts.
- Recovery and race cases: other title, archived and malformed recovery ids; target appearing before create.
- `test_live.py`: changed comment identity and unreadable current request.
- `test_duplicate_scan_limits.py`, `test_writer_helper_boundaries.py`, `test_evidence_review_independent.py`, `test_catalog_and_consumer.py`, `test_relevance_qualification.py`, `test_auto_publish_integrity.py`, `test_lesson_approval.py`: exact codes and full receipts in place of truthiness checks, inclusive bounds, and the protected-field matrix for created pages.

**Harness issues**

- `test_lesson_approval.py` was missing from the writer lanes; it is added.
- Two subprocess CLI tests (`test_the_documented_command_finds_its_own_packages`, `test_the_command_explains_a_missing_file_or_an_unreachable_github`) start a fresh interpreter that cannot import the mutated copy. They are deselected only inside mutation runs (`FRESH_INTERPRETER_ONLY`) and still run in the ordinary suite.
- The negative writer lane now also runs `test_legacy_supporting_cases.py`, which reaches the legacy-link and old-cases update route.

No mutant was excluded from scope, no assertion was weakened, and no authorization check was relaxed.

### Reuse and deletions in this round

- Reused: `Client`, `page`, `update_request`, the admitted-request builders, `assert_blocked_exact` from `test_writer_helper_boundaries.py`, and the direct-duplicate fixture, now the module-level `direct_duplicate_candidate()` shared by `DirectDuplicateReuseTests`, `ExecuteEntryContractTests` and `test_duplicate_scan_limits.py`.
- Deleted: the redundant production clauses listed above. No fixtures or helpers were found duplicated in this round beyond those already removed in the earlier round.

### Verification

- Package tests: 892 passed.
- Independent review (separate reviewer, read-only): no weakening; against the old code only the four tests that pin an intended change fail; six hand-made mutants were all killed. Its follow-ups (class placement, shared candidate helper, update-path receipt test, import tidy-ups) are applied.
- Full suite, same sandbox, same placeholder imports: base `b4e5428` had 47 failed and 40 errors; the working tree had 45 failed and 40 errors. No test fails on the working tree that passed at base. The two that differ (`test_workflow_scheduler_packaging`) depend on the checkout path and pass in the main checkout but not the base worktree. All remaining failures are pre-existing and outside this package (mostly `agent_os_ckr_code_annotations`, which needs packages the sandbox does not install).

## Earlier history (superseded)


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

## Remaining work (earlier round, kept for history)

1. Download **all** current-head CI artifacts and check each lane for complete, exact-SHA, clean baselines, raw mutmut target states, and full individual survivor diffs.
2. Separate actual PR-changed qualification behavior from pre-existing writer/admission targets; prioritize any fail-open authorization, duplicate-creation, unknown-side-effect and incorrect applicability survivors.
3. Reproduce each material survivor in tests using existing fixtures, confirm a red test before any production repair, and rerun mutation. Refactor only demonstrably redundant or dead code; if equivalence is proven, document it without claiming the mutant was killed.
4. Recheck duplicate fixture inventory after changes and run the exact-head focused QA, baseline comparison and final hosted mutation runs.
5. Final acceptance remains **OPEN** until the exact-head evidence demonstrates zero surviving / no-tests mutants in the requested scope, or a separately reviewed explicit exception to the raw-zero demand.

## Remaining admission blockers (current)

1. Merging needs a fresh exact-head CKR6 owner request on the final head; none has been posted.
2. Mutation passing does not approve the 10 lesson entries for publication, any Notion write, or activation. Those stay out of scope.
3. The PR remains Draft by instruction.
