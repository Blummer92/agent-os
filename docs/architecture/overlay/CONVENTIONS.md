# Phase 2 overlay conventions (all slices follow exactly)

Pins (Step 0 re-verified 2026-12-20 ~19:50 UTC):
- main b95ac8c0a2a83d45ab3d8ff42901d107de150f52 (snapshot cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5, sealed architecture.c4 sha256 b2b314cc381b490c831f9e90c49c6f1acf72c3e9d0016e39d71ab426b4718008 verified)
- #4441 589b8aa3837c7f440cb5e8cd43c5be33763df6f8 (MOVED from 0d80ab98, base now main b95ac8c0, 30 files +1677/-208, Draft/blocked) — audit delta vs Phase 1 statically, rebind links, mark superseded bindings
- #4377 38600951ab3000623f2985f84fde32ec650af4d3 | #4391 2cba8f80a5ee8a3e74adafe5c79721918ff57cb4 | #4417 d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51
- #4374 7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c | #4115 42e4db261b86ec4d5da5819a0152e5dc04419577 | #4416 bca04912043ac0d953576c56420144e69a49cd96 | #4414 11ea523625e153206e77ac70432ddf8e93f6735d
- #4286 91bbc949d4b4a7fa9d2508a5e507910de3656ec4 | #3939 b29b12cd7ddb7300072c7cdd689477829dad9e5d

AUTHORIZED: GitHub MCP read tools (/opt/hatch/bin/github call-read-tool), writing local files under phase2/, likec4 validate on your fragment combined with specification.c4 if you wish.
NOT AUTHORIZED: executing/importing/testing PR or repo code; git in flagged clone; any GitHub write; workers/codespaces; merging.

File format per slice: ONE .c4 file containing only `model { ... }` and `views { ... }` blocks (specification.c4 is shared, owned by coordinator). Element kinds allowed (existing 11): code workflow job configuration option object method state scenario transaction checkpoint.
Tags allowed: #source_defined #candidate #illustrative (existing) + documented extension #missing #proposed #unknown #workflow_observed #runtime_verified (extension mirrors evidence classes; runtime_verified must NOT be used — zero such edges).
Element IDs: prefix with view number, e.g. v01_connector_request, v02_require_preflight. Unique across whole project. 8-16 elements per view (readable), method-level where source warrants.
Every code-backed element: description (1-2 lines, include PR# or main) + link https://github.com/Blummer92/agent-os/blob/<FULL40SHA>/<path>#L<line> "label".
Non-code endpoints (actor/external/missing): use kind state/scenario/checkpoint, label prefixed "MISSING:"/"PROPOSED:"/"UNKNOWN:"/"EXTERNAL:", description states evidence required; link to PR/issue only if real (full SHA blob link preferred; PR URL allowed for PR node itself).
Every relation: label starts with evidence class e.g. "SOURCE-DEFINED: calls X" / "WORKFLOW-OBSERVED: ..." / "PROPOSED: ..." / "UNKNOWN: ..." + matching tag + link to exact call-site line / workflow needs line at full SHA. MISSING relationships: NO arrow; instead a disconnected MISSING endpoint element near the gap (no relation to it, or relation only if source-defined to the endpoint itself — default: no arrow).
Views: id v01_... etc, title "NN — ...", description with evidence ceiling, include explicit element list, autoLayout LeftRight (TopBottom if chain is vertical-heavy). One view per numbered view unless method zoom warrants a second (suffix _zoom).
Also write ledger fragment markdown: table per view: Edge | Class | Source (path:line @sha8) | URL. Plus disconnected endpoints + evidence required. Plus per-PR compliance fragment: ALIGNED/PARTIAL/HOLD, exact gaps, source vs runtime.
Never invent file paths/lines: only from Phase 1 slice ledger or your own MCP read at pinned SHA. If line unknown, link file without #L and mark UNKNOWN line in ledger, or omit element. Quote strings: escape double quotes; avoid backticks issues none; keep labels <90 chars.
