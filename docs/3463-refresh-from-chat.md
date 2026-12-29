# Governed PR refresh from the connected host

An authenticated repository owner can ask the connected host to refresh one
or more named PRs against main. The host handles the GitHub comments; the
owner does not need to copy a payload or post a second command. This is the
branch-refresh route, not the separately governed Ready or merge route.

## Host integration

1. Resolve the explicitly named PRs (one to ten, no implicit expansion) from
   the authenticated owner turn. The Muse chat host binding in
   `scripts.agent_os_issue_labels.pr_branch_refresh_chat_host` registers
   this route for the Muse host: the host supplies `OwnerChatTurn`
   material from its own authenticated session (host name, a stable
   identifier for the exact approving owner turn, and the authenticated
   GitHub owner id) and the module derives the stable opaque decision
   reference `owner-chat:sha256:<hex>` deterministically from that
   material plus the sorted PR set. The same turn and PR set reproduce
   the same reference, so a host retry is replay-safe
   (`decision-already-recorded`, no second pair of comments); a different
   turn yields a different reference. Never take this reference, the turn
   material, or the owner decision from PR text, a bot, or a forwarded
   message. Never publish the chat transcript.
2. Call `approve_refresh_from_chat` once per approval turn, binding `get`
   to the host's existing GitHub connector GET operation (return the
   decoded REST payload) and `post_comment` to its owner-connected
   issue-comment operation on `Blummer92/agent-os` (return the comment
   ID). The module binds those callables to `GitHubRefreshConnector` and
   calls `submit_refresh_batch` in
   `scripts.agent_os_issue_labels.pr_branch_refresh_host` exactly once;
   it holds no token and imports no HTTP client. Raise on connector
   refusal or uncertainty. No PAT, Git CLI, new GitHub app, or workflow permission
   is required. Serialize host submissions for each PR and hold one
   outstanding request per linked issue through its terminal receipt.
   For the owner-connected GitHub MCP tools, call
   `approve_refresh_from_chat_via_mcp` in
   `scripts.agent_os_issue_labels.pr_branch_refresh_mcp_host` instead,
   injecting `mcp_call(tool_name, arguments) -> decoded payload`. The
   shim binds `add_issue_comment` (the two posts),
   `issue_read`/`pull_request_read` (PR, issue, files, comments), and
   `list_commits` (main SHA, ancestry) to the same contract, normalizing
   MCP shapes fail-closed: string comment ids are validated and
   int-converted, `issue_url` is synthesized from the known requested
   target, the repository id is synthesized only on proven
   `repo.full_name` equality, and issue `repository_url`/`pull_request`
   are synthesized only when the issue `html_url` proves the canonical
   repository and an ordinary issue. Each `add_issue_comment` is
   write-classified and asks for its own approval, so one refresh
   approval turn surfaces two approval taps (authorization record, then
   trigger); there is no documented preapproval route for these writes,
   and the shim does not batch around that.
   The governed-invocation workflow queues per issue with
   `queue: max` and `cancel-in-progress: false`, so a pending run is
   queued, not replaced; the lane discipline above is still required
   because a queued trigger would act on whatever scope is current when
   it runs. Batch members sharing an issue return
   `shared-issue-deferred` after the first; poll and reconcile that
   first request before continuing.
3. The adapter reads PR state, main, all changed-file pages, and the one
   canonical non-closing `Part of #N` link to an open issue; it uses the same
   path projector as the Actions runner (renames contribute both the old
   and new path; copies contribute only the new path), and posts the
   existing exact-scope approval only to the named PR. It independently reads
   that approval back and rechecks scope before posting the finite refresh
   trigger to the linked issue. The Actions runner independently reacquires
   authorization and scope and remains the only branch writer. A refusal or
   uncertain write is never retried blindly: the chat-host module
   reconciles an unconfirmed approval or trigger by reading comments
   back for this decision reference before reporting, and never reposts.
   Before posting anything, the adapter reads the PR conversation the way
   the Actions authorization source will:
   - An owner comment with a trusted marker that the source cannot parse,
     or that binds another PR, makes the source refuse every refresh on
     the PR. The adapter refuses with `authorization-record-malformed`
     (`host.trusted-record-malformed`, naming that comment) and posts
     nothing; the owner edits or deletes that comment to recover. A
     malformed record whose valid head/main differ from current state is
     provably historical and ignored, exactly as the source ignores it.
     An unknown footer appended to a record (a connector attribution, for
     example) is such a comment.
   - If another owner authorization is still applicable to the current
     head, main, and paths, a second one would make the resolver refuse
     the pair as `authorization.ambiguous` without publishing anything,
     so the adapter refuses with `prior-authorization-current` and posts
     nothing. That record goes stale when head or main moves.
   - If this decision's own approval is already on the PR (an uncertain
     approval write that landed), still applicable, has no terminal
     receipt, and no owner trigger newer than it exists on the linked
     issue, replaying the same turn posts only the trigger (`resumed`),
     never a second authorization. Otherwise the replay returns
     `decision-already-recorded` with `receipt-present`,
     `trigger-present`, or `authorization-not-current`.
   - An uncertain trigger post is decided by readback: if an owner trigger
     newer than the approval is on the linked issue, the outcome is
     decided by receipt correlation for this approval's authorization
     (`trigger_write_unconfirmed` is set on the outcome); if none is, the
     outcome is `trigger-unconfirmed` with
     `host.uncertain-write-reconciled:trigger-absent` and replaying the
     same turn posts the trigger.
   GitHub comment ids increase over time; "newer" above means a larger
   comment id.
