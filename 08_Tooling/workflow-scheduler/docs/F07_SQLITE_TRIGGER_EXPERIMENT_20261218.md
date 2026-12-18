# F-07 alternative trial: SQLite trigger vs repository-owned transaction

**EXPERIMENT ONLY — no production trigger, migration, or change to Scheduler execution.**
Branch is stacked on Draft PR #4430 (existing F-07 atomic completion implementation).
Do not merge the experiment or activate the Scheduler.

## Objective

Test whether an SQLite `AFTER UPDATE OF status` trigger could replace the
special-case Python completion-audit event write while retaining the v1 audit
envelope, one-use original claim fencing, rollback safety, and legacy schemas.

The trigger SQL lives ONLY in `tests/test_scheduler_f07_trigger_experiment.py`.
Tests install it in temporary SQLite files; the production repository never
creates, migrates or enables this trigger.

## Side-by-side design

| Property | Existing PR #4430 transaction | Trigger candidate |
| --- | --- | --- |
| One atomic task + audit commit | Yes, application inserts both before commit | Yes, SQLite INSERT runs within UPDATE statement |
| Preserves existing v1 AuditEvent format | Yes, Python encoder | Yes, but duplicates JSON envelope encoding in SQL |
| Wrong-token CAS | Existing repository check | Existing repository check still required |
| Avoid duplicate audit | Yes | **No, unless Python completion-audit insert is removed** |
| Audit failure rolls back task state | Yes | Statement rolls back, but **current repository leaves transaction open** when trigger raises inside UPDATE |
| Covers other completion writers | Only canonical success executor path | Only specific transition/claim-release shape; other writers can bypass |
| Migrations and audit compatibility | No new trigger required | Must install/migrate trigger and reconcile Python and SQL event timestamps |
| Need new infra | No | No |

## Acceptance and interpretation

Positive trial: a claimed transition to COMPLETED without passing
`completion_audit` emits one compatible durable v1 audit record and releases
the claim exactly once; wrong token cannot settle; an audit insert failure
rolls back the SQL statement.

Negative findings are expressed as **strict expected failures (XFAIL)**:
1. Existing source does not catch and roll back an audit trigger exception
   thrown during the UPDATE itself. This is a real connection hygiene gap if
   deployed as-is, even though the statement itself aborts.
2. Existing Executor still supplies a manual completion_audit, so installing
   the trigger alone creates TWO task_completed audit rows. A source change
   to remove the manual insert and adjust logger semantics is mandatory.

This is a representative functional experiment, **not** full semantic,
performance or mutation equivalence. A production replacement would need
new source, a migration and rollback strategy, concurrency and edge-case
tests, and independent QA. It does NOT solve F01-F06, F08 or cross-host state.

**Recommendation pending tests:** Retain the existing single-transaction
F07 fix unless a properly gated trigger prototype proves less total code and
complexity without losing audit ownership and exact-head evidence.
