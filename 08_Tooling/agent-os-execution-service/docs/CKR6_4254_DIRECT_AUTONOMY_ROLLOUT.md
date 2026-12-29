# CKR6 issue #4254 — direct autonomy under one owner authorization

**Status (2026-12-14): PR #4306 merged on 2026-12-11 (merge commit
`73472f40`) and provides source-only completion and terminal reconciliation;
protected hosted acceptance and deployment remain unverified.** The keyless
mutation gate and authoritative Validation Gate are not yet connected to
protected completion. #4306 changed no workflow permissions, rulesets,
credentials, or merge/closure authority. It did change the
`.github/workflows/agent-os-ckr6-mutation-gate.yml` definition: the full-suite
baseline comparison now uses the exact PR base instead of a pinned historical
commit and runs the comparator's own tests. That workflow change still awaits
owner authorization under #4254.

## Responsibility owners (one each)

| Responsibility | Owner |
| --- | --- |
| Original engineering authority | `execution_authorization_source` — an owner-authored `agent-os-execution-authorization/v1` record on the linked issue, read by the existing `HostGitHubReadTransport` |
| Owner record → CKR6 intake | `ckr6_production/owner_authorization.OwnerAuthorizedIntake` (issues nothing; checks the owner record on every read) |
| Protected grant copy, tombstones, accepted-head cursor | `ProtectedApprovalState` (host-private SQLite) |
| Head detection | `autonomous_wake.receive_pr_webhook` (optional) and `Ckr6AutonomyService.reconcile` (provider poll) |
| Durable per-head work, retry, supersession, restart | `DurableHeadDispatcher` |
| CKR6 evaluation | `autonomous_producer.produce_direct_head` → canonical `ckr6_github_bridge.classify_envelope/execute_envelope` (no second engine, no comment) |
| Producer evidence | GitHub Actions run of `.github/workflows/agent-os-ckr6-autonomous-producer.yml` on `main` + its `ckr6-direct-receipt` artifact |
| Independent exact-head verification | `autonomous_run_evidence` + `autonomous_aggregate` |
| GitHub I/O | `GitHubRestTransport` (single seam; reads, run/artifact, commit status, workflow dispatch) |
| Composition | `ckr6_production/autonomous_service.Ckr6AutonomyService`, CLI `autonomous_cli` |
| CKR6 admission of a head | existing `ckr6_mutation_gate`, second route in `ckr6_production/gate_evidence` |
| Overall validation | existing Validation Gate (`scripts/agent_os_aggregate_gate.py`), CKR6 as a closing-only conjunct |

## Authorization: what exists and what is missing

An existing `agent-os-execution-authorization/v1` record cannot authorize
continued CKR6 evaluation: it binds one operation, invocation, request,
command plan and exact SHA, and the reader rejects any mismatch. Issue #4254
states explicitly that the issue itself is not a grant.
Missing, and not created by this change:

1. a governance decision accepting operation `ckr6-pr-task-approval`, in which
   `expected_sha` is the lineage anchor of a bounded multi-head scope;
2. one owner-authored record of that operation per assignment.

## Gate behaviour

**Mutation gate.** The manual route runs first and is unchanged. The protected
host can supply fresh completion to `trusted-admission` for an eligible linked
issue when the manual request is missing or head-unbound. The GitHub PR job has
no receipt key or protected cursor. Its artifact and scope reads are diagnostic;
they never upgrade manual denial into admission.

**Validation Gate.** In the committed workflow, autonomy-enabled PR and
workflow-dispatch validation emits `ckr6_result=blocked`. There is no trusted
proof input. The status projection checks writer identity but is not a
protected completion verifier, and the separate trusted shadow reports only a
no-write decision. Neither substitutes for the authoritative gate. A future
trusted caller must consume fresh exact-head completion alongside every
existing required check.

## Lifecycle

1. **One original authorization.** The trusted host builds a
   `ScopedTaskApproval` proposal (PR, refs, base, first head, issue digest,
   exact-file scope, ≤7-day window). `autonomous_cli owner-record` renders the
   matching record; the **repository owner posts it once** on the linked
   issue. Its `authorized_candidate_packet_id` is the scope digest, its
   `authorized_operation` is `ckr6-pr-task-approval`, and its
   `authorization_id` becomes the proposal's `decision_id`.
