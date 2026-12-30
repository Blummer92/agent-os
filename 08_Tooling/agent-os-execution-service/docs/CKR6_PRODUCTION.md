# CKR6 production policy for the Coder host

CKR6 is **off unless the production config enables it**. When enabled it is
an enforced policy with a runtime kill-switch, composed in exactly one place:
`agent_os_execution_service.ckr6_production.factory.build_production_ckr6_service()`.

Nothing here grants execution, GitHub write, merge, closure, or Notion write
authority. Every authority flag CKR6 produces stays `False`.

## Components

| Concern | Module | Notes |
|---|---|---|
| Config + kill-switch | `ckr6_production/config.py` | 0600 JSON file + env secrets; mode file re-read per decision |
| Task start | `ckr6_production/host.py` (`TrustedCoderHost`) | runs `observe_task_start` once per task before any edit/worker |
| Request journal | `ckr6_production/journal.py` | flock + atomic fsync; pending claims never expire into a write |
| GitHub I/O | `ckr6_production/github_transport.py` | one REST transport for task start and `Ckr6Admitter` |
| HTTP | `ckr6_production/http.py` | HTTPS only, verification on, no redirects/proxies, bounded |
| Model gateway | `ckr6_model_gateway/gateway.py` | guidance policy always configured by the factory |
| Provider | `ckr6_model_gateway/provider.py` | credential only in the gateway process |
| Worker channel | `ckr6_model_gateway/rpc.py`, `supervisor.py` | worker env is exactly `PATH` + `AOS_GATEWAY_FD` |
| Fulfillment verifier (not wired to CI) | `ckr6_fulfillment_ci.py` | protected policy in `ckr6_policy/`; requires a protected launcher and authenticated producer evidence |
| Observability | `ckr6_production/observability.py` | finite codes and bounded ints only; cannot change outcomes |

## Configuration

`AGENT_OS_CKR6_CONFIG` names an absolute path to a regular JSON file that is
not group/world-writable. Unknown keys, secret-looking keys, and any value
that would weaken an existing bound refuse startup (`ConfigError`).

```json
{
  "enabled": true,
  "ceiling": "enforce",
  "mode_file": "/etc/agent-os/ckr6.mode",
  "allowed_repositories": ["Blummer92/agent-os"],
  "request_author_login": "Blummer92",
  "data_source_id": "<Lessons Learned data source UUID>",
  "journal_dir": "/var/lib/agent-os/ckr6-journal",
  "audit_log_path": "/var/log/agent-os/ckr6-audit.jsonl",
  "metrics_path": "/var/lib/agent-os/ckr6-metrics.json",
  "host_instructions": "Implement only the scoped change. Do not merge or push.",
  "max_clock_skew_seconds": 120,
  "session_ttl_seconds": 300,
  "receipt_ttl_seconds": 60,
  "provider": {"base_url": "https://<provider>", "wire": "anthropic-messages",
               "model": "<owner-approved model id>", "timeout_seconds": 60}
}
```

Bounds that config can only tighten: `max_polls` ≤ 12, `poll_spacing_seconds`
≥ 30, `deadline_seconds` ≤ 360, `max_clock_skew_seconds` ≤ 300. Byte budgets
(`MAX_PROMPT_BYTES`, `MAX_GUIDANCE_BLOCK_BYTES`, `MAX_COMMENT_BYTES`, hint and
text caps, comment page size/count, Notion page bounds) are code constants.

Secrets come only from the trusted service environment:

| Variable | Used by |
|---|---|
| `GITHUB_TOKEN` | `GitHubRestTransport` (read per request, never stored or logged) |
| `NOTION_TOKEN` | `NotionReadOnlyAdapter` only |
| `AGENT_OS_CKR6_PROVIDER_CREDENTIAL` | `HttpProviderBackend`, gateway process only |

## Modes and kill-switch

The effective mode is the lower of the configured `ceiling` and the content
of `mode_file` (`off`, `observe`, `enforce`). A missing, unreadable or
unrecognised mode file is `off`.

| Mode | Task start | Gateway | Coder |
|---|---|---|---|
| `off` | records `disabled`, no I/O | refuses everything (`ckr6-not-enforcing`) | works; CKR6 not involved |
| `observe` | one journaled request, bounded observation | refuses everything | works; landing check still evaluates in CI |
| `enforce` | same as observe | admits only verified, receipt-bound calls | works; model access via gateway |

