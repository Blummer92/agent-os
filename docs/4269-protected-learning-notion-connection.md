# #4269 protected CKR6 → Notion connection

**Default off.** This is a source and configuration handoff, not a deployment, live authorization, or acceptance record. The November LikeC4 baseline described the owner-command lane. Merged #4268 supplies the installed learning intake, private journal and staged-create writer. This draft connects those boundaries; it does not create another writer or change lesson selection.

```text
Independent QA outcome + original current assignment (external admission required)
  → protected Coder host / EngineeringLearningIntake
  → FileTaskRequestJournal (advisory, durable, private)
  → authenticated Linux journal broker (read/list only)
  → separate protected publisher (reviewed digest + grant + current main)
  → existing publish_staged_reviewed_create / one-shot reservation / Notion
  → separate read-only canonical observation → durable private receipt
```

## Protected host configuration

- Run the trusted Coder launcher and the journal broker under the journal owner's dedicated non-root UID. Run the implementation worker under an unprivileged, different UID with no access to the journal, its broker group, or either Notion credential.
- The trusted launcher calls `connect_trusted_host(service, read_verified_outcome=reviewed_provider, enqueue_durable=bind_private_journal_wake(journal))` after the existing service is composed. The acknowledgment means **durably queued**, not published. Use only the protected independent QA provider for that port. A general CI success, a worker summary, a public comment, or a staged key is not an authenticated outcome.
- Run `python -m scripts.agent_os_notion_lessons_write.learning_journal_ipc` under the journal owner's UID, from an immutable trusted checkout and installed execution-service environment. Set `AGENT_OS_LEARNING_JOURNAL_DIR`, `AGENT_OS_LEARNING_JOURNAL_SOCKET`, and `AGENT_OS_LEARNING_PUBLISHER_UID` in the protected service only. Have the supervisor create the dedicated runtime socket directory owned by the journal UID, mode 0750, with a private group containing only the two trusted services. Configure the broker group explicitly and have the supervisor remove the runtime directory on stop; the broker deliberately does not unlink an existing endpoint. The broker must bind its own socket; systemd socket activation binds as a different UID and is not compatible with the mutual peer check.
- Invoke `protected_publisher.run_protected_publisher(policy_is_current=..., grant_is_current=..., window=...)` in a separate protected publisher supervisor process under its own non-root UID. Set `AGENT_OS_LEARNING_JOURNAL_UID`, the same socket endpoint, and a publisher-owned 0700 `AGENT_OS_LEARNING_RECEIPTS_DIR`. No page ID, staged payload, token or grant goes through the worker or public status.
- Use a supervisor-owned path notification on the existing journal directory to wake the publisher after changes, and a startup and periodic timer to cover coalesced or lost notifications. Run windows 0 through 31 with a bounded service timeout and restart policy; each window processes at most 128 ordered keys. The broker lists at most 4,096 retained keys in pages. Late keys across a changed window are recovered on the next sweep. Do not treat an empty, failed or partial scan as evidence of completed publication. No second queue. Only a verified durable private receipt can skip subsequent publication attempts; the existing permanent reservation remains the second-create guard even when no receipt exists.
- Publisher configuration starts with `AGENT_OS_LEARNING_PUBLISH_ENABLED=false`. Bind its deployed immutable revision and verified `AGENT_OS_LEARNING_MAIN_SHA`, then the independently established canonical `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`, exact `AGENT_OS_AUTO_DRAFT_SOURCE_POLICY` and `AGENT_OS_LEARNING_POLICY_REVISION`. The writer's existing `NOTION_TOKEN` and the distinct read-only `AGENT_OS_LEARNING_READBACK_TOKEN` belong only to the publisher service. There is no fallback from the independent readback token to the writer credential. Confirm provider permissions independently; different values alone are not proof of least privilege.

## Gates outside this draft

The authenticated independent QA feed, current exact-task grant and current create-only policy providers must be provisioned by the protected deployment. The policies also require independent effective-main evidence, original assignment/PR/head binding, QA evidence and exact manifest content digest on each attempt. No blanket token, injected assertion, staged object, or QA job output grants write access. Main and ruleset 19123362 were not effectively protected at the starting readback. Resolve that and qualify the exact canonical Notion schema and actual create defaults out of band. A schema read alone does not prove the defaults. Verify the two distinct service UIDs, installed dependencies, privileged configuration, and revocation with the real supervisor before enablement.

The existing reviewed catalog/manifest and protected Notion writer remain mandatory. No activation, field update, PR integration token, credentials in source, or generic Notion PATCH. A live write and identity/revision readback under a separately admitted grant, post-crash recovery, and later verified ordinary Coder discovery/use remain untested. Notion's update API does not document atomic revision preconditions; leave activation disabled.
