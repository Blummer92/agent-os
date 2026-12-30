# Agent OS ChatGPT MCP Facade — #1966

> This façade is optional. ChatGPT uses the [existing GitHub connector and Actions preflight](CKR6_GITHUB_MCP_ONLY.md)
> by default. That route requires deliberate verification before coding and no separate MCP installation.

## Purpose

This is the explicit ChatGPT-facing Agent OS app surface selected as the bounded successor to #1237. It does not replace ChatGPT's hidden/global router. The v1 contract applies when the Agent OS app is explicitly selected or invoked.

```text
ChatGPT + Agent OS app
-> two bounded MCP tools
-> existing Agent OS route/continuation owners
-> existing GitHub connector for any authorized repository write
-> existing GitHub -> GCE transport
-> server-side #1242/#1218 discovery/currentness
-> existing Scheduler/lease owners
```

## MCP tools

`plan_agent_os_continuation_tool(repository, issue_number, canonical_handoff_id=None)` accepts only bounded repository/issue identity plus an optional handoff that must already have been produced by canonical Agent OS evidence. Without a handoff it returns `discover-current-handoff`; with one canonical `executor-handoff:<64hex>` it preserves the identity exactly and returns the existing `/agent-os resume <id>` ingress. It never scans a checkpoint store or invents an identity.

`classify_agent_os_continuation_tool(...)` adapts structured attempt evidence into the existing #1237 `post_selection_continuation` contract. It adds no classification or routing vocabulary. `CAPABILITY_ALTERNATIVE_AVAILABLE` remains automatic same-lineage continuation; ambiguous effects require readback; cross-surface compatibility remains #1201-owned; repeated equivalent recovery remains #1200-owned; red CI, base drift, and stale gates remain with #1251/#1209/#1235.

Both tools are non-authorizing. Their result models cannot grant execution, GitHub writes, merge, closure, external writes, Scheduler admission, or lease acquisition.

