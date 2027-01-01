# Evidence Ledger — LikeC4 overlay (Phase 2 Path A)

Pins: pins.json. Main b95ac8c0a2a83d45ab3d8ff42901d107de150f52; snapshot cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5. Zero RUNTIME-VERIFIED edges. Link check: link-check.txt + link-spotcheck.txt (301 URLs, all blob SHAs in pins; 64 line-cited files exist at pin with cited lines in range; symbol-at-line from slice MCP audits, not independently re-verified for every line).


---

# Phase 2 ledger — CKR6 views 01–03

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4441 `589b8aa3837c7f440cb5e8cd43c5be33763df6f8` (supersedes Phase 1 `0d80ab984e9b31946be6c71b6659eace9a212fae` — all #4441 bindings rebound, Phase 1 line numbers for host/prewrite/caller/task-start are superseded); #4377 `38600951ab3000623f2985f84fde32ec650af4d3` unchanged. Static audit only (GitHub MCP read tools); no PR/repo code executed. Zero RUNTIME-VERIFIED edges. ChatGPT preflight = GitHub connector + Actions; no MCP server modeled as existing.

## #4441 delta audit (0d80ab98 → 589b8aa3, one commit `589b8aa3` 'recheck newest request before receipt and first write')

- PR state at audit: open Draft, mergeable_state blocked, base branch tip now main `b95ac8c0`, 30 files +1677/−208 (Phase 1: 27 files +1172/−199 vs older base). New/expanded vs Phase 1 file list: `ckr6_mutation_gate.py` +35 (new `recheck_mutation_boundary`), `ckr6_producer_verification.py` now +20/−1, `host.py` +186/−27, `journal.py` +28, prewrite +20/−21, mutmut campaign +40, plus expanded tests (trusted-host +603). LikeC4 admission-map files from `3e9322c` remain absent at head (docs now name proposed view `ckr6_task_start_and_first_write` and pin snapshot comparison in `docs/AGENT_OS_LINKED_ARCHITECTURE.md`).
- F1 workflow allowlist: `.github/workflows/ckr6-lesson-delivery-mutmut.yml:15 @589b8aa3` allowlist includes 4441; campaign `ckr6-pr4441` targets expanded to prewrite_decision, spawn_worker, recheck_mutation_boundary, verify_producer, release_startup_worker. Exact-head CI at audit time was NOT green: 31 check runs, 30 returned (10 success, 14 skipped incl. aggregate gate, 3 failure — CKR6 focused independent QA, CKR6 mutation boundary gate, Plan CKR6 refresh — 3 in progress: PR4441 positive/negative mutmut, exact-ID baseline; 1 unreturned). Commit statuses 2/2 success. Green CI would not equal worker execution in any case.
- F2 prewrite newest-request race: CLOSED in source ordering. `prewrite_decision` (`ckr6_actions_prewrite.py:156`) now: verify_producer :179 → fresh run_gate :187 → selector recheck :197 → request-scope recheck :201 → PR binding recheck :207 → `recheck_mutation_boundary` :212 as last read before receipt :215. Phase 1 gap (new request after gate read not re-read) is addressed by the shared recheck; residual: admission linearizes at that final population read — a request posted after it is not excluded (docstring `ckr6_mutation_gate.py:794`), and recheck omits head_proposed_at relying on the earlier full run_gate in same call.
- F3 repeat gate reads: partially reduced, deliberately not eliminated. Immutable producer provenance is cached exact-key in-memory (`host.py:183,485-495`; `verify_producer` proven_result_comment_id `ckr6_producer_verification.py:104-109` skips only completed-run/jobs/artifact reads; age/selection/expected-result/exactly-one still fresh). Freshness reads still repeat per boundary: preflight_verdict green path runs full _verify_current, then edit/run/spawn re-run it (run_gate + recheck each time). That is the fail-closed design, at read cost.
- F4 worker slot: `reserve_startup_worker` before spawn (`host.py:637`, `journal.py:364`); release (`journal.py:368`) only when the reserving caller proves pre-spawn mode refusal (`host.py:642-650`); spawn exception/crash/launched stays burned. Release failure also stays burned.
- Host-race fix: `_verify_current` (`host.py:461-524`) journal ownership, selection coherence, producer proof, request/issue/PR rechecks after proof downloads, fresh run_gate, comment/PR equality, then recheck_mutation_boundary :519 as last read, then mode-enforcing check. Residual window: mode check after last population read; spawn path rechecks mode after reservation with slot release.
- GREEN/PENDING/BLOCKED: `preflight_verdict` `host.py:404` (pending/green/blocked/disabled/observe-only); caller `ckr6_startup_caller.py:232,257-268` reports BLOCKED default, PENDING stops, GREEN required for sufficient/not-needed, verified not-needed is GREEN with no worker dispatched; spawn failure with no proc resets report to BLOCKED :304.
- _require_preflight enforcement: `host.py:422-448` ENFORCE-always (not opt-in strict flag as on main), ceiling ENFORCE blocks mode-lowering, correlated result-consumed sufficient/not-needed + admits predicate + _verify_current. Callers edit :527, run :536, spawn_worker :608. Startup admission remains distinct from post-commit mutation gate (view 02 shows landing gate disconnected, no arrow).

## View 01 — connector request → canonical producer → verified result (13 elements, 10 edges)

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v01_chatgpt_connector` → `v01_composer` — procedural compose step in #4441 docs | PROPOSED | `08_Tooling/agent-os-execution-service/docs/CKR6_GITHUB_MCP_ONLY.md:UNKNOWN line @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/docs/CKR6_GITHUB_MCP_ONLY.md |
| `v01_composer` → `v01_request_comment` — composes envelope posted as owner comment | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_request_composer.py:27 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_request_composer.py#L27 |
| `v01_request_comment` → `v01_classify_job` — issue_comment gate actor+prefix | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6.yml:18 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6.yml#L18 |
| `v01_classify_job` → `v01_execute_job` — execute needs classify | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6.yml:72 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6.yml#L72 |
| `v01_execute_job` → `v01_producer` — runs ckr6_github_bridge module | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6.yml:166 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6.yml#L166 |
| `v01_producer` → `v01_result_comment` — posts result, binds attestation artifact | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6.yml:233 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6.yml#L233 |
| `v01_result_comment` → `v01_consumer` — consumer selects correlated bot result | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py:2025 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py#L2025 |
| `v01_consumer` → `v01_admits` — admission predicate on selected result | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py:2127 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py#L2127 |
| `v01_admits` → `v01_verify_producer` — #4441 producer proof rechecks admits | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_producer_verification.py:85 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_producer_verification.py#L85 |
| `v01_verify_producer` → `v01_verified_result` — verified result id returned or refuse | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_producer_verification.py:104 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_producer_verification.py#L104 |

## View 02 — exact-task admission → _require_preflight → first edit/worker (14 elements, 12 edges)

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v02_run_startup` → `v02_start_task` — caller starts exact task | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py:246 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py#L246 |
| `v02_start_task` → `v02_observe` — _run_task_start observes bounded poll | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:339 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L339 |
| `v02_run_startup` → `v02_preflight_verdict` — caller reads verdict after start | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py:257 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py#L257 |
| `v02_preflight_verdict` → `v02_verdict_state` — maps to GREEN/PENDING/BLOCKED report | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py:259 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py#L259 |
| `v02_preflight_verdict` → `v02_require_preflight` — green check calls full gate | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:416 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L416 |
| `v02_require_preflight` → `v02_verify_current` — ENFORCE gate rechecks currentness | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:445 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L445 |
| `v02_verify_current` → `v02_recheck` — last read before work proceeds | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:519 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L519 |
| `v02_require_preflight` → `v02_edit` — edit calls gate before write | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:527 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L527 |
| `v02_require_preflight` → `v02_run` — run calls gate before work callback | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:536 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L536 |
| `v02_require_preflight` → `v02_spawn_worker` — spawn calls gate before launch | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:608 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L608 |
| `v02_spawn_worker` → `v02_worker_slot` — reserve one-shot slot before spawn | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:637 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L637 |
| `v02_run_startup` → `v02_spawn_worker` — GREEN sufficient dispatches via gateway worker | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py:297 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py#L297 |

## View 03 — prewrite workflow → receipt guard → Scheduler claim → protected worker (16 elements, 15 edges)

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v03_selector` → `v03_prewrite_job` — selector gate on PR conversation | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:27 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6-prewrite.yml#L27 |
| `v03_prewrite_job` → `v03_prewrite_decision` — job runs ckr6_actions_prewrite module | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:63 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6-prewrite.yml#L63 |
| `v03_prewrite_decision` → `v03_verify_producer` — producer proof before gate | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:179 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L179 |
| `v03_prewrite_decision` → `v03_run_gate` — one fresh gate after producer proof | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:187 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L187 |
| `v03_prewrite_decision` → `v03_recheck` — newest-request recheck is last read | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:212 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L212 |
| `v03_prewrite_decision` → `v03_receipt` — issues admitted non-authorizing receipt | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:215 @589b8aa3` | https://github.com/Blummer92/agent-os/blob/589b8aa3837c7f440cb5e8cd43c5be33763df6f8/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L215 |
| `v03_receipt` → `v03_summary` — #4377 summary reads receipt, decides nothing | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:68 @38600951` | https://github.com/Blummer92/agent-os/blob/38600951ab3000623f2985f84fde32ec650af4d3/.github/workflows/agent-os-ckr6-prewrite.yml#L68 |
| `v03_summary` → `v03_receipt_guard` — #4377 test admission_rc before guard | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:71 @38600951` | https://github.com/Blummer92/agent-os/blob/38600951ab3000623f2985f84fde32ec650af4d3/.github/workflows/agent-os-ckr6-prewrite.yml#L71 |
| `v03_receipt` → `v03_receipt_guard` — guard validates receipt shape/flags | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:64 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6-prewrite.yml#L64 |
| `v03_prewrite_job` → `v03_claim_job` — needs success and flag true (conditional) | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:115 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6-prewrite.yml#L115 |
| `v03_claim_job` → `v03_protected_host` — job runs protected host module | SOURCE-DEFINED | `.github/workflows/agent-os-ckr6-prewrite.yml:173 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-ckr6-prewrite.yml#L173 |
| `v03_protected_host` → `v03_prewrite_decision` — re-runs decision, requires equality | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_protected_host.py:70 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_protected_host.py#L70 |
| `v03_protected_host` → `v03_scheduler_stage` — calls admitted coding stage | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_protected_host.py:82 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_protected_host.py#L82 |
| `v03_scheduler_stage` → `v03_executor` — via _execute_bound_task to Executor | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py:754 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py#L754 |
| `v03_executor` → `v03_protected_worker` — Executor.execute(task), runtime unverified | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py:766 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py#L766 |

## Disconnected endpoints (no arrow, by design) + evidence required

| Endpoint | Class | Evidence required |
|---|---|---|
| `v01_missing_intercept` | MISSING | Native host hook intercepting direct ChatGPT connector writes; #4441 docs state none exists. |
| `v01_unknown_context` | UNKNOWN | Correlated request/result/ChatGPT-session trace at pinned head proving result entered coding context. |
| `v02_mutation_gate_separate` | SOURCE-DEFINED (separate) | None for existence; landing gate must not be cited as startup admission. No arrow manufactured. |
| `v02_missing_runtime` | MISSING | Owner-authorized live protected-host run: correlated request/result/worker-delivery receipt at pinned head; activation currently OFF/Draft. |
| `v03_protected_worker` | UNKNOWN | End-to-end authorized run chain: enabled flag + enrolled runner + bindings + Scheduler claim + provider/worker receipt. |
| `v03_unknown_live` | UNKNOWN | Live `AGENT_OS_CKR6_PROTECTED_HOST_ENABLED` value, runner enrollment, environment reviewers, `/opt/agent-os/ckr6_host_bindings.py` existence. |
| `v03_missing_authority` | MISSING (by design) | Separate Scheduler claim + provider binding; receipt/comment alone never grants coding authority (flags false). |

## UNKNOWNs

- Exact-head CI final outcome at 589b8aa3 (3 failures + 3 in progress + 1 unreturned at audit time); whether failures are product or infra.
- Commits-behind / merge-base vs current main for #4441 and #4377 (base tip moved; merge-base not re-derived).
- Live protected-host flag/runner/environment/bindings; any runtime-verified host, claim, provider, or worker evidence (none obtained).
- Whether #4441 head moves again (volatile; re-pin before merge/QA claims).

---

# Phase 2 ledger — views 04–06 Independent QA
Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`, #4391 `2cba8f80a5ee8a3e74adafe5c79721918ff57cb4` Draft/blocked, #4417 `d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51` Draft/blocked. Evidence ceiling SOURCE-DEFINED; zero RUNTIME-VERIFIED / WORKFLOW-OBSERVED edges in model (PR CI/status below is not a QA dispatch). No PR/repo code executed.
## UNKNOWNs re-fetched Phase 2 (GitHub MCP read tools, 2026-12-20)
- RESOLVED #4391 combined status (`pull_request_read get_status`): `state=success`, sha=`2cba8f80…`, total_count=2 — AccessLint success (2026-12-20T19:34:35Z), `security/snyk (blummer92)` success (19:34:40Z). This does not supersede Phase 1 exact-head check runs (CodeQL + CKR6 mutation boundary gate failures, 1 in progress then); combined status ≠ check runs ≠ QA dispatch.- RESOLVED #4391 workflow YAML lines (`get_file_contents` @2cba8f80): dispatch L9, inputs L11/L15, permissions L20, jobs admit L31 / base L70 (needs L72) / head L111 (needs L113, head checkout L132) / assess L152 (needs L155, artifact upload name L206).- RESOLVED #4391 provenance/wrapper lines: `qa_dispatch_provenance.qualified_dispatch_run` L50; `autonomous_cli._qa_attest` L303, provenance call L319, `independent_qa_reader` L358, wrapper provenance call L407 (all @2cba8f80). Main `qa_v2_assignment_readback.resolve_verified_qa_for_pr` L32, exact-type check L48 @b95ac8c0.- REMAINING UNKNOWN: suite.sh line anchors; `qa_producer.qa_outcome_reader` exact line; main `qa_draft_readiness` exact line (~146 Phase 1) and `AGENT_OS_QA_DRAFT_READINESS` var value; hosted token sufficiency for #4417 status reads; main delta b95ac8c0→9102f4cc (live base Phase 1); qualification workflow YAML lines. Linked without `#L` where line unknown; never backfilled.
## View 04 — QA workflow dispatch → approved PR head → isolated base/head testing

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v04_dispatch` → `v04_admit_job` — SOURCE-DEFINED: workflow_dispatch starts admit | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:9 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L9 |
| `v04_approved_head` → `v04_admit_method` — SOURCE-DEFINED: expected_head_sha validated exact | SOURCE-DEFINED | `scripts/agent_os_independent_qa.py:85 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/scripts/agent_os_independent_qa.py#L85 |
| `v04_assignment` → `v04_admit_method` — SOURCE-DEFINED: owner assignment covers head | SOURCE-DEFINED | `scripts/agent_os_independent_qa.py:52 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/scripts/agent_os_independent_qa.py#L52 |
| `v04_admit_job` → `v04_admit_method` — SOURCE-DEFINED: runs admit command | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:68 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L68 |
| `v04_admit_job` → `v04_base_job` — SOURCE-DEFINED: needs admit, admission gate | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:72 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L72 |
| `v04_admit_job` → `v04_head_job` — SOURCE-DEFINED: needs admit, admission gate | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:113 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L113 |
| `v04_base_job` → `v04_suite` — SOURCE-DEFINED: suite on base_sha | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:101 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L101 |
| `v04_head_job` → `v04_suite` — SOURCE-DEFINED: suite on head_sha isolated | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:142 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L142 |
| `v04_base_job` → `v04_assess_job` — SOURCE-DEFINED: needs base artifact | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:155 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L155 |
| `v04_head_job` → `v04_assess_job` — SOURCE-DEFINED: needs head artifact | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:155 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L155 |
| `v04_assess_job` → `v04_judge` — SOURCE-DEFINED: assess recomputes, judges | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:200 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L200 |
| `v04_judge` → `v04_assessment` — SOURCE-DEFINED: verdict into assessment | SOURCE-DEFINED | `scripts/agent_os_independent_qa.py:169 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/scripts/agent_os_independent_qa.py#L169 |
| `v04_assessment` → `v04_artifact` — SOURCE-DEFINED: uploads assessment.json | SOURCE-DEFINED | `.github/workflows/agent-os-independent-qa.yml:206 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/.github/workflows/agent-os-independent-qa.yml#L206 |

## View 05 — QA run/artifacts → protected signer → durable QA-v2 record → authenticated reader

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v05_artifact` → `v05_qa_attest` — SOURCE-DEFINED: host reads pinned artifact | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py:303 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py#L303 |
| `v05_qa_attest` → `v05_provenance` — SOURCE-DEFINED: read_run provenance guard #4391 | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py:319 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py#L319 |
| `v05_qa_attest` → `v05_attest` — SOURCE-DEFINED: qa-attest calls producer | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py:303 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py#L303 |
| `v05_attest` → `v05_signer` — SOURCE-DEFINED: producer signs result | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py:178 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py#L178 |
| `v05_signer` → `v05_record` — SOURCE-DEFINED: signed QA-v2 record | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py:226 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py#L226 |
| `v05_attest` → `v05_store` — SOURCE-DEFINED: insert-once put | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py:178 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py#L178 |
| `v05_store` → `v05_record` — SOURCE-DEFINED: persists record | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py:76 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py#L76 |
| `v05_store` → `v05_qa_outcome_reader` — SOURCE-DEFINED: store-backed reader factory | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py:UNKNOWN @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py |
| `v05_qa_outcome_reader` → `v05_reader` — SOURCE-DEFINED: constructs authenticated reader | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py:UNKNOWN @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_producer.py |
| `v05_reader` → `v05_outcome` — SOURCE-DEFINED: returns verified outcome | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py:96 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py#L96 |
| `v05_wrapped_reader` → `v05_provenance` — SOURCE-DEFINED: wrapper provenance check #4391 | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py:407 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py#L407 |
| `v05_wrapped_reader` → `v05_outcome` — SOURCE-DEFINED: re-authenticate, snapshot #4391 | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py:358 @2cba8f80` | https://github.com/Blummer92/agent-os/blob/2cba8f80a5ee8a3e74adafe5c79721918ff57cb4/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_cli.py#L358 |

## View 06 — QA-v2 → CKR5 → qualified learning review, independent publication

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v06_validation_job` → `v06_probe` — SOURCE-DEFINED: workflow_run probe, var-gated | SOURCE-DEFINED | `.github/workflows/agent-os-notion-lessons-write.yml:UNKNOWN @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/.github/workflows/agent-os-notion-lessons-write.yml |
| `v06_probe` → `v06_aggregate` — SOURCE-DEFINED: aggregate gate #4417 | SOURCE-DEFINED | `scripts/agent_os_notion_lessons_write/qa_readiness.py:56 @d6ef2029` | https://github.com/Blummer92/agent-os/blob/d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51/scripts/agent_os_notion_lessons_write/qa_readiness.py#L56 |
| `v06_aggregate` → `v06_required_check` — SOURCE-DEFINED: trusted aggregate status | SOURCE-DEFINED | `scripts/agent_os_notion_lessons_write/qa_readiness.py:21 @d6ef2029` | https://github.com/Blummer92/agent-os/blob/d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51/scripts/agent_os_notion_lessons_write/qa_readiness.py#L21 |
| `v06_probe` → `v06_resolve` — SOURCE-DEFINED: optional ports, unwired in main() | SOURCE-DEFINED | `scripts/agent_os_notion_lessons_write/qa_readiness.py:56 @d6ef2029` | https://github.com/Blummer92/agent-os/blob/d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51/scripts/agent_os_notion_lessons_write/qa_readiness.py#L56 |
| `v06_resolve` → `v06_exact_reader` — SOURCE-DEFINED: requires exact reader type | SOURCE-DEFINED | `scripts/agent_os_notion_lessons_write/qa_v2_assignment_readback.py:48 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/qa_v2_assignment_readback.py#L48 |
| `v06_exact_reader` → `v06_outcome` — SOURCE-DEFINED: authenticated verified outcome | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py:96 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/qa_attestation.py#L96 |
| `v06_resolve` → `v06_observation` — SOURCE-DEFINED: observation only, no proposal | SOURCE-DEFINED | `scripts/agent_os_notion_lessons_write/qa_readiness.py:56 @d6ef2029` | https://github.com/Blummer92/agent-os/blob/d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51/scripts/agent_os_notion_lessons_write/qa_readiness.py#L56 |
| `v06_outcome` → `v06_intake` — SOURCE-DEFINED: host-installed composition only | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py:130 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py#L130 |
| `v06_intake` → `v06_decision` — SOURCE-DEFINED: capture and lesson decision | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py:130 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py#L130 |
| `v06_decision` → `v06_staged` — SOURCE-DEFINED: staged, publication not authorized | SOURCE-DEFINED | `08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py:32 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/learning.py#L32 |

## Disconnected endpoints (no arrow, by design)

| Endpoint | View | Evidence required |
|---|---|---|
| `v04_missing_dispatcher` MISSING automatic dispatcher | 04 | Dispatcher source per governed task + replay-safe scheduling + real dispatch receipt. Manual workflow_dispatch only in #4391. |
| `v04_missing_real_run` MISSING real dispatch run on main | 04 | Workflow merged to protected main + real run/job/artifact ids. PR CI/status is not this. |
| `v05_missing_host` MISSING deployed signer/store host | 05 | Host deployment receipt: key custody, pinned workflow id/job name, durable store provisioning/cross-run access, sweep schedule. |
| `v05_missing_real_record` MISSING real signed record + readback | 05 | Real dispatch artifact → signed QA-v2 record → authenticated readback ids (fixtures/synthetic only today). Artifact existence ≠ signer authority (unsigned). |
| `v06_wrapped_reader` + `v06_missing_adapter` unowned seam | 06 | #4417/`resolve_verified_qa_for_pr` requires exact-type `AuthenticatedQAOutcomeReader` (main L48); #4391 `independent_qa_reader` is a plain callable (L358). Adapter exposing exact type with provenance inside, or contract change. No arrow drawn. |
| `v06_missing_catalog` MISSING trusted catalog + stage ports | 06 | Host-installed trusted complete catalog + stage store + staged proposal receipt; ports unwired in #4417 `main()`. |
| `v06_publication` MISSING separate owner publication authority | 06 | Separate owner grant + publication receipt. Disconnected endpoint; neither PR wires/authorizes publication; staged report has `publication_authorized: False`. |

Counts: v04 14 elements / 13 relations; v05 13 elements / 12 relations; v06 15 elements / 10 relations. Total 42 elements, 35 relations, all SOURCE-DEFINED; 7 disconnected MISSING endpoints (plus v06 wrapped reader isolated from resolve/adapter).

---

# Phase 2 ledger — views 07/08/11/12 (slice C)

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4374 `7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c` Draft/dirty; #4286 `91bbc949d4b4a7fa9d2508a5e507910de3656ec4` Draft/blocked; #3939 `b29b12cd7ddb7300072c7cdd689477829dad9e5d` Draft/dirty.

Phase 1 MCP-429 UNKNOWNs re-fetched 2026-12-20 via GitHub MCP read tools (no 429): #4374 full changed-file list = 27 files; #3939 = 24 files; #3939 commit status = success, 2 statuses (AccessLint success, security/snyk success, 2026-12-09) — static/security only, functional CI still UNKNOWN. Also completed #4286 list = 10 files; #4286 ∩ #3939 changed files = empty (verified set intersection), neither references the other. No PR/repo code executed; no GitHub writes.

Classes: SOURCE-DEFINED = static call/guard at pin; PROPOSED = unmerged PR-head source/body; WORKFLOW-OBSERVED = CI seen (ledger only, no arrow); MISSING/UNKNOWN = disconnected endpoint, no arrow; RUNTIME-VERIFIED = none in this slice.


## 07 — Verified failed CI to CKR6 repair admission to ModelGateway

Evidence ceiling: main admission/gateway SOURCE-DEFINED; #4374 chain PROPOSED at Draft/dirty head 7c899f2c; host bindings, publisher grant and live canary MISSING (disconnected); zero runtime-verified edges.

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v07_verified_ci_failure` → `v07_maybe_debug_failed_ci` — Verified failed CI run (current head) -> Ckr6AutonomyService._maybe_debug_failed_ci | PROPOSED | CKR6_PRODUCTION.md:219 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/docs/CKR6_PRODUCTION.md#L219 |
| `v07_maybe_debug_failed_ci` → `v07_bind_ci_debugging_callback` — Ckr6AutonomyService._maybe_debug_failed_ci -> bind_ci_debugging_callback | PROPOSED | continuation.py:102 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/continuation.py#L102 |
| `v07_bind_ci_debugging_callback` → `v07_on_ci_run_completed` — bind_ci_debugging_callback -> TrustedCoderHost.on_ci_run_completed | PROPOSED | autonomous_service.py:747 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L747 |
| `v07_on_ci_run_completed` → `v07_trusted_ci_failure_source` — TrustedCoderHost.on_ci_run_completed -> TrustedCIFailureSource | PROPOSED | host.py:554 def @7c899f2c (call line UNKNOWN) | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L554 |
| `v07_trusted_ci_failure_source` → `v07_verified_debugging_failure` — TrustedCIFailureSource -> VerifiedDebuggingFailure | PROPOSED | ci_failure_source.py:120 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/ci_failure_source.py#L120 |
| `v07_on_ci_run_completed` → `v07_failed_repair_admission` — TrustedCoderHost.on_ci_run_completed -> FailedRepairAdmissionRecord | PROPOSED | CKR6_PRODUCTION.md:231 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/docs/CKR6_PRODUCTION.md#L231 |
| `v07_failed_repair_admission` → `v07_gateway_still_current` — FailedRepairAdmissionRecord -> ModelGateway._still_current | SOURCE-DEFINED | gateway.py:173 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_model_gateway/gateway.py#L173 |
| `v07_gateway_still_current` → `v07_gateway_admitted_prompt` — ModelGateway._still_current -> ModelGateway._admitted_prompt | SOURCE-DEFINED | gateway.py:187 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_model_gateway/gateway.py#L187 |
| `v07_gateway_admitted_prompt` → `v07_ci_repair_stage` — ModelGateway._admitted_prompt -> run_verified_ci_repair_stage | PROPOSED | ckr6_scheduler_dispatch.py:679 def @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py#L679 |
| `v07_on_ci_run_completed` → `v07_journal_ci_repair` — TrustedCoderHost.on_ci_run_completed -> record_ci_repair_once / read_ci_repair | PROPOSED | journal.py:261 def @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/journal.py#L261 |
| `v07_ci_repair_stage` → `v07_publish_verified_repair` — run_verified_ci_repair_stage -> publish_verified_repair_result | PROPOSED | ckr6_scoped_publisher.py:172 def @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scoped_publisher.py#L172 |

Disconnected endpoints (no arrow):

- **MISSING: owner-installed host bindings** (#missing) — Evidence required: installed /opt/agent-os/ckr6_host_bindings.py ports (approved REPAIR task + on_verified_ci_failure). PR body: outside checkout, not installed. https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/docs/CKR6_PRODUCTION.md#L270
- **MISSING: publisher process + fresh owner grant** (#missing) — Evidence required: separate publisher process/credential and a fresh owner grant for the exact settled repair. None evidenced. https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scoped_publisher.py#L172
- **MISSING: live red-to-green canary** (#missing) — Evidence required: live red CI to lesson to Claude repair to CAS publication to terminal green receipt; ckr6-request-missing, canary not run.

Elements: `v07_verified_ci_failure`, `v07_maybe_debug_failed_ci`, `v07_bind_ci_debugging_callback`, `v07_on_ci_run_completed`, `v07_trusted_ci_failure_source`, `v07_verified_debugging_failure`, `v07_failed_repair_admission`, `v07_gateway_still_current`, `v07_gateway_admitted_prompt`, `v07_ci_repair_stage`, `v07_journal_ci_repair`, `v07_publish_verified_repair`, `v07_missing_host_bindings`, `v07_missing_publisher_grant`, `v07_missing_live_canary`

## 08 — Scheduler claim, guided worker, bounded retry, settlement

Evidence ceiling: main Scheduler calls SOURCE-DEFINED (AST/call-site); #4374 original-head publication PROPOSED; live guided-worker execution MISSING; runtime_verified=False in source.

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v08_executor_execute` → `v08_acquire_lease` — Executor.execute -> Executor._acquire_lease | SOURCE-DEFINED | executor.py:238 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L238 |
| `v08_acquire_lease` → `v08_try_claim_execution` — Executor._acquire_lease -> SQLiteRepository.try_claim_execution | SOURCE-DEFINED | executor.py:575 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L575 |
| `v08_executor_execute` → `v08_execute_claimed` — Executor.execute -> Executor._execute_claimed | SOURCE-DEFINED | executor.py:244 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L244 |
| `v08_execute_claimed` → `v08_adapter_execute_claimed` — Executor._execute_claimed -> GovernedCodingWorkerTaskAdapter.execute_claimed | SOURCE-DEFINED | executor.py:326 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L326 |
| `v08_adapter_execute_claimed` → `v08_reserve_launch` — GovernedCodingWorkerTaskAdapter.execute_claimed -> SQLiteRepository.reserve_coding_worker_launch | SOURCE-DEFINED | scheduler_coding_worker_adapter.py:171 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/scheduler_coding_worker_adapter.py#L171 |
| `v08_adapter_execute_claimed` → `v08_worker_stage` — GovernedCodingWorkerTaskAdapter.execute_claimed -> _execute_worker_stage (guided worker) | SOURCE-DEFINED | scheduler_coding_worker_adapter.py:180 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/scheduler_coding_worker_adapter.py#L180 |
| `v08_execute_claimed` → `v08_settle` — Executor._execute_claimed -> Executor._settle | SOURCE-DEFINED | executor.py:343 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L343 |
| `v08_settle` → `v08_persist_task` — Executor._settle -> Executor._persist_task | SOURCE-DEFINED | executor.py:543 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L543 |
| `v08_persist_task` → `v08_update_claimed_task` — Executor._persist_task -> SQLiteRepository.update_claimed_task | SOURCE-DEFINED | executor.py:556 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py#L556 |
| `v08_adapter_reconcile` → `v08_settle_unconfirmed` — GovernedCodingWorkerTaskAdapter.reconcile -> SQLiteRepository.settle_unconfirmed_execution | SOURCE-DEFINED | scheduler_coding_worker_adapter.py:297 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/scheduler_coding_worker_adapter.py#L297 |
| `v08_publish_verified_repair` → `v08_publish_settled_result` — publish_verified_repair_result -> _publish_settled_result (shared writer, Git ref CAS) | PROPOSED | ckr6_scoped_publisher.py:299 @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scoped_publisher.py#L299 |

Disconnected endpoints (no arrow):

- **MISSING: live guided-worker execution receipt** (#missing) — Evidence required: production host/DB identity plus a real claim-to-settlement receipt. Internals: runtime_verified=False. https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_architecture_scheduler_internals.py#L558

Elements: `v08_executor_execute`, `v08_acquire_lease`, `v08_try_claim_execution`, `v08_execute_claimed`, `v08_adapter_execute_claimed`, `v08_reserve_launch`, `v08_worker_stage`, `v08_settle`, `v08_persist_task`, `v08_update_claimed_task`, `v08_adapter_reconcile`, `v08_settle_unconfirmed`, `v08_publish_verified_repair`, `v08_publish_settled_result`, `v08_missing_live_worker`

## 11 — Codespaces identity, authorized task, host custody

Evidence ceiling: main transport/pilot SOURCE-DEFINED; #4286 identity and #3939 custody PROPOSED at Draft heads, file-disjoint with NO cross-reference arrow; #4286 grants no CKR6/Scheduler authority; authorized caller, custody handoff and Gate2 MISSING.

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v11_repo_identity_constants` → `v11_codespace_candidate` — REPOSITORY / APPROVED_OWNER / validated root -> CodespaceCandidate (exact-one qualified) | SOURCE-DEFINED | transport.py:129 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_execution_interface/codespaces_orchestrator_transport.py#L129 |
| `v11_default_list_candidates` → `v11_codespace_candidate` — default_list_candidates -> CodespaceCandidate (exact-one qualified) | SOURCE-DEFINED | transport.py:461 def @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_execution_interface/codespaces_orchestrator_transport.py#L461 |
| `v11_repository_identity` → `v11_fail_closed_listing` — validate_repository_issue (#4286) -> Fail-closed Codespaces listing (#4286) | PROPOSED | repository_identity.py:16 @91bbc949 | https://github.com/Blummer92/agent-os/blob/91bbc949d4b4a7fa9d2508a5e507910de3656ec4/scripts/agent_os_execution_interface/repository_identity.py#L16 |
| `v11_fail_closed_listing` → `v11_default_list_candidates` — Fail-closed Codespaces listing (#4286) -> default_list_candidates | PROPOSED | transport.py:485 @91bbc949 | https://github.com/Blummer92/agent-os/blob/91bbc949d4b4a7fa9d2508a5e507910de3656ec4/scripts/agent_os_execution_interface/codespaces_orchestrator_transport.py#L485 |
| `v11_fixed_codespace_pilot` → `v11_codespace_candidate` — fixed_codespace_pilot FIXED_ARGV -> CodespaceCandidate (exact-one qualified) | SOURCE-DEFINED | fixed_codespace_pilot.py:232 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_execution_interface/fixed_codespace_pilot.py#L232 |
| `v11_custody_capture` → `v11_authorized_validation` — capture_approved_candidate_custody (#3939) -> run_authorized_validation (#3939) | PROPOSED | host_ingress.py:632 def @b29b12cd | https://github.com/Blummer92/agent-os/blob/b29b12cd7ddb7300072c7cdd689477829dad9e5d/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/host_ingress.py#L632 |
| `v11_dependency_readiness` → `v11_authorized_validation` — record_codespaces_dependency_readiness (#3939) -> run_authorized_validation (#3939) | PROPOSED | host_ingress.py:981 def @b29b12cd | https://github.com/Blummer92/agent-os/blob/b29b12cd7ddb7300072c7cdd689477829dad9e5d/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/host_ingress.py#L981 |

Disconnected endpoints (no arrow):

- **EXTERNAL boundary: #4286 grants no CKR6/Scheduler authority** (#proposed) — PR #4286 body explicitly: no routing/CKR6/Scheduler/lease/merge/GitHub-write authority changes. Disconnected by design; no arrow into Scheduler or #3939.
- **HOST10 receipt invariants (test-only, #3939)** (#proposed) — PR #3939 consolidated test-only invariants from #3952; not live receipts. https://github.com/Blummer92/agent-os/blob/b29b12cd7ddb7300072c7cdd689477829dad9e5d/tests/agent_os_execution_interface/test_host10_receipt_invariants.py#L77
- **MISSING: live authorized task caller** (#missing) — Evidence required: in-repo/live caller holding lane admission and routing decision invoking the transport. Only injected-caller contract evidenced.
- **MISSING: Scheduler/host custody handoff** (#missing) — Evidence required: accepted custody plus a Scheduler-to-Codespaces custody handoff receipt. Transport owns no Scheduler/lease authority.
- **MISSING: qualified host + live Gate2 receipt** (#missing) — Evidence required: qualified-host checks, current authorization, separately authorized live Gate2 receipt. D61 open per #3939 body.

Elements: `v11_repo_identity_constants`, `v11_codespace_candidate`, `v11_default_list_candidates`, `v11_repository_identity`, `v11_fail_closed_listing`, `v11_no_authority_boundary`, `v11_fixed_codespace_pilot`, `v11_custody_capture`, `v11_dependency_readiness`, `v11_authorized_validation`, `v11_host10_receipt_tests`, `v11_missing_authorized_task`, `v11_missing_scheduler_custody`, `v11_missing_gate2`

## 12 — Cross-run durable state, claims, recovery, deployment

Evidence ceiling: SQLite guards/recovery SOURCE-DEFINED on main; #4374 journal and #3939 terminal disposition PROPOSED; runtime/cross-runner/provider verified=False in source; no managed DB or GitHub claim backend; deployment UNKNOWN.

| Edge | Class | Source (path:line @sha8) | URL |
|---|---|---|---|
| `v12_try_claim` → `v12_sqlite_tasks_state` — try_claim_execution (one-winner claim) -> SQLite tasks table (claim token, retry_count, payload) | SOURCE-DEFINED | sqlite_repository.py:904 def @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py#L904 |
| `v12_reserve_launch` → `v12_sqlite_tasks_state` — reserve_coding_worker_launch (one-use) -> SQLite tasks table (claim token, retry_count, payload) | SOURCE-DEFINED | sqlite_repository.py:1072 def @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py#L1072 |
| `v12_update_claimed_fence` → `v12_sqlite_tasks_state` — update_claimed_task fence (retry bound) -> SQLite tasks table (claim token, retry_count, payload) | SOURCE-DEFINED | sqlite_repository.py:1021 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py#L1021 |
| `v12_read_unconfirmed` → `v12_adapter_reconcile` — read_unconfirmed_coding_worker_claim -> adapter.reconcile (independent readback) | SOURCE-DEFINED | ckr6_scheduler_dispatch.py:371 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py#L371 |
| `v12_adapter_reconcile` → `v12_settle_unconfirmed` — adapter.reconcile (independent readback) -> settle_unconfirmed_execution (same-token CAS) | SOURCE-DEFINED | scheduler_coding_worker_adapter.py:297 @b95ac8c0 | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/scheduler_coding_worker_adapter.py#L297 |
| `v12_ci_repair_journal` → `v12_read_unconfirmed` — CI repair journal record (#4374) -> read_unconfirmed_coding_worker_claim | PROPOSED | journal.py:276 read_ci_repair @7c899f2c | https://github.com/Blummer92/agent-os/blob/7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/journal.py#L276 |

Disconnected endpoints (no arrow):

- **record_terminal_disposition (host-local lease, #3939)** (#proposed) — PR #3939 durable terminal record in host-local lease adapter; blocks reacquisition after restart (tests). https://github.com/Blummer92/agent-os/blob/b29b12cd7ddb7300072c7cdd689477829dad9e5d/08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/host_local_lease_adapter.py#L444
- **UNKNOWN: runtime/cross-runner/provider verified=False** (#unknown) — Main internals source flags: runtime_verified, cross_runner_claim_verified, provider_delivery_verified, execution_authorized all False. https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_architecture_scheduler_internals.py#L558
- **MISSING: managed DB claim backend** (#missing) — Evidence required: implemented and deployed managed DB. Internals: no managed DB implemented or deployed; independent local copies unsafe. https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_architecture_scheduler_internals.py#L564
- **MISSING: GitHub-native claim backend** (#missing) — Evidence required: implemented and deployed GitHub-native claim backend with cross-runner receipts. None implemented per internals. https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_architecture_scheduler_internals.py#L564
- **UNKNOWN: deployment boundary (host, DB file, copies)** (#unknown) — Evidence required: which host process, which DB file, shared vs local copies, publisher/host-binding deployment receipts. None retrieved.
- **MISSING: live cross-run recovery receipt** (#missing) — Evidence required: real restart/cross-runner recovery settling an unconfirmed claim without relaunch. Source guards only.

Elements: `v12_sqlite_tasks_state`, `v12_try_claim`, `v12_reserve_launch`, `v12_read_unconfirmed`, `v12_adapter_reconcile`, `v12_settle_unconfirmed`, `v12_update_claimed_fence`, `v12_ci_repair_journal`, `v12_terminal_disposition`, `v12_unverified_flags`, `v12_missing_managed_db`, `v12_missing_github_claim_backend`, `v12_unknown_deployment`, `v12_missing_recovery_receipt`

## Workflow-observed (no arrows drawn)

- #4374 @7c899f2c: CodeQL + Analyze success, CodeRabbit skipped; AccessLint/Snyk success. Functional/aggregate CI UNKNOWN from retrieval — not green.
- #4286 @91bbc949: 16 success / 5 skipped / 3 failure (CKR6 exact-ID baseline x2, mutation boundary x1). Exact head red.
- #3939 @b29b12cd: CodeQL + Analyze success, CodeRabbit skipped; status re-fetch: AccessLint + Snyk success (2026-12-09). Functional CI UNKNOWN.

## Remaining UNKNOWNs

- #4374/#3939 exact-head functional CI; connecting call lines marked UNKNOWN in table above (def-line cited).
- Deployment: trusted host process, producer runner, publisher process/credential, /opt/agent-os bindings, qualified Codespaces host, Scheduler host/DB location and shared-vs-local copies.
- Cross-run/cross-host claim safety; multi-host Scheduler safety; live authorized-task caller for Codespaces transport.


---

# Phase 2 ledger — views 09–10 CKR2 (slice D)

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4115
`42e4db261b86ec4d5da5819a0152e5dc04419577` Ready/dirty; #4416
`bca04912043ac0d953576c56420144e69a49cd96` Draft/HOLD (F2 five RED semantic
tests intact — noted, not fixed/greened); #4414
`11ea523625e153206e77ac70432ddf8e93f6735d` Ready/clean.
Model: `model/views-09-10-ckr2.c4` (29 elements, 23 relations,
2 views). Validate: `npx --yes likec4@1.61.1 validate --max-warnings 0` on
`phase2/model/` (specification.c4 + fragments) — **Valid**.
Evidence ceiling: source-defined + workflow-observed only; **zero
runtime-verified edges**; no repo/PR code executed.
Line refs marked approx in the .c4 come from Phase 1 read-offset ranges at the
main pin; PR-head lines are exact from Phase 1 patches. Lines marked UNKNOWN
link the file without `#L`.

## View 09 — candidate normalization → relevance decision → abstention/hard negatives

| Edge | Class | Source | URL |
|---|---|---|---|
| `v09_live_row` → `v09_normalize` — SOURCE-DEFINED: bounded live-row mapping, fail-closed skips | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py:1 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py#L1 |
| `v09_normalize` → `v09_bound` — SOURCE-DEFINED: normalized candidates enter five-identity bound | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py:433 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py#L433 |
| `v09_bound` → `v09_match` — SOURCE-DEFINED: bound narrows via _match_candidate | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py:433 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py#L433 |
| `v09_select` → `v09_match` — SOURCE-DEFINED: per-candidate _match_candidate | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:443 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L443 |
| `v09_match` → `v09_applicability` — SOURCE-DEFINED: structured applicability evaluated first | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:1440 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L1440 |
| `v09_applicability` → `v09_abstain` — SOURCE-DEFINED: exclusion veto / definition-case abstention | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:1271 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L1271 |
| `v09_select` → `v09_abstain` — SOURCE-DEFINED: no ranked candidate -> INSUFFICIENT; holds -> MANUAL_REVIEW | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:443 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L443 |
| `v09_select` → `v09_basis` — SOURCE-DEFINED: reasons classified to caller-visible basis (observational) | SOURCE-DEFINED (`#source_defined`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py (line UNKNOWN) @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py |
| `v09_lesson_test` → `v09_match` — SOURCE-DEFINED (PR #4115 only): bucket-2 mechanism after structured cases | SOURCE-DEFINED (PR #4115 only) (`#candidate`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:1452 @42e4db26` | https://github.com/Blummer92/agent-os/blob/42e4db261b86ec4d5da5819a0152e5dc04419577/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L1452 |
| `v09_hard_negatives` → `v09_lesson_test` — SOURCE-DEFINED (fixture tests, not run): hard negatives abstain | SOURCE-DEFINED (fixture tests, not run) (`#candidate`) | PR #4115 (full test path UNKNOWN; basename in Phase 1) | https://github.com/Blummer92/agent-os/pull/4115 |
| `v09_signals` → `v09_applicability` — SOURCE-DEFINED (PR #4416 plumbing): parse-once shared request signals | SOURCE-DEFINED (PR #4416 plumbing) (`#candidate`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:1313 @bca04912` | https://github.com/Blummer92/agent-os/blob/bca04912043ac0d953576c56420144e69a49cd96/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L1313 |
| `v09_signals` → `v09_match` — SOURCE-DEFINED (PR #4416 plumbing): _match_candidate signature change (overlap) | SOURCE-DEFINED (PR #4416 plumbing) (`#candidate`) | `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py:1471 @bca04912` | https://github.com/Blummer92/agent-os/blob/bca04912043ac0d953576c56420144e69a49cd96/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L1471 |
| `v09_qualify` → `v09_normalize` — SOURCE-DEFINED: reviewed fields projected through CKR11 normalizer | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/relevance_qualification.py:140 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/relevance_qualification.py#L140 |
| `v09_qualify` → `v09_select` — SOURCE-DEFINED: offline positives/hard negatives via selector | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/relevance_qualification.py:140 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/relevance_qualification.py#L140 |

Overlap shown in-model: `v09_lesson_test` (#4115 matcher) and `v09_signals`
(#4416 plumbing) both bind into `v09_match`/`v09_applicability` — the shared
`_match_candidate` surface. Textual mergeability would not prove semantic
compatibility; combined-selector requalification under single ownership is
required (Phase 1). #4416 plumbing reaches the applicability path but the F2
semantic endpoint stays disconnected (below).

## View 10 — reviewed lesson → approved catalog → protected Notion writer

| Edge | Class | Source | URL |
|---|---|---|---|
| `v10_reviewed` → `v10_catalog_4115` — SOURCE-DEFINED (PR #4115 only): six inert catalog entries | SOURCE-DEFINED (PR #4115 only) (`#candidate`) | `scripts/agent_os_notion_lessons_write/catalog.py:1211 @42e4db26` | https://github.com/Blummer92/agent-os/blob/42e4db261b86ec4d5da5819a0152e5dc04419577/scripts/agent_os_notion_lessons_write/catalog.py#L1211 |
| `v10_reviewed` → `v10_catalog_4414` — SOURCE-DEFINED (PR #4414 only): LL-39 Supporting Cases entry | SOURCE-DEFINED (PR #4414 only) (`#candidate`) | `scripts/agent_os_notion_lessons_write/catalog.py:1348 @11ea5236` | https://github.com/Blummer92/agent-os/blob/11ea523625e153206e77ac70432ddf8e93f6735d/scripts/agent_os_notion_lessons_write/catalog.py#L1348 |
| `v10_catalog_main` → `v10_admit` — SOURCE-DEFINED: entry_for lookup; only on-main entries admissible | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/admission.py:52 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/admission.py#L52 |
| `v10_owner` → `v10_admit` — SOURCE-DEFINED: owner-only unedited notion-write command admits | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/admission.py:36 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/admission.py#L36 |
| `v10_admit` → `v10_runner` — SOURCE-DEFINED: admission then execute-phase re-verification | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/runner.py:54 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/runner.py#L54 |
| `v10_runner` → `v10_writer` — SOURCE-DEFINED: one writer call after re-verification + receipt | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/runner.py:54 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/runner.py#L54 |
| `v10_runner` → `v10_clients` — SOURCE-DEFINED: injects catalog-route or approved-draft client | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/runner.py:94 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/runner.py#L94 |
| `v10_writer` → `v10_notion` — SOURCE-DEFINED: one create/update + exact readback; protected fields unsent | SOURCE-DEFINED (`#source_defined`) | `scripts/agent_os_notion_lessons_write/writer.py:1 @b95ac8c0` | https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/writer.py#L1 |
| `v10_catalog_4414` → `v10_ci_4414` — WORKFLOW-OBSERVED: 36 runs, 20 success, 16 skipped, 0 failures | WORKFLOW-OBSERVED (`#workflow_observed`) | PR #4414 (full test path UNKNOWN; basename in Phase 1) | https://github.com/Blummer92/agent-os/pull/4414 |

No arrow exists from `v10_catalog_4115`/`v10_catalog_4414` to
`v10_catalog_main`, `v10_owner`, or `v10_notion`: entries are not on main and
**merging grants NO Notion authority** — the separate owner
`/agent-os notion-write` endpoint (`v10_owner`) is disconnected from catalog
merge by design. `v10_publisher` is likewise disconnected (registers/enables
no deployment).

#4414 exact-head CI re-fetched 2026-12-20 via MCP `pull_request_read`
`get_check_runs` (perPage=100): **36 check runs — 20 success, 16 skipped,
0 failures**, incl. `CKR6 mutation boundary gate` success, `Agent OS aggregate
gate` success, `Run validation plan` success (latest completed
2026-12-20T19:24:26Z). This replaces Phase 1's UNKNOWN (HTTP 429) for CI only;
it is workflow-observed, not runtime proof, and grants no merge/publication
authority. Duplicate check names indicate two workflow runs at the head.

## Disconnected endpoints + evidence required

| Element | Class | Evidence required |
|---|---|---|
| `v09_f2_missing` — MISSING: F2 generic-relevance semantic decision | `#missing` | MISSING endpoint, no arrow: five ordinary RED F2 tests in #4416 remain failing; #4054 label protocol unratified. Evidence required: ratified policy/labels + implementation passing the five cases unchanged. Source: `docs/qa/ckr2-4416-mutation-ledger.md:191 @bca04912` — https://github.com/Blummer92/agent-os/blob/bca04912043ac0d953576c56420144e69a49cd96/docs/qa/ckr2-4416-mutation-ledger.md#L191 |
| `v09_f2_proposed` — PROPOSED: mechanism-evidence qualification | `#proposed` | PROPOSED, NOT RATIFIED (#4416 doc): R1/R2/custodian/issuer, frozen gold labels. No arrow: proposal authorizes nothing. Source: `docs/qa/ckr2-4416-f2-mechanism-qualification-proposal.md:1 @bca04912` — https://github.com/Blummer92/agent-os/blob/bca04912043ac0d953576c56420144e69a49cd96/docs/qa/ckr2-4416-f2-mechanism-qualification-proposal.md#L1 |
| `v09_runtime_unknown` — UNKNOWN: production delivery / coding effect | `#unknown` | UNKNOWN endpoint, no arrow: no live run, provider, or host evidence in scope; CI is workflow-observed only. Evidence required: runtime receipt from a real delivery. Source: PR #4416 (full test path UNKNOWN; basename in Phase 1) — https://github.com/Blummer92/agent-os/pull/4416 |
| `v10_missing_authority` — MISSING: merge grants NO Notion authority | `#missing` | MISSING by design, no arrow: catalog merge authorizes content only; separate owner /agent-os notion-write endpoint stays disconnected until owner command. Source: `docs/3305-lessons-learned-write-route.md:54 @b95ac8c0` — https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/docs/3305-lessons-learned-write-route.md#L54 |
| `v10_missing_entries` — MISSING: PR entries on main / live Notion rows | `#missing` | MISSING endpoint, no arrow: #4115/#4414 entries absent from main catalog; no owner command evidenced. Evidence required: merge + owner command + exact readback. Source: `scripts/agent_os_notion_lessons_write/catalog.py:72 @b95ac8c0` — https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/catalog.py#L72 |
| `v10_publisher` — protected_publisher.py (separate lane) | `#source_defined` | Main: protected startup/drain adapter for one create lane; registers/enables no deployment. Disconnected: no arrow by design. Source: `scripts/agent_os_notion_lessons_write/protected_publisher.py:1 @b95ac8c0` — https://github.com/Blummer92/agent-os/blob/b95ac8c0a2a83d45ab3d8ff42901d107de150f52/scripts/agent_os_notion_lessons_write/protected_publisher.py#L1 |

## UNKNOWNs

- Exact lines UNKNOWN (file-level links): `describe_selection_basis` (bridge
  @main), `LiveLessonsClient`/`ProtectedNovelLessonsClient` (live.py @main).
- Full repo paths UNKNOWN for PR-only test files (basenames from Phase 1:
  `test_ckr2_lesson_test_relevance.py`, `test_evidence_campaign_catalog.py`,
  `test_mutation_identity_candidate.py`, `test_issue_4375_relevance_contrast.py`,
  `lesson_fts5_shadow.py`); elements link the PR instead of inventing a path.
- Approx main lines (Phase 1 read offsets): bridge ~L310/~L433, selection
  ~L1271/~L1440, relevance_qualification ~L140, catalog LESSONS ~L72.
- Live LL-39 revision/eligibility, any live Notion row/write/readback, and any
  production lesson delivery: UNKNOWN / not evidenced.
- #4115/#4416 exact-head CI remains as Phase 1 recorded (red gates); not
  re-fetched in this slice.


## PR #4571 - focused caller and QA views v13/v14

Source pin: `e8aaecd06224b0ff846d642445ba1e8e18837023`; **SOURCE-DEFINED** only, no new runtime-verified edges. Legacy, deleted and unproven hosted endpoints are disconnected.

| Edge | Class | Source |
|---|---|---|
| `v13_comment` -> `v13_prewrite` — SOURCE-DEFINED: comment invokes prewrite admission | SOURCE-DEFINED | [`.github/workflows/agent-os-ckr6-prewrite.yml:10`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/.github/workflows/agent-os-ckr6-prewrite.yml#L10) |
| `v13_prewrite` -> `v13_run` — SOURCE-DEFINED: verifies newest request | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:231`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L231) |
| `v13_run` -> `v13_evaluate` — SOURCE-DEFINED: evaluates comment snapshot | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:781`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L781) |
| `v13_evaluate` -> `v13_decision` — SOURCE-DEFINED: returns admission decision | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:339`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L339) |
| `v13_prewrite` -> `v13_recheck` — SOURCE-DEFINED: final request recheck | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py:258`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_actions_prewrite.py#L258) |
| `v13_recheck` -> `v13_evaluate` — SOURCE-DEFINED: compares fresh decision | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:818`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L818) |
| `v13_host` -> `v13_run` — SOURCE-DEFINED: host verifies request | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:574`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L574) |
| `v13_host` -> `v13_recheck` — SOURCE-DEFINED: host rechecks request | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py:584`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L584) |
| `v13_fulfill` -> `v13_run` — SOURCE-DEFINED: fulfillment reads admission | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_fulfillment_ci.py:358`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_fulfillment_ci.py#L358) |
| `v13_observe` -> `v13_run` — SOURCE-DEFINED: observer reads admission | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_application_observation.py:92`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_application_observation.py#L92) |
| `v13_refresh` -> `v13_evaluate` — SOURCE-DEFINED: evaluates changed head | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_hosted_refresh.py:97`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_hosted_refresh.py#L97) |
| `v13_run` -> `v13_reader` — SOURCE-DEFINED: reads exact-head observation | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:743`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L743) |
| `v13_reader` -> `v13_var` — SOURCE-DEFINED: filters workflow path | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:677`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L677) |
| `v13_var` -> `v13_refreshworkflow` — SOURCE-DEFINED: names observer workflow | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py:146`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L146) |
| `v14_ci` -> `v14_full` — SOURCE-DEFINED: defines comparison job | SOURCE-DEFINED | [`.github/workflows/agent-os-ckr6-mutation-gate.yml:125`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/.github/workflows/agent-os-ckr6-mutation-gate.yml#L125) |
| `v14_ci` -> `v14_focused` — SOURCE-DEFINED: defines focused QA job | SOURCE-DEFINED | [`.github/workflows/agent-os-ckr6-mutation-gate.yml:200`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/.github/workflows/agent-os-ckr6-mutation-gate.yml#L200) |
| `v14_finish` -> `v14_assignment` — SOURCE-DEFINED: invokes completion consumer | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:415`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L415) |
| `v14_assignment` -> `v14_qa_verify` — SOURCE-DEFINED: verifies signed QA | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/assignment_completion.py:197`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/assignment_completion.py#L197) |
| `v14_qa_verify` -> `v14_qa_port` — SOURCE-DEFINED: calls injected read_verified_qa port | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/assignment_completion.py:49`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/assignment_completion.py#L49) |
| `v14_finish` -> `v14_validation` — SOURCE-DEFINED: checks validation | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:420`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L420) |
| `v14_finish` -> `v14_tech` — SOURCE-DEFINED: checks technical QA | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:426`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L426) |
| `v14_validation` -> `v14_latest` — SOURCE-DEFINED: binds validation run | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:443`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L443) |
| `v14_validation` -> `v14_validation_var` — SOURCE-DEFINED: selects validation workflow | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:443`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L443) |
| `v14_tech` -> `v14_latest` — SOURCE-DEFINED: binds technical QA run | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:474`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L474) |
| `v14_tech` -> `v14_jobsreader` — SOURCE-DEFINED: reads exact-attempt jobs | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:485`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L485) |
| `v14_tech` -> `v14_qa_var` — SOURCE-DEFINED: selects technical QA workflow | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:474`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L474) |
| `v14_tech` -> `v14_qa_jobs` — SOURCE-DEFINED: requires expected jobs | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:486`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L486) |
| `v14_qa_var` -> `v14_ci` — SOURCE-DEFINED: points to retained QA | SOURCE-DEFINED | [`08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py:57`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/autonomous_service.py#L57) |

| `v14_qa_installer` -> `v14_qa_reader` — SOURCE-DEFINED: constructs authenticated reader | SOURCE-DEFINED | [`installed_assignment.py:599`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/installed_assignment.py#L599) |
| `v14_qa_installer` -> `v14_qa_port` — SOURCE-DEFINED: injects reader port | SOURCE-DEFINED | [`installed_assignment.py:619`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/installed_assignment.py#L619) |
| `v14_qa_port` -> `v14_qa_reader` — SOURCE-DEFINED: bound to reader | SOURCE-DEFINED | [`installed_assignment.py:619`](https://github.com/Blummer92/agent-os/blob/e8aaecd06224b0ff846d642445ba1e8e18837023/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/installed_assignment.py#L619) |


## PR #4571 — signed-QA event consumer (af68d64729d508b387d99aba45e6813a5e37ebac)

| Edge | Class | Source |
|---|---|---|
| `v14_signed_status` -> `v14_status_event` — signed status wakes event | SOURCE-DEFINED | [`prewrite.yml:13`](https://github.com/Blummer92/agent-os/blob/af68d64729d508b387d99aba45e6813a5e37ebac/.github/workflows/agent-os-ckr6-prewrite.yml#L13) |
| `v14_status_event` -> `v14_hosted_qa` — reads configured QA App status | SOURCE-DEFINED | [`prewrite.yml:63`](https://github.com/Blummer92/agent-os/blob/af68d64729d508b387d99aba45e6813a5e37ebac/.github/workflows/agent-os-ckr6-prewrite.yml#L63) |

The protected-host signed QA reader is **not** invoked by the status job, and its GitHub Actions status is not merge permission. The missing-live proof node remains disconnected while publisher App identity is unconfigured.

