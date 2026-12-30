# #4269 protected CKR6 → Notion connection

**Default off.** This is a source and configuration handoff, not a deployment, live authorization, or acceptance record. The November LikeC4 baseline described the owner-command lane. Merged #4268 supplies the installed learning intake, private journal and staged-create writer. This draft connects those boundaries; it does not create another writer or change lesson selection.

```text
Scheduler task settled → signed independent QA for that assignment and exact head
  → Ckr6AutonomyService.reconcile → AssignmentCompletion (the one resume point)
  → TrustedCoderHost.after_verified_qa / EngineeringLearningIntake (CKR5)
  → FileTaskRequestJournal (advisory, durable, private)
  → authenticated Linux journal broker (read/list only)
  → separate protected publisher (exact-content grant + policy + qualification + current main)
  → existing publish_staged_novel_create / one-shot reservation / Notion
  → separate read-only canonical observation → durable private receipt
```

## Protected host configuration

- Run the trusted Coder launcher and the journal broker under the journal owner's dedicated non-root UID. Run the implementation worker under an unprivileged, different UID with no access to the journal, its broker group, or either Notion credential.
- The trusted launcher builds the host with `service.host(read_verified_learning_outcome=reviewed_provider, ...)` and installs it in the `AssignmentCompletion` it passes to `Ckr6AutonomyService.install_continuation`. The host only stages. It has no publisher port, and nothing in the host wakes the publisher. Use only the protected independent QA provider for that port. A general CI success, a worker summary, a public comment, or a staged key is not an authenticated outcome.
- For Scheduler/Actions-path tasks, only the trusted launcher may invoke `TrustedCoderHost.after_verified_qa(metadata)` after the independently authenticated QA producer has reported on the exact evaluated head. Construct this host with the existing protected learning reader; do not invoke this entry from the coding worker, `ckr6_actions_protected_host`, or the coding-completion callback. This entry does not consult task-start CKR6 preflight because it does not start or authorize coding. Journal staging grants neither Notion publication nor lesson activation authority.
- The runtime-OFF switch is rechecked after the protected QA read, before staging an outcome, and again before the record is written. Switching it off after staging does not stop the publisher, which has its own switch, policy and grant. These are fail-closed checkpoints, not an atomic revocation guarantee for work already in flight. Keep the publisher's separate authorization and kill-switch checks.
- Run `python -m scripts.agent_os_notion_lessons_write.learning_journal_ipc` under the journal owner's UID, from an immutable trusted checkout and installed execution-service environment. Set `AGENT_OS_LEARNING_JOURNAL_DIR`, `AGENT_OS_LEARNING_JOURNAL_SOCKET`, and `AGENT_OS_LEARNING_PUBLISHER_UID` in the protected service only. Have the supervisor create the dedicated runtime socket directory owned by the journal UID, mode 0750, with a private group containing only the two trusted services. Configure the broker group explicitly and have the supervisor remove the runtime directory on stop; the broker deliberately does not unlink an existing endpoint. The broker must bind its own socket; systemd socket activation binds as a different UID and is not compatible with the mutual peer check.
- Invoke `protected_publisher.run_protected_publisher(policy_is_current=..., novel_policy_is_current=..., novel_grant_is_current=..., read_novel_qualification=..., window=...)` in a separate protected publisher supervisor process under its own non-root UID. Set `AGENT_OS_LEARNING_JOURNAL_UID`, the same socket endpoint, and a publisher-owned 0700 `AGENT_OS_LEARNING_RECEIPTS_DIR`. No page ID, staged payload, token or grant goes through the worker or public status.
- Use a supervisor-owned path notification on the existing journal directory to wake the publisher after changes, and a startup and periodic timer to cover coalesced or lost notifications. Run periodic wakes under the publisher-owned recovery lock. An overlapping wake returns unconfirmed and leaves progress to the running instance. Each invocation attempts up to 128 keys. It checkpoints its attempted prefix when the elapsed processing budget is exhausted. The broker makes one directory pass per page and retains only a bounded set of keys. The staging lock is acquired for the subsequent record read. A 0700 publisher-owned receipt directory also persists a crash-safe page cursor, which rewinds to the beginning after each complete sweep. If a new key is inserted behind the cursor, the next sweep finds it. A checkpoint never constitutes a verified receipt. The 45-second processing budget is **cooperative**, includes journal page retrieval, and is checked **before each event**; an already started event is not interrupted by this check. If page retrieval alone exhausts the budget, the run attempts no event, leaves the cursor unchanged and returns `learning-recovery-budget-exhausted`; treat a repeat of that status as a stall to investigate, never as a completed window. A symlink or other non-regular entry with a valid learning key name stays in the page and fails closed on its own protected read, so that key stays unresolved (every sweep returns unconfirmed) while other keys continue; the journal owner must remove or repair it. A `learning-*.json` name that maps to no key still refuses the whole page. **Require a separate hard process watchdog before enablement** (for example, a bounded systemd `Type=oneshot` publisher using `TimeoutStartSec` and `KillMode=control-group`); size its deadline to accommodate the 45-second page budget and one in-flight reservation, Notion and readback chain with its provider timeouts. Verify watchdog SIGKILL/restart behavior in the installed host and treat an interrupted provider create as uncertain, never retrying a POST blindly. Treat a corrupt cursor or journal refusal as an unconfirmed recovery run. Do not treat an empty, failed or partial scan as evidence of completed publication. No second queue. Only a verified durable private receipt can skip subsequent publication attempts; the existing permanent reservation remains the second-create guard even when no receipt exists.
- Publisher configuration starts with `AGENT_OS_LEARNING_PUBLISH_ENABLED=false`. Bind its deployed immutable revision and verified `AGENT_OS_LEARNING_MAIN_SHA`, then the independently established canonical `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`, exact `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` and `AGENT_OS_LEARNING_POLICY_REVISION`. The writer's existing `NOTION_TOKEN`, the distinct read-only `AGENT_OS_LEARNING_READBACK_TOKEN`, and the dedicated `AGENT_OS_LEARNING_RESERVATION_TOKEN` authorized for the existing GitHub reservation belong only to the publisher service. The protected publisher passes its freshly verified `AGENT_OS_LEARNING_MAIN_SHA` explicitly to the existing reservation path; the GitHub token and commit SHA never fall back to `GITHUB_TOKEN` or `GITHUB_SHA` on this path. There is no fallback from the independent readback token to the writer credential. Confirm provider permissions independently; different values alone are not proof of least privilege.

