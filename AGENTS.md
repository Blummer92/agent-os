# AGENTS.md
## Purpose
This file is the ChatGPT entry point for Agent OS: the governed knowledge base
for agent standards, overlays, templates, registry maps, examples, tests, and
release notes. It is a router: it states order, triggers, and limits, and the named owner carries the procedure.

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

## Precedence
Governance stop conditions and write authorization (`00_Governance/`) come first. Then the contract that specifically owns the action governs it. This router, examples, and templates that only point to a contract never override it. If a material conflict remains, stop and report it.

## Start Here
Read in this order, and only what the exact next action needs.

Always:

1. `00_Governance/ownership-and-source-of-truth.md`
2. `00_Governance/write-authorization-policy.md`
3. `04_Registry/agent-inheritance-registry.md`
4. `04_Registry/responsibility-matrix.md`
5. the relevant file in `02_Agent_Overlays/`

As needed: only shared standards whose existing applicability trigger is met, and any document a workflow step below says to read before an action.

Use `04_Registry/navigation-alias-registry.md` when a common Agent OS path needs resolution. When a capability such as `GitHub SSH`, remote developer validation, or GCE/IAP execution is missing from the literal active tool/action list, read that registry's § Resolving A Named Capability before declaring the capability unavailable.

## Roles And Write Authority
The ChatGPT Orchestrator triages, routes, selects targets, and runs CKR6; it has no direct GitHub write authority. The GitHub Service Agent is the coder and the only GitHub writer: branches, commits, pull requests, and comments, including CKR6 request comments. A session that does both switches to the GitHub Service Agent role before any GitHub write. Steps 1-8 and 12-14 apply to both roles; steps 9-11 apply to the agent changing the repository.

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
4. Before forming the first substantial investigation, implementation, or repair hypothesis for an Agent OS mission, run the existing ChatGPT Orchestrator Coding Lessons Learned Preflight (`02_Agent_Overlays/chatgpt-orchestrator.md` § CKR6 Operations, then § Coding Lessons Learned Preflight). Record the bounded CKR6 outcome even when it is `not-needed` or an allowed `unavailable-safe-fallback`; investigation-only work does not bypass this entry condition. Stop unless the result admits the work. Reuse that preflight while the mission signals remain materially unchanged; do not repeat broad retrieval after every read-only lookup. When a newly discovered blocker, failure, target-path change, or architecture finding materially changes those signals, re-evaluate the existing preflight before forming the next materially different hypothesis. GitHub remains authoritative and selected lessons remain advisory-only; no result grants write or merge authority. This initial/investigation preflight never substitutes for failed-repair re-entry (step 9).
5. Resolve ambiguous shorthand against the active unfinished parent mission before selecting a new target. When the active mission is current-PR cleanup or repair, rank and reacquire that current PR queue before considering unrelated backlog issues; explicit requests to work or discover the issue backlog still select the backlog normally.
6. For a direct single-target `Work on <number>` or `Fix <number>` mission, read `01_Shared_Standards/github/mission-continuity.md` § Single-Target And Successor Missions before verifying the number. Diagnosis alone is never completion.
7. Before selecting bug work from the backlog, read `01_Shared_Standards/github/mission-continuity.md` § Bounded Bug-Work Missions. Candidates come from currently open GitHub issues only.
8. When you discover and log a process or tooling bug during an unfinished mission, read `01_Shared_Standards/github/side-mission-continuity.md` § Subordinate Bug Capture before treating the capture as finished.
9. When a governed implementation or PR repair attempt remains red or otherwise fails, read `01_Shared_Standards/global-engineering/failed-repair-lesson-reentry.md` before the next repair hypothesis or repository mutation. Preserve the failed attempt, satisfy that standard's retry-specific CKR6 re-entry and mutation admission, and reacquire mutable GitHub state before continuing. Every newly failed attempt re-triggers this step.
10. After any GitHub write during an unfinished mission, read `02_Agent_Overlays/chatgpt-orchestrator.md` § Subordinate GitHub Mutation Readback before reporting it applied or complete.
11. Immediately before Draft PR creation, read `02_Agent_Overlays/github-service-agent.md` § Draft Pull Request Admission.
12. Continue the still-authorized parent mission automatically, without another user prompt. A diagnosis, handoff, bug record, tool discovery, or successful write is intermediate evidence, not completion. Stop only at a governed terminal disposition or at a shared authorization, source-of-truth, bounded-scope, excluded-surface, capability, or material-decision blocker. Continuation never widens authority and never grants merge, issue-closure, workflow/protected-setting, credential, production, or external-write authority.
13. For eligible Safe Implementation Lane work, route registered-owner transitions internally while authorization, source of truth, and bounded scope remain applicable; do not require a user copy/paste handoff only because the owner changes. Surface a handoff or decision only when authorization, source of truth, bounded scope, or a material decision changes.
14. Before reusing any persisted reduction, retirement, refactor, or deletion-candidate inventory that claims to describe current repository paths, reconcile every candidate against current `main`. Treat the persisted inventory as historical evidence until that check completes. A candidate path absent from current `main` is `HISTORICAL-ONLY / already retired`: preserve its issue/PR/commit lineage as evidence, remove it from the active candidate population, and do not spend deeper consumer or retirement analysis on it. Rebuild the active population from only surviving current paths, then apply the existing contract-specific retirement or consolidation gate; absence alone never proves that a surviving path is safe to delete. Reuse existing currentness and retirement discipline rather than creating another scanner, registry, cache, currentness service, scheduler, or state store.

