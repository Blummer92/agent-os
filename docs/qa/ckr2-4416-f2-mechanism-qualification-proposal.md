# CKR2 #4416 / F2: proposed mechanism-evidence qualification contract

**Status: mechanism-evidence contract PROPOSED, NOT RATIFIED; F2 closed by owner-chosen option B (see §7).** Owner: #4026 and #4054. This file is **not** blinded gold, verified observation, runner, workflow, or permission to merge. The five F2 regressions now pass under the generic-process scaffold; that is a vocabulary rule, not the semantic qualification proposed below, which remains unratified and unimplemented.

## 1. Observed defect and information boundary

The current `_strongest_case_evidence(case_tokens, task_signals)` accepts an overlapping case with two tokens when aggregate positive-token coverage is below the existing 12-token budget. This admits an incidental `exact head` mention, a merged hint, and partial long-case overlap. Conversely, rejecting all two-term positives with another hint produced F1 false negatives.

The production CKR2 contract intentionally **does not derive applicability from `task_reference` narrative**. Capability hint tokens and lesson-owned cases alone do not record whether `exact head` is an incident mechanism or a contextual mention. Two inputs identical to this matcher must produce identical results, even when independently judged task relevance differs. No count rule, stopword list, lesson-ID whitelist, or merge/split-hint trick proves the missing semantic distinction.

The required extra input is **authenticated, scope-bound evidence of the task mechanism**, independently reconciled with a **reviewed exact-revision lesson mechanism**. A workflow run's head SHA authenticates the run's execution identity; it does **not** by itself authenticate the task's semantic mechanism.

## 2. Reuse instead of new classifier or mutable ledger

Reuse existing `lesson_applicability.py` types `ApplicabilityRecord`, `TaskEvidence`, `VerifiedObservation`, `ShadowLessonState`, and `describe_applicability_match`, plus the existing metadata-only `docs/ckr-pr3-staging/audit_intake.py`. The production registry remains empty. A caller-created `VerifiedObservation` Python instance is **not** proof of issuer authentication; the current type deliberately has no trusted JSON construction path.

Before any task observation may be treated as independent evidence, specify and validate a bounded receipt containing:
- exact repository/tenant and issue or PR task identity; fresh, reacquired head SHA;
- authenticated issuer identity distinct from the implementer, and an accepted owner-appointment reference;
- source run ID, attempt, job ID, checkout SHA, artifact identity and SHA-256, with complete authorized access path;
- versioned mechanism ID, optional separately reviewed boundary ID, source/code anchor and specific observation identity;
- occurrence / capture / verification time, freshness and revocation rules, independently checked evidence digest.

A sealed attestation must be verified through an approved trusted channel; a GitHub comment, user text, row, hash, source link or CI success alone **never** constructs a trusted mechanism observation. Do not record private task/lesson narratives in GitHub, Actions artifacts or public ledger rows. No new storage service is assumed: choose and approve a durable access-controlled custody route before collecting any private material.

## 3. Three-way semantics (do not conflate absent evidence with negative evidence)

For one task and exact lesson revision, the **offline qualification** decision is:

| State | Preconditions | What can be claimed |
| --- | --- | --- |
| `SUPPORTED` | Independently verified, fresh positive mechanism/boundary observation; reviewed exact-revision positive condition; no verified negative condition or existing source/eligibility/veto failure | Shadow corroboration **only**; cannot grant selection or authority. |
| `NOT_APPLICABLE` | Independent R1/R2 adjudication establishes a complete in-scope hard negative or an authenticated contradictory condition, with provenance and no unresolved ambiguity | A reviewed nonmatch for the frozen scenario, **not** a global word blacklist. |
| `UNKNOWN` | Missing issuer, incomplete task-mechanism evidence, no sealed review, ambiguous case, failed completeness, stale revision, invalid pairing, or disputed label | **BLOCKED for study qualification.** Not a confirmed negative, a successful abstention, or an authorization to select. |

The existing shadow matcher has a binary `matched` result; its `False` can mean unsatisfied/unknown. **Do not reinterpret that Boolean as an independently verified negative.** Keep the three-way status in the private protocol and label-join process until separately designed, approved and tested.

Before any *later* production integration, retain CKR2's exact-library/path priorities, specificity guard where justified, whole-word/negation handling, exclusion veto, known-source checks, revision/currentness, provenance/authority/refusal, deduplication and candidate/selection budgets. Do not allow observations to promote an otherwise ineligible candidate. No such integration is authorized by this document.

## 4. Independent blinded approval chain

1. **Owner** ratifies the versioned mechanism/boundary vocabulary, scope, review rubric, cohort/cutoff, incident-family exclusions, trusted issuer and custody channel; records an authenticated owner decision on #4054. Do not assume this proposal or user conversation alone supplies signed approvals.
2. **R1 (lesson reviewer)** reviews exact source lesson revision(s), positive/negative applicability, remedial action and Guardrail, with provenance, blind to task holdout labels.
3. **R2 (task reviewer)** assesses actual task mechanism and nearest hard-negative mechanisms without seeing R1's verdict or selector selections.
4. **Custodian** freezes at least the proposed 20 reviewed exact lesson revisions and 24 independent unseen scenarios (at least eight positives and eight hard negatives), controls incident-family split, sealed label mapping, cutoff, seeded order and reserves; rejects leakage. The already-public #4375/#4416 F1/F2 fixtures and incident families are **development-only**, never unseen holdout.
5. **Independent issuer** authenticates exact-head source and task-mechanism observations and emits only permitted, bounded receipts. The implementer must not self-issue observations or view sealed gold.
6. **Scorer (only after permission)** uses the preregistered unchanged-baseline vs applicability-only (A), CI-only (B), combined (C) comparisons under #4054. No partial-arm success, shadow output, or actor claim is release authority.

