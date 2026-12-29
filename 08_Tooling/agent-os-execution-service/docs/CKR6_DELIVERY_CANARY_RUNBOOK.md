# CKR6 real-Claude delivery canary: protected-host runbook (#4310)

**Status: documentation only. Nothing here is enabled.** No workflow calls the canary, no production flag is
set, and no live call has been made. Every test result that exists is synthetic (a local TLS stand-in for the
Messages API) and is not evidence that any lesson reached a real model.

This runbook describes how the owner would run **one** real call after separately authorizing it. It reuses
`ckr6_delivery_canary.py`, which only sequences existing components (`build_production_ckr6_service`,
`TrustedCoderHost`, `ModelGateway`, the audit log, `review_lesson_application`). It adds no selector, adapter,
evidence store or workflow.

## 1. What each status proves

| Status | Recorded as | Where it comes from | Proves | Does **not** prove |
|---|---|---|---|---|
| SELECTED | `selected_lessons` in the CKR6 result | hosted CKR6 workflow, verified Notion revision and digest | a current lesson matched the task | that the coder saw it |
| COMPOSED | trace `advisory-guidance-composed` `{context_sha256, guidance_identity_sha256}` | gateway re-reads Notion and refuses a stale revision or digest | the gateway built a prompt containing exactly that lesson | that it was sent |
| LAUNCH_BOUND | `launch-bound-provider-receipt-unverified` | `verify_launch_guidance` (Scheduler / Claude CLI route) | the launch context names the lesson | anything about the provider |
| PROVIDER_RECEIVED | `provider-guidance-received` with `classification=provider-received-verified` | gateway, from the **bytes it transmitted** plus the provider's `request-id` header on an HTTP 200 | the transmitted request body carried the selected guidance and the provider answered that request | that the model used it; that the provider-side record agrees (see section 2) |
| APPLIED | owner receipt `disposition=applied` -> review `applied-claimed` | coder / owner receipt | a claim was made | causal use. `ApplicationReview.as_dict()` always reports `causal_application_proven: false` |
| INDEPENDENTLY VERIFIED | `guardrail_qa_verified` | a trusted producer reader plus a non-empty `ckr6_policy/lesson_requirements.json` | an independent check passed | stays `not-verified` until that infrastructure exists |

The review ladder stops at the first missing step: `provider-receipt-unverified`, `coder-change-unverified`,
`use-receipts-unverified`, `guardrail-qa-unverified`, and only then `application-evidence-complete-causality-unproven`.
Delivery never upgrades the later steps.

## 2. What the provider request id does and does not prove

