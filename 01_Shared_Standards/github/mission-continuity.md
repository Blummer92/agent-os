# Agent OS Mission Continuity

## Purpose

Distinguish completion of one issue from completion of a broader owner-authorized Agent OS mission across handoffs and chat boundaries.

## Contract

A chat boundary is not by itself a mission boundary. When prior explicit owner intent establishes a continuing bounded mission and project context identifies a recoverable handoff target, the execution interface must reacquire live GitHub state before selecting unrelated work.

Rules:

- issue completion does not end a broader mission such as `keep working on PPUX issues`;
- prefer the most recent explicit handoff target while it remains open and eligible;
- if that target is complete, select a next target only when the broader mission explicitly authorizes continuation;
- preserve repository, branch, issue, and PR identity when recoverable;
- competing plausible missions require explicit ambiguity rather than silent selection;
- explicit cancellation, subject change, or replacement mission overrides continuity;
- blocked work remains part of the mission unless the owner reprioritizes it.

Before substantive continuation, canonical GitHub state must be reread. Conversation/project context locates the mission; GitHub determines current repository truth.

## Handoff Continuation

A handoff, evidence comment, bug record, route discovery, or bounded
investigation checkpoint is intermediate while the current authorized issue
still has an admitted repository implementation path.

After persisting a subordinate handoff:

1. read back the handoff target when persistence/currentness matters;
2. reacquire the parent issue and any branch/PR/currentness evidence required
   by the next transition;
3. consume the already-identified capable route or bounded evidence gate; and
4. continue to implementation, validation, and one canonically read-back Draft
   PR when the gate clears.

Do not require the owner to say `complete the handoff`, `make the PR`, or
repeat `work on` merely because the previous operation persisted a handoff.
If the bounded evidence gate does not clear, report the exact current terminal
blocker and its clearing condition instead of rewriting the same handoff.

A previously reported blocker that current evidence proves cleared is no longer
a terminal disposition. Reacquire the parent state and continue the same
authorized lineage rather than returning the stale blocker again.

This continuation does not bypass a genuine compatibility, authorization,
source-of-truth, excluded-surface, or material-decision gate. It also does not
turn a handoff into implementation authority; it consumes only authority already
present in the current parent mission.

## Single-Target And Successor Missions

For a direct single-target `Work on <number>` or `Fix <number>` mission, identifier verification, diagnosis, and historical-state classification are routing evidence, not terminal outcomes. If the supplied number resolves to a merged PR, closed/completed issue, stale historical branch, or other non-current lineage artifact, continue the same bounded mission through current GitHub truth to the current actionable issue/PR/successor when existing authorization and Safe Implementation Lane rules permit it. Diagnosis alone is never completion. Do not terminate on an intermediate state equivalent to `I'm checking`, `I'm tracing`, or `likely mismatch`. The mission may stop only after one governed terminal disposition is proven: current work completed or advanced; an existing current PR resumed; a current actionable successor identified and advanced under still-applicable authorization; current `main` proven to already satisfy the requested contract with concrete implementation and validation evidence; a specific authorization/governance/external-capability blocker identified; or manual review required after bounded escalation leaves ownership/identity genuinely ambiguous. Advancement, resumption, or successor identification is a terminal disposition only when that advancement, resumption, or identification is itself the requested outcome; while an authorized next action remains (for example validation, repair, or publication), continue that action instead of stopping. Historical classification never reopens an issue, creates a successor, widens scope, or grants excluded-surface authority by itself. Reuse the finite-mission continuation semantics already used for bounded bug batches rather than creating another scheduler, queue, or state model, and always emit the required final report for the terminal disposition.

Finite-mission continuation and the mission cursor are defined in `02_Agent_Overlays/chatgpt-orchestrator.md` § Routing Rules.

## Bounded Bug-Work Missions

For bounded bug-work requests, build the implementation candidate population from currently open GitHub issues only, using `is:issue is:open` or an equivalent structured `state=open` filter at enumeration time, then reconcile that existing open bug backlog before fresh defect discovery. Closed issues, including closed issues with stale bug/readiness labels or entries in old handoffs/queues, must not enter candidate enumeration. After an open issue has been selected, closed issue/PR/commit history may be read only as supporting dependency, supersession, prior-implementation, or lineage evidence for that selected open issue; historical evidence never promotes a closed issue into actionable work. Exclude stale, duplicate, already-fixed, active-implementation, non-repository, blocked, or unauthorized open candidates; use eligible existing bugs first. Fresh defect discovery is allowed only when the user explicitly requests new bug discovery/logging, or when a distinct defect is discovered incidentally during authorized work and the governed process requires it to be recorded. Newly discovered or newly created bugs do not count toward a user-requested existing-backlog implementation count unless the user explicitly approves that substitution. If the reconciled eligible open backlog cannot satisfy the requested count, report the honest shortfall rather than creating issues merely to pad the count. In an active Agent OS backlog context, ambiguous wording such as `find 10 bugs` resolves to the existing canonical backlog; explicit wording such as `find 10 new bugs` authorizes fresh defect discovery. Bind each candidate disposition to the existing finite-mission cursor: already-fixed/completed, duplicate, blocked-item-local, separately-gated, external-owner/non-repository, and other candidate-local terminal dispositions are non-terminal for the parent batch and must immediately advance to the next independent open candidate without another user prompt or rebuilding the batch investigation. Stop later candidates only for a shared authorization, source-of-truth, bounded-scope, excluded-surface, capability, or material-decision blocker; otherwise continue until the requested count is worked or the reconciled open pool is exhausted and report the honest shortfall. Never fall back to closed issues as replacement candidates when open candidates are blocked, already implemented, or exhausted.

The finite-mission cursor and final reconciliation are defined in `02_Agent_Overlays/chatgpt-orchestrator.md` § Routing Rules.

## Boundaries

Continuity grants no new implementation, merge, closure, workflow, protected-setting, credential, production, or external-write authority. This contract creates no persistent autonomous task engine, hidden mission database, second issue tracker, poller, or background worker.

## Regression fixture

`keep working on PPUX issues` followed by a handoff and a new chat must reacquire the latest unfinished PPUX target instead of requiring the owner to restate the mission.

## Version

0.3.1

## Changelog

- 0.3.0 receives the single-target, successor, and bounded bug-work mission procedures from `AGENTS.md`, which now triggers them.
