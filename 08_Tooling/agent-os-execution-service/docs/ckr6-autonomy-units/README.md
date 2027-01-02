# Units for the autonomous assignment lifecycle

**Templates only. Nothing here is installed, enabled or verified on any host.** Every switch ships off. Installing these files, creating credentials and turning a switch on are separate owner decisions.

| Unit | Command | May change | Credentials in its own `/etc/agent-os/<unit>.env` |
| --- | --- | --- | --- |
| `agent-os-ckr6-reconcile` | `reconcile` | Producer dispatch, CKR6 commit status, Scheduler claim, one worker launch, private learning journal | `GITHUB_TOKEN` (read, Actions dispatch), `AGENT_OS_CKR6_STATUS_TOKEN`, status-writer identity, `AGENT_OS_QA_*` (to check signed records), `AGENT_OS_CKR6_CONFIG` and `NOTION_TOKEN` for the lesson lookup, and the worker's own `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` |
| `agent-os-ckr6-publish-result` | `publish-result` | One commit on the approved PR branch | `GITHUB_TOKEN` (read), `AGENT_OS_CKR6_PUBLISH_TOKEN` (contents write), `AGENT_OS_CKR6_CONFIG` and `NOTION_TOKEN` (it builds the same connection, so it needs an enabled configuration too) |
| `agent-os-ckr6-qa-sweep` | `qa-sweep` | The private store of signed QA records | `GITHUB_TOKEN` (read), `AGENT_OS_QA_SIGNING_KEY_FILE`, `AGENT_OS_QA_WORKFLOW_ID`, `AGENT_OS_QA_JOB_NAME`, `AGENT_OS_QA_DISPATCH_ACTORS` |
| `agent-os-learning-publisher.timer` | Runs the [publisher service](../../../../docs/4269-protected-learning-notion-connection.md#supervisor-reference-default-off-not-deployed) | At most one dormant Notion page per reservation | Publisher-owned; a different user |

All three services also need `AGENT_OS_CKR6_STATE_DIR`, `AGENT_OS_CKR6_WITNESS_FILE`, `AGENT_OS_CKR6_APPROVAL_KEY_FILE`, `AGENT_OS_CKR6_RECEIPT_KEY_FILE`, `AGENT_OS_CKR6_STATUS_WRITER` and `AGENT_OS_CKR6_STATUS_WRITER_ID`. Leave `AGENT_OS_CKR6_CONTINUATION` unset for the last two.

`reconcile`, `prepare-assignment` and `prepare-repair` refuse to start while `AGENT_OS_CKR6_PUBLISH_TOKEN` is set, because they launch or prepare the worker. `reconcile` also refuses to connect the worker outside `agent-os-ckr6-reconcile.service`, because `recover-claim` could never prove that such a process is gone. `publish-result` refuses a token shared with another role.

## What the owner must install

`/opt/agent-os/ckr6_host_bindings.py` in one of two trusted shapes: **root-owned, mode 0644** (readable by the non-root service, writable by nobody else — the tamper-resistant shape, since code running as the service user cannot rewrite it), or **service-user-owned, mode 0600/0400**. Root-owned 0600 is refused when the service is non-root because the service cannot open it; group/other-writable and service-owned group/other-readable files are always refused. Ancestor directories must be root- or service-owned and not group/other-writable.

```python
from agent_os_execution_service.ckr6_production.installed_assignment import (
    load_autonomous_continuation, load_result_publication,
)
```

The composition itself is `installed_assignment.py`, reviewed and tested here. For the assignment in `/var/lib/agent-os/assignment.json` it connects:

- **Lesson retrieval.** The producer workflow selects lessons for the exact verified head, so it needs the Notion configuration too. The launch reads the selected lessons again through the canonical Notion reader and records which revisions the worker was given. Without that reader nothing starts.
- **Lesson session.** When the signed admission selected lessons, the worker must also assess them itself, through two read-only tools, before the host lets it edit. The host answers on a private socket in the unit's own `/tmp`. An attempt that is not admitted and changed nothing ends as `governance_blocked` with a `ckr6-lesson-…` reason; prepare a new worker request to try again. If files changed anyway, the claim is held for recovery. A signed `not-needed` starts the worker normally, without this session. A lesson session needs `ANTHROPIC_MODEL` in the unit's environment file, Claude Code 2.1.295 or later as `worker_version`, and Python 3.8 or later at `/usr/bin/python3`. Without the first two, the launch is refused before the claim is used. `host-preflight` does not check these three.
- **Failed lesson search.** A producer run whose evaluation failed or was refused signs nothing. `reconcile` dispatches a new run after a delay, at most ten for one head.
- **Prompt.** The worker gets its whole prompt on standard input, at most 262,144 bytes of UTF-8. Of these, 98,304 are kept free for the largest valid lesson selection, so `prepare-assignment` refuses a packet whose own prompt is over 163,840 bytes. Lessons are never shortened: a launch that does not fit is refused before the claim, with its byte counts.
- **Coding and recovery.** One launch through the sandbox, limited to 300 seconds, and settlement from the host's own receipt.
- **Learning.** The signed QA outcome of the published head goes to the existing learning intake, which compares it with the existing lessons and at most stages a proposal in the private journal. Publishing a lesson stays with the separate publisher.
- **Lesson review.** **Model review is switched off.** A pull request's own tests can forge which of them fail on the base, so independent QA sends no such evidence and never claims a rule. See [the lesson reviewer](#the-lesson-reviewer).
- **Activated lessons.** With `AGENT_OS_LESSON_ACTIVATIONS_FILE` set, a lesson the publisher wrote is selectable only while the owner's file holds its exact witness. See [activation](../../../../scripts/agent_os_notion_lessons_write/ACTIVATION_BOUNDARY.md#manual-activation-and-its-witness).
- **Publication.** `publish-result` reads the owner's record and grant ref live before each write.

The worker's credential comes from the environment of the `reconcile` unit. `assignment.json` never holds one.

`/opt/agent-os/learning_publisher_bindings.py`, for the separate publisher user, must define `load_publication_ports()` returning exactly `policy_is_current`, `novel_policy_is_current`, `novel_grant_is_current` and `read_novel_qualification`. The publisher reads it only while publishing is switched on; the read-only `activation_witness` command also reads it. The repository's own ports need one line:

```python
from scripts.agent_os_notion_lessons_write.publication_ports import load_publication_ports
```

They read the owner's standing policy from `AGENT_OS_LESSON_STANDING_POLICY_FILE`, which must belong to root or the publisher's user and must not be writable by group or others:

```json
{"schema": "agent-os/lesson-standing-policy/v1", "policy_revision": "<the approved revision>",
 "source_id": "<Notion data source ID>", "expires_at": "<time with offset>",
 "reviewers": ["automatic:<review model>"]}
```

The policy lets the publisher create one inactive lesson from each staged review by a listed reviewer, without asking again. It is read for every answer, so removing, changing or expiring it withdraws that permission at once. It does not permit activation.

`/opt/agent-os/worker/claude`, owned by root, mode 0755. Put the real Claude Code program in `/opt/agent-os/worker/bin/claude`:

```python
#!/opt/agent-os/venv/bin/python -I
import sys
from agent_os_execution_service.coding_worker_sandbox import main

sys.exit(main(
    sys.argv[1:],
    executable="/opt/agent-os/worker/bin/claude",
    workspaces="/var/lib/agent-os/workspaces"))
```

The service user can read the signing keys, so the worker must never run without this wrapper. Copy it exactly: `reconcile` compares the installed file with `coding_worker_sandbox.LAUNCHER` each time it starts, and refuses with a `coding-worker-sandbox-…` reason, before using the claim, if the file differs, if it or the program can be changed by another user, or if the sandbox could not work. The wrapper gives the worker its checkout and a new private home (read and write), the system programs and libraries (read), and outgoing TCP to port 443. Of its environment, only `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_MODEL` are passed on. It needs Linux 6.7 or later with Landlock switched on, and no root or host setup. Without that, or from any directory that is not inside `workspaces`, it exits with 126 and starts nothing.

## The lesson reviewer

`AGENT_OS_LESSON_REVIEWER_FILE`, in the environment of the `reconcile` unit, names a JSON file that belongs to root or the service user and is not writable by group or others. The pull request, its repository settings and the worker cannot choose or change the reviewer.

```json
{"schema": "agent-os/lesson-reviewer/v1", "mode": "automatic", "areas": ["Testing"],
 "provider": {"base_url": "https://…", "wire": "anthropic-messages", "model": "<review model>"},
 "credential_file": "/etc/agent-os/lesson-reviewer.key"}
```

| `mode` | Reviewer | Other fields |
| --- | --- | --- |
| `automatic` (default) | **Switched off: held as `regression-evidence-not-independent`, no call is made.** A model, over the existing provider client. It makes real, paid calls, so it needs its own owner decision and credential | `areas`, `provider`, `credential_file` (private to its owner) |
| `manual` | A person, who writes the same JSON answer to `pr-<number>-<head>.json` | `areas`, `reviews_dir` |
| `none` | Nobody. No lessons are proposed from regression tests | none |

- **Switched off for now.** The source constant `INDEPENDENT_REGRESSION_EVIDENCE` is false, and no setting changes it. It may become true only with a collector that runs in separate jobs, records from outside the test process, uses a test that the author of the pull request did not control, and fails closed. Until then the QA lane sends no regression evidence, so a `manual` reviewer is not asked either, and the publisher refuses a model review. Lessons can still be written through the reviewed catalogue.
- **Independence.** An automatic reviewer is refused if it uses the worker's model or one of the worker's credentials, or if `ANTHROPIC_MODEL` is unset. Both model names are compared without provider, region, date and context decoration. An alias such as `opus`, or a name that contains the other, is refused: give full names on both sides. A gateway can still map any name to any model, so you vouch for what the provider serves.
- **Evidence.** The reviewer must name one test from the signed evidence for this exact head. Without such a test it is not asked. If the change is too large to show whole, or the answers stay unusable, the event is held as `insufficient-evidence`.
- **No reviewer.** With the variable unset, the event is recorded once as held (`reviewer-not-configured`) and the assignment finishes. A reviewer installed later does not reopen it.
- **Failure.** A configured reviewer that is missing, invalid, not independent or failing gives `learning-pending` with a `learning-review-unavailable:…` reason. Nothing is staged and a later `reconcile` tries again. The coding and QA results stand, but the assignment keeps the only slot until the review succeeds, its calls run out or you correct the file. An empty variable counts as configured.
- **Limits.** At most five model calls for one event, at least an hour apart, counted in the private journal before each call. An accepted answer is stored with the staged record and never asked for again.
- **What it cannot prove.** The tests come from the pull request itself, and a test for a new feature also fails on the base. The same reviewer writes the rule and its test cases. It also reads text from the pull request, which could try to mislead it. Published lessons therefore stay inactive until the owner activates them.

## Before switching anything on

Run the read-only checks as a one-off unit with the settings of the `reconcile` unit (same user, slice, environment file, paths and restrictions). A login shell has another cgroup and other permissions, so its answer proves nothing.

```text
autonomous_cli host-preflight --qualified-sha <reviewed main commit>
```

It prints one result per requirement and exits 0 only if all pass, otherwise 4: `installed-source`, `worker-sandbox`, `own-cgroup`, `scheduler-store`, `directories`, `host-bindings`, `protected-stores`, `keys`, `identities`, `tokens`, `worker-credential` and `configuration`. `installed-source` needs the packages installed in editable mode from `/opt/agent-os/checkout`. Every file there and in the Python environment must belong to root, and nobody else may be able to rename a folder above them. It cannot check the system Python that the environment points to, or whether a credential is accepted. `configuration` needs the `observe` ceiling, so no provider credential is loaded.

## One assignment, step by step

1. Once per host, create `/var/lib/agent-os` with `workspaces`, `workspace-git`, `worker-output` and `audit` (0700, service user), then run `bootstrap`, `qa-bootstrap` and `scheduler-bootstrap`. None of them replaces an existing store.
2. The owner posts the `owner-record` text on the linked issue, and `register` installs the approval.
3. Check out the PR head at `workspaces/current`, with its Git directory at `workspace-git/current`.
4. Run `prepare-assignment --proposal F --worker-request F --packet F --confirm TASK_APPROVAL_ID`, first with `--dry-run`. The packet file holds exactly `implementation_packet`, `packet_source_fingerprint`, `source_identity_fingerprint`, `task_reference` and `worker_version`. It refuses unless the owner's record is current, the live PR is at the approved first head, the request matches the approval, the checkout is clean, and no other assignment is unfinished. It writes one draft task, one approval that names the owner, and `assignment.json`. After an interruption, run it again with the same files. `already-prepared` with a `task_status` means that this request has already started or ended. A changed packet needs a new worker request.
5. `reconcile` does the rest up to the settled coding output.
6. To allow publication, run `publication-record --request ID`. The owner posts the printed record on the linked issue, and creates the grant ref printed on stderr at the claim head. The record is valid for at most 24 hours and names one result, branch, head and the exact content of each changed file. Neither part counts alone, and one grant publishes once, even if the branch is later reset. Deleting or moving the ref, deleting the record, or revoking the coding approval withdraws it. Do not edit the record: an edited one is refused, and it also blocks the coding approval until the comment is deleted.

Leave `AGENT_OS_CKR6_CONTINUATION` unset for steps 4 and 6; both ignore it. Step 4 does not accept a `repair` request; use `prepare-repair`.

## Repairing a failed Validation run

Repair needs more than coding does:

- The CKR6 file's `ceiling` and the `mode_file` must both be `enforce`, with a `provider` block. `reconcile` and `publish-result` then also need `AGENT_OS_CKR6_PROVIDER_CREDENTIAL`, or they refuse to start. The repair itself runs through the sandboxed worker and does not call that provider.
- `host-preflight` passes `configuration` only with the `observe` ceiling. Run it that way, then raise the ceiling.
- CKR6 accepts requests only from the repository owner, so the `GITHUB_TOKEN` of the `reconcile` unit must be the owner's, with `Issues: write`. With that token the `reconcile` process can post comments as the owner. It still cannot publish, which also needs the grant ref. The worker never receives the token.
- `ANTHROPIC_MODEL` and Claude Code 2.1.295 or later, as for any lesson session.
- `journal_dir`, `audit_log_path`, `metrics_path` must be under `/var/lib/agent-os`, which the unit templates allow writing.

When `reconcile` reports `validation-failed` with the run ID:

1. Check out the failed head at `workspaces/current`, clean, with its Git directory at `workspace-git/current`.
2. Run `prepare-repair --run-id N`. It writes nothing and prints the failure, the paths the repair may change and a `repair_approval_id`.
3. To approve that one repair, run `prepare-repair --run-id N --confirm REPAIR_APPROVAL_ID`.
4. `reconcile` posts the CKR6 requests and runs the repair under its own claim. It ends as `ci-repair-output-awaiting-publication`; otherwise it reports a `ckr6-repair-…` reason.
5. Publish it as in step 6 above, with a new record and grant ref, then `publish-result`. The new head is verified from the start.

A confirmation is used once. If the repair fails, re-run the Validation run, clean the checkout at the same head and confirm the new attempt. If the repaired head is red, do the same steps for its run. The repair may change only the originally approved paths. A worker that needs another file reports blocked.

## Making room for the next assignment

Only one assignment can be unfinished. To end one early:

- **Prepared, never launched.** Revoke the approval, stop the reconcile timer and service, then cancel the task with the existing Scheduler command:

  ```text
  python -m workflow_scheduler.cli cancel-task TASK_ID --reason "approval withdrawn" --db /var/lib/agent-os/scheduler/tasks.sqlite
  ```

- **Coding finished, but the PR was merged, closed or abandoned.** The owner revokes the coding approval. The next `reconcile` reports `withdrawn`, and the next assignment can be prepared.
- **A held claim.** Use `recover-claim`, below.

## When `reconcile` died holding a claim

An ordinary restart settles from the receipt, if there is one. If the claim stays held:

1. Stop `agent-os-ckr6-reconcile.timer` and the service, and check what happened.
2. From another unit of the same user (not a shell inside the reconcile unit), run `recover-claim --task ID --request ID --review REVIEW_ID`.

Before a launch was reserved, the claim is released into a governance block. After that the provider may have run, so it is quarantined as `provider-outcome-unknown`. Both are final: the same request never runs again, and another attempt needs a new worker request and a clean checkout. It refuses while the unit is active, while the kernel still shows the cgroup that took the claim, and when a receipt exists; then run `reconcile`.

If `reconcile` keeps reporting that it cannot settle that receipt (the PR head moved, the approval was revoked, or the checkout does not match the receipt), repeat the command with `--result-unsettled`. The claim is then blocked as `worker-result-not-settled`. The receipt is kept, but its result can never be published. Do not use the flag before `reconcile` has had its chance: it gives up a result that might still settle.

`ckr6-host-store-unavailable` means that the database or disk was busy, full or damaged. The command changed nothing it did not finish, so it can be repeated. The command needs `AGENT_OS_CKR6_AUTONOMY=enabled` in its own environment; the stopped unit does not need to run again.

## Still needed from outside this repository

- **Permission for the independent QA workflow to run.** `.github/workflows/agent-os-independent-qa.yml` is the workflow to pin: put its numeric ID in `AGENT_OS_QA_WORKFLOW_ID` and `Independent QA` in `AGENT_OS_QA_JOB_NAME`. Set `AGENT_OS_QA_DISPATCH_ACTORS` to the comma-separated owner or dedicated dispatcher bot logins allowed to start and re-run dispatch. Other actors cannot be attested or read back. It starts only by `workflow_dispatch` on the PR's own branch, and its definition there must be identical to `main`.
- **An owner decision to accept the operations** `ckr6-pr-task-approval` and `ckr6-result-publication` as grants for this lane.

## Limits to know first

- The worker sandbox protects files, secrets and other processes' memory. It is not an egress firewall: the worker needs its model credential and could send that, or the checkout, to any HTTPS server or by UDP. Give it a credential of its own with a low spending limit. Before Landlock ABI 6 (Linux 6.12) it could also signal, and so stop, other processes of the service user. It can connect to UNIX sockets that have a path and that the service user may open, so keep none on that host.
- A process that the worker moved to a new session can outlive a confirmed stop of the worker. It stays in the unit's cgroup, and systemd ends it with the unit.
- When the lookup finds no matching lesson, the Scheduler task records nothing about it. The producer's receipt is the evidence.
- The QA record uses a shared-key signature, so the process that checks it could also forge it. `reconcile` and `qa-sweep` are separate processes with separate environments, but the stores require one user for both.
- The QA workflow passes a head only if the full suite is green and every test that ran on the base still runs, so renaming or skipping a test fails it. It gives no verdict, and nothing is signed, without a current owner record on the linked issue, if the PR changes test or CI configuration or any path in `touches_authority`, or if a suite did not finish. The tests run the PR's own code, so a worker that set out to forge test results could: this is evidence about honest mistakes, not proof against a hostile author.
- That workflow never claims a reusable rule, because running tests cannot prove one. Its outcome is journaled once as `learning-outcome-recorded` with the label `no-lesson-warranted`. Staging a lesson draft (`learning-proposal-staged`) needs [a reviewer](#the-lesson-reviewer) and independent evidence, and no such evidence exists yet.
- One assignment at a time. See "Making room for the next assignment".
- A launch without selected lessons finds a dirty checkout only after it has taken the claim, so that claim then needs recovery. With lessons, it is refused before.
- A deleted file cannot be published. The existing Git writer supports only added and changed regular files.
- A hard timeout leaves the claim or the branch update uncertain. The next run reads the receipt or the branch. It never launches the worker again or retries an unread write.

## Rollback

1. Stop and disable the timers, then the services.
2. Set `AGENT_OS_CKR6_AUTONOMY`, `AGENT_OS_CKR6_CONTINUATION` and `AGENT_OS_CKR6_RESULT_PUBLISH` to `disabled`, and turn the learning publisher's switches off.
3. Delete the grant ref and revoke the publish token.
4. Keep `/var/lib/agent-os`, the receipts and the Notion create reservations. Deleting them loses the proof that a write already happened.
5. Revert the pull request. New journal files use a new name prefix and older code ignores them.

### Owner-scoped automatic CI repair (protected host)

Set `AGENT_OS_CKR6_AUTO_REPAIR=enabled` once on the protected reconcile unit to have each exact-head red Validation run automatically prepare the existing in-scope Scheduler REPAIR assignment. The original sealed owner approval, current PR/issue/allowed paths, registered CI run, clean workspace, and exact repair attempt are rechecked. No owner-authored QA prompt is needed per attempt; the durable Scheduler allows at most **three** auto repairs per original approval. The next scheduled reconcile uses the existing protected host and lesson reader. Unconfigured mode stays manual; untrusted, stale, failed or unavailable evidence stays pending. This does not independently grant a publication, sign QA, or merge.
