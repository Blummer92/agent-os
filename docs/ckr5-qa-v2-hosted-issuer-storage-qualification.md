# CKR5 QA-v2 issuer + cross-run durable storage qualification (Tab 4)

**Status:** DEVELOPMENT / HOSTED CI-ONLY / NO PRODUCTION ACTIVATION.  
**Date:** 2026-12-18.  
**Source base:** `main@beb20c7e9ad06773ebecc69a04873ce7fc33448d`.  
**Authority:** NONE. This document, a passing GitHub Actions job and issue #4269 do not authorize lesson publication, a QA issuer, storage deployment, protected secrets, or Scheduler execution.

## Mission and architectural decision

Reuse the existing **independent QA-v2** signing/verification protocol and protected record-store contract. Qualify the missing PR/head → original task identity lookup with a read-only adapter and test positive, forged, restart and replay paths in GitHub-hosted Actions.

This is a bridge **contract**, not a live issuer or a deployed durable service. The adapter is `resolve_verified_qa_for_pr(pr, head, *, read_assignment_for_pr, qa_reader)`. It only returns the existing `VerifiedEngineeringOutcome` or `None`. It cannot stage a lesson, resolve catalog completeness, post comments, publish, activate, create a grant, or retry execution. Until a protected provider independently supplies its two ports, the adapter remains inert.

### Existing components reused (no new schema or issuer)

| Existing source | Reused authority | Limitation |
| --- | --- | --- |
| `ckr6_production/qa_attestation.py:AuthenticatedQAOutcomeReader` | MAC, exact live PR head, owner original grant, linked issue, QA workflow run and job, original record re-read | Its signing/verification key and independent ports are protected-host resources. Nothing in this PR provisions them. |
| `ckr6_production/qa_producer.py:ProtectedQARecordStore` | Existing atomic `BEGIN IMMEDIATE` plus insert-once `(assignment_id,head_sha)`, digest, no overwrite | A SQLite file survives restarted processes on **one shared persistent disk**, not separate isolated GitHub-hosted runners. |
| `ckr6_production/qa_producer.py:attest_independent_qa` | Existing signer and independently authenticated assessment; duplicate record is idempotent, changed record conflicts | Must run in a separately authorized credential-isolated issuer, never a candidate PR job. |
| `ckr6_production/learning.VerifiedEngineeringOutcome` | Established result type | A Python type by itself is **not** authenticity; protected reader must produce it. |
| `scripts/agent_os_notion_lessons_write/qa_readiness.py` in Draft #4417 | Optional read-only `read_verified_qa(pr,head)` seam and failed CI refusal | #4417 is unmerged. This PR does not modify that file or wire a real provider. |
| `lesson_learning_loop.capture_lesson_candidate`, `learning.lesson_decision`, `lesson_approval.draft`, `reviewed_enrollment.py` | Existing downstream learning and reviewed publication interfaces | Out of scope; no proposal or Notion write. |

## The selected minimal integration shape

```text
GitHub-hosted Actions (main-owned, credential-isolated; NOT candidate PR code)
    |
    +-- verify run/attempt/PR/head status from authenticated GitHub source
    +-- protected assignment index: (PR, exact head) -> original authorized task ID
    +-- existing AuthenticatedQAOutcomeReader(task ID)
           |
           +-- original signed QA-v2 record from one protected immutable store
           +-- independent owner, QA job/run and head rechecks
    |
    +-- resolve_verified_qa_for_pr(...) -> VerifiedEngineeringOutcome | None
    |
    +-- existing CKR5 intake (future separate admission) -> reviewed proposal
```

The new lookup is a **hint**, not a grant. The signer/reader independently validates assignment, repository, issue, PR, head, QA source and unchanged signed record. A second lookup and a second complete QA read refuse drift. The hosted workflow in this PR has `contents:read`, a clean exact-head checkout, **no secrets**, no OIDC identity and no persistent storage access. It tests the contract with a disposable synthetic key and fake GitHub readbacks only.

## Durable-state options and qualification status