Canonical continuation payload (#3485): every continuation-named tool on this facade returns an `agent_os_continuation` object with exactly the canonical key set projected by `continuation_driver.continuation_payload` / `completion_continuation_payload` — `action`, `terminal`, `blocked`, `stalled`, `reason_codes`, and the fixed-false authority flags `execution_authorized`, `github_writes_authorized`, and `side_effects_performed`. For `plan_agent_os_continuation_tool` the payload's `action` mirrors the plan's own `next_operation` and is never terminal or blocked: the plan is route discovery only. For `classify_agent_os_continuation_tool` the payload is a projection of the #1237 decision: never terminal (mission completion is `classify_agent_os_mission_completion_tool`'s domain), and `blocked` only when the decision itself records a blocker (no capable authorized route). The payload is a non-authorizing projection, not proof of host dispatch: it records what continuation the evidence supports, and no host is required by this contract to act on it.

`admit_agent_os_failed_repair_tool(...)` gates the next repair mutation on the retry-specific CKR6 activation result plus separated diagnostics. It also accepts three optional keyword-only recovery-progress inputs — `current`, `prior` (`RecoverySemanticEvidence`), and `prior_transition_fingerprint` — which compose the existing `classify_recovery_progress` projection (#2281): an `EQUIVALENT` observation (no semantic progress vs `prior`) makes the mutation inadmissible, and a `RECOVERY_STALLED` observation (the same equivalent transition seen again) additionally sets `agent_os_continuation["stalled"]` to `True` on the non-authorizing host payload. Omitted params behave exactly as before; the params are additive so #3280's later optional params land cleanly.

`admit_agent_os_failed_repair_tool(...)` requires `failed_repair_attempt_id`: the exact failed attempt the next mutation is for. The activation result must have been produced for that same attempt, so a `consumed` or `not-material` outcome recorded for an earlier attempt is refused with `retry-outcome-bound-to-different-attempt` (next action `reenter-ckr6-for-exact-failed-attempt`); a missing or blank identity fails closed (schema validation at the registered tool, `ValueError` at the facade). A `not-material` outcome that the activation boundary marked admissible is admitted exactly like `consumed`; `unavailable-or-failed`, an unknown outcome, or an outcome whose boundary refused mutation stays blocked with `retry-specific-lessons-not-consumed`. The identity convention matches `failed_repair_attempt_id` in the bulk repair continuation evidence. No authority is granted.

`admit_agent_os_failed_repair_tool(...)` also accepts one optional keyword-only `zero_job` input (`ZeroJobAdmissionEvidence`: `workflow_runs`, `pull_request_number`, `expected_head_sha`, `current_head_sha`, `recovery_attempts_used`, optional `expected_main_sha`) that makes it the first live consumer of the surface-neutral zero-job classifier in `scripts/agent_os_issue_acceptance/zero_job_validation_recovery.py` (#3277, successor to #2731). A workflow run with zero jobs is never read as a red code-test failure and never enters speculative CKR6 code repair: `action_required` + 0 jobs is stale non-executed evidence and projects the existing bounded `reinvoke-governed-exact-head-validation` action (at most two attempts, counted by the caller in `recovery_attempts_used`; the third is refused with `zero-job-recovery.attempts-exhausted`); a completed `failure` + 0 jobs is a pre-job / workflow-definition failure (`diagnose-pre-job-workflow-definition-failure`); no conclusion + 0 jobs requires a currentness cross-check (`cross-check-run-currentness-against-exact-head`). Any non-executed shape fails closed with `zero-job-evidence.head-moved` when `current_head_sha` differs from `expected_head_sha`, and an executed failure dominates and adds no gating. The bounded re-dispatch is not a repository mutation, so `mutation_admissible` stays `False` while `bounded_continuation_admitted` is `True` and `agent_os_continuation` carries the action unblocked. No tree-identical commit is a recovery path, and fresh exact-head `passed` evidence is still required before any Ready or merge. Whether a given session can actually dispatch the workflow remains #2410's capability question and is not decided here. BM2 (`batch_merge_execution.py`) was retired under #3085 (Wave 4); the failed-repair admission path is the canonical live owner of zero-job recovery, and the legacy BM2 mixed-shape skip behavior is intentionally retired.

`admit_agent_os_failed_repair_tool(...)` also accepts one optional keyword-only `diagnostics` input (`DiagnosticSurfaceEvidence`: `diagnostics_actionable`, `authorized_surfaces`, `attempted_surfaces`) that executes the orchestrator overlay's bounded alternate-diagnosis rule on the live path (#3280, migrated from the unconsumed #1251 red-CI planner). While diagnostics are not actionable, an unused already-authorized surface is admitted as one bounded alternative (`next_action` `diagnose-via-authorized-alternate-surface`, `next_diagnostic_surface` set, `agent_os_continuation` unblocked, `mutation_admissible` still `False`). Once every distinct authorized surface has been attempted, the record returns exactly one terminal `diagnostic_blocker` of kind `BLOCKED_DIAGNOSTIC_SURFACE` with `missing_evidence`, `attempted_surfaces`, and a `clearing_condition`, `next_action` `blocked-diagnostic-surface`, and `agent_os_continuation` blocked. Surfaces are compared as distinct identities: a surface reported more than once counts once, and an attempted surface that is not in `authorized_surfaces` neither counts nor creates a continuation, so the bound is exhaustion of a finite authorized set rather than a retry counter. This is separate from the #2281 semantic recovery-progress inputs above and from the zero-job projection, which takes precedence when both are supplied. Increasing diagnostic resolution is selected before the CKR6 re-entry action, matching the failed-repair lesson re-entry standard. The overlay rule text is unchanged. The legacy #1251 red-CI planner, with its dedicated test and doc, was retired in the #3280 deletion step once every replacement path was re-proven production-reachable on `main`; this live path is now the only executable owner of the exhaustion bound.

`admit_agent_os_failed_repair_tool(...)` also accepts two optional keyword-only inputs that make the stale-head and validation-failure owners live on this path (#3280): `validation_head` (`ValidationSupersessionEvidence`) composes `project_validation_head_disposition`, and `validation_failure` (`ValidationFailureEvidence`) composes `classify_validation_failure`. Stale-head evidence is never current: a `stale-head` or `superseded-by-new-head` disposition, or a failure preserved on a previous PR head, makes repair inadmissible with next action `reacquire-current-head-validation-evidence`; any other non-failure disposition fails closed to `route-validation-head-disposition-to-canonical-owner`; only a failure on the current head continues. A `pr_regression` classification keeps the deterministic ladder (authorized repair -> focused validation -> exact-head aggregate validation -> continue) as `validation_repair_ladder` and stays admissible; `inherited_main_failure` (`report-inherited-main-failure-blocker`), `ci_infrastructure_configuration_failure` (`stop-at-ci-infrastructure-authorization-boundary`) and insufficient/stale evidence (`reacquire-missing-validation-failure-evidence`) make repair inadmissible. When both are supplied the failure evidence must bind the current head. Precedence: zero-job recovery, stale-head, validation-failure, diagnostic-surface blocker, then the existing CKR6/config/branch/review chain. Both inputs are optional, so omitting them changes nothing. `agent-os-release-run.py` remains an offline evaluator and is not what makes `classify_validation_failure` live; this MCP path does.

`admit_agent_os_ready_for_review_tool(...)` is a non-authorizing projection of Draft -> Ready-for-Review admissibility (#3279) from caller-supplied evidence. It does not independently reacquire current PR evidence or produce the host-verified Ready receipt; the registered wire tool name is unchanged. It binds the exact head SHA (`expected_head_sha` vs `observed_head_sha` / `validation_head_sha`) and the PR body revision (`expected_body_revision` vs `observed_body_revision`); stale bindings are refused with named reason codes (`exact-head-drift`, `stale-validation-head`, `stale-body-revision`). Closure-authorization evidence (`repository`, `issue_number`, `authorizer_id`, `decision_id`, `observed_at_revision`) is converted into canonical `IssueClosureAdmission` structs through `evaluate_lifecycle_mutation`, so detected closing targets are compared against digest-bound authorization evidence, never caller-supplied target strings. GitHub-effective closing references in the PR title/body are detected with the single canonical parser consumed by `evaluate_ready_for_review_admission`; targets without canonical close-issue authorization refuse the transition (`unauthorized-closing-reference`), including negated closing prose such as PR #3156's "does **not** close" wording, while `Part of` / `Refs`-only linkage passes. Like the other admission tools it is non-authorizing: the projection grants no merge, closure, workflow, protected-setting, production, or external-write authority.

## Mission completion tools

`classify_agent_os_mission_completion_tool` defaults to `assignment_goal="engineering-verified"`. The server reads the canonical issue body through the host GitHub transport; caller prose cannot establish the assignment. Engineering completion requires a matching issue-body digest, a complete satisfaction snapshot covering the canonical criteria, current PR-head binding, passing validation at that head, and passing independent QA at that head when the issue requires it. A caller cannot waive the issue's QA requirement.

**Public MCP evidence boundary:** The single and batch tools discard caller-supplied validation and QA verdicts. In engineering mode they can read authoritative observations from separately pinned, host-managed GitHub App checks. The single tool takes an optional `pr_number` selector; batch uses its existing per-lane `pr_number`. The host verifies the current same-repository PR, head and base, and reads the issue and PR again after the check read. A passing check or QA claim in the request is not a substitute for a trusted observation. Draft delivery still requires a canonical `assignment_goal: draft-pr-delivery` and its existing implementation and readback evidence; it is not engineering completion.

**Deployment is off unless explicitly governed.** The trusted host may configure `AGENT_OS_ENGINEERING_EVIDENCE_REPOSITORY` and the two pinned IDs `AGENT_OS_ENGINEERING_VALIDATION_APP_ID` and `AGENT_OS_ENGINEERING_QA_APP_ID` only for separate, dedicated evidence-producing applications approved for the repository. Neither may be the shared GitHub Actions app. The pinned producers, not a PR workflow or the MCP caller, must independently establish validated CI and substantive QA before publishing `agent-os/engineering-validation-v1` and `agent-os/engineering-independent-qa-v1` respectively. A normal GitHub review, workflow badge, or app with no independently verified behavior is not a substitute. This change does not authorize or provision those producers.

Producers use `engineering_completion_subject` to set `external_id` from the exact issue revision, PR, head and base, and the independently observed satisfaction record and completion claims. Do not hash caller claims without verifying each claim. The route reads one complete bounded check list and refuses conflict rather than picking an older green. If QA is canonically optional, missing QA can be accepted but an observed contradictory QA result cannot be ignored. With no trusted producer observation engineering completion remains nonterminal.

**No-PR batch lanes (#2607):** `canonical_no_pr_evidence_verified`, a finite `no_pr_reason`, and `remaining_owner` are necessary but no longer sufficient. The lane must also carry `current_issue_body_digest` and a `satisfaction` snapshot that the shared completion reconciliation (`evaluate_canonical_criterion_evidence`) binds to the host-read issue body: same repository and issue, current revision, and the complete canonical criterion population by index and identity. An unavailable, edited, criterion-less, or cross-issue readback keeps the lane nonterminal (`reacquire-current-acceptance-evidence`). `current-main-satisfies` additionally requires every canonical criterion to be satisfied. The other reasons may leave criteria unsatisfied: the lane is terminal for itself, but it reports the residual `unresolved_criteria` and `no-pr-residual-criteria-owned-by-remaining-owner`, and the batch adds `no-pr-residual-criteria-remain` with `residual_criteria_issue_numbers` so a terminal batch is never read as fully delivered. A snapshot cannot tell an external step from an engineering one, and `current-main-satisfies` is not bound to a main SHA; both remain caller-attested evidence about canonically bound criteria.

When `live_consumer_required` is true, the gate also requires a current observation bound to the issue and exact consumer, or a current, different successor issue that owns the residual live-acceptance obligation. The readback and live-observation bindings use `readback-digest:canonical-pr:<issue>` and `observation-digest:live-consumer:<consumer>:<issue>` respectively. Packaging, registration, fixtures, and narration never supply either observation.

`classify_agent_os_issue_batch_completion_tool(repository, issue_number, lane_evidence)` evaluates each lane separately against its canonical issue. A PR-required lane uses the same admission gate as the single tool. A lane declaring a required live consumer cannot use the no-PR terminal path; proof in one lane cannot satisfy a sibling.

Tool registration is not evidence of live consumption. The fact that these tools are registered on the MCP surface proves only that the contract inputs exist; nothing about registration, packaging, or a passing tool call observes the live host/runtime/connector. A completion claim backed only by tool availability is a false completion.

## Governed mutation seams (#3281)

`admit_agent_os_issue_comment_mutation_tool(phase, issue_number, ...)` exposes the issue-comment write boundary. Phase `pre-write-guard` runs the #2741 verify-open guard (`evaluate_defect_evidence_mutation`) on host-supplied target state: stale state evidence is refused fail-closed for re-acquire; a closed target is refused with the directive `route-to-open-owner` (when an open owner is named) or `create-new-bug`; only a current, verified-open target is admitted. Phase `post-write-readback` runs the #2785 canonical readback (`evaluate_comment_persistence`) over the host's canonical comment list: a subordinate write is `persisted` only when the exact intended body appears in the canonical readback; a provider success claim without readback proof is `not-persisted` and retry-safe; an incomplete or ambiguous readback is `uncertain` and never authorizes an automatic retry, so an uncertain response followed by reconciliation never creates a duplicate comment.

`project_agent_os_lane_post_pr_issue_reconciliation_tool(phase, ...)` exposes the Safe Implementation Lane post-PR step. Phase `plan` runs the #2791 projection (`project_lane_post_pr_issue_reconciliation`) on host-supplied issue/PR readback evidence and projects the issue's expected post-PR disposition using only the existing lifecycle-mutation vocabulary (`remove-lifecycle-label`, `close-issue`); phase `readback-proof` replays the returned plan dict against the canonical post-mutation readback (`evaluate_lane_post_pr_issue_readback`). Draft PR creation is never reported `fully_reconciled` while the linked issue keeps a stale Ready label or an open disposition. Optional `repository` and `state_reason` inputs (#3690) carry the canonical issue identity and closure reason: a closed issue is reconciled only when closed as `completed` with no stale Ready label, and a readback whose repository differs from the plan's never proves reconciliation. The projection can never grant merge or Ready authority (`merge_authorized`/`ready_authorized` are `Literal[False]`).

Both tools are pure admission/readback composition in `governed_mutation_seams_facade.py`. They perform no GitHub writes, authorize none, and introduce no second issue registry, queue, scheduler, or lifecycle authority. Live host consumption is separately authorized; registration and tests alone are not closure evidence.

## Discovery and write boundaries

#1284 remains unchanged: MCP never reads `<checkpoint_store>/invocations/*.json` directly. The app requests the existing server-side discovery operation through the governed GitHub/GCE path. Zero matches remain `not-found`; multiple/corrupt/unavailable evidence remains `needs-decision`; no newest/latest heuristic is added.

The MCP server has no GitHub repository-write credential in this phase. GitHub mutations remain GitHub Service Agent-owned and use the existing connected GitHub surface. The MCP facade does not invoke GitHub, Scheduler, shell, provider, cloud, VM, publication, authorized validation, activation, resume, or replay itself — with one read-only exception, the CKR6 opt-in profile below: `consume_agent_os_ckr6_result_tool` reads issue comments through the server-installed read-only GitHub App installation-token reader (`ckr6_github_reader.py`, scoped to `Blummer92/agent-os`, `GET` only). That reader performs no GitHub write and grants none.

## Protocol binding

`agent_os_execution_service.mcp_server` uses the official Python MCP SDK (`mcp>=2.3,<2.4`) and registers the existing bounded Agent OS tool set with `MCPServer`. The supported MCP range is owned by `08_Tooling/agent-os-execution-service/pyproject.toml`; this documentation mirrors that canonical package requirement. The repository phase does not start a network listener or choose a deployment transport.

`mcp_facade` imports the #1237 owner from `scripts.agent_os_execution_interface.post_selection_continuation`. That package is already distributed by `workflow-scheduler` (#1426), and this distribution declares `workflow-scheduler>=0.18.0,<0.19.0`, so a clean host installation resolves the continuation owner through the existing single-owner distribution boundary. It is deliberately not re-packaged here: #1300 requires that no runtime module be carried by two distributions.

The SDK supports stdio and Streamable HTTP, but hosting, authentication/principal validation, origin/host policy, TLS/network exposure, ChatGPT Developer Mode/app installation, Secure MCP Tunnel, credentials, and production activation are separate external/configuration decisions and are not authorized by #1966.

## #1233 regression intent

With the Agent OS app explicitly selected:

```text
Work on #1233
-> plan_agent_os_continuation_tool(Blummer92/agent-os, 1233)
-> discover-current-handoff (server-side governed path)
-> canonical handoff, if exactly one/current, is preserved
-> existing governed resume ingress
```

Local `gh` is not an input to the MCP plan and therefore cannot become a global Agent OS availability gate. If local CLI is later explicitly selected for a different operation, its prerequisites remain relevant only to that selected surface.

## #1239 boundary

This facade does not solve or fake the canonical `AuthorizedValidationLifecycleRequest` v1.1 producer path. It does not serialize `SingleIssuePilotInput`, put validation evidence in prompt/comment text, invoke #1929/#1830, create a source capsule, activate #1959, resume, or replay. After the MCP app is externally activated and the #1233 route regression is proven, return to #1237 and then separately reconcile the remaining #1239 source-envelope integration.

## Rollback

Remove `mcp_facade.py`, `mcp_server.py`, their focused tests/docs, and the `mcp` dependency. Existing #1237 policy, #1284 server-side discovery, #1203/#1217 transport, #1218 currentness, GitHub connector, Scheduler state, and all external systems remain unchanged.

## #3372 bounded ChatGPT publication profile

The installed `agent-os-mcp` launcher remains the existing stdio MCP server.
Its full 22-tool registration is preserved for the default local profile (20 tools before SC-11 added the two Ready host-gate tools).
To publish only the seven owner-approved tools, start the **same launcher**
with `AGENT_OS_MCP_TOOL_PROFILE=chatgpt-governance` in the approved private
host's Secure MCP Tunnel stdio command environment. Do not use an unfiltered
launcher for the ChatGPT custom connection.

The opt-in profile uses the MCP SDK's `list_tools` and `remove_tool`
operations before stdio startup. It fails closed when any approved tool is
missing, the filtered catalog differs from the allowlist, or an unknown profile
is supplied. The exact approved list is:
- `admit_agent_os_issue_comment_mutation_tool`
- `project_agent_os_lane_post_pr_issue_reconciliation_tool`
- `admit_agent_os_ready_for_review_tool`
- `verify_agent_os_ready_admission_receipt_tool`
- `evaluate_agent_os_provisional_ready_reconciliation_tool`
- `admit_agent_os_issue_closure_tool`
- `verify_agent_os_issue_closure_admission_tool`

On the approved host, verify `tools/list` exposes exactly these names and
`tools/call` refuses each excluded name. An app UI toggle is not sufficient
containment evidence. Record non-secret host identity, deployed SHA, tunnel
identity, workspace/principal binding, and invocation receipts. Use the current
OpenAI Secure MCP Tunnel and custom MCP app documentation for supported
installation/authentication, not a hardcoded tunnel command. Keep credentials
only in approved secret mechanisms. No tunnel or app is created by this
repository change.

Run `python -m pytest 08_Tooling/agent-os-execution-service/tests/test_mcp_publication_profile.py`
and the repository's required aggregate validation on the exact PR head.
After actual ChatGPT attachment, prove host invocation and readback for #3281
and #3446; repository tests alone cannot satisfy #3372.

**Disconnect / rollback:** disable or remove the custom ChatGPT connection,
stop the bounded tunnel process, and verify the seven tools are absent from a
new ChatGPT session. Remove the environment variable to restore the existing
local 22-tool behavior. Do not remove the canonical MCP server or its guards.

## #2425 opt-in CKR6 publication profile (`chatgpt-ckr6-opt-in`)

A second, opt-in publication profile on the same launcher and stdio
transport, created under the owner's disposition-B authorization for #2425.
It exposes exactly four tools — no more, no fewer:
- `activate_agent_os_issue_start_lessons_tool` (CKR6 issue-start activation)
- `activate_agent_os_failed_repair_tool` (CKR6 failed-repair re-entry)
- `admit_agent_os_failed_repair_tool` (retry admission gate)
- `consume_agent_os_ckr6_result_tool` (thin R07 trusted-result consumption adapter)

Start the same launcher with `AGENT_OS_MCP_TOOL_PROFILE=chatgpt-ckr6-opt-in`.
The seven-tool `chatgpt-governance` profile above is unchanged by this profile;
the two profiles are disjoint, and neither widens the other. The opt-in
profile uses the same MCP SDK `list_tools` / `remove_tool` containment as the
governance profile and fails closed on a missing tool, a differing catalog,
or an unknown profile value.

`consume_agent_os_ckr6_result_tool` binds a pending CKR6 request to the
GitHub Actions result comment answering it (`select_ckr6_result_comment` +
`ckr6_result_admits_boundary` in `ckr6_github_bridge.py`) and returns a
single admit/STOP decision. Every decision also carries the canonical
`agent_os_continuation` payload (#3485): a result that has not returned
yet is a non-terminal intermediate state (`action: recheck-ckr6-result`,
`terminal: false`, `blocked: false`) so a host that consumes the payload
rechecks the same request within its existing finite poll bound instead
of ending the mission; the payload itself dispatches nothing and carries
no count or deadline, so the bound is entirely the caller's. An admitted
result projects `continue-authorized-mission`. A consumed blocked
result, ambiguous trusted results, and unavailable reads project
`blocked: true` with no action. Evidence filtered out before selection
(forged, stale, edited, wrong-request, or malformed result comments) is
indistinguishable from no result yet and projects the same pending
recheck: bounded, never an admission, and a genuine result on the same
thread still wins. The payload grants no authority, and a pending
projection never admits anything by itself. It accepts no comment body, record, or
caller-asserted producer identity: comment records come only from the
server-installed read-only GitHub issue-comment reader
(`ckr6_github_reader.py`), fed by an injectable GitHub App
installation-token provider scoped to `Blummer92/agent-os` with read-only
issue permissions. The reader's production repository and API endpoint are
fixed, not configurable; test injection is limited to the HTTP transport.
The pending request comment itself is independently
re-read from the same authenticated fetch: its GitHub `created_at` is the
timing bound, and the caller-supplied timestamp is only cross-checked
against it. The request must also be an unedited, correctly located CKR6
command whose canonical envelope matches the repository, issue, operation,
and failed-repair attempt. An unrelated comment ID never establishes request
identity. The host operator installs that reader at server startup
(`set_github_issue_comment_reader`); minting, scoping, and rotating the
installation token remain host-operator work, and no credential is created,
stored, or deployed by this repository change. Until a reader is installed —
or when the GitHub API read fails — the wrapper returns STOP with
`host_read_path_available: False` and reason code
`HOST_READ_PATH_UNAVAILABLE` (or `github-api-failure`); it never admits on
caller-pasted JSON, and it never performs a GitHub write. The reader fetches
one page of at most 100 comments with a 30-second timeout and an 8 MiB
response bound enforced during the HTTP read; a result past page 1 is missed and projects the pending
`ckr6-result-not-returned` recheck until the caller's poll bound expires;
it never admits.

For an admitted, trusted result, the tool now preserves the existing CKR2
`handoff_projection` (only `known_facts`, `prior_decisions`,
`allowed_inspect_first`, `stop_conditions`) and the existing #3418
`selected_lessons` identity/source-revision/selection-reason records alongside
`selected_lesson_ids`. The projection is advisory-only, not new authority or
raw Notion content. A `sufficient` result whose selected IDs/revisions or
handoff projection are missing or inconsistent now returns
`ckr6-lesson-handoff-invalid` STOP rather than success without usable context.
Blocked/untrusted results project empty lesson context. The downstream host must
put the verified projection into the existing governed context packet BEFORE
forming a substantial repair hypothesis; retaining it in the MCP tool result
alone does not prove that the native ChatGPT host consumed it. Lesson-use receipts
remain separately required as evidence of applied/skipped decisions; a
passing CKR6 gate does not prove lesson application.

The wrapper's decision is execution-order only: `ckr6_admits_boundary: True`
means the consumed result admits its own CKR6 boundary. All five authority
flags in every return are literal `False`; admission grants no execution,
GitHub write, merge, closure, or side-effect authority.

Publication is layer 1 only. Actual host invocation, trusted result
consumption on a live host, and mandatory CKR6 enforcement before
substantial work remain separately unproven and require separate host
attachment (Secure MCP Tunnel + custom ChatGPT app, host-operator owned
under #3559) and live acceptance. Do not claim that publishing these tools
makes ChatGPT invoke CKR6 automatically.

**Disconnect / rollback:** remove the `AGENT_OS_MCP_TOOL_PROFILE` value (or
set it to `chatgpt-governance`) and verify the four tools are absent from a
new ChatGPT session; clear the installed reader to restore
`HOST_READ_PATH_UNAVAILABLE` behavior. The canonical MCP server, the
governance profile, and the R07 bridge remain unchanged.

## Governed issue-closure admission (#3489)

`admit_agent_os_issue_closure_tool(repository, issue_number, owner_decision, acceptance, snapshot)` exposes the canonical closure-admission evaluation (`evaluate_issue_closure` in `scripts/agent_os_issue_acceptance/closure_admission_actions.py`). The recorded owner decision must authorize exactly the `close-issue` mutation for the exact issue, the acceptance evidence must be an independent pass (evaluator != authorizer), and admission is bound to the snapshot's observed revision. It returns the single content-bound, non-performing receipt verbatim (`closure_performed: False`); the receipt alone authorizes nothing.

`verify_agent_os_issue_closure_admission_tool(repository, issue_number, receipt, authorization, fresh_snapshot, acceptance, current_issue_body_digest=None, satisfaction=None)` is the caller-bound host gate — the closure analogue of the Ready admission receipt check. It recomputes the admission outside the receipt via `verify_closure_admission_receipt` against a freshly reacquired snapshot; any drift, forgery, stale revision, changed labels/state, non-independent or non-pass acceptance, cross-issue substitution, or protected target (#3292) fails closed with `verified: False` and `host_dispatch_contract: None`. Its optional `satisfaction` input (#3690) is the satisfaction record the host reacquired independently of the receipt: because the receipt id is an unkeyed hash a caller can recompute, a receipt that cites satisfaction verifies only with the matching trusted record, and `current_issue_body_digest` must match that record. Head-bound acceptance against a snapshot with no head fails closed.

Only after `verified: True` may the host perform the fixed dispatch contract the tool returns: the host's own native GitHub issue-update operation (ChatGPT GitHub connector `update_issue`; GitHub MCP `issue_write`) with `method=update`, `state=closed`, `state_reason=completed`, followed by canonical readback binding the exact repository, issue number, closed state, and completed reason. The MCP service itself has no GitHub write credential and never performs the closure; publication of these tools grants no closure authority by itself, and an unverified or refused admission must never be followed by a host closure dispatch.

The two closure tools joined the `chatgpt-governance` publication surface under #3489. #3559's fixed-surface record (three tools, from #3372) must be amended by the host operator to list all seven before attachment, and the attachment itself — Secure MCP Tunnel plus custom-app configuration on the ChatGPT host — remains host-owned work under #3559; no repository change creates it.

## Ready host gates (SC-11)

`verify_agent_os_ready_admission_receipt_tool(repository, pr_number, receipt, expected_trigger_id, current_head_sha, current_body, fresh_snapshot, consumed_receipt_ids=None)` is the caller-bound Ready host gate: it delegates to the canonical `verify_ready_admission_receipt` and returns `verified`/`may_mark_ready` with reason codes and, only on success, the fixed host dispatch contract (native Mark Ready, then canonical `draft=false` readback). Verification is closure-style recompute (SC-11 H-1): the receipt id is an unkeyed hash a caller can recompute, so the gate recomputes the expected receipt from `fresh_snapshot` — the PR evidence the host reacquired independently of the receipt (repository, PR, state, draft, merged, head, title, body, requested changes, blocking unresolved threads, focused/aggregate statuses, validation head) — bound to the expected trigger id, current head, and current body, and accepts only an exact match. A self-minted, merely self-consistent receipt fails closed (`receipt-recompute-mismatch`), as does fresh evidence that no longer admits (`receipt-evidence-not-admitting`); evidence drift since receipt production requires a fresh admission request. Residual: the gate binds receipt to evidence but cannot authenticate the evidence or trigger id themselves, so the host must reacquire both independently, never copy them from the receipt, must supply the receipt retrieved from the Actions artifact/log surface (#3446), and must pass all previously consumed receipt ids. The `fresh_snapshot` parameter is a breaking schema addition over the first SC-11 wiring; omitting it is a schema error, and missing/invalid evidence never verifies.

`evaluate_agent_os_provisional_ready_reconciliation_tool(repository, pr_number, pr_lifecycle_state, expected_head_sha, observed_head_sha, validation_head_sha, aggregate_status)` delegates to `evaluate_provisional_ready_reconciliation`: exact-head aggregate success converges (retain Ready); failure, pending, or drift requires converting back to Draft. Neither tool performs a GitHub write or grants Ready, merge, closure, workflow, protected-setting, production, or external-write authority. Both joined the `chatgpt-governance` publication surface under the owner's SC-11 decision (2026-12-22), widening it from five tools to seven; host attachment remains #3559 host work.
