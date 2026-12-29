# Lifecycle simplification: one path per stage

Companion to the [system map](../unified_lifecycle/README.md). The map shows what calls what. This page
says who owns each step, where to look when an assignment stops, and which duplicates were removed.
`before_after.c4` has the small views: `before`, `after`, and `connected` for the production connections.

Everything here is source and test evidence. No part of the automatic path was observed running live.

## One owner per transition

| Transition | Owner | Source of truth | Resumes by |
|---|---|---|---|
| Request | `Ckr6AutonomyService.register` with `OwnerAuthorizedIntake` | Owner record on the issue; sealed copy in `approvals.db` | `reconcile` |
| Coding admission | `Ckr6AutonomyService.verify_coding_head` | Signed receipt in `heads.db` and the exact-head status | `reconcile` (`due_stage`) |
| Claim | `Executor` / `try_claim_execution` | Scheduler SQLite row | Same held token, `adapter.reconcile` |
| Guided execution | `_run_claimed_stage` -> `_guided_invoke` | `guidance_delivery` on the Scheduler task | `_check_recovery_delivery`; never a relaunch |
| Result to PR head | `autonomous_cli publish-result` -> `AssignmentConnection.publish` | GitHub ref compare-and-swap, which also compares the grant ref | Next run reads the branch; next `reconcile` re-reads the head |
| CI | `Ckr6AutonomyService._latest_run` (read only) | GitHub runs for the exact head | Next `reconcile` |
| Independent QA | `autonomous_cli qa-sweep` -> `attest_independent_qa` | `qa_records.db`, keyed by assignment and head | Next `reconcile` re-reads it |
| Completion or repair | `AssignmentCompletion` | Settled Scheduler task plus the QA record | Next `reconcile` |
| Learning | `after_verified_qa` -> `EngineeringLearningIntake.after_task` | Private journal, one key per event | Same event key is idempotent |
| Publication | `run_protected_publisher` (separate UID) | Title reservation ref plus private receipt | Publisher's own scan; reconciles by reading |

**Where did it stop?** `Ckr6AutonomyService.reconcile` returns one line per PR: the state (`qa-pending`,
`awaiting-governed-merge`, ...) and a reason that carries the learning status. Publication reports
separately, because it is a separate permission.

Four trust decisions stay separate: admission to code, proof that guidance was in the launch, independent
QA, and permission to publish. None of them implies another.

## Trace 1: a normal assignment

1. The owner's record authorizes one scope. `register` seals it.
2. `reconcile` admits head A with a signed, independently aggregated receipt.
3. The Scheduler claims the task once. The launch carries verified guidance or refuses to start.
4. The host records the worker's exact files. A separate process with a separate credential and grant
   publishes them as head B. Completion accepts B only if its content is that record. The task is `COMPLETED`, so `advance` goes to completion, never back
   into coding. With no QA record yet, the state is `qa-pending`.
5. Signed QA for this assignment and head B arrives, possibly while the host is down.
6. The next `reconcile` verifies it and calls `after_verified_qa`. CKR5 either finds nothing reusable,
   matches an existing lesson, or stages one proposal.
7. The publisher finds the proposal in its own scan. It checks switch, policy, qualification and grant,
   reserves the title permanently, creates one dormant page, and reads it back through a separate client.
8. An uncertain create is never repeated. Later scans settle it by reading.

`tests/test_ckr6_assignment_learning_replay.py` runs these steps with the real internal components.
GitHub, the coding worker, Notion HTTP and the owner's reviewer, policy and grant answers are simulated.

## Trace 2: a failed-CI repair

On `main` this path stops. CI is only observed, QA `fail` yields `repair-task-approval-required`, and the
exact-head route refuses `REPAIR`. The re-entry exists only in open Draft #4374:

`reconcile` -> failed run for the exact head -> `TrustedCIFailureSource.register` -> lesson-first
diagnosis through `ModelGateway.invoke` -> `run_verified_ci_repair_stage` (Scheduler claim) ->
`ci-repair-output-awaiting-publication` -> new head -> CI and QA again.

In the target, the repair uses the same owner record, Scheduler claim, completion point and QA as trace 1.
#4374 adds a third copy of the dispatch body. When it is rebased, its repair stage should supply its own
admission to `_run_claimed_stage` instead.

## Ledger

### Consolidated or retired

