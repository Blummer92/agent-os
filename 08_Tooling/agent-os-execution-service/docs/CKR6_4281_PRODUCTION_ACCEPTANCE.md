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

## Implemented integration patch

- `ckr6_scheduler_dispatch.run_admitted_coding_stage` requires the exact
  admitted receipt, an already-created owner-approved Production task, an
  existing private on-disk SQLite store, and a verified host-supplied provider.
  It independently reruns CKR6 before Scheduler dispatch and at the actual
  provider invocation, reusing the canonical Executor's atomic claim and
  crash-safe reservation. No `NoopAdapter` or direct worker call is used.
- `ckr6_scoped_publisher.publish_scoped_result` is a separate host-only
  publication entrypoint, requiring a completed claim, verified worker
  result, fresh CKR6 and independently read current owner publication grant.
  It reuses `scripts.agent_os_github_git_objects.atomic_commit` for exact
  changed-file scope, non-force branch update and readback.
- These entrypoints require trusted, already-provisioned ports: they do not
  create a coding model/provider, Git token, protected storage mount, or
  production Actions host or provider. A guarded self-hosted Actions job
  now exists on the candidate PR, disabled until the administrator configures
  the protected runner, host module, environment and enabled repository
  variable. The host MUST keep the worker credential-free and
  supply the publisher's Git token only to the separate publisher process.
  An in-memory SQLite connection fails the store check; the deployment must
  ALSO prove that an accepted on-disk path survives independent Actions runs.
- Source-level adversarial tests cover denied/revoked CKR6, owner approval,
  Scheduler claim persistence, uncertain launches, blocked publishers and
  authorization recheck across planning; these are not a live provider trial.


## Diagram-linked independent hardening (2026-12-09)

The uploaded six-view LikeC4 audit uncovered two previously under-tested
publishing controls. They are patched in the existing publisher rather
than creating a second Git writer:

- Publication requires the protected host to reread exact
  `(path, Git mode, file bytes)` from an independently verified immutable
  workspace snapshot, not worker-reported paths or caller-proposed blob IDs.
  The publisher independently calculates the canonical Git blob SHA from
  `blob <size>\\0<bytes>` and rejects a changed SHA or executable mode
  before any Git transport access. The host must protect that workspace
  snapshot from worker races; a callback alone is not proof of isolation.
- The canonical two-phase Git writer is wrapped in an authorization-aware
  transport. Current CKR6, PR head and independent publication grant are
  re-evaluated before `create_tree`, `create_commit` and `update_ref`.
  The actual branch update must use
  `PyGithubGitObjectTransport.update_ref_cas`, which calls GitHub's
  GraphQL `updateRefs` with TWO atomic conditions: the feature branch
  must equal its expected previous OID, and the separately protected
  authorization ref `refs/heads/agent-os/ckr6-grants/<SHA256(request_id)>`
  must still equal the independently read owner-grant OID. The second
  update is a no-op on the authorization ref, but a revocation that
  advances this ref before the server transaction prevents the code ref
  update. Missing CAS, missing grant OID, stale ref or ambiguous GraphQL
  outcome fails closed. There is NO REST fast-forward fallback.
  Host deployment must ensure that all revocation paths update this
  *protected* authorization ref, with no unauthorized actor able to
  replace, reset or delete it. Source tests verify the two-ref shape,
  missing grant and simulated concurrent revocation. These are not live
  authenticated GitHub service tests.
- The positive test drives the real `prepare_atomic_commit_from_blobs`
  and `execute_atomic_commit_from_blobs` through a deterministic
  in-memory Git-object transport. This is proof of source composition,
  not a live authenticated remote branch write.
- GitHub-hosted exact-head QA for these changes:
  [run 48387246617](https://github.com/Blummer92/agent-os/actions/runs/48387246617)
  (359 passed on commit `84c509b6b0a2f99fe55d97267670cdd1b7c0a54d`).

**Deployment still open:**
- Default-branch producer run-attestation artifact upload and prewrite
  issue-comment workflow activation must land through normal protection.
- A real non-Claude coding provider, protected independent write-token
  publisher and cross-run durable Scheduler store must be provisioned and
  executed with denied/admitted/revoked real-coding/first-write tests.
- Protected-main currently requires `agent-os/authoritative-aggregate`,
  not the separate CKR6 mutation-boundary check; its fail-closed
  relationship must be independently established or the CKR6 check made
  required by an authorized administrator.
- Exact-head CKR6 gate and actual lesson evidence must succeed; no
  `insufficient` or stale-head result can be treated as admission.

## Deployment blockers (independent acceptance requirements)

1. **Default-branch ingress not deployed.** The read-only
   `.github/workflows/agent-os-ckr6-prewrite.yml` is candidate-only.
   GitHub `issue_comment` events load workflow definitions from the
   default branch. Do not bypass the required exact-head CKR6 landing gate to
   put this workflow on main. A separately authorized disposable sandbox
   repository may be used to qualify the flow before production deployment.

2. **No qualified GitHub Actions coding provider or deployed Scheduler host.**
   A guarded existing-Executor composition now exists in source. Its `invoke`
   and `verify` are trusted injected ports, not provider implementations;
   the protected production host has not been configured. Do not substitute
   a shell callback, mock or `NoopAdapter` and claim autonomous coding.

3. **No runner-independent protected Scheduler store.** SQLite claim and
   reservation code exists; ephemeral runner-local SQLite does not establish
   cross-run durability. Production must supply a protected persistent
   store, demonstrate concurrent contention and crash reconciliation, and
   prevent a second launch under an uncertain outcome.

4. **Protected publication composition exists but deployment is missing.**
   `ckr6_scoped_publisher` now reuses
   `scripts/agent_os_github_git_objects.atomic_commit`, but it must be
   invoked only from a separately credentialed trusted host. The host must
   independently read current publisher authorization and enforce token
   separation from the coding provider; source-level callbacks alone do
   not establish credential isolation or a deployed publisher. The provider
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

6. **Governance and deployment rights.** Issue #2425 is open with
   `status:blocked`. The owner activated main ruleset 19123362;
   independent GitHub readback confirmed `enforcement=active`, with the
   authoritative aggregate required and `main.protected=true`.
   This prevents bypassing protected-main landing; it does **not** restrict
   direct GitHub MCP feature-branch writes or grant production worker
   credentials. Workflow activation and credential provisioning remain
   separate decisions.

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

The new Scheduler/publisher integration test suite reported **353 passed** in
hosted exact-head QA at `705db3139ce052aa9e01e381beb90062e5a9bdb3`;
this is scoped source evidence, not a deployed provider or first-write proof. **Do not merge or declare automatic coding enforcement
until live protected execution and first-write evidence are verified.**
