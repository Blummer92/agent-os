# PR #4417 — CKR5 GitHub Actions mutation and reuse ledger

Owner: Tab 4 only. Scope: `qa_finding_handoff.py`, `qa_readiness.py`, focused tests, and PR-scoped Actions mutation harness. No protected publisher changes, no QA issuer implementation, no Notion writes. Baseline main: `beb20c7e9ad06773ebecc69a04873ce7fc33448d`.

## Campaign 1 — exact-head evidence

Workflow: [GitHub Actions run 50351842440](https://github.com/Blummer92/agent-os/actions/runs/50351842440).
Head: `7f30804966f8083e51d7de3f1708d9bcd5e781cf`.
Host: GitHub-hosted `ubuntu-latest`, not private Ubuntu machine.

| Lane | Target functions | Total | Killed | Survived | Artifact |
| --- | --- | ---: | ---: | ---: | --- |
| Positive | `_positive`, `evaluate_read_only_finding` | 159 | 122 | 37 | [17250483681](https://github.com/Blummer92/agent-os/actions/runs/50351842440/artifacts/17250483681) |
| Negative | `_shape`, `inspect_completed_run` | 364 | 337 | 27 | [17250753083](https://github.com/Blummer92/agent-os/actions/runs/50351842440/artifacts/17250753083) |
| Total | Four distinct functions | 523 | 459 | **64** | Complete first-pass survivor diffs |

Both campaigns generated mutants for every targeted function; baseline comparison passed. Neither lane passed zero-survivor admission. A killed mutant is a tool finding, not necessarily a behavioral assertion kill; any rerun with zero survivors still requires direct checks against infrastructure-only kills and independent review.

## Survivor triage and remediation decisions

| Group | Observed survivors | Corrective action | Reuse/refactor judgment |
| --- | ---: | --- | --- |
| Positive integer and upper-bound enforcement | 5 | Parameterized tests: `0`, negative, booleans, `2**63-1`, `2**63`, `2**64` | Keep single `_positive` predicate, do not duplicate input validators. |
| Positive probe admission and authenticated issuer argument | 10 | Test unavailable source separately from unavailable authenticator; verify authenticator receives exact whole detached record twice; negative cases for each argument individually | Reuse `evaluate_read_only_finding` and existing `inspect_completed_run` boundary; no second admission path. |
| Positive deterministic review identifier fields and serialization | 22 | Pin known full SHA-256 review ID as independent protocol oracle, not just equality across replays | Reuse existing deterministic digest; do not add a competing identity builder. |
| Negative workflow event/head/repository/pr-number/run-number checks and reason codes | 27 | Add malformed and edge-value cases, source-run status mismatch, separate head/base repository failures and exact reason assertions | Preserve existing `qa_readiness.inspect_completed_run`, do not replicate source/run validation in new module. |
| Mutation harness reuse | N/A | Existing pinned `mutmut==3.10.0`, scratch archive, import-trampoline guard, JUnit canonical/isolated comparison, full survivor-diff capture reused from #4401 pattern | A dedicated PR-scoped harness is needed because #4401's targets are writer/catalog only. Future consolidation of the generic harness should be handled by the common CI owner; do not overwrite its shared module from Tab 4. |

## Refactoring / duplication inventory

1. **No production duplicate identified that can be safely deleted.** The second current-state read is deliberate replay protection. It is not equivalent to repeated validation code.
2. `_positive` handles only numeric shape/bounds; the separate run-number and source-run checks in `qa_readiness.py` are not proof of redundant authority because they protect different trust scopes.
3. **Possible future reuse:** move shared disposable-source preparation/reporting into a reusable test-only CI helper after the active mutation-initiative owner approves, since #4401 has a similar isolated-import pattern. Do **not** change the shared CI runner during this PR.
4. **Potential simplification:** hard-coded review key identity serialization remains isolated here; tests pin the digest. Do not replace it with a different hashing convention without independent compatibility review.
5. The newly introduced finder API is intentionally read-only and dormant. It does not replace the independently signed QA provider or add a second learning scheduler, Notion writer or authorization engine.

## Campaign 2 — current remediation

Commit `cb61bf2ce0e1bd8fb907e1367c75207e98087448` adds hard-negative and positive assertions selected from campaign 1's preserved survivor diffs.

**Status: Await exact-head CI artifacts.** Do not describe the current head as zero survivors until both GitHub-hosted lanes finish and their artifact summaries show complete / passed / 0 survivors. Failed/incomplete/bypassed campaigns are blockers, not green.

## Protected production boundary

GitHub Actions is the CI and intended production route. Ubuntu machine `agentosumbuto` is testing only. The Actions-side probe has no independently installed authenticated CKR5 evidence reader, so without it the system continues returning `independent-lesson-finding-unavailable`. No Notion write, activation, permission expansion, or protected-publisher migration is authorized by this PR.

## Campaign 2 — measured remediation (historical head)

At head `cb61bf2ce0e1bd8fb907e1367c75207e98087448`, the positive lane killed 156/159 mutants (3 survived) and the negative lane killed 363/364 (1 survived). The direct survivor diffs showed:
- Two entry-point authorization preflight mutations that could bypass a single malformed-argument guard without causing an assertion in the original tests.
- One equivalent Python codec-spelling mutation (`"ASCII"` versus `"ascii"`), removed by using the default UTF-8 encoding for a strictly ASCII serialized identity.
- One test-fixture aliasing issue: the same repository dictionary was used in both PR base/head fixtures, so changing one fixture mutated both and concealed a logical `or` → `and` substitution.

Correction: pin edge cases and pre-reader non-invocation, verify exact deterministic identity hash, ensure the authenticator receives detached complete records twice, and replace one nested PR repository dictionary independently.

## Campaign 3 — independently inspected zero-survivor evidence

**Exact tested code head:** `739214a962bb19cacd33994aafce33122422ab7a`.

**GitHub Actions run:** [50352728227](https://github.com/Blummer92/agent-os/actions/runs/50352728227). This is GitHub-hosted Actions, with no Ubuntu production host and no Notion write credentials.

| Lane | Generated target mutants | Killed | Survived | Missing target functions | Complete | Passed | Artifact |
| --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| Positive | 156 | 156 | **0** | 0 | true | true | [17251612131](https://github.com/Blummer92/agent-os/actions/runs/50352728227/artifacts/17251612131) |
| Negative | 364 | 364 | **0** | 0 | true | true | [17251691703](https://github.com/Blummer92/agent-os/actions/runs/50352728227/artifacts/17251691703) |
| **Total** | **520** | **520** | **0** | **0** | Both | Both | Full exported evidence |

Both artifacts were downloaded, their `summary.json` documents independently inspected, and their 91-case canonical/isolated baselines confirmed matched. Both `survivor-diffs.txt` files are empty. This is zero **tool-reported** survivors for the four selected functions only; it does not claim mutation coverage of the rest of Agent OS, nor does a mutmut kill by itself prove that an assertion rather than an infrastructure error killed the mutant. The import guard and the canonical/isolated test inventory reduce bypass risk. Further independent assertion-kill evaluation remains a separate quality qualification if required.

## Final reuse and refactoring conclusions

1. **Production reuse retained:** `qa_readiness.inspect_completed_run` remains the single Actions source-run/PR identity gate. The new read-only module only validates distinct independent finding evidence. Merging their authorities would create a false-positive path and is not justified.
2. **Real duplication avoided:** The owner-command Notion writer, automatic reviewed-enrollment publisher, and CKR5 lesson selection remain untouched. No new Scheduler, writer, broker, grant engine, or persistent journal was introduced.
3. **Verified cleanup:** Removed an unnecessary explicit `"ascii"` codec literal from the deterministic digest path. Because identity fields are ASCII-restricted, default UTF-8 preserves the review identifier while avoiding spelling-equivalent mutations.
4. **Test fixture reuse fix:** Reused existing run/PR fixture definitions without shared nested repository alias behavior in the new negative tests, making base and head identity guards independently observable.
5. **Future CI reuse opportunity:** The PR-specific mutmut harness duplicates generic scratch-archive, JUnit comparison, result reporting, and survivor-diff plumbing already present in #4401 and `scripts/quality_ci/mutmut_campaign.py`. Consolidate through the common CI owner after its active mutations stabilize; no competing shared harness refactor in Tab 4.
6. **No safe deletion found:** No redundant production authorization or second-state-read guard is dispensable on current evidence.

**Merge readiness:** PR #4417 remains Draft. The zero-survivor claim is limited to the qualified head above. Committing this ledger advances the head and needs its own exact-head CI check. More importantly, the independently authenticated CKR5 issuer is not yet installed in the Actions runtime, so the ordinary probe continues to refuse publication and no live end-to-end learning acceptance has been established.
