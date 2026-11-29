# Stacked advisory validation

This is an owner-dispatched, advisory-only workflow for a same-repository open
Ready PR based on the allowlisted shared-inventory dependency PR #4172. It does
not publish the required aggregate status, run CKR6, grant merge authority,
or replace normal validation after the PR targets `main`.

## Source and the first rollout

GitHub requires the [dispatch workflow to exist on the default branch](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch).
After a separately approved rollout, refresh the dependency and each
candidate so their exact candidate head contains both the dependency head and
the *current protected main commit chosen for dispatch*. Existing stack heads
which predate the workflow deployment cannot satisfy that ancestry check merely
by dispatching a workflow against them. A main move during admission or
completion requires reacquiring the refs and dispatch tuple. Do not substitute a
branch name for a pinned SHA, or waive the ancestry check.

The protected `admit` job obtains current GitHub refs, enumerates both endpoints
of renames, validates the changed-file population, and uses the existing
`scripts.agent_os_remote_validation` selector. It publishes a canonical plan
with exact PR/head/base/workflow identity and fingerprints of the finite pip
input set. The protected checkout validates the downloaded plan and its
admission SHA-256 before the candidate checkout runs validation. The plan is
metadata and input binding: the workflow does **not** execute command strings
from plan JSON. Deliberately, even an admitted static or focused plan receives
the existing full aggregate execution.

## What actually executes

* `bash scripts/ci-local.sh --hosted` calls `scripts/validate-all.sh` and
  checks the canonical coverage and Black receipts.
* `python scripts/agent_os_frontend_checks.py` checks applicable frontend
  projects against the pinned `main` ancestor, including inherited changes in
  the stack; it logs exact head/run/attempt. It runs after an aggregate success
  or failure when the job has not been cancelled and setup reached aggregate.
  A non-applicable frontend result is not evidence that browser tests ran.
* The finite explicit pip declaration allowlist is checked against the protected
  workflow commit's plan, including editable projects' packaging declarations.
  This is not a fully pinned or hash-locked third-party environment, and editable
  candidate code is intentionally exercised. The validation job does not
  persist checkout credentials or export an API token or configured secrets to
  the candidate. Admission and completion use separate read-only jobs.

Job budgets are finite; the expensive aggregate, frontend, and dependency
steps have individual timeouts. JUnit/coverage upload steps warn independently,
but completion still fails without the named exact-attempt JUnit and coverage
artifacts and successful aggregate and frontend step receipts. Completion
independently rechecks ancestry in the protected checkout's Git graph without
checking out or executing the candidate. It reads the PR refs before and after
checking the original plan and provider evidence. The receipt records exact
run, attempt, plan digest, and required artifact IDs. The API association here
does not independently reopen and revalidate every JUnit test or XML byte;
those are produced and checked by the canonical validation scripts. This is
neither per-test evidence provenance nor required-check enforcement.

## Reuse and operational bounds

The concurrency key is PR/head/base. It prevents simultaneous runs of that tuple,
without cancelling an executing run; it does not guarantee every queued
duplicate will start. Reuse additionally requires the same workflow revision,
same plan digest, a provider-known successful prior dispatch, its exact attempt
jobs and unique unexpired artifacts, and a checksum-verified receipt archive
whose contents match the prior result, not the current attempt. A reuse-only
run uploads its own distinct receipt with `actual_tests_executed: false` and
the prior verified run ID; it never becomes proof of new execution. Re-run **all** jobs if needed;
re-running only failed jobs may not recreate the current attempt's artifacts.

Changed-file enumeration is capped below GitHub's 3,000-file boundary and must
match the PR change count before renames are expanded. Reuse scans at most
100 recent matching-run records; older results may cause a fresh run rather than
reuse. Jobs and artifacts must fit in one 100-entry page with provider
`total_count` equal to the visible population, else completion/reuse fails
closed. Within one prior-run search, only an exact-attempt terminal, successful
job projection may be reused when a provider entry repeats. Artifacts, current
PRs/refs/run listings and incomplete reads are not cached. Completion archive and member reads are bounded to 16 KiB and use the
[artifact API SHA-256 digest](https://docs.github.com/en/rest/actions/artifacts#list-workflow-run-artifacts).
JUnit/coverage content is not re-downloaded for reuse. Artifact retention is
seven days; missing, expired or mismatched proof cannot authorize reuse. Every
artifact name carries the full head SHA deliberately: no abbreviated-head
collision or extra lookup is needed to identify the bound candidate.

Hosted rollout, actual dispatch, and exact-head Actions qualification require
separate authorization and have not been established by local tests.
