# ChatGPT CKR6 pre-coding through the existing GitHub connector

**No custom ChatGPT MCP server, separate Agent OS app, Claude, Pilot, or
ChatGPT host installation is required for this route.** Here "GitHub MCP"
means the already-connected GitHub connector/API, not a request to install
another MCP server. The ChatGPT Orchestrator uses that connector to post one
governed CKR6 request, lets the existing default-branch GitHub Actions bridge
(`.github/workflows/agent-os-ckr6.yml`) run the canonical retrieval, and
reads back the verified result before any substantial coding hypothesis or
implementation write.

This is a connector-driven procedure, **not an automatic native ChatGPT hook**.
A connected GitHub tool by itself does not run the CKR6 preflight; the host must
invoke the existing request/result protocol. This route adds no second CKR6
classifier, Scheduler, worker, or GitHub write authority.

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

## GitHub Actions prewrite admission on `main` (#4281)

**Source status, checked December 20, 2026:** PR #4281 was merged on
December 9, 2026. `.github/workflows/agent-os-ckr6-prewrite.yml` and
`ckr6_actions_prewrite.py` are now present on `main`. The earlier wording
calling this an unmerged candidate was stale. Source integration is not proof
of live protected-host activation or an automatic ChatGPT trigger.

The default-branch `issue_comment` workflow accepts only a personally
owner-authored, byte-exact
`/agent-os begin-coding <40-hex-PR-head> issue=<linked-issue-number>`
selector in a top-level PR Conversation. Its read-only admission job
independently rereads that comment, the current Draft PR and linked issue,
the trusted CKR6 result, and the exact head. It verifies the non-authorizing
receipt and refuses missing, invalid, stale or mismatched evidence.

The `claim-bound-coding` job **exists in the workflow source**, but requires
a separately qualified protected self-hosted runner and
`AGENT_OS_CKR6_PROTECTED_HOST_ENABLED == 'true'`. A green prewrite receipt
does not by itself launch a coder, grant GitHub write access, or establish a
persistent Scheduler claim. The protected job and its required deployment
are separate from ChatGPT's GitHub-only *knowledge preflight*.

### Remaining qualification

1. Prove one authorized connector-posted request and independently verified
   result before the first substantial coding hypothesis or write.
2. Verify that the GitHub-connected actor is the actual authorized owner;
   GitHub Actions checks the server-authenticated actor, not a claimed author
   in comment text.
3. For protected coding dispatch (a separate capability), verify the
   approved runner, durable original Scheduler claim, current authorization,
   exact PR head and provider boundary; do not call source-only gates runtime
   proof.
4. Preserve the landing-only mutation gate for exact-head admission after
   changes. Do not substitute it for issue-start preflight, or claim that
   direct GitHub connector writes are mechanically intercepted.
5. Fail closed on missing or untrusted request/results. Do not invent a
   disposition or retry a previously posted request without the existing
   authorization and idempotency checks.

The optional Agent OS MCP stdio server is **not a prerequisite** for this
route. This documentation does not authorize workflow, credential, protected
setting, production, merge, or ruleset changes.
