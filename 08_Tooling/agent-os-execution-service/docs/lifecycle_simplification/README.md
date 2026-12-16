# Lifecycle simplification: one path per stage

Companion to the [system map](../unified_lifecycle/README.md). The map shows what calls what. This page
says who owns each step, where to look when an assignment stops, and which duplicates were removed.
`before_after.c4` has the two small views.

Everything here is source and test evidence. No part of the automatic path was observed running live.

## One owner per transition

| Transition | Owner | Source of truth | Resumes by |
|---|---|---|---|
| Request | `Ckr6AutonomyService.register` with `OwnerAuthorizedIntake` | Owner record on the issue; sealed copy in `approvals.db` | `reconcile` |
| Coding admission | `Ckr6AutonomyService.verify_coding_head` | Signed receipt in `heads.db` and the exact-head status | `reconcile` (`due_stage`) |
| Claim | `Executor` / `try_claim_execution` | Scheduler SQLite row | Same held token, `adapter.reconcile` |
| Guided execution | `_run_claimed_stage` -> `_guided_invoke` | `guidance_delivery` on the Scheduler task | `_check_recovery_delivery`; never a relaunch |
| Result to PR head | `publish_scoped_result` (**no production caller**) | GitHub ref compare-and-swap | Next `reconcile` re-reads the head |
| CI | `Ckr6AutonomyService._latest_run` (read only) | GitHub runs for the exact head | Next `reconcile` |
| Independent QA | `attest_independent_qa` | `qa_records.db`, keyed by assignment and head | Next `reconcile` re-reads it |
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
4. The result is published as head B. The task is `COMPLETED`, so `advance` goes to completion, never back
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
| `task_qa_acceptance.py` repeats the signed-QA read | The mutation-gate workflow names its test file. Removal needs an owner-approved workflow edit, and its issue-criteria digest check must move first |
| `Ckr6AutonomyService.advance` has its verify, complete, continue block twice | Open Drafts #4373, #4374 and #4379 edit that file |
| 8-key and 9-key Scheduler claims | Needs the protected publisher host that does not exist yet (map edges E044, E056) |

## Before this can run live

- An owner-installed `load_autonomous_continuation` that supplies the Scheduler store and claim, coding
  callback, signed-QA reader, `read_verified_learning_head` and `AssignmentCompletion`.
- A scheduled `autonomous_cli reconcile`.
- A deployed QA producer with its own signing key.
- The publisher supervisor, with qualification, policy and grant providers.
- A production caller for `publish_scoped_result`.

An installed `ckr6_host_bindings.py` that still passes `qa_handoff` is refused. Remove that argument and
register the assignment with the autonomy service, or learning after QA will not resume for it.
