# Receiving-agent lesson challenges (phase 1)

Scope: Draft implementation PR #4514. This extends the **existing** authenticated CKR2 candidate-preparation and assessment route, not a second selector, model client, reviewer service, or Notion writer.

## Phase 1: implemented assessment annotation

The receiving agent may add an optional `challenge` object to **one assessment item** in its existing `submit_agent_lesson_assessment_tool` payload. No new MCP tool, provider session, permission, or database is created.

```json
{
  "lesson_id": "LL-43",
  "source_revision": "2026-12-29T00:00:00.000Z",
  "decision": "relevant",
  "task_evidence_refs": ["task_reference"],
  "lesson_evidence_refs": ["use_when[0]"],
  "reason_code": "task-condition-matches",
  "challenge": {
    "reason_code": "overly-restrictive",
    "concern": "This refactor centralizes a shared safeguard even without reducing lines.",
    "proposed_guidance": "Compare drift risk and invariant preservation alongside line count.",
    "alternative_lesson_id": null
  }
}
```

This is illustrative only: the agent **must copy the actual lesson revision, evidence-pointer names and packet ID** from the trusted host's current packet. The outer assessment retains the normal schema, packet ID and task digest. Unchanged assessments without challenges remain valid.

Valid challenge reasons: `overly-restrictive`, `outdated`, `ineffective`, `conflicting-evidence`, `better-alternative`. Concern and optional proposed guidance are nonblank and capped at 512 characters; the alternative, if present, must be a **different lesson already in the same signed preview packet**. `better-alternative` requires that alternative ID. Task and lesson evidence refs must both be present and pass the existing canonical reference verifier. Unknown keys, stale revisions and unverified alternatives fail closed.

On verified submission, the host returns `lesson_challenges` with the bound repository, issue, source head, attempt, packet, lesson ID, revision, cited fields and model-authored critique. Every result declares `review_required: true`, `notion_write_authorized: false`, and `activation_authorized: false`.

**LL-37 provenance propagation (implemented on this branch):** The host copies
`canonical_github_refs`, `source_preview_digest`, `currentness`, `source_authority`,
`coverage_truncated`, `required_by_host`, and the explicit no-write/no-execution
authority flags from the **verified and source-reread CKR2 packet**, not from
the receiving model's challenge. When the model recommends a different lesson,
`alternative_source` carries that already-previewed candidate's ID, exact
source revision, canonical GitHub references, preview digest, currentness and
advisory authority (or `null` if no alternative). Two different lesson IDs
must never inherit each other's references. This adds no new source-read,
permission, model call, credential, storage mechanism or publication path.

**Not a complete source-of-truth grant:** The bounded preview does not
contain all original Notion page fields, origin evidence, access policy or
a durable owner approval. Do not invent those fields. The eventual trusted
review consumer must **re-read and authenticate** the canonical source
record, including original evidence references, applicable guardrails and
current revision, before an approved change. Model-authored text, forwarded
URLs, and preview digests cannot grant Notion writes. Keep private lesson
body text out of public receipts and CI output. The authenticated receiving session retains the same review-only proposals in memory for a future operator workflow.

**Critique is not selection or execution authority.** The exact same CKR2 relevance verdict and source-owned vetoes still apply. Mandatory lessons cannot be replaced by a suggestion; uncertainty or rejection keeps the host editing lock closed. The receiving AI may reason critically but cannot rewrite Notion, admit CKR6, add a usage receipt, or activate a lesson.

## Actual production host handoff (opt-in, source implemented)

[ProtectedClaudeCodingWorkerHost](../src/agent_os_execution_service/coding_worker_claude_scheduler_host.py)
now accepts a **host-owned** `lesson_challenge_mode` and
`lesson_challenge_review_sink` configuration:

| Mode | Host behavior |
| --- | --- |
| `off` (default) | Assessment continues, but the host does not persist critiques. |
| `request-review` | The owner must install a **durable, private, idempotent review sink**. After the worker outcome is validated but **before** writing its recoverable receipt, the trusted host sends bound challenge proposals to that sink. A failed sink writes **no** worker receipt, preventing the existing Scheduler recovery path from treating the lost critique as settled. |