| Candidate | Reuse | Cross-run outcome | Decision |
| --- | --- | --- | --- |
| A. One protected SQLite file on an independently managed persistent volume, with a separately credentialed QA service | Direct reuse of `ProtectedQARecordStore` and `qa_outcome_reader` | Atomic insert-once only if **all** issuer/reader processes access exactly the same durable filesystem; no direct ephemeral Actions runner mount shown | **Best existing-source reuse, NOT DEPLOYED**. Requires an authenticated fixed-purpose service/transport and restart/reattach readback. PR #4420 qualifies a Scheduler disk separately; it is not automatically a QA store. |
| B. Managed transactional database accessed by GitHub-hosted trusted workflows using short-lived scoped identity | Reuse QA-v2 signed record format, typed reader; implement storage adapter | Could support server-side insert-once and restart if provisioning and transaction semantics are proven | **Unqualified alternative**; requires review of grants, conditional write semantics and key custody. |
| C. GitHub-native signed record in protected ref / exact content, written by an isolated issuer and read by a main-owned trusted workflow | Reuse GitHub OID ref readback/CAS patterns; avoid separate managed DB | Requires protected namespace, immutable signed blob, conditional create and access-control proof; a public PR token must not forge or replace records | **Unqualified alternative**. An artifact, comment, workflow success or unprotected ref is NOT an authoritative store. |

**No storage option has passed a real independent-run acceptance test.** Do not call Option A/B/C production-qualified. Do not combine this QA disk with another team's Scheduler ownership without explicit agreement.

## CI qualification — what it proves and what it does not

Workflow: `.github/workflows/agent-os-qa-v2-readback-qualification.yml`; `ubuntu-latest`; exact PR head; two independent test **jobs** for positive and negative tests. All source changes are in this Tab 4 branch and tests operate entirely on temporary synthetic data.

Positive:
1. Use real `attest_independent_qa` to store a signed QA-v2 record after fake independent run/job/owner checks.
2. Resolve the original assignment through the new adapter and return the **real existing type**, not an invented finding schema.
3. Confirm no new record or write permission is created by observing.
4. Reopen `ProtectedQARecordStore` against the same file.
5. Start a second Python interpreter, reconstruct the real reader, and verify the signed record after **process** restart.
6. Confirm repeated identical attestation returns `qa-already-attested`.

Negative:
1. Missing key/store/provider or forged signed record must never verify.
2. Revoke owner approval, change linked issue/PR head, use the wrong QA job/run, fail/cancel validation, or drift assignment lookup: refuse.
3. Same task/head with conflicting verdict must not overwrite the first record.
4. **Split-brain counterexample:** two separate runner-local SQLite databases both accept the same attestation as new. Therefore this campaign does **not** prove cross-run global uniqueness.

**Hosted CI test success is source-defined and synthetic evidence.** It is not real GitHub independent QA run evidence, an installed provider, successful cross-run persistence, a Notion write, or demonstrated lesson reuse.

## Required real admission gates (HOLD)

