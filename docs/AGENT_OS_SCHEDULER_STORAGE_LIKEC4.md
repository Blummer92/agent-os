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

## Guided map navigation: five focused questions

The existing generated `architecture.c4` now offers **five Scheduler-related
views**, in increasing detail, while preserving the original full `index`:

| View name (select in LikeC4) | Question | Detail level |
| --- | --- | --- |
| `scheduler_state_options` | Which storage strategies are real versus proposed? | Decision overview |
| `scheduler_objects` | Which class owns policy, task data, persistence and worker dispatch? | Object/class dependencies, source-verified |
| `scheduler_method_calls` | Which functions actually name/call other functions? | AST-confirmed method call-name links |
| `scheduler_state_variables` | Which methods reference task fields, the claim token and recovery marker? | Data dependencies; **references**, not proof of writes |
| `scheduler_claim_recovery` | What should happen for two competing claims, one crash and subsequent reconciliation? | Seven numbered **illustrative steps**, not a live execution trace |

Click any green node to open the exact GitHub source line. The new bounded
snapshot query `query/paths/scheduler-internals.json` contains all object,
method and field anchors, typed source links, static reference edges and the
walkthrough steps. It is generated from the **same immutable source commit**
as the original map, sealed by the existing snapshot manifest.

### How to interpret the diagrams

- `Executor.execute` checks task state/governance and calls
  `Executor._acquire_lease`, which calls the original
  `SQLiteRepository.try_claim_execution`.
- `GovernedCodingWorkerTaskAdapter.execute_claimed` consumes a one-use
  `reserve_coding_worker_launch` only after an original claim. Source calls
  are not evidence of a real provider invocation.
- `Task.status`, `Task.payload`, `Task.lease_lock`, and
  `Task.idempotency_key` are **in-memory class fields**. Separately,
  `tasks.status`, `tasks.payload`, `tasks.lease_lock` and
  `tasks.idempotency_key` are **persisted SQLite columns**, with their
  own exact schema links. `execution_claim_token` is repository-only
  durable state, **not** an attribute on `Task`.
- The JSON `external_execution_state` distinguishes an unconfirmed
  reservation from a dispatch-reserved state. A green workflow check does
  not settle the outcome; the original token must be preserved for
  independently verified reconciliation.
- The walkthrough's "duplicate attempt refuses" step applies when both
  claimants use **the same authoritative SQLite database**. Separate
  ephemeral copies of the database can both win and are unsafe.
- Methods that were not found at the exact commit are omitted instead
  of being attributed nonexistent calls or fields. Dynamic relationships
  cannot be inferred from the AST alone.

**Do not refactor on diagram aesthetics alone.** Prioritize tests proving
atomic claim fencing, no second external launch, readback after an ambiguous
result, and terminal settlement under the original token before proposing
any `SQLiteRepository` interface extraction or managed DB adapter.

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
