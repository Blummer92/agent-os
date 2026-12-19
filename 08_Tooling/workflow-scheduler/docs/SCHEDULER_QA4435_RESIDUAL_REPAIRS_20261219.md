# PR #4435 independent QA residual repairs (F03, F04, F06, F07)

Scope: same-host SQLite Scheduler and the CKR6 dispatch seam. Multi-host
autonomous execution remains prohibited and is not addressed here.

## F04: provider dispatch authorization
- `authorize_coding_worker_provider_dispatch` is one `BEGIN IMMEDIATE`
  transaction. It commits the single provider dispatch decision only while
  the original claim is held, the launch is reserved, the parent workflow row
  exists and is `running`, and the latest approval is `approved`.
- The dispatch seam calls it as the last step before any provider call, on
  both the guided and the plain path.
- A cancel committed before it means zero provider invocations. A cancel
  committed after it is ordered after an authorized launch; the claim stays
  held for reconciliation (LL-45).
- Limit: remote provider I/O cannot join a SQLite transaction, so a stop
  committed after authorization cannot un-start the launch. Owner/head
  revocation on GitHub is an external read and keeps last-read semantics.
- Guidance recording now requires an existing active parent row and must
  precede authorization.

## F03: stranded pre-reservation claims
- `recover_stranded_coding_worker_claim` takes a
  `HolderTerminationAttestation`: task, request, SHA-256 of the exact claim
  token, proven `ContainedTerminationEvidence`, and a review identity.
- Only an `unconfirmed` claim with no dispatch authorization qualifies. It is
  released once into `governance_blocked`, audited in the same transaction,
  never re-dispatched. Unknown payload keys are preserved and listed.
- Both dispatch routes accept a `holder_termination` port. Without a proven
  attestation for this exact claim, the claim stays held.
- Not provided: the protected host's producer that binds a holder's contained
  invocation to its claim token digest. That is a deployment item.

## F07: settlement composition and audit sequences
- Every SQLite-family store, subclasses included, settles only through the
  atomic path. A detached or substituted logger, a replaced transaction or
  audit internal, or a writer that cannot carry the audit is refused before
  the adapter runs. Non-SQLite stores keep the uncertified legacy path.
- Audit events must form one exact supported sequence per target status, so
  duplicates and reorderings are refused before any write.
- The CLI routes a rolled-back settlement that kept its RUNNING claim to
  reconciliation instead of failing the workflow.

## F06: mutation lanes
`scripts/quality_ci/scheduler_4435_writers_mutmut.py` and
`.github/workflows/scheduler-4435-writer-mutmut.yml` mutate the changed
writers with the canonical harness. Survivors are reported, never counted as
killed.
