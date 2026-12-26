# Agent OS linked architecture explorer (read-only)

This tool is a **generated, source-linked architecture model** and a **live public GitHub Actions observer**, not a manually drawn map or a real Coder execution tracer. It discovers current symbols and static relationships from the existing pinned `scripts.pyan3_advisory` scanner and independently reads committed workflow declarations. A source-defined edge is **never** labeled a provider invocation or runtime trace.

## Single-command local usage

From a full, trusted Agent OS checkout with Python 3.11 and the already-approved pinned `pyan3==2.9.0` installed:

```bash
python -m scripts.agent_os_architecture_live --root . --output tmp/linked-architecture \
  --watch-run 49608637366 --watch-run 49609853163
```

The command reuses `scripts.pyan3_advisory.scan`, requires an **untruncated successful raw graph** for the exact `git rev-parse HEAD`, and reads Python and Actions YAML **from the same immutable Git commit** with `git show`. The tool refuses a missing scanner, stale graph, incomplete or oversized payload. The viewer embeds escaped JSON for offline browsing and doesn't depend on an unauthenticated external CDN.

To reuse an existing exact-head Pyan3 artifact without rescanning:

```bash
python -m scripts.agent_os_architecture_live --root . \
  --pyan-graph tmp/pyan3-advisory/raw/pyan3-graph.json \
  --output tmp/linked-architecture
```

Files under `tmp/linked-architecture/`:

- `graph.json`: full bounded evidence graph, labels, source permalinks, typed relationships, explicit scope and limitations.
- `architecture.c4`: **LikeC4 DSL projection** containing a bounded overview of source elements and relationships. Full graph data remain in JSON. CI validates it with the official compiler at an exact version (`npx --yes likec4@1.61.1 validate <dir>`) before the snapshot is sealed; locally use `likec4 start` or `likec4 build -o <output>` on the same directory.
- `query/`: bounded per-question projections of the same model (see *Retrieval contract*).
- `index.html`: standalone, self-contained explorer. Open directly in a browser. Search class/function/method/parameter/field/job/condition, inspect real links, follow static edges, and examine workflow prerequisites. Its live panel calls only GitHub public REST endpoints. An API failure is marked unavailable, never pass.

## Published snapshot (persistent, read-only)

`.github/workflows/agent-os-architecture-live.yml` generates the model from the exact commit, validates the LikeC4 DSL, seals the bundle with `scripts/agent_os_architecture_snapshot.py finalize` and refuses it with `verify` if any file is missing, truncated, corrupted, for another commit, unvalidated or contains a credential-shaped string. It then publishes:

| Channel | Branch | Trigger |
| --- | --- | --- |
| main | `architecture-snapshot` | every push to `main`, daily schedule, dispatch on `main` |
| preview | `architecture-snapshot-preview` | pull requests from this repository |

The publishing job has `contents: write` for that job only, runs **no repository code** (it checks the seal with `jq` and `sha256sum`) and makes one non-forced fast-forward commit, so the branch moves atomically or not at all. When generation or verification fails, the previous snapshot stays in place and only `status.json` records the failed attempt. A final job reads the published branch back through the GitHub REST API, pinned to the branch commit, and checks digests and freshness. No ruleset, protected branch, Pages setting or repository variable is changed; the data-only branches hold no workflow files. Actions artifacts remain as short-lived evidence only.

Stable URLs (raw files; the GitHub contents API works the same with `?ref=architecture-snapshot`):

- `https://github.com/Blummer92/agent-os/tree/architecture-snapshot`
- `https://raw.githubusercontent.com/Blummer92/agent-os/architecture-snapshot/manifest.json`
- `https://raw.githubusercontent.com/Blummer92/agent-os/architecture-snapshot/query/index.json`

## Retrieval contract

1. Read `manifest.json` (`schema: agent-os-architecture-snapshot/v1`). It names `source_commit`, `source_ref`, `channel`, `generated_at`, the producing run, the LikeC4 compiler that validated the DSL, evidence-class definitions and every file with its sha256 and size.
2. Freshness: current only when `source_commit` equals `GET /repos/Blummer92/agent-os/commits/main` and `generated_at` is under 30 hours old. Otherwise report it as stale with both commits. `status.json` (unsealed) reports the last attempt, including failures.
3. Pin every later read to the branch commit you read the manifest from (`GET /repos/Blummer92/agent-os/contents/<file>?ref=<branch commit>`) and compare digests.
4. Questions map to small files, never the whole graph:

