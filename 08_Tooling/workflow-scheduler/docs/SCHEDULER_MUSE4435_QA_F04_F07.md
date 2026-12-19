# Muse PR4435 independent QA residuals — isolated follow-on

Evidence source: owner-uploaded pr4435-scheduler-qa-evidence-20261218.zip
SHA-256: 419024cfcce691c19594b629cd241e66fab843c1cc526449e0b5f4f1a41af0d6
Original exact pinned head: 17cc5ae59db3dd12e23499938f88361fb40b8876
Muse: 26/28 independent probes passed; two reproduced residual defects.

Repairs: F04 SQL guidance authorization now requires the workflow row to
exist and be active; F07 rejects duplicate event types within one atomic
settlement; Executor rejects SQLiteRepository subclasses in constructor,
and mismatched canonical audit components, before any provider I/O.

Risk: Existing tests may use subclasses as instrumentation. Preserve test
expectations for unrelated behavior wherever possible, but never silently
allow non-atomic settlement; review any failures independently.

Remaining HOLD: F03 holder-liveness attestation and abnormal payload,
F04 final-check/provider time-of-check race, F06 raw 59 mutants and owner
equivalence acceptance, F07 alternate stores/non-Executor state changes,
F08 CKR6 authentic producer admission, and multi-host shared atomic claims.

No merge, production activation, CI waiver or cloud infrastructure.
