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