Actual assignments (authenticated identities, permissions, conflict exclusions, acceptance refs) for implementer/R1/R2/custodian/issuer/scorer are **currently unfilled** in `docs/ckr-pr3-staging/draft-intake.json`. The proposed `mech-v1` 12-ID vocabulary remains unratified; legacy boundary aliases remain quarantined without lineage proof. The metadata-only intake must still return BLOCKED until fully completed and independently authenticated.

## 5. Public development contrasts and frozen acceptance

Use existing five **ordinary RED** F2 instances and F1 positives as development controls. Do not change their expectations or add `xfail`/`skip`.

| Probe | Dev task mechanism adjudication to request | Expected qualified scenario result |
| --- | --- | --- |
| F2 generic-only direct and full retrieval | Selector applicability task; `exact head` merely incidental | `NOT_APPLICABLE` **only if independent adjudication confirms it**; no lexical promotion. |
| F2 merged hints | Same incidental exact-head text concatenated into one field | Same decision as split form; never trust field count. |
| F2 two longer cases | Long condition only partially present in selector/documentation task | `NOT_APPLICABLE` if reviewed hard-negative case; otherwise `UNKNOWN`. |
| F1 `bounded retry`, `lesson preflight` | Genuine relevant two-word source case despite unrelated, empty, reordered or negated additional hints | Preserve positive case when reviewed evidence supports it; extra hint alone cannot veto. |
| Historical negation, LL-102 and currentness controls | Verifiable exclusion and source/eligibility boundary | Veto/abstain remains authoritative over apparent positive text overlap. |

Before a future implementation can be called a FIX, preserve the five F2 red baselines through independent review; make the final implementation satisfy all five and F1 without fabricated mechanism input, run the full selected CKR2/CKR11/CKR6 suite, independently verify exact-branch provenance, execute qualified positive **and** negative mutmut lanes covering the changed code, and reconcile #4115 under a single selector owner. Historical 409/0 mutants are superseded, not transferable. Compare frozen baseline, shuffled input stability and real provider behavior separately. No merge, activation, Notion write or Scheduler action without other required authorization.

## 6. Source anchors / research provenance

- CKR2 branch: `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py`, `_strongest_case_evidence`, `_evaluate_applicability_with_signals`, `_match_candidate`.
- Existing shadow mechanism evaluator: `08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_applicability.py`, `describe_applicability_match`, D120 per-observation mechanism+boundary rule.
- Existing metadata checker and proposed rubric: `docs/ckr-pr3-staging/{audit_intake.py,draft-intake.json,draft-rubric.json}`.
- Existing exact-head verification anchor: `scripts/agent_os_remote_validation/validation_gate_currentness.py`, `classify_validation_gate_currentness`. Proves run/head currentness checks, **not** mechanism applicability or legacy boundary alias identity.
- Existing exit propagation anchor: `scripts/agent_os_issue_acceptance/cli.py`, `return exit_code_for(report.overall_status)`. Proves an implementation concept, **not** the proposed legacy-to-new boundary mapping.
- Governance: #4026, #4054, #4416, #4115; research conventions: NIST TREC independently judged relevance and NIST AI RMF independent assessment.

**Owner disposition required:** ratify/revise exact mechanism definitions; choose trusted issuer/custody; appoint real independent reviewers; explicitly authorize bounded private collection and blinded scoring; nominate one selector integration owner. Until then this is a fully documented design, **not an implemented semantic relevance repair**.

## 7. Owner disposition 2026-12-20: option B chosen, option D evaluated and killed

The owner considered four routes for F2: (A) ratify this mechanism-evidence
contract under #4054, (B) owner-ratified generic-vocabulary scaffold,
(C) reviewed mechanism registry, (D) vector (embedding) shadow evaluation.
Option D was designed and evaluated first, shadow-only: absolute-cosine
thresholding was falsified on controls, pool ranking/margin survived in
weakened form, and a preregistered evaluation (margin δ=0.05 + rank-1,
reviewed-catalog derived scenarios, criteria ratified before scoring,
answer key sealed by hash) returned **KILL** — hard-negative false-accept
2/10 (negation and flipped-boundary cases), triggering the ratified kill
criterion despite the best recall of any arm. D is shelved as shadow
evidence; no threshold re-tune on that scenario set.

The owner then chose **option B**: generic process vocabulary
(`exact`, `head`/`heads`, `validation`, `evidence`) is scaffold in
positive applicability tokenization. `merge` was tested and retained:
it is mechanism-bearing in compounds such as `post-merge` (the reviewed
LL-102 case qualifies on `post`+`merge`), no F2 probe needs it removed,
and `merge` alone cannot qualify a case under the two-token minimum.
(`_APPLICABILITY_GENERIC_PROCESS`), so it no longer counts as distinctive
positive evidence. Exclusion/veto tokenization retains these tokens
(fail-closed). All five F2 regressions and the F1 positives pass; hard
negatives cover incidental mentions, stuffed generic hints, negation, and
one-distinctive-companion insufficiency, with a positive control showing a
genuine exact-head lesson still qualifying through distinctive companions
(`provenance`, `mismatch`).

Honest limits, unchanged: B is **not semantic proof** and does not
implement §§2-4. The selection basis remains `generic-unique`. Known cost:
a genuine exact-head/validation lesson can no longer qualify on generic
tokens alone; distinctive companion tokens or another matcher path
(exact-revision, CKR6-mutation, PR-refresh, lesson-test) must evidence it.
A future mechanism-evidence qualification under #4054 remains the
long-term route and would supersede this scaffold; it still needs
ratified vocabulary, appointed independent roles, and custody.