Anthropic returns a unique `request-id` header on every Messages API response
(<https://docs.anthropic.com/en/api/errors>). In the audit record it means: the provider answered *some*
request with that id. By itself it proves nothing about **what** that request contained.

The content claim rests on three things together, and the review refuses anything less:

1. `context_sha256` equals the hash of the prompt the gateway composed *and* the launch binding's context.
2. `guidance_identity_sha256` equals the lookup's selected lesson identity (id, revision, digest).
3. `request_body_sha256` is the SHA-256 of the exact bytes handed to the connection (`HttpProviderBackend._post`).
   The dry-run test `test_dry_run_reaches_provider_received_with_matching_digests_and_request_id` checks that it
   equals the digest of the bytes a TLS server actually received.

The residual trust is the gateway process. The id lets a second party find the request in the provider's own log;
that is the independent corroboration. No private prompt text is stored anywhere, so the body digest can be
re-checked only by someone who holds the same bytes.

## 3. Prerequisites (all owner decisions; none are taken here)

| # | Prerequisite | Check |
|---|---|---|
| 1 | A host that is **not** a GitHub-hosted runner and **not** a persistent self-hosted runner for this public repository. GitHub advises against self-hosted runners for public repositories because forked-PR code can run on them (<https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions>). Run the canary by hand on an owner-controlled, single-use host. | owner |
| 2 | Kernel worker isolation: root with `unshare` and a mapped worker uid range. `--worker plain` exists only for hosts without it and is reported as such; do not use it for the live call. | `--preflight` prints `worker_isolation` |
| 3 | `AGENT_OS_CKR6_CONFIG`: path to a private (0600, owner-owned) JSON file, section 4. | `ckr6-not-enabled` clears |
| 4 | `AGENT_OS_CKR6_PROVIDER_CREDENTIAL` (a dedicated, spend-limited Anthropic key), `GITHUB_TOKEN` (authenticating as `request_author_login`, `issues:write` on this one repository), `NOTION_TOKEN` (read-only integration), `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID` (or `data_source_id` in the file). Environment of the trusted process only; never in the file, the worker, the report or a log. | preflight lists missing names only |
| 5 | One throwaway issue whose task terms select **exactly one** current, non-sensitive lesson, and one canary Draft PR (the review subject) with its exact 40-hex head. | the report's `selected` has length 1 |
| 6 | A CKR6 owner request on #4310 only if the owner wants the landing gate green; the canary itself does not need it. | owner |
| 7 | The hosted CKR6 workflow (`agent-os-ckr6.yml`) must answer the host's one request comment. It was enabled at the last check, so confirm it answers a test request before spending; the `AGENT_OS_CKR6_PROTECTED_HOST_ENABLED` flag and the `/opt` bindings module belong to the *Scheduler* route and are **not** needed for this one. | `task_start: result-consumed` |
| 8 | Authorization to spend on one live call, in writing, naming the issue number. | owner |

## 4. Non-secret configuration (shape; values are the owner's)

```json
{
  "enabled": true,
  "ceiling": "enforce",
  "mode_file": "/var/lib/ckr6/mode",
  "allowed_repositories": ["Blummer92/agent-os"],
  "request_author_login": "Blummer92",
  "data_source_id": "<lessons-learned data source id>",
  "journal_dir": "/var/lib/ckr6/journal",
  "audit_log_path": "/var/lib/ckr6/audit/audit.jsonl",
  "metrics_path": "/var/lib/ckr6/metrics.json",
  "host_instructions": "<the owner's host instruction text>",
  "provider": {"base_url": "https://api.anthropic.com", "wire": "anthropic-messages",
               "model": "<owner-chosen model id>", "max_tokens": 1024, "timeout_seconds": 60}
}
```

`mode_file` holds `enforce` for the run. It is re-read on every decision and may only lower the mode, so writing
`off` stops the next call without a restart. The directories must be private (0700).

## 5. Procedure (one call)

1. **Preflight (no network, no spend):**
   `python -m agent_os_execution_service.ckr6_delivery_canary --preflight`
   Expect `{"ready": true, "live_provider": true, "worker_isolation": "kernel-isolated"}`. Any `missing` entry is a
   stop; fix it, never bypass it.
2. **Confirm the target** in writing: issue number, canary PR number and exact head, the one expected lesson id.
3. **Run:**
   `python -m agent_os_execution_service.ckr6_delivery_canary --run --issue N --confirm-issue N --pr P --head <40-hex> --task-reference "<task text>" --hint capability_keywords=<term>`
   The CLI refuses unless preflight is ready, isolation is available, and `--confirm-issue` repeats `--issue`.
   It posts one owner request, waits for the producer result, spawns one worker that makes one gateway call, reads the
   durable audit record, and prints a text-free JSON report. Exit codes: 0 received, 1 not ready, 2 not received.
4. **Check the report** against section 6. Anything missing is "not verified"; never retry to get a better result
   without a new written authorization.
5. **Corroborate at the provider** (section 7).
6. **Record** only the text-free fields (section 8).

## 6. Pass criteria (all required)

- `selected` has exactly one entry; its `lesson_id`, `source_revision` and `guidance_sha256` match the current Notion
  row (checked by the owner, not by this tool).
- `events` contains, in order and once each: `advisory-guidance-composed`, `receipt-issued`, `receipt-consumed`,
  `model-call-started`, `model-call-completed`, `provider-guidance-received`.
- `gateway.context_sha256` equals the composition claim and the launch binding; `gateway.guidance_identity_sha256`
  equals the selection identity; `gateway.request_body_sha256` is 64 hex; `gateway.provider_request_id` is present.
- `review.steps.provider_received` is true and `review.reason` is `coder-change-unverified` (or later).
- `applied_proven` is false, `independent_qa` is `not-verified`, `provider_log_corroboration` is `not-checked`
  until step 7 is done by a person. The tool never sets that last field itself.

**Abort conditions:** `provider-guidance-unverified` (any reason), a missing or malformed request id, more than one
model call, a denial, `selected` not exactly one, or any `missing` preflight entry.

## 7. Independent provider-side corroboration (manual)

1. In the Anthropic Console for the key's workspace, find the request by `gateway.provider_request_id`; confirm the
   time, model and that it belongs to the canary key.
2. Optional content-size check, not implemented in code: the provider's reported `usage.input_tokens` for that
   request should exceed the same request without the guidance block by roughly the guidance's token count
   (`POST /v1/messages/count_tokens` on both bodies, run by the owner with the same model).
3. Write the outcome next to the report as `corroborated`, `not-found` or `mismatch`. Only `corroborated` plus a
   passing section 6 supports "the provider received the exact request". It still does not show the model used it.

## 8. What may be stored publicly

Lesson id, source revision, guidance digest, launch-context hash, request-body SHA-256, provider request id,
ordered event names, review classification, corroboration outcome. Never the lesson text, the prompt, the model
output, any credential, or the audit log itself.

## 9. Rollback

Write `off` to `mode_file`; unset the credentials; revoke the dedicated provider key; remove the GitHub token's access to
the repository. No repository state changes.

## 10. What stays unproven after a successful canary

That the model used the lesson (only a coder receipt plus independent QA can support a claim, and the review always
reports causality unproven); that the Scheduler / Claude CLI route delivers anything beyond LAUNCH_BOUND; that any
other lesson or task behaves the same.
