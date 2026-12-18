# Agent OS Scheduler durable-state options — live linked LikeC4 investigation

**Status: READ-ONLY architecture decision. No store migration, protected-host
deployment, GitHub write permission or agent invocation is authorized.**

## Reuse the existing architecture map

The *existing* `.github/workflows/agent-os-architecture-live.yml` builds the
Pyan3-backed Agent OS linked architecture from the exact Git commit and uses
LikeC4 1.61.1 to validate `architecture.c4`. This extension adds one view to
**that same generated LikeC4 model**, not another diagram compiler, Scheduler,
queue, telemetry system or snapshot branch.

- GitHub preview snapshot: https://github.com/Blummer92/agent-os/tree/architecture-snapshot-preview
- Production/main snapshot: https://github.com/Blummer92/agent-os/tree/architecture-snapshot
- Manifest: `manifest.json` (read first for exact `source_commit` and age)
- Search index: `query/index.json`
- New bounded question: `query/paths/scheduler-state-options.json`
- LikeC4 view: `architecture.c4` → `view scheduler_state_options`
- Offline explorer: `index.html` (graph and live GitHub Actions only)

The preview branch is shared between PRs. **It may point to a different PR.**
Before relying on a preview, verify the manifest's `source_commit` against the
exact PR head and verify every queried file digest in `manifest.files`.
Publication cannot silently make a static diagram a provider trace.

## Guided map navigation: focused, connected views

The original **Agent OS overview** and `scheduler_state_options` decision view
remain in the same `architecture.c4`. The Scheduler internals are divided
by *execution phase* instead of showing every method in one disconnected view.

| Select this LikeC4 view | What it answers | Included source evidence |
| --- | --- | --- |
| `scheduler_objects` | Who owns policy, task data, persistence and adapter contracts? | Five classes plus three local/abstract API methods |
| `scheduler_method_calls` | How does one approved task reach one claim-bound worker launch? | Seven connected methods; no local Task helpers or settlement functions |
| `scheduler_normal_settlement` | How is a verified ordinary result persisted and fenced? | Six connected methods, including `_settle`, `_persist_task` and `update_claimed_task` |
| `scheduler_interrupted_recovery` | How does the original held claim get reconciled without relaunch? | Four connected methods including CKR6 `_run_claimed_stage` |
| `scheduler_state_variables` | How does a persisted SQL row reconstruct an in-memory Task, and where are recovery keys stored? | **13-node connected overview** with 4 source-proven `get_task()` mappings; no method spaghetti |
| `scheduler_task_state` | Which Task fields and local helper methods exist? | 8-node object-level view |
| `scheduler_db_claim_state` | Which persisted columns fence claiming and settlement? | 7-node claim-specific view |
| `scheduler_worker_recovery_state` | Where do one-use worker identity and recovery markers live? | 8-node recovery-specific view |
| `scheduler_claim_recovery` | What should happen across claim contention, a crash, and recovery? | Seven **illustrative**, explicitly non-runtime steps |

The linked source evidence is available in
`query/paths/scheduler-internals.json`. Each source link is pinned to the
same exact commit as the sealed snapshot manifest. If a method or state
field cannot be found at that commit, the generator omits its diagram node
rather than fabricating a call or location. Method edges now require **both
the expected method name and exact AST receiver** (for example,
`repository.read_unconfirmed_coding_worker_claim`), so an unrelated object
with a similarly named method is not treated as a caller.

### Connected execution paths

**A. Claim-bound dispatch** — `Executor.execute` calls both
`_acquire_lease` and (only after a successful claim)
`_execute_claimed`. The first calls `try_claim_execution`; the second
calls `GovernedCodingWorkerTaskAdapter.execute_claimed`, which in turn
calls `reserve_coding_worker_launch` and then
`_execute_worker_stage`. The diagram's arrows indicate **actual AST
call sites**, not an assertion of live execution or a direct call from
the claim method to the worker.

**B. Ordinary result settlement** — `_execute_claimed` routes results
through `_complete` or `_fail` (among other status-specific handlers).
These converge on `_settle`, which calls `_persist_task`; the
claim-bound persistence branch uses `update_claimed_task`. These
arrows do not imply a retry is always permitted.

