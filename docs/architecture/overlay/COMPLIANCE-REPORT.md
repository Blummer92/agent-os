# Compliance Report — per PR (Phase 2 Path A)

Exact-head comparison table: pins.json / pins-step0.json. Source changes distinguished from runtime proof in each section. No PR is ALIGNED-for-merge; none merged/activated.

| PR | Head | Base | State | Verdict |
|---|---|---|---|---|
| #4441 | 589b8aa3 | b95ac8c0 | Draft/blocked | PARTIAL/HOLD |
| #4377 | 38600951 | 9102f4cc | Ready/unstable | PARTIAL |
| #4391 | 2cba8f80 | 9102f4cc | Draft/blocked | HOLD |
| #4417 | d6ef2029 | 9102f4cc | Draft/blocked | PARTIAL |
| #4374 | 7c899f2c | be182669 | Draft/dirty | HOLD |
| #4115 | 42e4db26 | 5f49a680 | Ready/dirty | PARTIAL |
| #4416 | bca04912 | beb20c7e | Draft/blocked | HOLD |
| #4414 | 11ea5236 | 9102f4cc | Ready/clean | PARTIAL |
| #4286 | 91bbc949 | 7fee45d1 | Draft/blocked | HOLD |
| #3939 | b29b12cd | 976d59e0 | Draft/dirty | HOLD |

---

# Phase 2 compliance — CKR6 PRs #4441 and #4377 (views 01–03)

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4441
`589b8aa3837c7f440cb5e8cd43c5be33763df6f8` (supersedes Phase 1 `0d80ab98…`);
#4377 `38600951ab3000623f2985f84fde32ec650af4d3` (unchanged).
Static audit only; no code executed; zero runtime-verified edges in either PR.

## #4441 — PARTIAL / HOLD (Draft, blocked; do not treat as landed)

Aligned (source, at 589b8aa3):
- ChatGPT preflight = existing GitHub connector + default-branch Actions bridge;
  façade optional; no new MCP server, selector, worker, workflow, or credentials.
- ENFORCE startup gate is real: `_require_preflight` (`host.py:422`) always gates
  edit/run/spawn_worker in ENFORCE, ceiling ENFORCE prevents mode-lowering,
  correlated admitted `issue-start` (sufficient / complete-assessment not-needed)
  plus per-boundary `_verify_current` recheck (`host.py:461`).
- GREEN/PENDING/BLOCKED startup state distinct from post-commit mutation gate
  (`host.py:404`, `ckr6_startup_caller.py:257-268`); verified not-needed = GREEN,
  no worker dispatched.
- F2 newest-request race closed in source in both prewrite and host via shared
  `recheck_mutation_boundary` (`ckr6_mutation_gate.py:794`) as last read before
  receipt (`ckr6_actions_prewrite.py:212`) and before first write/worker
  (`host.py:519`); identical admitted tuple required.
- F4 worker slot: one-shot reservation before spawn, release only on proven
  pre-spawn mode refusal by the reserving caller; spawn failure stays burned
  (`host.py:637-650`, `journal.py:364-380`).
- F3: only immutable producer provenance cached exact-key in-memory; freshness
  checks remain per-operation (`host.py:485-495`,
  `ckr6_producer_verification.py:104-109`).
- F1: mutmut workflow allowlist includes 4441 (`.github/workflows/ckr6-lesson-delivery-mutmut.yml:15`);
  campaign targets cover the new checks.
- Activation OFF; fail-closed negatives; authority flags remain false.

Exact gaps:
1. Exact-head CI not green at audit time: 3 failures (CKR6 focused independent QA,
   CKR6 mutation boundary gate, Plan CKR6 refresh), 3 in progress (PR4441
   positive/negative mutmut, exact-ID baseline), aggregate gate skipped,
   1 of 31 check runs unreturned. Cause of failures not adjudicated here.
2. Head volatile (moved during Phase 1→2); re-pin and re-QA at final head.
   Body still describes LikeC4 admission-map files from `3e9322c` absent at head.
3. ChatGPT side remains procedural — direct connector writes uninterceptable
   (MISSING endpoint in view 01); no host trace binds result to coding context.
4. Residual race window by construction: admission linearizes at final
   population read; a newer request after it, or mode change after host's last
   read, is outside the read sequence (spawn path partially mitigates via
   reservation + mode recheck).
5. Repeat freshness reads per boundary (verdict + edit/run/spawn each re-verify);
   read-cost/rate-limit impact unmeasured.
6. No runtime proof: deployed host, Scheduler claim, provider delivery, worker
   effect all unverified; CI/mutmut ≠ execution.

Source proof: strong at pin for ordering/gating claims. Runtime proof: none.

## #4377 — PARTIAL (Ready, unstable; narrow scope aligned, landing not certified)

