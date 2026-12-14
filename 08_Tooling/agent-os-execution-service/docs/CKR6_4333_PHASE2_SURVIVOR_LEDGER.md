# PR #4333 — CKR6 Phase 2 mutation survivor ledger

**Status:** OPEN / Draft / DO NOT MERGE. This is a tracked repair campaign, not an acceptance verdict.

## Authoritative baseline

- Hosted evidence archive: `ckr6-phase2-mutmut-9ca9e4b944bd4dde01e21aa42ca4b4f516ecfe39.zip`.
- Evidence source SHA: `9ca9e4b944bd4dde01e21aa42ca4b4f516ecfe39`.
- Source-evidence module at the initial repair head has blob `7515a48a990690e971d0fbb2f91db7b5c70707bf`.
- Scoped mutants: 1,206; killed: 709; survived: 364; no associated tests: 133.
- The archive includes only **48 bounded example survivor diffs**. It does not support individual classification of all 364 survivors. Do not infer that a surviving mutant necessarily represents a production bug.
- The original baseline and Linux isolated baseline were green at the archived exact head. Those results **do not** qualify subsequent repair commits.

## Function-level backlog

| Function | Killed | Survived | No tests | Disposition |
| --- | ---: | ---: | ---: | --- |
| `_original_notion_link` | 45 | 3 | 0 | Added malformed-type and page-ID regressions; rerun required |
| `_result_identity_hash` | 6 | 3 | 0 | Added request-ID exclusion and result change regressions; rerun required |
| `_source_message` | 5 | 2 | 0 | Added authenticated-content mutation assertions; rerun required |
| `_validate_source_only` | 145 | 54 | 0 | Added verified/contradictory link coverage; many survivors unclassified |
| `build_projection` | 138 | 85 | 0 | Not yet independently requalified; add integrated producer/readback tests |
| `projection_is_current` | 0 | 0 | 133 | Added direct source-only and PR/head/anchor freshness tests; rerun required |
| `render_locations` | 106 | 63 | 0 | Integrated verified Notion link rendering test added; many survivors unclassified |
| `seal_source_projection` | 35 | 11 | 0 | Added signed-field and replay assertions; rerun required |
| `source_only_allowed` | 51 | 4 | 0 | Need separate authorized/fallback denial boundary coverage |
| `validate_projection` | 130 | 128 | 0 | Added invalid type / SHA / structure cases; many survivors unclassified |
| `verify_source_projection` | 24 | 3 | 0 | Added mismatched MAC, token, tampered evidence, altered reason tests |
| `_lesson_match_category` | 12 | 3 | 0 | Need exact ordered reviewed-category tests |
| `_selection_explanation` | 12 | 5 | 0 | Added safe, deduplicated selection-reason test; rerun required |

## Repairs submitted for hosted verification

1. `tests/test_ckr6_phase2_survivor_regressions.py`: source URL boundary types, identity exclusion, MAC input integrity, stale projection failures, issue/head/anchor freshness, v5 Notion URL and reason roundtrip, and canonical comment tampering.
2. `.github/workflows/ckr6-phase2-mutmut.yml`: add the new regression test file to both exact-head and isolated mutation baseline inventories. This is necessary so the mutation campaign actually exercises the added assertions.
3. Expanded the same regression file with adversarial source-only schema/link matrices, safe failure statuses, genuine issue fallback, bounded link rendering, and synthetic GitHub POST/GET readback with revision/digest/why-selected preservation.
4. **Confirmed production defect:** the source-only v5 validator accepted an extra URL under an unselected lesson ID. The hosted regression at head `2387a86a` failed 1 of 457 tests (`changed8`). Commit `94f2582f` adds a subset check rejecting extra `sources` keys; hosted re-verification is pending.
5. No Notion publication, permission controls or feature flags changed. Baseline and mutation outcomes for the new head must be read back from GitHub Actions.

## Survivor triage and acceptance