The receiving agent cannot select a mode or obtain a sink, Notion token, or protected publishing privilege.
A review request is a separate artifact from the text-free worker execution receipt:
never put private lesson guidance, task text, or model-authored proposed replacements in public
CI summaries, public PR comments or provider evidence receipts.

**The concrete durable sink installation is not included in this Draft PR.** A
callback accepting a proposal is not proof that a GitHub issue, CKR7 review or Notion
revision was actually created. The installed sink must prove durable, read-after-write
storage; idempotence is mandatory because an accepted review may be queued
before the subsequent worker-receipt write fails; deduplicate retries on the `repository/issue/packet/lesson/revision` identity,
handle privacy, verify the exact current lesson revision before updating, and expose
a human approval record where policy requires it.

### Existing reviewed edit / publication route

A model challenge is a **question**, not a CKR7 observed-use receipt. Requiring
an `applied` receipt for a lesson the receiving model rejected would create a
dead end. Preserve it in the review queue. When independent evidence justifies
an update, use the already-implemented, exact-lesson-revision CKR7 review or
an ordinary reviewed catalogue update for the existing `LL-n`. Only the
protected GitHub owner-command Notion writer from
[`docs/3305-lessons-learned-write-route.md`](../../../../docs/3305-lessons-learned-write-route.md)
may publish the accepted text. The writer independently checks current revision
and Notion readback; activation stays a separate owner decision. The model may
author **all proposed replacement text** but cannot manufacture owner approval.

**Important:** This currently implements the opportunity to ask for a change
and a typed host-side review handoff when separately installed. It does **not**
yet provide a clickable human approval UI, standing auto-update permission, or a
deployed autonomous Notion editor. Those require a distinct trusted consent grant
and an actual consumer of this review sink.

## Review policy (implemented, default off)

The owner-controlled settings are `AGENT_OS_LESSON_CHALLENGE_MODE`
(`off` default, or `request-review` to stage proposals) and
`AGENT_OS_LESSON_CHALLENGE_POLICY` (`off` default, `ask-owner`, or
`preauthorized` for publication). Reject/revoke decisions are recordable
while publication policy is off. No setting allows a model's challenge
alone to overwrite a record; activation remains separate.

## Qualification

Targeted tests cover successful critique, alternative proposal, unknown/duplicate field rejection, untrusted refs, stale revision, same-session host delivery, and non-bypass of a required lesson. Full hosted CI and receiving-host qualification remain separate and must be reported against the exact commit head. A local/model text proposal is not proof of a live authenticated receiving session.


## Private durable review queue — LL-132 integration (issue #4518, implementation slice)

The trusted host can install `FileTaskRequestJournal.stage_lesson_challenges` as
its `lesson_challenge_review_sink` callback when `lesson_challenge_mode="request-review"`
is explicitly selected by the owner. The existing journal stores events in its
owner-private directory using the same cross-process lock and fsync/atomic-replace
mechanism as other protected host records. No worker credentials or Notion
permissions are added. This source code is **not deployed** and defaults remain off.

The private owner can enumerate `lesson_challenge_page` and reopen each
`read_lesson_challenge` record. An identical retry rereads the complete
immutable challenge and returns `verified-existing` without writing. A conflicting
payload for the same repository, issue, packet, lesson, revision and attempt
fails closed. The host does not accept a queue callback return alone as proof
of publication. These stored proposals are pending review only, not approvals
or CKR7 applied-lesson receipts.

Approval, source reread, writer handoff and independent verification are
implemented in Phase 2 below. **Still required for #4518:** owner
deployment on the trusted host (env, credentials), a designated
test-record canary, and exact-head QA. Do not report live end-to-end
qualification based on this queue.

### Review decision staging (not a publication grant)

