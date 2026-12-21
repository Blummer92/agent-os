# Issue Lifecycle Standard

## Purpose

Define the three-level Agent OS work lifecycle and remove duplicated coordination text. It governs how work is described, not what is authorized, and changes no readiness, approval, capability, execution, ownership, or write-authorization rule.

## Boundary

Inherits `00_Governance/write-authorization-policy.md`, `issue-acceptance-automation.md` (tiers, readiness, acceptance evidence), `safe-implementation-lane.md` (eligible bounded implementation), and `protected-branch-governance.md`. Readiness, approval, capability, and execution authorization remain separate states; stale, blocked, invalid, or ambiguous evidence stays fail-closed.

## Three Work Levels

Normal work uses exactly three levels; more require a governance decision.

### Level 1 — Roadmap issue

Contains only: objective, ownership, major sequence, major dependencies, active child implementation issues, current next step, major unresolved decisions, and links to canonical risk owners in `04_Registry/risk-owner-map.md`. Durable phase definitions stay in `05_Roadmap/`; the roadmap issue owns live sequencing. Must not contain: implementation allowlists, full test commands, full authorization language, PR evidence, full child bodies, copied risk text, or embedded "current main SHA" claims that go stale on the next merge.

### Level 2 — Implementation issue

Contains: one objective, dependencies, a bounded scope envelope or exact allowed files, required behavior, acceptance tests, issue-specific stop conditions, authorization state, and a reference to the required final report. Canonical boilerplate is linked, not pasted. One normal implementation issue is completed by one focused PR.

### Level 3 — Pull request

Owns implementation evidence: files changed, exact source head, tested SHA or synthetic-merge SHA, tests and results, required checks, review findings, unresolved blockers, rollback, and remaining risks. The PR does not repeat the issue specification. Exactly one open primary PR may claim an implementation issue; a superseded PR is closed with a pointer comment. Two active PRs claiming the same issue is a `needs-decision` stop. Conversely, one primary PR claims exactly one primary implementation issue; a PR body naming two issues as primary — shared-file overlap is not an exception — is a `needs-decision` stop.

## Safe Implementation Lane

Eligible Tier 0 and Tier 1 repository work may use `safe-implementation-lane.md`. The bounded lane accepts directly necessary support files and environment-assigned non-protected branch names, and may include Ready-for-Review after exact-head validation; ordinary Safe Lane merge and all excluded surfaces remain separately authorized unless the opt-in Terminal Fast Lane contract applies.

## Ready-for-Review Validation Consumption (#3350)

An exact-head successful Draft final-candidate aggregate can satisfy the pre-Ready evidence prerequisite. Manual `workflow_dispatch` final-candidate validation remains authoritative pre-Ready when admitted at the exact head; ordinary Draft events still defer aggregate validation.

