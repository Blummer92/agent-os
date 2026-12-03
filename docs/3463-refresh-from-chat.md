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
   is required. Serialize host submissions for each PR.
3. The adapter reads PR state, main, all changed-file pages, and the one
   canonical non-closing `Part of #N` link to an open issue; it posts the
   existing exact-scope approval only to the named PR. It independently reads
   that approval back and rechecks scope before posting the finite refresh
   trigger to the linked issue. The Actions runner independently reacquires
   authorization and scope and remains the only branch writer. A refusal or
   uncertain write is never retried blindly; reconcile the submitted comment
   or receipt with GitHub first.
4. Correlate each submitted trigger comment ID with the governed Actions
   result. Verify current PR head and main and read back the unchanged scope
   before reporting success. Report blocked members separately; one failure
   need not abandon other explicitly authorized PRs. Do not treat submitted
   as refreshed.
5. Check CI against the verified new head. If automatic aggregate is
   action-required and the PR is still draft with base main, use the existing
   exact-head `/agent-os validate-draft <PR> <SHA>` route on the linked issue
   when the owner requested CI. Report missing checks separately. No Ready,
   merge, label, or issue-state change is implied.

## Evidence and limit

Single-PR live precedent: [#4192 refresh run](https://github.com/Blummer92/agent-os/actions/runs/47010139460)
and [exact-head validation dispatch](https://github.com/Blummer92/agent-os/actions/runs/47010304270).
The live operation preceded this adapter. The adapter's multi-PR behavior is
covered with an offline connector; it does not register itself with a hosted
ChatGPT installation or claim a live multi-PR run. The authenticated host still
owns selection of operations, per-PR serialization, and CI monitoring.