The owner-only journal API `decide_lesson_challenge(slot, expected_proposal_sha256,
decision, reviewer)` records an immutable `approved` or `rejected` review
decision with a digest of the exact proposal. It rereads the event, refuses
changed text, wrong digest or a conflicting decision, and verifies replay with
no additional write. **The method does not authenticate its caller**: a
trusted owner-facing adapter must perform that check before invoking it.
Until such an adapter exists, the method must not be exposed to untrusted
requests. This decision is *not* a Notion write grant.

To publish a reviewed edit, the existing #3305 owner-command writer still
requires a separately reviewed, immutable update catalog entry naming the
specific `LL-n`, exact Notion revision, approved properties, and an explicit
owner command. The trusted publisher then uses its existing two readbacks.
No direct runtime update call or auto-approval is enabled by this change.

## Phase 2: protected review / update bridge (#4518, draft code; NOT deployed)

The new protected-host entrypoint is
`scripts.agent_os_notion_lessons_write.challenge_review_runner`.
It reuses the existing `FileTaskRequestJournal`,
`scripts.agent_os_notion_lessons_write.writer.execute`,
`LiveLessonsClient` and `verify_persisted_write`. This is NOT a
second Notion PATCH implementation. It is disabled unless the owner configures
`AGENT_OS_LESSON_CHALLENGE_POLICY=ask-owner` or `preauthorized` and a
private 0700 `AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR` on the trusted
publisher host. No new worker credential, permission or model service is added.

A protected owner reviews an exact private event (the journal's
`lesson_challenge_page` and `read_lesson_challenge` APIs) and its
original/proposed guidance. To approve or reject, the owner posts **on an
ordinary issue** the exact command (placeholders must be replaced using a
privately read event):

```text
/agent-os lesson-review lesson-challenge-<64-hex-slot> <64-hex-proposal-sha256> approved
/agent-os lesson-review lesson-challenge-<64-hex-slot> <64-hex-proposal-sha256> rejected
```

The protected adapter reads this exact comment via canonical GitHub REST,
checks the immutable owner identity and unedited comment, and stores the
decision with readback. It is not a write grant. The owner may revoke with
a new `lesson-review ... revoked` comment, processed by the private host,
or delete/edit the original approval comment. A revoked review cannot be
reapproved in the same immutable slot.

The source-owned reviewer must separately register a **reviewed catalog
update** for the *same* `LL-n`. This first bridge admits only an exact
`What To Do Next Time` replacement equal to the challenge's proposed
guidance; no title, Source Link, activation or counter change can ride along.
Once that entry is reviewed and present in the protected publisher's source,
the owner grants precisely one revision with:

```text
/agent-os lesson-challenge-write lesson-challenge-<64-hex-slot> <64-hex-proposal-sha256> <reviewed-request-id> <LL-n> <exact-source-revision>
```

**This is deliberately NOT** `/agent-os notion-write`. The existing GitHub
Actions `notion-write` job must NOT trigger on it, or two privileged hosts
could attempt the same PATCH. Only the private-host bridge consumes the new
command. It rereads the exact GitHub owner review and write comments before
a write and at the mutation boundary. Both expire after 24 hours, cannot
be silently renewed, and are revocable while still pending. Its owner grant
is bound to the exact challenge digest, catalog request ID, lesson ID and
original revision. `preauthorized` requires a *dormant* lesson
(Status `New`, Surface Before Work false) both before and after updating;
`ask-owner` permits a separately approved update to an active lesson while
the canonical writer still proves activation fields were unchanged.

The protected publisher uses the existing journal lock and atomic fsync to
reserve one PATCH. It calls `writer.execute` at most once, using the
existing `LiveLessonsClient` and the new optional last-moment
`recheck_update_approval` hook. After the writer's immediate GET, it
calls the independent read-only `verify_persisted_write` GET on the exact
page, target, destination, approved values and revision. An ambiguous
provider response, failed readback or lost final journal acknowledgment
leaves the claim `uncertain` and **must never retrigger PATCH**.
A recorded replay makes another independent GET and returns
`verified-existing` only if the approved state remains exact.

