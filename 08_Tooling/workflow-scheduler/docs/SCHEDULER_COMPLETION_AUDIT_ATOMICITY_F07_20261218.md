# F-07 — atomic normal completion and audit (Draft)
Only the canonical SQLiteRepository with the matching standard AuditLogger
uses the same guarded transaction for ordinary successful completion and
the exact task_completed audit event. A failure to write that audit rolls
back both completion and release of the original claim. Other repository
types and other completion paths require further qualification.

This is source/hosted-QA only, not shared GitHub Actions durable state.
No live provider, publication, cloud infrastructure or Scheduler activation.
The existing guarded terminal settlement in settle_unconfirmed_execution
already writes its audit in one transaction; this PR targets the separate
ordinary Executor._complete path.

PR #4424, PR #4428 and PR #4429 also edit SQLiteRepository. Exclusive
integration and broad regression/mutation review are required before merge.
