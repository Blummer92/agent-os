# CKR6 semantic retrieval and verified delivery: one pipeline

## Branch integration — corrected record (F7)

- PR #4467 owns the existing read-only MCP guidance consumer, protected Coder
  delivery, private record verification, and provider receiving receipt.
- **Correction:** PR #4462's semantic code is **already merged into the
  #4467 branch** at merge commit `0b7577959bd17b48846f36312e1e5f8c7ee70e7b`.
  It is not merely stacked awaiting a later retarget, and any earlier
  "merge #4467 first, then retarget #4462" description is superseded by
  that fact.
- The semantic modules (`semantic_lesson_vectors.py`,
  `semantic_discovery_shadow.py`) remain **shadow/research-only**. A
  repository grep at the remediation head found no production caller:
  references outside the modules themselves are confined to tests and the
  mutation-campaign registry in `scripts/quality_ci/mutmut_campaign.py`.
- Their presence in this branch grants **no** governance approval, no
  activation, no selection authority, and no merge authorization. The
  #4462 governance state (HOLD / no merge authorization) is unchanged by
  inclusion here.
- **Owner decision required before merge:** Zachary must choose either
  (a) split the semantic code back out of #4467, or (b) explicitly accept
  and re-scope #4467 as a combined PR. Remediation did not split it out
  and did not make that decision.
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

There is no longer a clean "#4467 first, #4462 retargets after" order:
the semantic code is already inside the #4467 branch (see above). Before
any merge, the owner split-vs-accept-combined decision must be made, the
combined tree must pass its own exact-head qualification (CI, hosted
mutation lanes, independent QA), and the unclosed gaps above remain
unclosed. Do not merge the semantic code as an operational feature until
those gaps are resolved and separately authorized.

No new server, runner, selector, authority, secret, or runtime activation is
authorized by this document.
