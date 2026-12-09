# GitHub Actions first: Agent OS Scheduler QA (#4267)

This is a read-only, hosted test-execution lane. It is **not** a coding agent,
a second Scheduler, a Single-Issue Pilot, or a production dispatch authority.

## Current implementation

- The pull-request event runs bounded real Scheduler tests on GitHub-hosted Ubuntu.
- Manual workflow dispatch requires an exact SHA matching the checked-out HEAD.
- GitHub token has only contents:read; checkout does not persist credentials.
- JUnit and a machine-readable evidence manifest are uploaded as artifacts.
- The manifest records the tested SHA, run ID, runner, test counts, exit code,
  artifact digest, and explicitly false independent QA/acceptance/write flags.
- Missing, mismatched or failed evidence fails the job closed.

## Critical remaining boundary

GitHub-hosted runners are ephemeral. Workflow artifacts are evidence, **not**
durable Scheduler task claims. Before using Actions for autonomous task dispatch,
implement a trusted existing-Scheduler-to-run binding, atomic one-use reservation,
original-claim recovery, and independently verified receipt reconciliation.

Do not give a workflow arbitrary shell command input, a writable default token,
or permission to mark its own work independently accepted. No Claude host or
Pilot dispatch is part of this lane.

## Migration order

1. Qualify hosted test evidence on an exact PR head.
2. Add protected Scheduler-to-Actions task dispatch and readback, using one
   authoritative durable Scheduler claim.
3. Route coding through an explicitly authorized provider-neutral runtime;
   Actions alone cannot generate code without such a worker.
4. Replace Pilot production dispatch only after preserving its necessary
   admission, workspace, validation, and crash-safety invariants.
5. Add Codespaces support later, sharing the same Scheduler task contract.
