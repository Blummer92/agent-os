# Independent QA — CKR2 receiving-agent challenge to Notion revision path
Date: 2026-12-29
Repository: `Blummer92/agent-os`
Implementation PR: [#4514](https://github.com/Blummer92/agent-os/pull/4514)
Inspected source (initial): `3f93168fea633a79e2e3f032cde976b44a852a2e`
Remediated source: `c0ad7b4e3d2a4e59007863a9440e5d64aaa22bfd`
QA state: **DONE_WITH_CONCERNS / NOT PRODUCTION QUALIFIED**

## Objective and user journey

One real coding agent should be able to dispute a lesson encountered in its **own authenticated CKR2 session**, have the complaint survive the worker lifetime, and let the owner choose an authorized lesson revision. Neither the dispute nor the worker's assessment can grant Notion writes, circumvent source-owned conditions, override CKR6, or unlock a blocked editing session.

## Verified source path

1. `agent_native_lesson_relevance.py` creates a bound five-candidate packet; existing `submit_agent_lesson_assessment_tool` verifies task/lesson evidence and attaches a bounded `challenge` to one assessment item. It does not substitute a recommended alternative for the verifier's selected lesson.
2. `agent_native_session_adapter.py` independently authenticates the host and re-reads the canonical current source before retaining review-only proposals. `coding_worker_lesson_session.py` exposes them through `session.challenge_proposals`.
3. **Verified gap in original implementation:** `ProtectedClaudeCodingWorkerHost._invoke_native` called `session.verify_stream`, normalized the result and saved its original text-free receipt, but did not consume `session.challenge_proposals` anywhere. No CKR7, durable review queue, or publisher was bound to the receiving host. A model critique could vanish at process exit.
4. Existing `lesson_learning_loop.propose_lesson_refinement` is an authority-false **CKR7** draft from independently verified, observed-use receipt evidence. It cannot be called with a naked model critique or a fabricated usage receipt. `scripts/agent_os_notion_lessons_write` is the **protected, source-owned, exact-revision Notion writer**. Its normal update lane requires a reviewed catalogue update, owner command on an ordinary issue and readback. Both are distinct from the CKR2 read/assessment path.

## Findings and fixes

| Severity | Finding | Evidence | Remediation / status |
| --- | --- | --- | --- |
| **MAJOR** | A valid challenge was not delivered beyond the worker session. | `coding_worker_claude_scheduler_host.py::_invoke_native` lacked a consumer for `session.challenge_proposals`; only the coding result and text-free evidence reached `_receipt_writer`. | `1eb98f1`: added explicit owner-installed `lesson_challenge_review_sink` and `lesson_challenge_mode=off|request-review`. **Follow-up LL-72 contract correction (`0fdfa2c6`):** review handoff now occurs **before** the original worker receipt; a failed configured review sink returns `lesson-review-handoff-unconfirmed` and leaves **no recoverable worker receipt**. Otherwise Scheduler's read-only reconciliation can incorrectly settle a worker whose challenge disappeared. |
| **MAJOR / OPEN** | Owner approval and canonical Notion write are still not connected. | `docs/3305-lessons-learned-write-route.md` requires source-reviewed update, exact revision, separate owner approval, and protected writer. The new callback is not a deployed sink, approval policy or Notion writer. | [#4518](https://github.com/Blummer92/agent-os/issues/4518) owns the real durable queue, user policy, publisher integration and positive Notion canary. Do not claim agent editing works already. |
| **MAJOR** | A contested required lesson may deny the editing session but still warrant human review. | CKR2 `required-agent-lesson-not-relevant` correctly leaves the edit lock closed; the host's blocked-session path previously discarded the critique. | Added review handoff on both admitted and refused sessions without altering selected lesson IDs or editing guards. |
| **NOTE / PRIVACY** | Model-authored challenge text may contain private lesson or task content. | Private `concern` and `proposed_guidance` fields are intentionally omitted from canonical worker receipt. | The injected review sink must be private, durable, idempotent and owner-controlled. Never serialize this text into public Actions logs or a PR comment by default. |
| **MINOR** | Invalid owner-mode values should fail before invoking non-string policy comparison. | Constructor guard was overly permissive in evaluation order. | `c0ad7b4`: type-first `lesson_challenge_mode` validation. |

## Focused regression code added

`tests/test_coding_worker_claude_scheduler_host.py` now includes:
- missing review sink is refused for `request-review`;
- review sink present with mode `off` is refused;
- unauthorized mode `automatic-notion-write` is refused;
- a model challenge from a verified hosted session is forwarded to the owner sink on **both admitted and required-lesson-refused** paths;
- private sink failure is reported as unconfirmed **before** a worker receipt can be written; asserting this prevents a false successful reconciliation.

Existing `tests/test_agent_native_lesson_relevance.py`, `test_ckr2_agent_native_mcp.py`, and `test_coding_worker_lesson_session.py` cover schema errors, stale revisions, forbidden authority keys, source-bound refs and fail-closed editing.

**Important qualification:** The follow-up regression `bad6c482` also checks queue-before-receipt ordering, no durable receipt on sink failure, and handling of empty/no-challenge and later receipt-write-failure controls. These are source-level tests **added to the Draft implementation**, not evidence of a green hosted execution. At inspection, the exact-head [CKR2 Agent Native Contract QA](https://github.com/Blummer92/agent-os/actions/runs/52434133901) was queued for an earlier head. A new head requires its own passing test and mutation results. No local authenticated Claude/Notion integration was available here. Do not mix results across SHAs.

## Architecture decision

Favor **owner-configured review-only handoff to the existing CKR7/CKR5/protected writer** over a second direct Notion credential inside the worker. The agent may **draft every proposed replacement**. Trusted owner-controlled policy decides whether review is required or whether a narrow, already approved grant allows publication. No model-supplied permission field, public comment, syntactic receipt URL, or caller-provided "approved" flag can grant that authority.

This change does **not** implement the complete user-facing approval setting or automatic editing. The new owner sink is a port, not yet a production configuration or deployed durable queue. [#4518](https://github.com/Blummer92/agent-os/issues/4518) is the remaining concrete integration.

## Lesson created and independently read back

[LL-145 — A lesson challenge must reach durable review, not end with the worker session](https://app.notion.com/p/4457ac783131818899bad507a9dac990) was created in the canonical Lessons Learned Notion database with status New, Surface Before Work false, Usage Count 0. It is a direct owner-requested Notion entry, not a CKR5 governed publisher result and not activated.

## Merge verdict

**KEEP DRAFT.** The corrected host forwarding path needs exact-head tests, trusted sink deployment, owner-setting design review, independent CKR6 qualification and an end-to-end Notion update canary. Neither the source patch nor the Notion QA lesson establishes the real-agent publication loop.