Aligned (source, at 38600951, unchanged from Phase 1):
- Diagnostics only: allow-listed finite refusal reasons, non-authorizing summary
  (`ckr6_actions_prewrite_summary.py:75`), `test admission_rc` before unchanged
  receipt guard (workflow `:65-72` at head); fail-closed ordering preserved.
- No change to producer, prewrite decision logic, receipt guard, Scheduler, host;
  connector+Actions boundary correctly stated, no MCP server.
- Summary sits in view 03 only; it neither grants nor checks admission.

Exact gaps:
1. `trusted-aggregate-pilot` pending / mergeable_state unstable at Phase 1 pin
   (not re-fetched this slice beyond head/state); landing not certified.
2. Base behind current main; refresh/re-QA needed. Allow-list coupling: summary
   reasons must stay exact vs `ckr6_actions_prewrite` reason codes — #4441 at
   589b8aa3 emits the same set (prewrite-ckr6-changed reused for recheck refusal),
   so coupling holds if #4441 lands first, but any future reason change must
   update both.
3. Sequencing race, host deployment, provider receipt explicitly unsolved by
   this PR (diagnoses refusal, does not fix producer/selector ordering).
4. Summary crash fails the step (fail-closed, diagnostic lost).
5. No runtime proof: no observed workflow run of the summary at this head in
   this audit; prior run evidence is pre-PR.

Source proof: strong for diagnostics-only claim. Runtime proof: none.

## Cross-PR

- No shared changed files between #4441 (30) and #4377 (3) at current pins.
- Shared coupling is `ckr6_actions_prewrite.py` semantics/reason codes (above)
  and the prewrite workflow invocation point.
- Views 01 and 03 largely exist on main; view 02 enforcement is #4441's real
  addition. Neither PR turns anything on.

---

# Phase 2 compliance — Independent QA #4391 / #4417 (views 04–06)

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4391
`2cba8f80a5ee8a3e74adafe5c79721918ff57cb4` Draft/blocked; #4417
`d6ef2029719af1cbf8dd8666fd8d0ca77d48fb51` Draft/blocked. Source ≠ runtime:
zero runtime-verified edges; no PR/repo code executed in Phase 1 or 2.

## #4391 — HOLD (source design PARTIAL-aligned)

Aligned in source: manual `workflow_dispatch(pr_number, expected_head_sha)`
only (YAML L9–L18 @2cba8f80), top-level `permissions: {}` (L20), admit/base/
head/assess jobs (L31/L70/L111/L152) with `needs` gates (L72/L113/L155),
head-only PR checkout (L132), read-only/no-secret/no-cache isolation,
exact-head + owner-assignment admission, judge/assessment with
`reusable_rule_proven: False`, dispatch provenance byte-equality +
double readback (`qualified_dispatch_run` L50), signer/store unchanged.

Exact gaps: Draft + merge conflicts (blocked); workflow absent from main so
dispatch is not an executable production route; no automatic dispatcher
(`v04_missing_dispatcher`, disconnected); no real dispatch run
(`v04_missing_real_run`); no deployed signer/store host (`v05_missing_host`);
no real signed record/readback (`v05_missing_real_record`); Phase 1 exact-head
check runs had CodeQL + CKR6 mutation boundary gate failures (combined status
re-fetched Phase 2 is `success` on 2 statuses only — AccessLint, Snyk — and
does not clear check runs or prove dispatch/signer operation).

## #4417 — PARTIAL (fail-closed gate aligned; learning activation HOLD)

Aligned in source: success-conclusion gate (event + API) and trusted
authoritative-aggregate certified-attempt gate in `inspect_completed_run`
(L56) / `_required_aggregate_ran` (L21) @d6ef2029; QA-v2 reuse via
`resolve_verified_qa_for_pr` instead of a duplicate seam; default disposition
unchanged, observation-only, never an eligible proposal; no new authority.

Exact gaps: Draft/blocked; aggregate skipped on its own Draft head (the gap
its gate treats as not-established); QA ports unwired in `main()`; no issuer,
assignment lookup, durable hosted store, or catalog (`v06_missing_catalog`);
hosted token sufficiency for status reads UNKNOWN; no hosted end-to-end run.

## Cross-PR seam — HOLD (unowned)

`resolve_verified_qa_for_pr` requires exact-type `AuthenticatedQAOutcomeReader`
(main `qa_v2_assignment_readback.py:48` @b95ac8c0); #4391's
`independent_qa_reader` (autonomous_cli.py:358 @2cba8f80) is a plain callable.
Modelled as `v06_wrapped_reader` + disconnected `v06_missing_adapter` with
**no arrow**. Neither PR owns the adapter. Source-defined incompatibility,
not a runtime failure.

## Publication authority — preserved, disconnected

