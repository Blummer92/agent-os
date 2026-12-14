# GitHub MCP-only CKR6 pre-coding route

This is the Agent OS ChatGPT route when **no custom ChatGPT host, Agent OS
MCP server, Claude, or Pilot is installed**. It uses the existing GitHub MCP
connector and the default-branch GitHub Actions bridge
`.github/workflows/agent-os-ckr6.yml`. It adds no new CKR6 classifier,
Scheduler, worker, or GitHub write authority.

## Existing, bounded protocol

1. Obtain the current issue/PR through the connected GitHub read tools.
   For PR work, independently verify the linked implementation issue,
   the exact 40-character current PR head and the task scope.
2. Before writing implementation code, use
   `ckr6_request_composer.compose_request_comment` (or its exact grammar)
   to construct one `issue-start` envelope. For PR comments, bind
   `pr_number`, `head_sha`, and `linked_issue_number` and ensure
   `task_reference` names exactly that PR and full head.
3. Post the command as an **owner-authored top-level PR Conversation
   comment** with the connected GitHub MCP action
   `add_comment_to_issue(repo_full_name, pr_number, comment)`.
   The bridge requires the owner identity; a different actor cannot
   impersonate the owner by writing the same body.
4. Independently fetch the request comment and record its server-created
   id/time. Read the PR's issue comments until the existing
   `<!-- agent-os-ckr6-result:v1 -->` result appears. Verify bot
   provenance, request id, operation, repository, PR-thread location,
   timestamps and exact-head/currentness through the canonical bridge
   result-consumer and mutation-gate contract. Never accept a pasted result.
5. Only an admitting result permits the **orchestrator to proceed** to
   subsequent, separately authorized coding operations. Missing, blocked,
   ambiguous, stale, untrusted or unavailable evidence is STOP. A new head
   invalidates the previous head's admission; repeat the exact-head check.
   A failed poll never authorizes a duplicate command.
6. Keep the existing CKR6 mutation gate separate: it checks landing
   eligibility, **not** that every earlier ChatGPT edit had preflight.

## Enforcement boundary

This is an **operational protocol, not native mechanical enforcement**.
The GitHub MCP connector is an independent tool. Repository code cannot
intercept all native ChatGPT GitHub write actions, compel the model to
post the request, or remove alternate write tools. An Actions check can
enforce a prerequisite on an Actions-controlled downstream job, but
cannot retroactively gate code already written via GitHub MCP.

The repository's existing owner-authorized `issue_comment` ingress
and Actions bridge already implement the CKR6 request/result exchange.
Do **not** add another MCP server, external ChatGPT host, or substitute
the landing-only CKR6 mutation gate for pre-coding enforcement.

## Qualification and scope

Use the existing bridge tests, request composer tests, result-consumer
tests and GitHub Actions runs. For an end-to-end GitHub MCP canary,
submit one fresh owner-authored exact-head request, independently
read back the comment and bot result, and verify the bounded decision.
Do not claim a fully automatic native ChatGPT pre-coding hook without
host capability evidence. Do not run a coding job, merge, enable
production, or change branch protection on the strength of this
documentation alone.

## GitHub Actions prewrite admission candidate (#4281)

The candidate adds `.github/workflows/agent-os-ckr6-prewrite.yml` and
`ckr6_actions_prewrite.py`. On a trusted default-branch `issue_comment`
event it accepts only a personally owner-authored, byte-exact
`/agent-os begin-coding <40-hex-PR-head> issue=<linked-issue-number>` selector in a top-level PR
Conversation. The workflow has read-only permissions and never executes
candidate code or a worker. The evaluator independently rereads the
GitHub comment, binds a live open Draft PR and linked issue, consumes the
existing `ckr6_mutation_gate.run_gate` result, and rechecks the exact
PR/head and newest request before returning a non-writing admission receipt.
The workflow then separately checks the structured receipt against the
owner selector (PR, head, linked issue and selector comment ID), requires
all writing/execution/merge authority flags to be false, and fails if the
receipt is missing or `admitted` is anything other than literal `true`.
The receipt verifier prevents a forced-green CLI process status from being
mistaken for admission; it does not confer worker or write authority.
The provider-neutral adapter composition in `ckr6_actions_receipt_guard`
rejects a missing claim, missing worker provider, invalid request, or
misbound repository/issue/PR/head/task before constructing the existing
`GovernedCodingWorkerTaskAdapter`. This is a fail-closed integration seam,
not a deployed Actions worker. Only the existing Scheduler Executor with
durable SQLite claim reservation can invoke the adapter. No protected
Scheduler store, provider runtime, or worker credential has been deployed
into the prewrite workflow.

This is **not** a working coding dispatch. There is no Actions coding job
or provider-neutral worker in the repository's existing Stage 1 Actions
QA runner. The candidate has no durable Scheduler claim and no code-write
credential. Even an admitted prewrite result is only a prerequisite for
a separately implemented protected coding job, not execution permission.
The existing mutation gate is a landing-only boundary and is reused as
a conservative evidence consumer here, not renamed into a pre-coding
proof. The current PR is Draft, so its new issue_comment workflow is
**not live** until merged into default-branch source.

### Required remaining acceptance

1. Exact-head installed-package and adversarial regression tests pass.
2. A protected, authorized provider-neutral coding adapter and durable
   Scheduler claim are connected to a downstream Actions job.
3. The downstream job independently verifies the original claim, the
   prewrite result, the current PR head and permission scope immediately
   before its first mutation; a forged or stale receipt never unlocks it.
4. A live GitHub MCP/Actions sentinel proves zero writes for missing,
   insufficient, forged, revoked, and stale CKR6 results, then proves
   the first write follows an independently verified sufficient result.
5. Other direct GitHub MCP writes remain outside this workflow and are
   not automatically intercepted. Mechanical system-wide enforcement
   requires limiting their credentials or restricting those write routes.

No Claude, Pilot, custom MCP server, external ChatGPT host, deployment
activation, merge, or ruleset change is authorized by this candidate.
