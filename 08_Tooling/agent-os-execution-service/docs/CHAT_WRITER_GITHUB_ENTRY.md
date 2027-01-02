# Chat-based autonomous writer entry (ChatGPT, Muse, Instinct, Claude)

## Status

**Source implementation:** A shared host entry
(`start_chat_coding_task` / `agent-os-ckr6-chat-entry` CLI in
`agent_os_execution_service.ckr6_chat_writer_entry`) composes and posts the
canonical CKR6 `issue-start` request itself, polls the existing producer,
proves the result with the canonical `verify_producer`, and only then issues
the **existing** `/agent-os begin-coding` selector together with the
digest-bound guidance selection (`sufficient`) or an explicitly distinct
complete-assessment no-match (`not-needed`, no guidance, not coding
authorization). No caller-supplied success assertion is accepted: a selector
requires the module's `VerifiedRetrieval` proof bound to agent/PR/issue/
head/request/task digest. A chat client still has to invoke this entry (or
the CLI) with the owner's GitHub connection — that host adoption is a
deployment dependency, not something this source can do for a client that
never calls it. The prewrite gate re-verifies everything independently.

**Hosted execution lane (issue #4563):** the prewrite workflow now also carries
a GitHub-hosted lane (`ckr6_actions_hosted_writer`): credential preflight
(boolean only) → create-only native claim-ref reservation (durable one-use
fence across ephemeral runners; crash/replay/duplicate fails closed, never
relaunches) → existing Scheduler claim + coding provider in-job at the exact
admitted PR head (provider holds no GitHub write token; scope is the PR's
existing files, `.github` refused) → separate publish job applying the bounded
patch only if the PR head is unchanged, then dispatching exact-head validation.
A red head does not authorize hosted repair. The owner confirms one verified
Validation run/attempt using the same selector with an exact
`repair=ci-<run-id>-attempt-<attempt-number>` suffix. The request ID and
digest name the already-admitted CKR6 failed-repair request for that attempt,
not an issue-start request. The prewrite gate independently rechecks the
authoritative status on the exact candidate head, Validation jobs, request,
owner confirmation, and current PR. The existing claim ref uses the failed
attempt rather than the comment ID, so reposting confirmation cannot launch it
again. When both lanes are enabled, the protected host remains the only
eligible lane for ordinary selectors; the hosted-specific repair suffix
requires the hosted lane alone.

**Provider selection is explicit, never silent:** if the
`AGENT_OS_CKR6_PROVIDER_CREDENTIAL` secret (Anthropic API key) exists, the
existing Claude coding host runs. Otherwise the OpenAI Responses provider
(`openai-responses` wire in the existing model gateway, model
`AGENT_OS_HOSTED_WRITER_MODEL`, default `gpt-6-astra`) runs using the
repository's `CKR4_MODEL_API_KEY` secret. **Probe evidence (2026-12-31):
neither secret currently exists in Actions** — both credential booleans
returned false, so live coding cannot run until the owner adds one of them.
GitHub Models was retired 2026-07-30 and is not used. The provider-probe job
in the canary workflow proves credential presence (booleans only) and one
bounded real model call with an exact-reply check.

**Enablement is the owner's separate call:** set
`AGENT_OS_CKR6_HOSTED_WRITER_ENABLED=true`. Until it exists, hosted jobs skip
and no coding happens. `issue_comment` workflows run from `main`, so
live ingress works only after this change merges; before merge, only the manual
canary workflow proves the mechanics on disposable targets.

## LikeC4 path followed

`docs/architecture/overlay/model/views-01-03-ckr6.c4` v01 (chatbot caller ->
composer -> owner request comment -> Actions classify/execute -> producer ->
result -> consumer/admission), v03 (begin-coding selector -> prewrite job ->
prewrite_decision -> receipt -> receipt guard -> claim job -> protected host
revalidation -> Scheduler stage -> Executor -> worker), v06 in
`views-04-06-qa.c4` (verified outcome -> EngineeringLearningIntake ->
lesson_decision), v10 in `views-09-10-ckr2.c4` (catalog validate_entry ->
writer -> Notion Lessons Learned), v09 (live Notion row -> normalize ->
bound relevant lessons for the next agent). Deviations, stated plainly: the
v03 claim job runs GitHub-hosted instead of the never-provisioned self-hosted
protected runner (same edges, claim fenced by create-only ref), and the agent
lesson is written activated (Status Applied, Surface Before Work on) under
the owner's explicit direction instead of the v10 dormant catalog route, so
another agent can actually retrieve it.

The hosted guidance job checks the selected lessons before reserving a claim.
The coding runner then refreshes that selection in a trusted step with only the
Notion read credential. The next step consumes and removes the private local
bundle before launching the provider. The scheduler verifies the revision and
guidance digest against the authenticated result. The bundle is never uploaded
as an Actions artifact.

## Agent lesson into Notion

After coding, the writer agent authors its own lesson in-session (one bounded
provider call; NO_LESSON and invalid output write nothing). The authoring
prompt is grounded in the actual code change: bounded diff stat plus
truncated, secret-redacted unified diff of the current patch, plus bounded
older-PR diffs touching the same paths (retrieved through the existing
GitHub transport; route recorded as `lesson_context_route` in the writer
result) so the lesson can compare how the diff changed. The existing vector
route (CKR11 semantic lesson vectors) covers lessons, not PR diffs, and
requires a separately provisioned and approved local embedding host, so it
is not usable in Actions; same-path prior-PR retrieval is the smallest
existing route until a vector host is provisioned and approved. Lesson
authorship happens only after a completed worker with a non-empty patch;
failed, blocked, and empty runs publish nothing and write no lesson. The publish job automatically posts the validated, complete lesson proposal on
the source PR after the patch is published. No user request to create a lesson
is needed. The owner reviews the proposed exact text and posts the displayed
`/agent-os lesson-approve <head> <digest>` comment **before or after merge** (or
rejects/edits the proposal). Early approval remains pending until the merged-PR
event rechecks the exact head and current owner decision. Late approval starts
the writer immediately. The existing canonical Notion writer then
publishes the approved text with duplicate checks, durable reservation and
readback; approval is never inferred from silence, CI or merge. The agent
never holds NOTION_TOKEN. A rejected, missing or stale approval writes nothing.
Receipt binds page ID, URL, Lesson ID, agent identity, PR/issue/head/task
digest. Independent QA at head `1986db8f` (NO-GO) drove these guards; the
lesson canary is manual-dispatch only and never rewrites LL-146 on PR push.

## Use from any supported chat client with the owner's GitHub connection

The client identity (`chatgpt`, `muse`, `instinct`, `claude`) identifies the
**caller only**. It does not choose a model, install Muse/Instinct runtimes, or
authorize a provider. Only the separately installed host owns that selection.

1. Read the current open, **Draft**, same-repository PR, its **one** linked
   implementation issue, and exact 40-character head. The current source must
   contain the original owner-scoped task approval, not merely a PR description.
2. Invoke the shared host entry — `start_chat_coding_task(...)` or
   `agent-os-ckr6-chat-entry --calling-agent <chatgpt|muse|instinct|claude>
   --pr-number <PR> --confirm-pr <PR> --linked-issue-number <issue>
   --head-sha <head> --task-summary <summary>` — with the owner's GitHub
   connection. It posts the canonical owner-authored `/agent-os ckr6`
   `issue-start` request on the linked issue itself (no manual retrieval
   request), waits for the producer, and proves the result canonically.
   A `pending` handoff means resume with its `request_comment_id`; never
   repost. The CLI is replay-idempotent by default: it claims the request
   in the durable file journal (`--request-journal-dir`, else
   `$AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR`, else the XDG state dir), so a
   second invocation for the same task resumes the recorded request
   instead of posting again. Library callers of `start_chat_coding_task`
   must pass `request_journal` (or a resume ID) for the same guarantee. `not-needed` is a complete-assessment no-match with no guidance,
   **not** coding authorization, and is returned distinctly from
   `sufficient`.
3. Read `guidance_context` before implementation, and take the selector from
   the handoff entry. A `guidance-required` handoff (CLI exit 3) means lessons
   were selected but their text has not reached you: follow **Getting the
   selected lesson text** below, then resume. Do not edit before it says
   `ready`.
   There is no supported path that constructs a selector from a
   caller-asserted retrieval result. The GitHub Actions gate then
   independently verifies every input and refuses unsupported or stale
   evidence. The selector object is **non-authorizing**, with all authority
   flags false. Do not include tokens in the comment.
4. Post `selector_comment` **once** as an owner-authored top-level comment on
   the **same Draft PR** through the connected GitHub client. Do not repost on
   a timeout: recover the original request ID and Actions run instead.
5. Inspect `.github/workflows/agent-os-ckr6-prewrite.yml` run for that comment.
   The trusted default-branch prewrite job independently verifies the exact
   head, owner, lesson-producer receipts, latest CKR6 request and task digest.
   It never treats the selector as a grant. Then exactly one execution lane
   may run: the protected `claim-bound-coding` job (separately provisioned
   runner/host bindings) or the hosted lane (`hosted-preflight` →
   `hosted-claim` → `hosted-coding` → `hosted-publish`) when the owner has
   enabled it. A skipped job means **not executed**. After hosted code publication, signed QA remains pending. When the configured protected QA App projects `agent-os/independent-qa-v2` on the exact PR head, the status-event observer re-reads its authenticated publisher and current PR and reports signed pass/fail on the PR. A GitHub status event never signs QA or authorizes merge. Without the QA App configuration the handoff remains unverified. If prewrite fails,
   a sanitized comment links to the failed Actions run without disclosing
   its private receipt. Successful publication still posts a result and an
   automatic lesson proposal on the source PR.
6. The publish job posts the new head and changed paths on the PR and
   dispatches exact-head validation. The protected writer separately consumes
   the retained CKR6 full-suite comparison and focused independent Actions QA
   before reporting governed merge handoff; missing, running, failed or
   mismatched exact-head results remain pending or failed. These are technical
   CI checks, **not** the signed independent QA verdict. A green Actions run
   or chat-agent summary cannot create that verdict or authorize merge. If validation
   fails, prepare the existing CKR6 failed-repair request for the current
   authoritative Validation run/attempt and wait for its trusted result. Use
   `prepare_after_retrieval(..., repair_attempt_id=...)` (canonical producer
   proof inside) to render the selector; only posting the immutable owner
   selector confirms that attempt. The chat host entry itself is
   issue-start only and explicitly excludes repair attempts.
   A stale run, a newer status, an unrelated failing job, a plain selector,
   or a failed/incomplete lesson read cannot launch repair.

## What lesson selection matches on

Selection reads keywords and file paths, not the task summary. A request with
neither cannot select anything.

- **Paths** are sent automatically: the PR's changed files, sorted, at most 20.
  `--target-path` replaces them. A posted request keeps the paths it was posted
  with, and a file list that cannot be read or sent is left out.
- **Keywords** come only from the caller: pass `--capability-keyword` once per
  short phrase that names the work, such as
  `--capability-keyword "hosted writer execution verification"`.

A caller on a write host that appends the Claude Code attribution footer to
comments is accepted, for both the request and the `begin-coding` selector; any
other change to either is refused.

## Getting the selected lesson text

A selection is only IDs and digests. The entry returns `ready` with
`guidance_context` only after every selected lesson's text matches the
revision and digest in the producer result. Text that was edited since
selection, retyped, cut short or invented is refused.

- **Notion reader configured** (`NOTION_TOKEN` and
  `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`): the CLI reads the lessons
  itself. Nothing else to do.
- **Chat client with its own Notion connector**: query the Lessons Learned
  data source for the IDs in `guidance`, save the raw query result as JSON,
  and rerun the same command, adding `--resume-request-comment-id <id>
  --guidance-rows-file <path>`. Select these columns by their exact names: `url`, `Lesson ID`,
  `Lesson Learned`, `What To Do Next Time`, `Guardrail`, `Status`,
  `Surface Before Work?`, `Area`, `Learning Type`, `Applies To`,
  `Supporting Cases`, `Source Link`, `Supporting Source Links`,
  `Last Edited`.

`guidance_delivery` says what reached the caller:
`content-verified-returned-to-caller`, `selected-content-not-delivered` or
`no-applicable-lesson`. None of them says a model read the text or that the
work applied it. Lesson text is private: do not copy it into GitHub.

## What the hosted writer records

`writer-result.json` carries `guidance_delivery` for a run that launched with
lessons, and the publish comment shows its classification and digests.

| Classification | Lane | What it establishes |
|---|---|---|
| `launch-bound-provider-receipt-unverified` | Claude host, or OpenAI without a receipt | The prompt the host launched with carried the resolved guidance |
| `provider-received-verified` | OpenAI Responses | The transmitted bytes carried it and the provider answered with its request ID |
| none recorded | either | No lesson was bound, or the launch did not complete |

Neither classification establishes that the coder applied a lesson. That stays
with the head-bound use receipt and independent QA
(`ckr6_application_review`).

## Verified and unverified boundaries

- **Implemented:** Same entry grammar for four calling agents; live owner/PR
  readback and existing canonical request parser reuse; changed-head and
  owner-comment edit refusal; hosted claim fence, Scheduler claim, patch
  capture/publication mechanics, and focused negative controls.
- **Not implemented here:** owner enablement (the variable above),
  a Muse or Instinct execution-provider adapter (they are callers; provider
  selection is the explicit Claude-host-or-OpenAI rule above),
  the protected-host lesson-session lock in the hosted lane (guidance is
  prompt-carried and launch-recorded; `sufficient` without a resolvable
  lesson reader fails closed), automatic PR creation, and merge.
- **No separate stack:** No second Scheduler, approval system, writer, or
  publisher. Durability is the create-only claim ref plus PR receipts.

## Canonical automatic lesson loop (owner direction, 2026-12-31)

The owner directed: automatically access Notion to retrieve the lesson and
to write the lesson, using the canonical writer; the chatbot's own Notion
connector may be used only if no API route is set up. There is one system,
with one fallback — not parallel routes.

**Canonical route (API set up):** chatbot → `/agent-os ckr6` request comment
→ existing producer automatically retrieves applicable lessons from Notion
(proven: LL-146 selected, results 8256244087 and 8256333380) → sufficient
guidance is delivered into the writer session prompt by the guided launcher
(unresolvable guidance fails closed) → `/agent-os begin-coding` → hosted
writer codes under the claim fence → writer agent authors its lesson
in-session → publish job writes it into Notion through the canonical writer
(duplicate scan by exact title, catalog validation, retrievability check,
Status Applied + Surface Before Work, exact readback; ambiguous create
never retries). Retrieval and write are automatic once activated; the
chatbot never touches Notion directly on this route.

**Fallback route (no API/provider set up):** if the canonical route is not
activated (no provider secret, enable variable unset, or this change not
yet merged), the chatbot uses its own Notion connector for both halves:
search Lessons Learned before work for applicable lessons, and write the
lesson after work — same fields, same Supporting Cases retrievability
rules, same duplicate/readback discipline below. The chatbot must state
which route it used. The fallback is instruction-following, not
enforcement; it retires as the default once the canonical route activates.

**Activation, in order (owner calls):** (1) add ONE provider secret —
`AGENT_OS_CKR6_PROVIDER_CREDENTIAL` (Anthropic) or `CKR4_MODEL_API_KEY`
(OpenAI); (2) set `AGENT_OS_CKR6_HOSTED_WRITER_ENABLED=true`; (3) merge
this change (Ready-mark and merge are the owner's per-PR calls; merging
alone activates nothing without steps 1–2); (4) dispatch the canary
workflow, then one real begin-coding task to prove live coding,
publication, agent-authored Notion lesson, and retrieval by another agent.
Verify confirmed CI repair separately through its existing route.

### Paste-ready chatbot instruction block

Paste into ChatGPT Project instructions, Instinct, Muse, and Claude. One
block, same rules everywhere; it mirrors the enforced writer.

> **Agent OS lessons: retrieve before work, write after work.**
> Canonical route first: post the `/agent-os ckr6` request comment so the
> producer automatically retrieves applicable Notion lessons, then enter
> coding through `/agent-os begin-coding`; the canonical writer authors
> and writes the lesson into Notion itself. Do not use your Notion
> connector on this route.
> Fallback: only if no API/provider route is set up (canonical writer not
> activated), use your own Notion connector for both retrieval and the
> lesson write, under the rules below, and state that you used the
> fallback route.
> After a task where something reusable was learned, automatically propose one
> lesson for owner approval; only after approval does it go into the Notion **Lessons Learned** database. Nothing reusable
> learned means no lesson — never manufacture one. Before writing, search
> for the exact planned title; update that page instead of duplicating.
> Never retry a create that may have succeeded ambiguously; search first.
> Fields (exact names): **Lesson Learned** (title, one concrete claim);
> **What Happened** (with issue/PR/run evidence, ~500 chars max);
> **What To Do Next Time**; **Guardrail**; **Supporting Cases**;
> **Area** (Automation, Governance, Testing, or Documentation);
> **Learning Type** (Mistake, Testing lesson, Deployment lesson,
> Scope/permission lesson, Trigger lesson, or QA feedback);
> **Applies To** (Apps Script, Google Workspace, Drive, Notion,
> Curriculum, Dashboard, Deployment, or Instructional Materials — the
> real surface, not a default); **Status** = Applied;
> **Surface Before Work?** = checked; **Owner / Agent** = your identity;
> **Source Link** = the PR or issue URL.
> **Supporting Cases** decides whether any future agent ever retrieves the
> lesson: exactly two semicolon-separated clauses. First starts
> `Apply when ...` and names the mechanism in words a future task would
> naturally use — at least three distinctive mechanism words (4+ letters).
> Second starts `Do not apply ...`, names the closest non-applying case,
> and must not reuse the first clause's distinctive words. Example:
> `Apply when verifying GitHub Actions coding execution after admission;
> Do not apply to reading admission receipts alone`. Matching has no word
> stemming ("verifying" ≠ "verify"); pick words likely to appear verbatim.
> A lesson whose cases share fewer than two distinctive words with a
> future task description is never retrieved — this stranded LL-146 until
> fixed.
> After writing, read the page back, confirm every field landed, and
> report the lesson title, Notion link, and which route you used. A
> lesson not in Notion does not count; a GitHub comment candidate does
> not count. Do not invent evidence, do not write lessons for routine
> success, and never use closing keywords (Fixes/Closes/Resolves) for any
> issue in lesson text, commits, or PR bodies.

## Lesson challenge

A retrieved lesson the coder disputes is challenged and repaired, never
switched off. The Claude lane runs the existing host challenge route in
`request-review` mode: verified challenge proposals stage into the run
artifact (`lesson-challenges.json`), the writer result records
`lesson_challenge_status=staged-for-owner-review` with the count, and the
publish comment names it. The owner lesson-review route then repairs the
lesson in place through the existing challenge-revision publisher; the
lesson stays Applied and retrievable throughout. The OpenAI lane has no
lesson session, so it records `unavailable-openai-lane` instead of
pretending a challenge ran.

## Rollback

Disable `AGENT_OS_CKR6_HOSTED_WRITER_ENABLED`, or revert the hosted jobs and
`ckr6_actions_hosted_writer.py`. Existing CKR6, Scheduler, protected-host, and
publisher behavior is unchanged. Claim refs already created stay as fences.

## Automatic hosted QA repair (one-time owner delegation)

After PR #4571 is merged into main, configure an Actions secret named
AGENT_OS_CKR6_OWNER_AUTO_REPAIR_TOKEN, containing a GitHub token owned by
the existing authorized repository owner, permitted to read this repo's
Actions/checks/statuses and post PR issue comments. Set repository variables
AGENT_OS_CKR6_HOSTED_WRITER_ENABLED=true and AGENT_OS_CKR6_AUTO_REPAIR_ENABLED=true.
This is one-time delegation, not a new comment or model prompt for every QA run.
Do not give this token to a coding provider. Revoke the token or set
AGENT_OS_CKR6_AUTO_REPAIR_ENABLED=false to stop new automatic retries.

The main-owned agent-os-ckr6-auto-repair.yml workflow wakes only for a failed
hosted Validation workflow_dispatch. It re-reads the exact run and allowlisted
failed code jobs, current PR, original immutable owner selector and bot-authored
writer publication (including its unchanged file-set digest). It reserves one
create-only claim ref and, using the owner token only in separate comment
steps, submits a canonical CKR6 failed-repair request. It waits for canonical
producer proof and current-head admission, then posts the verified existing
begin-coding repair selector. The existing prewrite, Scheduler worker, patch
publisher and Validation workflow perform the repair and repeat. At most
three repair iterations are admitted per original writer publication lineage.
Replayed events, moved heads, ambiguous writes, missing owner token, changed
scope, stale requests, or unverified failures stop without launching a coder.

Passing code CI does not create signed QA, approve Notion lessons, or merge.
The protected independent QA App and owner-approved lesson and merge
policies remain separate. This workflow cannot execute live until it is on
main and the owner explicitly configures the one-time delegation. CI tests
source contracts but does not prove live GitHub token, provider, or model use.