## Supervisor reference (default-off; not deployed)

This is an illustrative template, not a deployment. Nothing here is installed, enabled, or verified in a production host. Every unit ships disabled, with `AGENT_OS_LEARNING_PUBLISH_ENABLED=false`.

```ini
# agent-os-learning-broker.service (journal owner UID; reads only)
[Service]
User=agent-os-journal
Group=agent-os-learning-sock
RuntimeDirectory=agent-os-learning
RuntimeDirectoryMode=0750
# Removes the dead socket on every stop or crash.
RuntimeDirectoryPreserve=no
Restart=on-failure
# The broker never unlinks an endpoint; RuntimeDirectory is what makes restart work.

# agent-os-learning-publisher.service (separate publisher UID; Type=oneshot)
[Unit]
# Exit 1 (failed) and 5 (budget exhausted) fail the unit and start this alert.
OnFailure=agent-os-learning-publisher-alert.service
[Service]
Type=oneshot
User=agent-os-publisher
SupplementaryGroups=agent-os-learning-sock
# Hard wall-time cap: 45s cooperative budget + 15s reservation + 25s Notion POST
# + readback and provider reads; re-measure. systemd has no trailing comments, so
# keep this value alone on its line or the cap is ignored.
TimeoutStartSec=180
KillMode=control-group
SendSIGKILL=yes
Environment=AGENT_OS_LEARNING_PUBLISH_ENABLED=false
# The immutable trusted checkout and installed environment (illustrative paths).
WorkingDirectory=/opt/agent-os/checkout
ExecStart=/opt/agent-os/venv/bin/python -m scripts.agent_os_notion_lessons_write.publisher_service
# Disabled keeps its own exit code (3) in the log but is not an alert.
SuccessExitStatus=3
```