| Question | File |
| --- | --- |
| Where is symbol X, what kind is it? | `query/symbols.json` |
| Who calls X, what does X call, its parameters and fields | `query/files/<path with / as __>.json` |
| Which workflow starts a process, its triggers, jobs, `needs`, job and step `if` guards, `vars` it reads | `query/workflows.json` |
| Which callable symbols have no incoming static references within this exact scoped graph (NOT verified dead code)? | `query/reachability.json` and LikeC4 view `unreferenced_candidates` |
| CKR6 admission chain (begin-coding through protected host, Scheduler claim and publication) | `query/paths/ckr6-admission.json` |
| GitHub issue to coding task | `query/paths/issue-to-coding-task.json` |
| CKR6 lesson retrieval, guidance composition, ModelGateway delivery and verification | `query/paths/ckr6-lesson-retrieval-and-delivery.json` |
| CI failure to debugging to PR update | `query/paths/ci-to-pr-update.json` |
| Lesson learning and publication | `query/paths/lesson-publishing.json` |
| Scheduler storage options: protected SQLite vs managed DB vs GitHub-native | `query/paths/scheduler-state-options.json` |
| Scheduler internals: classes, method calls, state fields, and recovery sequence | `query/paths/scheduler-internals.json` |
| What GitHub reported running | `query/workflow-observations.json` |
| Which CKR6 requests the canonical producer run provably answered | `query/runtime-receipts.json` |

The same LikeC4 model now offers twelve focused detailed views: `scheduler_objects` (class and local API contracts), `scheduler_method_calls` (claim-bound dispatch), `scheduler_normal_settlement` (ordinary fenced persistence), `scheduler_interrupted_recovery` (original-claim recovery controller), `scheduler_state_variables` (13-node source-verified SQL-to-Task mapping overview), `scheduler_task_state` (local Task fields), `scheduler_db_claim_state` (durable claim columns), `scheduler_worker_recovery_state` (one-use worker recovery keys), `scheduler_claim_recovery` (seven illustrative steps), `scheduler_transaction_ownership` (atomic claim/write ownership and refusal guards), `scheduler_transaction_claim` (one-winner reservation drill-down), and `scheduler_transaction_recovery` (original-token readback and terminal settlement). The storage decision view remains `scheduler_state_options`. Every resolved object/method/state node links to the exact commit and line. The walkthrough is not a real GitHub-hosted execution trace.

The existing generated `architecture.c4` additionally includes `view scheduler_state_options`: a **source-pinned decision map**, not a deployment diagram. Its green anchors are verified declarations in the exact source commit; its indigo candidate nodes represent the persistent-host, managed-DB and GitHub-native alternatives. It links each source anchor to GitHub and the candidate nodes to [the evidence-based decision record](AGENT_OS_SCHEDULER_STORAGE_LIKEC4.md). The new query file lists exact source hits/misses, migration and recovery requirements, and explicit non-authorizing dispositions.

Every relationship row carries `source`, `target`, `type`, `evidence_class`, `evidence`, `commit` and a line permalink. A static call row links the line in the caller that names the callee; when no such line exists it links the callee's definition and says so in `location`. Relationship lists are capped per symbol and report how many were left out. A traced path lists each stage's seed symbols, the shortest static path from the nearest earlier stage, and marks a hop `unknown` when none exists within 8 hops. Unknown is not proof of absence, and missing seeds are listed, never invented.

### Evidence classes

- **source-defined**: in committed code or workflow YAML at `source_commit`. Pyan3 call edges are approximate name resolution.
- **workflow-observed**: GitHub reported a run or job as executed, skipped or failed (`query/workflow-observations.json`, conclusions only, no logs). Never written onto graph edges.
- **runtime-verified**: CKR6 run receipts, only in `query/runtime-receipts.json` and each traced path's `runtime_evidence`, never on graph edges. See below.

A green check never proves that Coder executed, received a lesson or contacted ModelGateway, and a receipt never proves a stage it does not name.

### Scoped production-reference investigation

The generated `query/reachability.json` is built from the same `graph.json` and published under the same exact-head snapshot seal. Its `workflow_entrypoints` are **source-declared** GitHub Actions Python module targets; reachability follows only Pyan3's approximate `static-use` edges. `candidates` have neither an incoming scoped `static-use` edge nor a declared workflow entrypoint; they are **NOT** verified unused functions. The summary preserves explicit scope and the two separate counts for declared roots and statically reachable symbols.

The existing generated `architecture.c4` now includes the `unreferenced_candidates` view: a small, pinned-source selection from that report, labelled as investigation candidates, with **no invented calls** connecting isolated items. The full candidate inventory remains in JSON rather than filling the overview with hundreds of boxes. A missing arrow cannot justify deletion or linking a protected host/worker without separate authorization and verified production callers.