The original and approved guidance, source refs, original revision,
destination and approval-comment ID remain in a private owner-only journal
audit; public results contain only finite codes and counts. A challenge
is not a verified-use receipt, never increments Usage Count, and cannot
authorize CKR6 activation.

**No live deployment/canary has occurred.** The GitHub PR is stacked on
Draft #4514. A real canary must use an owner-designated test record and
test-safe publisher credentials, demonstrate one mutation and its two GET
readbacks, verify no second lesson changed, and attach independently audited
exact-head evidence to #4518. Do not move this implementation out of Draft
before those checks and the existing merge protections admit it.

### Installation / enablement (owner deployment, not done by this PR)

Code wiring is installed but inert until the owner configures the trusted
host: `AGENT_OS_LESSON_CHALLENGE_MODE=request-review`,
`AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR=<private 0700 dir>`, and for
publication `AGENT_OS_LESSON_CHALLENGE_POLICY=ask-owner` (or
`preauthorized`) plus the existing Notion read binding / writer credential
in the protected publisher process only. Discovery and owner-comment
dispatch run through the existing autonomous CLI
(`lesson-challenge-list [--limit N --after SLOT]`,
`lesson-challenge-event --event <issue_comment.json>`), each default-off
under the same env gates; no new workflow, service or publisher is added.
Remaining owner steps: set the env on the trusted host, register the
reviewed catalog entry, and run the designated test-record canary.

Claim lifecycle: a proven zero-write refusal (writer receipt
blocked/conflict, `write_attempts=0`) releases the claim for a fresh
grant; an ambiguous outcome keeps the claim permanently and is resolved
only by read-only reconciliation (exact page already carries the approved
text/provenance at a new revision) or recorded replay, never a second
PATCH. Recorded replay needs no fresh 24h grant; first publish does.
The independent readback uses the canonical read adapter, never the
writer object/credential.

**Catalog privacy limit:** publication requires the proposed guidance
verbatim in the public in-repo reviewed catalog, so guidance that must
stay private cannot publish through this bridge until a private reviewed
entry route exists. This PR adds no catalog entry.

### Private host invocation (not an installed service)

The protected owner may create the preview **inside the existing private journal
directory**, with canonical Notion read-only permissions and no mutation token:

```sh
PYTHONPATH=. python -m scripts.agent_os_notion_lessons_write.challenge_review_runner \
  --action inspect --slot "lesson-challenge-<64-hex-slot>" \
  --output "$AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR/owner-preview.json"
```

The private `owner-preview.json` contains the exact current original and proposed
`What To Do Next Time`, lesson identity and revision, source references and the
approval digest. Never upload this preview to a PR or public workflow artifact.

After inspecting the diff and posting the exact `/agent-os lesson-review`
comment as the canonical GitHub owner, the protected host may record its ID:

```sh
PYTHONPATH=. python -m scripts.agent_os_notion_lessons_write.challenge_review_runner \
  --action approve --slot "lesson-challenge-<64-hex-slot>" \
  --owner-comment-id <numeric-comment-id> \
  --output "$AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR/review-outcome.json"
```

For a reviewed catalog update, the protected publisher consumes an independently
validated GitHub `issue_comment` event for the distinct
`lesson-challenge-write` command (not the original `notion-write` workflow):

```sh
PYTHONPATH=. python -m scripts.agent_os_notion_lessons_write.challenge_review_runner \
  --action publish --slot "lesson-challenge-<64-hex-slot>" \
  --owner-event "$PRIVATE_OWNER_EVENT_PATH" \
  --output "$AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR/update-outcome.json"
```

The publisher's protected environment must already supply the canonical
Notion read binding, `NOTION_TOKEN`, `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`,
`GITHUB_EVENT_NAME=issue_comment` and `GITHUB_REF=refs/heads/main`.
Only the credential-bearing protected publisher may run the last command.
The receiving worker must never inherit these variables, files, or the
journal directory. This is a callable host adapter, **not** a deployed timer,
owner UI, GitHub Actions routing change, or live test success.
