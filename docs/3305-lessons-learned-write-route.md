# #3305 — Bounded Lessons Learned write route

GitHub owns governance and execution; Notion owns Lessons Learned working knowledge.
ChatGPT Orchestrator routes explicit requests to GitHub Service Agent. This route
consumes `00_Governance/write-authorization-policy.md`; it creates no authority.
#2283 and CKR6 stay read-only and unchanged.

## Requests and scope

The repository owner may post one unedited command on **any ordinary (non-PR)
issue** in this repository (#3417). The issue's open/closed state is not an
authorization signal: the reviewed catalog entry authorizes content and the owner
comment authorizes the one write. The original #3305-open binding was removed
because closing the implementation issue made the route unreachable.

```text
/agent-os notion-write <reviewed-request-id>
/agent-os notion-write <reviewed-update-request-id> <LL-n> <exact-last-edited-time>
```

`catalog.py` holds immutable, reviewed public request entries keyed by slug.
Each entry is `{target_lesson_id, properties}`:

- **create entry** (`target_lesson_id = None`): the four narrative fields are
  required; reconciliation is by exact title and an existing lesson with
  different content is never overwritten
  (`existing-lesson-requires-reviewed-update-entry`).
- **update entry** (`target_lesson_id = "LL-n"`): any nonempty subset of writable
  fields of that reviewed target. The command must name the same Lesson ID and
  the exact current `last_edited_time`; a stale revision is refused with zero
  writes (`stale-revision-refused`).

New or refined lessons enter **only** through an ordinary reviewed catalog PR by
GitHub Service Agent, or as one new lesson the owner approved on its source PR
(next section); admission, reconciliation, transport and readback need no
executor change. Comment text cannot supply narrative, property names, values,
destinations, API paths, targets or authorization. Catalog payloads are write
proposals, never a replacement canonical lesson store. Review must exclude
private/student/sensitive information; runtime shape checks cannot prove privacy.

| Writable property | Type | Class |
| --- | --- | --- |
| Lesson Learned | title | narrative |
| What Happened | rich_text | narrative |
| What To Do Next Time | rich_text | narrative |
| Guardrail | rich_text | narrative |
| Area | select | descriptive (owner decision D1) |
| Learning Type | select | descriptive (D1) |
| Applies To | multi_select | descriptive (D1) |
| Source Link | url (`https://github.com/Blummer92/agent-os/issues|pull/<n>` only) | descriptive (D1) |

Text values are nonempty and at most 512 characters. Select and multi-select
values must already exist as live options; otherwise the write is refused
(`descriptive-option-not-in-live-schema`) because Notion would otherwise create
an option, which is a schema change. **`Status` and `Surface Before Work?` are
activation fields: no catalog entry may name them and the writer never sends
them** (`protected-activation-field-refused`). Descriptive metadata never
activates a lesson. No ownership, readiness, approval, audit, relation, schema,
sharing, deletion/archive, bulk or scheduled operation is admitted. Existing
`NOTION_TOKEN` and `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID` are reused without
permission changes.

Registered entries: `ckr6-execution-path-2026-10-05` (create; the LL-93 canary
narrative) and `ll-93-descriptive-metadata-2026-10-08` (update of LL-93:
Area=Governance, Learning Type=Mistake, Applies To=Notion, Source Link=#3305).
Executing the latter still requires the owner's per-action command and does not
set Status or Surface Before Work?.

## Consolidated reviewed catalog candidates (#4115, #4117, #3748)

The consolidated #4115 branch retains both source-owned create proposals from
#4115/#4117: `ckr2-selection-reason-caller-basis` and
`ckr6-mutation-identity-executed-code`. It also preserves all four distinct
October 29 registrations from #3748:

- Creates: `ll-new-test-detection-proof-2026-10-29` and
  `ll-new-merge-is-not-acceptance-2026-10-29`.
- Narrative-only updates: `ll-10-single-fault-fixtures-2026-10-29`
  (target LL-10) and `ll-18-metric-integrity-2026-10-29` (target LL-18).

The LL-93 narrative refinement remains excluded pending independent QA.
These registrations are not publication or activation evidence. Before any
future write, recheck the canonical live catalog for duplicates and target
revisions, require a separate owner command, and verify exact Notion readback.
Neither `Status` nor `Surface Before Work?` may be written by these entries.

## Lesson approved on its source PR

A PR that taught something reusable can carry its own lesson, with no catalog PR.
Most PRs have none. Passing QA or merging is never lesson approval.

1. When the PR is ready to merge (open, not Draft, required checks met), describe
   the QA finding and its verified fix in a JSON file and print the proposal:

   ```text
   python -m scripts.agent_os_notion_lessons_write.lesson_approval --pr <n> --finding <file>
   ```

   The file holds `head_sha` (the revision QA tested), `candidate` (the CKR5
   `lesson-candidate` fields), `metadata` (`Area`, `Supporting Cases`, optional
   `Applies To`) and `evidence` (`finding`, `finding_url`, `fix`, `fix_commit`,
   `verification`, `verification_url`). Author `Supporting Cases` as semicolon-separated
   clauses: at least one affirmative task-specific case and an explicit separate
   exclusion beginning `Do not apply` or `Never`. Example:
   `Apply when refactoring ingress parsing across Codespaces routes; Do not apply to unrelated route handlers`.
   Do not bury a veto (`not for`, `do not apply`, `never for`, `excludes`, …)
   inside a positive clause after any punctuation, and do not lead a clause
   with an unrecognized veto form (`Exclude`, `Avoid`, `Not for`, a bullet or
   quote before `Never`): CKR2 parses exclusions only when a recognized form
   starts its own clause, and the writer rejects known unrecognized forms.
   Reviewed legacy entries without an exclusion remain valid; new authoring
   must include one.
   Each positive case must be supported by distinctive task capability hints (not just the
   lesson title, generic QA words, or the issue number); include real negative
   scenarios in the independent qualification. A checked `Surface Before Work?`
   flag only makes a lesson eligible, not automatically applicable or selected.
   CKR5 decides whether the finding is reusable; if not, the command prints
   `No lesson` and there is nothing to post.
   It only reads GitHub. Post its output unchanged as a comment on the PR.
2. The owner posts one of the commands shown in that comment: approve, reject or
   edit. For an edit, run the command again with `--revise <digest>` and post the
   result. The edited text is a new proposal and needs its own approval.
3. After the merge, the owner posts the `/agent-os notion-write pr-lesson-...`
   command shown in the proposal on any ordinary issue. The writer described here
   runs unchanged: owner admission, duplicate scan, permanent create reservation,
   one POST and independent readback.

The digest in each command covers the PR revision, the evidence and the exact
text. Publication is refused, with no write, for `lesson-pr-not-merged`,
`lesson-approval-missing` (none, edited, rejected, withdrawn or not the owner's)
and `lesson-approval-stale` (the merged revision or the proposal changed). The
approval is read again just before the reservation. `Status` and
`Surface Before Work?` stay owner-only, so a published lesson is not yet active.

Other limits that refuse with no page written:

- A text field over 512 characters is `lesson-proposal-invalid` when drafting.
- Over 200 rows in the database, every create is `incomplete-duplicate-scan`.
- A failure after the title reservation leaves that title permanently reserved.
  Read Notion first. If no page exists, the same text cannot be sent again, and
  `--revise` needs an open PR, so the lesson needs a new title on another PR.

A comment is trusted by its GitHub account. An agent signed in as the owner can
post these commands, so agents must never post an approval themselves.

## #3690 continuation consumer lesson candidate (2026-10-30)

The reviewed catalog request `continuation-live-consumer-2026-10-30` records
previously merged continuation repairs (#2175, #2213, #2263, #2494, #3670)
and owner-reported October 30 Cloud Shell test outcomes on main bb43fc08:
109 focused, 12 reconstructed and 30 MCP integration tests passed. The nested
52-test regression execution overlaps the other checks; independent QA did not
reproduce these different-head test runs. These are not exact-PR-head test results.
Native ChatGPT structured-payload consumption, next-dispatch and asynchronous
re-entry remain unverified; current `chatgpt-governance` publication excludes
the continuation tools. Existing #3559 owns any separately authorized host
attachment/allowlist expansion; this lesson does not authorize one.

This is one **create proposal**, not a new Notion lesson until a current owner
command completes with exact Notion readback. The existing writer checks the
exact title for duplicates; semantically similar or retitled lessons require
human reconciliation rather than automatic creation. Do not run the command
until this catalog revision is merged and the owner explicitly invokes it:

```text
/agent-os notion-write continuation-live-consumer-2026-10-30
```

The entry supplies only four narrative fields, Area, Learning Type and the
canonical #3690 Source Link. It deliberately omits `Status`,
`Surface Before Work?` and unverified live multi-select options. Catalog
registration, the command and persistence do not activate CKR6 eligibility.
The current lesson identity/revision must be obtained from live readback
before any follow-up, with independent QA and no duplicate writes.

## Execution and failure behavior

The workflow accepts only created owner comments on ordinary issues, serializes the
destination, and refuses reruns. Admission checks repository/owner identity, the
non-PR issue, default-branch workflow context, command and optional exact Lesson ID
update binding before credentials. Execution rereads the event's own issue and
comment before constructing the Notion client.

The writer reuses the canonical binding verifier and read adapter, checks live
property types and options, and queries at most two exact-title matches (create)
or two `Lesson ID` unique_id matches (update). Duplicate or incomplete results
refuse. Identical content returns `unchanged` with zero writes. An update requires
the bound revision to equal the live revision and a second unchanged read at the
mutation boundary. Create rechecks absence. One separate POST/PATCH is followed immediately by an exact GET
that verifies page, parent, narrative and preservation of other update properties.

There is no retry. An uncertain create without a returned identity remains
`uncertain`; an update can verify its already-known target after an ambiguous
response. Concurrency with external Notion clients is not atomic CAS. Titles that
have been renamed or semantically similar lessons require human reconciliation.
Public evidence contains only bounded status, identifiers and revision.

## Independent live persisted-state verification (reviewed addition)

The owner-authorized `/agent-os notion-write` job performs one governed
Notion create/update and an immediate canonical GET. Offline unit tests
exercise an injected fake client; they do **not** prove a live Notion write.

The existing **single credential-bearing execute step** now also performs a
second, read-only canonical GET through the same trusted adapter boundary.
No second secret-bearing workflow step or separate verification CLI exists.
The verifier requires the same-run writer receipt with `status=persisted`,
strict integer `write_attempts=1`, `readback_verified=true`, and the
admitted catalog request ID. It verifies the exact page, source, Lesson ID,
revision, and every reviewed catalog property. Any drift or read failure
returns `unverified` and fails that job without a write retry.

A successful second read reports `verified-current-state` and
`persisted_state_verified=true`. This is **independent state-consistency
evidence**, not proof that this run caused the mutation: a pre-existing
identical page can satisfy a forged persisted receipt. The verifier explicitly
reports `write_causality_established=false` and never claims a new write
solely from a page GET. An unchanged writer receipt yields `no-new-write`
and `persisted_state_verified=false`, with no extra provider call.

The workflow's public summary shows only bounded status codes and booleans,
not provider data or credentials. Activation fields, write authority,
reviewed catalog, concurrency, permissions, and owner admission are unchanged.
The verifier creates no new Notion write route, does not call create/update,
and never authorizes lesson activation or CKR6 reuse.

A live canary still requires its own reviewed catalog entry, explicit owner
command, hosted workflow evidence and authenticated Notion readback.
CI with an injected fake client cannot establish live persistence.

## Persistence versus CKR6 use

A successful readback proves persistence only. The existing consumer additionally
needs a stable Lesson ID and revision, recognized Status/Area/Learning Type,
valid Applies To values, guidance, `Surface Before Work? = true`, and a canonical
GitHub Source Link for sufficient evidence. Task signals must match the lesson.
Reviewed entries may now supply Area, Learning Type, Applies To and Source Link
(D1); Status and `Surface Before Work?` remain separately governed, per-action
owner decisions outside this writer.

For `persisted` and `unchanged` results the writer also returns
`activation_prerequisites`, derived from the same canonical readback:
`required_fields_present`, `missing_owner_activation` (Status,
`Surface Before Work?`) and `missing_reviewed_metadata` (Area, Learning Type, Source
Link). It reports presence only, writes nothing and grants no authority. It is a
necessary condition, not eligibility, and it checks non-blank presence of those five
fields only. A present but unrecognized Area, Learning Type or Status, Status "Archived
note", a Source Link the reader will not accept (anything but `https://github.com/` or a
repo-relative governance path, or over 512 characters), or a missing narrative field
the reader also needs still reads as present while CKR6 rejects the page, because the
reader alone judges values. `test_lessons_write_to_ckr6_readiness.py` pins that, with
recognized values and a canonical Source Link, the field matches CKR6 `sufficient`
exactly, and that blank values read as missing on both sides. The workflow's step
summary prints `required_fields_present` and the two `missing_*` lists, limited to
those five field names (at most five per list); nothing else from the result is added
by that step. It is `null`
for any result without a verified readback. A `persisted` result with
`required_fields_present: false` is not usable by CKR6 yet; `true` still needs the
reader's confirmation.

Offline tests exercise missing metadata rejection and selection with synthetic
owner-supplied metadata; they do not prove live activation. Any live metadata repair
belongs to the Notion field owner, routed by ChatGPT Orchestrator under separate
per-action approval where required. Acceptance is fresh exact-page readback plus
selection by the unchanged CKR6 path, followed by evidence of use in a real task.

## Historical live write evidence

The single authorized canary was consumed on 2026-10-06 at head
`78a02b647f99dcac89a2f9fe1c05a08a9771da4b`:

- [Authorization](https://github.com/Blummer92/agent-os/issues/3305#issuecomment-6026930367).
- [Successful run](https://github.com/Blummer92/agent-os/actions/runs/37544722979):
  one mutation, immediate verified readback, 44 original focused tests passed.
- Page `3f17ac78-3131-81c5-ba2f-f2c98de26ed4`, revision `2026-10-06T23:07:00.000Z`.
- Narrative SHA-256 `44c16eccf067de9cd830e8595795ae7d9e11c31b90117cd2a716b9a29f8a127c`.
- [Durable handoff](https://github.com/Blummer92/agent-os/issues/3305#issuecomment-6027106093).

The canary module, PR-open write trigger and canary-only tests are removed.
Each further live write needs its own owner command under the write policy. Current evidence and validation disposition
remain on #3305 / PR #3358; old-head passes do not validate the revised head.

## Live consumer evidence and owner handoff

[Read-only run 37548974650](https://github.com/Blummer92/agent-os/actions/runs/37548974650)
on `fd22a463158a4f0dab138d11071074c2986d3d9d` verified the same page/revision as
**LL-93**, with matching narrative and zero Notion writes. Existing CKR6 known-ID
retrieval returned `insufficient`, `no-relevant-candidate`, no selected lessons;
normalization rejected `ambiguous-status-vocabulary`.

The bounded live metadata checks found: Status ineligible; Surface Before Work
false; Area and Learning Type invalid/unset; Applies To empty; canonical Source
Link absent/rejected. These are observed gaps, not an authorization to fill them.
ChatGPT Orchestrator must route LL-93 to its Notion metadata owner for a reviewed
eligible Status, meaningful Area/Learning Type/Applies To, a canonical Source Link
and an explicit surfacing decision. Then repeat read-only known-ID and task-relevant
selection. No later execution use is proven until a real task consumes the result.
The temporary read-only verification job is removed from the final workflow.

## Validation and rollback

Run `python -m unittest discover -s tests/agent_os_notion_lessons_write -t . -q`
with `PYTHONPATH=src:08_Tooling/workflow-scheduler/src:.` and PyYAML installed.
The existing focused profile also collects these tests through pytest. Required
exact-head aggregate validation remains independent of focused passes.

Leave the PR unmerged until separately authorized release. Rollback is a reviewed
repository revert or disabling activation; no automatic Notion deletion, archive,
metadata reversal, credential rotation or permission change is allowed.
