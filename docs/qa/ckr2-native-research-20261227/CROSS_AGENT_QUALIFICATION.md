# CKR2 cross-agent native lesson qualification

**Scope:** Draft PR #4493 is the *agent-independent CKR2 protocol and receiving-host integration qualification track*. Qwen is a **test model**, not the product target, a required component, or a fifth authenticated receiving-agent ID.

**Baseline:** merged PR #4491, `main@8f69ae4fad1bd3ba997de39d0000a9bb7af12960` at experiment inception. Read the latest main SHA independently before certification.

## Architectural source of truth

Use `docs/architecture/agent-native-relevance/agent-native-lesson-retrieval.c4`, its `DESIGN_SPEC.md` and `README.md`, and the actual source modules:
- `coding_knowledge_selection.py` and `lesson_preflight.py`: deterministic CKR2 applicability, source-owned restrictions and existing selection semantics.
- `lesson_retrieval_orchestrator.py`: canonical bounded CKR11 retrieval and completeness.
- `agent_native_lesson_relevance.py`: five-candidate packet, exact source revision/provenance, evidence pointer grammar, assessment verification and three-selection cap.
- `agent_native_session_adapter.py`: independently authenticated host binding, actual packet receipt, source reread, one-use/expiry rules.
- `ckr2_agent_native_mcp.py`: restricted two-tool registration seam.
- `ckr2_native_github_exchange.py`: experimental GitHub-comment channel; comment authorship is not a receiving-model session receipt.

LikeC4 `source_defined` is an implementation trace, **not** a live integration receipt. Never infer a provider connection from a diagram edge.

## Distinguish three independent qualifications

1. **Shared contract (offline):** one packet and assessment schema, identical deterministic negative controls and authority restrictions for each named agent ID. Synthetic host fixtures may verify code behavior; they may not certify authenticated providers.
2. **Host integration (per provider, live):** the actual ChatGPT, Claude, Muse or Instinct receiving host independently binds task, agent identity, issue, head, attempt, required lesson IDs and *receipt of the exact packet*, supplies a canonical source reader and registers the protected prepare/submit tools. A provider-attested session must survive tamper, replay, missing-receipt and stale-source negative tests.
3. **Coding benefit (empirical, per test setup):** controlled repair tasks with and without CKR2; identical model, framework, resources, grader and time budgets. This is efficacy evidence, not a prerequisite to prove the pure schema is correct. A particular agent's performance is not general cross-agent performance.

Do not use test success in one layer to mark another layer qualified.

## Qualification matrix

| Candidate receiving host | Shared protocol tests | Real authenticated receiving-host integration | Real source-owned lesson delivery and reread | Coding-effect evidence |
| --- | --- | --- | --- | --- |
| ChatGPT | PASS: focused fixture-only CI (19 passed; 110 deselected) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED |
| Claude | PASS: focused fixture-only CI (19 passed; 110 deselected) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED |
| Muse | PASS: focused fixture-only CI (19 passed; 110 deselected) | NOT VERIFIED | NOT VERIFIED | NOT VERIFIED |
| Instinct | PASS: focused fixture-only CI (19 passed; 110 deselected) | NOT VERIFIED; Stage 2A adapter explicitly unverified | NOT VERIFIED | NOT VERIFIED |

These are **named supported protocol identities**, not claims of active provider sessions. The source contract explicitly permits `chatgpt`, `claude`, `muse`, and `instinct` only.

| Non-production test lane | Purpose | Qualification limit |
| --- | --- | --- |
| Qwen 3.5 4B, Ollama | Cheap independent assessment-format, semantic-relevance and refusal probes; optional coding-agent A/B under mini-SWE | Qwen is not in the supported host-ID set. The frozen harness simulates a receiving host; a Qwen run cannot attest delivery to ChatGPT/Claude/Muse/Instinct. |
| Deterministic pytest | Exact pointer grammar, source policy, identity, replay, one-use, and permission safety for all four IDs | Tests are fixtures, not host credentials or independently proven runtime receipts. |

## Required regression gate (shared contract)

