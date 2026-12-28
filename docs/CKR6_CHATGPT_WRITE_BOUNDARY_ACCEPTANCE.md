# CKR6 ChatGPT write-path hardening — operational acceptance (issue #2425)

This patch adds a **read-only evidence probe**, not a new lesson selector, API
proxy, GitHub publisher, or alternate Scheduler. No repository-only module can
intercept the direct ChatGPT GitHub OAuth connector. A successful unit test
must never be reported as real connector enforcement.

## Owner/admin tasks (outside any Git push)

1. Inventory actual GitHub App/OAuth installation and identities with
   repository Contents/write or branch/ref/update rights. Restrict the
   ordinary ChatGPT connector to read-only repository access; if permissions
   cannot be narrowed per repository, disconnect the write-capable connection
   for `Blummer92/agent-os` and provide a read-only research credential.
2. Keep CKR6 issue-comment ingress owner-authenticated without giving that
   actor source-branch publication authority. Do not confuse ChatGPT plugin
   "Ask before writes" with server-side OAuth/App permission separation.
3. Restrict managed coding branch refs using a reviewed GitHub ruleset;
   distinguish and allow only the separately authorized human recovery path
   and the protected publisher App. DO NOT blindly apply an all-branches rule;
   audit bypass actors and existing Actions first.
4. Deploy the already implemented `agent-os-ckr6-protected` environment,
   protected runner, durable Scheduler store, actual provider bindings and
   independent `ckr6_scoped_publisher` with its own write-only credential.
   Existing `CKR6_PROTECTED_ACTIONS_HOST.md` is the authoritative runbook.
5. In an owner-approved disposable QA branch/repository, demonstrate:
   (a) direct ChatGPT write is denied before a Git object/ref changes;
   (b) missing/insufficient/revoked CKR6 produces zero Scheduler claims;
   (c) a fully verified `sufficient` or complete-assessment `not-needed`
   reaches one approved protected task; and (d) that task publishes only
   after an independent owner grant and atomic ref fence.
6. Use the existing attempt-bound failed-repair re-entry; the test must
   reject reuse of an earlier attempt's admission.

## Read-only quick audit

`python scripts/agent_os_ckr6_write_boundary_audit.py`

Requires `gh auth login` and repository read access. Exit 1 even if visible
rulesets and review settings are present: GitHub API readback does **not**
establish that the external ChatGPT token is read-only or that a live
protected-host canary has run. Exit 2 on API/permission errors. The output
contains no tokens or permission claims based on local assertions.

## Rollback

Remove this read-only script and its tests if they become obsolete. Production
rollback is an **administrator action** reverting only the explicit connector
App grants/ruleset/runner changes after confirming controlled branch safety.
The code patch itself neither provisions nor changes any production settings.
