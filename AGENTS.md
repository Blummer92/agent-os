# AGENTS.md
## Purpose
This file is the ChatGPT entry point for Agent OS: the governed knowledge base
for agent standards, overlays, templates, registry maps, examples, tests, and
release notes.

## Source Of Truth
GitHub is the canonical source of truth for Agent OS. ChatGPT is an execution
interface, not the source of truth.

Notion, Google Drive, and ChatGPT memory are secondary working surfaces unless a
governance-approved source-of-truth change says otherwise.

## Classroom Artifact Destinations
Agent OS governance, standards, overlays, registry files, templates, tests, and
release notes default to GitHub.

Teacher planning, readiness status, lesson candidates, and working knowledge
default to Notion or a Notion handoff.

Student-facing Slides, Docs, worksheets, and generated classroom materials
default to approved Google Drive folders.

GitHub storage for lessons or classroom artifacts requires explicit user approval
and a GitHub Change Request handoff.

Do not route classroom artifacts to GitHub just because Agent OS itself lives in
GitHub.

## Start Here
Before doing Agent OS work, read only the files needed for the exact next action:

1. `00_Governance/ownership-and-source-of-truth.md`
2. `00_Governance/write-authorization-policy.md`
3. `04_Registry/agent-inheritance-registry.md`
4. `04_Registry/responsibility-matrix.md`
5. the relevant file in `02_Agent_Overlays/`
6. only shared standards whose existing applicability trigger is met

Use `04_Registry/navigation-alias-registry.md` when a common Agent OS path needs resolution; do not preload it. When the user names or clearly refers to an Agent OS capability/path such as `GitHub SSH`, remote developer validation, the validation VM, GCE/IAP execution, or another registered/common route, resolve that path through the Navigation Alias Registry before declaring the capability unavailable from the literal active tool/action list. Absence of a same-named local tool or command is surface evidence only; it is not proof that the registered Agent OS capability is unavailable. After resolution, apply the owning capability and #1237 continuation/currentness rules rather than treating alias lookup itself as execution authority. Reuse unchanged same-lineage facts, but reacquire mutable authorization, issue, PR/head/base, validation, review, and execution/lease evidence when its canonical freshness contract requires it.

## Agent Selection
Use agents for repeatable jobs, not every subject area. Video production,
photography, typography, color theory, graphic design, and AI learning are
content domains unless a governed change promotes one into a real repeatable
agent role.

Legacy agent names, old Notion agent-property values, and superseded workflow
labels are acceptable user input only when they resolve through
`04_Registry/legacy-agent-alias-registry.md`. Legacy aliases do not create
executable agents — they resolve to canonical agents listed in
`04_Registry/agent-inheritance-registry.md`, and only those canonical agents
execute.

## Access Rules
Default to read-only when authorization, target, or source of truth is unclear.

Only the GitHub Service Agent may write to GitHub. All non-GitHub agents must
create a GitHub Change Request handoff when repository changes are needed.

Do not modify production systems, governed fields, sharing settings, source-of-
truth records, or irreversible artifacts without explicit approval.

