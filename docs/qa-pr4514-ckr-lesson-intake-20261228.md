# PR #4514 — CKR5 lesson intake and duplicate reconciliation

Status: **review candidates only**. Source implementation PR [#4514](https://github.com/Blummer92/agent-os/pull/4514) is Draft. Review-intake issue: [#4516](https://github.com/Blummer92/agent-os/issues/4516).

## Provenance

- Independent QA record: [PR #4514 QA comment](https://github.com/Blummer92/agent-os/pull/4514#issuecomment-8170891882).
- The ten observations: [PR #4514 engineering lessons](https://github.com/Blummer92/agent-os/pull/4514#issuecomment-8170897701).
- Originally audited commit: `d43f965d9db93f824f1edf1fb20f2aee74a4b224`.
- Fixes reviewed for intake: `3e860a18c110a7f2ab591b5cebfe79a2635cda32`. No production qualification is implied.
- CI mutation/reuse campaign: [QA PR #4515](https://github.com/Blummer92/agent-os/pull/4515) (separate and not a CKR5 admission).
- Existing Notion [Lessons Learned](https://app.notion.com/p/ae3b10bd00e24bf1ad25860fc56bd6a5) inventory was queried before creating candidates; 139 records at reconciliation.

## Ten-source-findings disposition ledger

| Source | Intake disposition | Canonical target | Confidence / next action |
| --- | --- | --- | --- |
| L1 — Optional reviewer blocks retirement | `STAGED_REVIEW` | `qa4514-optional-review-retirement-20261228` | Exact QA N1 reproduction and repair. Verify with next-assignment negative control. |
| L2 — Forged PR regression evidence | `STAGED_REVIEW` | `qa4514-pr-evidence-provenance-20261228` | Exact QA F2 reproduction and safe-off. Do not claim trusted proof-to-publish is working. |
| L3 — Reviewer identity aliases | `STAGED_REVIEW` | `qa4514-reviewer-identity-alias-20261228` | Exact QA F7 reproduction and repair; verify model identities under negative aliases. |
| L4 — Same-session assessment before edits | `REUSE_EXISTING` | [LL-93](https://app.notion.com/p/3f17ac78313181c5ba2ff2c98de26ed4), [LL-117](https://app.notion.com/p/4297ac78313181efa096f7ae7c017a14) | Real host qualification still blocked. Do not create another similar generic lesson. |
| L5 — Activation on every lesson-serving route | `REUSE_EXISTING` | [LL-117](https://app.notion.com/p/4297ac78313181efa096f7ae7c017a14) | A17 live proof outstanding; no activation writes. |
| L6 — Missing repair wiring is not deny | `STAGED_REVIEW` | `qa4514-repair-explicit-disabled-gate-20261228` | Explicit deny commit, but no live Slice 4 execution/lock. |
| L7 — Exact-head baseline environment parity | `REUSE_EXISTING` | [LL-76](https://app.notion.com/p/3d67ac7831318172a24cf1c79ddf8417), [LL-84](https://app.notion.com/p/3d77ac78313181469e43dcea75e8a586) | Baseline-vs-head comparator and imported package identity needed. |
| L8 — Mutation kills need assertion proof | `REUSE_EXISTING` | [LL-139](https://app.notion.com/p/4397ac783131814d86b0c858fed31bf0), [LL-113](https://app.notion.com/p/4287ac7831318160b8eec375087d0222) | Preserve individual mutation results, no-op controls and raw JUnit. |
| L9 — Reuse behavior before new components | `REUSE_EXISTING` | [LL-15](https://app.notion.com/p/3c57ac78313181baa3ecdc52e5ed1c6e), [LL-43](https://app.notion.com/p/3c67ac78313181c1aa28ccf24d3f14ac) | A similarity score is not semantic equivalence. |
| L10 — CKR6 sufficient vs selection effect | `REUSE_EXISTING` | [LL-94](https://app.notion.com/p/41c7ac783131811ca51ac9cafb81339e), [LL-98](https://app.notion.com/p/4247ac78313181329deae5ff1bc9f1a8) | Separate verifier compliance from downstream coding success. |

This is a **source intake disposition ledger**, not the live Notion database's Status/Usage Count ledger. No Notion record has been created, updated, assigned an `LL-n`, or activated by this intake. `REUSE_EXISTING` means reference or potential later refinement — **not** a claim that the finding was applied with a verified usage receipt.

## Reviewed catalogue boundaries

- Four distinct proposed create records are in the existing `scripts/agent_os_notion_lessons_write/catalog.py`, with stable request IDs, narrative, guardrail, classification, source and supporting cases.
- Their `target_lesson_id` is `None`. IDs are assigned by canonical Notion creation and subsequent independent readback, not preselected.
- `Status`, `Surface Before Work?`, `Usage Count`, `Recurrence Count` and all other protected fields remain outside reviewed entries.
- Do not use `mcp__Notion__notion_create_pages` as a substitute for the repository's protected writer; a generic connector can bypass CKR5/GitHub authorization.
- The owner-command writer in `scripts/agent_os_notion_lessons_write/admission.py` accepts only a fresh owner `/agent-os notion-write REQUEST_ID` comment on an **ordinary issue**, after source catalog changes are reviewed and present in trusted main, with independently checked source, exact manifest and policy.
- The separate automatic protected publisher is **default off**, unqualified on a production host, and cannot be enabled by a PR comment or a ChatGPT connector.
- A freshly created Notion lesson must remain dormant until separately admitted activation; successful creation alone does not prove later selection or use.

## Remaining authorization / execution checklist

1. Review the four distinct candidates and negative-path tests; reconcile each against full current Notion semantics before accepting novelty.
2. Obtain required code-review and governance admission; do not merge a Draft intake PR on chat approval alone.
3. After the source is on trusted main and current, post the precise request ID on an ordinary issue from the owner identity via the existing manual writer route. Never issue an owner-command on a PR conversation.
4. Capture the exact hosted write result and independent Notion readback of `LL-n`, page ID and revision; failures remain blocked/unconfirmed, with no blind retry.
5. Explicitly qualify and authorize activation separately, if wanted. No state promotion through this intake.