To qualify a candidate for removal, inspect actual production references across the full repository, dynamic dispatch, CLI/plugin registrations, installed host bindings, external consumers, test-only contracts, and downstream dependencies; independently test the replacement on its real entrypoint. The graph is CKR6-focused plus one hop, not a repository-wide call graph. For example, `TrustedCoderHost.spawn_worker` is called by `ckr6_worker_process.py`, and `Ckr6AutonomyService.receive_webhook` is called by `autonomous_cli.py`; an omitted incoming graph edge does not erase those callers.

### Runtime receipts

`scripts/agent_os_architecture_receipts.py` runs in the snapshot workflow, read-only, after the existing Agent OS runtime is installed. For each successful `agent-os-ckr6.yml` `issue_comment` run on `main` in the last 24 hours it downloads the run's `producer-attestation.json`, rereads the owner request comment (owner login and numeric id, unedited, same thread, request bytes match the attestation's digest, `issue-start` for that thread), and calls the existing `ckr6_producer_verification.verify_producer`, the same proof begin-coding admission requires: canonical default-branch run, successful execute job, run-owned attestation and exact result bytes bound to the one posted result comment. Only then is a receipt written. Anything else is counted under `collection.refused` by reason code and produces no receipt.

A receipt holds identifiers, timestamps, the result digest, the number of selected lessons and whether the verified result reports that the lesson source was read. It never holds request, result or lesson text. `finalize` rebuilds every receipt from checked fields and constructs every link; `verify` refuses a published receipts file that does not rebuild identically. Receipts already sealed into the main snapshot are carried forward (up to 50, newest first), because the verifier's window is 24 hours and the attestation artifact lasts 3 days. A collection failure is recorded as `status: unavailable` with a reason code and never blocks the snapshot.

What a receipt proves, per traced path: `issue-to-coding-task` through `CKR6 request comment`, `classify job`, `CKR6 bridge`, `execute job` and `producer attestation`; `ckr6-lesson-retrieval-and-delivery` through `CKR6 bridge`, plus `lesson catalogue` when the verified result reports the lesson source read. Each path lists `proven_stages` and `not_proven_stages`. Begin-coding admission, the trusted Coder host, guidance composition, `ModelGateway` and delivery verification stay unproven: their evidence is host-only and not exported yet. The main channel is refreshed on every push to `main` and every 6 hours, so a CKR6 result is collected inside the verifier's 24-hour window.

### Limitations

ChatGPT cannot be made to fetch these files on its own; repository instructions (`AGENTS.md`) ask it to, but they do not install or configure a GitHub connector. Raw files and the contents API need no authentication for this public repository but are rate-limited. The graph covers CKR6-related Python plus one hop of static dependencies and the workflows listed in `WORKFLOWS`; anything outside that scope is absent, not disproven.

## CKR6 admission reuse brief

After `/agent-os begin-coding` admission succeeds and its receipt is preserved, the prewrite workflow runs `agent_os_architecture_snapshot admission-context`. It reads the receipt, the owner's CKR6 request comment (only `target_path_hints` and `capability_keywords`), the PR's changed files and the published snapshot, and writes `architecture-context.json` (`schema: agent-os-ckr6-architecture-context/v1`): existing symbols in the target files with caller and callee counts and permalinks, keyword matches, the traced paths, and the snapshot's freshness against the event's `main` commit. It is advisory only (`advisory_only: true`, `admission_changed: false`, `grants: none`), runs with `continue-on-error`, and reports `unavailable` or `stale` instead of failing. The claim-bound job downloads and checks it before the protected host revalidates admission, so the brief is in hand before coding starts.

Not done here: placing the brief into the Coder prompt. That would change the guidance composition and its delivery digest (`ckr_guidance_delivery.compose_context`, verified through `ModelGateway`), which needs its own authorized change.

Because `issue_comment` workflows run the default-branch file, these steps take effect only after merge.

## Provenance and observed status

- **Pyan3 static-use edges**: approximate source call/use matches, never executions. The existing scanner's unresolved edges, dynamic plugin entrypoints and external callers are not represented as verified calls.
- **AST parameters/fields**: names only, extracted from method definitions/`self` assignments in committed bytes. Default values and secrets are never exported. The graph is scoped to CKR6-related Python symbols plus one-hop static dependencies, not repository-wide completeness.
- **Workflow jobs and `needs`/`if`**: source declarations. `vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED` appears because it is referenced; the explorer **cannot know its live value** without a trusted deployment source.
- **Workflow-to-module entrypoints**: inferred only from actual `python -m` command text linked to a normalized Pyan3 symbol. Such an edge is a declaration, not an observed command execution.
- **GitHub live evidence**: the browser queries `GET /repos/Blummer92/agent-os/actions/runs/{id}` and `/jobs`; checks `GET /branches/main` to indicate source freshness. The viewer can discover recent CKR6 workflow runs. It shows skipped, failed, pending and successful jobs separately, never derives provider delivery from a green run. GitHub REST CORS/rate limits may require hosting the HTML on a same-origin/proxied authenticated service; failures are explicit.
- **Trusted Coder/ModelGateway**: the existing `TrustedCoderHost`, `ModelGateway`, source verification and provider delivery methods are visible as code, but no host receipt is connected; runtime receipts stop at the CKR6 producer. A real host must expose allow-listed, authenticated, privacy-preserving correlated delivery evidence before this status can change.

