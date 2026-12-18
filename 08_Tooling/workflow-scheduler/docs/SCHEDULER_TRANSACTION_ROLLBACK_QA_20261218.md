# Scheduler transaction rollback F01 F02

Draft repair based on main. No new Scheduler, no production dispatch.

Claude's independent review of PR #4424 reported failed SQLite writes
leaving transactions open and potentially committing unlaunched claims later.
The existing SQLiteRepository now begins an immediate transaction and
guarantees rollback across eight legacy writer entrypoints.

Hosted tests must prove failed lock acquisitions leave no open transaction
and an unrelated later write cannot commit an earlier refused claim.
This is same-host SQLite safety only, NOT cross-GitHub-run durability.
Multi-host use remains blocked and needs separately qualified GitHub-native
one-winner claims and recovery.

This branch intentionally does not edit PR #4424 source, PR #4420,
PR #4419, live credentials, production runs or Google Cloud.
Reconcile conflicting sqlite_repository.py changes in an exclusive merge window.
