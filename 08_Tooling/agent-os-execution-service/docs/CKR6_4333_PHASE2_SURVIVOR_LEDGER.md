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
