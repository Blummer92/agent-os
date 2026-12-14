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
