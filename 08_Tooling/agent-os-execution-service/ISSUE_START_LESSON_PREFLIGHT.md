# Issue-start Lessons Learned preflight

Issue: #2247. Availability projection clarification: #2331.

## Purpose

The execution service exposes `activate_agent_os_issue_start_lessons_tool` as the machine-consumable ChatGPT boundary for the existing CKR6/CKR11 Lessons Learned preflight before the first substantial Agent OS investigation, implementation, or repair hypothesis.

The tool does not create a second selector or Notion reader. It builds the existing `CodingKnowledgeRequest`, delegates bounded retrieval to `orchestrate_lesson_retrieval(...)`, and returns the existing CKR6 selection/handoff projection.

## ChatGPT using the connected GitHub route

The in-process `activate_agent_os_issue_start_lessons_tool` is one supported
consumer interface, **not a required custom ChatGPT MCP installation**.
When ChatGPT cannot call that in-process interface, use the existing connected
GitHub tools to post one authorized, canonical `/agent-os ckr6 <json-object>`
issue-start comment. The default-branch
`.github/workflows/agent-os-ckr6.yml` executes the canonical preflight and
posts the bounded `<!-- agent-os-ckr6-result:v1 -->` result to the same
issue or PR thread. Consume it only after independently verifying the
pending request, server-created comment author, producer provenance,
operation and current issue/PR/head binding using the existing result
consumer. A missing, ambiguous or untrusted result is not an admission.

This route does not require installing `agent-os-mcp`, attaching an Agent OS
MCP server, or deploying a separate ChatGPT host. It **does require deliberate
connector invocation**; repository instructions do not install a native
automatic ChatGPT preflight hook. See
[`docs/CKR6_GITHUB_MCP_ONLY.md`](docs/CKR6_GITHUB_MCP_ONLY.md) and
[`CKR6_GITHUB_BRIDGE.md`](CKR6_GITHUB_BRIDGE.md).
The GitHub connector must operate as the authorized GitHub owner; a bot
comment cannot impersonate an owner-authored CKR6 request.

## Admission signal

`substantial_hypothesis_admissible=true` is possible only for a **consumer-
verified** `sufficient` result (nonempty applicable lesson selection with
retrieval and Notion-read evidence) or a **complete-assessment**
`not-needed` result (no applicable selection, with required retrieval,
Notion-read and complete-assessment evidence). Merely naming a status
is not admission: verify the canonical result and the current PR head.

`insufficient`, `manual-review`, `unavailable-safe-fallback`,
missing/ambiguous/untrusted results and incomplete `not-needed` remain
**STOP**. A completed `not-needed` is **not** a zero-read shortcut.

This signal controls execution order only. It grants no repository write, execution, merge, issue-closure, workflow/protected-setting, credential, production, or external-write authority.

When the canonical preflight finds **no applicable existing lesson**, use
the same-task, post-QA learning handoff described in
[`docs/CKR6_GITHUB_MCP_ONLY.md`](docs/CKR6_GITHUB_MCP_ONLY.md#no-applicable-lesson-hand-off-to-the-existing-protected-notion-writer).
The no-match result is advisory evidence, not an instruction to insert
a new lesson into Notion. Only a later independently verified, novel
reusable outcome may reach the **existing** protected Notion publisher.
No additional GitHub workflow, Notion client, credential path, or
automatic ChatGPT startup hook is created.

## Lessons Learned route status (#2331)

The MCP boundary also projects the composition state of the existing canonical reader. This projection is diagnostic evidence and does not change CKR6 admission semantics:

- `lesson_read_route_status=configured-canonical-reader` means the current process has the non-secret source identity required to construct the existing CKR11 -> `NotionReadOnlyAdapter` reader.
- `lesson_read_route_status=current-surface-unbound` with `lesson_read_route_reason_code=connector-surface-unavailable` means only that the current execution surface lacks that binding. It **does not** prove that the canonical Lessons Learned corpus is unavailable.
- `canonical_lessons_source_unavailable` remains `false` at this composition boundary. Source/provider unavailability can be established only by an attempted canonical read and is handled by the existing CKR6 capability/disposition contracts, including #2142; a missing local binding cannot manufacture that conclusion.
- explicit `lesson_rows` remain a test/diagnostic override and are projected as `diagnostic-override`; they are not a production source or alternate reader.

The canonical reader remains `build_lesson_read_executor()` / `resolve_lesson_read_route()` in `lesson_reader_composition.py`. It uses only the existing read-only Scheduler Notion adapter. This clarification adds no second reader, selector, Notion client, source, workflow, credential path, or authority model.

A disabled, missing, or unsupported native/direct ChatGPT Notion plugin is likewise execution-surface evidence only. The ChatGPT Orchestrator must resolve `@notion-lessons-learned` and the current governed route before describing the canonical source as unavailable. Host exposure of the Agent OS MCP namespace remains the separate #2528 integration boundary.

## Authority

GitHub remains authoritative for governance, issue state, code, tests, authorization, and exact-head validation. Lessons Learned remain advisory-only.

## Retry boundary

This initial gate does not replace failed-repair re-entry. After a failed repair, use the existing `activate_agent_os_failed_repair_tool` and `failed-repair-lesson-reentry.md` contract before another materially different repair hypothesis or mutation. The failed-repair MCP boundary projects the same reader-route evidence without changing retry admission semantics.

## Host integration requirement

A ChatGPT/runtime host that claims Agent OS issue-start conformance must use
the existing in-process issue-start tool **or the qualified GitHub connector /
GitHub Actions request-result bridge** before crossing the
first-substantial-hypothesis boundary, and must honor
`substantial_hypothesis_admissible=false`. Repository conformance alone cannot
force a ChatGPT host to invoke either route; host-side ordering remains an
integration requirement. The landing-only mutation gate is a distinct
post-change check.

The protected runtime is the exception that is enforced in code:
`TrustedCoderHost.start_task` runs this preflight before any edit, and in
`enforce` mode its `preflight_verdict` stays **red** (edits, `run` work and
workers refused) until the consumer-verified, correlated result admits the
first substantial hypothesis, when it turns **green**. See the route table in
[`docs/CKR6_GITHUB_MCP_ONLY.md`](docs/CKR6_GITHUB_MCP_ONLY.md).

### Optional installed stdio launch target (#2528)

For hosts choosing the direct Agent OS MCP tool interface (not the
GitHub-connector-only route), the `agent-os-execution-service` distribution installs `agent-os-mcp`, which launches the existing bounded `agent_os_execution_service.mcp_server` over MCP stdio transport. This gives an authorized MCP-capable host a stable executable target to attach without importing repository internals or inventing a second server/tool registry.

The launch target does **not** register additional tools, select a host, edit ChatGPT/plugin configuration, deploy a service, expose a network listener, or grant credentials, workflow/protected-setting, production, repository-write, merge, closure, or external-write authority. Host attachment and product/connector exposure remain separately governed. A host using this optional interface must actually attach and call it; one that uses neither this executable nor the GitHub connector route above stays non-conformant even when repository packaging tests pass.
