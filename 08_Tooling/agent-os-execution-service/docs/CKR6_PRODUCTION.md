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

## Verified debugging re-entry (source API; no deployed event subscriber)

A protected QA/CI consumer can call
`TrustedCoderHost.on_ci_run_completed(task_id, pr_number=..., run_id=...)`
when it detects a **verified failed implementation/repair attempt**. The factory
accepts an optional `read_verified_failed_attempt` callback returning the
`VerifiedDebuggingFailure` record from protected QA state. The callback must
independently establish the failing result, current attempt and task lineage;
a worker, PR body, model response or comment cannot supply this proof.

The host requires the original task session, matching trusted assignment and
hints, and enforce mode. The existing `ModelGateway` then validates the exact
attempt and current linked PR/head against GitHub, sends the existing
`failed-repair` request to CKR6, consumes the owner/bot result, re-reads the
selected Notion guidance and sends it to the model **before** exposing the
advisory debugging response. The gateway repeats validation before dispatch.
A missing QA reader, unavailable lesson, changed attempt/head, or stale
guidance stops before a model call. Invocation IDs are stable per task/attempt
to avoid retrying a denied invocation within one gateway instance.

This does **not** create GitHub write/merge authority or automatically execute
the suggested repair. The next repository edit still uses the existing
`admit_agent_os_failed_repair` and exact-head validation boundaries. It also
does not install a live QA event subscriber, a production trusted reader, or a
Claude host runtime. Those remain integration/activation requirements; the
source cannot demonstrate a live provider without a controlled canary.



### Single public runtime entry and protected REPAIR execution

The host exposes `on_ci_run_completed(task_id, pr_number=..., run_id=...)`.
It calls the existing live run/job verifier, failed-repair CKR6 admission,
CKR2/CKR11 lesson selection, Notion revision/digest readback, and the gateway.
`_debug_failed_repair` is internal.

The trusted Coder host must be constructed with a protected
`trusted_repair_runner`, otherwise this entry refuses before reading CI.
That runner receives the original current verified failure, the complete
lesson-enriched prompt, resolved guidance, and exact consumed CKR6 proof.
`run_verified_ci_repair_stage` is the existing Scheduler-Executor/Claude
composition: it takes a preexisting approved REPAIR task and owner-provisioned
Claude host, rechecks current failure, and verifies the guided launch against
the same lessons. It cannot mint Scheduler tasks, grant a repair, or rerun CI.
The existing independent QA/validation lifecycle owns retesting and subsequent
failure-triggered CKR6 re-entry.

The protected installation `/opt/agent-os/ckr6_host_bindings.py` still must
supply the autonomy `on_verified_ci_failure` callback and repair-runner ports.
Source code and simulated tests do not prove the deployment or a real Claude
repair. Keep Draft until a current-head red -> lesson -> Claude REPAIR ->
retest -> red/green canary has independent evidence.

### Protected installation for the single CI debugging entry point

The owner-installed `load_autonomous_continuation(service)` installs
`on_verified_ci_failure=bind_ci_debugging_callback(existing_coder_host)`.
That *same* trusted Coder host must have the original task-start session and
`trusted_repair_runner=bind_ci_repair_runner(...)`, backed by an independently
approved Scheduler `coding-worker:repair` stage, a
`ProtectedClaudeCodingWorkerHost`, and the canonical Notion lesson reader.
After installation, CI calls only
`on_ci_run_completed(task_id, pr_number=..., run_id=...)`; internal calls
reuse existing CKR6, CKR2/CKR11 and Scheduler code.

`AGENT_OS_CKR6_CONTINUATION=enabled` and
`AGENT_OS_CKR6_CI_DEBUGGING=enabled` are protected-host opt-ins. The CLI
refuses the requested CI integration when its callback is missing. Neither
setting creates owner approval, provisioned host credentials, a repair task,
or a protected worker; defaults remain off. The existing independently
authorized publication and CI/QA controllers perform code publication,
validation and red-to-green or red-to-red run observation. Claude Code's
bounded worker has no shell/test tools; it receives verified failure context
and lessons for its scoped edit rather than running CI itself.

**Not proven by source:** a running protected
`/opt/agent-os/ckr6_host_bindings.py`, real Claude provider delivery,
real scoped repair, GitHub publication, or CI retest. Require one controlled
real failure -> CKR6 lesson -> Claude repair -> changed head -> CI result
canary before marking this PR Ready.