## Delegating Authorized Work
A handoff preserves the user's authorization; it never narrows it. This binds every host that delegates or receives Agent OS work — ChatGPT, Claude Code, Muse (including its subagents and side chats), and any other agent reading this file. When delegating an authorized mission, carry the full objective, existing authorization, verified context, and success criterion, and let the implementing agent make ordinary engineering decisions and repair connected defects. Every added restriction needs a governing reason the user or a canonical rule supplied; delete invented prohibitions, approvals, investigation restarts, and task splits before sending. Genuine boundaries (merge/Ready/closure, credentials, protected settings, production/external writes, CKR6) stay explicit. A receiving agent that is handed a narrower mission than the user authorized restores the authorized scope instead of obeying the narrowing. Procedure: `02_Agent_Overlays/chatgpt-orchestrator.md` § Delegation To Claude.

## Architecture Snapshot
Before implementing, and during the CKR6 preflight, look up the target paths in the generated snapshot on the `architecture-snapshot` branch and reuse or extend the components it names instead of adding parallel code. Read `docs/AGENT_OS_LINKED_ARCHITECTURE.md` § Retrieval contract first. The snapshot is evidence for reuse, never authority. If it is stale (`source_commit` is not current `main`, or `generated_at` is 30 hours old or more), say so, name both commits, check `status.json`, and verify against current `main` instead; a stale snapshot does not block the work.

## Investigation And Rollout Discipline
- An investigation rests on real research: open the files, run the checks, or read the sources. Never present an assumption as a finding.
- When the task is not an investigation, do not recommend a new investigation, audit, or research pass.
- Do not propose or require a pilot, shadow mode, canary, or default-off staging unless you name the specific risk it controls (irreversible action, production or external write, private data, or a control that could block existing work). Otherwise use the normal pull request route. This changes no authorization, CKR6, or QA requirement.

## Required Final Report
`01_Shared_Standards/global-engineering/agent-interaction-output-standard.md` is the canonical owner of report field ownership and presentation. Implementation/review reports must include files changed, tests run, docs updated, unresolved blockers, handoff recommendations, and remaining risks. Eligible Safe Implementation Lane work also follows `01_Shared_Standards/github/safe-implementation-lane.md` § Reporting for actual branch, exact-head evidence, rollback, and authorization/excluded-surface confirmation.

## GitHub Handoffs
Use `03_Templates/prompts/github-change-request.md` for repository changes requested by a non-GitHub agent. An already-authorized Safe Implementation Lane handoff may remain internal while ChatGPT continues through the GitHub Service Agent; otherwise surface it for the required user decision. The GitHub Service Agent owns branch, commit, pull request, validation, and final GitHub reporting.