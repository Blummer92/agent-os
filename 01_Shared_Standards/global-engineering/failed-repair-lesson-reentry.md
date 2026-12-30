# Failed Repair Lesson Re-entry

## Purpose
Prevent an active coding or pull-request repair loop from bypassing the already-implemented CKR6 retry boundary after a failed attempt.

## Required transition
When a governed implementation or repair attempt remains red or otherwise fails, preserve that attempt as the current `FailedRepairAttempt` before forming another repair hypothesis or repository mutation.

For the current failed attempt:
1. increase diagnostic resolution using current canonical GitHub evidence;
2. invoke the existing `agent_memory_context_manager.activate_repair_retry_lessons(...)` seam with the current `CodingKnowledgeRequest`, failed attempt, and repair/CI context;
3. preserve the returned retry-specific outcome on that exact attempt as `consumed`, `not-material`, or `unavailable-or-failed`;
4. require the returned `RepairRetryBoundaryPlan` to admit mutation before another repository mutation; and
5. reacquire mutable GitHub issue/PR/head/check state before continuing the still-authorized parent mission.

Every newly failed attempt creates a new CKR6 retry obligation. An outcome recorded for an earlier attempt cannot satisfy the current attempt.

Do not substitute a one-time initial `plan_lesson_preflight(...)` call for this retry transition. Do not build a second lesson selector, Notion reader, retry engine, or repair state model. The executable behavior remains owned by `08_Tooling/agent-memory-context-manager/CKR6_REPAIR_ACTIVATION.md`, `repair_lesson_activation.py`, CKR11, and the existing CKR6/CKR2 contracts.

## Subordinate bug capture
If a repair exposes a separate Agent OS defect and current policy permits bounded issue capture, that bookkeeping is subordinate to the active parent repair mission. After capture, continue the parent mission from its current retry boundary unless authorization, source of truth, scope, ownership, or another genuine stop condition changed. Issue creation alone is not a terminal repair state.

After a bug is created, linked, commented, or otherwise persisted, the mutation response is provisional evidence. Canonically read back the persisted defect evidence before treating capture as complete. Then reacquire the active parent issue/PR/branch/head/checkpoint and current check state before choosing the next repair or handoff action.

A correct diagnosis, bug record, evidence comment, or handoff artifact is intermediate evidence while an admitted same-lineage action remains. Continue the parent mission from its current retry boundary without another user prompt unless authorization, source of truth, scope, ownership, an excluded surface, or another genuine stop condition changed.

If canonical readback or parent-lineage reacquisition cannot be proven, fail closed with one explicit blocker naming the missing evidence and clearing condition. Do not convert missing readback into a completion claim, and do not fabricate repository-write, retry, merge, closure, workflow, credential, production, or external-write authority.

## Authority boundary
Lessons Learned remain advisory-only. Current GitHub governance, issue/PR state, authorization, repository code, tests, and exact-head validation remain authoritative. Lesson retrieval or consumption grants no implementation, merge, issue-closure, workflow/protected-setting, credential, production, external-write, or other authority.

If specialized knowledge is required and lesson activation returns insufficient/manual-review evidence, the next mutation remains blocked under the existing CKR6 contract. Otherwise use only the safe fallback already defined by CKR6; never invent replacement guidance.

## Version
0.2.0

## Changelog
- 0.2.0 requires canonical readback after subordinate bug persistence and parent issue/PR/branch/head/checkpoint plus check-state reacquisition before a failed-repair mission may continue or claim completion (#2635).
- 0.1.0 initial failed-repair lesson re-entry contract from #1901, reusing the merged #1873 repair-activation seam and recurrence lesson LL-51 without creating a duplicate runtime mechanism.

## Source
Issue #1901 established the retry-specific CKR6 boundary. Issue #2635 sharpens the existing subordinate-bug continuation/readback contract without creating a second continuation mechanism.


## Repeated generated-edit defect containment

When failed validation proves a syntax, parse, collection, or structural defect introduced by a broad/generated edit and the same transformation can recur elsewhere in the changed file set, the first reported location is evidence of a defect class, not evidence that the class occurs only once. Before the next repair mutation, inspect the full bounded changed file set for the same transformation pattern. After repair, run the smallest available syntax/compile/structural check that can detect another occurrence before publishing a new head.

This requirement composes with the existing failed-repair CKR6 re-entry boundary; it does not authorize a retry, create a parser framework, or replace exact-head validation. If the active execution surface cannot perform the bounded same-pattern inspection/check, preserve that capability blocker rather than claiming the first-site repair is exhaustive.

## After a verified repair

Publish one review comment for the verified head with
`08_Tooling/agent-os-execution-service/docs/ckr6-post-repair-review.md`. The
comment is advisory and never a condition of the repair.