The publisher's status reaches the supervisor through `scripts/agent_os_notion_lessons_write/publisher_service.py`: one JSON line on standard output, `{"component": "learning-publisher", "state": "<status>"}`, which journald keeps, and the process exit status. Exit `0` means `learning-recovery-scan-complete` or `learning-recovery-window-complete`. Exit `3` means `learning-publication-disabled`, the same code as the CKR6 autonomous CLI. Exit `5` means `learning-recovery-budget-exhausted`. Exit `1` means any other status, such as unconfirmed, blocked, or a missing independent reader or reservation credential. `SuccessExitStatus=3` keeps the shipped disabled state from raising an alert, so only `1` and `5` fail the unit and start the `OnFailure=` alert; the alert tells a budget stall from other failures by the exit status or the logged state. The repository installs no providers. While publishing is switched on, the entry point in `ExecStart` loads them from `/opt/agent-os/learning_publisher_bindings.py`, whose `load_publication_ports()` must return exactly `policy_is_current`, `novel_policy_is_current`, `novel_grant_is_current` and `read_novel_qualification`. `scripts/agent_os_notion_lessons_write/publication_ports.py` has a tested implementation that the owner can import there; see the [unit runbook](../08_Tooling/agent-os-execution-service/docs/ckr6-autonomy-units/README.md#what-the-owner-must-install). The file and its folder must belong to root or the publisher's user and must not be writable by group or others. If anything is missing or untrusted, it reports blocked. While switched off, it does not read the file. The timer template is in `08_Tooling/agent-os-execution-service/docs/ckr6-autonomy-units/`. A watchdog kill at `TimeoutStartSec` fails the unit without a status line; treat it as uncertain, as below.

Hard-deadline expiry is an *uncertain* outcome, never a retry signal. The one-shot reservation stays consumed and the next wake only reconciles through independent readback.

Evidence at the reviewed head (isolated test hosts only):
- `test_simulated_hard_watchdog_kills_hung_call_without_post_replay` hangs an in-flight call at three boundaries, refuses an overlapping publisher while it holds the lock, SIGKILLs it at a deadline, and proves the restart makes no second POST. It simulates a watchdog; it does not prove one is deployed.
- An out-of-tree real-kernel run (root-only, so deliberately not a repository test: the aggregate rejects skipped tests) with the broker, publisher and a worker under three distinct unprivileged UIDs showed: a same-group worker with socket access is still refused by `SO_PEERCRED`; a rogue broker under another UID is refused by the publisher; and after `SIGKILL` the broker will **not** restart over its leftover socket (exit 1) until the supervisor clears it. That confirms the `RuntimeDirectory` cleanup above is a hard requirement, not a convenience.

## Gates outside this draft

The authenticated independent QA feed, current exact-task grant and current create-only policy providers must be provisioned by the protected deployment. The policies also require independent effective-main evidence, original assignment/PR/head binding, QA evidence and exact manifest content digest on each attempt. No blanket token, injected assertion, staged object, or QA job output grants write access. Main and ruleset 19123362 were not effectively protected at the starting readback. Resolve that and qualify the exact canonical Notion schema and actual create defaults out of band. A schema read alone does not prove the defaults. Verify the two distinct service UIDs, installed dependencies, privileged configuration, and revocation with the real supervisor before enablement.

The protected Notion writer remains mandatory. Automatic publication takes one route: a staged CKR5 create whose exact content has its own independent qualification and grant. Content already enrolled in the reviewed manifest stays with the owner's push-to-main lane, and the protected publisher never creates it. No activation, field update, PR integration token, credentials in source, or generic Notion PATCH. A live write and identity/revision readback under a separately admitted grant, post-crash recovery, and later verified ordinary Coder discovery/use remain untested. Notion's update API does not document atomic revision preconditions; leave activation disabled.


## One existing engineering lifecycle; no new CKR6 workflow

CKR6 no-match is **one state of the original authorized coding task**, not a new mission, a second request to the CKR6 producer, a new GitHub Actions workflow, a new learning scheduler, or a new owner-approval cycle. Preserve the same trusted assignment identity, issue, PR/head currentness checks, completion checkpoint, and existing Scheduler/QA continuation. The only new information is an advisory observation attached to that original task.

1. The original task-start CKR6 evaluation returns either usable lessons, a fully verified no-match, or an incomplete/unavailable/refused result. Do not infer a no-match from a timeout, a partial Notion scan, or zero selected IDs alone.
2. For a completed no-match, keep the same task and mark a potential learning opportunity. **This does not relax the current strict first-hypothesis admission guard**; resolving any inability to proceed requires the existing CKR6 authority owner to define and verify the policy, not a new workflow or hidden bypass.
3. Continue only under the original valid engineering grant and the existing admission/QA lifecycle. Coding, risk-based tests, and independently authenticated QA remain the same stages used with a matched lesson.
4. At the already-existing QA completion checkpoint, pass the verified outcome into the existing `EngineeringLearningIntake` and `capture_lesson_candidate` / CKR5 evaluation. If no reusable rule is established, finish without a lesson. Otherwise stage one reviewable create or update proposal.
5. Reuse the existing protected Notion publisher and independent readback. This may execute as a separately privileged service/job for isolation, but it is a **handoff within the same logical task**, not another CKR6 engine, authorization scope or human-initiated mission. Publication/activation stay OFF until their existing independent gates are met.
6. Future work's normal CKR6 retrieval can select an independently verified, eligible and active published lesson. Do not insert a private known-ID hint to manufacture an end-to-end success.

