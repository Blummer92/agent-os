# Scheduler safety consolidation — qualification candidate

**Repository:** Blummer92/agent-os  
**Scope:** F01–F07 Scheduler hardening plus simulated-production execution boundary.  
**State:** DRAFT / HOLD. This is not merge approval, production activation, distributed claim qualification, or a CKR6 admission grant.

## Provenance and write ownership

- **Frozen input baseline (read-only):** main `93a6f1bee313e42d9a20cea9e52c0f0c8566e947`.
- **Primary integrated source:** PR #4435 at `c66a01ae9d5bc6e370580c472fa82006c7811435`, which already contains the stacked work from PRs #4431, #4433 and #4434, plus upstream F01–F07 donor repairs.
- **Muse residual candidate:** PR #4436 at `5efc0b63a6d1e5534b15c4abd1c563de03018b02`. Do **not** replay its older Executor subclass blanket rejection: PR #4435 has newer subclass-composition qualification and tests. Its missing-parent guidance and duplicate audit-sequence cases are already present at the pinned #4435 head. Retain #4436's independent evidence for QA, not as an unconditional source overwrite.
- **Additional separate safety scope:** PR #4272 at `ea81ef8503742430d7090972ac35097d6dd9df14` (NoopAdapter/CLI/Executor/claim protection against production-mode simulation), adapted to the pinned #4435 source. The dedicated `test_production_simulation_boundary.py` and updated Executor contract cover it.
- **Intentionally excluded:** experimental SQLite trigger from PR #4432. Its own comparison favored the existing application-level atomic transaction.
- All source PRs remain unchanged; none is automatically superseded or closed. This candidate is the **sole designated integration write target**, but a PR comment cannot technically lock source branches or establish exclusive control of other agents. Reconfirm live heads and coordinate before anyone resumes edits.

## Acceptance / non-regression requirements

1. Exact-head hosted Scheduler tests (including the test-only simulator/production scope tests) must pass. Preserve workflow/task state, audit and held-claim semantics on all refusals.
2. Re-run the existing positive and negative **real mutmut** writer lanes against this branch and bind each artifact to its exact head. Report raw survivors; no silent equivalence waiver.
3. Independently run adversarial QA: lock contention and rollback; original claim and request binding; prelaunch crash; paused/cancelled/missing-parent workflow; final dispatch cancellation race; subclass and mismatched logger; audit insertion failures; retry/failure/governance/approval settlement; stale heads and owner grants; failed provider/ambiguous outcome; direct and reopened NoopAdapter simulation.
4. Run CKR6 mutation/admission and broader regression gates. No synthetic, ownerless or stale-head evidence may count as production authorization.
5. Prove no loss of source test cases, no unreviewed behavior changes or duplicate helpers/workflows before retiring any prior validation.
6. Compare new findings against the prior pinned QA reports. Keep distinct `source-defined`, `hosted-CI observed` and `runtime cross-host verified` labels.

## Known open blockers — do not represent as fixed

- **F03:** authenticated original holder-liveness/termination proof and abnormal payload recovery;
- **F04:** cancellation between last local authorization and provider I/O;
- **F06:** 59 historical raw mutants (392 generated / 333 killed), pending independent equivalence adjudication and exact-candidate mutation evidence;
- **F07:** alternate stores and other non-Executor settlement paths not certified atomic;
- **F08:** authentic CKR6 exact-head producer admission and prior gate failure;
- shared, durable, cross-run/cross-host single-winner claim, crash reconciliation and original-claim recovery not runtime verified.

## Workflow cleanup policy

Retain focused QA and mutmut workflows in this first consolidation candidate **until** their required checks and evidence artifacts are mapped to replacement jobs. After validation, remove truly duplicate workflows in a follow-up commit only when no required check or independent coverage is lost. No production dispatch or secrets are introduced by this PR.
