# CKR6 semantic retrieval and verified delivery: one pipeline

## Branch integration — corrected record (F7)

- PR #4467 owns the existing read-only MCP guidance consumer, protected Coder
  delivery, private record verification, and provider receiving receipt.
- **Correction:** PR #4462's semantic code is **already merged into the
  #4467 branch** at merge commit `0b7577959bd17b48846f36312e1e5f8c7ee70e7b`.
  It is not merely stacked awaiting a later retarget, and any earlier
  "merge #4467 first, then retarget #4462" description is superseded by
  that fact.
- The synthetic `semantic_discovery_shadow.py` remains research-only.
  The real `semantic_lesson_vectors.py` now has an opt-in caller in CKR11's
  complete-snapshot orchestrator. It cannot produce or authorize CKR6 guidance
  directly; its narrowly scoped ranking suggestions are still governed by CKR2.
- Their presence in this branch grants **no** governance approval, no
  activation, no selection authority, and no merge authorization. The
  #4462 governance state (HOLD / no merge authorization) is unchanged by
  inclusion here.
- The owner directed connecting the existing semantic engine in the combined
  #4467 PR on 2026-12-23. This does not authorize deployment, private
  embedding-host installation, bypassing independent QA, or merging the PR.
- Both campaigns remain registered in the shared
  `scripts/quality_ci/mutmut_campaign.py`. No second mutation harness or
  second CKR2 selector was introduced by the branch integration.

## End-to-end contract (integrated opt-in at CKR11; deployment NOT verified)

```text
owner-authorized task / exact PR head
 -> existing canonical CKR11 read-only Notion source (complete snapshot)
 -> normalize_lesson_row / LessonRecordEvidence
 -> CKR2 bounded lexical ranking + retained relevance buckets (at most 5 finalists)
 -> optional semantic_lesson_vectors.find_real_lesson_vectors (ONLY those finalists)
 -> CKR11 same-bucket semantic reranking proposal
 -> CKR2 independent revalidation (applicability and vetoes)
 -> existing CKR6 authenticated producer / private GitHub handoff
 -> PR #4467 retrieve_agent_os_verified_guidance_tool
    OR protected Coder provider receiving boundary
 -> independently verified model-received receipt and observed application
```

Semantic results cannot be fed straight to the private MCP tool: that tool
only reads already-selected, producer-verified lessons. Do not turn vector
similarity into a selected lesson or bypass CKR2's five-candidate budget,
applicability, exclusion, provenance, source revision, and currentness checks.

## Unclosed gaps

1. CKR11's `orchestrate_lesson_retrieval` now calls the existing vector engine
   only after its own terminal complete snapshot, normalization and a
   `sufficient` CKR2 result, when `AGENT_OS_CKR11_VECTOR_MODE=on` is configured.
   The engine embeds ONLY the at-most-five bounded finalists, not the whole
   catalog, eliminating unnecessary local inference. That call cannot issue
   another Notion query. Only those finalists may be reordered within the
   SAME lexical relevance bucket; CKR2 must independently return `sufficient`
   for BOTH original and proposed orders. Semantic-only candidates cannot
   be discovered or admitted by this implementation; that remains a separate
   relevance-policy decision requiring calibrated hard-negative evidence.
2. A real owner-approved pinned local embedding runtime, model digest, private
   lesson custody policy and verified host installation are still missing.
   Without those, the new path reports `semantic_state=unavailable` and makes
   no semantic ranking change; default is disabled. Runtime configuration is
   `AGENT_OS_CKR11_VECTOR_MODEL`, `AGENT_OS_CKR11_VECTOR_DIMENSIONS`, optional
   `AGENT_OS_CKR11_VECTOR_PORT` (default 11434), and optional
   `AGENT_OS_CKR11_VECTOR_TIMEOUT` (default 20). These variables alone do NOT
   grant approval; the real engine verifies its root-owned host attestation
   before any private embedding request. No remote embedding service is used.
3. The existing CKR2 relevance matcher still abstains on semantic-only leads.
   A vector score does not bypass that abstention. Independent blinded
   positive and hard-negative evidence is required before changing relevance
   policy or admitting a semantic-only lesson.
4. No live external MCP client connection, real provider-received lesson,
   or verified coding outcome has been observed.
5. Resolve main-branch merge conflicts and run both PRs' exact-head positive
   and negative mutation campaigns plus aggregate CI and independent QA.
6. The existing PR #4467 workflow now includes a focused read-only CKR11
   semantic test job; do not infer qualification from the private Coder
   mutation job's unrelated baseline suite.
   Historical green checks do not qualify the combined tree.

## Merge order

There is no longer a clean "#4467 first, #4462 retargets after" order:
the semantic code is already inside the #4467 branch (see above). Before
any merge, this combined opt-in implementation must pass its own exact-head qualification (CI, hosted
mutation lanes, independent QA), and the unclosed gaps above remain
unclosed. Do not merge the semantic code as an operational feature until
those gaps are resolved and separately authorized.

No new server, runner, selector, authority, secret, or runtime activation is
authorized by this document.
