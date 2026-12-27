# Reuse the existing CKR6 GitHub route for ChatGPT agent-native relevance

**Stage:** Source and contract implementation on Draft PR #4491. **Default OFF; not production-qualified.**  
**Transport:** The existing `.github/workflows/agent-os-ckr6.yml` `issue_comment` workflow.  
**No new model service, Scheduler, Notion reader, public lesson publisher or GitHub workflow.**

## What works now, and what is new

CKR6 already accepts personally owner-authored `/agent-os ckr6 { ... }`
comments, runs its canonical source reader, posts a bounded public result, and
(optionally) delivers selected guidance to an owner-approved **private GitHub inbox**.
That existing request/result pipeline is not replaced.

This extension adds a second, optional **advisory** round trip:

1. On the same owner `issue-start` comment in an **open Draft PR Conversation**, the existing `execute` job may reuse its existing Notion read route and already-minted private-inbox GitHub App token. It obtains at most five neutral CKR2 previews *before* lexical selection.
2. It writes the full candidate packet, including `use_when`, `avoid_when` and source revisions, to the **same owner-approved private inbox**, at the create-only path `ckr6/v1/native/issues/<PR>/requests/<comment-id>.json`. A private repository visibility check is mandatory. Nothing containing private guidance is stored in a public Actions artifact or public PR comment.
3. The existing public CKR6 thread receives a separate `<!-- agent-os-ckr2-native-packet:v1 -->` marker, naming the request, exact head, packet ID, task digest, count and whether eligible lessons were left out of the five previews (`coverage_truncated`). It does **not** contain candidate text, private repo credentials or a receiving-session claim.
4. In ChatGPT, the receiving agent uses the **existing GitHub connector** (only if it has access to that owner-approved private repo) to read the exact private packet, evaluate its candidates using its own current model, and post a top-level owner-authored reply to the same PR thread:

   ```text
   /agent-os ckr2-assess {"request_comment_id":<original-comment-id>,"assessment":{"schema":"agent-os/lesson-assessment/v1","packet_id":"<exact packet ID>","task_digest":"<exact task digest>","assessments":[{"lesson_id":"LL-10","source_revision":"<source revision>","decision":"relevant","task_evidence_refs":["task_reference"],"lesson_evidence_refs":["use_when[0]"],"reason_code":"task-condition-matches"}]}}
   ```

   Include **exactly one assessment for every preview**, including `not_relevant` or `uncertain` items. The example is a shape illustration; replace every placeholder from the actual packet and never invent a lesson ID or revision. Do not paste private lesson prose into the public comment.
5. The **same default-branch CKR6 workflow** runs its opt-in `native-assessment` job for that command. It independently re-fetches the original owner CKR6 comment and the PR's current head, repeats the canonical Notion read, recomputes the packet and verifies every assessment through the existing CKR2 verifier and selector. Its bounded public `<!-- agent-os-ckr2-native-assessment:v1 -->` result contains only selected IDs, the status and exact provenance—not private content.
   **One reply per packet.** The first owner reply that names a request spends that request's packet, whatever becomes of it; a different reply is refused with `native-assessment-already-submitted`. An unreadable reply spends it too. When a reply is judged and refused, the job also posts a content-free `<!-- agent-os-ckr2-native-refusal:v1 -->` record, so deleting the reply does not reopen the packet. After an outage before any verdict, the *same* reply may be verified again. To try again with a new judgment, post a new `/agent-os ckr6` request.
6. **No coding/admission is authorized by this exchange.** The existing CKR6 producer, prewrite gates, owner authorization, Scheduler claim and protected host remain separate. A GitHub owner-authored comment is not a cryptographically authenticated ChatGPT provider/session receive receipt, so the result explicitly returns `receiving_session_verified=false` and `ckr6_admission_proven=false`. A live receiving-agent binding must independently prove those facts.

## Activation and privacy boundary

Two **independent** owner-configured repository variables are required:
`AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED=enabled` (existing)
and `AGENT_OS_CKR2_NATIVE_EXCHANGE_ENABLED=enabled` (new, **default absent/off**).

The **existing** private inbox GitHub App installation, private repository identity and
`NOTION_TOKEN`/data-source settings must already be correctly configured.
The new exchange creates no token or new credential. It never enables the
existing private publisher when that owner-controlled setting is off.

**Privacy approval:** The new private record contains up to five *candidate*
guidance previews, potentially broader than the CKR6 *selected* guidance the
private inbox previously stored. The owner must review and explicitly approve
that content scope and receiving connector access before enabling the second
flag. Do not enable this on behalf of the owner.

The `issue_comment` workflow runs the version present on GitHub's
**default branch**, not a Draft PR branch. Hence a passing Draft CI test
does not prove the opt-in event will run live. Do not merge this PR solely
to activate the feature. Production rollout requires separate security,
source/privacy, host receipt and CKR6 admission review.

## Recovering an interrupted prepare

If the private record was written but the public pointer was not, run the same
prepare again. GitHub accepts the repeated write only when it names the current
file content, and it names the bytes this run would store, so the write can
succeed only on an identical record. If the lessons changed in between, prepare
refuses and the stored record stays as it was. An existing pointer is not
posted twice, and a packet that already had a reply is not reopened.

## Four-agent support

The neutral packet, one-use in-process host contract, and verifier accept
`chatgpt`, `claude`, `muse` and `instinct`.
**This specific GitHub-owner-comment exchange binds only `chatgpt`.**
The GitHub owner account is the transport actor, not proof of which model
submitted a comment. Do not route Claude/Muse/Instinct through that label or
claim a real adapter for them. Their supported authenticated receiving
surfaces must use the same verifier and separately verified host bindings.

## QA and rollback

- The current `agent-os-ckr6` command remains unchanged: no new operation
  keys, results or authorization flags are inserted into its canonical schema.
- Hermetic tests verify exact PR SHA, original owner comment identity,
  private-only packet transport, stale source revision refusal, malformed
  response refusal and non-authorizing public result.
- The Draft contract CI runs those tests along with existing CKR2 and LikeC4
  validation. A separate targeted mutation campaign remains required.
- Roll back by leaving/removing `AGENT_OS_CKR2_NATIVE_EXCHANGE_ENABLED`.
  The original CKR6 request/postback, private selected guidance, prewrite,
  protected host and Scheduler do not depend on this flag.
