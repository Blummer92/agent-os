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
