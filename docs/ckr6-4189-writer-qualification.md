# PR #4189 — CKR6 lesson-writer qualification

**Status: REVIEW DRAFT. NOT PUBLISHED TO NOTION.**

Source PR: https://github.com/Blummer92/agent-os/pull/4189 (68 commits, merged).
Existing per-commit observations (first 50): https://github.com/Blummer92/agent-os/pull/4189#issuecomment-7444745161
Remaining 18 observations: https://github.com/Blummer92/agent-os/pull/4189#issuecomment-7821115948

## Scope

The reviewed-catalog draft adds 16 candidates to the existing `scripts/agent_os_notion_lessons_write/catalog.py` contract. Each has a lesson title, incident, next-time action, guardrail, positive and negative supporting cases, and the canonical source PR. These are consolidated reusable patterns rather than 68 separate lessons.

The 16 subjects are: CI workflow ownership; trusted-verifier availability; stale-head filtering; exact provider receipt; TLS CA trust; default-OFF configuration; proven pre-POST retry; recovery timestamps; complete journal writes; special-file safety; nonblocking observability; complete audit writes; RPC frame size; JUnit completeness; production worker isolation; and recursive input denial.

## Publication boundary

These catalog entries **are not enrolled** in `auto_publish_ids.json`. This change does not enable auto-publishing, deployment, Notion activation fields, or the autonomous publication service. Source PR comments and CKR5 lesson-candidate outputs confer no publication authority.

Earlier CKR5 attempts for #4189 reported `publication_authorized=false`, `notion_write_performed=false` and incomplete existing-set review. Do not reinterpret those as successful database creates.

## Required independent qualification

1. Check the whole live Notion Lessons Learned set for exact titles, IDs and semantic equivalents. Treat every overlapping new candidate as a supporting case or reviewed update rather than a duplicate new page. The session author did not have direct Notion access.
2. Confirm source evidence against the merged revision, not stale QA heads. The QA report documented open defects at earlier heads; a fix commit is not automatically a validated final-head pass.
3. Run the existing catalog validation and actual CI on this candidate head. Independently qualify representative positive and hard-negative applicability examples. Review the final narrative text for accuracy and the live Notion schema for supported descriptive values.
4. Owner reviews and merges this content-only catalog PR. For each accepted new entry, the separate owner-authorized `/agent-os notion-write <reviewed-request-id>` command may be posted on an **ordinary issue**, through the existing governed writer.
5. Verify each actual Notion POST with a separate canonical readback of page identity, exact narrative and revision, then replay a request to prove idempotence. Record refusals, including duplicate and uncertain-write cases.
6. Activation in CKR6 is a **different authorization**: no change to `Status` or `Surface Before Work?` is permitted by this package.

## Success criteria for the runtime writer test

**PASS** requires at least one independently verified, novel, owner-authorized lesson created by the existing protected writer, exact Notion readback, and no duplicate on replay. **Not yet demonstrated**. Preparing this draft PR alone is not a runtime writer test.

Source architecture: https://github.com/Blummer92/agent-os/blob/main/docs/3305-lessons-learned-write-route.md

## CKR6 relevance qualification follow-up (PR #4401)

The 16 create proposals now each carry descriptive `Area` and `Learning Type` values from the existing CKR11 vocabulary; no controlled `Applies To` options have been invented. Each request ID has two authored positive and two hard-negative typed no-known-ID task scenarios in `relevance_qualification._AUTOMATIC_CASES` (64 total). The existing `qualify_reviewed_create` evaluates them using the canonical CKR2 selector, and `test_relevance_qualification.py` asserts 2/2 contextual positive hits, 0/2 false positives, exact reader contract, and no publication/activation authority for every entry.

**These edits are candidate-level qualification, not independent live QA.** Exact-head CI must run the tests and report any failed scenarios before merging. A passing isolated selector is evidence of lexical applicability under its defined inputs, not semantic novelty or successful runtime use.

### Publication path chosen for the first live test

Use the existing **manual owner-comment writer**, not a new auto-enrollment or publisher. Keep `auto_publish_ids.json` unchanged. Once the owner accepts an independently verified genuinely new lesson and this catalog PR is merged, its exact reviewed request ID may be authorized as a single create on an ordinary issue. The existing writer must independently scan the canonical Notion database, refuse uncertain duplicates, hold the permanent claim, and perform two readbacks. The receipt must establish `status=persisted`, `write_attempts=1`, and `persisted_state_verified=true` before calling the canary successful. `unchanged` is not a new write.

**Remaining external dependencies:** live canonical Notion duplicate and schema review, current repository write secret/variable availability, owner comment, and one successful hosted writer run. These were not performed in this draft. The autonomous service and owner-only activation stay disabled pending separate rollout.