Qualified review terminates at a staged `ckr6-learning-v1:` report with
`publication_authorized: False`. Publication is modelled only as disconnected
`v06_publication` (separate owner authority endpoint, MISSING grant/receipt).
Neither PR grants merge, publication, or activation authority.

## Remaining UNKNOWNs

Suite.sh / `qa_outcome_reader` / `qa_draft_readiness` exact lines, readiness
var value, #4417 hosted token sufficiency, main delta b95ac8c0→9102f4cc,
qualification-workflow YAML lines. Resolved Phase 2: #4391 status and
workflow/provenance/wrapper line numbers (see ledger-04-06.md).

---

# Phase 2 compliance — repair / Scheduler / Codespaces (#4374, #4286, #3939)

Pins: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`; #4374
`7c899f2cda2fe0e011acbc6ddef7ba6a36b5988c` Draft/dirty; #4286
`91bbc949d4b4a7fa9d2508a5e507910de3656ec4` Draft/blocked; #3939
`b29b12cd7ddb7300072c7cdd689477829dad9e5d` Draft/dirty. All bases predate main;
none refreshed onto it. No PR/repo code executed; no GitHub writes. Source-defined
≠ runtime: zero runtime-verified edges in views 07/08/11/12; green/static CI ≠
worker execution.

Re-fetch closing Phase 1 UNKNOWNs (MCP read, 2026-12-20, no 429): #4374 changed
files = 27 (full list in ledger scratch `pr4374-files.json`); #3939 = 24
(`pr3939-files.json`); #3939 commit status = success with AccessLint + Snyk only
(2026-12-09), so functional CI remains UNKNOWN. #4286 list also completed = 10
files; #4286 ∩ #3939 = ∅ (file-disjoint, no cross-reference).

## #4374 — HOLD (direction ALIGNED as proposed)

- Aligned: reuses canonical failed-repair admission, ModelGateway, Scheduler
  REPAIR claim and scoped publisher; no second matcher/Notion client/worker/
  publisher claimed; attempt-keyed journal replay; publication requires fresh
  owner grant, ModelGateway proof is not a grant.
- Gaps: Draft + dirty vs stale base; exact-head functional CI UNKNOWN (CodeQL/
  Analyze/AccessLint/Snyk only); owner-installed `/opt/agent-os/ckr6_host_bindings.py`
  ports missing (outside checkout); exact-head owner `/agent-os ckr6` request
  missing (`ckr6-request-missing`); protected host deployment, separate publisher
  process/credential/grant, Path B pre-selection checkboxes, and live
  red→repair→CAS→green canary all open per body. Body itself: keep Draft, full
  suite + canary not independently verified.
- Source vs runtime: head source PROPOSED; main admission/gateway SOURCE-DEFINED;
  nothing runtime-verified.

## #4286 — HOLD (direction PARTIAL/aligned, exact head red)

- Aligned: one shared pure `repository_identity.py` validator reused across
  admission/preflight/façade consumers; fail-closed Codespaces listing (bounded
  page, malformed/truncated population rejected); explicit scope discipline — no
  routing/CKR6/Scheduler/lease/merge/GitHub-write authority, not a second CKR6
  preflight (Actions bridge #4441 remains ingress).
- Gaps: Draft + blocked; exact head red (CKR6 exact-ID baseline failed ×2, one
  mutation-boundary run failed); body: tests not yet executed, Draft/HOLD;
  discovery-ownership unification (Scheduler ↔ execution-interface) and caller
  audit before deleting connector-native modules deferred; semantic overlap with
  #3939 host-custody vocabulary without cross-reference (files disjoint).
- Source vs runtime: head source PROPOSED; no live listing/custody receipt.

## #3939 — HOLD

- Aligned: typed host ingress (evidence freeze, dependency-readiness, custody
  capture, request construction, authorized-validation entry) on existing
  pilot/transport; HOST10 invariants consolidated test-only; durable terminal
  disposition in host-local lease adapter.
- Gaps: Draft + dirty vs old base `976d59e0`; exact-head functional CI UNKNOWN
  (CodeQL/Analyze + AccessLint/Snyk status only); body: no live run/readiness,
  D61 open pending qualified-host checks, current authorization, accepted
  custody, separately authorized live Gate2 receipt; do not merge per body.
- Source vs runtime: head source PROPOSED; HOST10 test-only; no live Codespaces
  run, custody acceptance, or Gate2 receipt.

## Cross-cutting (views 08/12)

Main Scheduler claim/reservation/retry/settlement/recovery guards are
SOURCE-DEFINED only. Internals source flags `runtime_verified=False`,
`cross_runner_claim_verified=False`, `provider_delivery_verified=False`,
`execution_authorized=False`; no managed DB or GitHub-native claim backend
implemented/deployed; independent local SQLite copies unsafe; deployment
boundary (host, DB file, shared vs local) UNKNOWN. Multi-host safety unproven.

No PR in this slice is ALIGNED-for-merge.

---

# Phase 2 compliance fragment — CKR2 slice D (views 09–10)

Pins unchanged: main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`;
#4115 `42e4db261b86ec4d5da5819a0152e5dc04419577` Ready/dirty;
#4416 `bca04912043ac0d953576c56420144e69a49cd96` Draft/HOLD;
#4414 `11ea523625e153206e77ac70432ddf8e93f6735d` Ready/clean.
Source proof and runtime proof are kept separate throughout; no PR here is
ALIGNED for merge, and none grants Notion write authority.