An admitted `ready_for_review` event is a separate validation generation (#4059). It publishes fresh `pending` on the same exact head before checkout and runs the plan, frontend, and exact-current main-health checks fresh. Since #3690 it skips only the aggregate step, and only when it verifies that the canonical status just before its own `pending` is a `github-actions[bot]` success from a completed, successful Draft final-candidate `workflow_dispatch` run of this workflow on the same head and branch, with exactly one successful aggregate job and one successful gate job, under an identical workflow file. Both runs test the pull request head checkout, not a merge commit. Any failed check, read error, or newer status runs the aggregate as before. A reused aggregate publishes a terminal success that names the source run; it is never re-minted without this run's own pending receipt, and a fresh plan or frontend failure still supersedes it. The trusted pilot publisher treats live reuse as non-certifying pending. The canonical `agent-os/authoritative-aggregate` check name and protection settings are unchanged.

An authoritative run that published pending checks that its own pending status is still the newest canonical record before posting a terminal status. This filters terminal writes already known to be stale. GitHub does not make the read and status write atomic, and the Ready job cannot post before it starts. Neither the pre-pending interval nor arbitrary overlap between already-admitted publishers is a proven merge barrier. Do not treat a pre-Ready green as proof of completed Ready validation.

The `validation_admission_mode` label names which validation story the caller ran and belongs to a closed vocabulary: `draft-final-candidate` (ordinary path) and `pull-request-draft-focused` (provisional path, used only when the Draft trigger deferred the aggregate). The server derives the effective mode from the authoritative aggregate evidence: a successful exact-head authoritative aggregate proves final-candidate mode regardless of the mode label supplied, so a genuine success with a wrong or missing label converges instead of forcing re-dispatch. Any other mode label fails closed with `unknown-validation-admission-mode`.

## Child-Issue Creation Test

Split a child issue only when all are true: independent objective; different allowlist; independently mergeable; standalone value; combining would make one PR unsafe or oversized. Otherwise use acceptance criteria, checklist items, or regression tests in the existing issue.

## Promotion In Place

A planning/design issue may be promoted in place to Level 2 instead of superseded by a successor when the canonical issue body still proves the same objective, ownership, bounded scope, source of truth, and risk tier and no material architecture, compatibility, external-effect, protected-surface, or objective change has been introduced. Apply the existing Child-Issue Creation Test above against that canonical issue evidence; do not construct a second issue-scope snapshot, parser, or promotion state model. When a material change is present, a successor is required. Closed historical issues are immutable and are never promoted.

## Canonical Boilerplate By Reference

Link, do not paste: write authorization (`00_Governance/write-authorization-policy.md`), final report (`01_Shared_Standards/global-engineering/final-report-standard.md`), validation commands (`scripts/validate-all.sh`, `07_Agent_Tests/validate-repo-structure.sh`), protected-branch and exact-SHA rules (`protected-branch-governance.md`), and PR evidence headings (`.github/PULL_REQUEST_TEMPLATE.md`). Issue-specific stop conditions and acceptance criteria always stay in the issue body.

## Issue-Body Maintenance

The issue body is authoritative for durable objective, ownership, scope, non-goals, and protected surfaces. When a durable decision changes the contract, edit the body and add one concise dated comment naming what changed and why; edit history preserves prior text. A dated operational authorization comment may activate or pause work only when the body permits that route and the comment does not broaden or contradict the durable contract. Do not leave a stale body behind contradictory comments.

Volatile execution facts -- current `main`/PR/head SHA, branch freshness, CI/check conclusion, executor availability, lease generation, or other transient runtime state -- are never embedded as durable contract requirements in any issue body at any level. Store them in current evidence, checkpoints, PR records, or dated operational comments instead; the Level 1 roadmap restriction above is one instance of this general rule.

### Bounded open-body normalization planning

Existing open issues that predate or bypass structured intake may be assessed in a
finite report-only normalization batch. The planner may identify canonical/no-
change records, deterministic mechanical normalization candidates, stale durable
decisions, readiness/body conflicts, decision-required records, and closed
immutable records. Mechanical candidates require explicit equivalent evidence;
missing owner, readiness, tier, source-of-truth, external-write, or other
governance decisions are never guessed. Closed issue bodies remain immutable.
The plan itself performs no GitHub mutation and creates no readiness or write
authority; any later body edit requires separately authorized GitHub Service
Agent execution and canonical readback. Item-local manual review does not stop
later independent items in the finite supplied batch.

## Bug Lineage Metadata

For tiered Agent OS bug issues, durable lineage uses two optional canonical issue-body fields. The open issue body remains the source of truth; lineage labels are not a second authority.

- `original_parent_issue_number` (issue-form id `original-parent`, heading `Original parent`) records historical discovery/spawn lineage. When present it contains exactly one issue reference `#<positive-integer>`. It may reference an open or closed issue and does not change merely because current causal ownership changes. Correct it only when stronger creation/discovery evidence proves the prior value wrong.
- `root_cause_issue_number` (issue-form id `root-cause-owner`, heading `Current root-cause owner`) records current causal ownership. When present it contains exactly one issue reference `#<positive-integer>`; it may self-reference. Before the value controls duplicate admission, backfill, or another mutation, reacquire that target and require it to be open. Reassignment/supersession requires explicit evidence; title or semantic similarity alone is insufficient.

Missing or ambiguous lineage evidence is represented by an absent/empty optional field. Do not write sentinel values such as `unknown`, `unresolved`, or `none`.

Do not create per-issue-number GitHub labels such as `parent:<n>` or `root-cause:<n>`. The managed label taxonomy remains finite and minimal. Search lineage through the canonical body headings/values (or a future disposable index derived from them); a derived projection never overrides the body.

#2660 remains the pre-create duplicate/root-cause admission owner. The existing issue-body parser/currentness rules and #1962/#2752 creation/reconciliation architecture are reused; this contract creates no second registry, database, reconciler, classifier, daemon, readiness state, or execution authority.

For bounded migration/backfill planning, the existing #1962 reconciler module also owns the non-mutating lineage projection. It parses these canonical body fields, permits closed original parents as historical evidence, requires an asserted or proposed current root-cause target to be open, and reports `already-current`, `would-change`, `manual-review`, or `blocked` without writing issue bodies or labels. Finite dry-run batches continue past item-local unresolved records. A live body backfill remains a separately authorized GitHub mutation and must reacquire the current open bug population plus each mutable root-cause target immediately before writing; dry-run output is never mutation authority.

The historical 2026-09-21 lineage audit referenced by #2751 was not durably recoverable as a complete row-level artifact. #3028 therefore preserves a bounded **reconstructed migration-evidence fixture** at `tests/fixtures/agent_os_issue_labels/reconstructed_lineage_migration_evidence_2026-09-21.json`. It contains only relationships independently supported by surviving canonical GitHub evidence, carries provenance per entry, represents unsupported relationships as unresolved/null, and declares `mutation_authority=false`. The fixture is an input to the existing #2751 dry-run projection only; it is not a second source of truth and must never be described as the recovered original 58-row audit. Current issue state and current root-cause open-state evidence always override historical migration evidence.

For #3031 legacy-body normalization, operate only in finite batches of **1–25 issues**. The existing issue reconciler owns a non-mutating normalization projection that may append the minimum canonical tiered metadata only when every required value is supported by explicit canonical GitHub evidence. Preserve the historical body content; do not replace or semantically rewrite it. Never infer tier, owner, readiness, source of truth, external-write boundary, original parent, or current root-cause owner from titles, semantic similarity, issue-number proximity, or model judgment. Missing or conflicting required evidence routes that item to `manual-review` with no partial projection while independent batch items continue. Normalization projection performs zero writes and creates no lineage, merge, closure, workflow, protected-setting, credential, production, or external-write authority. Any future live normalization requires separate authorization for the exact <=25 issue batch, pre-write currentness, canonical readback, and idempotency evidence; after normalization, rerun the existing #2751 lineage projection before any lineage mutation is proposed.

## Risk Ownership

Each cross-cutting risk has exactly one canonical owner issue, recorded in `04_Registry/risk-owner-map.md`; other issues and PRs link to the owner instead of copying risk text.

## Closure And Supersession

Close a planning issue with one dated handoff comment once its implementation-ready children exist. Close duplicates with a pointer to the canonical item. Preserve links; never rewrite closed historical bodies.

A pull request, release action, or other mutation may use issue-closing linkage only when current evidence satisfies the open issue body's stated acceptance or clearing condition for the claim being closed. A merged change, documentation/conformance update, successful retry, or enclosing green status is not sufficient merely because it is related to the issue. When the required acceptance evidence is still pending, unavailable, external, or contradicted, keep the issue open and use non-closing linkage such as `Refs #N` or `Part of #N`. Synchronize the open body before closure, and never let a closing keyword imply a stronger repair claim than the evidence supports. The same evidence bound applies to a disposition comment that materially claims closure-readiness or live acceptance: it must name the evidence class it is based on and must not exceed that evidence. Headline wording must not claim implementation acceptance, terminal QA, or readiness for owner close while the corresponding evidence is pending, external, or contradicted.

Criterion-level satisfaction evidence (#3678/#3680) feeds that judgment without changing who makes it. The satisfaction verifier reports one disposition per original acceptance criterion (satisfied, unsatisfied, stale, missing, contradicted, or manual-review) with traceable evidence pointers, and post-merge lifecycle reconciliation may consume that record: it reports an issue as closure-ready only when the record reports complete satisfaction, and otherwise names the blocking criteria while projecting no closure. Closure-ready is an evidence signal under the QA judgment, never an authority: a complete satisfaction record alone never authorizes or triggers closure, and the governed closure admission for the exact issue — issued after the QA judgment — remains the only closure authorization. Reconciliation and the closure-admission judgment packet cite the record verbatim (per-criterion dispositions and evidence pointers, unaltered; inside the receipt's hashed core wherever the packet serializes it into a receipt). Consumers receive the record as a strictly validated evidence snapshot — a declared status that disagrees with its own criteria is rejected rather than interpreted as complete — and the receipt hash binds the cited snapshot against later alteration without authenticating the evidence itself, whose authenticity rests with the producing verifier and the QA judgment. The snapshot envelope names the issue it was produced for (`repository` and `issue_number`), and each consumer enforces that identity against the authoritative identity it already holds (the reconciliation input's, the closure decision's): satisfaction evidence produced for one issue cannot be attached to another undetected. That binding detects cross-issue attachment only; it does not authenticate that the criteria or digest were produced from that issue's body — provenance remains the producing verifier's and QA's responsibility, and digest-against-body verification at the consumer would require the body there, a producer/host dependency outside this standard. An issue with no satisfaction record follows the manual judgment path exactly as before.

Three responsibilities stay separate. This standard defines the obligation. QA / Test Agent, or the acceptance owner the issue designates, judges whether the issue's acceptance or clearing evidence is sufficient; lifecycle authorization and merge code never interpret acceptance prose. Enforcement is the existing governed closure admission: a GitHub-effective closing reference (a closing keyword anywhere in the PR title or body, including negated prose) requires an `IssueClosureAdmission` for that exact issue, and Ready-for-Review admission and merge authorization fail closed when it is absent or names another issue. `IssueClosureAdmission` is closure authorization issued after that judgment. It is not proof that software understood the evidence, and a recorded owner decision, passing check, or successful retry does not substitute for the acceptance judgment. This gate binds only consumers that use those admissions; server-side merge enforcement is owned by #2589.

The shipped PR template (`.github/PULL_REQUEST_TEMPLATE.md`) encodes this linkage rule by default: its Linked issue section ships as a non-closing reference (`Part of #N`), and closing linkage is an explicit author opt-in that is admitted only when a closure admission for the exact issue exists at merge time. The template also carries a criterion-preservation section: every acceptance criterion of the linked issue is accounted for with its exact text preserved, either through a per-criterion mapping to PR evidence or through an explicit manual-review statement naming the unmapped criteria. Implementation handoffs carry the same criterion set through the criterion packet (`scripts/agent_os_issue_acceptance/criterion_preservation.py`), which reports every criterion parsed from the canonical issue body with its identity preserved and flags any dropped or reworded criterion as manual-review for that criterion. A dropped or reworded criterion is never a silent edit.

When a closed historical manifestation recurs, preserve the historical issue and attach the new bounded recurrence evidence to the current open `root_cause_issue_number` owner after reacquiring that owner as open. Do not use a new comment on the closed manifestation as the current work-routing record.

## Closed-Issue Authority

The open issue body is authoritative while the issue is active and must be synchronized immediately before closure. After closure the body is immutable historical evidence; never rewrite a closed body or its comments. Future execution routing is controlled by the closed state, the closure reason, the latest dated final-disposition comment, and the canonical successor or duplicate pointer — not by any historical `status:ready`, `status:blocked`, or `status:needs-decision` label, which cannot reactivate a closed issue. `completed`, `completed/no-change`, `not planned`, `duplicate`, and `superseded` are distinct terminal dispositions. New related work normally opens a new issue; reopening requires explicit authorization and the same original objective.

## Refactor And Consolidation Value

A shared abstraction normally requires at least three behaviorally identical callers; fewer requires a concrete correctness or drift defect and explicit justification. Net nonblank logical lines are supporting evidence only after helper, import, test, and docs overhead, and unrelated helpers cannot be combined to cross a threshold. Lifecycle, mutation, cleanup, diagnostics, import direction, validation cost, rollback cost, and future coupling are part of the decision. There is no universal 40-line threshold, and no-change is a valid successful disposition when proof cost exceeds benefit. The optional `refactor-evidence` intake field applies when this policy applies; readiness never makes it globally mandatory.

## Label Policy

Minimal set: `agent-os`, one `owner:*`, one `status:*` (`ready|blocked|needs-decision`), optionally one `type:*` and one `epic:*`. Do not delete or rename any label until `.github/labeler/agent-os-issue-label-map.yml` and its workflows are migrated by a separate bounded change.

Legacy label disposition, verified against current repository labels and `.github/labeler/agent-os-issue-label-map.yml`:

| Legacy label | Canonical disposition |
|---|---|
| `type:documentation` | `type:docs` — both exist; only `type:docs` is a declared `type` value in the label map |
| bare `workflow-scheduler` | `epic:workflow-scheduler` — both exist; only the epic-prefixed form is map-declared |
| `planning` | `type:planning` exists and is actively used on open issues, but neither it nor `planning` is declared in the label map's `type` field; retain both without an automated alias until the map is updated |
| `phase-4` | no automatic alias; not in the label map; retire only after a dependency review |
| `adapter-migration` | no automatic alias; not in the label map; retire or map only through a separate approved decision |

Do not add a legacy label to a new issue. Do not claim a disposition beyond this table without repository or label-map evidence.

## Version

0.8.0

## Changelog

- #4059 separates the pre-Ready evidence prerequisite from fresh aggregate authority after Ready. The 0.7.0 reuse rule below is historical, not current Ready-event behavior.
- #3690 narrows #4059: Ready keeps fresh pending, plan, frontend, and main health, and reuses only a verified exact-head Draft aggregate under the same workflow file. The status-only 0.7.0 reuse rule below stays historical.

- 0.8.0 closes the #3407 converse gap in the one-issue-one-PR invariant: one primary PR claims exactly one primary implementation issue, and a PR body naming two issues as primary is a `needs-decision` stop (shared-file overlap is not an exception, per the #3392 repair-and-split). No new registry, scheduler, lineage store, or orchestration framework is added.

- 0.7.0 adds the #3350 canonical Ready-for-Review validation consumption rule: an exact-head successful Draft final-candidate aggregate satisfies the Ready prerequisite and is reused without a duplicate same-head aggregate; `validation_admission_mode` is a closed vocabulary (`draft-final-candidate`, `pull-request-draft-focused`) with server-side derivation from the authoritative aggregate evidence, and unknown modes fail closed with `unknown-validation-admission-mode`. No new validation state, aggregate trigger, or execution authority is added.

- 0.6.0 extends the #3246 evidence bound to disposition comments: a disposition that materially claims closure-readiness or live acceptance must name the evidence class it is based on and must not exceed that evidence; headline wording must not claim implementation acceptance, terminal QA, or readiness for owner close while the corresponding evidence is pending, external, or contradicted. No new review framework, issue lifecycle, status store, or closure taxonomy is added; enforcement stays with existing structural policy guards and QA disposition review.

- 0.5.0 adds #3246 evidence-bounded closure: closing linkage requires current acceptance/clearing evidence, non-closing linkage is required while evidence remains pending or external, and recurrences of closed manifestations route to the current open root-cause owner. The acceptance judgment stays with QA or the designated acceptance owner; the existing `IssueClosureAdmission` Ready/merge gate (#3157) is the enforcement point. No new closure state, lineage model, or execution authority is added.

- 0.4.0 defines #2750 canonical bug-lineage body metadata for historical original parent and current root-cause owner, rejects per-issue-number lineage labels, and keeps search/index projections derived and non-authoritative.

- 0.3.0 adds Promotion In Place as a canonical issue-body/Child-Issue Creation Test classification without a parallel issue-state model, and generalizes the volatile-execution-facts restriction beyond Level 1 roadmap issues (#1309).