Do **not** add a separate `.github/workflows/*` entrypoint, duplicative task ID or a second Scheduler to realize this connection. Audit historically distinct CKR6 GitHub Actions checks by function; consolidate redundant triggers only after their different trust scopes, privileged credentials and exact-head behavior are independently verified.

## Completed CKR6 no-match -> independently verified learning (#4269 follow-up)

The trusted Coder host's `start_task` result already distinguishes a completed, correlated `no-relevant-signal` evaluation from a failed, incomplete or unavailable lesson lookup. The learning intake now carries the completed result as a bounded `knowledge_gap` advisory alongside an independently authenticated engineering outcome when it can establish the original repository, linked issue and exact request-comment identity.

- A running host reuses its *own* consumed task-start receipt; it does not synthesize the gap from issue prose, worker output, a zero selected-lesson count or a timeout.
- A protected QA result may carry `issue_start_observation` only when its independent trusted reader has also authenticated the original CKR6 result and correlated it to that assignment. This is a protected input obligation, **not** a newly installed readback provider. If the existing host has an observation, conflicting QA-provided evidence is refused rather than silently overwritten.
- On an exact completed no-match, the advisory record includes only `selection_basis=no-relevant-signal` and the CKR6 request comment ID. It does **not** claim a discovered lesson, successful coding, root cause, a completed QA review, or a Notion publication grant.
- Ordinary QA results, even after a no-match, flow through existing `capture_lesson_candidate`, CKR5 materiality qualification and duplicate/quality review. Unsupported, noisy or nonreusable outcomes generate **no** lesson proposal; only a qualified create proposal can enter the existing staged publisher.
- Same-event replay, journal serialization, protected publication, activation and current-head policy remain owned by the existing components. Both `publication_authorized` and `activation_authorized` stay false in the advisory record.
- The current strict CKR6 preflight still refuses an `insufficient` result. A completed no-match must not be used as a first-hypothesis, model-gateway, editing or mutation admission. This is a *learning-evidence* connection, not a change to execution authorization.

**Not yet established by this change:** a deployed protected QA producer that persists and authenticates the original no-match across process restarts; a native after-QA callback that reconstructs that original receipt when no live host session exists; current protected standing authorization for unattended Notion create/activation; successful exact-head acceptance; later CKR6 discovery or actual lesson use. Keep protected publication and activation OFF until their separate prerequisites are independently established. Do not equate a staged `knowledge_gap` with a published or active lesson.

## Consolidated CKR6 GitHub Actions on this PR

The existing `.github/workflows/agent-os-ckr6-mutation-gate.yml` now owns its original **CKR6 mutation boundary gate** plus one independent read-only `ckr6-qa` job. The latter uses an exact unprivileged PR-head checkout and invokes existing prewrite security and trusted-host learning tests only when relevant source/tests or its own workflow change. It does not inherit success from the mutation gate: a red/missing CKR6 request must not suppress independent QA. A missing or unresolvable base commit fails that QA job rather than silently omitting tests.

The standalone PR #4255 regression workflow and its matching duplicate job in the mutation-gate workflow were obsolete after #4255 merged. The separate prewrite QA workflow has been consolidated into the existing mutation-gate workflow and deleted, retaining its existing test list within the new read-only job. The change does **not** merge trusted runtime execution, a repository write, privileged Notion publication or the protected main-branch validation into the untrusted PR-check job. No new workflow or second Scheduler was created. Ruleset-required `agent-os/authoritative-aggregate` remains untouched.

The trusted host stages qualified `capture_lesson_candidate` create proposals on the existing private journal, and the publisher's own journal scan finds them. Regression coverage (`test_ckr6_assignment_learning_replay.py`) replays one assignment from owner approval through late signed QA and restart to one verified dormant page. This is **automatic lesson-candidate capture and queueing**, not automatic new Notion page publication or activation. Live privileged publication still requires an independent qualification and grant for the exact content, the protected standing policy, independent outcome and head verification, duplicate reservation, and dormant Notion readback. The publisher stays disabled by default; activation remains separate and disabled until revision-currentness is proven.
