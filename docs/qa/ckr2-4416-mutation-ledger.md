# PR #4416 — CKR2 positive/negative mutation and reuse ledger

**Status:** OPEN — Draft, unmerged. No zero-survivor claim until complete exact-head mutmut results for both lanes are verified. Date: 2026-12-18 UTC.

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

## Dedicated hosted campaign

| Lane | Instrumented function | Baseline required | Mutants killed | Mutants survived | Evidence |
| --- | --- | --- | --- | --- | --- |
| Positive | `_strongest_case_evidence` | all selected green tests plus exact #4375 positive/negative | NOT VERIFIED | NOT VERIFIED | GitHub Actions run/summary and `results.txt` pending |
| Negative | `_match_candidate` | same independent green baseline | NOT VERIFIED | NOT VERIFIED | GitHub Actions run/summary and `results.txt` pending |

The workflow requires instrumented mutation imports, a matching canonical/scratch test inventory, at least one actual kill per lane, complete mutation classification, saved survivor IDs and `mutmut show` diffs. A **test harness failure is not a 0-survivor result**. Scope is two functions only, not an exhaustive proof of all CKR2.

## Candidate reuse/refactor review (not an admission to edit other owned files)

1. Repeated `CodingKnowledgeRequest` construction in `test_issue_4375_relevance_contrast.py` is a local helper opportunity; do not refactor until tests and mutation results establish preservation. Verify no unique input distinction is erased.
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
