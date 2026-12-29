# Governed lesson activation: first implementation boundary

This change adds an opt-in read-only verifier to the existing independent write observer. It does not change Notion publication or authorization. Existing callers still verify a persisted or unchanged write in their existing modes. Catalog serialization, dormant creation, and protected fields are unchanged.

## Existing and added paths

| Boundary | Source | State |
| --- | --- | --- |
| Evidence-to-candidate | lesson_learning_loop.capture_lesson_candidate → normalize_learning_outcome → evaluate_coding_failure → project_lesson_to_notion | Existing proposal path; production outcome-to-candidate connector not established here |
| Reviewed publication | auto_publish.select_request → publish_reviewed_create → writer._execute_entry | Existing governed catalog entry and dormant create; no new publisher |
| Independent page witness | verify_live_write.verify_persisted_write | Existing binding, exact page GET, expected ID and revision, and catalog-property checks |
| Active readback and case selection | verify_persisted_write(active_source_id=...) → qualify_active_readback → normalize_lesson_row → select_coding_knowledge | Opt-in; skips synthetic activation inputs, requires actual New/true, no discovery or delivery claim |
| Future task retrieval | existing CKR11 discovery → CKR2 → Coder | Wider automatic task-start path not wired or proven by this change |

## What a trusted caller must supply

A caller supplies the reviewed request ID and verified canonical source ID from protected configuration, not a Notion URL from PR code. Use the canonical read-only reader and an authentic persisted receipt for the exact observed revision. Do not edit a publication receipt to make it match a later PATCH. The future activation writer needs its own durable receipt with the canonical page ID, lesson ID, and readback revision bound to the activation attempt. Without that integration, the new entry point is only an independent observer.

The observation checks actual readback properties and the existing, independently authored positive and hard-negative cases for the exact catalog request. A successful case check is not evidence of full-catalog discovery, later Coder delivery, use, or write causality. Unknown cases, a dormant or archived page, changed revision, changed content, and wrong binding all fail closed.

## Standing authority still required

Current `00_Governance/write-authorization-policy.md` excludes automated row mutation and governed-field edits from the standing routine lane. `catalog.PROTECTED_FIELDS` protects both activation fields. Keep those protections and keep the new verifier read-only.

Before enabling any separate unattended activation lane, approve a content-bound policy revision naming:
- The exact verified canonical Lessons Learned source ID and exact trusted workflow identity/revision. Only the canonical integration in protected execution holds credentials; PR and Coder jobs are read-only.
- The finite page-bound operation: only set `Surface Before Work?` from false to true, and only when the already-persisted current status is `New`. No automated Status change, arbitrary target, archive, narrative edit, or generic transport use.
- An authenticated current engineering assignment and source/run evidence, current match to the protected publication receipt, no duplicate/conflict, approved current schema, and independent CKR11 normalization plus reviewed CKR2 positive and negative scenarios.
- A default-off kill switch and revocable policy binding checked before any mutation. Keep a durable intent keyed to source, page, lesson, receipt and expected revision; reconcile ambiguous responses by fresh reads. Changed revision or ambiguous outcome is blocked, not retried blindly.
- Independent readback of exact persisted and activation state and canonical discovery/selection from a later authorized task. A separately authorized disable operation may uncheck the exact affected item; it must not archive or rewrite other lessons.

No live schema or destination was independently verified in this run. The effective setting remains off; no external writes, credentials, or deployment configuration changed. Production outcome intake, automatic catalog qualification, activation mutation, durable recovery across Notion calls, and cross-task discovery and use remain incomplete. Do not use this partial implementation as publication or rollout approval.

## Runtime integration added in this revision

