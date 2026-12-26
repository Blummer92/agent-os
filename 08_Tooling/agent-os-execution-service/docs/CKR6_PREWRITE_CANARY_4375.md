# CKR6 #4375 — prewrite host-admission canary (inert fixture)

Part of [issue #4375](https://github.com/Blummer92/agent-os/issues/4375).

This documentation-only fixture establishes an exact pull-request head for testing the existing CKR6 prewrite admission workflow and the downstream protected Scheduler dispatch boundary. No model call, source read, lesson use, coding behavior, production deployment or writing authority is asserted by the existence of this file or PR.

## Test sequence

1. Create a Draft PR from an exact current `main` head, preserving the non-closing `Part of #4375` link.
2. Request CKR6 `issue-start` on the PR conversation for the exact 40-hex head; record the owner-authored request ID and body digest. Reuse the existing owner-authenticated GitHub/Notion producer.
3. Wait for the exact-head result and production producer verification. Any missing, stale or ambiguous evidence must stop.
4. Submit one `/agent-os begin-coding` selector that binds current PR head, issue number, owner CKR6 request ID and SHA-256 of its full comment text.
5. Inspect the actual prewrite verdict, the protected Scheduler dispatch job, whether a trusted Coder session and provider receiving receipt exist, and code/test evidence. Distinguish skip, deny, admission and actual work.
6. Record any blocker and keep Draft. A real behavioral test requires separate private source consumption and independently verified Coder/model execution.

## Boundaries

- Do not merge, activate flags, alter secrets, or change workflows and code under this fixture.
- CKR6 selected LL-103 for #4375, but its private guidance has not been independently consumed by the Coder host.
- No task, model or provider receipt can be synthesized from this file.
- If a protected host is unavailable, report the skipped dispatch as a real blocker, not as a successful Coder run.