## #4115 — PARTIAL

- Source: aligned — narrow two-mechanism lesson-test matcher after structured
  applicability (`coding_knowledge_selection.py` L674–L703, L1452–L1459
  @42e4db26), reason registered in bridge basis classifier (L38, L568),
  qualification context reason (L148, L187), six inert catalog entries
  (`catalog.py` L1211–L1282, no Status/Surface), hard-negative/abstention and
  fixture admission→write→readback tests (not run here).
- Runtime: not proven — exact-head CI (Phase 1): CKR6 mutation boundary gate
  failure, `agent-os/trusted-aggregate-pilot` pending, 20 success / 5 skipped
  of 26; dirty vs current main; PR body stale vs live Ready state; no Notion
  write, activation, or delivery.
- Exact gaps: reconcile onto current main under single selector ownership
  (with #4416 decision — shared `_match_candidate`/bridge surface, semantic
  compatibility unproven by textual merge), green CKR6 gate + trusted
  aggregate, hosted QA at final head. Even merged, catalog entries authorize
  content only; publication needs separate owner `/agent-os notion-write`.

## #4416 — HOLD

- Source: plumbing/hardening aligned (parse-once request signals L1285/L1313,
  `_match_candidate` signature L1471–L1489, F1 12-token/25% restoration);
  **F2 generic-relevance semantics explicitly unsolved — five ordinary RED
  semantic acceptance tests remain failing at head** (noted only; not fixed,
  greened, or weakened here). F2 mechanism-qualification proposal is
  PROPOSED/NOT RATIFIED; #4054 blinded label protocol unratified.
- Runtime: not proven — exact-head CI (Phase 1): `Run validation plan` +
  CKR6 mutation boundary gate failures, aggregate gate skipped (12 success /
  14 skipped / 2 failures of 28); mutation pass is historical-only on
  superseded code.
- Exact gaps: #4026/#4054 ratified F2 policy/labels, then implementation
  satisfying the five RED cases unchanged; green exact-head CI; mutation
  requalification at final head; #4115 combined-selector qualification;
  independent applicability/provider evidence. Draft/HOLD is correct.

## #4414 — PARTIAL

- Source: aligned — single LL-39 Supporting Cases update entry
  (`ckr6-ll39-supporting-cases-20261218`, `catalog.py` L1348–L1357
  @11ea5236), no protected fields, no selector change; selector fixture tests
  (positive/near-miss/metadata-only/retrieval-failure/orchestrator; copied
  LL-39 row, not live Notion proof; not run here).
- Runtime: not proven — entry not on main; live LL-39 revision/eligibility
  unverified; no owner notion-write command or readback evidenced.
- CI update (this slice): exact-head check runs re-fetched 2026-12-20 via MCP
  `pull_request_read get_check_runs` — **36 runs, 20 success, 16 skipped,
  0 failures**, incl. CKR6 mutation boundary gate and aggregate gate success.
  Phase 1's UNKNOWN (HTTP 429) is superseded for CI only. Workflow-observed;
  not runtime proof and not merge/publication authority.
- Exact gaps: owner merge call; then separate owner
  `/agent-os notion-write ckr6-ll39-supporting-cases-20261218 LL-39
  <exact-live-revision>` with exact readback. Note catalog-tail textual
  collision risk with #4115's entries if both land; combined catalog must
  re-verify duplicate scan, entry validity, relevance qualification (all
  seven entries), and #4414 fixture expectations against any combined
  selector (#4416 refactors the structured-applicability path LL-39 uses).

## Cross-PR

- #4115 × #4416: semantic, owner-gated overlap on
  `coding_knowledge_selection.py` + `lesson_activation_bridge.py` (shown in
  view 09: both bind into `_match_candidate`).
- #4115 × #4414: catalog-tail append collision; semantically independent.
- #4416 × #4414: no shared files; indirect via structured applicability.
- Merging any of these grants NO Notion authority; the protected writer path
  on main (admission → runner → writer → exact readback) requires the
  separate owner command endpoint, disconnected in view 10.
