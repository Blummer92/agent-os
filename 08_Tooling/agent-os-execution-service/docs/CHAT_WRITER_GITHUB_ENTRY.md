# Chat-based autonomous writer entry (ChatGPT, Muse, Instinct, Claude)

## Status

**Source implementation:** A common, non-authorizing selector builder is available
in `agent_os_execution_service.ckr6_chat_writer_entry`. It uses the **existing**
`/agent-os begin-coding` GitHub Actions prewrite entry.

**Hosted execution lane (issue #4563):** the prewrite workflow now also carries
a GitHub-hosted lane (`ckr6_actions_hosted_writer`): credential preflight
(boolean only) → create-only native claim-ref reservation (durable one-use
fence across ephemeral runners; crash/replay/duplicate fails closed, never
relaunches) → existing Scheduler claim + Claude coding host in-job at the exact
admitted PR head (provider holds no GitHub write token; scope is the PR's
existing files, `.github` refused) → separate publish job applying the bounded
patch only if the PR head is unchanged, then dispatching exact-head validation.
CI failure repair re-enters through a fresh CKR6 request and begin-coding
selector at the new head, which binds a new claim. The self-hosted protected
host job remains intact as the alternative route.

**Enablement is the owner's separate call:** set
`AGENT_OS_CKR6_HOSTED_WRITER_ENABLED=true` and add the
`AGENT_OS_CKR6_PROVIDER_CREDENTIAL` Actions secret (Anthropic API key for the
existing Claude coding host). Until both exist, hosted jobs skip or fail
preflight and no coding happens. `issue_comment` workflows run from `main`, so
live ingress works only after this change merges; before merge, only the manual
canary workflow proves the mechanics on disposable targets.

## Use from any supported chat client with the owner's GitHub connection

The client identity (`chatgpt`, `muse`, `instinct`, `claude`) identifies the
**caller only**. It does not choose a model, install Muse/Instinct runtimes, or
authorize a provider. Only the separately installed host owns that selection.

1. Read the current open, **Draft**, same-repository PR, its **one** linked
   implementation issue, and exact 40-character head. The current source must
   contain the original owner-scoped task approval, not merely a PR description.
2. Post the canonical owner-authored `/agent-os ckr6 { ... }` `issue-start`
   comment on that PR or linked issue, naming the exact PR number and full head.
   Independently verify the existing Actions producer and authenticated result;
   `not-needed` is a complete no-match, **not** coding authorization.
3. Use the GitHub-connected authenticated reader and prepare the selector:

   ```bash
   python -m agent_os_execution_service.ckr6_chat_writer_entry \
     --agent chatgpt \
     --pr-number PR_NUMBER --linked-issue-number ISSUE_NUMBER \
     --head-sha EXACT_40_HEX_PR_HEAD --request-comment-id CKR6_REQUEST_ID
   ```

   Change `--agent` to `muse`, `instinct`, or `claude` for other calling
   surfaces. This CLI is optional for clients that cannot execute local code:
   a connected chat agent can use its GitHub reader to verify the same inputs,
   compute SHA-256 over the **exact complete UTF-8 request comment body**, and
   construct the identical `/agent-os begin-coding` selector. The GitHub
   Actions gate then independently verifies every input and refuses unsupported
   or stale evidence. The command verifies live PR and owner-comment readback and prints
   a **non-authorizing** JSON object with `selector_comment`, the request
   digest, identity, and all authority flags false. A refused read prints only
   a finite reason and exits 2. Do not include tokens in the comment.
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
   enabled it. A skipped job means **not executed**.
6. The publish job posts the new head and changed paths on the PR and
   dispatches exact-head validation. That CI result is the QA evidence; an
   Actions success or a chat-agent summary cannot merge code. If validation
   fails, repair is a fresh CKR6 request plus begin-coding selector at the new
   head from any calling agent.

## Verified and unverified boundaries

- **Implemented:** Same entry grammar for four calling agents; live owner/PR
  readback and existing canonical request parser reuse; changed-head and
  owner-comment edit refusal; hosted claim fence, Scheduler claim, patch
  capture/publication mechanics, and focused negative controls.
- **Not implemented here:** owner enablement (variable + provider secret),
  a Muse or Instinct execution-provider adapter (they are callers; the
  provider is the existing Claude coding host — never silently substituted),
  the protected-host lesson-session lock in the hosted lane (guidance is
  prompt-carried and launch-recorded; `sufficient` without a resolvable
  lesson reader fails closed), automatic PR creation, and merge.
- **No separate stack:** No second Scheduler, approval system, writer, or
  publisher. Durability is the create-only claim ref plus PR receipts.

## Rollback

Disable `AGENT_OS_CKR6_HOSTED_WRITER_ENABLED`, or revert the hosted jobs and
`ckr6_actions_hosted_writer.py`. Existing CKR6, Scheduler, protected-host, and
publisher behavior is unchanged. Claim refs already created stay as fences.
