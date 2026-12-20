# CKR6 admission — the linked LikeC4 walkthrough

This is a small, hand-authored overlay in the **existing** [unified lifecycle LikeC4 project](README.md), not a replacement chart and not a new runtime. Open the project in LikeC4, then select **ckr6_admission_start_here**. The six views reuse the original model components, with direct GitHub source links for the added components.

## Which view should I open?

| View | Easy question | What the evidence says |
| --- | --- | --- |
| **1. Start here** | How do I get a CKR6 result at task start? | The connector can deliberately submit a request; GitHub Actions can return it. Automatic invocation in ChatGPT is not established. |
| **2. Protected coding** | What actually gates the worker? | The begin-coding Actions job checks owner, request and head. A separately qualified runner, bindings and Scheduler claim are required for coding. |
| **3. Where the actual gap is** | What do we still need to connect? | A standalone startup caller exists, but its source documents no governed startup caller. Strict host preflight is configurable and defaults off. |
| **4. Before and after coding** | Why is the mutation gate red after work? | That is a different, post-commit landing check. It does not prove admission occurred before coding. |
| **5. No-match and new lesson** | Does missing lesson cause a Notion write? | No. Only a later QA-qualified novel lesson can reach the existing separately authorized publisher. |
| **6. Chronological walkthrough** | What's the order of operations? | Read arrows labeled LIVE, CODE, MANUAL, UNVERIFIED or PROPOSED. |

## Do not confuse diagram colors with a green CKR6 gate

The original LikeC4 model uses green SOURCE_REACHABLE nodes for **source code that exists**, and solid runtime/static edges for bounded evidence. These colors are **not a live green startup status**. A blue runtime edge proves its particular recorded event, not an independently observed future coder launch. Red/missing or dotted/unverified is a gap or an unknown; indigo/proposed is not deployed. The GREEN / PENDING / BLOCKED startup indicator in the overlay is expressly a **target**.

## Verified source-level observations

1. The ChatGPT GitHub connector route uses the existing owner-authored issue-comment bridge. It is a deliberate procedure, not a native automatic ChatGPT hook.
2. The [canonical CKR6 bridge](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_github_bridge.py#L1922) processes the result, but a caller must also check that its full task/head reference matches the live PR head.
3. [run_startup](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_startup_caller.py#L208) exists. The module explicitly says it has no governed agent-startup caller. It does not dispatch a worker for verified not-needed, which is a **dispatch decision** distinct from a possible complete no-match preflight admission.
4. [TrustedCoderHost._require_preflight](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py#L362) rejects unadmitted work **only when** its [strict option](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/config.py#L100) is enabled, and the host must be in ENFORCE mode. *Later in this PR:* ENFORCE mode now always gates edits, `run` work and workers, and `TrustedCoderHost.preflight_verdict` reports `green`/`red`; see [the route table](../CKR6_GITHUB_MCP_ONLY.md#two-routes-enforced-protected-runtime-vs-procedural-chatgpt-connector).
5. [GitHub's prewrite workflow](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/.github/workflows/agent-os-ckr6-prewrite.yml#L108) has a conditional claim-bound-coding job. Source presence does not establish that the protected self-hosted runner or its host bindings were deployed or that coding actually started.
6. [The CKR6 mutation gate](https://github.com/Blummer92/agent-os/blob/5aee98a238a3ea6a83712c44073af07a6b48ed50/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_mutation_gate.py#L721) validates a PR head later. A red mutation gate is not evidence that startup CKR6 ran and was refused.
7. [The existing protected CKR6 to Notion connection](../../../../docs/4269-protected-learning-notion-connection.md) uses independent QA, CKR5 evaluation and the existing protected writer. A no-match is not a new lesson or publication grant.

## This extends, rather than fabricates, the existing model

- [Original generated node and edge model](model.generated.c4)
- [Original six views](views.generated.c4)
- [Original source-to-symbol evidence map](evidence/architecture/source-map.json)
- [Original evidence manifest](evidence-manifest.json)
- [New linked admission overlay](ckr6_admission.c4)
- [Current ChatGPT connector procedure](../CKR6_GITHUB_MCP_ONLY.md)
- [PR #4441](https://github.com/Blummer92/agent-os/pull/4441)
- [Related source-pinned architecture audit #4381](https://github.com/Blummer92/agent-os/pull/4381)

**Date/currentness:** The generated architecture has an older source-pinned baseline (32cf19bc...) and must not be treated as a current deployed-runtime snapshot. New overlay links are pinned to commit **5aee98a**. Any later implementation commit requires another code and live-evidence check. No edge in this overlay is claimed to be a new measured provider event.

## Proof needed before calling the startup path fixed

For one real protected coding task, independently show original issue/PR/task identity, current exact head, owner CKR6 request, canonical producer result, admission and GREEN state **before** any worker launch/edit, separately authorized coding, selected guidance reaching the actual provider where applicable, then separate final-head mutation validation. The negative case must prove that missing, forged, incomplete, duplicate, revoked, or stale evidence results in BLOCKED and **zero protected code writes**. A fully verified no-match is not a license for a Notion write.

### LikeC4 preview

Open the existing project directory and select one of the six new views. Locally from a trusted checkout:

    npx likec4@1.61.1 validate 08_Tooling/agent-os-execution-service/docs/unified_lifecycle
    npx likec4@1.61.1 start 08_Tooling/agent-os-execution-service/docs/unified_lifecycle

This is static linked architecture, not telemetry. No GitHub mutations, production deployment, Notion writes or merge authority are created by the map.
