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
- A holder that was a systemd service is attested with
  `ServiceInvocationTerminationEvidence` (unit, state, no main process, its
  cgroup) instead. Both evidence types only support the deciding check: the
  cgroup bound when the claim was taken is gone from the kernel.
- `quarantine_unreceipted_coding_worker_claim` covers the state this section
  excludes: a `dispatch_reserved` claim whose holder terminated and whose
  output store holds no receipt. The provider may have run, so the claim ends
  once in `governance_blocked` as `provider-outcome-unknown`, with one audit
  row. It is never launched again, settled or published.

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

## Independent QA of PR #4424 (2026-12-19), applied at the stack tip

The owner supplied an independent QA package for donor PR #4424 at
`f9f55b84` (verdict BLOCK). As that report recommends, #4424 is not repaired
on its own; each finding was re-run here, at the composed stack tip, with the
report's own probes (copied out of the package, run against disposable
SQLite stores only).

| Finding | At 8e65c285 | Now |
|---|---|---|
| F-01/F-02 lock failure persists staged writes (C4, C5a, C5b) | fixed by #4428/#4433 | fixed |
| F-03 crash after claim strands work (D1, D2) | recovery behind holder-termination attestation | unchanged |
| F-03 release leaves an unclaimable RUNNING task (D3) | reproduced for ordinary claims | fixed: release returns RUNNING to PENDING; external coding-worker claims still never release generically (use abort or attested recovery) |
| F-04 cancel/pause then reserve or guidance (E1, E2, E5) | fixed | fixed |
| F-04 workflow row deleted, then reserve (E4) | reserve allowed | fixed: reservation requires an existing active parent, like guidance |
| F-07 executor completion without audit (F3) | fixed | fixed |
| N-1 recovery readback dead when idempotency key differs from request ID (B2, B3) | readback refuses | fixed by owner policy: the two IDs must match (see below) |
| N-2 unrelated Foo/foo column pair disables protected writers (A4) | fail closed | unchanged by policy; documented at the helper |
| N-3 helper accepts a None token (A5a) | fixed | fixed, regression test added |
| X1 claim + cancel + holder lost | attested recovery exists | regression test added |
| H4 no autonomous trigger, H5 multi-host duplicate claim | open | out of scope here: owner architecture items; multi-host stays prohibited |
| B8, E3, F5, H3, C8 | characterizations | unchanged |

N-1 was settled by the owner on 2026-12-19: a coding-worker task's
request ID must equal its idempotency key. Registration (create_task and
create_workflow_with_tasks) refuses a mismatched task, so nothing is
committed. Launch reservation also refuses a row registered before the rule,
so such a row can never hold a launch that its recovery readback cannot
read. The readback stays strict, as the Muse residual test requires. A
legacy mismatched row can still leave its prelaunch claim through the
token-bound abort, settlement or attested recovery, which bind the payload
request ID.

Launch reservation now requires the parent workflow row to exist and be
draft, pending or running. Tests that reserved standalone coding-worker
tasks now register a running parent plan first.

## Writer mutation lanes: survivors at dc1aa91a closed (2026-12-19)

The hosted scheduler-4435-writers lanes at dc1aa91a reported 179 positive
and 90 negative survivors. Every survivor diff was replayed locally onto a
disposable copy of the repository module against its lane's tests (not
mutmut, which stays CI-only). After this change each replayed survivor is
killed, or its code no longer exists.

- `tests/test_scheduler_4435_writer_survivors.py` (57 tests, in both lanes)
  pins one defect at a time on an otherwise valid held claim, the exact
  abort payload and audit row, unbindable and empty IDs, update_task's
  stale-write, field, approval-provenance and audit paths, and that every
  protected writer sends canonical SQL (keywords upper case, identifiers
  lower case). The 151 case-only survivors run identically in SQLite; the
  canonical-SQL check is what distinguishes them.
- Duplicate Python checks that the same transaction's conditional SQL
  already enforces were removed, because no input can tell them apart from
  the SQL: the request-ID comparison in guidance recording, dispatch
  authorization and the prelaunch abort, and the redundant token type check
  in attested recovery. The SQL still refuses a wrong request ID; tests
  prove it.
- The abort and recovery audit rows take their workflow ID from the same
  locked task row inside `_insert_event` (identical value), instead of
  passing a copy of it.
- Guidance recording reads the payload through `_exact_sqlite_fields`, like
  the other protected writers, instead of case-insensitive row lookup.
- update_task reads `_require_running_workflow` once, so its SQL fence and
  its approval-provenance write cannot disagree.
- The dispatch digest uses `str.encode()` (UTF-8 by default).
