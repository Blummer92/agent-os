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