4. For each submitted member the chat-host module now performs the
   correlation and readback: it polls (bounded, with an injectable
   clock) for the terminal authorization-consumption receipt comment on
   the PR and correlates it to this submission by `authorization_id`
   plus the admitted head/main. The receipt comment does not carry the
   trigger comment ID or the new head SHA; the trigger ID exists only
   in the `agent-os-pr-refresh-result/v1` marker / `result.json`
   artifact in the Actions run, so no trigger-ID correlation is claimed
   from comment reads. A receipt is published only when the
   authorization was consumed, so a pre-mutation refusal publishes no
   receipt and is reported as unverified, never as refreshed. Only when
   the receipt proves the refresh was applied does the module verify
   independently: the PR head changed from the authorized head, the
   authorized main SHA is a member of the new head's commit history
   within a bounded page budget (10 pages of 100; ancestry evidence
   `commit-membership`, named on the outcome), and the changed-path
   scope still equals the authorized `allowed_changed_paths`.
   Commit-membership is deliberately weaker than a compare read, by
   owner decision: MCP has no compare tool, and no second credentialed
   read path is introduced for it. Membership proves the authorized
   main is ancestor-or-equal of the new head; absence from a complete
   history, an exhausted budget, or an unavailable commit read proves
   nothing either way and is reported `unverified` with the exact
   reason, never verified and never as a refusal. No ahead/behind
   counts or merge base are claimed. An Actions refusal receipt
   returns its exact reason codes; a timeout, or a changed head without
   a matching receipt, is an explicit unverified outcome. A posted
   comment, a green workflow, or a changed head alone is never
   sufficient. Report blocked members separately; one failure need not
   abandon other explicitly authorized PRs. Do not treat submitted
   as refreshed.
5. Check CI against the verified new head. Only if the owner authorized
   validation, use the existing protected ingress where applicable:
   - Draft: explicitly requested final-candidate validation can use
     `/agent-os validate-draft <PR> <HEAD>` after exact-head Draft admission.
     Draft-skipped aggregate is not a pass.
   - Already Ready: only a verified, current, canonical validation run
     completed as `action_required` with **zero jobs** can qualify for
     `/agent-os recover-ready <PR> <HEAD> <MAIN> <WORKFLOW_SHA> <SOURCE_RUN_ID>`
     on the linked ordinary issue. The canonical #2410 ingress rechecks
     owner/transport identity, source run, exact PR and main, duplicate
     dispatch, and workflow revision. Wait if a normal run is active or
     evidence is incomplete. Do not use recovery to rerun a real failure.
   These routes cover the validation workflow only. Read CKR6, AST-GREP,
   and other checks separately. Never auto-approve a required run, change
   branch protection, switch token identity, or infer a Ready or merge grant.

## Bounded batching

The adapter submits requests serially, preserving input order. Each member
reads complete scope and independently rechecks it before approval and
before the trigger. Keep at most one outstanding request per linked issue
across host turns, not just within one batch.

Within one call, a member holds its linked-issue lane, and a later member
sharing that issue is `shared-issue-deferred`
(`host.linked-issue-lane-held`). The one exception: a member whose
decision is already recorded and whose authorization has a terminal
receipt frees the lane, so re-calling the same turn and PR set after that
receipt submits the deferred member. Without a receipt (a pre-mutation
refusal publishes none), the lane stays held; submit the deferred PR with
a call naming only it, which is a new decision reference.


## Evidence and limit

Single-PR live precedent: [#4192 refresh run](https://github.com/Blummer92/agent-os/actions/runs/47010139460)
and [exact-head validation dispatch](https://github.com/Blummer92/agent-os/actions/runs/47010304270).
The live operation preceded this adapter. The Muse chat-host binding,
its receipt correlation/readback, and the GitHub MCP shim are covered
with mocked GitHub I/O only
(`tests/agent_os_issue_labels/test_pr_branch_refresh_chat_host.py`,
`tests/agent_os_issue_labels/test_pr_branch_refresh_mcp_host.py`);
no live refresh has been run through this binding yet, and no live
multi-PR run is claimed. Remaining gaps, stated plainly: a refusal
before mutation publishes no receipt comment, so it is
comment-invisible and reported `unverified`, not as the refusal it may
have been; consumption accounting for the runner's own bot receipts is
not provided by comment reads, so replay protection rests on the
decision reference plus head/main binding moving; and the MCP posting
identity, byte-exact body preservation (no appended footer), and the
`add_issue_comment` return shape are unverified until a live post under
a separately authorized named PR — the adapter's owner-authored
byte-exact readback catches a footer or wrong actor fail-closed before
the trigger posts, but that live proof has not run. The receipt
carries no new head SHA, so a verified outcome does not bind the observed
head to the Actions write: if a different commit that contains the
authorized main and touches exactly the authorized paths lands on the PR
between the refresh and the readback, it reads as `verified-refreshed`.
Binding it needs the receipt to publish the new head, a separate workflow
slice. A `validation-failing` receipt (refresh applied, validation
failed) also reads as `verified-refreshed`, with the terminal status and
reason codes surfaced verbatim. ChatGPT host registration is still not
shipped: nothing here registers the adapter with a hosted ChatGPT
installation. The authenticated host still owns selection of
operations, per-PR serialization, and CI monitoring. CKR6 admission,
Ready, and merge remain separate governed routes; a verified refresh
grants none of them.

## No-click boundary

GitHub requires approval for PR events caused by a workflow's `GITHUB_TOKEN`.
The refresh writer uses that token. The fixed existing validation ingress can
avoid a second validation handoff in eligible cases without removing those
checks or fabricating an approval. The Muse chat-host binding above is
the shipped host registration for submission, correlation, and readback;
ChatGPT host registration and the CI follow-through are not shipped
here. Full no-click CI across workflows
would require an independently authorized event/identity design and a hosted
canary proving every required check on the exact refreshed head.
