# PR #4334 — trusted catalogue mutation and negative-path QA ledger

**Recorded:** 2026-12-14 UTC. **Scope:** PR [#4334](https://github.com/Blummer92/agent-os/pull/4334) at exact source head `43b42dde703abd7f57beac387d0f0954b1863436`. **Disposition:** Scoped positive mutation QA PASS; negative-path campaign COMPLETE (five hard fail-open controls killed, 178 negative-only survivors requiring discrimination). **PR state:** Draft; do not merge or publish from this ledger.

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
