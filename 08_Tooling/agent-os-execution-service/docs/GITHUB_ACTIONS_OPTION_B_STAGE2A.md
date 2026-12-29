# Option B Stage 2A — GitHub Actions / durable Scheduler evidence binding

## Status

**Non-executing qualification implemented in isolated Draft PR. No live dispatch, no provider, no publication, no production activation.** Ubuntu remains a development/test environment only.

The existing Workflow Scheduler is the single canonical authority for task claims and settlements. GitHub Actions is a repeatable testing surface; a passing job or an uploaded artifact **cannot** grant owner authorization, acquire a Scheduler claim, authorize coding, settle a task, or publish code.

## Audited reuse

- `workflow_scheduler.execution.executor.Executor.execute` reads durable task state and calls `_acquire_lease`; its adapter executes only after the database claim has been atomically acquired.
- `workflow_scheduler.repository.SQLiteRepository.try_claim_execution` is an atomic conditional update on a **shared SQLite file**, returning one opaque token. A runner-local copy is not shared state.
- `reserve_coding_worker_launch` atomically consumes the original claim's one-use launch reservation; `read_unconfirmed_coding_worker_claim` reads an uncertain original claim without relaunch.
- `update_claimed_task` and `settle_unconfirmed_execution` perform fenced settlement.
- `scripts.agent_os_actions_qa_evidence.verify_readback` independently checks exact run ID, attempt, source SHA, JUnit digest, counts and provider conclusion. It does not authenticate provider metadata itself.
- Existing CKR6 prewrite and protected-host boundary is unchanged, and no owner-approved execution identity is inferred from task approval or Actions events.

### Stage 2A source additions

- `scripts/agent_os_actions_stage2a_binding.py`: read-only projector comparing a supplied existing Scheduler task identity and exact Actions run with the existing QA manifest verification. Results distinguish a matching informational projection (`matched-readonly`) from failed checks (`blocked`), but **all** outcomes explicitly prohibit execution/redispatch/settlement/publication.
- `tests/test_agent_os_actions_stage2a_binding.py`: adversarial unit tests for exact SHA/run/attempt matching, mismatched identities, absent Scheduler state, unknown agents, pending/cancelled/timed-out jobs, QA failures and tampering, concurrent held claim, uncertainty and non-escalation.
- `.github/workflows/agent-os-stage2a-scheduler-evidence.yml`: isolated GitHub-hosted `ubuntu-latest` read-only CI with fixed pinned checkout and artifact upload. No write permission or credentials supplied; tests the original Scheduler atomic claim tests on one runner as **local SQLite qualification only**.

The GitHub-hosted source-only receipt has `reason=durable-scheduler-unavailable`. It does **not** pretend that an existing task was observed in durable storage. The test fixtures simulate task identity and run provenance; they are not independent live attestation.

## New hosted storage-isolation adversarial proof

`tests/test_agent_os_actions_stage2a_storage_isolation.py` compares two paths:
- Two independent Scheduler repository objects sharing **one** SQLite file: one claim succeeds; a simulated process restart observes the held claim and cannot steal it.
- Two independent copies of the **same synthetic task**, each in its own runner-local SQLite file: both claims succeed. This is a negative architecture proof, **not** a feature to enable.

These fixtures show why "copy the SQLite file to each Actions runner" is unsafe. A true Option B deployment requires **one authoritative live store** and authenticated access to it. A remotely hosted Scheduler controller that retains the existing database and claim methods, with tightly scoped authenticated calls, would preserve current semantics; a managed remote DB would require a separately reviewed storage implementation/migration, not a drop-in replacement for SQLite. Neither is provisioned by this PR.

## Protected-host claim qualification, no public dispatch

`scripts/agent_os_actions_stage2a_protected_claim.py` adds a narrow **host-side
qualification contract**, not an HTTP endpoint or production launch path. The
host owns both the canonical `SQLiteRepository` and the independently
authenticated GitHub run/grant reader; the runner neither receives the claim
token nor gains settlement rights. Only a preexisting *synthetic* `Gate` task
with the fixed `read:actions-stage2a-qualification` action, fixed owner and
durable exact-run binding may be claimed.

A request with mismatched attempt, head, run, owner, marker, status, approval
or mode is refused before `try_claim_execution`. Exactly one claim wins
against a single shared database, and a restart or repeated request cannot
recover a new claim. An uncertain claim deliberately remains fenced for
independent recovery; no task can be released or redispatched from this seam.

The host reader and grant callbacks are **injected interfaces**, not the
authenticated transport implementation. PR code cannot demonstrate that
they are deployed or authentic; no public network endpoint, OIDC trust
exchange, host-installed bindings, or persistence service is created here.
Unit tests supply synthetic callbacks, not real GitHub identity credentials.

### Reuse of existing host infrastructure

The repository already documents an independently scoped GitHub Actions OIDC
→ Google WIF → GCE fixed-command transport in
`workflow_scheduler/docs/GCE_CONTROL_PATH.md` for governed invocation. It is
bound to a different workflow reference and GCE resource, and does **not**
automatically authorize CKR6 protected coding or Stage 2A remote claims.
Reusing that transport would require a separately reviewed owner-approved
main-owned fixed entrypoint, explicit IAM/OIDC claim narrowing and an
independently qualified protected persistent Scheduler installation. Do not
change existing GCE authority or use the Ubuntu testing VM as a production
Scheduler.

## Acceptance boundaries and what remains missing

| Requirement | Stage 2A status |
| --- | --- |
| Scheduler atomic claim shared by processes on **one database** | Existing source and tests (not hosted cross-run proof) |
| Exact run/attempt/head and JUnit comparison | Reused canonical verifier, adversarial tests |
| Original owner grant and CKR6 admission | Not provided to hosted test; both still required |
| Shared durable claim accessible across **independent ephemeral Actions jobs** | **Not implemented** |
| Crash/timeout uncertain outcome reconciliation against same durable claim | Existing SQLite methods; cross-run hosted deployment **not qualified** |
| Provider-authenticated GitHub run record, retrieved independently | Live connector may supply it; pure binding function cannot authenticate its own input |
| Claude, Muse, ChatGPT, Instinct execution adapters | Claude source exists; Muse and ChatGPT have connected-session surfaces; Instinct live adapter unverified |
| Independent agent receipt/QA and publication authority | Not implemented |
| Restricted single-store qualification through host-only port | Implemented, synthetic Gate tasks only; hosted tests |\n| Live coding and iterative repair | **Blocked**, distinct workstream PR #4374 |

### Required next decision

Do **not** treat GitHub Actions workflow concurrency, a local SQLite file, artifact retention, comments, or a GitHub branch update as proof of an authoritative claim spanning independent runners. Before modifying the protected `claim-bound-coding` workflow, select and qualify a single existing-Scheduler authoritative durable store and independent authenticated read/write controller that survives runner deletion and supports one-use atomic claim, original-grant revocation and read-only uncertain-outcome reconciliation.

No hosted execution can start from this PR. Do not enable `AGENT_OS_CKR6_PROTECTED_HOST_ENABLED` or install a new issue-opened coding subscriber.

## Isolation

This Stage 2A PR edits none of the files owned by PR #4373, #4374, #4410 or #4418; it does not create a second Scheduler/CKR6 engine or alter the existing hosted QA lane.