## Test and security constraints

```bash
python -m unittest discover -s tests -p 'test_agent_os_architecture_*.py' -v
```

Snapshot tests cover exact-head projections and permalink accuracy, component and dependency lookup, workflow triggers and guards, traced paths that never invent missing edges, seal verification (corrupted, truncated, extra file, wrong commit, unvalidated DSL, old), credential-pattern refusal, GitHub API retrieval with a fake transport including an unavailable API, freshness, separation of static and observed evidence, and the fail-safe admission brief. Receipt tests run the real producer verifier against forged, misbound, edited, non-owner, out-of-scope and expired evidence, and check that receipts carry no text, that links are rebuilt, that tampered receipts fail verification and that each path proves only its named stages. The original tests cover current-head links, actual AST symbol types, workflow dependencies and guarded variables, missing/stale/truncated input refusal, path traversal, duplicate IDs, no runtime inference, committed rather than dirty checkout bytes, and HTML embedding safety. The generator enforces bounded node/edge, file and run-list caps. It does not accept raw arbitrary trace events as proof of Coder execution. No runtime settings or governance controls are modified.

## Next integration (not implemented)

For genuine runtime-call overlays, add an **authenticated, host-owned evidence exporter** that emits only: trusted task ID, request-comment ID, exact PR head, producer run/attempt, selected revision+digest, provider request ID/body digest and independently corroborated QA evidence. Bind events using the existing CKR6 `ModelGateway` and `Ckr6Observer`; do not make GitHub comments or caller-supplied JSON authoritative runtime evidence. The source graph can then display verified runtime edges *separately* from static edges.

## CKR6 admission and delivery

Check the snapshot manifest against current main. The pinned snapshot
`cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5`, generated from main
`b95ac8c0a2a83d45ab3d8ff42901d107de150f52`, is a comparison target only,
not an exact-PR-head projection or proof of compliance. Follow its generated
[request path](https://github.com/Blummer92/agent-os/blob/cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5/query/paths/issue-to-coding-task.json),
[prewrite and Scheduler guards](https://github.com/Blummer92/agent-os/blob/cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5/query/paths/ckr6-admission.json),
[lesson delivery](https://github.com/Blummer92/agent-os/blob/cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5/query/paths/ckr6-lesson-retrieval-and-delivery.json)
and [protected publishing](https://github.com/Blummer92/agent-os/blob/cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5/query/paths/lesson-publishing.json).
The bounded view `ckr6_task_start_and_first_write` is PROPOSED, not an
existing validated view. Two separate routes share admission primitives;
neither calls the other, and no `TrustedCoderHost` → Scheduler edge exists
in source. Route 1 (undeployed host): owner GitHub connector request
(OBSERVED) → canonical producer/run-owned attestation (SOURCE-DEFINED) →
exact request/task/head binding (SOURCE-DEFINED) → `TrustedCoderHost`
GREEN/PENDING/BLOCKED (SOURCE-DEFINED) → first edit/run/worker gate
(SOURCE-DEFINED). It ends at the host's own edit/run/worker; it never
claims or dispatches a Scheduler task. Route 2 (deployed-path candidate,
deployment-gated): owner `/agent-os begin-coding` selector →
`prewrite_decision` → non-authorizing receipt → protected Actions host
re-running `prewrite_decision` to exact receipt equality →
`run_admitted_coding_stage` → existing Scheduler `Executor` on one
pre-existing owner-approved task. `TrustedCoderHost` is not involved in
route 2. The final-head CKR6 mutation gate is a
separate node, not proof of pre-coding admission. Direct connector writes
remain procedural, not auto-intercepted (PROPOSED enforcement); runtime
reachability of a real protected host is UNKNOWN until separately proven.
The earlier six-view admission map was removed; do not restore it without
regenerating from the exact head. The owner initiates each command
separately. Unknown hops need independent evidence.
For branch-specific behavior, inspect the [host](../08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py),
[startup caller](../08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py)
and [connector protocol](../08_Tooling/agent-os-execution-service/docs/CKR6_GITHUB_MCP_ONLY.md).
