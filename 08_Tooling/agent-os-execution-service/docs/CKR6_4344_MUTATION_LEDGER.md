# PR #4344 — postback revalidation mutation QA and survivor ledger

**Recorded:** 2026-12-14 UTC. **Repository:** Blummer92/agent-os. **PR:** https://github.com/Blummer92/agent-os/pull/4344. **Related issue:** #4343. **Scope:** bounded, exact-head CKR6 gate postback revalidation only; no changes to mutation admission or protected gate policy.

## Independently retrieved baseline evidence

- Hosted GitHub Actions run: https://github.com/Blummer92/agent-os/actions/runs/49212301891 at exact head `e16457f847420e22e224ef419804b0b5eeaa7a52`.
- Positive archive: artifact `16716967594`; negative archive: `16717341585`.
- Positive: 785 scoped mutants evaluated; **606 killed, 179 survived, 0 no-tests**, 77.2% kill rate.
- Negative: same 785 scoped mutants; **580 killed, 205 survived, 0 no-tests**, 73.9% kill rate.
- Both baseline testcase inventories and isolated imports were reported successful by the hosted jobs. These are valid campaigns but **NOT behavior acceptance**.
- Set comparison: all 179 positive survivors also survived the negative lane; the negative lane has 26 additional surviving mutants. Union is 205, **not 384 distinct mutants**.
- The archives' `generated-stats.json` gives `total=1283` for generated mutations; the **scoped campaign** and reported kill rates use the 785 explicitly targeted mutations. Do not conflate these totals.

## Survivor classification — first archived 100 diffs per lane

The original artifact caps `mutmut show` at the first 100 survivors, so this is **triage of observed diffs, not classification of all survivors**.

| Evidence class | Positive sampled | Negative sampled | Handling |
|---|---:|---:|---|
| Input predicates, trust selection, and state decisions | 24 | 31 | Targeted positive and negative regressions added for both safe admission and fail-closed cases. |
| Changed `RevalidationBlocked` diagnostic codes | 47 | 42 | Verify diagnostic precision separately; a failed request is not a successful rerun. |
| Other expression / data propagation mutations | 17 | 15 | Keep open pending complete survivor export and adversarial replay. |
| `continue` changed to `break` | 6 | 6 | Added ordering and unrelated-run-before-match tests; further full diff review needed. |
| Authentication token propagation | 3 | 3 | Do not treat successful mocked calls as proof of actual token use; requires explicit propagation tests. |
| Comment pagination uniqueness enforcement | 3 | 3 | Added duplicate cross-page newest-request regression. |

**Risk areas:** supersession across issue and PR threads, wrong PR/run/head selection, incomplete or duplicated comment pages, invalid owner/producer receipts, request or attempt drift, success-path gate rerun, and fail-closed reason reporting.

## Follow-up commits on the existing Draft PR

- `1a5729d` adds targeted positive and negative tests for: success/failure allowlist; nonrunnable outcomes; invalid PR/head/run identities; missing or invalid run populations; run ordering; fresh PR identity; untrusted newer comments; and duplicate correlated results.
- `f771b17` keeps the production revalidator pinned while allowing these test additions in the mutation campaign.
- `a689e65` adds a multi-page duplicate-ID newest-request rejection and a detached parent-issue request rejection.
- `6a8ea8a` changes the evidence exporter to include **every** scoped surviving diff, instead of only the first 100.
- `cec8331` includes the explicitly named `negative` tests in the negative-path lane's selection expression.

**Production behavior:** no production revalidator code was changed by these follow-up commits; the original finite polling and exact-head/state reread safeguards remain untouched. No live rerun POST was performed by these tests.

## Acceptance and unresolved work

- The original `e16457f` campaign is complete but has 205 distinct survivors to classify; no acceptance pass from those numbers.
- **The latest exact head must complete canonical CI and both mutation campaigns and upload complete artifacts before any new kill rate can be stated.** Do not infer success from a pending workflow.
- Categorize the complete exported survivor set with mutant-level evidence: real behavioral regression, equivalent mutant, diagnostic-only difference, environmental artifact, or excluded/out-of-scope.
- For every material surviving behavior, add an adverse scenario that demonstrates the difference, repair production only for a reproduced defect, and rerun both lanes on that exact source/head.
- Confirm the actual guarded CKR6 mutation gate is satisfied independently. The green host CI, mutation job, and approval to merge are separate requirements.
- **Disposition: HOLD — keep PR #4344 Draft and unmerged until exact-head acceptance evidence exists.** Do not publish Notion lessons or claim Coder lesson-consumption activation from this work.

## Verified follow-up campaigns (chronological)

The full archives were independently downloaded and inspected. The denominator is the **785 scoped mutants** in both lanes, not the larger generated-but-unscoped inventory. All reported jobs completed with clean baselines and zero no-tests mutants.

