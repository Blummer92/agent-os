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

## Future review policy (not implemented yet)

A later **owner-controlled** setting may determine what happens with a valid proposal:
- `feedback_off`: no approval or publication; optionally suppress display/capture.
- `ask_human`: show source lesson revision, evidence, proposed change and relevant comparison for explicit approval.
- `reviewed_submission`: create a pending CKR7/CKR5 reviewed draft for the established source-owned publication workflow.

These are design options, **not currently live settings**. No option should allow a model's challenge alone to overwrite a record. Any approved writer must recheck that the Notion revision remains current, verify independent provenance/approval, and keep activation separate. A future user-initiated challenge should reuse this same bounded proposal and review path rather than create a competing writer.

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

**Still required for #4518:** source-owned owner approval/rejection with
revision-bound, revocable scope; authenticated canonical Notion source reread;
handoff to the existing #3305 protected update writer and independent exact-page
post-write verification; test-record canary and exact-head QA. Do not enable
automatic edits or report live end-to-end qualification based on this queue.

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
