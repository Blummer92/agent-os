# CKR6 issue #4254 — direct autonomy under one owner authorization

**Status (2026-12-07): the source-level lifecycle is connected end to end and
proven only in an isolated local simulation of GitHub. It is NOT deployed or
hosted-qualified. PR #4255 stays a Draft.** This change does not alter branch
protection, rulesets, credentials, the canonical CKR6 engine, the Validation
Gate / authoritative aggregate workflow, or merge/closure authority.

## Responsibility owners (one each)

| Responsibility | Owner |
| --- | --- |
| Original engineering authority | `execution_authorization_source` — an owner-authored `agent-os-execution-authorization/v1` record on the linked issue, read by the existing `HostGitHubReadTransport` |
| Owner record → CKR6 intake | `ckr6_production/owner_authorization.OwnerAuthorizedIntake` (issues nothing; checks the owner record on every read) |
| Protected grant copy, tombstones, accepted-head cursor | `ProtectedApprovalState` (host-private SQLite) |
| Head detection | `autonomous_wake.receive_pr_webhook` (optional) and `Ckr6AutonomyService.reconcile` (provider poll) |
| Durable per-head work, retry, supersession, restart | `DurableHeadDispatcher` |
| CKR6 evaluation | `autonomous_producer.produce_direct_head` → canonical `ckr6_github_bridge.classify_envelope/execute_envelope` (no second engine, no comment) |
| Producer evidence | GitHub Actions run of `.github/workflows/agent-os-ckr6-autonomous-producer.yml` on `main` + its `ckr6-direct-receipt` artifact |
| Independent exact-head verification | `autonomous_run_evidence` + `autonomous_aggregate` |
| GitHub I/O | `GitHubRestTransport` (single seam; reads, run/artifact, commit status, workflow dispatch) |
| Composition | `ckr6_production/autonomous_service.Ckr6AutonomyService`, CLI `autonomous_cli` |

## Lifecycle

1. **One original authorization.** The trusted host builds a
   `ScopedTaskApproval` proposal (PR, refs, base, first head, issue digest,
   exact-file scope, ≤7-day window). `autonomous_cli owner-record` renders the
   matching record; the **repository owner posts it once** on the linked
   issue. Its `authorized_candidate_packet_id` is the scope digest, its
   `authorized_operation` is `ckr6-pr-task-approval`, and its
   `authorization_id` becomes the proposal's `decision_id`.
2. `autonomous_cli register` installs the sealed approval only if
   `reacquire_execution_authorization` returns CURRENT for exactly that
   digest/plan/first head/window. Non-owner, wider-scope or missing records
   are refused. Every later protected read repeats the check, so an owner
   revocation record (`execution_authorized=false`), supersession, expiry or
   unavailable source deactivates the approval.
3. `autonomous_cli reconcile` (host timer; a signed webhook may also wake it)
   reads the **live** PR head, enqueues it (forward-only, rewind/divergence
   refused, older heads superseded) and dispatches the producer workflow with
   only `pr_number`.
4. The producer workflow (trusted self-hosted runner, `main` only) runs
   `autonomous_cli produce`: claims the produce stage, rebinds grant, criteria,
   scope and head before and after the canonical CKR6 call, stores the signed
   receipt (bound to `GITHUB_RUN_ID`) and uploads exactly those bytes. It holds
   no status credential.
5. The next `reconcile` claims the publish stage, fetches the run and its
   artifact from GitHub (token never forwarded to artifact storage), requires a
   completed successful `workflow_dispatch` run of that workflow on `main`,
   verifies the receipt MAC/head/result digests, re-verifies live grant and
   head, publishes `pending`, reads it back (status creator must be the
   configured writer), CASes the cursor, publishes and re-reads `success`.
6. A new head repeats 3–5 with no owner action. Failed producer runs discard
   the receipt and request a new run; in-progress runs and provider errors
   retry with bounded backoff; expired leases are reclaimed after a crash.

## Remaining external blockers (hosted autonomy is NOT claimed)

1. **Authoritative aggregate integration** — `agent-os/ckr6-direct-aggregate`
   is not consumed by the Validation Gate. `agent-os-validation.yml` and
   `scripts/agent_os_aggregate_gate.py` are CI-authority paths
   (`scripts/agent_os_trusted_status_publisher.AUTHORITY_PATHS`) and need an
   independently governed change; requiring the context needs a separately
   approved ruleset change.
2. **Trusted runner** — runner group restricted to this workflow at
   `refs/heads/main`, label `agent-os-ckr6-trusted`, with the protected state
   volume (`AGENT_OS_CKR6_STATE_DIR`), 0600 key files and the installed
   runtime. A workflow edited on another branch must not reach this runner.
3. **Host process** — scheduled `reconcile` (e.g. every 5 minutes) with
   `AGENT_OS_CKR6_AUTONOMY=enabled`, a read/dispatch credential
   (`actions:write`) and a separate `statuses:write` credential plus its
   login; optional webhook endpoint (no HTTP server ships here).
4. **Key custody** — generation/rotation of the approval and receipt keys.
   The receipt key is symmetric (producer and aggregate share it); aggregate
   independence rests on the provider run/artifact check.
5. **Revocation after success** — an existing `success` status is not
   withdrawn when the owner revokes or the issue changes; the consumer must
   recheck at decision time or an invalidation job must be added.
6. **Whole-volume rollback** of the protected store is not detected; the
   owner record still governs every read, but tombstones/cursor could roll back.
7. **Hosted A→B qualification** — not run. Requires approval, real run IDs,
   artifact digests, status IDs and exact SHAs.

## Local evidence (simulation, not hosted proof)

`tests/test_ckr6_autonomous_e2e.py` drives the production modules over an
in-memory GitHub REST double: one owner record → head A → automatic CKR6 →
head B → automatic CKR6 → independently re-verified B, with zero additional
owner comments, plus revocation, missing/non-owner/wider records, supersession,
stale prior-head receipts, rewind, divergence, out-of-scope heads, failed and
in-progress runs, tampered artifacts, `pull_request_target` runs, foreign
status writers, crash after success and restart from disk.
`tests/test_ckr6_autonomous_cli.py` covers the kill switch, key-file trust and
credential separation.

## Rollback

Leave `AGENT_OS_CKR6_AUTONOMY` unset (every runtime command exits 3) and do not
register the runner. Existing manual CKR6 and mutation/aggregate gates are
untouched. Never clear protected revocation tombstones or reset the cursor.
