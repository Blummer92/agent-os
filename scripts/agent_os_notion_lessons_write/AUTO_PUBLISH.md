# Comment-free publication of reviewed lessons (#4203)

This route ends the second, manual publish-comment step. Enrolling one new reviewed **create** request on protected main triggers the existing Notion writer. A CKR acceptance or PR comment alone is not an enrollment. The repository catalog review remains the content authority until an independent QA producer is qualified to supply it. Existing owner-comment commands still work for manual operations and exact-revision updates.

## One-time enablement (not done by this change)

1. Verify the canonical Lessons Learned data source is configured to create rows with **Status: New** and **Surface Before Work: off**. Verify it against the approved destination using the existing authorized qualification procedure. An allowed option called New is not proof of the default.
2. Set repository variable `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` to the canonical hyphenated data-source UUID followed by `:new-surface-off-v1` only after verifying those defaults. Clear the opt-in if the destination or defaults change. Then set `AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH` to `true` once approved. Without both, no automatic create can occur. Never change repository protections for this job.
3. Review an accepted lesson's exact descriptive fields in `catalog.py` and enroll its create request ID in `auto_publish_ids.json`. The protected main push must add exactly one ID and remove none. The workflow independently rereads the exact commit, serializes with the manual writer, uses the full bounded live duplicate scan and shared durable reservation, never writes Status or Surface Before Work, and requires canonical dormant readback.

The #4202 draft has one reviewed-entry candidate in this PR. If it lands before enablement, the owner can use **Run workflow** with that already-enrolled request ID (no issue comment) after qualification. Do not use recovery to blindly repeat an uncertain write. A retained reservation or possible duplicate requires reconciliation, not releasing the reservation or reposting. To disable the route, clear the opt-in variable. No secrets or live Notion changes are part of validation.
