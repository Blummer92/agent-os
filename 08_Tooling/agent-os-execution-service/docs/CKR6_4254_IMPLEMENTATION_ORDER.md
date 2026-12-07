# Agent OS CKR6: architecture and implementation order

Source: PR #4255, reviewed at `314ae6d743da82766a0a0a1fe7bbdbf9a87ffbe0` on 2026-12-07.

This is a **proposed target architecture**, not a claim that hosted integration has been deployed or tested.

## Current path

1. The existing owner-authored `/agent-os ckr6` request produces a bot result.
2. The existing mutation gate independently validates that request and result against the PR head. It is green at the reviewed head after the corrected request.
3. PR #4255 adds a verified `ScopedTaskApproval` contract and read-side `bind_current_task_head` function. Its publication/reader adapters are supplied by callers and have not been established as deployed.
4. The optional `pull_request_target` hosted observer reads and plans; it does not issue a request, run CKR6, or publish a status.
5. Existing aggregate validation has not been shown to consume the new exact-head grant or hosted CKR6 producer output.

## Required dependency order (do not reorder)

### Phase 0 - Baseline and security contracts
- Pin live base/head, gather all acceptance criteria and enumerate actual consumers and current branch protection.
- Define the trusted original intake record, scope, issue digest and issuer; do not use PR comments or events as new grants.
- Specify whether the boundary is manual-only until the trusted producer is installed; preserve fail-closed defaults.

### Phase 1 - Protected approval publication and revocation
- Implement/identify trusted authoritative intake + protected durable active-record storage.
- Require atomic registration/revocation with durable revocation provenance; absence/uncertain loss is not treated as permission.
- Verify no untrusted PR checkout, issue, worker, or GitHub event can select the reader, overwrite active records, access signing keys, or restore a revoked grant.
- Test restart, concurrent register/revoke, storage rollback and unavailable-source behavior.

### Phase 2 - Exact-head progression control
- Keep original first-head ancestry and complete changed-file checks.
- Add a trusted last-accepted-head cursor or a demonstrably enforced equivalent no-rewind policy.
- Bind identity, revocation generation, scope, current head, latest accepted head, and publication to one atomic decision; reject rewind, sibling branch, stale or conflicting concurrent results.
- Test A to B, rewind B to A, divergent sibling B to C, out-of-scope files, issue/base/head changes, revocation between check and publish, and replay after restart.

### Phase 3 - Trusted automatic CKR6 producer
- Wake on each in-scope current PR head using trusted default-branch code and read-only candidate evidence.
- Verify original grant and current scope before evaluating. Reuse the existing CKR6 engine rather than creating a second evaluator.
- Prevent privileged execution of untrusted head code, default-token comments that self-trigger another workflow, and duplicate/old-head publication.
- Missing credentials, intake, grant, trusted adapter, lesson evidence or current head must produce an explicit blocked outcome, not success.

### Phase 4 - Independent aggregate consumption
- Integrate the existing authoritative aggregate with separately authenticated current-head producer evidence.
- The aggregate must independently re-read live PR identity, current scope, revocation and exact result head. A pass for A never satisfies B.
- Distinguish *verified nonmaterial/not-needed* from missing retrieval or incomplete evaluation.
- No CKR6 result authorizes merges, code writes, deployment or issue closure.

### Phase 5 - Independent verification and rollout
- Run focused actual-package unit and integration tests, mutation tests and fault injection at each phase.
- Obtain separate approval for a hosted test PR. Demonstrate A auto-evaluated, B auto-evaluated without owner commands, stale A ignored and aggregate consuming B; retain URLs, SHAs, signed evidence and negative cases.
- Audit owner-only controls and branch protection; only enable a mandatory status check after hosted qualification and separate authorization.
- Keep parent issue #4254 open until all acceptance criteria have verified evidence.

## LikeC4 views
- `current`: present manual route and read-only planning observer.
- `target`: all proposed trust boundaries and integration consumers.
- `two_heads`: the expected chronological A-to-B sequence.

The LikeC4 DSL is written for interactive rendering, but has not been compiler-validated in this environment.