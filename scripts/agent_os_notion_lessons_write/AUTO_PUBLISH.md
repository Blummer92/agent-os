# Comment-free publication of reviewed lessons (#4203)

This route ends the second, manual publish-comment step. Enrolling one new reviewed create or exact-revision update request on protected main triggers the existing Notion writer. A CKR acceptance or PR comment alone is not an enrollment. The repository catalog review remains the content authority until an independent QA producer is qualified to supply it. Existing owner-comment commands still work for manual operations.

## One-time enablement (not done by this change)

1. Verify the canonical Lessons Learned data source is configured to create rows with **Status: New** and **Surface Before Work: off**. Verify it against the approved destination using the existing authorized qualification procedure. An allowed option called New is not proof of the default.
2. Set repository variable `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` to the canonical hyphenated data-source UUID followed by `:new-surface-off-v1` only after verifying those defaults. Clear the opt-in if the destination or defaults change. Then set `AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH` to `true` once approved. Without both, no automatic create can occur. Never change repository protections for this job.
3. Review an accepted lesson's exact descriptive fields in `catalog.py` and enroll its create request ID in `auto_publish_ids.json`. The protected main push must add exactly one ID and remove none. The workflow independently rereads the exact commit, serializes with the manual writer, uses the full bounded live duplicate scan and shared durable reservation, never writes Status or Surface Before Work, and requires canonical dormant readback.

The #4202 draft has one reviewed-entry candidate in this PR. If it lands before enablement, the owner can use **Run workflow** with that already-enrolled request ID (no issue comment) after qualification. Do not use recovery to blindly repeat an uncertain write. A retained reservation or possible duplicate requires reconciliation, not releasing the reservation or reposting. To disable the route, clear the opt-in variable. No secrets or live Notion changes are part of validation.

## Reviewed updates to existing dormant lessons

The same workflow can also apply one reviewed update without a second comment.
To keep enrollment immutable, use manifest version 2: retain the sorted
`request_ids` list and add `reviewed_updates`, an object keyed by new update
request ID, with exactly `revision` and `entry_sha256` per binding. A version
1 manifest continues to mean creates only. Existing bindings and operation
types cannot change during enrollment. The hash is the SHA-256 of the exact
catalog target ID and reviewed properties serialized as canonical JSON
(`auto_publish._entry_sha256(entry_for(request_id))`). Review the target,
the exact Notion `last_edited_time`, the requested fields and the digest
together. No live update entry is enrolled by this patch.

Updates additionally require the one-time opt-in
`AGENT_OS_REVIEWED_LESSON_AUTO_UPDATE=true` and
`AGENT_OS_AUTO_UPDATE_SOURCE_POLICY=<canonical UUID>:reviewed-dormant-updates-v1`.
Neither is configured by this patch. Only existing **New / Surface off**
records can be updated through this route. No activation or protected fields
are sent. A permanent claim keyed by canonical destination, lesson ID and
revision prevents retries and competing reviewed requests from writing the
same observed revision twice. The writer rereads the row after the claim
and refuses a changed revision or content. Already-identical rows are
no-ops. Operator recovery reconciles results rather than freeing claims.
The read-before-write is not an atomic Notion compare-and-set; qualify
destination ownership and concurrent edit behavior before turning it on.

Publication and update receipts establish the current reviewed record state,
not lesson use. Do not write them into a usage ledger or a lesson’s source
links as if a PR applied the lesson. Verified use requires trusted, exact-PR
evidence from the independent fulfillment system.
