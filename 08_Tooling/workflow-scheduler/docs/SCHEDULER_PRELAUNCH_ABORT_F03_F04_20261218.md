# Scheduler F-03/F-04 — prelaunch claim and cancelled-workflow fencing

Draft, based on main; source-only, no deployment or autonomous activation.

Reservation UPDATE now refuses a workflow whose persisted status is stopped,
cancelled, paused, failed, completed or governance-blocked. The original
Scheduler transaction holds BEGIN IMMEDIATE across read and write.

An explicit `abort_unlaunched_coding_worker_claim` method can terminally
block and audit a *still-unconfirmed, never-reserved* coding worker claim.
It requires the original opaque claim token and matching persisted task/request
identity. Protected caller authorization, independently verified owner grant,
assignment and exact PR head are external gates and **not supplied by this PR**.
There is no automatic release on lease timeout. A reserved/ambiguous result is
never released or redispatched.

Tests: stopped parent, wrong token/request, one-use terminal audit, preserved
claim if audit writing fails, and refusal after dispatch_reserved.

Overlapping sqlite_repository.py with PRs #4424 and #4428 must be reconciled
in one exclusive integration/merge window. Cross-run GitHub Actions state and
real provider receipt remain unverified.
