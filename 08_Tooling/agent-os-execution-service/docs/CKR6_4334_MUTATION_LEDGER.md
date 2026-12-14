# PR #4334 — trusted catalogue mutation and negative-path QA ledger

**Recorded:** 2026-12-14 UTC. **Scope:** PR [#4334](https://github.com/Blummer92/agent-os/pull/4334), nine targeted CKR6/Notion functions. **Latest verified source:** `75fd2dd5e195c348f035c5402c6697da889426ae`. **Disposition:** Full and negative-only scoped mutation QA PASS, **1,004/1,004 killed (100%) in both campaigns**, no surviving or no-tests mutants. Protected CKR6 owner-request gate and live integration acceptance remain HOLD; keep Draft. The earlier revisions and their historical counts remain below. **PR state:** Draft; do not merge or publish from this ledger.

## Completed mutation campaign (verified, bounded scope)

- Final GitHub Actions [run #49194021084](https://github.com/Blummer92/agent-os/actions/runs/49194021084), [artifact #16710190295](https://github.com/Blummer92/agent-os/actions/runs/49194021084/artifacts/16710190295).
- Both unfiltered exact-source and isolated baselines: **600/600 passing**, identical test inventory.
- **980 evaluated in-scope mutations: 960 killed, 20 survived, 0 no-tests**. Raw kill rate **97.96%**. The other generated mutants were **not evaluated**; never claim repository-wide coverage from this result.
- Six original highlighted survivors (`_execute_learning #114`, `capture_lesson_candidate #105`, `_parse_existing_rows #1`, `_notion_failure_code #7`, `_duplicate_review_summary #76`, `_collect_post_pages #79`) are **all killed** at final head.
- Of the final 20, the scoped QA classified all as contract-relative equivalent or unreachable via validated production inputs. Full [PR comment disposition](https://github.com/Blummer92/agent-os/pull/4334#issuecomment-7684957257) records names, grouping, and reasoning. Do not treat a raw survivor as killed; the 20 are *explicit exceptions with justifications*, not removed from mutmut's denominator.
- The mutmut 3.10 instrumentation changes literal source-call-site counts. Source-inspection security tests ran in **both** unfiltered baselines and were excluded only from instrumented mutation runs. Negative-path tests must also remain differentiated from instrumentation-sensitive introspection checks.

## Guardrail contracts for targeted negative-path mutation QA

| Invariant | Forbidden behavior / expected negative assertion |
|---|---|
| Candidate/learning review authorization | A rejected, insufficient, non-reusable, partial-read, or review-only proposal must never report hypothesis admissibility, mutation authorization, GitHub write authorization, publication authorization, or merge authority. |
| Public caller evidence | Malformed data or >512-character summaries must be rejected **before** any Notion read. Caller-provided `existing_set_complete` must never prove trusted completeness. |
| Trusted catalogue | Wrong types, incomplete pagination, duplicate identities, trashed rows, malformed status/root cause, and >1024-character historical guidance must not certify completeness or novelty. |
| Provider/adapter | Missing/wrong-type `has_more`, unusable/repeating cursors, incomplete `request_status`, timeout/connection failures, malformed output and byte overflow must return finite non-leaking failure reasons without extra network requests. |
| Duplicate-review evidence | Malformed/foreign sources must not become verified evidence; valid supporting links must be preserved and source ordering/deduplication enforced. |
| Bounded read budget | Max pages, max rows, request identity and original `has_more` remain truthful; no fabricated complete snapshot. |

## Negative-path campaign protocol and status

- Run in an **isolated GitHub Actions QA branch**, `contents: read`, exact checkout of `51543955ed2eee36a221eb7352fb7a5be0e95f4f` (PR ledger commit; runtime code unchanged from positive-campaign head).
- Run an **unfiltered, exact-head baseline** first, followed by a **negative-path-only selected baseline** and a matching isolated negative-path baseline. Fail if test inventories differ, baseline has errors, or negative-path suite is empty.
- Under `mutmut==3.10.0`, mutate only the selected catalogue, bridge and read-only adapter functions while running selected denial/fail-closed tests. Mutmut's initial instrumented clean run must pass. Save all states and survivor diffs; retain the full raw denominator.
- Distinguish a surviving mutation that can enable *fail-open behavior* from ordinary negative-test coverage gaps or a contract-relative equivalent. **Any reproducible fail-open survivor is blocking.**
- Do not use live Notion, publish lesson entries, bypass CKR6 request/owner gates, enable flags, change permissions, or merge.
- **Negative campaign COMPLETE:** [GitHub Actions run #49194690101](https://github.com/Blummer92/agent-os/actions/runs/49194690101), [artifact #16710336060](https://github.com/Blummer92/agent-os/actions/runs/49194690101/artifacts/16710336060), workflow commit `930863ed3151e61d25002360bbd41b2952859f27`. Python 3.11, mutmut 3.10.0; both **600/600 full baselines passed**, both **355/355 negative-only baselines passed**, identical inventories.
- **Negative-only mutation verdict:** **980 scoped mutants evaluated; 802 killed, 178 survived, 0 no-tests**. Raw negative-only kill rate **81.84%**. The number is *not* comparable to the full-suite 97.96% as a quality regression: the negative suite intentionally omits positive-path tests.
- **Critical fail-open controls (all KILLED):** `_execute_learning #114` (hypothesis authorization), `_parse_existing_rows #1` (invalid container), `_notion_failure_code #7` (response byte budget), `capture_lesson_candidate #105` (trusted reader predicate), `_collect_post_pages #79` (malformed cursor). The QA workflow treats any surviving control as a hard failure. **Five-point negative control: PASS.**
- **Cross-campaign exact-mutant-ID comparison:** all **20** previously classified contract-relative equivalent/unreachable full-suite survivors still survive; **158 additional mutants** are killed by the complete suite but survive the negative-only selection. They are **negative-only test-selection gaps**, not evidence of production defects by themselves; they are not equivalent merely because the full suite kills them.
- **158 additional negative-only survivors, by function:** `_execute_learning` 7; `_parse_existing_rows` 35; `capture_lesson_candidate` 38; `_duplicate_review_summary` 28; `BoundedExistingLessonCatalogue.inspect` 34; `_collect_post_pages` 16. Other two in-scope functions (`_notion_failure_code`, `_duplicate_review_title`) were fully killed even with negative-only tests.
- **Concrete gaps for the next adversarial test pass:** `_execute_learning #79` can misreport refinement `notion_read_performed`; `_parse_existing_rows #23` changes omitted `archived` to true; `capture_lesson_candidate #48` drops the supplied diagnosis; `_duplicate_review_summary #76` drops Supporting Source Links. All four are **killed by the complete suite**, but survive this intentionally restricted negative-only suite. If the goal is *standalone negative-suite detection* of these changes, add negative scenario tests rather than weakening production logic or manipulating the mutmut score.
- The 178 must not be blanket-labeled equivalent. **Broader negative-path coverage: OPEN for classification**, despite the five critical controls passing. Exact-head protected admission / real Notion integration remain separate.


## Separate PR acceptance blockers (not resolved by mutation score)

The CKR6 owner request gate (`ckr6-request-missing` when applicable), independently governed read-only Notion/catalogue canary, exact-head hosted acceptance/reviewer evidence and any required publication/source-disclosure approval remain separate. **Keep #4334 Draft.**


## Negative-path code repair follow-up (2026-12-14 UTC)

**Evidence basis:** the completed [negative-only campaign #49194690101](https://github.com/Blummer92/agent-os/actions/runs/49194690101) evaluated 980 mutants with 802 killed and 178 surviving. The 158 negative-only survivors that are killed by the full suite are *test-selection gaps until independently reproduced*, not 158 production defects. Their prior raw counts remain immutable in this ledger.

### Confirmed code defects and regression changes

| ID | Severity / proof | Production repair | Behavioral regression |
|---|---|---|---|
| NEG-4334-01 | P1 safety: `NotionReadOnlyAdapter._collect_post_pages` previously broke on `len(results) >= max_results` before checking `has_more=True` continuation metadata. A malformed, repeated or non-string provider cursor could therefore be returned in a nominally successful partial response at an exact row or page limit. | Validate the provider cursor and repetition before stopping on the result budget; preserve the original `has_more=True` and opaque cursor for valid incomplete scans. | `test_negative_cursor_malformed_at_result_or_page_budget_fails_closed`; `test_negative_cursor_repetition_at_result_or_page_budget_fails_closed`; `test_negative_cursor_valid_at_exact_budget_preserves_incomplete_evidence`. |
| NEG-4334-02 | P1 input contract: `_action_query_data_source` previously used `str(payload["start_cursor"])`, silently converting booleans, integers, lists, dictionaries and empty values into seemingly valid provider cursors before network I/O. | Strictly require a nonblank string for caller-supplied `start_cursor` before any Notion request; preserve valid opaque cursor bytes unchanged. | `test_negative_invalid_caller_start_cursor_rejected_before_notion_io`; `test_negative_valid_caller_opaque_start_cursor_preserved_without_coercion`. |
| NEG-4334-04 | P1 provider completeness: `has_more=False` with a non-null `next_cursor` was accepted by the adapter as success. The trusted catalogue separately rejects it, but a generic adapter consumer could mistake the response for a complete snapshot. | Require a terminal Notion page to have `next_cursor=None` before returning success, including at row and page budgets. Missing or null cursor remains accepted. | `test_negative_terminal_has_more_false_never_accepts_continuation_cursor`; `test_negative_terminal_without_cursor_stays_complete_without_extra_provider_requests`. |
| NEG-4334-03 | P2 negative-test coverage gap: historical negative selection missed legitimate fail-closed expectations for provider timeout/connection/reader error, malformed Root Cause, source provenance, and trusted title bounds. These behaviors were correctly protected by the complete test suite. | **No unnecessary production change** to correct implementation. Add explicit negative-path tests covering these invariants, including the exact finite reason codes and original source links. | `test_negative_trusted_catalogue_provider_failure_never_certifies_completeness`, malformed-root-cause, provenance and boundary tests. |

**Critical detail:** mutations are identified by `function + exact source revision + mutant ID`; after production code changes, old mutmut numeric IDs (especially adapter `_collect_post_pages`) must not be treated as the same mutant without comparing the new diff. The historical `960/20` full-suite and `802/178` negative-only counts apply only to their original pinned revisions.

### Verification to complete before declaring repair closure

1. Check the new exact-head original and isolated full baselines, and selected negative-path baseline. Both full and negative baselines must contain real executed tests and match their isolated inventories.
2. Run mutation testing against the updated exact source, with the negative-only selection **explicitly including `negative` test names**. Do not silently omit newly added tests.
3. Export exact mutant IDs and diffs, classify remaining survivors as true negative-path gaps, equivalent mutants, or unreachable under proven input contracts. In particular verify continuation validation at cap and strict caller cursor handling through tests, rather than relying on historical mutation numbers.
4. An updated source-pinned campaign must include `_collect_post_pages` and `_action_query_data_source`, because those are the modified production functions; do not infer results from the prior eight-function campaign or reuse old mutmut IDs.
5. Keep the protected owner admission, live Notion canary and independent acceptance as separate HOLD conditions. Do not mark Ready, merge or publish.

**State of these new code repairs as of this ledger entry:** committed; hosted exact-head validation and the new negative campaign are pending. The historical campaign result remains valid evidence only for its pinned pre-repair source.


### Targeted adverse-path regression coverage added after initial repair

The expanded negative selection exercises exact public-contract evidence, not mutated internals. New tests verify:
- A provider timeout, connection error, or runtime error cannot certify a complete trusted catalogue or expose arbitrary exception text.
- Malformed or oversized Root Cause, an over-limit historical title, contradictory terminal pagination, and malformed or repeated continuation cursors fail closed with finite codes.
- A legitimate 1,024-character title or guidance field is not incorrectly rejected as an absent prior lesson (false novelty).
- Trashed or duplicate historical rows receive exact, content-free diagnostics rather than proof of completeness.
- An authorized and complete read keeps canonical query parameters, requested filter-property names, opaque cursors and request IDs intact.
- A stale refinement which *did* read Notion reports `notion_read_performed=True` even though the refinement is rejected, while retaining every nonauthorization flag.
- A reusable lesson proposal cannot silently lose a supplied diagnosis or critical review-only schema fields.

These new assertions are named `test_negative_*`. **The scoped rerun must explicitly include `negative` in its pytest selection**; the original negative-only selection did not match that word.

**No production relaxation:** Authorization flags remain false, public evidence limits remain at 512 characters, trusted historical limits remain at 1,024, and no live Notion writes or request-gate bypass occurred.

### Evidence lifecycle / pending replay

- Code-boundary and test improvements are committed on the existing #4334 branch. Do not attribute the historical 802/178 or 960/20 counts to this later code.
- The latest campaign deliberately expands mutation coverage to a **ninth function**, the adapter's `_action_query_data_source`, to test strict caller cursor validation. Its denominator and mutant IDs must be re-established from the new artifact, not assumed to be 980.
- A new source-pinned **full, negative-only and isolated baseline** must pass before mutation results are accepted. Record the exact source SHA, job run, artifact, killed/survived/no-tests and any newly reproduced fail-open mutants in a subsequent ledger update.


### Exact-head negative campaign checkpoint and coverage refinement (2026-12-14)

- **Completed source-pinned replay:** [run #49195972877](https://github.com/Blummer92/agent-os/actions/runs/49195972877), [artifact #16710482622](https://github.com/Blummer92/agent-os/actions/runs/49195972877/artifacts/16710482622), exact source `3fafe7d8bf7bae1f593264724b9a99bf44f312c4`. Both full baselines **675/675 passed**; both negative-only baselines **430/430 passed**. **1,030 nine-function mutants: 946 killed / 84 survived / 0 no-tests, 91.84% negative-only kill rate**. The configured four *stable-ID* denial controls were all killed.
- The reduction from the preceding first nine-function replay (892/1,020 killed; 128 survived) reflects additional negative behavior tests and pagination hardening, **not** directly comparable mutant-ID inventories because the provider module changed.
- **Remaining 84 reviewed by function:** `_execute_learning` 5, `_parse_existing_rows` 33, `capture_lesson_candidate` 23, `_duplicate_review_summary` 7, `BoundedExistingLessonCatalogue.inspect` 11, `_collect_post_pages` 5; all `_duplicate_review_title` (18), `_notion_failure_code` (90), and `_action_query_data_source` (40) mutants were killed.
- **Classification:** Several adapter survivors are equivalent under validated bounds (e.g., `last={}` versus `None` is overwritten on the first of at least one valid page; `has_more` default never executes because missing provider metadata is rejected). Other survivors are *negative-selection test gaps* rather than production defects: exact 2,000-row boundary `_collect_post_pages #43`, `Root Cause` length equality `inspect #148`, archived status `_duplicate_review_summary #103-105`, and primary/supporting source deduplication `_duplicate_review_summary #77`.
- **Additional regressions committed after this checkpoint** specifically distinguish those four boundaries. Tests retain a genuine valid 2,000-row terminal result, an exactly 1,024-character Root Cause, archived historical rows, and duplicate supporting sources. Negative-only names are selected by the existing `-k` filter. No extra production changes were made for mutants that are only missing coverage.
- This checkpoint is **historical**; it must not be represented as the result for the later commit that adds these final regression tests. A new exact-head run is required before claiming those survivors are killed.


## Final exact-head repair verification (2026-12-14 UTC)

**Frozen source revision:** `ce7139447005b02cbbb63d65a581449923ef08d1`. All code and regression-test changes in this repair cycle were committed before this source was frozen. Later ledger-only commits do not change the tested runtime and must not be described as retested.

| Evidence | Full suite | Negative-only suite |
|---|---|---|
| Hosted Actions run | [49196761756](https://github.com/Blummer92/agent-os/actions/runs/49196761756) | [49196728277](https://github.com/Blummer92/agent-os/actions/runs/49196728277) |
| Artifact | [16710069516](https://github.com/Blummer92/agent-os/actions/runs/49196761756/artifacts/16710069516) | [16710623323](https://github.com/Blummer92/agent-os/actions/runs/49196728277/artifacts/16710623323) |
| Original + isolated test inventories | **684/684 PASS** each | **684/684 full baseline**, **439/439 negative-selected baseline**, all PASS in both environments |
| Nine-function mutants evaluated | **1,030** | **1,030** |
| Killed | **1,013** | **955** |
| Survived | **17** | **75** |
| No-tests | **0** | **0** |
| Raw kill rate | **98.35%** | **92.72%** |

Both campaigns reported **success**, and their `summary.json`, `results.txt`, and JUnit case inventories were inspected from the hosted artifacts. Exact mutant-ID sets were compared across **1,030 identically generated and evaluated mutants** at the same source SHA.

**Cross-run result:** all 17 full-suite survivors also survive the negative suite; the other 58 negative-only survivors are **killed by the full suite**, not newly demonstrated production defects. This is a scoped negative-test selection gap; the extra 58 comprise `_parse_existing_rows` (33), `capture_lesson_candidate` (23), `_execute_learning` (1), and `BoundedExistingLessonCatalogue.inspect` (1). Their raw negative-only survivor status remains part of the permanent evidence.

**17 remaining full-suite survivors, contract-relative equivalents / unreachable cases:**
- `_execute_learning` IDs **72, 85, 87, 90** (4): `read_performed` is not set during refinement, and valid refinement results explicitly carry `notion_read_performed`; changing the default does not change observable accepted returns.
- `_duplicate_review_summary` IDs **35, 36, 37** (3): the canonical guidance parser only reports state `ok` together with string guidance; alternate redundant conditions cannot pass invalid guidance.
- `BoundedExistingLessonCatalogue.inspect` IDs **70, 79, 113, 115, 162, 164** (6): archive fallback differences retain strict Boolean type and output; the row's required `properties` mapping is validated earlier.
- `NotionReadOnlyAdapter._collect_post_pages` IDs **7, 108, 110, 113** (4): the first validated request always overwrites `last`; each provider page's `has_more` field is required and strictly Boolean before any success return, making changed defaults unreachable.

These are **documented exceptions, not killed mutants**. Any future weakening of an upstream validation predicate requires re-evaluation of their equivalence. All 6 originally highlighted meaningful survivors remain killed. The dedicated provider-boundary tests killed the previously meaningful over-limit title, exactly 1,024-character Root Cause, archived-note status, supporting-source deduplication, malformed continuation, and wrong-type caller cursor mutations.

**Code changes verified by final tests:** strict non-string `start_cursor` rejection before Notion I/O; provider cursor validation at a bounded early stop; rejection of `has_more=False` with a non-null `next_cursor`. The adapter preserves honest valid partial-read pagination and complete terminal readback.

**Independent acceptance remains separate:** the protected CKR6 mutation boundary failed with explicit `ckr6-request-missing` at [exact-head run #49196722661](https://github.com/Blummer92/agent-os/actions/runs/49196722661). Do not bypass or reclassify this as a test failure. Independently governed live read-only catalogue/Notion canary and reviewed activation/owner permissions remain outstanding. **Keep PR #4334 Draft; no merge or Notion write.**


## Survivor eradication: final nine-function proof — 2026-12-14 UTC

**Frozen runtime and regression-test source:** `75fd2dd5e195c348f035c5402c6697da889426ae`. The final ledger update is documentation-only and does **not** change that tested runtime.

| Evidence | Full test selection | Negative-path-only selection |
|---|---|---|
| GitHub Actions run | [#49199389141](https://github.com/Blummer92/agent-os/actions/runs/49199389141) | [#49199382776](https://github.com/Blummer92/agent-os/actions/runs/49199382776) |
| Evidence artifact | [#16712166537](https://github.com/Blummer92/agent-os/actions/runs/49199389141/artifacts/16712166537) | [#16712141816](https://github.com/Blummer92/agent-os/actions/runs/49199382776/artifacts/16712141816) |
| Unfiltered source baseline | **717/717 passed** | **717/717 passed** |
| Isolated source baseline | **717/717 passed** | **717/717 passed** |
| Negative-only baseline | Not applicable | **472/472 passed** |
| Isolated negative-only baseline | Not applicable | **472/472 passed** |
| Evaluated mutants | **1,004** | **1,004** |
| Killed | **1,004** | **1,004** |
| Survived | **0** | **0** |
| No tests | **0** | **0** |
| Raw scoped kill rate | **100%** | **100%** |
| Generated but outside campaign scope | **6,565 not checked** | **6,565 not checked** |

The downloaded `results.txt` from both campaigns was compared by exact mutant ID. The **same 1,004 scoped mutant IDs** were evaluated and killed in each. Both `survivor-diffs.txt` files are empty. Do not report the 6,565 unselected generated mutants as evaluated, killed, survived, or repository-wide mutation coverage.

### How the original survivors were closed

1. The earlier **58 negative-only test-selection survivors** were addressed with targeted negative assertions for strict existing-lesson parsing, absent and archived history, source evidence, review-only draft fields, diagnosis, 25-row caller versus 2,000-row trusted catalogue budgets, and trusted-catalogue authority. Tests detect inappropriate acceptance, incorrect verdicts, and misreported evidence, not just source syntax.
2. The last negative-only behavioral survivor `capture_lesson_candidate #7` was a meaningful **fail-open scenario** if untested: a caller asserts `existing_set_complete=True` and supplies a duplicate, while the protected host reports an incomplete scan. The production implementation already ignores caller evidence on this path; the new `test_negative_incomplete_trusted_catalogue_overrides_caller_asserted_complete_match` proves `human-review / existing-set-incomplete` with no matched lesson and no authorization.
3. The final **three guidance guardrail survivors** were tested with adversarial parser fault injection: a parser says `ok` but returns non-text, or reports `missing` together with plausible text. The duplicate-review boundary must still reject these internally inconsistent states rather than certifying a historical match.
4. Previously contract-equivalent default/branch mutations were eliminated by simplifying implementation **without weakening checks**: the adapter indexes required, already validated `has_more`; catalogue properties are indexed after validation; archive flags are checked when present and projected as explicit booleans; the bridge reads required refinement fields rather than silently defaulting and uses the candidate-only `read_performed` flag directly in exception handling. These source changes reduced the scoped generated-mutant denominator from 1,030 to **1,004**; **removed equivalent mutations are not counted as killed**.
5. All earlier P1/P2 highlighted mutations remain killed, as do bounded cursor, contradictory terminal pagination, response-byte-budget classification, duplicate-source, archive-projection and trusted-read failures. No live Notion read/write, flag activation, permissions change or GitHub merge occurred.

### Scope limitation and separate admission hold

This is **complete scoped mutation-quality closure** for the nine declared functions and their associated test selection; it is not a whole-repository mutation result or end-to-end production integration acceptance. The ordinary repository checks and mutation-gate admission may still be pending or blocked. In particular, the protected CKR6 request gate has previously returned `ckr6-request-missing`. Do not bypass it: exact-head owner authorization, a separately governed read-only live catalogue canary, and required independent hosted acceptance remain prerequisites. **Keep PR #4334 Draft and unmerged.**
