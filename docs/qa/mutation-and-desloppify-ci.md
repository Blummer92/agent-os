# Agent OS: positive/negative mutations and separately sliced mechanical QA

## Architecture

- **Mutmut**: Two true mutation jobs run from a single workflow on the exact manually dispatched main SHA: the `positive` lane mutates original CKR6 verified source-link behavior; the `negative` lane mutates CKR6 trigger trust and exact-run selection. These are **initial pilots**, not full-folder coverage or separate mutmut operators. Both use real tests, isolated source paths and a fail-closed import instrumentation guard. Cases are extracted from current canonical suites.
- **Desloppify**: Four **coherent-project** matrix entries: execution service, scheduler, memory manager, registry. A manual dispatch on main requests all four. Pull requests do not launch this workflow. Each scan covers the complete project, *not* just changed lines, in CI profile.
- **Deletion**: report candidate dead files, unused helpers, obsolete fixtures; check dynamic imports, entrypoints, workflow references, plugin registrations, test coverage, consumers and AST-GREP / GitHub search before safe removal testing in a throwaway worktree. No auto-deletion.
- **Reuse**: duplicate/near duplicate code and fixtures can be clustered from mechanical findings and existing jscpd / AST-GREP signals. Require semantic equivalence analysis before consolidation. No automatic merges.

## Evidence and gates

Both new workflows are manual-only on main. Opening a Draft does not run them, and a new `workflow_dispatch` workflow is not available before its definition reaches the default branch. Existing repository workflows can still respond to normal PR events.

The mutation jobs require matching, passing canonical and isolated test inventories and verify the scratch import separately. The import guard checks every selected function is instrumented. Duplicate, missing or unverified target results refuse reporting. Reports distinguish tool-reported kills and survivors; mutmut 3.10.0 can label a pytest internal error as a kill, so these counts do not prove assertion-only detection. Survivors do not authorize deletion or merging. Raw logs, mutant diffs, and scanner results are kept on the runner for the job only and are not uploaded. Only bounded summaries are published. Desloppify uses mechanical `--profile ci`; uncalibrated quality scores are not merge gates. Existing authoritative CI is unchanged.

The package intentionally does not change protected branch settings or required checks. It does not write to Notion or Google Drive. If an approved mutation ledger already exists in Drive, persist reviewed findings using its established owner and append schema, rather than creating a new GitHub ledger.

## Expansion order

1. Validate the helper and isolation locally. Qualify the hosted manual path separately before widening scope; a Draft alone does not run either campaign.
2. Add explicit functions and canonical tests to the lane manifest in `scripts/quality_ci/mutmut_campaign.py`, preserving separate evidence.
3. Add scope-specific static quality detectors only where an existing Desloppify output offers reliable issue identities and structured data.
4. Use an independently authorized disposable removal experiment for one candidate at a time, requiring baseline/test inventory agreement, denial/acceptance regressions, no dangling imports and full affected suite passes.
5. Keep deletion and reuse proposals as review decisions, never an inferred result of a surviving mutant.

## Tool references

- Mutmut 3.10.0: https://pypi.org/project/mutmut/3.10.0/
- Desloppify CI and monorepo guidance: https://github.com/peteromallet/desloppify
