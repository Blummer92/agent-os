# Comment-free publication of reviewed lessons (#4203)

This route ends the second, manual publish-comment step. Enrolling one new reviewed **create** request on protected main triggers the existing Notion writer. A CKR acceptance or PR comment alone is not an enrollment. The repository catalog review remains the content authority until an independent QA producer is qualified to supply it. Existing owner-comment commands still work for manual operations and exact-revision updates.

## One-time enablement (not done by this change)

1. Verify the canonical Lessons Learned data source is configured to create rows with **Status: New** and **Surface Before Work: off**. Verify it against the approved destination using the existing authorized qualification procedure. An allowed option called New is not proof of the default.
2. Set repository variable `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` to the canonical hyphenated data-source UUID followed by `:new-surface-off-v1` only after verifying those defaults. Clear the opt-in if the destination or defaults change. Then set `AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH` to `true` once approved. Without both, no automatic create can occur. Never change repository protections for this job.
3. Review an accepted lesson's exact descriptive fields in `catalog.py` and enroll its create request ID in `auto_publish_ids.json`. The protected main push must add exactly one ID and remove none. The workflow independently rereads the exact commit, serializes with the manual writer, uses the full bounded live duplicate scan and shared durable reservation, never writes Status or Surface Before Work, and requires canonical dormant readback.

The #4202 draft has one reviewed-entry candidate in this PR. There is no snapshot-only **Run workflow** route: membership at the current tip does not prove an eligible original push. After enablement and qualification, an eligible original protected-main push can be re-run with its original event, but only while its exact SHA is still current and without rearming any permanent claim. A draft that landed while disabled, a missing original event, or an advanced main needs separately reviewed reconciliation through the existing owner-governed procedure, not synthetic push metadata. Do not use recovery to blindly repeat an uncertain write. A retained reservation or possible duplicate requires reconciliation, not releasing the reservation or reposting. To disable the route, clear the opt-in variable. No secrets or live Notion changes are part of validation.

## Replays and receipts

A replay that finds the row already present writes nothing, then rereads that
exact page. It succeeds only while the row still matches, is reader-compatible
and is dormant. A non-dormant row exits nonzero, whether a destination default
or an owner activation made it so: page state cannot tell those apart. Review
it; do not release the reservation. The receipt and run summary also report
`create_reservation_acquired` on any outcome short of `persisted` (a permanent
claim is held, even with zero Notion writes) and `create_receipt_recovered` (identity was recovered by title after a
lost create reply, so causality is not established).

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
pinned values are immutable. A rerun replays the authoritative originating push,
including the same before and after snapshots; a migration-only snapshot is
not standalone publication authorization.

Supporting Cases is reviewed rich text, distinct from Supporting Source Links.
The automatic route requires explicit applicability and reviewed positive
and close-negative scenarios in `qualify_automatic_enrollment`. A new
enrollment without those scenarios fails closed. Manual writer behavior
and owner activation are separate. The workflow runs the existing CKR
selector against the authored, serialized payload before publication and
requires parser-compatible content in both canonical write readbacks.
This is bounded qualification, not evidence of live retrieval. Catalog publication and eligibility remain separate:
the automatic writer never sends activation fields and requires a dormant
readback. Neither a matching offline row nor a persisted draft proves that
live Coder saw the lesson.


`contents:write`, the protected-main policy, the shared permanent title
reservation and both write-readback steps retain their previous scope.
Reviewed creates with identical non-title payload but different titles
refuse automatic enrollment instead of trusting a possibly stale index.
This does not guarantee semantic uniqueness for rewritten content or for
other authorized writers. The exact-head fence can strand queued work; the
automatic route intentionally does not relax it. Keep the policy off until
exact review governance, durable dormant defaults, and authorized isolated
publication/readback evidence are independently established.

## Validation completion to a reviewable QA draft

The existing QA readiness probe can bind a completed Validation Gate event to
its authenticated run, attempt, and one open same-repository PR at the current
head. This is not evidence that a lesson exists. Its hosted CLI still has no
protected independent finding reader and reports
`independent-lesson-finding-unavailable`.

A protected host can call `prepare_completed_run_lesson_draft` in
`qa_readiness.py` with a reader for the existing `VerifiedQAFinding` contract.
That reader must establish independent authorship, public safety, and the exact
validation run/attempt and PR/head binding; the type and IDs are not producer
authentication. The function prefers no draft on lost or changing evidence,
rereads GitHub before returning, and uses the same lesson projection as the
dormant QA writer. A successful result is `lesson-draft-review-required`, a
catalog proposal with no publication authority. Replaying the same evidence
only produces the same proposal; it makes no write or reservation.

Do not source this reader from caller JSON, ordinary comments, a successful
validation result, or the name of an artifact. The production prerequisite is
an independently authenticated QA producer and reader qualified on real
current-head findings. Review, duplicate checks, protected enrollment,
dormant defaults, Notion write/readback, and owner activation retain their
existing separate boundaries.
