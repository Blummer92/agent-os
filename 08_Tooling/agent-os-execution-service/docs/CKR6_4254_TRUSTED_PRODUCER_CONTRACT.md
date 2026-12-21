# CKR6 #4254 — trusted per-head producer contract

> **Superseded.** The host-side evaluator described here
> (`TrustedCoderHost.evaluate_authorized_pr_head` and
> `authorized_head_lifecycle`) never had a production caller and has been
> removed. `Ckr6AutonomyService` owns per-head admission: `produce_direct_head`
> seals a signed receipt, an independent aggregate verifies it, and
> `verify_coding_head` rechecks the grant and head before coding. See
> [CKR6_4254_DIRECT_AUTONOMY_ROLLOUT.md](CKR6_4254_DIRECT_AUTONOMY_ROLLOUT.md).
> The rest of this page is kept as history.

**Status: implementation candidate; not deployed, not a passing aggregate, and not a completed #4254.**

## Implemented source path

`TrustedCoderHost.evaluate_authorized_pr_head(...)` delegates to
`ckr6_production.authorized_head_lifecycle.evaluate_authorized_head`.

1. Trusted host supplies original `TrustedTaskMetadata`, current `ProtectedApprovalState`, the protected approval key, and a SHA from a validated event. PR fields are wake-up signals, never authority.
2. Read current PR identity and invoke the existing `ProtectedApprovalState.bind_current_head`. It reuses the original exact-file/criteria/ancestry verifier and adds the latest-accepted-head progression rule.
3. Call the **existing** `TrustedCoderHost.refresh_pr_request`: its owner-authenticated token, durable journal, GitHub result readback, and the original CKR6 GitHub bridge are reused; no second CKR6 engine is added. The new code never posts a request directly.
4. Require a consumed issue-start result with matching request identity, repository, issue, and operation.
5. Independently re-read the full bounded issue and PR comment pages, the first Actions observation of this SHA, and the current PR through `ckr6_mutation_gate.evaluate_mutation_boundary`. Only admitted `sufficient` or `not-needed` results are eligible; infrastructure fallbacks are explicitly refused.
6. Re-read the current head, original approval/scope/criteria and protected cursor again. A changed grant or head fails closed.
7. Return immutable `VerifiedHeadLearning` **data only**. It cannot publish or certify a merge, code change, deployment, or task completion.

## What is still missing (no implicit fallback)

- **Trusted automatic caller:** The installed `pull_request_target` workflow is deliberately read-only and uses the GitHub default token. It MUST NOT obtain the owner's comment credential or the private approval signing key. A separately deployed trusted Agent OS host must receive authenticated PR wake-ups, resolve the *original* grant from its own registry, and call the new host method. This caller has not been installed or observed running.
- **Original-intake provenance:** A private SQLite record and HMAC do not themselves authenticate the underlying grant or prevent whole-volume rollback. A trusted independent intake-state and anti-rollback source are required.
- **Producer identity:** The current bridge verifies the `github-actions[bot]` account on a result comment, not the exact workflow/run that produced it. An independent aggregate must verify trusted producer run identity and exact-head output, not trust the returned `VerifiedHeadLearning` or a free-form PR comment alone.
- **Independent status consumer:** The existing authoritative aggregate is not yet wired to a separately verified producer receipt, current grant and live SHA. There is no new `checks:write` workflow or status publisher in this slice.
- **Remote status/CAS split:** GitHub status publication and `ProtectedApprovalState.record_published_head` cannot be one SQLite transaction. The hosted consumer must reconcile uncertain writes, CAS conflicts, superseded heads and revocation, never leave an old-head success as current, and never report unknown as success.
- **Durable event queue and restart:** The existing owner-comment journal handles uncertain CKR6 request writes. A separate durable head-attempt queue, retry bound and current-head supersession policy are still needed for unattended lifecycle operation.

## Qualification

- `test_ckr6_authorized_head_integration.py` contains simulated GitHub host/real-gate A/B, pre-POST revocation, and stale event cases.
- `test_ckr6_authorized_head_contract.py` contains nine fail-closed contract tests, including remote read interruption, mid-flight scope drift, fallback refusal and supersession.
- These are source tests; current-head hosted Actions and the complete installed-package test suite must be run independently. No default-branch deployment, permissions/ruleset changes, or real two-commit hosted demonstration are part of this PR change.

## Required acceptance on an explicitly authorized test environment

Authenticate and bind original grant once. Observe commit A; verify CKR6 automatically evaluated A and that the independent aggregate publishes only A. Observe B without any intervening owner command; verify a *different* owner-authenticated request and producer result and aggregate status for B. Introduce revocation, competing heads, restart, lost acknowledgements and status/CAS split. Retain exact SHAs, workflow IDs, check-run IDs, source digests, timestamps, store version and independently reviewed evidence. Do not enable a required status or merge PR #4255 until this passes.