2. `autonomous_cli register` installs the sealed approval only if
   `reacquire_execution_authorization` returns CURRENT for exactly that
   digest/plan/first head/window. Non-owner, wider-scope or missing records
   are refused. Every later protected read repeats the check, so an owner
   revocation record (`execution_authorized=false`), supersession, expiry or
   unavailable source deactivates the approval.
3. `autonomous_cli reconcile` (host timer; a signed webhook may also wake it)
   reads the **live** PR head, enqueues it (forward-only, rewind/divergence
   refused, older heads superseded), records dispatch intent, publishes
   `pending` and dispatches the producer workflow with only `pr_number`.
   Requests that never produce are limited to `max_attempts`.
4. The producer workflow (trusted self-hosted runner, `main` only) runs
   `autonomous_cli produce`: claims the produce stage, rebinds grant, criteria,
   scope and head before and after the canonical CKR6 call, stores the signed
   receipt (bound to `GITHUB_RUN_ID`) and uploads exactly those bytes. It holds
   no status credential.
5. The next `reconcile` claims the publish stage, fetches the run and its
   artifact from GitHub (token never forwarded to artifact storage), requires a
   completed successful `workflow_dispatch` run of that workflow on `main`,
   verifies the receipt MAC/head/result digests, re-verifies live grant and
   head, publishes and re-reads `pending`, then publishes and independently
   reads back the advisory `success` before the protected cursor CAS. A
   successful status by itself is not protected completion.
6. The host can request a rerun of the head's mutation or Validation Gate job.
   That request does not install a trusted reader or bypass the fail-closed
   Validation Gate. The hosted consumer is a separate deployment prerequisite.
7. On owner revocation or supersession the host publishes `failure`, re-runs a
   passing mutation gate and tombstones the assignment. An unreadable source
   blocks new work and withdraws nothing.
8. A new head repeats 3–6 with no owner action. Failed producer runs discard
   the receipt and request a new run; in-progress runs and provider errors
   retry with bounded backoff; expired leases are reclaimed after a crash.
9. **Post-coding completion (source only; default off).** With
   `AGENT_OS_CKR6_CONTINUATION=enabled`, `build_service` loads
   `load_autonomous_continuation(service)` from the owner-installed
   `/opt/agent-os/ckr6_host_bindings.py` and nothing else. A missing or invalid
   installation is a configuration error. The bindings call
   `Ckr6AutonomyService.install_continuation(...)` once with the existing
   Scheduler claim guard, the coding callback and an `AssignmentCompletion`.
   When the original Scheduler coding task is `COMPLETED`, `advance` routes to
   completion, never back into coding:
   - `coding-output-unpublished`: no new head yet.
   - `coding-output-unattributed`: GitHub's compare from the claim head to the
     published head is not exactly the worker's recorded files and content (or,
     without that host check, the result SHA).
   - `qa-pending`: no authenticated independent QA v2 record for that exact
     head yet.
   - The verdict is staged once through `after_verified_qa`. Then:
     `awaiting-governed-merge` on `pass`; `repair-task-approval-required` on
     `fail` (there is no repair loop).
10. **Terminal reconciliation.** For a closed PR the sweep derives:
    - `pr-closed-unmerged`;
    - `merged-evidence-invalid` or `merged-coding-unsettled`;
    - `merged-coding-unattributed` or `merged-qa-unverified`;
    - `merged-qa-not-passed`;
    - `learning-pending`;
    - `merged-closure-pending`;
    - `terminal-completed` or `terminal-closed-<reason>`.

    The terminal state comes only from GitHub's merged PR and closed issue.
    The host appends one `ckr6-assignment-terminal-v1` audit record (at least
    once, with a stable `terminal_id`) and then calls
    `ProtectedApprovalState.retire`. Retirement is exactly once and is not
    revocation: the grant and witness are untouched, and the target leaves
    the sweep. Merge and issue closure stay in the governed session with their
    own authorization and taps; the host never merges, closes, comments or
    writes a status here.
