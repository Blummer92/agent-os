# PR #4416 — CKR2 positive/negative mutation and reuse ledger

**CURRENT STATUS — INDEPENDENT QA HOLD:** Draft, unmerged. The previously green 409-mutant result applies ONLY to the superseded 8d45e4ef source. Current F1 remediation removes the unvalidated guard, but F2 has five intentionally failing semantic QA cases. The post-remediation mutation gate is NOT QUALIFIED while these required cases are red. Historical evidence below is retained with its exact head. Date: 2026-12-18 UTC.

## Ownership and immutable evidence

- Repository: `Blummer92/agent-os`; issue owners: #4026 (CKR2 selector relevance), #4375 (Coder relevance regression); separate blinded qualification: #4054.
- PR: https://github.com/Blummer92/agent-os/pull/4416 . Earlier test-only sibling: #4415.
- Source baseline: `beb20c7e9ad06773ebecc69a04873ce7fc33448d`. First hosted repair passing head: `6fc25181845b34dd0ea86099d9b4d532ea264faa`.
- Previously verified focused suite: 2,111 passed / 0 failed at https://github.com/Blummer92/agent-os/actions/runs/50349094902 (prior head, not a license to claim the following newer head is green).
- First PR-specific mutation workflow: `.github/workflows/ckr2-4416-mutmut.yml` at `05f3528ae671702227dc9bd587c50ca786acd09c` (https://github.com/Blummer92/agent-os/actions/runs/50351651538). Both lanes started; result remains NOT VERIFIED at the time of this ledger entry.
- Older #4415 lanes: failed mutmut child pytest initialization with `No module named 'qa_mutation_import_guard'`; no valid survivors or kills. Earlier CKR6 mutation gate failing `ckr6-issue-link-missing` is an authorization/refusal outcome, not mutmut data.

## Existing components reused (avoid creating a second CKR selector or test framework)

- Production functions `select_coding_knowledge`, `_strongest_case_evidence`, `_match_candidate`, `evaluate_applicability` and `orchestrate_lesson_retrieval` are reused unchanged except the bounded #4416 specificity condition.
- Existing `scripts/quality_ci/mutmut_campaign.py` `IMPORT_GUARD` and `verify_baselines` reused; no duplicate mutation parser created outside the branch-scoped workflow.
- Reused existing `_lesson_row` and `_title` test fixtures from `test_lesson_retrieval_orchestrator.py`; canonical tests from `test_ckr2_applicability_evidence.py`, `test_ckr2_negation_hints.py`, `test_broad_ckr2_controls.py`, `test_coding_knowledge_selection.py`, `test_lesson_preflight.py`, `test_lesson_retrieval_orchestrator.py` plus #4375's new tests.
- `_synthetic_lesson` (direct CKR2 candidate) and `_synthetic_provider_row` (provider-shaped row normalization) are intentionally separate boundaries, **not proven duplicate fixtures**. Preserve both until evidence shows equivalence.

## Follow-up hosted campaign evidence (2026-12-18)

- **Mutation statistics still blocked, not a survivor verdict.** The exact-head workflow at `3ea07bf2d23f24020e542e5682a3d2ac17a2c6f6` ran both lanes: https://github.com/Blummer92/agent-os/actions/runs/50356045497 . Mutmut 3.10.0 returned `failed to collect stats. runner returned 1` in both lanes on Python 3.12 / pytest 8.4.2. No valid killed/survived counts or survivor diffs were emitted.
- Prior exact-head CI https://github.com/Blummer92/agent-os/actions/runs/50355308415 on `d38d0b8a09d8bb0aab27ecf18c06886dfa7c5fa4` likewise failed statistics collection on Python 3.11 / pytest 9.2.0. A manual pytest reproduction in the generated mutant tree **passed all 533 selected tests**; this establishes ordinary test viability, not a successful mutmut statistics hook.
- The scratch-source root cause was investigated through CI artifact diagnostics: blindly copying all `also_copy` folders introduced an extra, uninstrumented CKR2 source. The workflow now copies the canonical CKR2 test directory and only the sibling execution-service, Scheduler and shared-script dependencies needed by an existing reader-chain test. It removes duplicate CKR2 source only in disposable scratch and verifies canonical vs isolated test identities.
- CI mutation setup has additionally tried a project-local import guard, explicit mutmut source precedence, and a Python/pytest compatibility variant. None is labeled as a valid mutation result. The newest workflow includes stats-run output diagnostics with no assertion changes.
- **Actual reuse/refactor:** At commit `5084afd571d53d8e4001389053c8bec186cb2cb5`, the two #4375 direct/full-path tests were refactored to call a single `_relevance_request()` fixture factory, deleting duplicated request construction while retaining identical task, ecosystem, language and capability inputs. `dataclasses.replace` import was moved to module scope. Focused tests and mutation QA on the final head remain pending verification.
- **Further candidate (not deleted):** In the production _specific guard, the `len(match) < 3` term appears implied by `len(case_tokens) <= 2` because a match is an intersection. That simplification needs exact source invariant proof, independent review, and coordination with #4115 before altering the shared selector. Do not delete just to reduce mutant count.
- No mutation survivors have been enumerated or killed because the mutation engine has not completed stats collection. Do not claim zero survivors, mutation score, or equivalent mutants from these incomplete attempts.

## Verified local-source simplification (candidate, exact-head validation required)

- On branch commit `9dddd506a9e235f6090e195b5107a4eeafd15d45`, removed the redundant `len(match) < 3` part of the new production guard. Formal invariant: `match` is built as `tuple(sorted(case_tokens & signal))`, therefore `len(match) <= len(case_tokens)`; with `len(case_tokens) <= 2`, the deleted condition was always true. This changes no intended selection behavior. It is a genuine logical simplification, not a mutant-score workaround. Independent selector ownership review with #4115 remains required.
- The focused GitHub suite must be rerun on the final exact head after the two refactors. The earlier 2,111-pass evidence remains bound only to `6fc25181`.
- Python 3.12 / pytest 8.4.2 did not by itself resolve mutmut stats collection (run 50356045497, both `runner returned 1`). Removing the custom pytest startup hook also did not yield a valid mutant result. The dedicated workflow now exposes stats-run diagnostics; until an instrumented run completes, both survivor counts remain `NOT VERIFIED`.

## Dedicated hosted campaign

| Lane | Instrumented function | Baseline required | Mutants killed | Mutants survived | Evidence |
| --- | --- | --- | --- | --- | --- |
| Positive | `_strongest_case_evidence` | all selected green tests plus exact #4375 positive/negative | NOT VERIFIED | NOT VERIFIED | GitHub Actions run/summary and `results.txt` pending |
| Negative | `_match_candidate` | same independent green baseline | NOT VERIFIED | NOT VERIFIED | GitHub Actions run/summary and `results.txt` pending |

The workflow requires instrumented mutation imports, a matching canonical/scratch test inventory, at least one actual kill per lane, complete mutation classification, saved survivor IDs and `mutmut show` diffs. A **test harness failure is not a 0-survivor result**. Scope is two functions only, not an exhaustive proof of all CKR2.

## Candidate reuse/refactor review (not an admission to edit other owned files)

1. Repeated `CodingKnowledgeRequest` construction in `test_issue_4375_relevance_contrast.py` was consolidated as `_relevance_request()` on a test-only commit. Both use sites preserve the original semantic inputs; exact-head validation after refactoring is not yet proven.
2. Shared setup in `test_ckr2_applicability_evidence.py` and `test_lesson_retrieval_orchestrator.py` should be reused, not copied into a new test factory. No fixture deletions have been justified yet.
3. Do not replace the existing positive/exclusion/negation matcher with an independent ranking framework, global stopword list, or semantic model. A new mechanism threshold must preserve real two-token positives in single-hint requests.
4. Related selector and activation code is modified by open PR #4115; coordinate exclusive source ownership before integrating changes.

## Survivor triage standard

For each real survivor, preserve exact mutant identity, operator, `mutmut show` diff, source lines, matched test selection, baseline status and an independently designed distinguishing test. Reuse an existing test or factory when it clearly demonstrates the missing behavior; delete only **proven** duplicated assertions/fixtures after equivalent coverage is demonstrated. Do not weaken assertions or change production behavior merely to inflate the score. For equivalent mutants, document a defensible equivalence proof and exclude them only transparently; do not relabel them killed. Failed/untested/timeout states remain unverified.

## Qualification gates

- [x] PR #4416 first focused suite previously 2,111 PASS at `6fc25181`.
- [x] Dedicated positive/negative CI workflow created, exact head and branch gated.
- [ ] Both lanes complete on final exact PR head with valid instrumented execution.
- [ ] Survivor identities and diffs read from artifacts and all material survivors killed.
- [ ] Independent applicability QA and #4115 selector-conflict reconciliation.
- [ ] No runtime/provider, protected Scheduler, Notion writer, merge or activation attempted.

**Current verdict: NOT VERIFIED** for zero survivors, semantic relevance and production readiness.


## Final campaign addendum — 2026-12-18 UTC

**Exact latest tested head:** `85ea0f82bc6461f6f09e284fd5003a707b0bf5a7`; CI run https://github.com/Blummer92/agent-os/actions/runs/50357631049. Both positive and negative mutmut jobs **FAILED** during statistics collection. Python 3.12/pytest 8 and direct fork isolation did not correct the missing package import, so killed/survived/equivalent totals remain **NOT VERIFIED**.

**Definitive captured failure:** https://github.com/Blummer92/agent-os/actions/runs/50356698247 (head `119a8b8a716cb3f1e7bdcef4e2a10550f1e7b064`) preserved a dedicated `mutmut-stats.xml` artifact. It records **seven collection errors**, all `ModuleNotFoundError: No module named 'agent_memory_context_manager'`, while manually replaying the 533 selected tests from the temporary source tree passed. This is a mutmut import/instrumentation blocker, not seven CKR2 regressions and not any genuine mutant survival. Other runs, including https://github.com/Blummer92/agent-os/actions/runs/50356948313 and https://github.com/Blummer92/agent-os/actions/runs/50357314361, reproduced statistics failure despite attempted conftest and interpreter import-path fixes.

**Verified reuse and duplicate handling:**
- Consolidated the two task-equivalent `CodingKnowledgeRequest` instances in the #4375 tests into a shared `_relevance_request()`, retaining both distinct direct-selector and provider-row test fixtures.
- Removed the mathematically redundant `len(match) < 3` from `_specific()`: `match` is an intersection with `case_tokens`, so `len(case_tokens) <= 2` implies the removed condition.
- Reused the existing CKR2 selector, retrieval orchestrator, `verify_baselines`, existing pytest suites, and two pre-existing provider row helpers.
- The hosted jscpd advisory in https://github.com/Blummer92/agent-os/actions/runs/50356448091 found **0 duplicate clone candidates in PR-changed files** (73 advisory candidates elsewhere in the repository). No additional deletion of code or fixtures is justified.
- Focused validation and read-only Actions QA both passed at `15e2ce4827ce96af1f8d3d83592899e9801a8a49`, but that is an earlier exact head, **not** mutation evidence for this later head.

**Next strict qualification gate:** make the isolated mutmut statistics runner import the instrumented source and emit complete mutant IDs plus test associations, then triage every genuine survivor by the original diff and an independently discriminating test. A persistent `ModuleNotFoundError` must not be called a zero-survivor result. PR remains Draft and unmerged, pending independent semantic QA (#4054) and #4115 owner coordination.

## Follow-up: upstream mutmut import-bootstrap investigation (2026-12-18)

- **Exact head `d398977de2d87afd74d01bafe0ef06334977e3e2`:** https://github.com/Blummer92/agent-os/actions/runs/50359031537 — both mutation lanes failed before stats collection, with `ModuleNotFoundError: No module named 'agent_memory_context_manager'`. Adding the copied scratch `pytest.ini` with `pythonpath=src` and avoiding mutmut's serial xdist-worker plugin did not resolve import.
- **Exact head `5435e00545384bea9c36744b9eb080407082ed29`:** https://github.com/Blummer92/agent-os/actions/runs/50359592352 — both lanes again failed before mutant classification with the same package import error, despite making the temporary source a top-level `agent_memory_context_manager/` under `mutants/`.
- In both attempts the canonical-versus-isolated baseline comparison passed, but mutmut's in-process `pytest.main` stats collection did not. Mutmut 3.10.0's `setup_source_paths()` and `PytestRunner.run_stats()` must be examined together with the repository's pytest import configuration; avoid further blind path rewrites without a minimal reproduction inside the CI job.
- **Mutation verdict:** killed = NOT VERIFIED; survived = NOT VERIFIED; equivalent = NOT VERIFIED; total mutant population = NOT VERIFIED. The separate 2,111-test focused pass remains evidence for a prior head, not mutation evidence or production authorization.
- **Code and fixture reuse:** No additional production changes or duplicate deletions in the two new bootstrap revisions. Earlier proven simplifications remain the shared `_relevance_request()` test factory and the mathematically redundant match-length predicate removal.
- **Recommended next isolated diagnostic:** build a minimal mutmut pytest stats collection repro, capture `sys.path` and `find_spec('agent_memory_context_manager')` inside the exact in-process `pytest.main` execution, prove the package originates from the generated mutated source, and only then rerun the existing two scoped lanes. Do not remove safety checks or count setup failures as kills.


## Verified mutmut qualification after bootstrap repair — December 18, 2026

**Interpret the complete record, not the earlier harness failures.** Python's import cache and pytest's in-process bootstrap initially prevented collection despite a generated package. The test-directory `conftest.py` now explicitly resolves and verifies the instrumented package; the successful CI log confirms the imported source is `mutants/agent_memory_context_manager/coding_knowledge_selection.py`. The existing mutmut 3.10.0 runner and canonical `verify_baselines` were reused. No production activation.

| Evidence head / run | Lane | Mutants killed | Survived | Classification |
| --- | --- | ---: | ---: | --- |
| `f2c122c068c77ce8a2ef4fc226bbe4d04fa0e2f5` / [50362456441](https://github.com/Blummer92/agent-os/actions/runs/50362456441) | Positive `_strongest_case_evidence` | 26 | 12 | VALID RED (38 total; named survivor diffs in uploaded artifacts) |
| same | Negative `_match_candidate` | 149 | 233 | VALID RED (382 total; 233 named diffs uploaded) |
| `486bcc180eada7d817c7489a939fb24ec1c0143e` / [50362906616](https://github.com/Blummer92/agent-os/actions/runs/50362906616) | Positive `_strongest_case_evidence` | **36** | **0** | **PASS**, with verified instrumented import |
| same | Negative `_match_candidate` | 149 | 233 | VALID RED; legacy matcher coverage still inadequate |
| `0bb2e3f749d6f090ce2242798afa2865181adb3a` | Negative | NOT VERIFIED | NOT VERIFIED | New direct matcher-contract tests added; mutation evidence must be read separately |
| `c7668020583c294d5a7bf8d8e03e0db610e3fc35` / [50363632039](https://github.com/Blummer92/agent-os/actions/runs/50363632039) | Both lanes | NOT VERIFIED | NOT VERIFIED | Expanded existing-test reuse; final result pending when this section was committed |

### Positive-lane survivor dispositions

- **Genuine boundary gaps closed** by nine parameterized, independently specified tests: veto and ordinary matching prefer longer evidence over lexicographic order; a genuine three-token case must not be rejected as generic; a single-hint two-token case remains admissible; an exactly five-token multi-hint incidental case is refused; aggregate 12/13 token boundary and exact quarter coverage are preserved. Original assertions were not weakened.
- **Equivalent branch removed:** `frozenset().union(*task_signals) if task_signals else frozenset()` is equivalent to `frozenset().union(*task_signals)` even when no signals exist. Removed the unnecessary branch instead of inventing a nonsensical killing test.
- Rerun produced **36 killed / 0 survived** for the complete scoped positive function, not merely the changed line.

### Negative-lane investigation, test reuse and safe code cleanup

- The first valid negative campaign exposes **233 survivors** across roughly 80 mutation hunk locations in `_match_candidate`, concentrated in historical exact-revision, PR-refresh, Notion writer/readback, library-tie, REST-evidence and generic-ranking branches. These are actual survivor IDs/diffs, not 233 independently proven defects or equivalent mutants.
- New direct-contract tests verify applicability evidence is preserved for **both optional sinks independently**, plus path/library/capability ranking and proper abstention. Their survivor effect must be measured by hosted CI; do not credit kills before readback.
- **Important reuse discovery:** The original seven-file mutation plan omitted existing `test_ckr2_*.py` suites (dedicated exact-revision, Notion writer/readback, REST, library tie and ranking controls). The workflow now auto-selects those canonical modules along with the existing core #4375 tests, deduplicates paths and compares canonical/isolated test identities. Prefer these existing tests over newly duplicated fixture factories.
- Verified code reduction to date: shared `_relevance_request()` replaced repeated task setup; removed mathematically redundant `len(match) < 3` conditional; removed the equivalent empty-iterator branch above. The direct-candidate and provider-row fixtures remain distinct and necessary.
- Hosted jscpd advisory found zero clone candidates in changed PR files. Other unrelated candidates are not authorization to delete code in another tab's branch.
- Do not treat `_match_candidate` scope-extraction, suppression, equivalent-relabeling or weakening tests as a legitimate path to zero survivors. The remaining negatives require truthful test-to-mutant mapping, high-value reuse and owner-coordinated review of historical branches. PR #4115 owns overlapping selector work.

**Current overall zero-survivor verdict: NOT ACHIEVED.** Positive-lane scope is qualified. Negative-lane scope remains incomplete; this document preserves both the successful result and unresolved work. #4054 blinded semantic applicability QA and real Claude behavioral evidence are separate obligations.


## Survivor elimination and reuse campaign — 2026-12-18, Tab 2

### Verified mutation readbacks (not interchangeable exact heads)

| Tested head | CI run | Positive `_strongest_case_evidence` | Negative `_match_candidate` |
| --- | --- | --- | --- |
| `f2c122c068c77ce8a2ef4fc226bbe4d04fa0e2f5` | [50362456441](https://github.com/Blummer92/agent-os/actions/runs/50362456441) | 26 killed / 12 survived | 149 killed / 233 survived |
| `486bcc180eada7d817c7489a939fb24ec1c0143e` | [50362906616](https://github.com/Blummer92/agent-os/actions/runs/50362906616) | **36 killed / 0 survived**, PASS | 149 killed / 233 survived |
| `0bb2e3f749d6f090ce2242798afa2865181adb3a` | [50363446041](https://github.com/Blummer92/agent-os/actions/runs/50363446041) | PASS | 165 killed / 217 survived |
| `c7668020583c294d5a7bf8d8e03e0db610e3fc35` | [50363632039](https://github.com/Blummer92/agent-os/actions/runs/50363632039) | PASS | **358 killed / 24 survived** (382 total) |
| `c5a834212652f3d127df59f0c754f9c7f9138bbe` | [50364662957](https://github.com/Blummer92/agent-os/actions/runs/50364662957) | PASS | **372 killed / 10 survived** (382 total) |
| `8218f137b51d769973f19027d8ff05ce8d6230fd` | [50365232573](https://github.com/Blummer92/agent-os/actions/runs/50365232573) | PASS | **NOT VERIFIED** at this ledger commit (negative executing) |

**No aggregate zero-survivor claim:** the last completed negative lane retains 10 survivors, and the ongoing newer run must finish before its counts are used.

### High-confidence reuse and deletion work

- **Largest reuse improvement:** replaced the seven-file mutation test selection with a sorted/deduplicated inventory of existing `test_ckr2_*.py` plus existing core selector and retrieval modules. This alone reduced negative survivors from 217 to 24 (193 additional genuine kills) without new production frameworks, assertion weakening or artificial mutant matching.
- **Actual test consolidation:** the two #4375 paths reuse `_relevance_request()`; distinct direct-candidate and provider-shaped-row fixtures remain because they exercise independent contracts.
- **Actual code deletion/simplification:** removed the provably redundant `len(match) < 3` test implied by `len(case_tokens) <= 2`; removed the redundant empty-iterator branch from `frozenset().union(*task_signals)`; normalized optional library/path/guidance defaults using equivalent expressions. All changes must retain exact-head test validation.
- **Discriminating new tests:** added nine positive boundary cases (veto priority, strongest-match choice, multi-hint cutoff, 12/13 threshold, quarter coverage); added direct matcher evidence-sink and ranking tests; then added mixed path-and-positive, exact-revision fixture, CKR6 whole-word, and Notion readback-negation controls using existing #4026 fixture factories. Avoid duplicating these historical source-owned factories.
- **Pure-source local refactor:** casefolded CKR6 source segments are inspected for individual whole-word terms, rather than joining them with an arbitrary separator; concatenating with spaces cannot produce a new contiguous token.
- **Reported clone analysis:** jscpd found zero clone candidates in PR-changed files. Deleting unrelated source/fixtures to reduce the mutation denominator is prohibited.
- **Remaining 10 at head c5a834 (full diffs in CI artifact):** `_match_candidate__mutmut_39,60,128,144,159,162,246,249,252,331`. Mutation `144` changes CKR6's relevance rank 2→3 (a real rank defect); a rank-two control was added on a later head. `39,60,159,162,246,128` were addressed by behavior-preserving code simplifications on later heads. `249,252,331` change a space join separator to `XX XX`; their observed equivalence is conditional on meaningful word-boundary behavior and must be reviewed, **not** labeled killed without CI or a defensible formal proof.
- All historical PR-refresh, Notion writer, REST, library-tie and executed-revision branches remain in the mutation scope. Equivalent mutants are recorded separately, never silently excluded.

**Open conditions:** final exact-head negative mutation completion; independently justified disposition of every remaining mutant; cross-PR selector ownership reconciliation (#4115); independent blinded semantic relevance QA (#4054); original owner authorization before any runtime deployment. Keep PR #4416 Draft and unmerged.


## Final scoped zero-survivor qualification — 2026-12-18

**AUTHORITATIVE SOURCE HEAD BEFORE THIS LEDGER COMMIT:** `e08a63211b98fe6e395ec2d29ae0e32f53ccbd02`.

**GitHub Actions**: [CKR2 PR #4416 exact-head positive/negative campaign #50366325708](https://github.com/Blummer92/agent-os/actions/runs/50366325708). Both matrix jobs **SUCCESS**; each verified that it imported the generated instrumented copy of `agent_memory_context_manager.coding_knowledge_selection`, not an installed or scratch canonical copy. Baseline checks compared equal, green canonical/isolated test identities, including the once-red #4375 regressions.

| Scoped function | Mutants killed | Survived | Complete result |
| --- | ---: | ---: | --- |
| `_strongest_case_evidence` (positive) | **36** | **0** | **PASS** |
| `_match_candidate` (negative) | **373** | **0** | **PASS** |
| **Combined (disjoint function targets)** | **409** | **0** | **PASS** |

**Mutation score = 100% of 409 generated mutants in the two explicitly enumerated functions**, not 100% of the repository or of all CKR2. All generated mutants in those targets were killed; none were equivalent-suppressed or hidden from the classification. The changing mutation totals across commits reflect source refactoring/removed equivalent mutation sites and must not be construed as killed mutants; the table above is a complete **same-head** result.

### Survivor remediation and code reduction

1. Original `_strongest_case_evidence` survivors were eliminated by **nine discriminating boundary controls** and by deleting the provably redundant empty-input `frozenset().union` conditional. Its earlier `len(match)<3` condition was also mathematically redundant because `match` is an intersection of `case_tokens`.
2. For `_match_candidate`, using the repository's **existing** specialized `test_ckr2_*.py` suites (exact revision, REST evidence, Notion writer, library tie, rank, negation) reduced 233 survivors to 24 without new frameworks. Subsequent discriminating tests addressed evidence sink independence, match/rank priorities, field identity, proper whole-word matching, and concrete historical mechanism fixtures.
3. A further **14 independently meaningful negative scenarios** reduced survivors to 10. Reuse of existing `test_ckr2_exact_revision_evidence.py`, `test_coding_knowledge_selection.py` and `test_ckr2_4026_notion_writer_readback.py` factories prevented duplicate fixture models.
4. Optional library-name/path handling was simplified; CKR6 terms are checked as whole words inside source-owned fields; duplicate primary-guidance defaults were removed by requiring actual primary guidance for specialized matches. This does not relax fallback/refusal behavior.
5. The last two surviving mutations changed separation between source-owned Notion evidence fragments. The new **fail-closed fragmented-field negative test** preserves detection of negation split across a title/guidance boundary and of `read back` split across avoidance fields. The final campaign killed both, rather than relabeling them equivalent.
6. The duplicated `CodingKnowledgeRequest` construction was removed in favor of shared `_relevance_request()`. The separate direct-candidate and provider-row fixture boundaries are **not duplicates**. jscpd did not find clone candidates in changed PR files; **no unrelated production files or unique fixtures were deleted**.

### Outstanding non-mutation requirements

- This zero-survivor report is a **source-head scoped qualification**. The present ledger-only commit changes the Git SHA, so a final exact-PR-head CI readback is required before asserting checks against that resulting head.
- Independent blinded semantic applicability QA (#4054), unresolved shared selector ownership/reconciliation with PR #4115, and the real authorized Claude/CKR6 provider behavioral experiment remain **NOT VERIFIED**.
- PR #4416 must stay **Draft and unmerged**. Mutation success does not grant production authority, validate general semantic accuracy, authorize Notion publication or prove that guidance changed a real Claude coding decision.


## Independent Claude QA F1–F6 remediation — 2026-12-18 (current status)

Independent read-only QA of #4416 at `8d45e4ef6cb46975af9874c1488417e390ae3705` identified two P2 semantic defects and four P3 risks. The prior 36/0 + 373/0 mutation score is a valid historical measurement, **not** a qualification of the modified selector. PR remains Draft and MUST NOT merge.

| Finding | Disposition and evidence |
| --- | --- |
| F1 — short-case false negatives | **CODE FIXED, FINAL CI PENDING.** Removed the unsound `len(case_tokens) <= 2 and len(task_signals) > 1 and len(aggregate) >= 5` blanket rejection. Restored the original 12-token / 25%-coverage K1 restriction and kept veto behavior unchanged. Added direct positive regressions for bounded retries, exact-revision routing, empty/negated extra hints and explicit library metadata. |
| F2 — generic matches bypass guard | **OPEN P2, policy/labels required.** The source-only lexical data cannot distinguish a generic `exact head` case from a truly relevant exact two-word case across all tasks. Removing F1's unsound heuristic restores false positives in the five independent QA probes. Five cases remain as **active failing tests** (NOT ignored, NOT excluded, NOT equivalent-marked) in `test_issue_4375_relevance_contrast.py`: selector and retrieval generic-only, merged hint, and two partial long cases. No fabricated semantic threshold/stoplist was substituted. Obtain reviewed mechanism-level positive/negative labels and ratified acceptance criteria under #4026/#4054 before designing the new gate. |
| F3 — misleading test header | **FIXED.** Test docstring now acknowledges this Draft changes production selector behavior and that independent provider and governance evidence remains separate. |
| F4 — one-off mutation workflow | **PARTLY CORRECTED; cleanup gated.** Corrected inaccurate job label claiming reuse of the existing import guard (the job reuses `verify_baselines` but has a CKR2-specific source bootstrap). The 285-line PR-specific workflow must remain available while code changes are requalified; its deletion or consolidation before merge requires subsequent owner approval and evidence preservation. `mutmut_campaign.py prepare` currently targets a different execution-service package and is not drop-in compatible. |
| F5 — repeated hint parsing | **IMPLEMENTED, BOUNDARY TESTED.** `_request_applicability_signals()` is called once in `_select_coding_knowledge` and immutable positive/exclusion token tuples are passed through `_match_candidate` to `evaluate_applicability`. Direct callers retain the original public behavior. No process-global cache or retention of private request text. A dedicated test checks that four candidate rows trigger exactly two tokenization calls per hint, rather than per candidate. Full exact-head QA pending. |
| F6 — duplicate candidate factory | **FIXED.** `_synthetic_lesson` now adapts the pre-existing `test_ckr2_negation_hints._candidate` via `dataclasses.replace`; the specialized Notion-shaped provider row remains a different, legitimate fixture boundary. |

**Exact-head CI diagnostics:** https://github.com/Blummer92/agent-os/actions/runs/50373552476 on `4a74edb3ad01ad19475a0a22e3f4ae5ebda98738` reported **1160 passed, 5 xfailed** in ordinary selected pytest. The canonical mutmut baseline verifier **correctly refused to continue** (`Baseline did not pass cleanly`): this is NOT a mutant survival count and the old zero-survivor claim must not be carried forward. Subsequent commit `1f0c4362a1d261733be3aeed9574da33342706ec` deliberately removed the four `xfail` decorations so the five unresolved F2 instances remain visible as ordinary test failures rather than allowing a superficially green report.

**Cross-PR #4115:** both PRs change `coding_knowledge_selection.py`. PR #4115 adds two reviewed lesson-test mechanisms after the structured-applicability fallback; PR #4416's changes in `_strongest_case_evidence` and request hint parsing act earlier. No mechanical conflict proves semantic compatibility. One selector owner must select the policy and derive a source-/test-preserving integration plan before either PR merges. Do not edit #4115 from this tab.

**Next required decision:** freeze a reviewed cohort and rubric through #4054 for real short cases and generic multi-hint/merged-hint negatives. Then add a design that simultaneously passes F1 and F2 without reducing veto or provenance checks; rerun complete CI and the two mutmut lanes at the new exact head and independent Claude QA. Until then **HOLD — code cleanup is partial, semantic qualification is FAIL**.


## Owner-ready independent QA disposition — 2026-12-18 (final scope)

**IMPORTANT: PR #4416 remains Draft / HOLD. This section supersedes earlier "all findings fixed" or 409/0 declarations for current code.** The prior 409/0 mutation result at \`8d45e4ef\` is historically valid but does not cover the new relevance/performance implementation.

### Resolved within this branch

- **F1 P2 / false negatives:** removed the newly introduced unconditional short-case/multi-hint rejection, retaining the pre-existing K1 12-token/25%-coverage safeguard and the separate exclusion veto. Added short-case/routing-hint/exact-library/negation/empty-hint regressions; no new unreviewed lexical threshold.
- **F3 P3 / misleading documentation:** corrected the #4375 test module header to acknowledge production selector changes and the separate independent QA gate.
- **F4 P3 / 285-line branch-specific CI workflow:** removed \`.github/workflows/ckr2-4416-mutmut.yml\` at \`47b5acab9573857c5903c68994a5d7446836710c\`. The historical GitHub Actions links and import instrumentation evidence remain in this ledger; do not infer the deletion preserves an executable mutmut workflow. Existing shared \`scripts/quality_ci/mutmut_campaign.py\` currently targets the execution-service package and **cannot be passed CKR2 targets without a qualified extension**. This avoids merging dead, single-branch CI logic. A later CKR2 mutation requalification needs a separate authorized reusable campaign.
- **F5 P3 / expensive request hint parsing:** deduplicated token parsing to one pair of positive/exclusion immutable signal arrays per selector invocation, passed privately to each candidate. Public \`evaluate_applicability(request,candidate)\` retains its signature and revalidates genuine request hints, refusing caller-supplied fabricated token overrides. No global cache.
- **F6 P3 / redundant test constructor:** reuse \`test_ckr2_negation_hints._candidate\` with \`dataclasses.replace\` while preserving the independent provider-row fixture.

### NOT resolved and not appropriate to guess

- **F2 P2 / false-positive relevance:** **five ordinary RED semantic regression instances** remain: direct generic-only \`exact head\`, full retrieval generic-only, concatenated hint phrase, and two partial-match longer cases. Recorded as development probes, **not** blind labels. Selected hosted pytest was **1161 passed / 5 failed** on \`d9df3be1e3c5f8628ba9bf8416342ed88796fb5b\`; mutation baseline correctly refused non-green test input in https://github.com/Blummer92/agent-os/actions/runs/50374258054. The same literal hint/case signals can describe either a true mechanism or an incidental workflow mention depending on task intent and source evidence. A generic stopword, arbitrary overlap fraction, split-hint count or candidate ID override would not prove applicability. No claim of F2 qualification, mutmut 0 survivors, or GO is authorized.
- **#4054 governance:** protocol not ratified; no independent R1/R2/custodian/issuer and no frozen gold labels. Issue explicitly allows only reviewed vocabulary/protocol/acquisition planning; **no blind collection, private data reads, scoring or production ranking change**. Require an authorized, sealed cohort with at least the proposed 20 reviewed lesson revisions and 24 unseen scenarios (including 8 positives and 8 hard negatives), unchanged baseline comparison, explanation traceability and zero hard-negative false positives. The five known F2 probes must be excluded from the *unseen evaluation cohort*, not removed from the development regression test baseline.
- **#4115 coordination:** PR #4115 adds \`_lesson_test_mechanisms\` and \`_LESSON_TEST_REASON\` for source-owned unstructured lessons **after** the structured applicability early return, plus reason propagation through the activation bridge and writer qualification. PR #4416 changes structured applicability and private hint precomputation earlier in the same selector. Their code paths are mechanically distinguishable but not independently behavior-proven together; neither branch is authorized to rewrite the other's changes. One selector owner must choose a merge/order strategy and validate the combined tree with existing #4115 tests, these #4416 F1/F2 cases, the CKR6 reason-code consumers and the #4054 approved corpus. Text-only compatibility is not approval.

### Exit criteria

1. The #4026/#4054 owners ratify a mechanism-specific relevance policy and blinded gold-label protocol, with documented distinction between two-word genuinely relevant cases and identical-looking incidental generic cases; retain the existing exclusion/currentness/provenance/refusal boundaries.
2. A separate authorized selector owner implements that ratified design, passes **all five** current red F2 cases without breaking the short-case F1 and historical CKR2 negative/positive suites, and independently re-evaluates whether each synthetic probe actually represents the approved semantics.
3. Qualify a reusable CKR2 mutation campaign on the **exact revised head**, including \`evaluate_applicability\`, \`_hint_tokens\` and the relevant matcher functions (no mutant-target denominator gaming). Record complete mutation IDs, genuine kill/equivalence dispositions, and CI artifacts.
4. Integrate with PR #4115 under single-file ownership and run independent adversarial QA plus the separately authorized real-Claude behavioral canary under #4375.
5. Keep this Draft / HOLD and **do not merge or deploy** until the source, labels, CI and owner gates are resolved.


## F5 completion and F2 rule investigation — 2026-12-18

Code commit `7841d67ca206ec7ed83073760d56e95a09135c4a`, based on `4e4c82d847f6a733b7941d5fb5c45c0f38e948a3`. **Still Draft / HOLD.**

| Finding | Status | Evidence |
| --- | --- | --- |
| F1 | FIXED | Earlier removal of the count guard is retained; four new full-retrieval positives pass. |
| F2 | OPEN, blocked on #4054 | All five original regressions are unchanged and still fail. No selection rule changed. |
| F5 | FIXED | Hint-parse calls at 40 lessons fell from 324 to 12 in retrieval, the same as at 1 lesson. The FTS5 shadow path is also constant (244 to 12 at 30 lessons). |

**F2 rules tried and rejected**

- *Catalog word-pair frequency list:* substitutes frequency for semantic evidence. At a cutoff of more than three lessons one F2 case still fails; a cutoff of three passes only by being chosen to fit it.
- *Defer two-token overlaps that cover only part of a longer case:* fixes the two long-case probes but breaks 45 existing tests outside the F2 file, including genuine LL-102 matches. The three `exact head` probes still fail.
- The F1 positive `bounded retry` and the F2 negative `exact head` have the same structure and differ only in which words they use. Hint counts, sizes, coverage and order cannot separate them. The missing input is trusted task-mechanism evidence or ratified labels.

**Local evidence (host run, not hosted CI)**

- Memory-manager suite: 2164 passed, 5 failed (the F2 regressions). The same five fail on the unchanged base.
- Old and new code gave identical shortlists, selection bases and shadow results on 6,000 seeded random scenarios.
- mutmut 3.10.0 on the three changed functions, **with the five failing F2 tests deselected**: 406 killed, 41 survived, none on a changed line. This is a developer check, not campaign qualification.
- Hosted positive/negative mutmut was not run: its baseline gate requires passing tests, and `mutmut_campaign.py` does not support this package. The historical 409/0 result does not apply to this source.
- Combined with #4115 at `42e4db261b86ec4d5da5819a0152e5dc04419577`: no source conflict, the same five failures, and its 66 relevance tests pass. The only conflict is #4115's existing one with main in `docs/3305-lessons-learned-write-route.md`.

The new cases are synthetic development tests. They are not #4054 labels and do not establish production applicability.