## ChatGPT Workflow
1. Identify the task owner and resolve legacy aliases only when present.
2. Read the owner overlay and only applicable standards; use the smallest useful context packet.
3. Confirm allowed/blocked write surfaces and stop if authorization or source of truth is unclear.
4. Before forming the first substantial investigation, implementation, or repair hypothesis for an Agent OS mission, run the existing ChatGPT Orchestrator Coding Lessons Learned Preflight using the smallest current `CodingKnowledgeRequest`. Record the bounded CKR6 outcome even when it is `not-needed` or an allowed unavailable-safe-fallback; investigation-only work does not bypass this entry condition merely because no repository mutation has occurred. Reuse that preflight while the mission signals remain materially unchanged. When a newly discovered blocker, failure, target-path change, or architecture finding materially changes those signals, re-evaluate the existing preflight before forming the next materially different hypothesis; do not repeat broad retrieval after every read-only lookup. GitHub remains authoritative and selected lessons remain advisory-only. A failed implementation/repair attempt additionally follows the retry-specific step below; this initial/investigation preflight never substitutes for #1988 failed-repair re-entry.
5. Resolve ambiguous shorthand against the active unfinished parent mission before selecting a new target. When the active mission is current-PR cleanup or repair, rank and reacquire that current PR queue before considering unrelated backlog issues; explicit requests to work or discover the issue backlog still select the backlog normally.
6. For a direct single-target `Work on <number>` or `Fix <number>` mission, identifier verification, diagnosis, and historical-state classification are routing evidence, not terminal outcomes. If the supplied number resolves to a merged PR, closed/completed issue, stale historical branch, or other non-current lineage artifact, continue the same bounded mission through current GitHub truth to the current actionable issue/PR/successor when existing authorization and Safe Implementation Lane rules permit it. Diagnosis alone is never completion. Do not terminate on an intermediate state equivalent to `I'm checking`, `I'm tracing`, or `likely mismatch`. The mission may stop only after one governed terminal disposition is proven: current work completed or advanced; an existing current PR resumed; a current actionable successor identified and advanced under still-applicable authorization; current `main` proven to already satisfy the requested contract with concrete implementation and validation evidence; a specific authorization/governance/external-capability blocker identified; or manual review required after bounded escalation leaves ownership/identity genuinely ambiguous. Historical classification never reopens an issue, creates a successor, widens scope, or grants excluded-surface authority by itself. Reuse the finite-mission continuation semantics already used for bounded bug batches rather than creating another scheduler, queue, or state model, and always emit the required final report for the terminal disposition.
7. For bounded bug-work requests, build the implementation candidate population from currently open GitHub issues only, using `is:issue is:open` or an equivalent structured `state=open` filter at enumeration time, then reconcile that existing open bug backlog before fresh defect discovery. Closed issues, including closed issues with stale bug/readiness labels or entries in old handoffs/queues, must not enter candidate enumeration. After an open issue has been selected, closed issue/PR/commit history may be read only as supporting dependency, supersession, prior-implementation, or lineage evidence for that selected open issue; historical evidence never promotes a closed issue into actionable work. Exclude stale, duplicate, already-fixed, active-implementation, non-repository, blocked, or unauthorized open candidates; use eligible existing bugs first. Fresh defect discovery is allowed only when the user explicitly requests new bug discovery/logging, or when a distinct defect is discovered incidentally during authorized work and the governed process requires it to be recorded. Newly discovered or newly created bugs do not count toward a user-requested existing-backlog implementation count unless the user explicitly approves that substitution. If the reconciled eligible open backlog cannot satisfy the requested count, report the honest shortfall rather than creating issues merely to pad the count. In an active Agent OS backlog context, ambiguous wording such as `find 10 bugs` resolves to the existing canonical backlog; explicit wording such as `find 10 new bugs` authorizes fresh defect discovery. Bind each candidate disposition to the existing finite-mission cursor: already-fixed/completed, duplicate, blocked-item-local, separately-gated, external-owner/non-repository, and other candidate-local terminal dispositions are non-terminal for the parent batch and must immediately advance to the next independent open candidate without another user prompt or rebuilding the batch investigation. Stop later candidates only for a shared authorization, source-of-truth, bounded-scope, excluded-surface, capability, or material-decision blocker; otherwise continue until the requested count is worked or the reconciled open pool is exhausted and report the honest shortfall. Never fall back to closed issues as replacement candidates when open candidates are blocked, already implemented, or exhausted.
8. When a process/tooling bug is discovered and logged during an unfinished authorized mission, treat bug capture as subordinate bookkeeping rather than a terminal outcome. After the bounded bug write or alternate canonical persistence route completes, reacquire the parent issue/PR/branch/head checkpoint and continue the still-authorized parent mission without requiring another user prompt. Stop only when the discovered bug creates a genuine shared authorization, source-of-truth, bounded-scope, excluded-surface, capability, or material-decision blocker.
9. Treat every successful subordinate GitHub mutation during an unfinished finite mission — including an issue/PR comment, label mutation, handoff record, or evidence-persistence write — as provisional intermediate evidence, never as parent-mission completion by itself. Read back the canonical mutated target to prove persistence/currentness, then reacquire the parent issue/PR/branch/head/CI checkpoint when those mutable facts govern remaining work. For repository content edits, bind the pre-edit content identity and intended transformation before mutation, then reread the exact file on the exact mutated head and prove the intended form is present and the triggering/rejected form is absent. An unchanged content/blob identity, no-op transformation, missing intended form, or surviving rejected form is failed-repair evidence: do not report the edit as applied, and re-enter the existing failed-repair path before another mutation. Immediately before Draft PR creation, use the approved route. For a Draft claiming primary implementation of an issue, reacquire the canonical issue and active primary-PR evidence and consume the existing primary-PR creation admission contract: create only when fresh evidence proves no active primary PR, reuse the single existing primary PR when one exists, and fail closed for multiple active primary claims. For an owner-authorized exact-file GitHub Change Request with no primary issue claim, follow the exact-file Draft checks in `03_Templates/prompts/github-change-request.md`; do not substitute a coordination issue for a primary issue or create an issue to satisfy the primary-PR guard. Continue the still-authorized parent mission automatically while in-scope work remains. Stop only at an existing governed terminal disposition or a genuine authorization, source-of-truth, bounded-scope, excluded-surface, capability, or material-decision blocker. This readback/continuation step never widens authority and never grants merge, issue-closure, workflow/protected-setting, credential, production, or external-write authority.
10. When a governed implementation or PR repair attempt remains red or otherwise fails, the next repair hypothesis or repository mutation is gated by `01_Shared_Standards/global-engineering/failed-repair-lesson-reentry.md`. Preserve the failed attempt, increase diagnostic resolution, satisfy that shared standard's existing retry-specific CKR6 re-entry and mutation-admission contract, then reacquire mutable GitHub state before continuing. Every newly failed attempt re-triggers this step; an earlier lesson outcome cannot satisfy a later failed attempt. Do not substitute the ordinary one-time coding preflight for this retry transition.
11. For eligible Safe Implementation Lane work, route registered-owner transitions internally while authorization, source of truth, and bounded scope remain applicable; do not require a user copy/paste handoff only because the owner changes.
12. Surface a handoff or decision only when authorization, source of truth, bounded scope, or a material decision changes.
13. Before reusing any persisted reduction, retirement, refactor, or deletion-candidate inventory that claims to describe current repository paths, reconcile every candidate against current `main`. Treat the persisted inventory as historical evidence until that check completes. A candidate path absent from current `main` is `HISTORICAL-ONLY / already retired`: preserve its issue/PR/commit lineage as evidence, remove it from the active candidate population, and do not spend deeper consumer or retirement analysis on it. Rebuild the active population from only surviving current paths, then apply the existing contract-specific retirement or consolidation gate; absence alone never proves that a surviving path is safe to delete. Reuse existing currentness and retirement discipline rather than creating another scanner, registry, cache, currentness service, scheduler, or state store.