11. The sweep reads keyset pages (`active_targets_page`). More than 100
    targets no longer fail the whole reconcile, and one broken target never
    blocks another.

## Related Lessons Learned capability retained in this source PR

Independent QA found three execution-service tests asserting the old five-page snapshot
ceiling. The canonical snapshot reader now has a strict 32-read / 3,200-row limit
so a relevant lesson beyond row 500 can be considered without accepting a partial
snapshot. The three consumer tests assert the new ceiling and retain fail-closed
negative controls. Real Notion reads may have increased cost when the corpus is
large or incomplete; the 32-call budget is a safety ceiling, not a target.

The same source change preserves a host-only complete-catalogue duplicate review
(up to 2,000 lessons, with incomplete reads held for human review), read-only
Area-based lesson previews, repeated Notion cursor rejection, and their focused
regression tests. Preview metadata cannot authorize coding or publication.
No workflow definitions or permissions are changed by this PR. These features
remain source-only and are not evidence of hosted Notion qualification.

## PR #4307: protected event and CKR5 verification qualification

Source-only changes, **not** evidence of a deployed watcher, producer, or
owner grant:

- `autonomous_cli register` now advances the newly owner-authorized PR's
  live current head through the existing durable dispatcher. An owner record
  must be authenticated before the call; registering an unapproved proposal
  must not dispatch.
- `autonomous_cli receive-webhook --event F --signature sha256=...` is a
  bounded **protected-host CLI ingress**, not an Internet-facing webhook
  server. `AGENT_OS_CKR6_WEBHOOK_SECRET_FILE` is a separately retained 0600
  private HMAC key file. GitHub's event delivery must be terminated by an
  owner-installed ingress that passes the original unmodified event bytes
  and signature; no PR-controlled workflow may hold the secret.
- Regardless of whether a webhook arrives, the **existing** protected-host
  timer must invoke `autonomous_cli reconcile` to recover missed pushes,
  uncertain dispatches, producer completion and restarts. Demonstrate
  automatic head A and subsequent head B from *one* original scope grant,
  with distinct signed receipts, exact-head gate readback and zero manual
  follow-up commands. Exercise revocation, wrong SHA and duplicate deliveries.
- CKR5's `EngineeringLearningIntake` now verifies a non-authorizing
  `not-needed` head receipt independently at the QA handoff. The
  owner-installed protected composition supplies the explicit
  `read_verified_learning_head` port to `service.host(...)`. Bind it to
  the already installed `Ckr6AutonomyService.verify_coding_head`, returning
  **only the independently verified receipt** from that call. Missing,
  unavailable, mismatched, old-head or revoked-grant reads block staging;
  never use an unverified `AggregateReceipt` constructed from a worker,
  webhook or PR comment.
- A verified task-start no-match and a separately verified empty
  exact-head selection are two compatible signals. Store both under
  `knowledge_gap`; the issue-start signal remains the canonical publisher
  authorization prerequisite. CKR5 stages one reviewed decision after QA,
  and incomplete evidence is a hold. Owner activation/Notion publication
  remains separately governed.

**Current qualification status:** the above source and offline tests do not
prove installed event delivery, installed proof-read ports, a protected
approval signing record, or a hosted A-to-B acceptance. Neither this
document nor a green local mutation gate authorizes those operations.

## Remaining external blockers (hosted autonomy is NOT claimed)

1. **Authorization** — items 1 and 2 above.
2. **Excluded-surface approval** — any later changes to workflows,
   Validation Gate or protected ruleset require separate owner authorization.
   This source PR does not modify those excluded surfaces.
3. **Trusted runner** — runner group restricted to the producer workflow at
   `refs/heads/main`, label `agent-os-ckr6-trusted`, with the protected state
   volume, 0600 key files and the installed runtime.
4. **Host** — scheduled `reconcile` with `AGENT_OS_CKR6_AUTONOMY=enabled`, a
   read credential with `actions:write` (dispatch and re-run) and a separate
   `statuses:write` credential plus its login.
5. **Repository variables** — `AGENT_OS_CKR6_AUTONOMY`,
   `AGENT_OS_CKR6_STATUS_WRITER`.
6. **Key custody** — generation and rotation of both keys. No retired-key
   rejection test exists.
