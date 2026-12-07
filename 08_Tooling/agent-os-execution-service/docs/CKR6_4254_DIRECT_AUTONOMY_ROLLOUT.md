# CKR6 issue #4254 — direct autonomy producer, independent evidence and durable recovery

**Status (2026-12-07): implementation candidate, not a deployed/qualified hosted
lifecycle. PR #4255 stays draft.** This source package does not change GitHub
Actions permissions, branch protections, default-branch workflow, credentials,
the existing canonical CKR6 engine, or merge/closure authorization.

## Source-level call chain

1. An **authenticated trusted host** calls `autonomous_wake.receive_pr_webhook`
   after verifying the GitHub `X-Hub-Signature-256` HMAC; or invokes the
   bounded `reconcile_known_assignments` sweep using an authoritative intake
   registry. Both paths independently read the actual current PR SHA; event
   fields never authorize the task or select a head. They only enqueue work.
2. `autonomous_dispatch.DurableHeadDispatcher` atomically stores one attempt
   per repository/PR/head, supersedes stale work, prevents divergent or
   rewound heads, and fences stale workers by a lease generation. It persists
   signed result bytes before proceeding to publication. The queue and
   approval database MUST live on protected shared durable storage, not
   ephemeral GitHub runners. Missing stores fail closed.
3. `TrustedCoderHost.run_ckr6_direct_head_once` invokes
   `autonomous_runner.run_once` through a trusted host owner identity.
   `autonomous_producer.produce_direct_head` independently rebinds the
   original active approval, current issue criteria, changed paths and
   latest-accepted-head cursor before **directly calling the existing**
   `ckr6_github_bridge.classify_envelope` and `execute_envelope`.
   This direct path posts **no** `/agent-os ckr6` comment, waits for no bot
   postback and creates **no second CKR6 engine**. The old comment bridge
   remains a separate compatibility path.
4. Only completed `sufficient` or `not-needed` evaluations with canonical
   false authority flags produce a `DirectCkr6Receipt`. A distinct 32-byte
   producer-evidence key authenticates the exact full SHA, issue digest,
   approval decision, result digest and **provider-issued numeric run ID**.
   The receipt does not authorize work, status publication, merge or closure.
5. A **separate completed producer workflow run**, from trusted default-branch
   code, must expose an independently fetched GitHub run record and signed
   canonical receipt artifact. `autonomous_run_evidence.verify_producer_run_artifact`
   verifies the provider-owned run ID, known workflow path, main branch,
   completion, attached artifact MAC and candidate head/result digests.
   Merely asserting the GitHub Actions bot identity, returning a claim from the
   producer, or copying an event payload is insufficient.
6. `autonomous_aggregate.verify_aggregate_receipt` independently rereads
   the run manifest, current PR/issue/scope/revocation and original grant.
   `reconcile_aggregate_status` requires an **independently authenticated
   existing authoritative status publisher** to publish a non-passing
   `pending` status, confirm the exact head/context/receipt digest, CAS the
   latest-accepted head under protected revocation lock, and only then publish
   and confirm `success`. On retry, a confirmed success is not downgraded.
   The aggregate integration must consume these CKR6 receipts; this module is
   an adapter, **not a replacement aggregate engine or authority source**.
7. The durable queue marks completion only after a final independent status
   readback and protected cursor confirmation. Network failures can retry with
   bounded backoff. A restart reclaims expired leases; missing original
   authority, malformed receipts, diverged branches, missing producer artifacts
   and uncertain proof are STOP, not success.

## Missing deployment dependencies (hard blockers)

- Original engineering intake must be **authoritatively authenticated,
  revocable and current**, with an independent anti-rollback witness for
  deleted or restored approval-state volumes.
- No approved webhook server, original-assignment registry adapter, periodic
  host reconciliation schedule, protected persistent shared queue, producer
  signing-key service, or source-run registry is deployed by this PR.
- No configured `.github/workflows/agent-os-ckr6-autonomous-producer.yml`
  currently produces the trusted receipt artifact. The run verifier will
  therefore **fail closed** against unqualified hosted traffic.
- The GitHub workflow-run API alone does not contain candidate SHA or result
  digest. The trusted artifact reader must independently verify the artifact
  belongs to the specific run, including artifact ownership, pagination,
  source ref, and digest before returning the verified projection.
- GitHub status publication and SQLite cursor CAS are NOT one distributed
  transaction. A crash after `success` but before the dispatcher receipt
  finalizes can be retried idempotently only for the **same** signed digest.
  After external revocation or issue-criteria edits, a trusted invalidation
  workflow must promptly publish a failing status and the existing
  authoritative merge consumer must recheck original approval state at
  decision time. This revocation notification/invalidation route is NOT yet
  deployed.
- The `pull_request_target` observer remains read-only and intentionally
  lacks access to original approval/signing keys. Do not copy such secrets to
  a PR checkout or grant owner-comment credentials to the default token.

## Acceptance experiments — independently witnessed

- Real original engineering grant registered exactly once; full issue digest,
  paths, expiry, and revocation state are documented and independently read.
- Commit A produces a **direct canonical** CKR6 result automatically, with a
  provider-owned trusted run ID and independently fetched signed artifact.
  Existing authoritative aggregate accepts only A and publishes A status.
- Commit B is pushed with NO owner `/agent-os ckr6` command or manual
  reapproval; a distinct provider-run artifact proves B, the aggregate
  consumes B and the protected cursor advances A -> B. A never stands in for B.
- Negative tests: missing original grant; revoked before/after evaluation;
  divergent/reversed SHA; issue digest and scope drift; corrupted/missing
  signed artifact; wrong run/workflow; duplicate/unordered events; crash
  between pending/CAS/success; status acknowledgement loss; queue restart
  and lease fencing; delayed/superseded worker; whole-volume restore.
- Verify independently in an **approved hosted test environment**, pinned to
  exact current head and default-branch source. Attach workflow IDs, artifact
  digests, immutable status IDs, exact Git SHAs and test logs. Run full
  installed-package and existing aggregate tests before enabling any required
  gate or merging the PR.

## New source tests

- `tests/test_ckr6_autonomous_cycle.py` — 18 local direct producer,
  aggregate, SHA, queue, retry and restart scenarios.
- `tests/test_ckr6_autonomous_run_evidence.py` — 8 exact-run/artifact
  authentication scenarios.
- `tests/test_ckr6_autonomous_wake.py` — 10 signed webhook, replay,
  registry, lost-event and protected enqueue scenarios.

These **36 test definitions are committed, not a claim of 34 passing tests**.
No hosted A/B, deployed producer, independent aggregate or automatic
revocation invalidation has been demonstrated by local source changes.

## Rollback and operations

Fail closed by leaving the automatic host dispatcher disabled. Existing manual
CKR6 and mutation/aggregate gates remain untouched. Roll back only the
candidate Python modules and associated opt-in calls if independent QA fails;
never clear protected revocation tombstones or reset the accepted-head cursor.
All privileged deployment/ruleset changes require separate approval.