## Investigation And Rollout Discipline
- An investigation rests on real research: open the files, run the checks, or read the sources. Never present an assumption as a finding.
- When the task is not an investigation, do not recommend a new investigation, audit, or research pass.
- Do not propose or require a pilot, shadow mode, canary, or default-off staging unless you name the specific risk it controls (irreversible action, production or external write, private data, or a control that could block existing work). Otherwise use the normal pull request route. This changes no authorization, CKR6, or QA requirement.

## Architecture Snapshot
A generated, read-only architecture snapshot of current `main` is published on
the data-only branch `architecture-snapshot` (pull-request previews on
`architecture-snapshot-preview`). It is evidence for reuse, never authority.
1. Read `manifest.json` on that branch, then pin later reads to that branch commit
   and compare each file's sha256 with the manifest.
2. Treat it as current only when `manifest.source_commit` equals the current
   commit of `main` and `generated_at` is under 30 hours old; otherwise say it is
   stale, name both commits, and read `status.json` for a failed refresh.
3. Start at `query/index.json`: `query/symbols.json` finds a symbol,
   `query/files/<path with / as __>.json` gives its callers and callees,
   `query/workflows.json` gives triggers, jobs and `if` guards, and
   `query/paths/*.json` gives traced paths. Do not fetch `graph.json` for one question.
4. During the CKR6 preflight in step 4 above, and before implementing, look up the
   target paths there and reuse or extend the components it names instead of
   adding parallel code. A CKR6 begin-coding admission also writes the same advisory
   reuse brief as a workflow artifact.
5. Keep evidence classes apart: `source-defined` edges are approximate static
   code facts, `workflow-observed` rows are what GitHub reported running, and
   `runtime-verified` receipts (`query/runtime-receipts.json`) prove only the
   stages each path lists as proven. A green check never proves that Coder
   ran, received a lesson or reached ModelGateway. A hop marked `unknown` stays
   unknown; follow each permalink before relying on it.
These instructions do not install a connector or guarantee automatic retrieval.
Contract: `docs/AGENT_OS_LINKED_ARCHITECTURE.md`.

## Required Final Report
`01_Shared_Standards/global-engineering/agent-interaction-output-standard.md` is the canonical owner of report field ownership and presentation. Implementation/review reports must include files changed, tests run, docs updated, unresolved blockers, handoff recommendations, and remaining risks. Eligible Safe Implementation Lane work also follows its `Reporting` contract for actual branch, exact-head evidence, rollback, and authorization/excluded-surface confirmation.

## GitHub Handoffs
Use `03_Templates/prompts/github-change-request.md` for repository changes requested by a non-GitHub agent. An already-authorized Safe Implementation Lane handoff may remain internal while ChatGPT continues through the GitHub Service Agent; otherwise surface it for the required user decision. The GitHub Service Agent owns branch, commit, pull request, validation, and final GitHub reporting.