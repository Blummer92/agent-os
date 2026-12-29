# PR #4417 — Architecture QA, supersession and evidence ledger

**Status:** Draft; non-authorizing; GitHub-hosted Actions only.  
**Source:** independent Claude Code Ubuntu **read-only** architecture review reported December 18, 2026.  
**Review verdict:** **SUPERSEDE original design**. This PR branch is being revised in place to remove its duplicate finding schema, dead review key and duplicated CI harness.  
**Repository:** `Blummer92/agent-os`; base `beb20c7e9ad06773ebecc69a04873ce7fc33448d`.  
**Issue:** [#4269](https://github.com/Blummer92/agent-os/issues/4269) is **not publication authorization**.

## Decision and architecture

The GitHub-hosted `qa_draft_readiness` job already verified exact source-run and PR binding, but did not provide an independently issued lesson finding. The original PR added a new `agent-os-independent-learning-finding-v1` envelope, two authentication callbacks, five duplicated learning decision strings and a `ckr5-review-` label with no consumer.

Claude's architecture QA determined that model should **not** be merged. The existing components are the source of truth:

- `agent_os_execution_service.ckr6_production.qa_attestation.AuthenticatedQAOutcomeReader` authenticates QA-v2 records with an issuer key and independent exact GitHub run/job, PR head, issue and owner grant readbacks.
- `agent_os_execution_service.ckr6_production.learning.VerifiedEngineeringOutcome` is the established typed outcome; `EngineeringLearningIntake.after_task` strips any producer-declared lesson catalog completeness and performs independent CKR5 capture and decision.
- `lesson_learning_loop.capture_lesson_candidate` and `learning.lesson_decision` already compute learning qualification; do not repeat their logic in the Actions probe.
- `scripts.agent_os_notion_lessons_write.lesson_approval.draft` and reviewed enrollment remain the existing future proposal paths, under separate authorization. The protected journal event identity begins `ckr6-learning-v1:`, not `ckr5-review-`.

The revised PR **does not install or pretend to authenticate an issuer**. The currently shipped Actions job supplies no protected `read_verified_qa` port and continues returning `independent-lesson-finding-unavailable`. An optional typed, read-only observation port accepts only an already verified QA-v2 outcome from a future independently provisioned adapter. Such a type is **not itself** proof of source authenticity; the adapter must independently resolve original assignment identity, use the signed reader and revalidate grant/head/run/job. The probe never declares a lesson reviewable or published.

## Dec 20 independent QA follow-up

- **Required aggregate.** A Validation Gate run concludes `success` even when its aggregate job is skipped, which happens on every Draft PR run. The probe now also requires the newest trusted `agent-os/authoritative-aggregate` commit status on the exact head to be `success` and to certify this run attempt, using `scripts/agent_os_required_check` (`select_trusted_status`, `certified_attempt`). Otherwise it returns `required-aggregate-not-established`. The probe token may read only `/commits/<40-hex head>/statuses?per_page=100` in addition to its earlier paths.
- **Authenticated reader reuse.** #4422 is on `main`, so the optional `read_verified_qa(pr, head)` callback and its restated field checks are removed. The probe takes `read_assignment_for_pr` and `qa_reader` and calls `resolve_verified_qa_for_pr` from `qa_v2_assignment_readback`; the reader must be an `AuthenticatedQAOutcomeReader`. Tests use #4422's disposable signed-store fixtures. `main()` still passes neither port, so production behavior stays `independent-lesson-finding-unavailable` after a qualifying run.
- Statements below about `read_verified_qa` describe the earlier revision of this PR.

## Claude findings — disposition

| # | Architectural challenge | Remediation or decision | Status |
| --- | --- | --- | --- |
| 1 | No production independent QA issuer supplied to Actions | No false positive; source stays absent/default-off | **OPEN external prerequisite** |
| 2 | Duplicate learning-finding schema and producer-supplied catalog completeness | Deleted `qa_finding_handoff.py` and all new `_DECISIONS`, `_FIELDS`, review records; do not accept producer claimed completeness | **FIXED** |
| 3 | `authenticate_attested(record) -> bool` can be a self-attested `True` | Removed boolean callback; optional `read_verified_qa` returns existing `VerifiedEngineeringOutcome` (requires separately authenticated trusted provider) | **CODE FIXED; issuer OPEN** |
| 4 | Completed but failed/cancelled Validation Gate run could be treated as eligible | Require `conclusion == success` in both event notice and independently fetched run before any optional QA read | **FIXED** |
| 5 | `review_key` had no durable consumer and wrong event-key family | Removed entire `ckr5-review-` identifier; no proposal eligibility or persistence is asserted | **FIXED misleading output; persistence OPEN** |
| 6 | Original two-read only compared mutable record bytes, not head or grant | Existing QA-v2 reader does grant/head/readback; optional probe re-reads current PR head and typed outcome before reporting observation | **PARTIALLY FIXED; host source OPEN** |
| 7 | Duplicated decisions, schema, one-off mutation runner and workflow | Deleted PR-specific mutation runner/workflow and old suite; retained existing QA and CKR5 components; no shared-CI owner edits | **FIXED local duplication** |
| 8 | 520 mutation kills prove neither issuer nor end-to-end correctness | Preserve historical evidence as explicitly superseded; require new exact-head validation and independent live-integration proof | **OPEN evidence qualification** |
| 9 | Wrong next building block without issuer/store | Keep the replacement minimal and default-off; design GitHub-hosted verified issuer/storage as separately authorized follow-up | **DEFERRED architecture dependency** |

**Note:** The full Claude 10-finding/N1–N12 plan remains on `agentosumbuto` at `/home/agentos/.claude/plans/role-you-are-an-virtual-umbrella-of-b38cc2d2-0f91-43fb-af64-7e90e55faab3.md`. This ledger is based on the nine findings pasted into the chat and independently inspected repository source; it does not claim to have read unseen sections of that local file.

## Scope of superseding changes

1. `scripts/agent_os_notion_lessons_write/qa_readiness.py`: require a successful workflow-run **event and authenticated GitHub API readback**; remove the duplicate finding schema port and review key; optional typed QA-v2 port, rechecking PR/head and unchanged outcome; **no learning decision or writer**.
2. `tests/agent_os_notion_lessons_write/test_qa_readiness.py`: refusal regressions for failure/cancelled/skipped/unknown conclusions both before and after API read; typed QA-v2 contracts, mismatch, replay drift and unavailable reader.
3. This ledger: explicit verdict, issue ownership, historical mutation evidence and outstanding runtime prerequisites.

Removed from PR branch: `qa_finding_handoff.py`, `test_qa_finding_handoff.py`, `scripts/quality_ci/ckr5_pr4417_mutmut.py`, `.github/workflows/ckr5-4417-positive-negative-mutmut.yml`. No shared CI helper, publisher, scheduler, catalog or validation workflow was changed.

## Historical CI mutation qualification — **no longer applies to revised source**

Original mutation campaign ran on the **superseded** `qa_finding_handoff.py` and `qa_readiness.py` functions.

| Head | Positive killed/survived | Negative killed/survived | Source |
| --- | --- | --- | --- |
| `7f30804966f8083e51d7de3f1708d9bcd5e781cf` | 122/37 | 337/27 | [Run 50351842440](https://github.com/Blummer92/agent-os/actions/runs/50351842440) |
| `cb61bf2ce0e1bd8fb907e1367c75207e98087448` | 156/3 | 363/1 | [Run 50352280845](https://github.com/Blummer92/agent-os/actions/runs/50352280845) |
| `204daf2dd8098ecb23cdac39657918880b896393` | 156/0 | 364/0 | [Run 50353019584](https://github.com/Blummer92/agent-os/actions/runs/50353019584) |

Final superseded-run artifacts: [positive 17251697268](https://github.com/Blummer92/agent-os/actions/runs/50353019584/artifacts/17251697268) and [negative 17252561320](https://github.com/Blummer92/agent-os/actions/runs/50353019584/artifacts/17252561320). This was **520 tool-reported kills for four former function targets, not proof of architecture or all-repository coverage**. It cannot be carried forward as a zero-survivor claim for the replacement code, because the source and selected target set changed.

Local mutmut 3.10.0 runs on the replacement code (not hosted CI, author-run): at `36a4e6b0d3acc1e1697e69d2ff4379381f3122fc` positive 106/0 and negative 377/0; at `6d75fca856fdd8a849a9b344b392a8088be349ad`, after the shared PR-head check below, positive 105/0 and negative 343/0. Tests: `tests/agent_os_notion_lessons_write/test_qa_readiness.py`.

## Refactor and reuse inventory

| Component | Decision | Rationale |
| --- | --- | --- |
| QA-v2 `AuthenticatedQAOutcomeReader` / `VerifiedEngineeringOutcome` | **REUSE**; authenticate independently before calling Actions port | Existing MAC, run/job/current head and original-assignment verifications |
| CKR5 `capture_lesson_candidate` / `lesson_decision` | **REUSE later** inside the protected intake | Prevent a second source of truth and producer-controlled existing-catalog completeness |
| `EngineeringLearningIntake` and `ckr6-learning-v1` event identity | **REUSE later** for durable idempotency | Event keyed by repository, assignment and event, not mutable proposal text |
| `lesson_approval.draft` / reviewed enrollment | **REUSE later** for review and authorized publication | Never invent a new PR-comment format or let read-only ingress publish |
| `select_trusted_status` / `certified_attempt` (`scripts/agent_os_required_check`) | **REUSE** for the required-aggregate check | The aggregate gate and merge applicability already trust this status selection; no second status parser |
| Two live PR-head rechecks in `inspect_completed_run` | **MERGED** into `_pr_head_current` | Same six conditions; one place to change, 34 fewer negative-lane mutants |
| `qa_finding_handoff.py` | **DELETE** | Unsupported second record schema and fake review identifier |
| PR4417 one-off mutmut runner/workflow | **DELETE** | Duplicates shared CI infrastructure; future campaigns belong with common CI owner |
| Additional publisher/journal/scheduler implementation | **DO NOT ADD** | Tab 1/3 ownership and missing GitHub-hosted durable issuer design |

## Required gates before live learning

1. A real **independent QA issuer** with original signed outcome, stable assignment identity and verification key or approved asymmetric/OIDC equivalent accessible to GitHub-hosted runners (never a PR-controlled self-attestation).
2. A qualified **durable GitHub Actions-accessible store**, restart/replay, currentness/revocation checks and protected owner authorization. No ephemeral runner filesystem or unreviewed artifact is durable authority.
3. An independent **complete trusted existing-lesson catalog**; the worker cannot provide or assert completeness.
4. Separate **review/proposal persistence** via existing owner-approved GitHub PR comment or reviewed enrollment, with replay-safe identity and no duplicate proposal.
5. A real hosted end-to-end QA event, authorized proposal, separate publishing grant, canonical Notion readback and later verified lesson use by a different task.
6. Verify exact-head CI for the **revised PR**; it must stay Draft and unmerged while the hosted integration is unavailable.

## Operational boundaries

GitHub MCP manages repository operations and GitHub Actions runs validation and the intended hosted integration. `agentosumbuto` is testing/Claude QA only. This PR neither enables Notion secrets nor publishes, activates, or merges a lesson. Maintain fail-closed defaults.

**Current post-revision CI status:** to be read from GitHub Actions for the latest PR head; no old mutation result may be described as current.

## December 20 follow-up: final-boundary status revocation regression

**Source parent:** `66aa9c22255631768af32a9994768b939a3cbf6a`. **Scope:** observation-only CKR5; no issuer, scheduler, publisher, grant or Actions workflow changes.

- **F-4417-01 implementation:** `inspect_completed_run` now repeats the existing canonical `_required_aggregate_ran` check after authenticated QA-v2 read and the live PR-head recheck. A failed, absent, pending, wrong-attempt, wrong-run, or untrusted status after QA returns `independent-qa-evidence-changed`. A provider read failure returns `independent-qa-evidence-unavailable`. Both are non-authorizing.
- **Regression added:** stateful success-before-QA / bad-after-QA cases for newer trusted failure, pending, missing status, wrong run, wrong attempt, untrusted and malformed status; read-failure refusal; and the unchanged success control requiring **two exact-head aggregate reads**. The tests use the existing disposable signed QA-v2 fixture rather than a new signing scheme.
- **Evidence qualification:** new local or hosted test outcome **not yet asserted** by this source edit. Previous [run 50689060001](https://github.com/Blummer92/agent-os/actions/runs/50689060001) failed in unrelated workflow-scheduler test completeness: 4093 pass, one unallowlisted `test_rlimit_nproc_caps_fork` skip. Scheduler ownership is separate; do not dilute the skip/coverage gate here.
- **CKR6:** pre-edit `issue-start` [request 7896187721](https://github.com/Blummer92/agent-os/pull/4417#issuecomment-7896187721) received a trusted `not-needed` no-applicable-lesson result [7896206632](https://github.com/Blummer92/agent-os/pull/4417#issuecomment-7896206632). A code commit requires its own exact-head CKR6 recheck before claiming current mutation admission.
- **Lesson:** [proposed candidate 7896206694](https://github.com/Blummer92/agent-os/pull/4417#issuecomment-7896206694) is awaiting independent QA and novelty/approval. No canonical Lesson ID, Notion write, approval or later lesson reuse is claimed.

**Disposition remains HOLD** pending exact-head CI/negative mutation results, external Scheduler failure resolution, independent QA, protected issuer/store and trusted catalog prerequisites. No change in merge or publication authority.

## December 21 follow-up: F-4417-06 publisher/consumer attempt URL

**Source parent:** `b75597041152a3ea9bdae73b942c1ec40346487b`. **Scope:** the `agent-os/authoritative-aggregate` status `target_url` only; no change to the trusted publisher binding, ruleset, status context, issuer, grant or publication path.

- **Cause:** both Validation publish steps posted `/actions/runs/<run>`. The canonical `certified_attempt` (used by CKR5 and by App-certified merge consumers) accepts only `/actions/runs/<run>/attempts/<attempt>`, so live trusted status `62129170979` certified no attempt and the probe returned `required-aggregate-not-established`.
- **Fix:** the pending and terminal steps post `/actions/runs/${{ github.run_id }}/attempts/${{ github.run_attempt }}`. They keep one identical expression, so the terminal step's own-pending ownership check is unchanged. The GitHub Actions publisher stays the bound source.
- **Contract test:** `tests/agent_os_notion_lessons_write/test_qa_readiness_publisher_contract.py` renders the workflow's `TARGET_URL` for real run `50691610616` attempt 1 and replays the real run, PR and commit-status readbacks for this head. As returned by GitHub the probe refuses; with the URL the workflow now publishes it passes ingress (stopping at `independent-lesson-finding-unavailable`, since the hosted probe has no QA ports). Re-run attempt, other run, pending-only, skipped aggregate, untrusted or wrong-id publisher, other repository and newer failure stay refused. The test fails on the parent workflow (2 of 11).
- **Local evidence (not hosted):** 108 + 11 readiness tests pass. Targeted text mutants: positive (publisher URL) 7/7 killed, negative (consumer certification) 7/7 killed, 0 survived. mutmut was not run; the broad current-head CKR5 campaign remains open (F-4417-04).
- **Still to prove live:** a Validation attempt on the new head must publish the attempt URL and CKR5 must accept it. A new exact-head CKR6 request is needed after this commit.
- **F-4417-07 (documented, not changed):** the probe's result is a point-in-time observation. Run, PR, status and QA-v2 state are separate reads with no shared snapshot; the aggregate and head are rechecked after QA, but any later action boundary must make its own currentness check and may not rely on this result.
