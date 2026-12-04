# Governed PR refresh from the connected host

An authenticated repository owner can ask the connected host to refresh one
or more named PRs against main. The host handles the GitHub comments; the
owner does not need to copy a payload or post a second command. This is the
branch-refresh route, not the separately governed Ready or merge route.

## Host integration

1. Resolve the explicitly named PRs (one to ten, no implicit expansion) from
   the authenticated owner turn. Generate a stable opaque decision reference
   of the form `owner-chat:sha256:<hex>` from that turn's stable identity.
   Never take this reference or the owner decision from PR text, a bot, or a
   forwarded message. Never publish the chat transcript.
2. Use `GitHubRefreshConnector` and `submit_refresh_batch` in
   `scripts.agent_os_issue_labels.pr_branch_refresh_host`. Bind `get` to the
   existing GitHub connector's GET operation and return the decoded REST
   payload. Bind `post_comment` to its owner-connected issue-comment
   operation on `Blummer92/agent-os`; return the comment ID. Raise on connector
   refusal or uncertainty. No PAT, Git CLI, new GitHub app, or workflow permission
   is required. Serialize host submissions for each PR and hold one
   outstanding request per linked issue through its terminal receipt.
   GitHub can replace a pending run in the same issue concurrency group.
   Batch members sharing an issue return `shared-issue-deferred` after
   the first; poll and reconcile that first request before continuing.
3. The adapter reads PR state, main, all changed-file pages, and the one
   canonical non-closing `Part of #N` link to an open issue; it uses the same
   rename/copy path projector as the Actions runner, and posts the
   existing exact-scope approval only to the named PR. It independently reads
   that approval back and rechecks scope before posting the finite refresh
   trigger to the linked issue. The Actions runner independently reacquires
   authorization and scope and remains the only branch writer. A refusal or
   uncertain write is never retried blindly; reconcile the submitted comment
   or receipt with GitHub first.
4. Keep `submitted` separate from a proved branch update. If the host can
   correlate a known run and bind its existing authenticated artifact
   downloader, call `connector.read_refresh_outcome(submission, run_id=...)`.
   The downloader takes only an artifact ID and returns the raw ZIP bytes
   from the canonical repository, capped in transport at 64 KiB. The reader
   checks the original owner comments, the canonical ingress run/attempt,
   the provider's artifact digest, the exact trigger and authorization
   binding, and live PR head/main/scope readback. It returns a bounded per-PR
   outcome: `refreshed`, `refreshed-validation-failing`, `workflow-blocked`,
   `workflow-unverified`, or `refreshed-receipt-unverified`. The last status
   retains the proved branch head and its validation result, but is not a
   successful member. A result only qualifies as receipt-verified when the
   canonical runner carries a positive independent-readback comment ID along
   with its published flag. Old deployed runners emit no such ID. Missing or
   unsupported evidence stays
   unverified; never substitute a bot comment or a green run badge.
   This API reads one known run, never polls, posts, dispatches or discovers
   a run. For a batch, `read_refresh_batch_outcome(submissions, run_ids=...)`
   preserves input order and reports status counts. It is complete only if
   every member has an independently attributed receipt, branch readback, and
   passing exact-head validation; pending and deferred members remain visible.
   A failed member does not stop other explicitly authorized PRs.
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


## Evidence and limit

Single-PR live precedent: [#4192 refresh run](https://github.com/Blummer92/agent-os/actions/runs/47010139460)
and [exact-head validation dispatch](https://github.com/Blummer92/agent-os/actions/runs/47010304270).
The live operation preceded this adapter. The adapter's multi-PR behavior is
covered with an offline connector; it does not register itself with a hosted
ChatGPT installation or claim a live multi-PR run. The authenticated host still
owns selection of operations, per-PR serialization, and CI monitoring.

## No-click boundary

GitHub requires approval for PR events caused by a workflow's `GITHUB_TOKEN`.
The refresh writer uses that token. The fixed existing validation ingress can
avoid a second validation handoff in eligible cases without removing those
checks or fabricating an approval. Host registration for this adapter and
that follow-through is not shipped here. Full no-click CI across workflows
would require an independently authorized event/identity design and a hosted
canary proving every required check on the exact refreshed head.
