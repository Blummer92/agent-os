# QA #4391: exact-head independent issuer topology correction

**Date:** December 18, 2026  
**Status:** Source qualification, Draft amendment to #4391. **No signing authority or production deployment.**  
**Owner:** PR #4391 protected independent QA workflow. This branch is a reviewable, isolated patch to its currently Draft implementation. It does not modify #4391's branch.

## Problem verified

The existing #4391 `pull_request_target` workflow checks out trusted default-branch code, but GitHub records the workflow **run and job SHA on main**, even when an untrusted subject checkout tests a different PR head. The existing `qa_attestation.sign_independent_qa_result` and `AuthenticatedQAOutcomeReader` deliberately require both exact run SHA and exact job SHA to equal the subject PR head. The original issuer can therefore never issue an authenticated QA-v2 record for an ordinary changed head. GitHub's public-repository policy also blocks `pull_request_target` by default.

**Do not weaken the signer checks to make #4391 green.**

## Proposed scoped source correction

Switch the non-authorizing #4391 workflow to manual `workflow_dispatch`, selecting the **owner-reviewed PR head branch** as the dispatched ref and sending both the PR number and exact approved 40-hex commit SHA. A dispatch run on a branch has that branch's commit as `GITHUB_SHA`; the workflow must refuse if it is not the currently approved PR head. The private signing service is **not** in GitHub Actions.

`scripts/agent_os_independent_qa.py:admit` now requires all of:
1. `GITHUB_EVENT_NAME == workflow_dispatch` and exact repository identity.
2. Canonical PR number and 40-hex lowercase SHA in the two dispatch inputs; no extra keys.
3. GitHub's own `GITHUB_SHA == expected_head_sha`; no caller-supplied successful report can override it.
4. GitHub's own `GITHUB_REF == refs/heads/<live PR head branch>`, and ref cannot be `main`.
5. The live PR is open, same-repository, exact head current, base `main`, uniquely linked to an issue, and its newest unedited owner-authorized assignment is current.
6. Exact changed-path set cannot touch test/workflow/authorization authority. Existing suite comparison and assessment readback remain unchanged.
7. On assessment, admission is independently recomputed and serialized byte-for-byte against the first admission.

The exact existing QA-v2 signer accepts **simulated** successful dispatch run/job SHA matching the approved head without any change to its signature contract.

## Protected-host enforcement added in this amendment

A source-level guard now exists in `ckr6_production/qa_dispatch_provenance.py` and is installed into the protected `autonomous_cli._qa_attest` producer's `read_run` port. This is not an optional or caller-supplied "verified" boolean. Before `attest_independent_qa` can sign, the guard independently reads GitHub's canonical run and current PR and requires:

- `event == workflow_dispatch`; exact numeric run and pinned workflow ID; completed **success**; exact subject SHA/branch, same-repository head, open PR on main.
- An immutable `main` commit SHA independently obtained from GitHub's protected branch, and GitHub Contents API byte reads of the exact QA workflow definition at **both** that SHA and the PR commit.
- Exact byte-for-byte SHA-256 equality between protected and subject workflow files, proving a PR-controlled alternate workflow cannot be admitted merely because its run/job succeeded.
- Second readback of main ref, workflow content, run and PR, refusing drift.
- The **unchanged** QA-v2 signer subsequently checks the original owner grant, exact head, run/job identity, signed assessment and currentness again before storing a signed record.

Source guard is intentionally narrowly composed: no key is accessible in GitHub Actions. The protected host's existing signing key and `ProtectedQARecordStore` remain under protected host ownership. This source-level gate does **not** prove a live network host, shared runner-independent store, safe transport provisioning or deployed secret configuration.

The original protected-host integration test's fake GitHub environment has been extended with immutable workflow blobs at main/PR revisions and a negative that a changed PR workflow cannot issue a signed QA record.

## Critical remaining trust condition — **NOT PRODUCTION QUALIFIED**

A workflow dispatched **on a PR-controlled ref** uses the workflow definition at that ref. The current protected QA signer checks the workflow *ID* and successful run/job/head, but does **not** independently pin that dispatched workflow file and all its executable steps to a protected source on `main`. A malicious changed workflow definition or untrusted artifact must **never** be regarded as independent QA evidence simply because its run has the correct SHA.

The `admit` step checks changed authority paths using trusted main code, but the QA signing host must independently re-acquire and enforce the same constraint rather than trusting an artifact emitted by the ref-selected workflow. Before release, the protected QA owner must either:

- Prove that the dispatched exact-head workflow definition and all independently executed assessment code match a protected reviewed main revision, *and* independently read the owner grant, workflow run+job, subject SHA, unchanged assessment artifact and current PR head; or
- Prefer a main-owned separate issuer service using a **two-SHA signed contract** (trusted workflow SHA versus subject head SHA), with explicit audited payload and hard-negative signer and reader changes.

Neither alternative is yet proven here. **No QA key, OIDC identity, secret, GitHub privilege or Notion token was provisioned.** This amended workflow has only read permissions and no secrets, so it does not become a signer. It still cannot run as intended until its reviewed definition exists on the default branch and the owner performs the explicit dispatch.

## Test and delivery requirements

Hosted read-only source QA targets `tests/test_agent_os_independent_qa.py` in `.github/workflows/qa4391-dispatch-qualification.yml` (runs for PRs targeting #4391's branch). Required positives: owner approval and exact-head run/ref; assessment across base/head suites; the **existing unmodified QA-v2 signer** accepts a trusted synthetic dispatch run/job at PR head.

Hard negatives: invalid/ambiguous/edited/revoked owner approval, malformed/extra dispatch inputs, wrong SHA, wrong branch, default branch ref, PR head moved, failed/missing/suppressed suites, disabled QA event, inaccessible artifacts, and original `pull_request_target` run/job SHA refused by existing signer.

After source CI, independent Claude architectural QA is recommended, specifically to challenge the malicious-workflow-definition case. Require separately approved production issuer and storage acceptance before calling this issue fixed.

**Merge order:** Have #4391 owner review and adopt/amend this patch while #4391 remains Draft. This branch should not be independently merged into main ahead of its base. No override of #4391, #4420, #4422 or protected publisher ownership is implied.
