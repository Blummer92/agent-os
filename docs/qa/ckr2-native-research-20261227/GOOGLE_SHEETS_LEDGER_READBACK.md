# CKR2 authoritative Google Sheets ledger readback — December 27, 2026

**Publication status: VERIFIED APPENDED TO BOTH GOOGLE SHEETS LEDGERS.** This document preserves the original investigation intake and records the actual ledger readback. The authoritative ledgers are not Notion databases.

## Entry CKR2-QWEN-SCHEMA-20261227

- Source baseline: merged CKR2 commit `8f69ae4fad1bd3ba997de39d0000a9bb7af12960`.
- Primary run: https://github.com/Blummer92/agent-os/actions/runs/52171679074; source SHA `9cc2351f73914cb5669cb9b06b1541a195fad592`; artifact `18001625704`.
- Reproduced: offline contract probes passed; four serial Qwen 4B structured assessments were verifier-accepted; three expected selections matched. TTL-only negative case was wrongly selected by the receiving model. A workflow failure must not be called a schema failure.
- Source: experiment Qwen schema fixture `qa/ckr2_native_schema_probe_20261227.py`, not a production authenticated receiving session.
- Follow-up: https://github.com/Blummer92/agent-os/actions/runs/52172929334 at `81c407d3b2ca3a5f2079c548ab91f05950f4fd76`; all nine offline controls passed including forced relevant TTL veto, two Qwen responses passed strict reference verification. Cross-trust: model relevant=[LL-102], CKR2 selected=[LL-102], gold=[LL-102]. PR-only negative: **model relevant=[LL-102] but CKR2 selected=[] and gold=[]**, so the structured model had a documented semantic false positive correctly vetoed by source-owned exclusions. Details in artifact 18000966866 (privacy-safe result.json). This follow-up failed its stricter semantic gate; do not record as overall pass.
- Status: STRUCTURED-OUTPUT-REFS VERIFIED IN BOUNDED PROBES; SEMANTIC RELEVANCE UNQUALIFIED; HOST AUTH UNQUALIFIED.

## Entry CKR2-FOCUSED-HARNESS-20261227

- Original run: https://github.com/Blummer92/agent-os/actions/runs/52171745281; frozen pilot commit `9cc3ce0cd9b3f4592625e8f36ba4ab81ee214c75`; original artifact `18000423764`.
- Original failure: `task_reference contains control characters` before model-backed coding A/B. The frozen source built a `CodingKnowledgeRequest.task_reference` directly from multiline `ISSUE.md`. That contradicts the request contract; it is a synthetic fixture-producer bug. Strict production control-character checks must remain.
- Repaired producer: `qa/ckr2_focused_pilot_overlay.py` on Draft PR https://github.com/Blummer92/agent-os/pull/4493. Verifies the exact original `protocol_pilot.py` SHA (`029bb922ff0112d0a06e9c9758e6faf57b2e3233d78497998f7b782a0488c698`), folds trusted issue-file whitespace to a single line without truncation, preserves full `ISSUE.md` as separate mini-SWE-agent task, and records patched source SHA. Production verifier unchanged.
- First post-repair run: https://github.com/Blummer92/agent-os/actions/runs/52173604577. Original archive checksum and source hashes valid; 8/8 offline tests and 8/8 scenario baseline/reference checks passed; trusted fixture references verified. Stopped at source-SHA reachability preflight due to shallow Git checkout; no Qwen coding arms executed.
- Follow-up commit `d7d902b49ca084b31e6d05555bc1cebc6feed620` fetches the exact merged CKR2 commit object before preflight. Run: https://github.com/Blummer92/agent-os/actions/runs/52173647223. **Final outcome: FAILED at real mini smoke** after source/offline/mini/Ollama checks passed: mini-SWE-agent was installed into Python user-site, but the sandboxed subprocess uses a different `HOME` and could not import `minisweagent`. See job #161334360623. Run #52174045191 with fixed CLI rendering reproduced the same module import failure. The source-pinned smoke still has zero valid model coding arms.
- Status: FIXTURE-PRODUCER REPAIR REPRODUCED; PINNED PRECHECK REPAIRED; REAL CODING EFFECT AND LIVE HOST AUTH NOT ESTABLISHED.

- Corrected import isolation by installing mini-SWE-agent in dedicated virtualenv, commit `1a46b1d901f6cbbc8e3d6400a0ea54b2f43b89cd`; new run [#52174307547](https://github.com/Blummer92/agent-os/actions/runs/52174307547) reached real mini-SWE/Qwen tool-use smoke. At creation of this update the smoke and A/B remain unqualified until job completion and artifact inspection.

## Architecture and qualification

- LikeC4 source: `docs/architecture/agent-native-relevance/agent-native-lesson-retrieval.c4` plus its DESIGN_SPEC and README.
- Source verifier `agent_native_lesson_relevance.verify_agent_lesson_assessment` remains strict and independently enforces allowed evidence references and source-owned hard vetoes.
- `agent_native_session_adapter.AgentNativeLessonSession` requires `VerifiedReceivingHost` supplied by an **independently authenticated host**; its type name or `authenticated=True` constructed by a test is not provider attestation.
- `ckr2_native_github_exchange` explicitly records `receiving_session_verified=False` for GitHub owner comments; the exchange is not provider-attested.
- Neither earlier synthetic session nor this pilot certifies provider-attested real ChatGPT/Claude/Muse/Instinct session, Notion source-owned lesson receipt, or CKR6 admission.
- Original Qwen coding A/B reconstructed scenario results: 0 valid matched pairs (16 arm files had infrastructure errors). A checked-in harness is not evidence of a model coding improvement.

**Qualification verdict at ledger creation: ADDITIONAL REMEDIATION REQUIRED.** No production enablement, no CKR6 authorization, no merge. Revise only with actual completed-run evidence and precise SHA.

## Verified Google Sheets readback

Actual append and readback completed:
- Backlog Reconciliation Ledger, tab **Evidence & Regressions**: rows **1839–1840**. [Open verified rows](https://docs.google.com/spreadsheets/d/1rK_dSBhhCVpnNr7YnE44sU57zydDijkOhGigQTcQ0mg/edit#gid=814462707&range=A1839:M1840).
- Mutation Intelligence & Code Optimization, tab **Evidence Index**: rows **1211–1212**. [Open verified rows](https://docs.google.com/spreadsheets/d/1W00bk8R0sZmFbviCQS6qK7SOH6ezKnIwGJl2TWADwL0/edit#gid=100108&range=A1211:L1212).
- Backlog IDs: `CKR2-PR4493-QWEN-VERIFIER-20261227`; `CKR2-PR4493-HARNESS-REPAIR-20261227`.
- Evidence Index IDs: `EVID-CKR2-PR4493-QWEN-VERIFIER-20261227`; `EVID-CKR2-PR4493-HARNESS-REPAIR-20261227`.

Each record is qualified narrowly. Current experimental workflow and source integrity do not certify production or authenticated receiving host. Google Sheets cells were read back after write.
