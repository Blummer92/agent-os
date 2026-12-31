# Chat-based autonomous writer entry (ChatGPT, Muse, Instinct, Claude)

## Status

**Source implementation:** A common, non-authorizing selector builder is available
in `agent_os_execution_service.ckr6_chat_writer_entry`. It uses the **existing**
`/agent-os begin-coding` GitHub Actions prewrite entry. The running writer is
*not* installed or enabled by this change; a GitHub comment or a green
prewrite receipt does **not** prove coding happened. Execution still needs the
owner-provisioned protected Scheduler host and its independent approvals.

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
   It never treats the selector as a grant. The protected `claim-bound-coding`
   job may execute *only* when its separately provisioned runner, environment,
   host bindings, original approved Scheduler claim, and explicit enablement
   all pass. A skipped job means **not executed**.
6. For actual coding and repair, consume the existing installed writer's
   Scheduler and provider receipts and its independent exact-head CI/QA
   evidence. The separate scoped publication grant remains mandatory; an
   Actions success or a chat-agent summary cannot publish or merge code.

## Verified and unverified boundaries

- **Implemented:** Same entry grammar for four calling agents; live owner/PR
  readback and existing canonical request parser reuse; changed-head and
  owner-comment edit refusal; focused negative controls.
- **Not implemented here:** installation/activation of a protected runner,
  owner secrets or credentials, production model invocation, a Muse or Instinct
  execution-provider adapter, independent hosted CI/QA, automatic PR creation,
  and live deployment. Do not silently substitute Claude for an unsupported
  requested provider.
- **No separate stack:** This entry has no persistent journal, Scheduler,
  approval authority, GitHub publishing token, or worker implementation.

## Rollback

Revert `ckr6_chat_writer_entry.py`, its focused tests and this document.
This leaves all existing CKR6, GitHub Actions, Scheduler, model workers, and
publisher behavior unchanged. No migration or credential rotation is needed.