7. **Rollback witness** — before using the trusted CLI, put
   `AGENT_OS_CKR6_WITNESS_FILE` on a separately managed persistent filesystem
   outside backups and restores of the primary state volume. A different device
   is checked but does not prove administrative independence. Bootstrap creates
   a new pair only; it will not migrate existing approvals or reseed a missing
   witness. The witness holds a per-PR digest of the approval, revocation and
   cursor, not a second authorization record. A mismatch or missing witness
   blocks protected use. A crash after witness commit but before the local commit
   also blocks: quarantine both stores for reconciliation; do not reset or
   regenerate the witness from stale state. The witness is not an exactly-once
   dispatch guarantee and cannot detect restoring both storage domains together.
   Hosted custody and recovery are not verified.
8. **Hosted A→B qualification** — not run (`CKR6_4254_QUALIFICATION.md`).
9. **Completion deployment** (lifecycle items 9–11) — all of the following
   are needed and none is part of this source change:
   - owner acceptance of the `ckr6-pr-task-approval` operation;
   - an independent QA producer that issues `agent-os-independent-qa-v2`
     records with an explicit `verdict` and the
     `agent-os/engineering-independent-qa-v1` check run from a dedicated QA
     App (its own #4267 PR), plus QA key custody;
   - `/opt` bindings importing `load_autonomous_continuation` and
     `load_result_publication` from `installed_assignment`
     (`ckr6-autonomy-units/README.md`), a separate publish token, and owner
     acceptance of the `ckr6-result-publication` operation. For each result the
     owner posts the `publication-record` text and creates the grant ref;
   - a persistent Scheduler store and witness;
   - the credential split;
   - landing #4299.

## Known limits

- **A moved base ends autonomy for that PR (design blocker).** The grant pins
  `base_sha`. In simulation, if the PR reports a newer base for B: B is blocked;
  a replacement grant is refused (`ckr6-protected-record-conflict`); and once
  the owner has posted that replacement record, the next reconcile treats the
  old grant as withdrawn, publishes `failure` on the already accepted head and
  tombstones the PR. When GitHub advances a PR's reported base is not verified
  here. Grant renewal and re-basing need a governance decision.
- Expiry blocks new work and new gate admissions but does not withdraw
  already published results.
- `AGENT_OS_CKR6_STATUS_WRITER` must name a dedicated identity. Naming a shared
  one such as `github-actions[bot]` would let other workflows write the status.
- An unstarted or otherwise non-runnable exact-head landing run (including
  `action_required`) does not get a rerun request or complete the protected
  handoff. The host reports `ckr6-aggregate-gate-run-not-runnable` and can
  reconcile the retained receipt after a runnable attempt exists. Qualify
  an independently authorized Actions start path; do not relax the guard.
- The connected refresh caller refuses title/body metadata that the canonical
  detector reads as an effective issue-closing reference, before it posts
  approval or triggers a refresh. Use one verified non-closing primary link.
- A Draft final-candidate `workflow_dispatch` run is not re-run by the host.
- Already published `agent-os/authoritative-aggregate` results are not
  rewritten on revocation; the re-run mutation gate carries the invalidation.
- The protected reader rejects a rewind after a newer completion. The keyless
  gate does not promote an historical receipt into autonomous admission.
- The protected path checks the owner record and the durable tombstone.
  Restoring the primary state behind a retained tombstone commitment blocks
  instead of reviving the prior record.
- Evidence discovery reads one page of 100 producer runs and fails closed.

## Local evidence (simulation, not hosted proof)

`tests/test_ckr6_direct_gate.py` runs the real gate entrypoint and aggregate
decisions: one owner record → A → B → admission for B, plus missing grant,
revocation, stale head, forged or off-main runs, widened scope, edited owner
record, and failed independent validation. `tests/test_ckr6_autonomous_e2e.py`
covers the host lifecycle and `tests/test_ckr6_autonomous_cli.py` the kill
switch and key trust.

## Rollback

Unset the repository variable: both gates return to manual-only behaviour. Stop
the host timer and leave `AGENT_OS_CKR6_AUTONOMY` unset on the host (runtime
commands exit 3). Never clear revocation tombstones or reset the cursor.
