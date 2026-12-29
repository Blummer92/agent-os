# CKR-Bench CI — audited starting point (not a trial)

Status: **DRAFT / CANONICAL TRIAL BLOCKED until independently attested private delivery**.

## Causal question

For the same Qwen3.5:9b model, same clean initial source mutant, same
direct-edit interface, identical seed/output/context/request/time limits,
and identical independent hidden grader, does a genuine CKR2-selected and
CKR6-delivered applicable lesson cause (i) more correct repairs and (ii)
less **total system compute per correct repair**, relative to no lesson
and a length/difficulty-matched inapplicable placebo?

Primary outcome: independently verified full hidden-module repair success.
Secondary: matched paired wins/losses; invalid actions; total model requests;
prompt/completion tokens, wall time, host CPU and energy estimates where
measurable; retrieval/delivery overhead and total cost per correct repair.
Never call a faster failure a compute win. Report model-only and system-wide
compute separately, including failures.

## Scientific controls and freeze requirements

1. Prior source run 52465220077 (PR #4528, 6be0f670) is developer-only
   **interface calibration**: direct 6/10, JSON 6/10, native 4/10 independent
   correct, **not CKR effect**. Earlier public guidance was not positive.
2. Keep the 83 untouched cases in the 100-case source pool out of
   calibration. No old tuned tasks may be called untouched evaluation.
3. Register **ten truly new** independent baseline-green/mutant-red
   regressions, mutation/full source hashes and test-case identity before
   any model call; classify capability strata from separate development
   results. Independent reviewers approve source provenance and each
   *preexisting* lesson's applicability before treatment assignment.
   No manufactured relevant lesson; ineligible cases abstain or are
   handled by a preregistered exclusion rule.
4. **Exact same 10 tasks** in all three arms: no guidance, matched irrelevant
   placebo, authenticated applicable CKR. Freeze Qwen3.5 image digest,
   interface, prompts, seeds, compute limits, trial order randomization and
   one-wave stopping rule before Qwen inference.
5. Source-only bounded inspect/edit/probe tools; truly failing public
   probes; **withheld full original tests** graded on an isolated runner.
   Source/hidden grading tests and previous arms must never enter model
   workspace, model input or CKR lesson selection.
6. Selected lesson must carry CKR2 retrieval provenance and an
   owner-authorized CKR6 private, source-bound host receipt for the exact
   task/head, plus separate evidence that the Qwen model request actually
   contained the intended lesson. A public PR JSON property asserting
   receipt validity is **not an attestation**.
7. No Notion contents, credentials, trusted keys, host private artifacts,
   grader answers or source-bound lesson text in this PR, public
   workflow logs or artifacts. Public receipt exposes opaque hashes and
   statuses only. Protected host remains separate and default-off.
8. Dispatch at most one ten-task wave, max two concurrent model jobs;
   do not dispatch on or after **2026-12-29T17:49:17Z** from the original
   campaign start; outer expiry remains 2026-12-31T06:40:00Z. The
   present PR does not authorize model API spending, production admission
   or private host activation. Do not merge this Draft.
9. Analysis preregistration: paired pass/fail differences for CKR vs
   each control, 95% intervals, suitable paired test/multiplicity correction,
   and token/time/total-resource per correct repair including failures.
   Ten tasks are infrastructure pilot evidence, not powered sales claims.

## What this PR actually runs

The public GitHub Actions job executes a fail-closed manifest audit and
source-contract tests for the existing CKR6 private A/B and read-only MCP
interfaces. A JSON artifact reports **BLOCKED_CANONICAL_CKR_TRIAL**, with
explicit reasons and zero model/delivery/grade counts. Green audit CI is
**not** a green CKR trial. The separate trusted CKR host is not installed
or activated by this workflow. No Qwen job is scheduled by this PR.

## Requirement to advance

Owner-approved independent private host/reader pin and authenticated CKR2
and CKR6 provenance + Qwen lesson-exposure receipts, followed by a frozen
task/eligibility roster, and a host-mediated runner isolated from untrusted
pull-request code. Only then replace the DRAFT and implement the same-task
three-arm jobs with immutable artifact references and independent grading.
