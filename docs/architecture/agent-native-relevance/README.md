# CKR2 agent-native lesson relevance — implementation trace

**PR:** https://github.com/Blummer92/agent-os/pull/4491  
**Source baseline:** main@671a5e4e8b717a65103b7b90b70efad12288371b  
**Consolidation:** PR #4490's named-matcher correction and tests are included in Draft #4491; historical #4490 mutation evidence retains its original SHA and is not transferable to the combined head.

## What is implemented on this Draft branch

1. `agent_native_lesson_relevance.py`: immutable neutral packet and exact
   task/issue/head/attempt/agent-bound ID, source-revision preview digests,
   model response schema validation, one assessment per candidate, source-owned
   applicability veto, mandatory-ID and tie holds. All results advisory-only.
   Previews are ordered by required IDs, mentioned IDs, CKR2 match strength
   and task-word overlap. Match strength ranks and never filters: two of the
   five places go first to lessons the matcher missed that share task words.
   A veto rejects its own lesson; CKR2 then decides sufficiency from the rest,
   and a vetoed required lesson still blocks. Unusable or conflicting rows
   block only when they are previewed or required.
2. `lesson_retrieval_orchestrator.py`: a *private* complete-normalized-source
   callback before lexical five-identity pre-cut. It always reads the whole
   source, so a mentioned lesson cannot hide a required one. Existing canonical bounded
   Notion reader and complete-pagination refusal remain unchanged.
3. `coding_knowledge_selection.py` + `lesson_preflight.py`: single CKR2
   safety pipeline accepts private validated relevance input; public deterministic
   callers preserve their default behavior. This is **not** a second selector.
4. `tests/test_agent_native_lesson_relevance.py`: deterministic packet,
   semantic paraphrase, malformed input, source veto, identity, tie, no-authority,
   and backward-compatibility tests; bounded GitHub Actions QA workflow.

Instinct is a fourth named receiving-agent protocol participant. This is **not** a live Instinct adapter or a provider receive receipt. The existing Stage 2A Scheduler binding still returns `instinct-adapter-unverified` and must not be weakened. The same constraint applies to other agents without an authenticated receiving-session bridge.\n\nThe receiving model has **not** been called by any of this code: the assessment
is input data from an already-active receiving model. There are no model keys,
embedding stores, vector indexes or new Notion read/write clients.

## LikeC4

See `agent-native-lesson-retrieval.c4` for three isolated views:
`current_ckr2_source`, `target_agent_native_design`,
`trust_and_delivery_gaps`. Existing overlays are source-pinned to earlier
commits, so **source-defined edges are not execution receipts**. New
agent/session delivery edges are not runtime verified.

## Native assessment: positive guidance versus hard exclusions

The existing deterministic CKR2 selector still requires its own positive
applicability evidence. On the opt-in native route, missing lexical overlap
with a source-owned positive example is not an observed false condition: the
authenticated receiving model judges the task against the lesson guidance.
An exact source-owned file or definition requirement, an active exclusion,
a source contradiction, malformed applicability evidence, stale/conflicting
provenance, or a trusted required-lesson failure still blocks the native verdict.
Both sides of file-path comparison must be valid repository-relative paths.
This distinction does not authorize model-created policy, CKR6 admission,
GitHub writes, deployment or merge. The protocol is still not live-qualified.

## Remaining acceptance boundaries

- A real authenticated ChatGPT, Claude, Muse or Instinct host must expose prepare/submit
  tools and supply verified agent/session/attempt/head metadata.
- A receiving-host adapter must enforce one-use assessment, source freshness
  readback and actual receive-event binding; a client-provided agent name is not
  authentication.
- Full exact-head CI, targeted mutation tests, adversarial QA, and owner
  review of identity/held-request outcomes are required.
- CKR6 owner admission, protected Scheduler execution, and GitHub publication
  remain independent; this Draft creates **zero execution authority**.

Do not enable a production feature flag, register an unsupported host port,
mark this PR READY, or merge it from the design/contract tests alone.
