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

See the [source-linked CKR6 admission map](unified_lifecycle/CKR6_ADMISSION_MAP.md) for the six-view LikeC4 walkthrough: live bridge, protected coding, startup gaps, separate mutation gate, and Notion learning path.

## Two routes: enforced protected runtime vs procedural ChatGPT connector

| | Protected runtime (`TrustedCoderHost`) | ChatGPT GitHub connector |
|---|---|---|
| Who starts CKR6 | `start_task` runs automatically before any edit, `run` work or worker | the model must deliberately post the request |
| Startup gate | `enforce` mode: `preflight_verdict` is **green** only for a consumer-verified, correlated, admitting `issue-start` result; otherwise **red** and `edit`, `run` and `spawn_worker` raise `TaskNotStarted("task-preflight-not-admitted")` | procedural STOP only |
| Can coding begin without CKR6? | no, inside this runtime | **yes**: direct connector writes cannot be intercepted by repository code |
| Verified no-match | recognized from the host's own consumed receipt and staged by `after_verified_qa` | advisory only; nothing is persisted |

`observe` mode records the verdict `observe-only` and never gates; `off`
records `disabled` and does no I/O. Only the protected runtime is mechanical
enforcement. The connector route below remains a documented procedure.

## Existing, bounded protocol

1. Obtain the current issue/PR through the connected GitHub read tools.
   For PR work, independently verify the linked implementation issue,
   the exact 40-character current PR head and the task scope.
2. Before writing implementation code, construct one `issue-start`
   envelope with `ckr6_request_composer.compose_request_comment`, or its
   CLI (`python -m agent_os_execution_service.ckr6_request_composer
   --pr-number <PR> --head-sha <40-hex> [--linked-issue-number <issue>]`).
   A host that cannot run the composer must reproduce its **exact
   grammar**: the literal prefix `/agent-os ckr6 ` followed by one JSON
   object serialized with sorted keys, no whitespace (`,` and `:`
   separators) and UTF-8 text, at most 16 KiB in total. Required keys are
   `operation` (`"issue-start"`), `repository` (`"Blummer92/agent-os"`),
   `issue_number` and `task_reference`; optional keys are the string lists
   `ecosystem_hints`, `language_hints`, `library_hints`,
   `capability_keywords`, `target_path_hints`, `canonical_rule_refs`,
   `known_knowledge_refs` and the boolean `specialized_knowledge_required`.
   No other key is accepted. For a PR, `task_reference` must name exactly
   that one PR (`PR #<n>`) and one full 40-hex head, and `issue_number` is
   the PR number or its verified linked issue.
3. Post the command as an **owner-authored top-level comment** on the PR
   Conversation (preferred: the request then carries the exact head) or
   on the linked issue. An issue-thread request carries **no head
   binding**, so a PR head check is still the host's job. Use the
   connector's add-issue-comment action (named, for example,
   `add_comment_to_issue` or `add_issue_comment` depending on the host).
   The bridge requires the owner identity (`Blummer92`, account 32861845);
   a different actor cannot impersonate the owner by writing the same body.
4. Independently fetch the request comment and record its server-created
   id/time. Poll the thread's issue comments **at most 12 times, at
   least 30 seconds apart, within 6 minutes** (the canonical bound in
   [`CKR6_GITHUB_BRIDGE.md`](../CKR6_GITHUB_BRIDGE.md) and
   `ckr6_task_start.py`) for the existing
   `<!-- agent-os-ckr6-result:v1 -->` result. A timeout is STOP, never a
   reason to repost. The result must come from `github-actions[bot]`
   (account 41898282, type `Bot`, app `github-actions` when present),
   be unedited, be created after the request with a larger comment id,
   and carry `request_comment_id` equal to the request id and literal
   `false` authority flags. Verify bot provenance, request id, operation,
   repository, thread location, timestamps and payload admission through
   the canonical bridge result-consumer
   (`ckr6_github_bridge.select_ckr6_result_comment`). The consumer itself does **not** verify the current
   PR head: independently re-fetch the live PR head and match the complete
   SHA in the original request task_reference before proceeding. The
   mutation gate separately checks the landing head. Never accept a
   pasted result. A host unable to perform these checks must STOP.