| Stage | Kept | Removed | Why it was safe |
|---|---|---|---|
| Verified coding continuation | `Ckr6AutonomyService._resume_verified_coding` | Duplicated completion and Scheduler-claim continuation blocks in `advance` | Restart and publish retain distinct proof acquisition, refusal policies and successful return states; shared post-proof steps run once |
| Registration and per-head admission | `register`, `verify_coding_head`, `produce_direct_head` | `TrustedCoderHost.register_pr_task_approval`, `evaluate_authorized_pr_head`, `enqueue_ckr6_direct_head` and its pump, `authorized_head_lifecycle.py`, `TrustedPrAssignment` | No production caller. The kept path makes the same before and after checks and adds a signed receipt |
| Claude launch | Scheduler claim with `_guided_invoke` | `claude_launch_gate.py`, `ModelGateway.gate_launch` | No production caller, and it refused every launch once guidance was configured |
| Coding dispatch | `_run_claimed_stage` | Second copy of the post-admission body | Same refusal codes and read order; only admission differs and stays separate |
| Resume after QA | `AssignmentCompletion` via `reconcile` | `run_verified_qa_handoff`, `resume_verified_qa_handoff`, learning at the end of a coding session | The first ran only right after coding; the second had no caller |
| Publication trigger | Publisher's own journal scan | `connect_trusted_host`, `bind_private_journal_wake`, `publish_learning_event` | The wake granted nothing and the scan already had to cover lost wakes |
| Publication route | `consume_protected_novel_event` -> `publish_staged_novel_create` | `consume_protected_event`, `publish_staged_reviewed_create`, `qa_draft.py` | CKR5 drafts never carry the Area and Supporting Cases that the writer requires, so the removed route could not publish one |

### Kept on purpose

| Item | Reason |
|---|---|
| Notion writer, `live.py`, `create_reservation.py`, receipts and readback | The one writer; unchanged |
| Owner push-to-main lane (`auto_publish.main`) | Manual publishing with its own authority |
| PR-comment admission (`run_guarded_host`) | An owner's direct command is a different admission decision |
| `refresh_pr_request`, `ckr6_hosted_refresh` | Request refresh, not admission |
| `qa_record_from_engineering_readback` | Projects the QA App's check for issue acceptance, a different record and trust source |
| `qa_readiness.py` and its CI job | Evidence only; it cannot start publication |

### Still duplicated

| Item | What blocks it |
|---|---|
| `task_qa_acceptance.py` repeats the signed-QA read | Static search found no production importer, but the live QA-v2 reader does not bind the current issue-body digest. Keep v1 until supported-host caller inventory and owner-approved criteria-binding disposition are proved. Do not silently weaken signed QA-v2 or delete its distinct controls. |
| `Ckr6AutonomyService.advance` still overlaps with #4373 | The separate open Draft #4373 changes the same service. Rebase and rerun all contract checks after it merges; #4374 and #4379 are already merged. |
| 8-key and 9-key Scheduler claims | Two admission decisions. Merging them needs the owner-comment publisher host, which does not exist (map edge E044) |

## Production connections

The five gaps this page used to list, and what each one is now. Nothing is deployed.

| Gap | In the repository now | Still outside it |
|---|---|---|
| `load_autonomous_continuation` bindings | `AssignmentConnection` composes the claim, checkout, worker, receipts and completion from existing parts | The installed file, its claim and checkout |
| Scheduled `reconcile` | [Unit templates](../ckr6-autonomy-units/README.md), all off | Installing and enabling them |
| Signed QA producer | `qa-sweep` finds the pinned run and calls the existing `attest_independent_qa` | The pinned QA workflow and the signing key |
| Notion publisher supervisor | `publisher_service` loads the owner's four providers; timer template | The providers, the credentials and the second user |
| Caller for the result publisher | `publish-result` calls `publish_verified_head_result`, which shares one body with `publish_scoped_result` | The owner's `publication-record` comment and grant ref, and the publish token |

`publish_scoped_result` could not serve this route. It needs an owner comment per head, needs the worker's
base to equal the PR head, and needs blobs that nothing uploaded. Completion also needed a commit SHA from
a worker that has no Git access. So the admission step is separate and everything after it is shared.

**Why this adds no second path.** There is no new Scheduler, queue, store, writer, QA engine, dispatch body
or workflow. `AssignmentConnection` calls `run_verified_head_coding_stage` and `AssignmentCompletion`; it
has no loop, retry or approval. Worker receipts use the existing private journal. The Notion writer, its
reservation and its readback are unchanged.

**One defect fixed on the way.** The direct producer told the lesson selector only a task number. With one
active lesson in Notion it could neither match it nor rule it out, so every assignment would have stopped.
It now passes the criteria the owner approved. More than 20 pieces of 512 characters stops the evaluation
instead of reading part of it.

## Lesson delivery, stage by stage

| Stage | Test in `test_ckr6_production_connection.py` | What it shows |
|---|---|---|
| Selected | `test_stage_1_*` | A later assignment finds an active lesson without its ID. A dormant or unrelated one is not selected |
| Exact revision | `test_stage_2_*` | Selection carries revision and digest. A lesson edited afterwards stops the launch |
| Carried and received locally | `test_stage_3_and_4_*` | The launch record is bound, and the local worker process got the text |
| Received by the model | none | **Unproven.** The CLI exposes no provider receipt (E032) |
| Used | `test_stage_5_*` | **Unproven.** The existing review reports `provider-receipt-unverified` |

The test switches the lesson on itself. **Activation is BLOCKED:** nothing here does it, because Notion
documents no revision precondition for page updates and no exclusive-ownership contract is approved.

## Before this can run live

Everything in the "Still outside it" column, plus a worker sandbox. The
[install guide](../ckr6-autonomy-units/README.md) has the steps, limits and rollback.

An installed `ckr6_host_bindings.py` that still passes `qa_handoff` is refused. Remove that argument and
register the assignment with the autonomy service, or learning after QA will not resume for it.
