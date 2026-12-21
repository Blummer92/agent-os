# Independent-QA status publisher (F-01 slice 1, report-only)

The protected host projects the signed QA-v2 verdict
(`AuthenticatedQAOutcomeReader`) onto the exact PR head as the commit
status context `agent-os/independent-qa-v2`:

```text
python -m agent_os_execution_service.ckr6_production.autonomous_cli \
  qa-publish-status --pr N [--dry-run]
```

**Report-only guarantee:** the ruleset does not require this context, so
publishing changes no merge behavior. Statuses are advisory evidence until
the enforcement slice (separate owner ruleset action, below) lands.

Decision table (fail-closed; no candidate-controlled input):

| Host state | Status |
|---|---|
| signed `pass`, assignment/PR/head match, live head rechecked | `success` |
| signed `fail` | `failure` |
| absent/refused/stale/cancelled/revoked evidence | `failure` |
| verdict bound to another assignment/PR/head | `failure` |
| no host assignment for the PR (D3: all PRs first) | `pending` |
| reader/assignment port error | `error` |
| head moved before post / live head unavailable | nothing posted |

Reposting the identical verdict is a no-op. A conflicting verdict for the
same head posts an explicit conflict `failure` — a stale `success` never
survives a contradiction and never flips silently. An unknown POST outcome
is reconciled by readback, never blind-retried. The residual race (head
moves inside the POST window) is bounded by per-SHA statuses: the new head
stays statusless.

## Owner action: dedicated GitHub App (D6)

Required before the context may be ruleset-bound; a PAT is acceptable only
while report-only. Zachary creates the App (agents never create Apps or
handle the key):

1. GitHub → Settings → Developer settings → GitHub Apps → New GitHub App.
   Name e.g. `agent-os-independent-qa`; homepage the repo URL; webhook
   **inactive** (no webhook URL/secret).
2. Repository permissions: **Commit statuses: Read and write** only.
   Everything else: No access. (Read access to metadata is automatic.)
3. "Only on this account"; create, then install on `Blummer92/agent-os`
   only.
4. Generate a private key; store it on the protected host only (0600),
   never in the repo. The host mints short-lived installation tokens and
   injects one as `AGENT_OS_QA_STATUS_TOKEN` (distinct from `GITHUB_TOKEN`
   and `AGENT_OS_CKR6_STATUS_TOKEN`; the CLI refuses shared tokens).
5. Record the App's bot login (`<slug>[bot]`), bot user id, slug, and
   integration id into `QA_APP_PUBLISHER` in
   `scripts/agent_os_required_check/__init__.py` (owner fill-in PR).

## Canary hosted proof (before any enforcement)

On a disposable canary PR, with the App token on the host:

1. No assignment → `pending` on exact head.
2. Signed pass → `success`; signed fail → `failure`; absent evidence with
   assignment → `failure`.
3. Push a new commit → new head has **no** QA status; old head keeps its.
4. Draft → Ready transition shows no stale success from a Draft head.
5. A candidate workflow posting `agent-os/independent-qa-v2` success does
   not satisfy `select_trusted_status` (integration mismatch) — and, after
   the ruleset step, does not satisfy the required check.
6. Dry-run posts nothing; identical repost is a no-op.

Unit tests are not hosted proof; canary proof is not production proof
(first real PR gated). Report each level as what it is.

## Explicitly NOT in this slice

- Ruleset change requiring `agent-os/independent-qa-v2` (separate owner
  action after canary + App fill-in; never ruleset-first — a required
  context nobody posts is a total merge lockout).
- D1 strict up-to-date and D2 ≥1 approval (ruleset step; D2 first needs
  the approver-identity slice proven hosted).
- D5 CKR6 gate context (not required; revisit after QA context is live).
- Aggregate publisher rebind off candidate code (follow-on slice C2).
- Store replacement (#4427), issuer hosted proof (#4391), autonomous QA
  activation.

## Rollback

Stop invoking the publisher: statuses go stale on old heads, new heads
simply lack the context, merge behavior is unchanged (report-only). Code
revert is an ordinary PR. Once the context is required (future slice),
rollback order is ruleset first, then publisher; lockout recovery is fix
the publisher or remove the context from the ruleset — rehearse that edit
before enforcement.

## Slice 2: App token minter + QA-verdict approver (report-only)

Two Apps, one capability each (E1; permission creep = new App or explicit
re-decision, never a silent permission edit):

| App | Permissions | Used by |
|---|---|---|
| `agent-os-independent-qa` | Commit statuses: Read and write only | `qa-publish-status` |
| `agent-os-qa-approver` | Pull requests: Read and write only | `qa-approve` |

Owner creation checklist (agents never create Apps or handle keys):
webhook **inactive**, "Only on this account", install on
`Blummer92/agent-os` only, generate the private key onto the protected
host only (0600, service-account owned, outside any checkout; one offline
backup under owner control). Never in the repo, chat, or CI secrets.
Report the non-secret App ID / installation ID / slug for the identity
fill-in PR (`QA_APP_PUBLISHER` stays blank until then and trusts nothing).

Host configuration (key files 0600; partial config is refused):

```text
AGENT_OS_QA_APP_ID / _INSTALLATION_ID / _KEY_FILE / _SLUG / _REPOSITORY_ID
AGENT_OS_QA_APPROVER_APP_ID / _INSTALLATION_ID / _KEY_FILE / _SLUG / _REPOSITORY_ID
AGENT_OS_QA_APPROVER_LOGIN   # default derived: <approver slug>[bot]
```

`_REPOSITORY_ID` is the numeric id of `Blummer92/agent-os` and is
required whenever an App is configured, so minted tokens are
downscoped to this repository only. Before the first mint the minter
verifies slug + App ID against GitHub's own `GET /app` record, and
every token response is validated fail-closed (permissions present
and exact, expiry within GitHub's ~1h life, repository selection
exactly this repo).

When the QA App is configured, `qa-publish-status` mints its token
host-side (RS256 JWT ≤10 min → downscoped installation token, cached in
memory only) instead of using the static report-only token. The minter
refuses cross-capability use, a slug belonging to the other App, and a
granted token wider than requested. `qa-approve --pr N [--dry-run]`
approves only on a verified signed QA pass at the exact live head,
withholds on fail/absent/refused/stale/mismatched evidence, dismisses
its own stale approval on contradiction or head move, and names the
approval a machine projection of the signed QA verdict — never
independent human review. Dry-run needs no key and posts nothing.
Minted tokens are refused if shared with the read/CKR6/QA-status
credentials.

Rotation: generate new key → deploy to host → verify minting → revoke
old key. Emergency revocation: delete key + uninstall App; publisher
and approver then fail closed (no statuses, no approvals), which is
safe while report-only and blocks merges once required — rollback order
is ruleset first, then publisher/approver.

Canary (E3 real signed fail) and soak (E5) come before enforcement:
disposable canary PR proving pending → failure (absent) → success +
approval (signed pass) → head-move invalidation → failure + withheld/
dismissed approval (real signed fail) → candidate-forgery refusal →
Draft→Ready → strict-refresh cost, then a report-only soak on real PRs
collecting D3 data. Only after canary green + soak + identity fill-in
does the ruleset step add the QA context (bound to the QA App
integration), D1 strict, and D2 ≥1 approval with dismiss-stale
(E4 last-push approval false), bypass actors still empty.