5. Only an admitting result permits the **orchestrator to proceed** to
   subsequent, separately authorized coding operations. Missing, blocked,
   ambiguous, stale, untrusted or unavailable evidence is STOP. A new head
   invalidates the previous head's admission; repeat the exact-head check.
   A failed poll never authorizes a duplicate command.
6. Keep the existing CKR6 mutation gate separate: it checks landing
   eligibility, **not** that every earlier ChatGPT edit had preflight.

## No applicable lesson: hand off to the existing protected Notion writer

A verified `issue-start` result with `status=not-needed` and reason
`no-applicable-lesson-after-complete-snapshot` is **not a new lesson**.
It means a complete current lesson assessment found no applicable existing
lesson. The admitting consumer must still verify retrieval/read evidence,
the request/result correlation and the current PR head. A partial lookup,
timeout, `insufficient`, `manual-review`, or
`unavailable-safe-fallback` is not a verified no-match and cannot take
this route. A completed `not-needed` may permit the next *separately
authorized* coding step; it never grants Notion or GitHub write permission.

Reuse **one original engineering task**, not a new CKR6 command, workflow,
Scheduler, writer, or owner-approval cycle:

1. Preserve the original CKR6 request-comment ID, linked issue,
   PR and **exact head** as advisory no-match evidence. A result comment is
   not a private journal entry; do not claim the knowledge gap is persisted
   until the protected intake independently reconstructs and records it.
2. Complete the original coding task under its separate permissions.
   After independently authenticated QA of the evaluated head, the
   existing trusted host invokes `TrustedCoderHost.after_verified_qa` /
   `EngineeringLearningIntake` and canonical
   `capture_lesson_candidate` / CKR5 evaluation. The GitHub comment
   bridge, direct ChatGPT connector, and prewrite job must **not**
   directly call a Notion writer. The protected runtime recognizes the
   host's own consumed receipt for both canonical no-match forms
   (`TaskStartObservation.verified_no_match`: the admitted
   complete-assessment `not-needed`, and the blocked
   `insufficient`/`no-relevant-candidate`) and stages the knowledge gap as
   `{"selection_basis": "no-relevant-signal", "request_comment_id": <id>}`,
   the exact shape the existing publisher's enrollment check accepts. A
   tampered, partial, unadmitted or uncorrelated `not-needed` is not a gap.
3. If QA cannot establish a **new, reusable, evidence-backed** rule,
   finish with a no-match/learning observation **without creating a
   Notion lesson**. If a qualified novel `reusable-new` outcome
   survives existing duplicate, novelty, positive-case and hard-negative
   review, stage a **create-only, dormant** proposal in the existing
   private learning journal, bound to the original assignment/issue/PR/head.
4. Only the **separate existing protected publisher**, under its
   independent current-main, policy, exact-content grant, issuer and
   Notion-destination checks, may consume the staged proposal using
   `prepare_reviewed_enrollment` and `publish_staged_novel_create`.
   Require its one-shot reservation, exact Notion identity/revision
   readback and durable verified receipt. An uncertain write must
   reconcile rather than blindly repeat a create. Activation is a
   distinct, disabled-by-default authorization step.

The authoritative implementation and deployment constraints are
[`docs/4269-protected-learning-notion-connection.md`](../../../docs/4269-protected-learning-notion-connection.md)
and `scripts/agent_os_notion_lessons_write/`. The protected publisher's
`AGENT_OS_LEARNING_PUBLISH_ENABLED` is **false by default**. This
documentation does **not** establish a live ChatGPT-result-to-protected-
journal handoff, deploy a protected QA provider, enable a Notion writer,
prove a live Notion write, or authorize activation. A no-match canary
proves CKR6 preflight only; a qualified learning-loop canary must
independently prove novel lesson creation, durable readback,
idempotency, and later authorized discovery.

This handoff also **does not fix** the separate PR #4441 landing mutation
gate's missing linked governing issue. The gate must still validate
its own request and current-head evidence before becoming green.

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
`/agent-os begin-coding <40-hex-PR-head> issue=<linked-issue-number> request=<CKR6-request-comment-id> task=<64-hex-task-digest>`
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