- Compare **all individual surviving mutant diffs**, not just the 48 examples. Mark equivalent or unreachable mutants only with an explanation and a reproducible proof.
- Underlying guards must not be weakened to improve the mutation score; test fixtures must not be removed merely for scoring.
- Re-run all critical function families at the new exact head; verify no-tests coverage has been repaired for `projection_is_current`.
- Resolve any test failure on the current exact head before counting survivors.
- Run a synthetic trusted-producer-to-comment/readback test preserving original Notion page URL, lesson identity, source revision, guidance digest, and genuine selection reasons.
- Independently confirm public URL disclosure authorization, v4/v5 reader compatibility, and safe fallback when selected-row reads are unavailable.
- Gate failures such as `ckr6-request-missing` remain separate authorization blockers; do not bypass them.

**Exit criteria:** zero unexplained material P1 survivors, no critical no-tests results, green exact-head hosted tests, bounded canonical postback/readback verification, independent QA approval. Keep Draft until all criteria are demonstrated.

## Exact-head progress update — 2026-12-14

**This section supersedes the initial survivor counts above; it is not an acceptance verdict.**

- Completed archived Phase 2 run [49185047417](https://github.com/Blummer92/agent-os/actions/runs/49185047417) at `e5ad1b24977878524e2c2fa8be69ea7ce47d7203`: **1,211 in-scope mutants, 936 killed, 275 survived, 0 without tests** (77.3% kill rate). Both full Linux baselines and pilot passed.
- The 275 individual surviving diffs are preserved in the archived CI artifact. Preliminary triage: 4 equivalent Python UTF-8 encoding aliases, 56 exception-diagnostic wording changes, 46 visual card/link presentation changes, 13 reader/status producer changes, and 156 requiring behavioral replay. These are candidate classes, not final equivalence proofs or resolved findings.
- Run [49185632231](https://github.com/Blummer92/agent-os/actions/runs/49185632231) passed both baselines and both mutation steps but **failed its final artifact upload**, preventing independent use of its last recorded survivor counts. The workflow now publishes summary counts before upload and performs one bounded retry for a failed upload; retry failure remains visible.
- Confirmed production defect (fix `94f2582f`): v5 source evidence accepted links for unselected lesson IDs. An exact-subset check now rejects those URLs.
- Confirmed robustness defect (fix `d0dc66be`): v5 validation of an unhashable URL/status value raised `TypeError`. Require status strings and validate all URL element types before deduplication, so malformed data raises the expected bounded `ValueError`. The associated tests are in `69c93024`.
- Added focused boundary regressions through `356afe8a`, source/link regression tests in `a80b5e3`, CI step-summary reporting in `b4e3bef2`, and artifact retry in `34b3970c`. These are **not** all individually mutation-verified yet; they must be qualified at the final exact head.
- The separate CKR6 mutation authorization gate reports `ckr6-request-missing`, because it lacks a valid owner-authored exact-head request and admitting CKR6 result. It is **not a code-test failure** and cannot be bypassed.

### Latest fully archived per-function mutation counts

| Function | Killed | Survived | No tests |
| --- | ---: | ---: | ---: |
| `_original_notion_link` | 48 | 0 | 0 |
| `_result_identity_hash` | 8 | 1 | 0 |
| `_source_message` | 6 | 1 | 0 |
| `_validate_source_only` | 160 | 44 | 0 |
| `build_projection` | 177 | 46 | 0 |
| `projection_is_current` | 122 | 11 | 0 |
| `render_locations` | 123 | 46 | 0 |
| `seal_source_projection` | 36 | 10 | 0 |
| `source_only_allowed` | 53 | 2 | 0 |
| `validate_projection` | 145 | 113 | 0 |
| `verify_source_projection` | 26 | 1 | 0 |
| `_lesson_match_category` | 15 | 0 | 0 |
| `_selection_explanation` | 17 | 0 | 0 |

**Remaining acceptance:** replay all post-archive survivor changes at the final SHA, classify residual meaningful mutants individually, verify no regression in v4/v5 card parsing, complete a trusted protected producer-to-postback canary, secure approval of public Notion URL disclosure, and satisfy the owner-request CKR6 gate. Leave PR Draft; no merge or Notion write.

## 2026-12-14 — Further code repair and verification handoff

This is **an in-progress repair ledger**, not a new acceptance verdict. The last independently downloadable **full scoped** report remains the 1,211-mutant run at e5ad1b24 (936 killed, 275 survived, no untested). Run 49186914712 at 1c9d6206 successfully killed the 48 scoped pilot Notion URL mutants but was superseded by a newer head, and does not replace the full survivor report.

### Changes since that evidence

- Commit 8ff714ce added a two-lesson partial-readback regression, a separate test that a v4 card with either verified anchors or source links is rejected when the result is not sufficient, a 3-vs-4 source-link bound, and a changed-first-line freshness boundary. At that head, the normal and isolated Linux baselines succeeded; run 49187022139 generated mutations and reached report generation, but its new aggregate must be independently retrieved before claiming counts.
- Code fix 8744263c: _original_notion_link now rejects rows explicitly archived or in the trash, and rejects malformed archived/in_trash flags, as a fail-closed defense in depth even if called outside the canonical row validator. Test commit e3f52358 covers inactive and active flags. This does not claim that upstream validate_selected_lesson_rows failed; the upstream validator already rejects inactive rows.
- Existing code fixes remain 94f2582f (unselected lesson source URLs rejected) and d0dc66be (unhashable source statuses and URL items fail with controlled ValueError).
- The exact-head Linux mutation workflow includes all test_ckr6_phase2_survivor_regressions.py tests, emits scoped summary totals in the GitHub Actions job summary, and retries a failed artifact upload once while keeping failure visible.
- **No production feature flag, permission, Notion content, or protected mutation-gate setting was changed.** PR #4333 remains Draft.

### Still unresolved

1. Generate and retain a **full exact-head** mutant report with all survivor diffs, the producer/consumer import-provenance guard, passing Linux baseline inventories, and specific classifications for each material survivor. Previous full report's 275 survivors are not closed by adding tests alone.
2. Independent test/review of the new inactive-Notion-page guard, v4/v5 historical reading, and protected synthetic producer-to-postback canary.
3. Resolve the authorized CKR6 request chain currently reporting ckr6-request-missing, without bypassing owner or governance requirements.
4. Obtain explicit public Notion URL disclosure approval before enabling v5, and keep merge/Notion publication disabled until acceptance.

**Next acceptance evidence must use the actual head SHA; do not copy prior counts into a newer commit's score.**

## 2026-12-14 — Archived 8ff714ce mutation results and bounded-source repair

The final, downloadable Phase 2 artifact for exact head 8ff714cef8320a1a7889d4f802e16315deb08a98 was uploaded by [run 49187022139](https://github.com/Blummer92/agent-os/actions/runs/49187022139), even though the overall run later recorded cancellation after a newer commit. The recorded baseline, isolated baseline, URL mutation pilot, target mutation step, survivor reporting, and artifact upload all completed successfully. The artifact is named ckr6-phase2-mutmut-8ff714cef8320a1a7889d4f802e16315deb08a98.

**Exact evidence:** 1,215 scoped mutants; **1,111 killed; 104 survived; 0 no-tests** (91.44% killed among all evaluated). These values supersede the e5ad1b24 936/275 result but apply **only** to 8ff714ce, not to later code/test commits.

| Function | Killed | Survived |
| --- | ---: | ---: |
| _original_notion_link | 48 | 0 |
| _result_identity_hash | 8 | 1 |
| _source_message | 6 | 1 |
| _validate_source_only | 182 | 26 |
| build_projection | 206 | 17 |
| projection_is_current | 132 | 1 |
| render_locations | 147 | 22 |
| seal_source_projection | 45 | 1 |
| source_only_allowed | 55 | 0 |
| validate_projection | 224 | 34 |
| verify_source_projection | 26 | 1 |
| _lesson_match_category | 15 | 0 |
| _selection_explanation | 17 | 0 |

The individual 104 survivor diffs include four equivalent Python UTF-8 encoding alias mutations, presentation text and bounded diagnostic wording mutations, and meaningful control-flow mutations. None is automatically accepted as harmless solely because the total kill rate improved.

### Confirmed bounded-source correctness defect

- The v5 producer can verify five selected source rows but is limited to four source-bearing lessons. Before repair, its fifth status remained `verified` with no fifth URL. `seal_source_projection` then rejected the **entire** projection because the fifth claim contradicted its links, losing the other four valid links. This is a genuine bounded-output bug, not an equivalent mutant.
- Production fix 93a79176 records `verified` only if the original Notion link can actually fit into the bounded public `sources` mapping. An omitted fifth link is reported conservatively as `url-unavailable`, without suggesting Notion access was denied or that it can be used as a GitHub authorization. No new v5 wire-status value is introduced.
- Regression 698c6215 verifies five selected Notion rows preserve the first four links, give the fifth a safe status, produce a valid sealed v5 card, and parse to the original result. Additional regressions independently reject stale v4 request/issue IDs, five otherwise-valid code anchors, and continuation after a missing normalized lesson row.
- Inactive-page guard 8744263c with test e3f52358 remains in this branch. The canonical CKR11 reader already rejects inactive rows; this additional helper boundary is defense in depth.

### Still required before acceptance

- Run **all scoped mutants** against the newer exact head including the source-slot fix; classify every remaining meaningful P1 survivor individually, with no unknown no-tests statuses.
- Confirm full baseline, isolated import provenance, legacy v4/v5 parsing, and synthetic postback on that same exact head.
- The separate CKR6 owner-request gate continues to require an authenticated exact-head request and valid producer result. Do not bypass a `ckr6-request-missing` rejection.
- Obtain public Notion URL disclosure approval prior to enabling the v5 feature. No live Notion write, merge, permission or production flag changes were made.

**Verdict:** Draft / DO NOT MERGE. The 104 survivors are evidence at 8ff714ce only and cannot be represented as closed at newer commits without a full rerun.

## 2026-12-14 — Phase 2 follow-through: source hardening and survivor regression additions

**Last complete downloadable mutation evidence:** run [49187022139](https://github.com/Blummer92/agent-os/actions/runs/49187022139), exact head `8ff714cef8320a1a7889d4f802e16315deb08a98`, 1,215 scoped mutations: 1,111 killed, 104 survived, 0 without tests. The job was later marked cancelled by superseding activity; its baseline, isolated baseline, mutation evaluation, report generation, and artifact upload individually succeeded. These numbers do not describe later commits.

### Subsequent code and test changes

- `8744263c` plus `e3f52358`: canonical Notion source projection helper rejects archived/trashed and malformed page-state flags.
- `93a79176` plus `698c6215`: bounded links-only producer does not advertise a verified fifth source link that it cannot include; preserve earlier valid links and render a bounded fallback.
- `db16a57b` plus `5c9ab431`: new safe fixed-diagnostic-copy regression cases and additional v4/v5 source rendering assertions, included in both Linux mutation baselines.
- `8b136819`: regression cases distinguish (a) invalid selected lesson identities and nonmapping selected rows from unexpected exceptions, (b) invalid anchor freshness checks from unbounded compare attempts, and (c) a Notion URL + exactly two related GitHub references from a forbidden fourth source link.

### Remaining acceptance and governance

- Re-run the **full** scoped campaign at the final exact head; report killed/survived/no-tests by function, and compare exact original mutants with the newer source tree (new generated counts may vary).
- Do not classify a mutant as fixed solely because it appears in a regression filename or an earlier campaign; require exact mutation replay evidence.
- Four surviving UTF-8/UTF-8-case mutations are equivalent codec aliases, not behavioral gaps. Other survivors require independent disposition, including exception diagnostics, malformed row/URL validation, source-link rendering, and freshness logic.
- Preserve legacy v4 card schema and v5 optional source behavior; no Notion publication, feature activation, source credential changes, or merger privileges.
- Protected CKR6 ownership gate remains `ckr6-request-missing` without an authenticated owner-authored exact-head request and admitting result. Do not bypass it.

**Status:** PR #4333 remains Draft. These additions improve coverage and robustness, but do not establish zero meaningful remaining P1 survivors. Wait for exact-head verification before Ready.

## 2026-12-14 — Complete 4e9e6680 survivor inventory and targeted follow-up

**Archived exact-head evidence:** [Linux mutation QA run 49188069927](https://github.com/Blummer92/agent-os/actions/runs/49188069927) at commit 4e9e66808d7cd8aef2c862538fdde57c0da2339c, artifact `ckr6-phase2-mutmut-4e9e66808d7cd8aef2c862538fdde57c0da2339c`. 1,237 scoped mutants: **1,206 killed, 31 survived, 0 no-tests** (97.49% kill rate). Full canonical and isolated Linux baselines, mutant pilot, expanded campaign and artifact upload passed. A separate protected gate remains nonadmitting (`ckr6-request-missing`); no authority has been granted by this mutation score.

### Every remaining survivor group at the 4e9e head

| Group | Count | Disposition |
| --- | ---: | --- |
| UTF-8 case alias in hash/MAC computation | 4 | Equivalent: codec lookup is case-insensitive; bytes and digests do not change |
| URL `rsplit`/`quote` default and safe-slash variants | 6 | Candidate equivalent on validated GitHub URL / public path alphabet; requires proof before acceptance |
| Dominated v5 selected-lesson recheck or verified-source-missing branch | 7 | Candidate unreachable under validated selection/status/source invariants; do not remove safety checks for score |
| Changed-code matching continue/line-bound/anchor cap | 7 | Material P1 behavior: direct discriminating tests added in `43e4e26b` |
| Public presentation code-match and missing-link text | 7 | Material rendering behavior: exact safe advisory copy tests added in `2aaa58d2` |

### New regression proof

- `43e4e26b`: a mismatched candidate cannot prevent checking the next selected lesson; a nonmatching or untouched definition cannot stop later code matches; a missing touched-path map must safely produce no anchor for that finding; first-line change evidence is included; a fifth anchor must not be emitted when four are already present.
- `2aaa58d2`: the code-match link must preserve the exact changed-line link, definition range, lower-case function kind, clear advisory-only language and review action; missing or unknown source status must keep the safe fixed fallback.
- These regression changes are not marked fixed until the **new exact-head** Linux campaign proves their mutants killed. The 31-survivor counts refer only to 4e9e6680.

### Governance and compatibility

Do not mark PR Ready until the newest exact head has green canonical/isolated baselines, independent QA, per-mutant survivor proof and a safe versioned v4/v5 compatibility readback. The source v5 feature remains default off. Do not post or modify live Notion lessons, bypass owner-authored CKR6 request admission, adjust repository protections or merge this Draft.

## 2026-12-14 — Phase 2 scoped mutation closure at verified code head 515c5dc6

**Mutation assessment: PASS for the scoped source-link/presentation behaviors, with equivalent and invariant-dominated survivors explicitly accepted.** This is **not** a CKR6 admission/rollout or Ready-for-merge verdict.

- Exact code-and-test head: `515c5dc60c280d2ba94a349d36f1f2920bd29b81`.
- Hosted Linux [Phase 2 mutation QA run 49188531637](https://github.com/Blummer92/agent-os/actions/runs/49188531637): **SUCCESS**; downloadable artifact `ckr6-phase2-mutmut-515c5dc60c280d2ba94a349d36f1f2920bd29b81` (including all 17 survivor diffs, `results.txt`, `summary.json`, baseline/isolated XML, source SHA and provenance guard).
- **1,237 scoped mutants: 1,220 killed, 17 survived, 0 without tests**, kill rate **98.6257%**. **543 passed** in the canonical baseline; isolated baseline inventory matches. The mutation pilot, expanded campaign, report generation and artifact upload succeeded.
- **All 14 meaningful survivors from the prior 4e9e6680 head are killed**: seven `build_projection` mutant IDs **178, 194, 198, 200, 201, 204, 225**, and seven `render_locations` IDs **96, 157, 158, 164, 167, 168, 169**.

### Every remaining survivor and its proof

| Class | Exact surviving mutants | Rationale and disposition |
| --- | --- | --- |
| Equivalent codec alias (4) | `_result_identity_hash__mutmut_9`, `_source_message__mutmut_7`, `seal_source_projection__mutmut_41`, `verify_source_projection__mutmut_20` | `UTF-8` and `utf-8` are identical registered encodings; source/result canonical bytes, SHA-256 and MAC do not change. **Equivalent**. |
| Equivalent GitHub URL split (2) | `render_locations__mutmut_104`, `render_locations__mutmut_107` | Only the final two URL components are used. `rsplit('/', 2)[-2:]`, `rsplit('/', 3)[-2:]` and `rsplit('/')[-2:]` yield the same two components for admitted public GitHub source URLs. **Equivalent**. |
| Equivalent path quoting (4) | `render_locations__mutmut_149`, `render_locations__mutmut_150`, `render_locations__mutmut_155`, `render_locations__mutmut_156` | Allowed public path alphabet is `[A-Za-z0-9_./-]` plus a final `.py`; the only reserved allowed character is slash. `quote(path)` already defaults to `safe='/'`, and `safe='XX/XX'` adds only `X`, which is always unreserved. All admitted paths serialize identically. **Equivalent**. |
| Validated identity invariant (1) | `_validate_source_only__mutmut_142` | Prior guard proves all selected IDs are valid strings and `set(readback) == set(selected)`, so each iterated readback key is already a valid lesson ID. Changing a redundant `or` to `and` at the later check cannot change an admitted input outcome. **Unreachable/dominated**. |
| Verified source invariant (6) | `_validate_source_only__mutmut_202`, `203`, `205`, `206`, `207`, `208` | Prior guard requires exactly one Notion URL for each `verified` readback. A missing `sources` entry yields `[]` and `notion_count == 0`, already rejected before the later `verified and lesson not in sources` branch; mutating that dead branch or its error text cannot change an outcome. **Unreachable/dominated**. |

**Preserved defense in depth:** No guard or fixture was removed merely to lower the survivor count; the dominated checks remain in source. The equivalence classification is limited to these exact mutations and the stated validated input domains.

### Completion of requested source-link repairs

- The canonical source record requires exact selected lesson IDs, revision and guidance digest; Notion links use matching page IDs and reject inactive/malformed page state.
- Source-only v5 seals a finite bounded projection; URLs for unselected lesson IDs, contradictory `verified` claims, malformed/unhashable statuses or URL entries are rejected.
- The four-source budget does not invalidate all links when a fifth selected source is available; the extra entry is represented conservatively.
- Synthetic v5 comment creation, canonical parsing/readback, source status, original Notion link, selection rationale and legacy v4 receipt compatibility are covered by hosted tests.
- Multi-candidate code matching continues after nonmatching evidence, respects exact changed-line boundaries and returns at the four-anchor cap; renderer preserves safe advisory wording.

### Separate, unresolved governance requirements

**Do not merge or mark Ready solely based on mutation closure.** The protected CKR6 mutation gate has reported `ckr6-request-missing`: an authenticated exact-head owner request and valid admitting producer result must be established through the authorized flow, not fabricated or bypassed. Public Notion URL disclosure also requires the designated approval before enabling v5. PR #4333 stays Draft, with v5 off; no Notion publication, permission change, or merge has occurred.

**Note:** This ledger-only commit changes the Git SHA, not the mutation-tested code/test bytes. All numeric mutant counts above are explicitly scoped to `515c5dc6`. Reconfirm exact-head hosted checks on the ledger commit rather than silently attributing the earlier numeric result to the new SHA.