**C. Interrupted-result recovery** — the existing
`ckr6_scheduler_dispatch._run_claimed_stage` checks a running task
and calls both the original `read_unconfirmed_coding_worker_claim`
and `adapter.reconcile`. The adapter independently verifies evidence
before calling `settle_unconfirmed_execution`. No provider relaunch,
fresh claim or artifact-based authorization is inferred. The two calls
out of the CKR6 controller are **call edges**, not a direct method call
from `read_unconfirmed_coding_worker_claim` to `reconcile`.

**D. Local state/contracts** — `Task.acquire_lease`,
`Task.release_lease` and the abstract `TaskAdapter.execute` are
kept with class/state documentation, outside the dispatch view.
These are not duplicate replacements for the canonical database claim
or protected `execute_claimed`.

### Why the original state view looked disconnected

The original draw.io export contained 19 code/state nodes and 30 method-to-field
references. Two nodes (`Task.payload` and `Task.idempotency_key`) were
isolated. More arrows would have made the view worse because it mixed:
local Task state; SQL row identity and atomic claims; and JSON worker recovery.

The new `scheduler_state_variables` is a **source-linked mapping overview**.
It connects `SQLiteRepository` and `Task` through existing source type
references, groups fields by their source-defined owners, nests the two JSON
keys beneath `tasks.payload`, and connects the four SQL columns to their
Task fields only when the AST of `SQLiteRepository.get_task` shows an exact
`row["field"]` to `Task(field=...)` mapping. No reverse database write
mapping is implied by that readback proof.

The three smaller state views preserve the detailed reference edges where
they add value, without placing all 30 arrows in the overview. Their contents
remain sourced from the same exact commit and are sealed in the existing
`query/paths/scheduler-internals.json` evidence artifact. A missing code
reference produces no fabricated mapping edge.

### State ownership and migration caution

- In-memory `Task.status`, `Task.lease_lock`, `Task.payload`
  and `Task.idempotency_key` are distinct from the corresponding
  persisted SQLite `tasks` columns.
- `execution_claim_token` is **durable repository-only state**,
  not a `Task` field. JSON keys `external_execution_state`
  and `coding_worker_request_id` are another distinct layer.
- The state view includes only confirmed static references to avoid
  unconnected nodes; the full anchored field catalog remains in the
  JSON query for subsequent migration analysis.
- A **receiver-matched source call** and a **static field reference**
  are not proof of actual runtime invocation, read/write direction,
  independent authorization or correct distributed recovery.
- Two ephemeral runners with separate SQLite copies can each claim
  the same logical task; no diagram fixes that architecture problem.

### Code-reduction conclusion

The review found no exact duplicate method nodes and no safe deletion
of `Task.acquire_lease`, `Executor._acquire_lease`,
`reserve_coding_worker_launch`, `read_unconfirmed_coding_worker_claim`
or `settle_unconfirmed_execution`. Their responsibilities overlap
in vocabulary but protect different boundaries. The LikeC4 **views**
are simplified; the production Scheduler is untouched.

To consider extracting a storage protocol for a managed database, first
preserve atomic one-winner claims, one-use external launch, original-token
settlement, uncertain-outcome readback, and authorization revocation
through independent contract and mutation evidence.

## What is actually implemented on main

The overlay resolves and pins existing code declarations by exact filename and
AST symbol, **not** estimated line numbers or fabricated edges:

| Existing component | Code contract | What it establishes |
| --- | --- | --- |
| `Executor.execute` | `workflow_scheduler.execution.executor` | Uses canonical Scheduler execution path |
| `SQLiteRepository` | `workflow_scheduler.repository.sqlite_repository` | One SQLite store model |
| `try_claim_execution` | same class | Conditional one-winner claim within one DB |
| `reserve_coding_worker_launch` | same class | One-use launch reservation |
| `read_unconfirmed_coding_worker_claim` | same class | Read original uncertain claim |
| `settle_unconfirmed_execution` | same class | Fenced original-claim settlement |
| `require_protected_scheduler_store` | `ckr6_scheduler_dispatch` | Local protected-store preflight, not cross-run deployment |
| Hosted QA job | existing Actions workflow | CI tests on temporary runners |
| Protected coding job | existing prewrite workflow | Self-hosted guarded dispatch declaration; no deployment inference |

