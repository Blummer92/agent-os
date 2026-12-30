# Finite GitHub CKR6 Bridge (#2851)

Issue #2851 adds the separately authorized GitHub-hosted Actions ingress in `.github/workflows/agent-os-ckr6.yml`. The comment form is `/agent-os ckr6 <json-object>`; `ckr6_github_bridge.py` strictly validates the bounded issue-start or failed-repair envelope, then delegates materiality to the existing CKR6 `plan_lesson_preflight` owner. A not-needed request reaches zero Lessons Learned provider reads. Only a request the existing CKR6 plan marks retrieval-required enters the step that exposes the existing `NOTION_TOKEN` and the live-verified repository variable `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID`. The bridge never guesses that source identity, never routes through GCE, and publishes only bounded sanitized CKR6 result evidence. It creates no merge, closure, GitHub-write, Notion-write, or execution authority.

## Read-only CKR11 diagnostic artifact (observability only)

The existing bridge already emits `retrieval_reason_code`,
`incomplete_reason_code`, and finite retrieval counters to an Actions step
summary. That summary was unavailable via the GitHub connector during the
2026-11-15 PR #3988 failure; the run 43736204557 artifact carried only
`result.json`, whose trusted fields correctly reported `insufficient` and
`capability-unavailable` but not the underlying provider failure.

The execute phase now additionally writes a `retrieval-diagnostics.json`
file alongside `result.json`. The existing upload-artifact step uploads both.
The optional diagnostics file contains only allowlisted finite reason codes
and bounded integer counters. It contains no provider rows, credentials,
query filters, cursors, source metadata, or selected lesson identities.
Unknown fields, unrecognized reasons and malformed counters are refused.
Writing diagnostics happens after the existing result and any artifact-write
failure is ignored, so diagnosis can never admit a blocked mutation, change
the trusted result schema, or make a result more authoritative.

An absent diagnostics file means no valid diagnostic artifact was recorded;
it is not evidence of a successful Notion read. The existing result remains
the sole admission and result-comment source of truth. No Notion API method,
read limit, workflow permission, owner approval, or gate rule is modified.

The initial failure of run 43736204557 cannot be retroactively diagnosed
from its result.json alone. A subsequent independently authorized read
must supply this optional file to identify the specific CKR11 failure.

## Result postback (#2851 result-consumption seam)

The step summary and artifact are not readable through the ChatGPT host's GitHub
MCP surface, so the workflow posts the bounded CKR6 result back to the
originating issue as a machine-readable comment. The comment form is the marker
`<!-- agent-os-ckr6-result:v1 -->` followed by one line of canonical compact JSON
(`ckr6_github_bridge.serialize_ckr6_result_comment`); it never starts with
`/agent-os ckr6` and therefore cannot retrigger the ingress. The payload carries
the existing bounded result fields plus the issue-start `handoff_projection`
(the host's consumable context-packet unit) and the requesting comment id for
correlation. When `result.json` is absent, an explicit `manual-review` fallback
is posted instead of silence. The `execute` job holds `issues: write` for this
single postback; no other GitHub write is performed and no authority is created.

Transport failures are diagnosable. On 2026-11-13 the first post-merge
PR-conversation postback (run 43340181423) and the failure reporter both
failed with a bare `HTTP Error 403: Forbidden`; the transports had discarded
the response detail, so the refusal could not be attributed. Both postback
paths now raise with a bounded, sanitized diagnostic - HTTP status, the
GitHub `message` field, and the `X-Accepted-GitHub-Permissions` /
`X-GitHub-Request-Id` headers - and the bridge's dedupe lookup logs the same
form when it fails. The token, request headers, and unbounded response
bodies are never logged.

## Result consumption binding (R07, hardened by P1)

`parse_ckr6_result_comment` is a pure syntax check by design: it proves
neither who wrote a comment nor which request it answers. Hosts must consume
through `ckr6_github_bridge.consume_ckr6_result_comment` (one comment) or
`select_ckr6_result_comment` (a bounded list), passing the GitHub
issue-comment **record** (`id`, `user`, `created_at`, `updated_at`,
`issue_url`/`html_url`, optional `performed_via_github_app`) -- never a bare
body -- plus
the exact pending request identity (`expected_request_comment_id`,
`expected_request_created_at`, issue, repository) and the **required**
`expected_operation`. Both fail closed with `ValueError`.

Producer provenance. A result is trusted only if the GitHub record shows the
`github-actions[bot]` account (numeric id 41898282, type `Bot` when present,
app slug `github-actions` when present), a location equal to the pending
request's repository/issue (and the comment's own id), a creation time and id
after the request, and a present `updated_at` equal to `created_at` (an
absent value cannot prove the record is unedited and fails closed like an
edit). This consumer is the single owner of producer-record unedited proof;
the mutation gate and other consumers do not re-implement it. `select_` discards untrusted or
unparsable candidates *before* the exactly-one/ambiguity check, so a forged
comment can neither satisfy a request nor force an ambiguity. Producer claims
inside the body are never used. **Limitation:** this proves the comment was
posted by the GitHub Actions bot account, not which workflow or job posted it;
any other workflow with `issues: write` in this repository posts under the same
identity, and the result carries no run identifier. `author_association` is
`NONE` for the bot and is not used.

