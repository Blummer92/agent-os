# CKR2 receiving-agent authenticated-session qualification gate

**Status: HOST INTEGRATION BLOCKED / UNVERIFIED**, despite source-level shared protocol tests. See [CROSS_AGENT_QUALIFICATION.md](./CROSS_AGENT_QUALIFICATION.md) for the four-agent matrix and Qwen test-lane separation.

## As-built architecture

As of merged main `8f69ae4fad1bd3ba997de39d0000a9bb7af12960`:

- `agent_native_session_adapter.AgentNativeLessonSession` creates a bounded packet and validates an assessment against a second canonical read.
- `VerifiedReceivingHost` is a data structure that must be populated by a pre-existing authenticated host's trusted port. The mere presence of `authenticated=True` is **not** a provider attestation.
- `ckr2_agent_native_mcp.register_agent_native_lesson_tools` is a registration seam requiring `verified_host`, `execute_read`, and `validate_issue` callbacks. It is not safe to expose these tools through an unauthenticated general MCP server.
- `ckr2_native_github_exchange` deliberately records `receiving_session_verified=False` for owner-comment assessments, since owner comments are not proof of receipt by a particular ChatGPT session.
- The frozen `native_e2e_v4.py` study explicitly labels its receiving host `MOCK_NOT_AUTHENTICATED` and manufactures a receive packet ID; it cannot qualify this gate.

## Required real-session proof

A qualified host must independently attest the actual receiving agent/session, exact repository/issue/head, attempt binding, supported agent ID, the request and required lessons, and proof that the packet reached *that* session. Revalidate at submission after the source reread. The trusted host must satisfy source provenance and the existing one-use, TTL, replay and negative controls.

Required observable sequence:

1. Host's authenticated task/session callback supplies authoritative request and bindings; no model-authored authentication fields.
2. Invoke registered `prepare_agent_lesson_candidates_tool` with zero task arguments.
3. Bind a trustworthy receive receipt to the same live session and packet.
4. Have the receiving agent judge actual source-owned lesson content and supply exact evidence references.
5. Submit the assessment only once via `submit_agent_lesson_assessment_tool`, and verify current host identity plus a fresh canonical source read.
6. Record encrypted/private source provenance, independent provider receipt and result reference. Do not publish task prose or private lesson text.

## Gaps in currently accessible experiment infrastructure

- The GitHub-hosted Qwen/mini-SWE experiment is a **test-client lane**, not a fifth supported receiving-agent host. It invokes a real local Qwen model but simulates the CKR2 receiving-host callback and uses synthetic lessons. Run #52174307547 failed its mini-SWE tool-use smoke after a `RepeatedFormatError` (three model calls, zero executed commands); neither a usable paired coding outcome nor a provider-attested ChatGPT/Claude/Muse/Instinct session is established.
- The normal ChatGPT GitHub/Google Drive connectors in this investigation do not expose a protected `prepare_agent_lesson_candidates_tool` / `submit_agent_lesson_assessment_tool` pair or authenticated host receive binding. GitHub read/write access is not the same as an authenticated CKR2 receiving-agent transport.
- No CKR6 owner authorization, signed producer receipt, deployment approval, or source-owned real Notion lesson reread is established by these QA workflows.

**Next prerequisite:** The owner must configure a genuinely supported receiving agent host to register the two tools on its protected session, provide authenticated host bindings and canonical read executor, then run the above sequence. Until that evidence exists, the verdict remains **BLOCKED BY AUTHENTICATION OR HOST INTEGRATION**, regardless of synthetic CI passes or successful coding repairs.

This document intentionally changes no production code, permission boundary, protected host setting, or CKR6 admission flow.