1. Establish an owner-approved **main-owned independent QA workflow** (PR #4391 is still Draft) with a complete signed issuer record, pinned true run+job identity and independent, non-PR-controlled original assignment mapping. Do not read a worker's “verified” flag.
2. Choose and provision one **protected durable store** across independent hosted executions. Prove concurrent insert-one, process restart **and independent runner** readback, crash-before-receipt, conflicting signature, grant revocation and bounded retry refusal; no per-runner SQLite.
3. Qualify GitHub-hosted key custody and the trust channel: main-controlled trusted code, short-lived scoped identity or approved separate service, independent source and no disclosure to PR jobs. The current QA reader uses **HMAC**, so simply copying its key into an untrusted job is disallowed; asymmetric verification would be a separate reviewed protocol change.
4. Supply a protected `read_assignment_for_pr(pr,head)` using original authorization, not a PR title/body/comment or an Actions artifact. Independently read the assignment again before admission.
5. Independently approve wiring to #4417's main-owned `qa_readiness` and existing `EngineeringLearningIntake`, verifying trusted complete catalog; no duplicate `decision` schema or `ckr5-review` key.
6. Qualify a durable reviewed proposal and replay-safe event key through **existing** `ckr6-learning-v1:` and `lesson_approval.draft` or existing reviewed enrollment flow, then separately authorize actual publication and readback.
7. Real end-to-end: exact authorized assignment, independent QA result, review, bounded Notion write, restart-safe replay and later CKR6 retrieval/use on another task.

## Parallel-owner protection

- Tab 1 / #4418–#4421 owns Scheduler durable state, GCE VM and claims; this PR does not edit those sources or cloud resources.
- Tab 2 / #4416/#4115 owns CKR2 selection and lesson activation; no edits.
- Tab 3 / #4374/#4391 owns QA producer, CI reader and protected publisher; no edits to its code.
- Tab 4 / #4417 owns observational CKR5 handoff; this PR adds a separate optional adapter, tests, and this qualification record.
- All deployment and publication switches remain **OFF**; Draft, non-merging until independent live proof and owner decisions.

## Outcome

**Architectural source choice:** reuse the existing QA-v2 issuer, store, reader and CKR5 intake, with only a protected assignment-ID lookup adapter. **Source/hosted simulation can pass while real activation stays BLOCKED.** This distinction is an acceptance result, not an implementation failure.

## First hosted qualification result — 2026-12-18

**Head tested:** `7d8ecf5a8ab2a6f019a670a084b58008768a8a0a`.  
**GitHub-hosted run:** [50361891371](https://github.com/Blummer92/agent-os/actions/runs/50361891371); both scoped jobs **SUCCESS**.  
**Positive lane:** 5 passed, 27 deselected, JUnit [17254209930](https://github.com/Blummer92/agent-os/actions/runs/50361891371/artifacts/17254209930).  
**Negative lane:** 27 passed, 5 deselected, JUnit [17254723516](https://github.com/Blummer92/agent-os/actions/runs/50361891371/artifacts/17254723516).  
**Totals:** 32 selected tests passing; no production readbacks, storage deployment, OIDC identity, secret or Notion write. `pytest -k positive` and `pytest -k negative` were separate hosted jobs. Exact tested code head is recorded above; a later documentation-only commit requires its own exact-head validation.

**Observed architecture result:** the existing signed QA-v2 protocol authenticated the positive fixture; the same protected SQLite file survived a fresh Python interpreter; repeated identical attestation did not create a second record; conflicting attestation and fake MAC were refused. Most importantly, two **different** runner-local SQLite stores both accepted the record as first insertion. This **disproves** any claim that ephemeral GitHub-hosted local SQLite alone guarantees cross-run uniqueness. Live trusted storage remains unqualified and blocked.

## PR #4422 — comprehensive GitHub-hosted mutmut and code reuse ledger (2026-12-18)

**Scope:** The sole new production function, `scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback.resolve_verified_qa_for_pr`, including every generated mutation in that function. No existing QA-v2 signer, protected host, Scheduler, other tab's implementation or Notion publisher was modified or mutated. The **two lanes exercise the identical exhaustive mutant set** with the complete regression suite, preceded by separate positive/negative behavioral smoke checks: mutation results are not two disjoint sets of production mutations.

**CI-only execution:** `.github/workflows/agent-os-qa-v2-pr4422-mutmut.yml`, `ubuntu-latest`, pinned `mutmut==3.10.0`, disposable `git archive` exact-head source, import guard that requires the instrumented adapter to be loaded, canonical/isolated JUnit identity comparison, every surviving mutant's name/diff exported, and no repository-write permissions/secrets. The production source is never replaced on the checked-out working tree.

| Campaign | Exact tested head | Lane | Distinct target mutants | Killed | Survived | Evidence |
| --- | --- | --- | ---: | ---: | ---: | --- |
| First harness attempt | `ab8072bcc0c83189dae386b02cfdb2f4abd4b2ac` | Both | 0 — harness import failed before generation | 0 | N/A | [Run 50362880478](https://github.com/Blummer92/agent-os/actions/runs/50362880478) |
| First complete | `781f322ba299259dd0e5418613a482535c4aa2e0` | Positive | 57 | 41 | **16** | [Positive artifact 17256341409](https://github.com/Blummer92/agent-os/actions/runs/50363023441/artifacts/17256341409) |
| First complete | same | Negative | 57 | 41 | **16** | [Negative artifact 17255757746](https://github.com/Blummer92/agent-os/actions/runs/50363023441/artifacts/17255757746) |
| Remediated | `86ee6b95c4350d4d35e1d60947b1d8bb98d8bb09` | Positive | 57 | **57** | **0** | [Positive artifact 17256368621](https://github.com/Blummer92/agent-os/actions/runs/50363394299/artifacts/17256368621) |
| Remediated | same | Negative | 57 | **57** | **0** | [Negative artifact 17254564782](https://github.com/Blummer92/agent-os/actions/runs/50363394299/artifacts/17254564782) |

**Exact-head mutation run:** [50363394299](https://github.com/Blummer92/agent-os/actions/runs/50363394299), **SUCCESS for both lanes** at the remediated code head above. Both downloaded artifact `summary.json` files were checked: `generated=57`, `counts.killed=57`, `survivors=[]`, `zero_survivors=true`, `all_targets_generated=true`, and `baseline_tests=46`; both `survivor-diffs.txt` files are empty. Canonical and isolated JUnit inventories independently match 46 passing tests each, per lane. This means **57 distinct mutations, tested in both lanes (114/114 lane results killed)**, not 114 distinct mutations.

### Survivor analysis and targeted remediation

| First-pass survivor group | Actual observed issue | Added regression / action | Outcome |
| --- | --- | --- | --- |
| Pre-read guard Boolean operators (mutants 1, 2, 5) | `or` → `and` still returned None eventually, but invoked a protected lookup for malformed identity or invalid reader | Verify malformed PR/sha/reader **never calls** the protected assignment lookup | Killed |
| PR minimum/maximum boundaries (9, 10, 11, 12) | Existing tests covered ordinary PR 4192 and invalid values but did not admit genuine signed records at PR 1 or 9,999,999, nor enforce non-invocation at forbidden limits | Real QA-v2 signing/reading at both legal edges, and pre-reader refusal at 0/10,000,000 | Killed |
| Lookup argument binding (22, 23, 47, 48) | Loose callback fixture ignored the PR/head arguments on first and second lookup | Exact parameter assertion on **both** protected assignment reads | Killed |
| Bounded task ID (26) | Changing `or` → `and` could still return None only after reaching the trusted reader with an invalid task ID | Monitor the signed reader and require **zero calls** for malformed task IDs | Killed |
| Typed outcome binding (33, 36, 37) | The current signed reader normally returns correct types and identities, masking defensive adapter branch mutations | Inject typed-but-mismatched assignment/repository and untyped matching-looking response; require refusal | Killed |
| Second authenticated read (54) | An untyped second response with permissive equality could bypass the changed logical operator | Inject an untyped equal-comparator on second read; ensure refusal | Killed |

**Source changes:** The production `resolve_verified_qa_for_pr` refusal guards were preserved unchanged. Remediation added 14 executing parametrized/boundary cases (32 → 46 baseline tests), removed one unused test import, and **reused** the existing `attest()` helper with a `pr` override rather than copying QA signing setup for edge cases. All candidate reader substitutions are test-only and synthetic; they are not evidence that such a writer or issuer exists in the deployed host.

### Code reuse, deletion and refactoring conclusions

1. **Reuse, not rewrite:** `AuthenticatedQAOutcomeReader`, `qa_outcome_reader`, `ProtectedQARecordStore`, `attest_independent_qa`, `VerifiedEngineeringOutcome` and canonical GitHub authentication are the only runtime evidence owners. The adapter adds no second verification schema, key format, journal, Scheduler or Notion writer.
2. **Shared mutation infrastructure reused:** `scripts.quality_ci.mutmut_campaign` supplies the unchanged shared `IMPORT_GUARD`, `classify_results`, and `verify_baselines`; the PR-specific wrapper supplies only the other-package source mirror, target selection and evidence formatting. Avoid changing shared CI owner code while its separate campaigns are active.
3. **Real cleanup completed:** Removed the unused `os` import from the test suite; changed the already existing synthetic `attest` helper to accept a PR override instead of duplicating signing fixture code. No behavioral production simplification is justified by the survivor diffs.
4. **Potential later consolidation:** The PR-specific `prepare` and `report` orchestration still duplicates some code from shared `mutmut_campaign.py` because its campaign normalization assumes an `agent_os_execution_service` module under `src`. A **shared-CI-owner** change can generalize that harness for `scripts.*` packages after #4401 and other active campaigns finish; do not introduce a conflicting global refactor here.
5. **Do not delete protective reads:** The second assignment lookup and second `AuthenticatedQAOutcomeReader` call are **deliberate drift controls**, not removable duplicate logic. Likewise the adapter's exact type and identity binding check protects the downstream trust boundary; the signed reader already corroborates those claims independently.
6. **Not proven by this campaign:** Tool-reported kills may include pytest exceptions rather than assertion-specific failures. The import guard and matching clean baselines rule out many accidental instrumented-target bypasses, but this is not an assertion-only mutation certificate. This does not qualify cross-run durable storage, a live issuer, network credential isolation, Notion publication or CKR6 lesson reuse.

**Current boundary:** The tested code head has no target survivors in either CI lane. Updating this ledger moves the PR to a **documentation-only new head**; the same campaign must be observed at that new exact head before reporting present-head qualification. PR remains Draft, unmerged, no production issuer or storage activation.

## ChatGPT situational QA — source-level adversarial scenarios (2026-12-18)

**Scope:** PR #4422's **read-only** adapter and existing synthetic QA-v2 fixture ports only. No live issuer, Notion, cloud, production Scheduler or protected GitHub mutation. The exercise attempts to break the evidence-preservation and exact-currentness contracts, not authorize an autonomous writer.

### Confirmed red test evidence — SQA-01, SQA-02, SQA-03

**Failing test head:** `e61445598596033530bea6f65aacba6cce3456df`.  
**Hosted readback QA:** [run 50364558174](https://github.com/Blummer92/agent-os/actions/runs/50364558174) failed in the expected new adversarial cases.

**SQA-01 — Cached outcome changes between reads (CONFIRMED, fixed in source):** The bridge compares `original` and `repeated`, but `VerifiedEngineeringOutcome` is only shallowly frozen; its `candidate` dictionary remains mutable. A synthetic protected-reader callback reused a single outcome object and changed `reusable_rule_proven` from False to True between callbacks. Because both variables referenced **the same object**, their equality comparison incorrectly admitted the changed candidate. This scenario is a future cached-reader contract weakness; the current `qa_outcome_reader` normally constructs a new outcome per call, so this is **not evidence of a deployed issuer compromise**.

**SQA-02 — Reader-owned candidate leaks to caller (CONFIRMED, fixed in source):** The bridge returned the exact `original` outcome object. Mutating the reader-owned object's nested dictionary *after* the return changed the caller's supposedly verified outcome too. The test demanded a detached snapshot and failed before the repair.

**SQA-03 — Identity alias (CONFIRMED, fixed in source):** The returned result was the same object as the reader's cached outcome. A positive cached-reader test demonstrated the returned object was not detached, even without content mutation.

**Fix:** `qa_v2_assignment_readback.resolve_verified_qa_for_pr` now calls `deepcopy(original)` immediately after the first verified identity check, compares the second authenticated reader result to that snapshot, and returns the **detached snapshot**, not the reader's shared reference. This keeps the existing signer, live head/grant/job checks and refusal behavior intact. The resulting `candidate` is still a **mutable dict within the recipient's own snapshot**; this does **not** provide cryptographic immutability or authorize downstream publication. A protected CKR5 consumer must continue fresh source/grant checks before staging or publishing.

### Additional situational cases

| Case | Scenario | Expected contract |
| --- | --- | --- |
| SQA-04 | Signed QA job changes success → cancelled between observations | Refuse and return None |
| SQA-05 | Signed QA job head switches after first observation | Refuse |
| SQA-06 | Pinned QA workflow ID changes | Refuse |
| SQA-07 | Original owner grant issue is revoked | Refuse |
| SQA-08 | Live PR head changes while sampling signed outcomes | Refuse |
| SQA-09 | The signed store/reader disappears before second observation | Refuse |
| SQA-10 | Validly signed QA verdict is `fail` | Refuse even though MAC is genuine |
| SQA-11 | Stable cached reader returns the same unchanged outcome twice | Observe validly, but return a detached snapshot |
| SQA-12 | Independently persisted protected SQLite on **different** isolated runners | Remains unqualified: each local store could accept one event, so cannot claim global exactly-once |

**Additional architecture HOLD:** `type(reader) is AuthenticatedQAOutcomeReader` checks implementation shape, not issuer provenance. The port still must be installed by independently protected, non-PR-controlled code and a real durable store. No GitHub-hosted PR simulation can qualify that custody boundary.

**Validation status at section creation:** The repaired code and these scenarios were committed, but final exact-head hosted CI was not yet read back. Historical 57/57 mutmut success remains evidence for the **previous** code head, not an automatic qualification of this code change. The new exact-head positive/negative mutmut and synthetic readback jobs must pass, and any new mutation survivors must be triaged from actual diffs.

## Four-finding remediation and deployment authorization ledger (2026-12-18)

This section records what **can be fixed in Tab 4 code** and which findings are **external deployment and cross-owner blockers**. A green synthetic CI run must never close these without independently authenticated real-run evidence.

| Original finding | Tab 4 action | Blocking prerequisite | Evidence needed to mark fixed |
| --- | --- | --- | --- |
| P1 Independent QA-v2 issuer not reachable from GitHub-hosted Actions | Reuse `qa_producer.attest_independent_qa`, `qa_outcome_reader` and the exact-head adapter; qualify fail-closed origin and source readback with actual signed synthetic records | Tab 3 #4391 is Draft, uses `pull_request_target`, and its run/job head SHA is the *default-branch* SHA, not the evaluated PR head required by the current QA-v2 signer. GitHub event policy also blocks `pull_request_target` in the public repo without owner action. No trusted key/issuer may be installed by a PR job. | New main-owned, independently executable QA workflow with a reviewed source/subject binding that **never weakens exact-head checks**, original owner grant validation and real run/job readback; read a real signed record via a separately protected issuer, including wrong-workflow/head, failed/cancelled job, stale/revoked owner negatives. |
| P1 Shared durable QA evidence unavailable across independent hosted runs | Existing `ProtectedQARecordStore` verifies insert-once and process restart on a *single* file; hosted negative split-brain test proves two isolated local DBs accept duplicate events | Tab 1 #4420 qualifies a separate persistent Scheduler host; there is NO QA service deployment/provisioning or proven authenticated shared store. GitHub-hosted runner-local SQLite is not an answer. | A separately approved protected QA namespace, remote access with tightly scoped short-lived identity, same store observed by two independent hosted runs, atomic concurrent insert-once, crash-before-receipt recovery, immutable record and replay conflict tests, and revocation proof. |
| P1 Original assignment-to-PR lookup not connected | `resolve_verified_qa_for_pr` checks exact PR/head twice and reads through the existing signed QA-v2 reader, refusing malformed or changed assignments | A deployed independently protected `read_assignment_for_pr` provider must resolve the **original owner-approved** task, not arbitrary PR text or a coding-worker claim. Tab 3 #4391 already contains a source-defined `_current_assignment` owner-comment selector but it is Draft, not an installed source. | Live trusted PR→single issue→newest unedited owner authorization→original task lookup, exact-head ancestry, revoked/expired/ambiguous owner record refusal, a second read and QA-v2 corroboration. No duplicate authorization parser in Tab 4. |
| P2 CKR5 + review/publish not connected end-to-end | Extend hosted tests to compose **actual existing** `EngineeringLearningIntake` with QA-v2 signer/readback and the new adapter; verify ordinary QA success gives **no** novel lesson, replay stages once, missing issuer cannot stage, incomplete trusted catalog cannot claim novelty | Publisher/Notion grants, protected journal, trusted complete catalog, reviewed proposal path, live token storage, and later CKR6 use are separate controlled owners and are **not enabled**. The first proposed #4391 issuer record is ordinary-pass (`reusable_rule_proven=False`), so it must NOT turn into an invented lesson. | Real authenticated separate hosted-run QA evidence flows into CKR5, novelty from independently complete catalog, persisted event key `ckr6-learning-v1:`, explicit owner-reviewed PR proposal, separately granted publication, canonical Notion write/readback, and later task actually using the lesson, including replay/restart. |

### Additional source findings (mandatory cross-owner handoffs)

- **PR #4391**: `.github/workflows/agent-os-independent-qa.yml` explicitly warns its `pull_request_target` run/job SHA is the default-branch revision and cannot satisfy QA-v2's evaluated-head equality. Official GitHub documentation confirms default-branch context. The signer must not change its head check merely to make this workflow green. Tab 4 posted a handoff to #4391; that PR owner must qualify a true run/job/subject binding separately.
- **PR #4420**: the source defines a **Scheduler** persistent-host preflight, not a signed-QA record service. Sharing its disk is not implicitly authorized, and it does not prove cross-run QA store identity. Tab 4 posted a handoff to #4420.
- **GitHub rulesets readback**: the repository currently exposes an active protected **Notion create-once tag** ruleset (ID `27951962`, `refs/tags/agent-os-notion-create-once-v1/*`) and active main branch ruleset (`19123362`). This does **not** protect a QA-v2 namespace or make a Git tag a private QA record store. GitHub refs can be rewritten without appropriate protection; a future QA ref design would need a separate approved ruleset, private-content treatment, constrained credentials and real external proof. No rulesets, policies or secrets were changed.
- **Cloud credential access**: Tab 4 has GitHub repository source/CI access, but cannot read/provision cloud IAM policies, protected QA secrets or remote service infrastructure from the available tools. A missing connector must not be represented as “configured.”
- **No duplicate authority**: Reuse existing `execution_authorization_source` / `owner_authorization` parsing, PR #4391 owner selector, existing QA-v2 reader and `EngineeringLearningIntake`. Do not add a competing grant, issuer schema, Scheduler, CKR5 novelty label, or Notion publisher.

### Qualification tests added on PR #4422

- `test_negative_pull_request_target_default_branch_sha_cannot_issue_qa_v2`: exact positive QA-v2 signer must **refuse** the real event-topology SHA mismatch; no QA record written.
- `test_positive_signed_qa_v2_handoff_into_existing_ckr5_intake_without_write`: genuine signed synthetic QA-v2 record → current adapter → actual CKR5 intake; ordinary pass records a non-lesson event and replay does not stage twice.
- `test_negative_protected_qa_unavailable_cannot_enter_ckr5_staging`: wrong protected assignment cannot stage.
- `test_negative_synthetic_successful_qa_with_untrusted_catalog_cannot_claim_novel`: a trusted catalog that reports incomplete never qualifies a novel published lesson.

These are **integration-contract tests with synthetic external providers**, not runtime deployment. The exact-head hosted test results must be read before claiming success. A failure caused by a partial synthetic candidate envelope was observed at commit `4492126d0ff31005f7a80f073868e8d1d73a6ef9`, and the fixture was corrected to the existing `ordinary-pass` shape at `a76f82d7cbe056dc7311a57401534ac5e7bb2af7`; source code behavior was not relaxed.

### Explicit hold / admission conditions

- Leave PR #4422 Draft, retain read-only workflow and **no secrets**, no OIDC authorization, no issuer write, no Notion write or activation.
- Do not merge cross-owner #4391/#4420/CKR5 code on the strength of synthetic tests; require owner architecture review, exact-head positive and hard-negative hosted QA, verified independent hosted runs and genuinely shared persistent state.
- Owner action is needed for any GitHub Actions event policy exception, service account/IAM trust, protected signing key provisioning, durable storage deployment and Notion publication authorization.
