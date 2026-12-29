# Ready-for-Review admission via the governed GitHub issue-comment route (#3446)

Owner: GitHub Service Agent. Canonical issue: #3446. Related: #3463 (route
classification, PR #3481), #3372 (optional custom-MCP host publication), #3281.

## Route-capability matrix

| Operation | Route | Status |
|---|---|---|
| Read PR/issue/checks, native Mark Ready, readback | Connected GitHub MCP | Available |
| Fixed Ready admission (`/agent-os ready-admit`) | GitHub MCP issue comment -> `agent-os-governed-invocation` -> GitHub-hosted consumer -> receipt | Ingress + consumer implemented here; workflow job in this change |
| Fixed Codespaces/GCE operations | Same ingress, Codespaces-first router | Unchanged; Ready is deliberately **not** routed there |
| `admit_agent_os_ready_for_review_tool` over MCP | Optional repository-local server | Unchanged; #3372 owns host publication |

## Satisfying the overlay pre-step

This route satisfies the GitHub Service Agent overlay Draft -> Ready
pre-step where the MCP admission tool is unattached: the Actions consumer
calls the same single canonical evaluator, and the host must verify the
receipt through `verify_ready_admission_receipt` against a fresh PR
readback before mutation: the gate recomputes the expected receipt from
the independently reacquired snapshot and accepts only an exact match,
with exact head/body binding, closing-reference refusal, and fail-closed
behavior on an absent, refused, stale, duplicate, forged, or
self-minted receipt. The Actions transport consumer is `consume_ready_admission_envelope` (with the
legacy `evaluate_ready_admission` import preserved as a deprecated alias);
only `evaluate_ready_for_review_admission` decides admissibility. The optional
MCP tool projects caller-supplied evidence and cannot replace the host-verified
receipt. This does not delete the MCP tool, create a second evaluator, or grant
merge, closure, workflow, protected-setting, production, or external-write authority.

## Fixed request

Post on an open issue (not a PR conversation) as the allowed owner actor, exact text:

```text
/agent-os ready-admit <pr-number> <head-sha-40-hex> <body-sha256-64-hex>
```

`body-sha256` is the SHA-256 of the UTF-8 PR body (empty string when absent). The
grammar is a single fullmatch; there is no shell, argv, module, URL, or JSON
payload. Ingress reason: `accepted-ready-admission-envelope`. Ingress grants no
execution authority; `codespaces_first_route` resolves the envelope to
`preferred="none"`, so it can never reach the Codespaces/GCE transports.

## Consumer

`python -m scripts.agent_os_issue_labels.ready_admission_actions` re-validates the
ingress record, independently reacquires the PR with a read-only token (state,
draft, head SHA, title/body, latest reviews, review threads, `Run validation plan`
check, `agent-os/authoritative-aggregate` status), binds head SHA and body
revision, and calls the single canonical evaluator
`evaluate_ready_for_review_admission`. The owner actor's fixed comment is the
explicit Ready request.

Validation evidence (`resolve_validation_evidence`, #3587):
- Aggregate success comes only from the newest `agent-os/authoritative-aggregate` status, read with the aggregate gate's `latest_authoritative_state`.
- A `Run aggregate validation` check run never counts as success; with no status, its non-success states still block or keep Ready provisional.
- Duplicate same-name check runs resolve by newest check-run id. A skipped `Run validation plan` copy, which comes from a dispatch run, is ignored.
- Whether a Draft aggregate-profile plan check (which ran no command) may count as focused validation is an open owner policy decision under #3587; it is not decided here.

No canonical close-issue authorization is reacquirable
here, so any GitHub-effective closing reference refuses
(`unauthorized-closing-reference`).

The receipt (`ready-admission-receipt:<sha256>`) is reason-coded, content-addressed,
and carries every authority flag as `false`. It is published as the
`agent-os-ready-admission-<run>-<attempt>` Actions artifact, the job summary, and the
job log.

## Host consumption contract (ChatGPT via connected GitHub MCP)

1. Compute `sha256(body)`; post the fixed comment on the owning issue.
2. Observe the `Agent OS Governed Invocation Ingress` run; enumerate its
   artifacts with `fetch_workflow_run_artifacts` and retrieve the
   `agent-os-ready-admission-<run>-<attempt>` ZIP **only** with the
   dedicated `download_workflow_artifact` action — never with generic
   `fetch`, which rejects the binary artifact ZIP endpoint as an
   unsupported URL. An `unsupported URL` rejection for the artifact
   endpoint is a tool-selection signal, not a missing receipt connection:
   switch to `download_workflow_artifact` (bounded fallback: the receipt
   text echoed by `fetch_workflow_job_logs`) and continue the same
   lineage; do not stop, do not re-post the admission request, and do not
   reclassify the failure as a missing repository connection. Then read
   `receipt.json` from the ZIP and proceed to step 3.
3. Immediately before mutation, re-read the PR (state, draft, merged, head,
   title, body, requested changes, blocking unresolved threads, focused and
   aggregate statuses, validation head) and call
   `verify_agent_os_ready_admission_receipt_tool` (the MCP host surface for
   `verify_ready_admission_receipt`) with that fresh snapshot as
   `fresh_snapshot`, plus head, body, trigger id, repository, PR, and
   consumed receipt ids. The gate recomputes the expected receipt from the
   fresh evidence and accepts only an exact match (closure-style recompute);
   a self-minted receipt, or evidence that drifted since the receipt was
   produced, fails closed and requires a fresh admission request. The host
   must reacquire the snapshot and trigger id independently, never copy them
   from the receipt. Any failure stops this item only.
4. Only then call native `mark_pull_request_ready_for_review`; read back `draft=false`.
5. Consume the Ready-triggered authoritative aggregate. For a provisional Ready,
   non-success, pending, or head drift requires converting back to Draft
   (`evaluate_agent_os_provisional_ready_reconciliation_tool`, the MCP host
   surface for `evaluate_provisional_ready_reconciliation`).
6. In a batch, evaluate and verify each item independently and continue past
   item-local blockers such as #3411 or PR #3449 under the existing finite-mission
   cursor in `AGENTS.md`.

Repeating the same request yields the same trigger id and receipt id; the host must
not re-post identical handoffs while a matching unconsumed receipt exists.

## Workflow integration

Owner-approved (2026-10-09) minimal change to
`.github/workflows/agent-os-governed-invocation.yml`: the `ingress` job skips the
`/agent-os ready-admit` trigger, and one new read-only `ready_admission` job
(`contents`/`pull-requests`/`checks`/`statuses: read`, no secrets, no GCP auth)
parses the envelope with the existing ingress module, runs the consumer, and
publishes the summary and `agent-os-ready-admission-<run>-<attempt>` artifact.
Contract tests: `tests/test_agent_os_ready_admission_workflow.py`.

Live acceptance (host-observed Draft -> Ready, negative refusals, Ready-triggered
aggregate, mixed batch) remains open under #3446 until this job is on `main`.
