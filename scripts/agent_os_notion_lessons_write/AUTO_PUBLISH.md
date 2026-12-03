# Comment-free publication of reviewed lessons (#4203)

This route ends the second, manual publish-comment step. Enrolling one new reviewed **create** request on protected main triggers the existing Notion writer. A CKR acceptance or PR comment alone is not an enrollment. The repository catalog review remains the content authority until an independent QA producer is qualified to supply it. Existing owner-comment commands still work for manual operations and exact-revision updates.

## One-time enablement (not done by this change)

1. Verify the canonical Lessons Learned data source is configured to create rows with **Status: New** and **Surface Before Work: off**. Verify it against the approved destination using the existing authorized qualification procedure. An allowed option called New is not proof of the default.
2. Set repository variable `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` to the canonical hyphenated data-source UUID followed by `:new-surface-off-v1` only after verifying those defaults. Clear the opt-in if the destination or defaults change. Then set `AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH` to `true` once approved. Without both, no automatic create can occur. Never change repository protections for this job.
3. Review an accepted lesson's exact descriptive fields in `catalog.py` and enroll its create request ID in `auto_publish_ids.json`. The protected main push must add exactly one ID and remove none. The workflow independently rereads the exact commit, serializes with the manual writer, uses the full bounded live duplicate scan and shared durable reservation, never writes Status or Surface Before Work, and requires canonical dormant readback.

The #4202 draft has one reviewed-entry candidate in this PR. If it lands before enablement, the owner can use **Run workflow** with that already-enrolled request ID (no issue comment) after qualification. Do not use recovery to blindly repeat an uncertain write. A retained reservation or possible duplicate requires reconciliation, not releasing the reservation or reposting. To disable the route, clear the opt-in variable. No secrets or live Notion changes are part of validation.

## Reviewed content and retrieval metadata

The protected-main workflow is **create-only**. Automatic updates are out of
scope for #4203 and have no executable route here. The separate owner-comment
flow for exact-revision manual updates is unchanged.

Use a version 2 manifest: retain the sorted `request_ids` and add an
`entry_sha256` object containing exactly one digest per ID. Compute each digest
with `reviewed_entry_digest(entry_for(request_id))` in the proposed checkout.
It covers the exact target and all properties, including valid Supporting
Cases. Compare the reviewed catalog change and its pin in the same review.
An older ID-only record cannot run, including through owner recovery. A
migration that only pins previously enrolled IDs is not a new enrollment
and does not publish. Keep it separate from any new enrollment; previously
pinned values are immutable. A recovered create must use the newly reviewed
pinned content and remains subject to the permanent reservation.

Supporting Cases is optional reviewed rich text, distinct from Supporting
Source Links. Use bounded, semicolon-separated applicability clauses, with
a concrete positive and a separate exclusion where applicable. Test actual
no-ID retrieval with both relevant and adjacent task descriptions before
considering surfacing. Catalog publication and eligibility remain separate:
the automatic writer never sends activation fields and requires a dormant
readback. Neither a matching offline row nor a persisted draft proves that
live Coder saw the lesson.
