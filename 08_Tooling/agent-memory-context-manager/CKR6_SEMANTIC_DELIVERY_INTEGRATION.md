# CKR6 semantic retrieval and verified delivery: one pipeline

## Branch integration

- PR #4467 owns the existing read-only MCP guidance consumer, protected Coder
  delivery, private record verification, and provider receiving receipt.
- PR #4462 is stacked on #4467 and owns the real-lesson semantic discovery
  engine plus the separate offline synthetic shadow.
- Both campaigns remain registered in the shared
  `scripts/quality_ci/mutmut_campaign.py`. No second mutation harness or
  second CKR2 selector was introduced by the branch integration.

## End-to-end contract (NOT YET IMPLEMENTED)

```text
owner-authorized task / exact PR head
 -> existing canonical CKR11 read-only Notion source (complete snapshot)
 -> normalize_lesson_row / LessonRecordEvidence
 -> semantic_lesson_vectors.find_real_lesson_vectors (candidate IDs only)
 -> CKR2 select_coding_knowledge (independent applicability and vetoes)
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

1. There is no call from CKR11's live
   `orchestrate_lesson_retrieval` to the real vector engine yet. The
   vector module currently requires a host-asserted complete snapshot; a
   trusted host must independently establish completeness.
2. There is no owner-approved pinned local embedding runtime, model digest,
   private lesson data custody policy, or approved host deployment.
3. The existing CKR2 relevance matcher may abstain on semantic-only leads;
   a vector score must not be used to bypass that abstention. Independent
   blinded positive and hard-negative evidence is required before changing
   relevance policy.
4. No live external MCP client connection, real provider-received lesson,
   or verified coding outcome has been observed.
5. Resolve main-branch merge conflicts and run both PRs' exact-head positive
   and negative mutation campaigns plus aggregate CI and independent QA.
   Historical green checks do not qualify the combined tree.

## Merge order

Merge #4467 to main only after its own qualification. PR #4462 then targets
main, retaining its independent semantic scope. Do not merge #4462 as an
operational semantic feature until the unclosed gaps above are resolved.

No new server, runner, selector, authority, secret, or runtime activation is
authorized by this document.
