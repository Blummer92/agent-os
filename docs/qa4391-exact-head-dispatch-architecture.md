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

## Protected workflow trust boundary — fixed in source, not yet deployed

The PR-controlled `workflow_dispatch` definition is no longer trusted just
because a matching GitHub workflow ID and job succeeded. The protected host
must independently verify that the exact workflow bytes at the immutable
subject head match the independently read protected `main` workflow bytes,
and verify current PR/branch/run status twice.

The protected **issuer** now enforces this in
`autonomous_cli._qa_attest -> qualified_dispatch_run` before signing.
The protected **consumer** independently re-enforces it inside
`AuthenticatedQAOutcomeReader` when retrieving any already-signed QA-v2
record. `independent_qa_reader` returns that exact type directly (no
wrapper) with its required veto-only `read_qualified_dispatch_run` port
wired only to `qualified_dispatch_run(..., allow_merged_pr=True)` with the
transport and workflow ID pinned at construction. Per read, after MAC and
payload validation, the reader proves workflow provenance twice bound to
the signed payload's run/PR/head, then rechecks live head, grant binding,
and the detached signed record before returning a detached outcome. A
signature or successful run alone never overrides the source check, and
the provenance port can only veto -- it cannot mint a verdict or outcome.

**Merged-PR lifecycle:** Signing new QA records still requires a currently
open PR. Only the protected *reader*, after authenticating a previously
signed record and current owner grant, may accept a closed **merged**
PR; closed but unmerged, modified or missing workflow source still refuses.
This preserves the existing governed merged-closure path.

**Still BLOCKED / not a deployed issuer:**
- The reviewed workflow definition is **absent from protected `main`**.
  GitHub will not execute the proposed manual dispatch as a production
  main-owned workflow until the reviewed parent PR is approved and merged.
- The protected service and `AGENT_OS_QA_SIGNING_KEY_FILE`, pinned workflow
  identity, durable record store, cross-run access and original authorization
  have not been deployed or verified in the real host by this amendment.
  No key, token, IAM, OIDC or Notion credentials have been installed.
- The manual `workflow_dispatch` correction does **not** yet provide
  automatic QA dispatch for each governed task; that requires a separately
  approved protected dispatch interface and replay-safe scheduling.
- PR #4391, this stacked amendment, and all publication/CKR5 activation
  remain **Draft/default-off** pending owner approval and a real signed
  run/job/record readback. All hosted tests use synthetic GitHub provider
  fixtures; do not promote source-defined or simulation evidence to
  runtime-verified acceptance.

## Test and delivery requirements

Hosted read-only source QA exercises `tests/test_agent_os_independent_qa.py`, `tests/test_qa4391_dispatch_provenance.py` and `08_Tooling/agent-os-execution-service/tests/test_ckr6_production_connection.py` in `.github/workflows/qa4391-dispatch-qualification.yml` (isolated branch-push qualification for the stacked amendment). Required positives: owner approval and exact-head run/ref; assessment across base/head suites; the **existing unmodified QA-v2 signer** accepts a trusted synthetic dispatch run/job at PR head.

Hard negatives: invalid/ambiguous/edited/revoked owner approval, malformed/extra dispatch inputs, wrong SHA, wrong branch, default branch ref, PR head moved, failed/missing/suppressed suites, disabled QA event, inaccessible artifacts, and original `pull_request_target` run/job SHA refused by existing signer.

After source CI, independent Claude architectural QA is recommended, specifically to challenge the malicious-workflow-definition case. Require separately approved production issuer and storage acceptance before calling this issue fixed.

**Merge order:** Have #4391 owner review and adopt/amend this patch while #4391 remains Draft. This branch should not be independently merged into main ahead of its base. No override of #4391, #4420, #4422 or protected publisher ownership is implied.

### Exact-head remedial test history

- [Run 50368383223](https://github.com/Blummer92/agent-os/actions/runs/50368383223): 145 source and simulated-host tests passed before read-time provenance was added.
- [Run 50370442063](https://github.com/Blummer92/agent-os/actions/runs/50370442063): 3 lifecycle failures exposed when read-time provenance was first installed. One case was closed-but-merged readback; two test fixtures invoked QA attestation before CKR6's completed-head reconciliation. No production acceptance claimed.
- [Run 50370883589](https://github.com/Blummer92/agent-os/actions/runs/50370883589): after source merged-PR allowance and fixture correction, 152 passed and 2 new tests refused QA issuance as the head was not yet CKR6-verified. Both fixtures now complete `qa-pending` reconciliation before attestation. New exact-head hosted retest required.

**Independent boundary:** the generic CKR6 mutation gate is a separate governed request/owner-authorization check. A Draft stacked PR without the owner's exact request is not accepted merely because it has passing source QA. No fabricated owner record, issue request, merge or approval was introduced. PR #4423 is linked to its existing parent issue #4267 without changing the original scope.
