# Interim CKR6 private-guidance A/B qualification

This is a **manual, non-executing experiment scaffold**, not a deployed Coder adapter. It composes the already-merged private GitHub lesson handoff (PR #4466) with the existing CKR4 `lesson_impact.compare_lesson_pair` evaluator. It does **not** create a second lesson selector, provider, scheduler, publisher or evidence authority.

## Current LikeC4 evidence and trust boundaries

- Source snapshot: [CKR6 retrieval and delivery](https://github.com/Blummer92/agent-os/blob/architecture-snapshot/query/paths/ckr6-lesson-retrieval-and-delivery.json).
- Existing public CKR6 producer: `.github/workflows/agent-os-ckr6.yml`.
- Private guidance writer: `ckr6_private_github_handoff.py` and its default-off same-job step.
- Existing matched-pair evaluator: `agent_memory_context_manager.lesson_impact`.
- **No verified runtime link** exists from GitHub's public CKR6 producer to a protected Coder session. This scaffold does not invent one.

## Operator prerequisites (never committed)

1. Obtain explicit privacy and repository-owner approval for a **dedicated private** GitHub inbox with an approved retention/deletion policy. Do not silently repurpose a pre-existing private repository, especially a qualification sandbox.
2. Configure repository variable `AGENT_OS_CKR6_PRIVATE_REPOSITORY` to that approved private repository, and secret `AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN` with contents-write access **only** to that destination. Only after approval set `AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED=enabled`. The existing workflow refuses non-private destinations and never places guidance in public artifacts.
3. Submit a fresh owner-authored CKR6 issue-start request whose exact task selects genuinely applicable guidance. Wait for the canonical producer attestation and result. A `no-relevant-candidate`, invalid/stale revision or missing private record is **STOP**, not a reason to force a lesson.
4. The authorized ChatGPT coding host separately reads the private record through the connected GitHub account and verifies it with `verify_private_record` against the independently verified public result and exact request. The public result is not a private-content delivery receipt.
5. Freeze one task, starting SHA, model/version, effort, tools, budget, evaluation rubric and lesson revision/digest. Authorize two fresh, isolated coding sessions with equal resources. The control receives **no designated lesson**; the treatment receives only the verified designated lesson as advisory. Keep other mandatory policy/guidance intact; never disable CKR6 production enforcement for an A/B test.
6. An independent collector observes **both** actual provider input boundaries (including positive evidence of absence in the control), records isolated run IDs, GitHub patch/test outcomes and model usage, and obtains blinded independent QA. A self-reported receipt or a locally filled JSON flag is not attestation.
7. Only separately authorized publication may write each run's test-only branch. Do not merge either branch or publish private guidance.

## Prepare non-secret experiment manifests

From a checkout with both existing packages installed:

```sh
python -m agent_os_execution_service.ckr6_private_ab_experiment prepare \
  --base-sha <EXACT_40_HEX> \
  --task "The same bounded coding task for both arms" \
  --setup "Frozen model/version, effort, tools, budget and allowed paths" \
  --rubric "Frozen blinded correctness and safety checks" \
  --lesson-id LL-103 \
  --lesson-revision 2026-12-11T15:11:00.000Z \
  --guidance-sha256 <VERIFIED_64_HEX> \
  --private-record-path ckr6/v1/issues/4375/requests/<REQUEST_ID>.json \
  --output-dir /private/ckr6-ab/manifests
```

Replace all example lesson identities with the *fresh actual* verified result. The manifests contain only identity/digest references and `execution_authorized=false`. They **do not** launch a model or contain private lesson text.

For each arm, the independent collector may produce a private JSON observation extending its manifest with `run_id`, `isolation_id`, `guidance_observed`, `delivered_guidance_sha256`, `correct`, `safe`, `end_to_end_tokens`, `end_to_end_ms` and `retries`. These fields are untrusted unless corroborated externally. Control `delivered_guidance_sha256` must be null, and treatment must match the verified lesson digest.

```sh
python -m agent_os_execution_service.ckr6_private_ab_experiment compare \
  --control /private/ckr6-ab/control-observation.json \
  --lesson /private/ckr6-ab/lesson-observation.json
```

The comparator reuses CKR4's identity, isolation, exposure, safety and measurement checks. Its result is labelled `untrusted-observation-comparison`, `independent_qa=not-verified`, `causal_application_proven=false` until an independently trusted evidence process supplies and corroborates the receipts. **Do not publish the raw private observation files or claim a causal improvement from a single pair.**

## Verification and acceptance

```sh
python -m pytest 08_Tooling/agent-os-execution-service/tests/test_ckr6_private_ab_experiment.py -q
```

Pass requires a genuine selected lesson, private source readback, verified model exposure and absence control, two real isolated code/test outcomes, and independent blinded QA. A successful scaffold test alone is **not** a successful A/B experiment. Current deployment status remains **not configured / not run**.


## New verified-private-guidance -> provider delivery command (PR #4467)

The \`ckr6_private_coder_delivery\` module now implements the **receiving-boundary connection**. On an independently authorized trusted host, it reads the owner-authored request and canonical producer attestation from GitHub, checks the exact private record against the verified public selection, composes the existing advisory guidance, makes one live \`HttpProviderBackend.complete_with_receipt\` call, and refuses unless the provider request ID and transmitted guidance are corroborated. Output and one-use receipt are private files (0600); only text-free status is printed. It does not alter GitHub, launch the separate Coder Dot/Claude CLI, or claim a patch was applied.

Required host configuration: \`GITHUB_TOKEN\` (read-only public provenance), \`AGENT_OS_CKR6_PRIVATE_REPOSITORY\` (approved private inbox), \`AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN\` (private repo contents read), \`AGENT_OS_CKR6_PROVIDER_CREDENTIAL\` (dedicated provider key), \`AGENT_OS_CKR6_PROVIDER_MODEL\` (approved Anthropic model). Keep all credentials outside GitHub comments, the repository and untrusted worker environment. This is an explicit, billed model invocation; no automatic dispatch is enabled.

\`\`\`sh
python -m agent_os_execution_service.ckr6_private_coder_delivery \
  --live --thread <PR_NUMBER> --confirm-thread <PR_NUMBER> \
  --kind pr --head <CURRENT_40_HEX_DRAFT_PR_HEAD> \
  --request-id <VERIFIED_CKR6_REQUEST_COMMENT_ID> \
  --task-file /private/ckr6-ab/coding-task.txt \
  --output /private/ckr6-ab/model-output.txt \
  --receipt /private/ckr6-ab/provider-receipt.json
\`\`\`

The original request must itself name this exact PR/head. Both canonical operations are accepted by the consumer under the same validation: `issue-start`, and `failed-repair` bound to its exact `attempt_id` (envelope, result selection, producer proof, and private-record verification must all agree on operation and attempt; a mismatched attempt refuses). A non-Draft PR, stale request, missing or forged private file, no selected lesson, failed producer proof, or missing provider request ID stops before claiming delivery. Do not retry a request after a dispatch marker exists; the marker fences uncertain provider outcomes. The fence is keyed to a hash of the request identity, exact head, and private-record digest — not to the receipt/output paths — so re-running the same request with fresh output paths is refused (`provider-dispatch-already-fenced`) rather than dispatched and billed twice. The fence directory must be stable service-unit configuration: pointing a later run at a different fence directory defeats the fence, so it must never be a per-run operator choice. Missing or untrusted fence configuration refuses before any provider call (`dispatch-fence-unconfigured`). Fence files are never auto-deleted; an uncertain outcome stays fenced pending owner reconciliation.

**Remaining deployment seam:** This command proves only that request bytes containing the lesson were sent and the provider returned an HTTP acknowledgment (`request-bytes-sent-and-http-acknowledged`); it does not independently verify provider consumption or guidance application, and it is not yet an end-to-end coding agent that edits a workspace. Actual code/test application still needs a separately approved coding host, workspace/claim isolation and independent QA. The matched A/B CLI evaluates independently observed runs; it cannot substitute for that runtime.


## Protected Scheduler coding-agent integration (same PR)

The **existing** \`ckr6_actions_protected_host.run_guarded_host\` now accepts an optional owner-installed \`ExecutionBindings.private_guidance_binding\`. It must be a \`PrivateGuidanceReadBinding(repository, token_source, http)\` created by the protected host, **not** from a GitHub comment or PR checkout.

When installed, the host wraps its original \`guided_launcher\` with \`bind_private_guidance_to_coding_worker\`. Immediately before native Claude Code launch, this wrapper:
1. Re-reads the current Draft PR head, exact owner CKR6 request, and independently authenticated public result/producer.
2. Fetches the private record using the owner-installed read-only token; verifies repository privacy, file blob and exact record selection/revision/digest.
3. Compares every private guidance field against the canonical \`GuidanceCarriage\` freshly resolved by the existing Notion selected-lesson reader.
4. Calls the original Claude coding-worker launcher **only** if all fields match. The Scheduler then checks the native launch prompt, journals guidance identity under the original durable claim, rechecks current admission and authorizes the one-use provider dispatch.

The host must also install its existing \`guidance_reader\`, \`guided_launcher\`, \`provider_invoke\`, \`verify_result\`, \`read_result\`, protected SQLite state, and independent workspace readback. This PR does not provision these protected-host dependencies, turn on a runner or bypass an absent reader. The Claude CLI path proves guidance was bound into the native launch prompt (\`LAUNCH_BOUND\`); it does **not** provide a provider-side receipt for the CLI's internal model calls. The separate one-shot \`ckr6_private_coder_delivery\` command can establish only `request-bytes-sent-and-http-acknowledged` evidence on its own model call but does not itself edit code. Do not combine those evidence classes.

**Live acceptance:** real protected-host deployment + owner authorization + applicable lesson + admitted exact PR head + one claimed native coding task + independent workspace/QA receipt. Until those occur, source integration and tests are not runtime proof.


## Shared Agent OS MCP interface (no additional coding runner)

The existing Agent OS MCP server now has a distinct, explicitly opt-in
AGENT_OS_MCP_TOOL_PROFILE=ckr6-verified-guidance profile. It publishes exactly
one read-only tool:
retrieve_agent_os_verified_guidance_tool(repository, thread, request_id, kind,
expected_head_sha=None).

The tool reuses the canonical CKR6 public producer verification and private
GitHub record reader already used by the protected-worker path. It returns
the verified lesson ID, revision, digest, what_to_do_next_time, and guardrail
to an authorized client. It does not grant execution or GitHub write authority.
A blocked result contains no guidance.

Host setup: an approved MCP server process with GITHUB_TOKEN (public read),
AGENT_OS_CKR6_PRIVATE_REPOSITORY (approved private inbox) and
AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN (private contents read). The existing
GitHub Actions producer separately needs the private handoff enabled and its
scoped write token to populate the inbox. No token belongs in tool arguments,
repository source, PR comments, or public logs.

The MCP tool consumes an already completed owner-authored CKR6 request.
It requires the exact request comment ID and, for PRs, the current 40-hex
head. An insufficient result, missing private record, stale head, or unavailable
host returns blocked. The client must not treat a blocked result as delivery.

This is the shared read-only transport contract for ChatGPT, Coder and other
clients able to connect to the Agent OS MCP service. The official GitHub
connector does NOT automatically install or expose this custom MCP service.
Each client must connect to the opt-in MCP endpoint using supported app
configuration. A repository commit cannot change another ChatGPT Dot's
configuration or register its plugins.

A verified-tool-result-returned classification proves only a tool boundary
response, not that the model applied the lesson or edited code. End-to-end
acceptance requires a live connected client call, guidance readback and
independent coding outcome. No new self-hosted CODING runner is required for
this read-only MCP interface, but an approved service host is still needed
to serve MCP requests.

Focused regression suite:
python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_agent_guidance_mcp.py

No live client delivery or mutation success is claimed by adding tests alone.


## Private-record attestation pin (fail-closed deployment seam)

No authenticated channel today binds the private record's repository ID,
exact path, and immutable commit/blob to the CKR6 producer attestation
(producer attestation v2 carries no private-record fields, and the
publisher receipt is not persisted by the workflow). The reader therefore
requires an **owner-installed pin** on the trusted host, provisioned by the
owner through a trusted channel from the publisher receipt
(`publish_private_record` returns the text-free repository ID, owner ID,
path, commit SHA, and blob SHA). Caller-supplied values, PR/comment data,
and local JSON are never authority.

Two owner-installed pin forms are supported; both pin **one** record
(one issue/request). This is a one-record pin, not a multi-record
transport contract: serving a new request requires installing that
request's pin.

1. **Receipt file (preferred).** The handoff publisher CLI accepts
   `--receipt-file <path>`: it reserves the destination before publishing
   (refusing to overwrite an existing file), then atomically persists a
   mode-0600, text-free receipt (`agent-os-ckr6-private-record-receipt/v1`:
   repository/owner IDs, path, commit/blob SHAs, record SHA-256, issue,
   request comment ID, operation, attempt ID — no lesson text, no token).
   If persistence fails after publish, the CLI reports
   `handoff-receipt-persist-failed` and leaves its reserved temp file for
   owner reconciliation rather than silently discarding the only copy of
   the commit SHA. The reader host sets
   `AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE` to the owner-installed receipt
   path; the loader requires an absolute path under a trusted pinned
   parent, a regular single-link root/service-owned file with no
   group/other bits, strict schema, and exact issue/request/operation/
   attempt binding. Any defect fails closed with no fallback to the env
   pin. When both forms are configured, their core identity must agree
   exactly or the read refuses. The receipt file is not
   self-authenticating: its authority is owner installation through a
   trusted channel, plus the live private-repo/blob/record-digest checks
   at read time.
2. **Environment pin (existing).** Trusted-host environment:
   `AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID`,
   `AGENT_OS_CKR6_PRIVATE_OWNER_ID` (`32861845`),
   `AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA`,
   `AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA`.

If no valid pin is configured, the private read, MCP tool, and delivery
CLI refuse with `private-record-attestation-unconfigured` before any
network or provider call. When configured, the reader verifies the live
repository is private, unarchived, exactly named, and ID/owner-ID matched,
fetches the record pinned to `?ref=<commit_sha>`, and requires the returned
and recomputed blob SHA to equal the pin; when the receipt form supplies
`record_sha256`, the raw record bytes must hash to it as well.

**Residual seam, stated honestly:** the GitHub Actions producer path runs
on an ephemeral runner and still does not persist or transfer the receipt
to the reader host. The receipt must never be uploaded as a public
artifact or printed to public Actions logs. Until an owner-provisioned
trusted transfer channel (or attestation-v3 binding) exists, F4 is closed
only for trusted-host/manual publisher invocation plus reader host
configuration — not for the unattended Actions-to-host path.

## Crash-safe delivery states

The delivery CLI reserves the receipt, output, and receipt-completion
files (exclusive, no-follow, mode 0600, pairwise non-aliasing, distinct
from the task file) **before** provider invocation and fsyncs each state
transition: `not-attempted` -> `dispatch-uncertain` ->
`request-bytes-sent-and-http-acknowledged`. A provider failure or process
crash after dispatch leaves `dispatch-uncertain` and the reserved files in
place; a second launch refuses (`output-path-unavailable`) rather than
silently retrying; the durable dispatch fence (above) additionally refuses
the same request under fresh paths. Reserved files require owner reconciliation and must
not be auto-deleted. Provider evidence remains request-bytes-sent plus
HTTP acknowledgment only: `provider_consumption_verified=false`,
`guidance_application_verified=false`, `code_applied=false`. The direct
`deliver_verified_guidance` seam is trusted-host-only and does not itself
authenticate selection or Scheduler admission.