### Rollback runbook (no deploy)

1. `printf observe > "$MODE_FILE"` (or `off`). Takes effect on the next
   decision; in-flight admissions refuse at receipt consumption.
2. Confirm: `ckr6_gateway_denied_total{ckr6-not-enforcing}` rises, and
   `ckr6_backend_calls_total` stops increasing.
3. To disable entirely, set `"enabled": false` in the config file and
   restart the host; no credentials are then required or loaded.
4. To re-enable, write `enforce`; no restart is needed.

### Journal operations

A `pending` entry means a request write may or may not have reached GitHub.
The host never re-posts it. On the next start it reads the complete issue
thread and adopts exactly one matching trusted owner request; otherwise the
task start reports `request-state-unconfirmed`. An operator may clear a
pending entry by hand only after confirming on GitHub that no matching
request exists and the deadline has passed. Clearing it is a manual action
and is never automatic.

## Observability

Metrics (`metrics_path`, finite labels only): `ckr6_gateway_admitted_total`,
`ckr6_gateway_denied_total{reason}`, `ckr6_receipts_issued_total`,
`ckr6_receipts_consumed_total`, `ckr6_backend_calls_total`,
`ckr6_github_posts_total`, `ckr6_task_start_total{reason}`,
`ckr6_task_start_polls_total`, latency histograms. Producer retrieval
diagnostics stay in the producer workflow's bounded
`retrieval-diagnostics.json` artifact.

Alerts (advisory, `AlertEvaluator`):

| Alert | Fires on |
|---|---|
| `ckr6-denied-spike` | ≥ 20 denials in 10 min |
| `ckr6-timeout-spike` | ≥ 5 bounded-wait/timeout outcomes in 15 min |
| `ckr6-reread-mismatch` | any result reread or readback mismatch |
| `ckr6-stale-binding` | any stale binding, stale revision, or digest mismatch |

Audit trail (`audit_log_path`, append-only, fsync per record, 0600): one
record per gateway decision and per task start, with allow-listed events
(`materiality-classified`, `result-reread-verified`,
`repository-r07-boundary-admitted`, `receipt-issued`, `receipt-consumed`,
`model-call-started`, …), `request_comment_id`, `result_sha256`, and hashed
invocation/attempt/task identifiers. Prompts, lesson text, comment bodies,
receipt IDs, tokens and exception text are never written.

## Decisions reserved for the owner

These cannot be settled in code. Until they are, production activation stays
blocked:

1. **Request identity.** The producer workflow answers only `Blummer92`
   requests, so the host's `GITHUB_TOKEN` must act as the owner account. A
   separate automation identity accepted for `issue-start` only would need a
   workflow and gate change.
2. **Non-material work under enforce.** The guidance-required route still
   refuses `not-needed` by default. An approved host may explicitly set
   `allow_verified_nonmaterial_issue_start: true` to let its one-shot worker
   execute only an independently reread nonmaterial issue-start with no
   selection. Host instructions and the receipt remain mandatory. This
   does not permit a material failure, no-match or unavailable read to
   fall back to a plain prompt.
3. **Required check.** The fulfillment verifier has no protected launcher
   or authenticated producer reader. Wiring those and designating any
   required check are separate owner decisions.
4. **Requirement plans.** `ckr6_policy/lesson_requirements.json` ships empty;
   each selected lesson needs an owner-approved plan for its exact revision
   and digest.
5. **Provider and model.** Endpoint, wire format and model id for live use.
6. **Linux isolation host.** Worker isolation needs a privileged Linux host;
   it has not been verified in this change.

## PR lifecycle integration

At PR creation, the trusted host may use `link_pr_description` with the
verified task assignment. It adds the canonical non-closing link to an
unlinked body, preserves an already linked body byte-for-byte, and
refuses conflicting links. It does not guess or update existing PRs.

