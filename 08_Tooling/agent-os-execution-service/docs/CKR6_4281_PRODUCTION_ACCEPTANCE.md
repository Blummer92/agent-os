# PR #4281 production acceptance — actual remaining controls

Status: **DRAFT / HOLD**. This record distinguishes source-only improvements
from deployed guarantees; it is not an authorization grant.

## One authoritative chain

GitHub owner request -> canonical CKR6 issue-start result -> independently
verified producer/comment -> bounded prewrite receipt -> existing Scheduler
Executor -> one durable SQLite task claim -> existing claim-bound worker adapter
-> qualified provider -> independent result/workspace verification -> protected
scoped Git publisher -> branch readback.

An `admitted` prewrite receipt never means `write_authorized`. The default
Scheduler CLI uses `NoopAdapter`; it does not provide coding execution.
`require_claim_bound_worker` constructs an adapter but does not acquire a
durable task claim, execute the adapter or grant publication rights.

## Deployment blockers (independent acceptance requirements)

1. **Default-branch ingress not deployed.** The read-only
   `.github/workflows/agent-os-ckr6-prewrite.yml` is candidate-only.
   GitHub `issue_comment` events load workflow definitions from the
   default branch. Do not bypass the required exact-head CKR6 landing gate to
   put this workflow on main. A separately authorized disposable sandbox
   repository may be used to qualify the flow before production deployment.

2. **No qualified GitHub Actions coding provider or Scheduler dispatch.**
   The existing adapter's `invoke` and `verify` are trusted injected
   ports; they are not provider implementations. Do not substitute a shell
   callback, mock or `NoopAdapter` and claim autonomous coding.

3. **No runner-independent protected Scheduler store.** SQLite claim and
   reservation code exists; ephemeral runner-local SQLite does not establish
   cross-run durability. Production must supply a protected persistent
   store, demonstrate concurrent contention and crash reconciliation, and
   prevent a second launch under an uncertain outcome.

4. **No protected code-publication authority.** Reuse the existing
   `scripts/agent_os_github_git_objects` atomic branch-update
   implementation, but only from a separately credentialed trusted
   publisher that rechecks original authorization, exact head, allowed
   paths, expected ref SHA, immutable claim and revocation. The provider
   process must not receive the publisher's GitHub write credential.
   Native ChatGPT GitHub MCP direct writes remain independent of this
   workflow: they require separate credential/capability restrictions.
   A successful landing check alone cannot stop a direct source write.

5. **Failed-repair re-entry remains a separate authorization phase.**
   The existing `activate_agent_os_failed_repair` and
   `evaluate_failed_repair_admission` require the exact failed attempt.
   PR #4281's `issue-start` selector/result cannot establish
   `failed-repair` admission. The guarded worker composition therefore
   refuses `CodingWorkerOperation.REPAIR` until the protected retry
   evidence and currentness checks are connected. This is a fail-closed
   guard, **not** completion of retry execution. A different semantic
   operation following a failed attempt also requires a host-owned attempt
   state check; the worker operation name is not an authority source.

6. **Governance state and deployment rights.** Issue #2425 is a production
   acceptance and integration concern. Reopening it to `open` while the
   `status:blocked` label remains avoids marking unverified acceptance
   completed. Production branch protection, credentials and workflow
   activation require an authorized owner action and subsequent readback.

## Required independent evidence

In a separately authorized disposable repo or sandbox, demonstrate:

- No CKR6 result -> zero provider launch and zero source/push writes.
- Valid, current issue-start result -> exactly one Scheduler claim and
  one provider launch; provider lacks publish credential.
- A scoped publisher checks a fresh authoritative grant after the worker
  has produced a harmless patch and performs exactly one non-force
  branch-only canary update.
- Revoked result or changed head between completion and publication ->
  no remote mutation.
- A second process after a simulated lost acknowledgment cannot reserve
  or launch the same claimed request.
- One actual failed repair -> no new repair hypothesis/worker edit until
  the canonical attempt-specific CKR6 retry re-entry is verified.
- Live GitHub Actions producer run, artifact and server-created comment ID
  are independently read and match the task and head.
- Exact-head hosted pytest, mutation replay, landing gate and final
  authoritative aggregate are all evaluated on the final commit.

Passing 341 offline/hosted regression tests on an older head proves only the
scoped test suite. **Do not merge or declare automatic coding enforcement
until live protected execution and first-write evidence are verified.**
