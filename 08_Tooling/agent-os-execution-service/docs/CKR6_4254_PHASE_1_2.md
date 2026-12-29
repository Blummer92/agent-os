# CKR6 #4254 / PR #4255 — phases 1–2: protected state and monotonic head

Status: **candidate adapter, not installed or deployed in the hosted producer.**
This PR remains a non-closing implementation slice. Use the accompanying
[`CKR6_4254_ARCHITECTURE.c4`](CKR6_4254_ARCHITECTURE.c4) and
[`CKR6_4254_ARCHITECTURE.drawio`](CKR6_4254_ARCHITECTURE.drawio) as the
architectural reference. Never confuse CKR6 `not-needed` with authorization
for mutation, merge, deployment or issue closure.

## Trust boundaries

`ProtectedApprovalState` is instantiated **only by a trusted host** with a
private storage path and `original_is_active(record)` backed by the current,
authenticated engineering-intake decision. The callback MUST validate the
complete original decision and scope, not event data or the existence of a
signed record, and must return exact `True` only for the current active intake.
It MUST independently distinguish a revoked original decision from a missing
or unavailable intake service. An exception causes a STOP. Production must
provide a crash-safe private storage volume, protected backup/restore policy,
restricted file ownership and a separate anti-rollback witness if a whole
volume snapshot can be restored. No worker, PR code or default-token workflow
may choose the path, callback, signing key or publisher.

An explicit trusted initialization calls `bootstrap()` exactly once on a
private 0700 directory. The SQLite database is created as 0600; missing or
corrupt stores **must never be silently recreated by a reader**. WAL mode,
`FULL` synchronous commits, private connections and `BEGIN IMMEDIATE` writers
provide local transactional durability on a trusted volume. Cross-machine
writers require the same authoritative database/service, not local runner
copies. Do not deploy this adapter to ephemeral Actions runner disks.

## Phase 1 — registration and revocation

- `Ckr6AutonomyService.register` is the one registration entry. It calls
  `store.publish_active` after `OwnerAuthorizedIntake` confirms the owner's
  current record for the original scope and first approved PR head.
- The store checks independent intake eligibility before publication and
  again inside a write transaction. Byte-identical re-registration is
  idempotent; conflicting grant replacement is refused.
- `revoke` creates a durable, permanent tombstone, even before installation.
  A replayed grant cannot restore the same repository/PR approval.
- `read_active` fetches current state on every call and refuses integrity,
  permissions, directory or original-intake failures. It returns no record
  for absent or revoked grants. The original binder's second read remains
  mandatory.
- **Limitation:** a SQL transaction and an external intake store cannot be
  jointly atomic without a shared transactional protocol. An independent
  intake-state fence is therefore still required at verdict publication.

## Phase 2 — accepted-head progression and publication

- `bind_current_head` delegates scope, issue digest, SHA and ancestry checks to
  the existing `bind_current_task_head`, with an additional read of the
  trusted last-accepted-head cursor; missing/failed history checks STOP.
- The trusted consumer calls `require_progression` for the current head before
  accepting the CKR6 result, using the canonical GitHub SHA comparison API.
- After independent current-head scope, grant/revocation, result producer,
  materiality, evidence sufficiency and published status readback, the
  authoritative consumer may call `record_published_head`. It rechecks the
  callback proofs and uses a SQL compare-and-swap of record and prior cursor.
  A concurrent revocation or cursor advance cannot be overwritten.
- An old result cannot advance the cursor or authorize a new PR head. A new
  result must independently bind the exact head; publication callbacks are
  **trusted verifiers**, never caller assertions. Missing callbacks or false
  proofs STOP. This adapter does not publish GitHub checks or run CKR6.
- No source here provides an independent proof that status publication and
  cursor update are one distributed atomic action. If status succeeds but CAS
  fails, the consumer must reject/supersede the stale status. Until the hosted
  consumer implements that rule, do not count this slice as deployed.

## Qualification

Offline test suite: `pytest -q tests/test_ckr6_protected_state.py`. Covers
missing grants, durable tombstones, replay, lost store, corrupt records,
permission checks, revoked original intake, rewind, divergent child, restart,
concurrency, failed publication and duplicate delivery. Tests are local and
must be independently rerun at exact new head. Additional production tests
must exercise actual GitHub binding and hosted A/B with one authenticated grant.

Rollback: do not register the trusted adapter / remove its calls and revert
these files. **Do not erase the protected store to clear a revoked decision.**
The manual CKR6 bridge and branch protection are unchanged by this slice.