For opened or synchronized PRs, the authorized host dispatcher can call
`TrustedCoderHost.refresh_pr_request` with the trusted assignment, PR
number, and event SHA. Schedule the call after the existing mutation gate
has observed that head, or retry the read on a bounded schedule when
`pr-head-not-observed` is returned. The event SHA is independently checked
against GitHub; the PR link must agree with the assignment. The durable
journal separates task-start requests from each PR head, and the PR is
reread immediately before posting and again before returning a result.
This specific route leaves gate permissions and pass criteria unchanged.

This adapter does not register a production Coder or GitHub event
subscriber. Registration and the existing approved request identity must be
qualified in staging. Do not copy owner credentials into a worker or
workflow to use the adapter.

## GitHub-hosted PR refresh observation

`agent-os-ckr6-hosted-refresh.yml` is a separate **read-only** event lane.
The existing issue-comment bridge, its credentials and gate revalidation
remain unchanged. The observer defaults off. A separately approved
staging run can opt in with the repository variable
`AGENT_OS_CKR6_HOSTED_REFRESH_OBSERVE=true` after the workflow is available
on the default branch. It needs no owner token, Notion binding, Mac or
Codespace. It checks out only the trusted base revision, never PR code.

For same-repository PRs targeting the default branch, it rereads the PR,
parses the existing non-closing issue link, checks the gate's first
observation of the exact head and uses the existing gate to classify the
current result. A prior acknowledged owner request is context, not
authorization: the observer constructs a candidate in memory only when
the previous exact head was admitted. It then rechecks the PR binding.
It does not log the candidate text, publish a comment, create an approval,
rerun CI or access the lesson catalog. Missing first requests, current
requests, failed-repair attempts and missing or conflicting evidence are
reported without automatically issuing anything.

Actual unattended publication remains off. Before implementing its write
adapter, qualify an already approved GitHub identity at the bridge,
verify a trusted assignment/standing scope for automated issue-start,
and use a durable once-per-PR/head request and interrupted-write
reconciliation across runner restarts. Do not substitute GitHub runner
filesystem state for that journal. Do not broaden the bridge allowlist or
install an owner credential from this observer. Engineering task-start
preflight remains with the existing trusted task dispatcher.


## Task-start preflight and worker readback

The trusted host's one-shot RPC worker reuses the request ID recorded by
task-start. Only the host supplies that ID; it is not a worker RPC field.
The gateway independently rereads the exact envelope, owner, thread and
result before issuing a fresh prompt-bound model receipt. A missing or
changed request never triggers a replacement POST from that worker.

An approved enforce host may set `require_verified_task_preflight: true`
to stop its work callback and first edit unless the host observed a
correlated, admitted issue-start result. Do not set it on an observe/off
host. Both settings default to false; the repository still does not
register the user's chosen deployed dispatcher automatically.

## CI debugging: one entry, reused CKR and Scheduler contracts

The single public coding-host entry is
`TrustedCoderHost.on_ci_run_completed(task_id, pr_number=..., run_id=...)`.
It does not create a retrieval engine, an authorization, an executor, a
publisher, a separate CI polling service or a new retry queue.

| Stage | Existing code called or reused | Proof it requires |
|---|---|---|
| Observe a red CI run | `Ckr6AutonomyService.reconcile`, `_latest_run`, `TrustedCIFailureSource` | Live current PR/head, completed validation run/attempt, failed code-test job |
| Invoke CKR6 re-entry | `ModelGateway.invoke` / canonical `failed-repair` GitHub bridge | Original task preflight, exact failed attempt, current head, authentic CKR6 result |
| Select lessons | CKR6 `activate_agent_os_failed_repair` -> `activate_repair_retry_lessons` -> CKR11 `orchestrate_lesson_retrieval` -> CKR2 `select_coding_knowledge` | Independent relevance and bounded Notion read; no second selector |
| Verify lesson text | Existing `_admitted_prompt`, `selection_from_admitted_result`, `resolve_guidance` and `SelectedLessonRowReader` | Exact lesson identity, revision, source currentness and guidance digest |
| Launch an approved repair | Existing `_carriage`, `_guided_invoke`, `_execute_bound_task`, `GovernedCodingWorkerTaskAdapter`, `ProtectedClaudeCodingWorkerHost.guided_launcher` | Separate pre-approved Scheduler REPAIR child, original durable claim, verified guidance in the actual native launch |
| Restart recovery | Existing `ProtectedClaudeCodingWorkerHost.reconcile` | Original held claim token and independently verified worker receipt; never relaunch uncertain work |
| Publish a verified patch | Existing protected `publish_verified_repair_result` (CI REPAIR route) reuses `_publish_settled_result`; ordinary issue-start prewrite still uses `publish_scoped_result` | Reverify current owner assignment, exact current head/latest failed run attempt, guided Scheduler REPAIR settlement, separate current publisher grant, independent bytes, Git ref compare-and-swap |
| Observe post-patch CI | Existing `Ckr6AutonomyService.reconcile`, `_latest_run`, `AssignmentCompletion.after_coding` | New live PR head, completed exact-head validation and independent QA evidence |