`ProductionCkr6Service.host(read_verified_learning_outcome=...)` composes a
protected reader with the existing private journal's durable learning slot.
`TrustedCoderHost.run` wakes the intake after admitted work returns or raises,
using only trusted session metadata, never the return value or exception. The
intake rechecks the independently authenticated outcome, binds it to the exact
assignment/repository/issue/PR/head, and runs the
existing CKR5 proposal machinery. The stage key is stable per authenticated
event and assignment. Independent hosts/processes share the journal lock. The
journal refuses conflicting replay and re-syncs an identical entry following
an uncertain local commit. The protected outcome reader is still not composed
in a deployed environment. The provider's ordinary CI completion result
contains no independently attributed root-cause or corrective-action evidence.

After a protected catalog create and a successful independent **dormant**
readback, `auto_publish.main` now prepares an activation intent bound to the
catalog digest and source/page/lesson/revision. It emits only a finite blocked
disposition; the private intent does not leave this process. No receipt or
model assertion grants a write. Before connecting a durable protected activation
consumer, obtain the standing policy above and verify its trusted identity and
the canonical source binding. Also establish a revision-safe provider contract:
the documented Notion page update provides no conditional-revision parameter.
A final GET followed by an unconditional PATCH cannot fence concurrent manual
or integration edits. Keep actual mutation disabled until that consistency
requirement is met or the owner explicitly approves an enforceable alternative.

The proposed one-time decision and blocked hosted acceptance are tracked in
[#4269](https://github.com/Blummer92/agent-os/issues/4269). A failed task may
wake the reader, but failure itself supplies no evidence. Staging requires a
separately authenticated outcome. Never pass worker output or exceptions to
the trusted source or treat the stable stage key as proof of persistence.

A staged record is advisory, never writer admission. No deployed protected
consumer for staged learning has been verified. The journal does not
claim exactly-once Notion effects, source authentication, or rollback protection
for a restored host volume. A later verified QA result needs its own protected
wake or reconciliation; the host does not rerun engineering work to find it.

## Manual activation and its witness

The owner activates a lesson by ticking `Surface Before Work?` in Notion. Nothing
here does it for them. A ticked box alone does not show which text it activated,
so lesson readers can require an exact witness.

1. Install the owner's activations file, for example
   `/etc/agent-os/lesson-activations.json`. It must be a regular file owned by
   root or by the reading user, and neither it nor its folder may be writable by
   group or others:

   ```json
   {"schema": "agent-os/lesson-activations/v1",
    "publisher_user_id": "<Notion user ID of the publisher's integration>",
    "managed_since": "<UTC time before its first automatic lesson>",
    "active": []}
   ```

2. Set `AGENT_OS_LESSON_ACTIVATIONS_FILE` to its absolute path for **every**
   process that reads lessons: the CKR6 host, the producer and the GitHub routes.
   A process without this setting has no barrier.
3. After ticking the box, run this as the publisher's user and append the printed
   record to `active`:

   ```sh
   python -m scripts.agent_os_notion_lessons_write.activation_witness <event key>
   ```

   It checks the publisher's receipt, the reviewed text, the later revision, `New`
   and ticked, and the reviewed positive and hard-negative cases. It only reads,
   and it cannot tell who ticked the box.

Until its witness is present, a managed lesson is read as dormant on every route:
not selected, not deliverable, but still seen by duplicate review. The same holds
after any edit. Remove the record to withdraw a lesson at once, then untick the
box. If the file is configured but missing, unsafe or malformed, every lesson
read fails and coding stays blocked.

"Managed" means created by `publisher_user_id`, whenever it was created:
`managed_since` records when the owner installed the barrier, but a
publisher-created lesson from before that date still needs its witness, so a
mis-set date cannot exempt unwitnessed lessons. Give the automatic publisher
its own Notion integration: a reviewed-catalog lesson created by the same one
would be held too, and has no witness command. A witness whose fields are
malformed (event key, source, digests, timestamps) makes the whole records
file unreadable, and every lesson read fails until it is fixed; a well-formed
witness observed before the activation it claims to witness simply does not
admit its lesson.
