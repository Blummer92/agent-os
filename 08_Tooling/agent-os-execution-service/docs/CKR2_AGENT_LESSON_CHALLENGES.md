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

On verified submission, the host returns `lesson_challenges` with the bound repository, issue, source head, attempt, packet, lesson ID, revision, cited fields and model-authored critique. Every result declares `review_required: true`, `notion_write_authorized: false`, and `activation_authorized: false`. The authenticated receiving session retains the same review-only proposals in memory for a future operator workflow.

**Critique is not selection or execution authority.** The exact same CKR2 relevance verdict and source-owned vetoes still apply. Mandatory lessons cannot be replaced by a suggestion; uncertainty or rejection keeps the host editing lock closed. The receiving AI may reason critically but cannot rewrite Notion, admit CKR6, add a usage receipt, or activate a lesson.

## Future review policy (not implemented yet)

A later **owner-controlled** setting may determine what happens with a valid proposal:
- `feedback_off`: no approval or publication; optionally suppress display/capture.
- `ask_human`: show source lesson revision, evidence, proposed change and relevant comparison for explicit approval.
- `reviewed_submission`: create a pending CKR7/CKR5 reviewed draft for the established source-owned publication workflow.

These are design options, **not currently live settings**. No option should allow a model's challenge alone to overwrite a record. Any approved writer must recheck that the Notion revision remains current, verify independent provenance/approval, and keep activation separate. A future user-initiated challenge should reuse this same bounded proposal and review path rather than create a competing writer.

## Qualification

Targeted tests cover successful critique, alternative proposal, unknown/duplicate field rejection, untrusted refs, stale revision, same-session host delivery, and non-bypass of a required lesson. Full hosted CI and receiving-host qualification remain separate and must be reported against the exact commit head. A local/model text proposal is not proof of a live authenticated receiving session.
