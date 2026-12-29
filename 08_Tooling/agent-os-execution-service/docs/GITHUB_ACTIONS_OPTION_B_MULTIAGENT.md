# Option B: GitHub-hosted multi-agent execution qualification

**Status:** Stage 1 implemented (read-only qualification); Stage 2 execution **not implemented or activated**. Ubuntu is a separate test bench, not an Agent OS production Scheduler.

## Intended orchestration

GitHub MCP / owner-authorized task -> existing GitHub Actions CKR6 producer -> exact-head prewrite admission -> **existing** Workflow Scheduler's single durable claim -> approved agent-specific execution port -> independent receipt and QA -> separately authorized publication.

The canonical agent surfaces are **Claude, Muse, ChatGPT and Instinct**. Their existence in documentation is not a verified runnable adapter, and none of them acquires authority merely from routing metadata.

## Implemented in Stage 1

The existing `.github/workflows/agent-os-actions-qa-runner.yml` runs on GitHub-hosted `ubuntu-latest`, checks out the exact SHA, executes existing Scheduler tests, and now records deterministic, SHA-bound multi-agent readiness through `scripts/agent_os_actions_multiagent_readiness.py`.

The evidence records source contract presence separately from authenticated agent runtime availability, originally approved task authority, Scheduler claim continuity, and provider receipt verification. The artifact explicitly sets all runtime/execution/QA/production authorization flags to false. Instinct is reported as an unverified adapter; Muse's connected GitHub session and ChatGPT's Orchestrator are not falsely represented as subprocess providers. No provider or GitHub write credential is supplied.

The evaluator fails closed for invalid or stale SHA, unavailable checkout and missing output directory. Tests include negative and exact-head controls.

## Stage 2 design prerequisites (not implemented)

1. Reuse the existing Scheduler's **one authoritative durable claim**; design a shared atomic reservation usable across GitHub-hosted ephemeral job lifetimes with crash/timeout uncertainty readback. GitHub artifacts, workflow concurrency groups, labels, or comments are evidence, **not** proof of a one-use claim.
2. Keep the already-admitted CKR6 producer and prewrite gate, including exact head, task digest, producer terminal attestation and independent protected revalidation. Issue creation itself is not coding authorization. Retain the owner's decision not to create an `issues:opened` auto-coding subscriber.
3. Define independently approved execution ports per agent: existing protected Claude adapter; connected-session Muse and ChatGPT transports only where explicitly supported; Instinct remains unavailable until a reviewed adapter and authentication contract exist. Do not auto-substitute a different model/agent without an owner-scoped capability grant.
4. Isolate agent credentials from GitHub publication credentials and private CKR6 material. An ephemeral GitHub-hosted runner is not automatically a credential-isolated sandbox; qualify process/network boundaries and provenance.
5. Bind verified CKR6 guidance to the actual agent receive event, not prompt construction alone. Independently verify provider/session receipts and task-specific behavioral decisions.
6. Preserve exact-head independent QA, idempotent crash recovery, revocation and a separately granted publication transaction. Never equate a successful Actions job or a passing test with permission to merge, deploy, or publish.
7. Only after independent host-level qualification and explicit owner authorization may the existing protected dispatch job be replaced with a proved GitHub-hosted alternative. Do **not** simply change its `runs-on` field or enable `AGENT_OS_CKR6_PROTECTED_HOST_ENABLED`.

## Acceptance gate for execution

Until *all* Stage 2 prerequisites have independent evidence, the official result is `blocked-needs-protected-execution-binding`, `execution_authorized=false`. CI checks readiness and regression properties, not live coding.

Existing workstreams #4373, #4374, #4376, #4377 and #4410 remain untouched. This change is additive to the previously read-only hosted QA lane and does not merge or activate anything.