**Do not bridge the publishing boundary by passing the gateway's
`AdmissionProof` to `publish_scoped_result`.** That route requires the
existing prewrite owner-selector receipt. CI REPAIR instead has the narrowly
scoped `publish_verified_repair_result` admission route. Both enter the
same `_publish_settled_result` protected writer, which requires a separate
live owner publishing grant and independent verified file bytes. Neither the
model receipt nor the settled worker grants GitHub write authority. A worker's
`pass` only means its scoped code stage settled; `ci-repair-output-awaiting-publication`
does not mean a new head or green CI.

For the **separate trusted publisher process**, the owner-installed
`load_result_publication(service)` must return `ResultPublication`
with the original approved `AssignmentConnection`, independent
`current_publish_grant` and a current-attempt reader for REPAIR.
The publisher can compose the existing `TrustedCIFailureSource` with its
own protected Ckr6AutonomyService and its read-only transport:

```python
source = TrustedCIFailureSource(service._transport)  # host-only; never worker input
verified_attempt = source.bind_publisher_reader(service, pr_number=approved_pr)
return ResultPublication(connection, current_publish_grant, verified_attempt)
```

The reader rereads the original owner's current approval, exact PR head, newest
canonical Validation run/attempt and actionable failing job **on each call**,
including the writer's final Git ref CAS. Unlike the coding process's
`read_verified_failed_attempt`, it needs no shared in-memory registration
and cannot accept a stale/superseded run. The owner must supply
`approved_pr`, `connection`, and grant from protected state rather than
PR/event/model text. A separate publisher credential, protected worker
installation and live red -> scoped repair -> publish -> green canary remain
outside this repository and are **not** activated by this implementation.

The protected host may opt in to `AGENT_OS_CKR6_CONTINUATION=enabled` and
`AGENT_OS_CKR6_CI_DEBUGGING=enabled` only after its owner-installed
`load_autonomous_continuation(service)` binds
`on_verified_ci_failure=bind_ci_debugging_callback(existing_coder_host)`.
That same Coder host needs a `trusted_repair_runner` built using
`bind_ci_repair_runner(...)`, the existing authorized Scheduler task and
the canonical lesson reader. Missing bindings refuse rather than silently
falling back to advisory-only debugging. Today `bind_ci_repair_runner(...)`
always refuses with `ckr6-repair-disabled-without-lesson-lock`: a repair launch
does not yet assess its lessons in its own session before it edits, so the
source constant `REPAIR_HAS_LESSON_LOCK` is false. The protected installation lives
outside this repository; merging the PR does not activate it.

**Verified by source, not by production trace:** existing CKR2/CKR11
retrieval, exact-revision guidance, guarded Scheduler/Claude launch and
receipt-only recovery are reused. The earlier undefined gateway invocation was reconciled with main's
canonical `_admitted_composition` and provider-delivery receipt; the
repair-only runner reuses the existing Scheduler/Claude launcher and
guidance carriage. The compact REPAIR response contract retains the exact
result fields. The prompt goes to Claude on bounded standard input, so the
4096-byte POSIX argument limit is unchanged and no longer limits lessons. Focused positive/negative tests have been
added to the existing Scheduler and CKR6 test suites.

**Still required before Ready:** confirm current-head test execution,
install the protected callback, reconcile publisher receipt compatibility
under the original grant, prove a real Claude provider receipt and scoped
Git publication, then observe the new head through CI (green and red-to-red
with bounded retry). No simulated approval or fake publisher success can
satisfy these steps.