| Exact head | Positive killed / survived | Negative killed / survived | Actions run |
|---|---|---|---|
| `f771b17` | 647 / 138 | 621 / 164 | [49215222492](https://github.com/Blummer92/agent-os/actions/runs/49215222492) |
| `745623d` | 657 / 128 | 633 / 152 | [49215637022](https://github.com/Blummer92/agent-os/actions/runs/49215637022) |
| `37816f2` | 721 / 64 | 720 / 65 | [49215992879](https://github.com/Blummer92/agent-os/actions/runs/49215992879) |
| `2cd22b1` | **765 / 20** | **765 / 20** | [49216837286](https://github.com/Blummer92/agent-os/actions/runs/49216837286) |

Full result evidence at `2cd22b1`: positive artifact `16718454538`, negative artifact `16719550620`. The precise positive and negative survivor sets are identical. **Mutation coverage is 97.45% in each lane**, not 100%; this is **not protected CKR6 acceptance**.

### Every survivor at `2cd22b1`: classification

- `select_run #67`: `False` versus `None` for a local initially falsey accumulator; equivalent under the current read/return contract.
- `_completed_result_for_owner #32/#35`: changing `urllib.parse.quote(..., safe="")` to default or `safe="XXXX"` does not affect a canonical GitHub Z timestamp with no slash or uppercase X. Equivalent for validated input; preserve explicit safe quoting.
- `_verify_current_target #72/#77`: `_pr_parent_issue(..., number)` changes to `...None`; material on a self-referential parent link, which should fail closed. Added self-parent/ambiguous-linkage tests; distinct mutation replay may still be needed to catch these precise call substitutions.
- `evaluate #19`: `receipt = None` vs `receipt = ""` is overwritten on postback and unused on non-postback; behaviorally equivalent in this function.
- `evaluate #101/#102/#103`: exact `target-head-mismatch` diagnostic mutated. Added exact-code head mismatch regression after this run.
- `evaluate #110/#111/#112` and `#118/#119/#120`: two linkage rejection sites' exact diagnostic mutated. Added separately triggered missing/ambiguous/wrong-link regression after this run.
- `evaluate #163`: malformed poll-response predicate could stop detecting a different *integer* run ID; added targeted wrong-run-ID scenario after this run.
- `evaluate #229/#230/#231`: post-loop `else` diagnostics are unreachable under current finite polling, since the loop always breaks on completed state or raises on failure/last attempt. Equivalent until the control-flow shape changes.
- `evaluate #252`: replacing `>` with `>=` occurs after a separate equality fail-closed guard; equivalent for all comparable timestamp values.

No equivalent-mutant assertion implies permission to delete guards or weaken the protected gate. Real behavioral differences must be distinguished from error-label differences in tests.

### Exact-head acceptance blocker

The protected [CKR6 mutation gate run #49215636995](https://github.com/Blummer92/agent-os/actions/runs/49215636995) verified the newest owner request from issue #4343 (comment `7687471559`) still named old head `9a004476055d3119286d23db688ea4ef266b117b`. It returned **`ckr6-request-head-unbound`** on the new head. This is a legitimate governed rejection, not a failure of the new unit tests. Obtain a new trusted, exact-head owner request and independently verified producer result through the established CKR6 process **only after the patch is stable**. Never bypass or relabel this gate.

### Further regression verification

Following the `2cd22b1` results, added tests at `2e55023` targeting head mismatch, linkage diagnostic branches, and wrong integer poll-run ID. Their exact-head run [49217615190](https://github.com/Blummer92/agent-os/actions/runs/49217615190) must be inspected before claiming additional kills. Keep the PR Draft, unmerged and not admitted while these checks or the protected gate are incomplete.

## Subsequent completed mutation evidence: 2e55023

The test-focused revision `2e5502327c645fe6d9bc284bc427fe5f1c5762d2` completed both lanes in [GitHub Actions #49217615190](https://github.com/Blummer92/agent-os/actions/runs/49217615190), with independently inspected positive artifact `16720190121` and negative artifact `16719169794`.

- **Positive: 775 killed, 10 survived / 785 scoped; 98.73%.**
- **Negative: 775 killed, 10 survived / 785 scoped; 98.73%.**
- Both baselines passed; 0 no-tests; survivor sets were exactly identical.
- Remaining IDs: `select_run #67`; `_completed_result_for_owner #32/#35`; `_verify_current_target #72/#77`; `evaluate #19/#229/#230/#231/#252`.
- Disposition: `select_run #67` and `evaluate #19/#229/#230/#231/#252` are equivalent or unreachable on the validated input and loop-control contract. `_completed_result_for_owner #32/#35` are equivalent on validated canonical GitHub timestamps (no characters impacted by alternative `safe` settings). `_verify_current_target #72/#77` replace the self-link guard's `number` argument with `None`; the existing guarded current-PR identity path is fail-closed for changed heads and wrong issue linkage, but these two survivors are **not proven equivalent**. Explicitly classify them as residual parent-self-link risk requiring direct distinguishing mutation replay; do not claim 100% semantic coverage.
- The subsequent ledger-only revision did not modify production or tests. Its own exact-head host and mutation workflows must be checked separately. Protected CKR6 admission remains blocked on a previously bound owner request and requires new head-specific authenticated evidence; never waive it.