The map omits a source anchor rather than inventing one when the exact
committed source does not contain the expected class/function or guard line.
`source-defined` is never upgraded to `runtime-verified`.

PR #4419 (run/task binding, simulated single-DB claims) and PR #4420 (GCE
host preparation, filesystem-only qualification) are **Draft** initiatives.
Their existence is not evidence of deployed, shared or authenticated runtime
state, and their branch files are not represented as implemented `main` code.

## Decision matrix

| Candidate | Reuses canonical Scheduler policy? | What must be built or proven | Status |
| --- | --- | --- | --- |
| **Persistent SQLite on protected host** | Yes, original DB/recovery methods | Dedicated host and persistent disk; trusted protected transport; cross-run/reboot and uncertain-outcome canary | Deployment unverified |
| **Managed database** (e.g. transactional SQL service) | Yes, if introduced behind repository contract | Backend adapter/migration; atomic one-winner lease; terminal settlement CAS; authoritative identity and recovery; cost | Proposed only |
| **GitHub-native durable refs** | Scheduler policy could remain, but backend would be new | Protected conditional Git ref transaction; attempt/run binding; no blind retry after uncertain call; conflict/revocation and API constraints | Proposed, particularly high proof burden |

**Not a fourth option:** storing SQLite as GitHub Actions artifacts, caching
a SQLite DB per runner, writing a GitHub issue comment, or using Actions
`concurrency` for task ownership. None by itself gives the existing
Scheduler a single durable atomic one-use claim with crash reconciliation.

GitHub's documented concurrency feature controls the number of simultaneous
workflow/jobs, not Scheduler state or uncertain external side effects:
https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency

Git references are mutable objects; REST `force: false` enforces
fast-forward rather than an arbitrary expected-OID transaction. Any
GitHub-native replacement needs a specifically reviewed, authenticated,
server-enforced conditional-update protocol and concurrent negative canaries:
https://docs.github.com/en/rest/git/refs

## Verification plan — before choosing the winner

1. **Same task, two independent runners:** one acquires a claim, the other
   cannot. The evidence reader must not own claim authority.
2. **Crash after external reservation:** a restarted worker reads the
   original state, preserves the reservation and never blindly relaunches.
3. **Stale PR head, duplicate event and attempt:** all refuse execution.
4. **Revocation race:** no backend can settle or publish after independently
   observed authorization loss; publishing remains a distinct protected action.
5. **Owner and provider separation:** private agent credentials cannot be
   accessed by PR-controlled code or GitHub Actions QA runners.
6. **Costs and operations:** compare persistent storage, migrations, backups,
   rate limits and failure domains, not only source-code reduction.

**Investigation outcome:** The current SQLite host is the closest fit to the
existing claim code but adds host operations. A managed database may remove
host management but is a storage-adapter project. GitHub-native state avoids
a separate database only if a robust conditional transaction and recovery
contract can be proven; GitHub Actions alone is insufficient.

**No final backend is selected.** Finish adversarial design qualification and
review the exact-source map before choosing an implementation and cloud spend.

## CI and retrieval guarantees

- This new view is generated from the same `graph.json` head, with
  independent source-pinned anchors for Scheduler methods that the original
  CKR6-focused Pyan3 selection might omit.
- `query/index.json` points to the small options projection. Its checksum
  is sealed in the existing `manifest.json` with every other file.
- The official LikeC4 compiler validates **both** `view index` and
  `view scheduler_state_options` because both live in `architecture.c4`.
- Existing PR preview, main snapshot, freshness, readback and
  credential-pattern refusal remain in place.
- No GitHub workflow, branch ruleset, CI mutation lane or publisher was changed.

Run the existing tests and snapshot check:

```bash
python -m unittest discover -s tests -p 'test_agent_os_architecture_*.py' -v
npx --yes likec4@1.61.1 validate tmp/linked-architecture
```

The second command is appropriate *after* regenerating the original
`tmp/linked-architecture/architecture.c4`, not against the source scripts.