Schema and admission. The payload may use only `RESULT_FIELDS` plus the
separately added `request_comment_id`; the operation must be a supported
`OPERATIONS` value equal to the expected one; all five authority flags must be
explicitly `false`. issue-start admission must equal the contract in
`ISSUE_START_LESSON_PREFLIGHT.md` (`not-needed`, `sufficient`,
`unavailable-safe-fallback` admit; `insufficient`/`manual-review` do not) and
must not claim mutation admission. For failed repairs, the canonical status
and retry outcome must match exactly: `sufficient -> consumed`,
`not-needed -> not-material`, and `insufficient`/`manual-review`/
`unavailable-safe-fallback -> unavailable-or-failed`. Only the first two
pairs can admit retry mutation; a blocked early `manual-review` with no
retry outcome remains valid STOP evidence when bound to the exact attempt.
A failed-repair search that completes and finds no applicable lesson is a
verified no-match (`not-needed -> not-material`, disposition
`no-relevant-lesson`, basis `independent-assessment-complete`) and admits
the retry boundary whatever the caller declared (#2142); unavailable,
incomplete or failed retrieval and unsatisfied explicit lesson/library
requirements still block as `unavailable-or-failed`.
Failed-repair results must not claim first-hypothesis admission. A valid
blocked result is returned as STOP evidence. The bounded
`unknown`/`ckr6-result-unavailable` infrastructure fallback is STOP evidence
for issue-start, but is **rejected** for failed-repair consumption because
it has no `attempt_id` and cannot bind to the current failed attempt.
`ckr6_result_admits_boundary(payload)` turns a consumed payload into the
execution-order decision. It grants no repository write, merge, or closure
authority.

Failed-repair results additionally carry `attempt_id` -- the exact failed
attempt they were produced for -- through the bounded result projection
(`RESULT_FIELDS` + `execute_envelope`). A failed-repair result is
consumable only against that same attempt: a result recorded for an
earlier attempt, a result with no `attempt_id`, or a consumption call
with no `expected_attempt_id` is rejected. Results produced before this
projection carry no `attempt_id` and are therefore unusable for
failed-repair consumption (fail-closed, by design). Serializer/parser
compatibility is preserved: old comments without `attempt_id` still
parse, and results without it still serialize. The MCP-side attempt
binding in `admit_agent_os_failed_repair` (#3772) is separate and
unchanged: it binds the activation result at admission time, while this
binding covers the GitHub-ingress result comment the host reads.

A consumed result is evidence for the host's governed decision, never a
grant: the host must still call the consumer and enforce the issue-start and failed-repair
boundaries in #2425 itself. No host invocation of this consumer is
proven by the repository tests; live host consumption remains owned by
#2425/#3559.

## When no lesson applies

For issue start, a complete lesson search that finds nothing applicable returns
`not-needed` with `no-applicable-lesson-after-complete-snapshot` and admits, also
when the request set `specialized_knowledge_required` to `true`. Work continues
without a reworded resubmission. A failed or partial read, an unreadable row, an
explicitly referenced lesson or required library that the search does not
satisfy, and `manual-review` still block. Failed-repair admission is unchanged.
The protected model gateway and the fulfillment lookup apply the same rule.

## PR Conversation comments

A top-level PR Conversation comment arrives as an `issue_comment` event
whose issue record carries a `pull_request` mapping; the event issue
number is the PR number. `envelope_from_event` admits it with every
existing control intact (exact repository, owner actor `Blummer92`,
`/agent-os ckr6 ` prefix, at most 16 KiB, one canonical JSON envelope,
envelope repository/target matching the event) and records
`target_kind: "pr"` on the envelope (`"issue"` for ordinary issues).
A non-mapping `pull_request` value is a malformed event and keeps the
old rejection (`envelope-rejected:pull-request-comment`). Inline PR
review comments never reach this ingress: they arrive as
`pull_request_review_comment` events, not `issue_comment` events, so the
workflow trigger excludes them before any bridge code runs.

Result location is kind-exact. The REST `issue_url` stays
`https://api.github.com/repos/{repo}/issues/{N}` for both kinds, while
the HTML location is `https://github.com/{repo}/issues/{N}#issuecomment-{id}`
for issues and `https://github.com/{repo}/pull/{N}#issuecomment-{id}` for
PRs. `consume_ckr6_result_comment` and `select_ckr6_result_comment` take
`expected_target_kind` (`"issue"` by default, `"pr"` for a PR target)
and refuse any cross-target location. The MCP wrapper
(`consume_agent_os_ckr6_result_tool`) stays issue-target-only; the
connector route validates through these bridge functions instead. The
failure-postback reporter (`scripts/ckr6_failure_postback.py`) admits PR
events the same way; its postback target
(`/repos/{repo}/issues/{n}/comments`) is the same endpoint for both kinds.

Deployment boundary: PR #3951 updates the workflow source to admit owner-authored
`issue_comment` commands on ordinary issues and top-level PR Conversation
comments, preserving the exact actor and command-prefix checks. The bridge
independently verifies the repository, target, and canonical request envelope.
GitHub Actions `issue_comment` workflows use the default branch, so this
source change does **not** establish live PR-comment triggering until both
the workflow and bridge are merged onto `main`. Local and Draft CI tests
are not live canary evidence. No live canary has been posted here.

## Connector-only host recipe (GitHub connector, no MCP app required)

The host needs no custom ChatGPT MCP app, secure tunnel, or second MCP
server for this route. The existing GitHub connector writes one
top-level PR Conversation comment and reads the result back:

1. Prepare the exact CKR6 envelope (`issue-start` or `failed-repair`
   with its `attempt_id`) for the target PR number and repository
   `Blummer92/agent-os`, as `/agent-os ckr6 <canonical JSON>`.
2. Post it once as a top-level PR Conversation comment. Do not repost
   on a missing result; a duplicate command is a second request.
3. Read back the posted comment independently (fresh GitHub GET) and
   record its comment id and `created_at`. Never trust a pasted id.
4. Poll the PR's issue-comment records (bounded: 12 polls at least 30 s
   apart, 6-minute deadline) for a comment carrying the
   `<!-- agent-os-ckr6-result:v1 -->` marker with the same
   `request_comment_id`.
5. Fetch the canonical result record and validate it with
   `select_ckr6_result_comment` / `consume_ckr6_result_comment`
   (`expected_target_kind="pr"`, exact request id/time, expected
   operation, and for failed-repair the exact `attempt_id`).
6. Admit only on `ckr6_result_admits_boundary(payload)`; any blocked,
   missing, ambiguous, or timed-out result is a STOP — resume the
   original mission only on an explicit admit, never on a pasted body.

This ChatGPT route is a separate host outside #4190 and is unchanged:
CKR6 runs there when that host posts the command and honors the result.
The `chatgpt-ckr6-opt-in` MCP profile belongs to that host. Enforcement
for the Coder host is the production policy below.

### Coder task startup (production policy)

Decision: for the Coder host, CKR6 is an enforced production policy with
an explicit kill-switch, not an optional helper. It is composed only by
`ckr6_production.factory.build_production_ckr6_service()` and documented in
`docs/CKR6_PRODUCTION.md`. It stays `off` unless the production config sets
`"enabled": true`.

- `TrustedCoderHost.start_task` runs `observe_task_start` exactly once per
  task, in the trusted host, before any edit or worker is allowed (`edit`
  and `spawn_worker` raise `TaskNotStarted` until then).
- All four GitHub calls (fresh issue read, one owner comment, independent
  comment readback, bounded comment pages) use the single production
  `GitHubRestTransport`; the request is claimed in the durable
  `FileTaskRequestJournal` first, so a task never posts a duplicate
  command and an uncertain write is never retried or expired into a new
  one (crash recovery only adopts an existing trusted request).
- The linked issue comes only from `TrustedTaskMetadata`, never from task
  prose; only host-approved public task signals are sent, never lesson text.
- In `enforce` mode every model call additionally goes through the
  guidance-enforcing `ModelGateway`. The fulfillment verifier is not wired
  to a protected CI launcher; the runtime does not decide landing.
- The kill-switch mode file returns the system to `observe` (task start
  only observes; the gateway refuses) or `off` without a code deploy.

A consumed observation is still not a confirmed no-match, verified
guidance, or fulfillment by itself. The gateway verifies guidance;
independent fulfillment still needs a protected launcher and authenticated producer evidence.

### Named CKR6 relevance hint

For a task genuinely about the CKR6 mutation boundary, send
`CKR6 mutation boundary` as **one** item in `capability_keywords`.
For example: `"capability_keywords": ["CKR6 mutation boundary"]`.
Case and surrounding whitespace are normalized. Separate tags such as
`ckr6` and `mutation-boundary` are not joined and do not enable this
named matcher. The same words in `task_reference` also do not enable it.

The phrase only asks for that matcher. Its words never satisfy a lesson's
applicability case, so also
send a `capability_keywords` item that describes the defect. A lesson with
applicability cases, including one the named matcher picks, is delivered only if
some other hint satisfies them. A request whose only hint is this phrase can end
`insufficient`, which does not admit a task that requires a lesson. Stop there and
send a hint that describes the work.

This hint requests a relevance check; it does not force a lesson ID or
grant authority. The named matcher still requires the distinctive words
`ckr6` and `mutation` in the lesson-owned title or guidance, and existing
eligibility, provenance, and result-consumption checks still apply.
For an owner-bound PR canary, use a fresh disposable Draft, bind the
request to its exact full head SHA, and have the repository owner post
the request personally. A bot-authored comment is not a substitute.

## Infrastructure-failure postback (#3691)

The postback above lives in the `execute` job, so it cannot report a failure
that prevents that job from running: when `classify` fails during checkout,
Python setup, or the runtime `pip install` (live proof: run 39665727697,
where the then-missing `agent-os-navigation-registry` distribution failed
classification), `execute` is skipped by `needs: classify`, and the
postback's own module is part of the install that failed. The workflow's
`report-failure` job covers exactly that boundary. It runs only when the
`classify` or `execute` job result is `failure` (a skipped classify —
noncommand or unauthorized actor — stays silent), holds job-scoped
`issues: write`, and runs `scripts/ckr6_failure_postback.py`: a
standard-library-only reporter that installs nothing, revalidates the event
repository/issue/actor/command prefix, and posts the same bounded fallback
result (`status: manual-review`, `reason_codes: [ckr6-result-unavailable]`,
all authority flags false) under the same `agent-os-ckr6-result:v1` marker,
correlated and deduplicated by `request_comment_id`. It adds no CKR6
decision, scheduler, or second writer — it is the same single postback,
reachable when the runtime is not.

## Failed-repair diagnostic postback (#2851)

The existing failed-repair CKR6 activation produces two independent, finite
diagnostics: `retry_reentry_outcome` and `lesson_disposition`. The GitHub
bridge passes both values through unchanged into its bounded result-comment
allowlist, alongside `status`, `reason_codes`, and `mutation_admissible`.
The result serializer and parser preserve them verbatim; no new CKR6
classifier, lesson reader, operation, or authority is introduced.

These diagnostics explain whether the current attempt's lesson re-entry was
consumed, not material, or unavailable/failed, and preserve the canonical
lesson disposition separately from the host-facing status. They do not grant
GitHub writes, execution, merge, issue closure, or a repair retry. Blocked
outcomes continue to carry the canonical `mutation_admissible=false`.
Issue-start and learning-loop receipts are unchanged.

## Host attribution trailer and rejection receipts (#2851)

Some GitHub write hosts append an attribution footer to every comment they
author (observed: Claude Code cloud sessions append
`\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_`). Before this
repair the envelope parser rejected that trailing text, the `classify` job
failed, the `execute` job (which holds the postback) was skipped, and the host
received **no** result comment (run 37785572464). The parser now decodes exactly
one JSON object and tolerates only that exact trailer
(`ATTRIBUTION_TRAILER`); any other trailing text, second object or prose still
fails closed.

A request the ingress cannot admit is no longer silent. `classify` and `execute`
convert envelope errors into a bounded `status: rejected` result with one finite
`envelope-rejected:<code>` reason (`rejection_reason`), zero Notion reads,
`substantial_hypothesis_admissible=false`, and every authority flag false. The
existing always-run postback returns it to the originating issue. The receipt
never echoes request text. The workflow job gate still admits owner comments
only, so other actors cannot cause receipts. Postback is idempotent per request:
when a result comment for the same `request_comment_id` already exists (bounded
lookup of comments created since the request), a rerun does not post another.
A failed lookup still posts, because a duplicate receipt is preferable to
silence. The infrastructure-failure reporter then also exits non-zero (a missing
or oversized lookup, a non-list response or an absent `created_at` count as a
failed lookup), so the run is red while the requester still receives a receipt.
Exactly-once is not claimed: lookup-then-post is not atomic.

Host-owned remainder: the host route that appends the footer is outside this
repository. Hosts should post machine command comments without appended text;
the repository tolerates only the one documented trailer and never a general
suffix.

## Activation completeness

A merged/callable transport is not evidence that the retrieval-required CKR6 path is usable. Activation evidence for that path must prove the existing live-verified `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID` binding is present and that a finite retrieval-required canary reaches bounded CKR6 result evidence. When the binding is absent or still pending, report `activation incomplete / binding pending`; do not project the retrieval path as usable and do not guess a source identity. This reuses #2854 as the binding owner and adds no second reader, registry, source store, or binding mechanism.

## Learning-loop operations (#3418)

The same ingress connects the existing, previously caller-less learning seams.
No workflow change, Notion write, store or authority is added.

- CKR6 `issue-start` and `failed-repair` results carry `selected_lessons`
  (`lesson_id`, exact `source_revision`, selection reasons), real
  `rejected_candidate_provenance`, and `materiality_source`
  (`caller-asserted-*` or `inferred-*`). The #2780 materiality default is
  unchanged, but an inferred not-needed is labelled as inferred and appears in
  the handoff `known_facts`.
- `lesson-candidate` (zero reads): `{"candidate": <CI/review outcome>}` runs
  `ci_review_learning.normalize_learning_outcome` (materiality/noise gate) ->
  CKR5 `evaluate_coding_failure` (identity/recurrence) -> CKR6
  `project_lesson_to_notion` and returns an authority-false `lesson_proposal`
  with a reviewable #3417 `catalog_entry_draft`. The proposal also carries a
  `publication_review` (`lesson_publication_review`): a write-free comparison
  of the proposed guidance against caller-supplied `existing_lessons`
  (`lesson_id`, exact `source_revision`, title, guidance, optional root cause,
  refs; at most 25) with `existing_set_complete: true` only when the caller's
  bounded, candidate-relevant read-only read was not truncated (it is not "all
  of Notion": one 16 KB ingress request carries roughly 6 (maximum-size entries)
  to 25 (short entries) lessons, about 15 at ~1 KB each, and lessons outside the
  supplied set are not compared). Only guidance equal after NFKC, casefold and
  whitespace normalization (both fields together) yields `duplicate` or
  `update-existing` (with the target Lesson ID
  and exact revision); paraphrases, polarity conflicts, ambiguity and an
  incomplete or unverified existing set are `human-review`; sourceless, rootless
  or generic candidates are `insufficient-evidence`. Everything else is
  `no-lexical-match` with `novelty-not-semantically-verified`: token overlap
  cannot certify novelty (measured: the #3690 continuation entry and LL-82 differ
  in vocabulary yet overlap in meaning), so a human compares meaning before any
  catalog PR merges. Without `existing_lessons` a sufficient candidate's review is
  `human-review`/`existing-set-incomplete` (a sourceless, rootless or generic one is
  `insufficient-evidence` first). It never authorizes publication.
- `lesson-refinement` (receipt barrier, then one known-ID read):
  `{"refinement": {lesson_id, source_revision, receipt_refs, evidence}}`.
  A receipt URL is an identifier, never evidence (H1): before the lesson
  read, EVERY cited receipt comment is fetched by exact comment id through
  the trusted read-only GitHub path (`ckr6_github_reader`), proven
  owner-authored, unedited and exactly located, strictly parsed
  (`parse_receipt_comment`; a malformed body is never repaired), and bound
  through `consume_ckr6_result_comment` to a trusted CKR6 result that
  selected the same `(lesson_id, source_revision)`. One invalid receipt
  voids the whole request; distinct comments with the same receipt key are
  conflicting proof. Only then does the existing read-only route read
  exactly that lesson, refuse a stale revision, run CKR7
  `evaluate_lesson_enrichment`, and return a `revision_proposal` whose
  `catalog_entry_draft` targets the Lesson ID with the bound revision.
  Barrier stops carry finite reason codes (`receipt-read-unavailable`,
  `receipt-read-failed`, `receipt-comment-not-found`,
  `receipt-parse-invalid`, `receipt-author-untrusted`,
  `receipt-location-mismatch`, `receipt-comment-edited`,
  `receipt-result-untrusted`, the `verify_receipt_against_result` codes,
  `receipt-lesson-mismatch`,
  `receipt-disposition-not-refinement-evidence`, `receipt-key-conflict`)
  and report `notion_read_performed` truthfully. The Actions worker binds
  the job's already-present repo-scoped `github.token` to the read-only
  refinement step for these GETs; unbound surfaces stop at
  `manual-review`/`receipt-read-unavailable`. No new credential,
  permission, or write.
- Receipts (`lesson_learning_loop`): `<!-- agent-os-lesson-receipt:v1 -->` +
  canonical JSON. Valid only when the referenced CKR6 result returned that
  exact lesson revision; applied/skipped use finite reasons; duplicates collapse
  by `(result comment, lesson, revision, task)`.
- Metrics (`lesson_learning_metrics`): read-only derivation from these
  comments: results, materiality source, retrievals, rejections, eligibility
  blocks, selections, valid/invalid/duplicate/conflicting receipts,
  selected-without-receipt, candidates, recurrences, refinement proposals and
  signals. Per-lesson eligibility is read from the CKR6 result itself (live
  Notion evidence at selection time), never from a checked-in snapshot. No
  causality is inferred.
  Migration for metrics parsers: the former `accountability` key has no successor field by design. It reported a static CKR12 snapshot keyed by lesson number, not current per-lesson state, and the metrics CLI reads only GitHub result/receipt comments, so it cannot reconstruct authoritative current activation state. All other metrics keys and receipt-count semantics are unchanged.

Live follow-up (2026-10-09, #3418): a malformed `lesson-candidate` or
`lesson-refinement` detail now returns the same bounded `status: rejected`
receipt with a finite `envelope-rejected:<code>` (for example
`refinement-receipt-refs-invalid`) and zero reads, instead of crashing into the
generic `ckr6-result-unavailable` fallback (run 37927552170). Receipt references
may use the anchor-free API form
`https://api.github.com/repos/Blummer92/agent-os/issues/comments/<id>`, because
a host write route was observed rewriting `#issuecomment-` anchors in comment
bodies (comment 6080494403); the `#issuecomment` form remains valid.


## Pre-publication bounded request composer (#3690)

The optional `agent_os_execution_service.ckr6_request_composer` CLI is a
**read-only command composer**, not a GitHub publisher or an authorization gate.
It calls the canonical `ckr6_github_bridge.parse_envelope` before emitting
a command and rejects oversized fields rather than truncating task context.
This would have rejected PR4's 523-character `task_reference` before posting
(the canonical bound is 512 characters).

Example (from a checkout with the execution-service package importable):

```sh
python -m agent_os_execution_service.ckr6_request_composer \
  --input request.json \
  --pr-number 4092 \
  --head-sha 65ec5114839655a0484303713cb9857896dfe029
```

For PR requests, the JSON `issue_number` must equal `--pr-number`, and its
`task_reference` must contain exactly one matching PR reference and one
matching 40-hex head SHA. The target repository and PR reference grammar
must match the canonical GitHub gate. Stdout contains the exact validated
command bytes, with no added newline, **only** after validation. Any failure
emits a finite reason to stderr and exits 2 with no command output. No request is automatically shortened or rewritten.

This tool does not independently authenticate the GitHub comment author,
check the current remote head, establish issue-primary or exact-file route
authority, select lessons, perform Notion reads, post a request, admit
mutations, or authorize Ready/merge. A trusted host must still verify the
canonical GitHub state and follow the existing CKR6 and governance gates.

## Trusted task approval across PR heads (#4254)

A CKR6 host can register one existing task-intake decision after it binds the
task to a PR. `Ckr6AutonomyService.register` admits the proposal only when the
owner's current record authorizes exactly that scope, checks it against the
live PR, and passes authenticated bytes to the protected active-record
publisher. It does not approve the task, post a command, or expose a signing
operation to a worker.

A trusted evaluator takes repository, PR number and full head SHA as a wake-up
only. `bind_current_task_head` reads the active record out-of-band and verifies
its HMAC with the dedicated deployment key. The record is bounded to one task,
decision, repository, issue body digest, PR, branch, base SHA, first approved branch head, exact file set and
an expiry of at most seven days. The current issue must still have its complete
canonical criterion set. Changed files are read for the exact base/head pair,
including both sides of renames. The evaluator rereads the issue, PR and
approval after checking scope. Head B gets a new binding with the same
approval ID but a different head SHA; the binding for A does not apply to B.
A replacement branch tip which does not descend from the original approved
head is out of scope. Hosted rollout must also prohibit rewinds of the live
branch (or verify progression against a trusted last-accepted head).

The dedicated key is for trusted intake and the protected evaluator only.
Never expose it or a writeable approval store to PR checkout code, a worker,
or event inputs. HMAC detects record tampering; it does not establish revocation
or protect against a compromised holder of the key. The storage adapter must
atomically check the current intake decision when publishing, write once or
confirm identical bytes, and refuse to restore revoked records. The resolver
must read current state, including revocation, without cache fallback.
Use the returned binding only as exact-head producer input. It is not a
materiality verdict, permission to mutate, or proof for the aggregate.

This slice adds no workflow trigger, credential provisioning, store deployment,
status publisher or change to the manual bridge. Rollout requires configuring the
trusted intake/publisher and reader, integrating the producer and independent
aggregate consumer, and proving both heads in an approved hosted test. To
revert this slice, remove the hook and verifier or revert the commit; the
existing comment path and branch protection are unchanged.


### Public selected-lesson guidance (default off)

The existing CKR6 selected-row read can populate the public card with the original
**What to do next time** and **Guardrail** for a selected lesson. No separate
coding worker is required. Only a verified selected row with a usable Notion URL
is eligible. Each field must be at most 512 UTF-8 bytes; oversized fields are
omitted rather than quoted in part. Text is rendered literally. The card never
claims that the lesson was followed.

Leave the repository variable `AGENT_OS_CKR6_PUBLIC_GUIDANCE_DIGESTS` unset until
the protected result reader is qualified for v9 alongside existing v8 match-basis validation. Once authorized, use a
space-separated list of exact `guidance_sha256` values from trusted CKR6
selection evidence, reviewing both normalized fields for public disclosure
before adding a digest. The digest binds lesson ID, revision, and both fields;
a changed revision or content requires fresh approval. Remove the digest to
stop new disclosure; previously posted public comments are not revoked. Both
producer and postback check approval. This feature adds no authority and does
not change the machine selection payload or the bytes of historical v4–v6 cards.


### Coder lesson-application evidence (read-only)

The v9 card now includes a **Coder handoff** and a bounded explanation of the
proof needed before a selected lesson may be called applied. Reuse the already
protected `ckr6_scheduler_dispatch.run_verified_head_coding_stage` (or the
admitted manual route) to resolve selected revisions and bind their exact
recommendation and guardrail to the coding launch. A verified prompt is
**launch-bound**, not proof of provider receipt. Do not supply private guidance
to the public card unless the separately approved digest allowlist permits it.

The new `ckr6_application_review.review_lesson_application` is a **pure,
non-authorizing join** for independently acquired inputs, not a runner, producer
reader, scheduler callback or GitHub publisher. It compares the canonical CKR6
selection hash, selected lesson revisions/digests, durable launch binding,
provider-received context (when independently observed), exact coding-worker
request/result and changed-file scope, existing `agent-os-lesson-receipt:v1`
contents, and a `LessonCheck` from the existing protected fulfillment policy.
Only explicit, exact-head evidence is accepted. A use receipt is **a claim**;
its mere body is not trusted GitHub author/location proof. The existing
`lesson_learning_loop.verify_receipt_evidence` is responsible for independent
record readback where a trusted host has that port.

An application review does not prove that the lesson **caused** a change, and
its dataclass inputs are not authenticated by construction. Trusted callers
must use their existing protected readers, never PR-provided payloads. In
particular, the current `ckr6_fulfillment_ci` has no authenticated
job-to-artifact producer reader, so it fails closed on selected-lesson proof;
no successful synthetic test or ordinary passing CI may be promoted into an
actual independent guardrail QA verdict. The card says `Application status:
Not verified` until real delivery and proof are available. This change makes
no public disclosure, provider invocation, policy change or authorization.

### Challenges on the ChatGPT GitHub route

A `/agent-os ckr2-assess` reply may attach a `challenge` to any previewed
lesson, including one it judges `not_relevant`. The public result records each
one under `lesson_challenges`: lesson ID, source revision, reason code,
alternative lesson ID, up to two same-repository issue/PR references,
`canonical_refs_omitted` and `review_required: true`. Only issue/PR
references are republished; `canonical_refs_omitted: true` marks that other
canonical references (for example a commit or file link) or references past
the two-reference cap were withheld, so an empty list is never mistaken for
no evidence. Publication is confirmed by reading the posted comment back and
matching its exact body, thread and bot author; a mismatch is reported as
unverified and the stored verdict still spends the packet. A verdict posted
by an older version without `lesson_challenges` likewise keeps its
already-submitted classification. The concern and proposed wording are not
republished; they stay in the reply comment named by
`assessment_comment_id`. A record is a
request for review and changes no lesson. Lessons outside the five-lesson
preview cannot be challenged. The route runs only when the repository variables
`AGENT_OS_CKR2_NATIVE_EXCHANGE_ENABLED` and
`AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED` are both `enabled`.
