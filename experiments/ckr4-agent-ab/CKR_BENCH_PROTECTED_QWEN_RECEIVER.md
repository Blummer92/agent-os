# Protected CKR -> Qwen receiver (experimental; NOT enabled)

PR #4529, stacked on Draft #4528. The source-owned adapter
`ckr_bench_qwen_receiver.py` provides the missing **receiving-side** link
without duplicating CKR2 lesson selection or CKR6 private record verification.

## Actual data flow

1. An owner-approved private CKR6 publisher has already committed a selected
   lesson to the dedicated PRIVATE inbox, and the owner has installed the
   signed record/attestation pin on a **separate trusted host**. The public
   bridge posts its exact producer attestation.
2. That host uses the EXISTING
   `retrieve_agent_os_verified_guidance_tool(repo, pr, request_id, "pr", sha)`.
   This canonical reader re-checks the exact Draft PR head, owner-authored
   original comment, producer Actions proof, immutable private record,
   selection, revision, and guidance digest. No public PR content can supply
   or substitute private guidance.
3. The experimental receiver binds the exact preregistered task/source/
   model/lesson/placebo identities, recomputes the selected lesson digest,
   checks the full locally installed Qwen3.5 model digest via Ollama's
   localhost tags endpoint, then requires the **existing protected CKR6
   O_EXCL/fsync fence** (`claim_with_owner_pinned_ckr6_fence`). The sealed
   live entrypoint (`run_private_three_arm_attempt`) refuses unless the
   owner-installed service configuration has
   `AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED=enabled` and an exact SHA256
   of the frozen canonical JSON spec in
   `AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256`. These are owner-installed
   values, NOT PR inputs; the public entrypoint accepts no fake reader,
   sender, or fence callbacks. Missing configuration refuses all model calls.
4. In isolated host-controlled sessions it sends the **same task and
   limits**, in frozen order, to local Ollama over 127.0.0.1. Arms are
   no lesson, registered unrelated placebo, and authentic applicable CKR
   guidance. Only the treatment contains the original private lesson text.
   This is a one-request direct-edit interface, not another interface A/B.
5. It accepts only a unique exact source substring replacement which
   leaves syntactically valid Python. It never edits workspace files, invokes
   shell commands, reads grader tests, or publishes to GitHub.
6. It returns **PRIVATE** candidate source and text-free hashes/usage/status
   receipts. The local HTTP response alone is
   `local-client-request-and-http-response-only`, not an independent
   provider input receipt. This code does not claim application, independent
   QA or benchmark uplift. A credential-free **separate grader** must later
   grade the original full hidden regression and validate patch/source hashes.

## Important operational requirements

- This PR is **NOT a deployable trusted host** and MUST NOT be run with
  private tokens in a public PR worker. The standalone adapter has no
  public workflow model dispatch or automatic private-host activation.
- The protected service operator installs a stable root/service-owned
  `AGENT_OS_CKR6_DISPATCH_FENCE_DIR` with no group/other permission bits;
  the existing fence is durable across retries. A temporary per-run path
  defeats replay protection and MUST NOT be used.
- The canonical spec hash is SHA256 of UTF-8 JSON with
  `json.dumps(spec, sort_keys=True, separators=(\",\", \":\"), allow_nan=False)`.
  The owner pins it independently after preregistration; public PR JSON
  asserting `frozen=true` has no authority.
- A protected owner-controlled deployment must review and install an
  immutable trusted release of this adapter (not arbitrary unreviewed PR
  code); install independently authenticated CKR2/CKR6 reader inputs;
  isolate a local Qwen inference process from token environments; install
  private durable claim storage; and independently observe actual inference
  inputs and workspace results. Those are not currently demonstrated.
- The existing CKR6 issue #4520 result #8192079037 selected LL-38 for an
  **issue-start diagnostic**, not an exact-PR authenticated Qwen session.
  It CANNOT be promoted to the treatment without a fresh canonical
  owner-authored exact Draft PR request, private record pin, independent
  applicability review, and receipt.
- Source candidates may unintentionally contain fragments of lesson text.
  Do not publish raw candidates or model output in public artifact storage.
  Independent leakage screening and least-privilege grader handoff are
  prerequisites to publishing even a code patch.
- The unrelated placebo must be documented and independently adjudicated
  BEFORE trial dispatch. Matching by length and general structure is an
  experimental design decision to pre-register, not a guarantee in code.
- Current source trials are developer only; the 83 untouched 100-case
  regressions and future external holdouts cannot be reused as tuned cases.
- Previous CI readiness 7/7 and CKR6 source contract 225/225 successes prove
  only contract behavior. This receiver's fake-model CI tests prove wiring
  and fail-closed behavior, **NOT** real private delivery or performance.
- No new campaign wave at or after **2026-12-29 17:49:17 UTC**. No timer reset.
  No auto-merge, protected production modification, Notion or provider secret
  exposure, free-runner expansion, or paid model API spending.

## Independent verification

On a source checkout with installed development dependencies:

```sh
python -m pytest -q experiments/ckr4-agent-ab/test_ckr_bench_qwen_receiver.py
python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_agent_guidance_mcp.py 08_Tooling/agent-os-execution-service/tests/test_ckr6_private_ab_experiment.py
```

The synthetic positive test checks that actual composed guidance appears
ONLY in treatment's Qwen request, with byte-hashed receipts and a valid
source-only patch. Negative tests reject missing/stale/fake identities,
tampered private text and replay, no durable host claim, incorrect model,
extra edit fields and unqualified preregistration. The live model runner
remains blocked pending owner-controlled host deployment and independent
end-to-end model input/hidden grading evidence.