The `ckr2-cross-agent-contract.yml` workflow executes existing production-source tests for:
- Four-ID identical schema and advisory/no-write outcomes.
- Four-ID missing receipt must refuse and burn one-use slot; injected fixture receipt permits exactly one submission.
- Four-ID unauthenticated host blocks before canonical read.
- Cross-agent packet replay refusal.
- Malformed evidence pointers, identity/head/attempt conflicts, source provenance/currentness, hard exclusions and prompt-injection/authority controls.

Do not alter verifier behavior or rewrite invalid evidence pointers to pass tests. Maintain existing CKR11/CKR2 five-preview and three-selection caps, source-owned hard exclusions and separate CKR6 admission.

## Live receiving-host acceptance for each qualified adapter

Collect a privately archived, independently verifiable trace:

1. Trusted host creates authoritative repository, issue, exact head, attempt and agent-session bindings.
2. Host calls **zero-argument** `prepare_agent_lesson_candidates_tool` and receives a complete, source-revision-bound packet from the existing canonical reader.
3. An actual trusted host receive event binds the same packet ID to the same session; do not accept model-authored `authenticated: true`.
4. Receiving agent produces a real relevance assessment and exact permitted evidence pointers.
5. Host calls `submit_agent_lesson_assessment_tool` once. Existing verifier rechecks identity and freshly rereads canonical source.
6. Mutated task/attempt/head/agent/source, missing receipt, cross-agent replay, stale packet, exclusion contradiction, missing mandatory lesson and invalid pointer all fail closed.
7. Verify no GitHub write, CKR6 authorization, deployment or merge authority can arise from a lesson verdict.

Record provider/host, exact SHA, session and receipt attestation (safely redacted), source revision, selected IDs, refusal/pass result, action trace and artifact hashes. Do not publish private task content.

## Evidence status — December 27

- [Schema probe](https://github.com/Blummer92/agent-os/actions/runs/52171679074) showed Qwen can comply with the strict schema on four synthetic cases, yet one semantic negative was wrong.
- [Synthetic negative control](https://github.com/Blummer92/agent-os/actions/runs/52172929334) showed the source-owned hard veto can block a Qwen positive error; its stricter model semantic gate failed. That is **correct verifier separation**, not model correctness.
- [Frozen coding pilot](https://github.com/Blummer92/agent-os/actions/runs/52174307547) successfully repaired its fixture/reference producer, source pin, CLI-help ANSI preflight and mini-SWE packaging environment, but its latest model smoke failed with `RepeatedFormatError` after three calls and **zero executed tool commands**. No valid paired A/B data arose from that run. This is a Qwen/mini-SWE test-lane failure, not generalized CKR2 failure.
- Canonical evidence: [Backlog Evidence & Regressions rows 1839–1840](https://docs.google.com/spreadsheets/d/1rK_dSBhhCVpnNr7YnE44sU57zydDijkOhGigQTcQ0mg/edit#gid=814462707&range=A1839:M1840) and [Mutation Intelligence Evidence Index rows 1211–1212](https://docs.google.com/spreadsheets/d/1W00bk8R0sZmFbviCQS6qK7SOH6ezKnIwGJl2TWADwL0/edit#gid=100108&range=A1211:L1212).

## Observed independent contract CI

- [GitHub Actions run #52175173015](https://github.com/Blummer92/agent-os/actions/runs/52175173015) on exact branch SHA `0b44603ccef8e4a66dc31b9c5b99268ea1b52147` completed **SUCCESS**.
- `19 passed, 110 deselected in 0.20s` from `tests/test_agent_native_lesson_relevance.py`. These were focused shared protocol and fail-closed security controls; this is **not** a pass count for the whole suite.
- Sanitized JUnit artifact `ckr2-cross-agent-contract-52175173015`, ID `18001971997`, SHA-256 `0c4fa7969f20d561ab6aa8bb238d91f5e21e4b13a40494cb96ee4dca6b3952d1`.
- This result verifies source-contract fixtures across the four allowed agent IDs, **not provider authentication or actual lesson receipt by any external host**.

**Current overall status: SHARED CONTRACT FOCUSED CI PASSED; LIVE HOST QUALIFICATION OPEN; CODING EFFECT UNPROVEN.**

Keep #4493 Draft. Do not merge, activate host tools, relax authentication, change source-owned safeguards, add a model service or presume protected CKR6 admission. A follow-up production adapter change belongs in a separate independently reviewed implementation PR when the actual host port exists.
