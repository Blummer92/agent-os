# Option B — GitHub Actions + GitHub MCP Scheduler state qualification

**Status: DRAFT / NON-EXECUTING.** This supersedes the earlier dedicated-host
proposal in PR #4420. No Google Cloud deployment or alternative VM is part of
this plan. No persistent GitHub-native Scheduler claim store is qualified yet.

## Coordination boundaries

- **GitHub Issues/PRs:** external task, review, owner approval and immutable
  head references. An opened issue or a comment is not itself an owner grant.
- **GitHub MCP:** API interface for authorized reads/actions. The MCP connector
  does NOT itself run an always-on Scheduler or provide an atomic database.
- **GitHub Actions:** ephemeral compute, source-pinned CI, provider-independent
  evidence and, only after separate authorization, bounded worker invocation.
- **Existing Scheduler:** retain the canonical CKR6/Workflow Scheduler owner,
  one-use reservation, exact-head authorization and original-claim recovery.
  This PR creates no second Scheduler and changes no production dispatch path.
- **Persistent state:** an as-yet-unqualified GitHub-native protected record
  and single-writer protocol, not runner-local SQLite, comments or artifacts.

## Why the former host preflight was removed

The former PR exercised Linux mount, fstab and SQLite file-permissions checks
for a separately provisioned server. Those checks are orthogonal to this
GitHub-only architecture and keeping them as its acceptance criteria would
misrepresent progress. The corresponding source, tests, workflow and guide
were replaced, not left dormant or repurposed into a live controller.

## Storage choices and their actual limits

| GitHub mechanism | Useful for | Insufficient as the sole claim authority |
| --- | --- | --- |
| Actions concurrency group | Serializing participating jobs | Does not store a crash-persistent claimed task or fence outside writers; scheduling order is not guaranteed. |
| Actions artifacts | CI evidence and archived receipts | Does not implement a transactionally updated shared claim record. |
| Actions cache | Build acceleration | Cache keys and eviction do not provide a canonical non-expiring claim ledger. |
| Issues/comments | Approvals and human-visible audit history | Append/read is not a proven atomic competing-claim CAS protocol. |
| Git refs/commits | Potential protected versioned journal | Ordinary REST ref update protects fast-forward ancestry, not an independently proven conditional compare-and-swap across racing independent writers. |

GitHub Actions supports concurrency groups with a maximum of one active job per
group, with queue semantics subject to GitHub's documented rules. That is a
useful supplementary control, not a durability or cross-run transaction proof:
https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency

The Git references API exposes a fast-forward/force choice, rather than a
documented expected-old-SHA compare-and-swap primitive:
https://docs.github.com/en/rest/git/refs

## Proposed proof strategy, NOT implemented production state

The next state design should reuse the existing Workflow Scheduler contracts
behind a **single, protected owner-authorized control path**, with GitHub
Actions doing evidence collection and coordination. Candidate GitHub-native
journaling must be independently qualified before any production use:

1. Identify one protected canonical state identity visible to separate
   GitHub-hosted runs, with explicit actor, credential and retention rules.
2. Demonstrate a real atomic single-winner claim under simultaneous attempts
   from *independent* runners (including an out-of-band writer). A workflow
   concurrency declaration alone does not satisfy this requirement.
3. Bind owner grant, assignment, issue, PR exact head, run ID/attempt and
   original execution claim to a durable immutable audit chain. Never accept
   PR-controlled workflow code as privileged owner authority.
4. Force stop/cancel/retry, lost API acknowledgments, stale heads, claim
   revocation and worker crash. The original unconfirmed claim must remain
   fenced; ambiguous outcomes must NOT trigger blind redispatch.
5. Verify protected readback twice from independent principals after recovery,
   with no untrusted evidence override and no leaked provider credentials.
6. Run a separately approved, nonproduction real Claude canary and later
   protected end-to-end evidence verification. No automatic publishing.

Until all gates are satisfied, keep the current protected Scheduler runtime
disabled for GitHub-hosted autonomous execution. Do NOT copy a SQLite file to
multiple runners, switch claim-bound coding to ubuntu-latest, create an
unprotected Actions workflow with write credentials, or infer completion
from CI JUnit files.

## What PR #4420 now actually provides

- Read-only **synthetic claim-observation consistency** assessor:
  scripts/agent_os_scheduler_github_native_state_qualification.py.
- Strict positive and negative fixtures for separate run IDs, a single
  winner, split stores, stale identity, claim readback and restart fencing.
- GitHub Actions read-only exact-head QA with synthetic test receipts only.
- No GitHub REST writes from CI, no new remote state adapter, no IAM changes,
  no provider execution, no deployment, no production status switch.

Even a synthetic report of "synthetic-consistent" explicitly sets
cross_runner_claim_verified=false and execution_authorized=false. It cannot
be upgraded by a caller-provided flag. Hosted CI is evidence of this
**test contract only**.

## Ownership and next decision

- PR #4418 owns multi-agent readiness, not runnable workers.
- PR #4419 owns non-executing GitHub Actions run/task evidence binding and
  existing SQLite isolation controls. Do not duplicate its Scheduler code.
- PR #4421 owns source-linked LikeC4 architecture views.
- PR #4424 owns original-claim guard independent QA; do not touch its branch.
- PR #4420 owns only this GitHub-native state **design and read-only
  consistency qualification**. Changes to protected Scheduler/publisher,
  provider adapters, credentials and live dispatcher require separate owner
  authorization and exact-head independent runtime proof.

**Acceptance for this PR:** exact-head hosted positive/negative synthetic
tests, no former cloud-host preflight paths, no production authorization, and
a reviewed GitHub-native state decision. **NOT acceptance:** shared durable
cross-run claims, live worker execution or autonomous learning activation.
Keep Draft until the owner accepts this replacement scope.
