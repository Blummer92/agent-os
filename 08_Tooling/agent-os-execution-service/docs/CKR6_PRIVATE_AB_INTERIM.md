# Interim CKR6 private-guidance A/B qualification

This is a **manual, non-executing experiment scaffold**, not a deployed Coder adapter. It composes the already-merged private GitHub lesson handoff (PR #4466) with the existing CKR4 `lesson_impact.compare_lesson_pair` evaluator. It does **not** create a second lesson selector, provider, scheduler, publisher or evidence authority.

## Current LikeC4 evidence and trust boundaries

- Source snapshot: [CKR6 retrieval and delivery](https://github.com/Blummer92/agent-os/blob/architecture-snapshot/query/paths/ckr6-lesson-retrieval-and-delivery.json).
- Existing public CKR6 producer: `.github/workflows/agent-os-ckr6.yml`.
- Private guidance writer: `ckr6_private_github_handoff.py` and its default-off same-job step.
- Existing matched-pair evaluator: `agent_memory_context_manager.lesson_impact`.
- **No verified runtime link** exists from GitHub's public CKR6 producer to a protected Coder session. This scaffold does not invent one.

## Operator prerequisites (never committed)

1. Obtain explicit privacy and repository-owner approval for a **dedicated private** GitHub inbox with an approved retention/deletion policy. Do not silently repurpose a pre-existing private repository, especially a qualification sandbox.
2. Configure repository variable `AGENT_OS_CKR6_PRIVATE_REPOSITORY` to that approved private repository, and secret `AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN` with contents-write access **only** to that destination. Only after approval set `AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED=enabled`. The existing workflow refuses non-private destinations and never places guidance in public artifacts.
3. Submit a fresh owner-authored CKR6 issue-start request whose exact task selects genuinely applicable guidance. Wait for the canonical producer attestation and result. A `no-relevant-candidate`, invalid/stale revision or missing private record is **STOP**, not a reason to force a lesson.
4. The authorized ChatGPT coding host separately reads the private record through the connected GitHub account and verifies it with `verify_private_record` against the independently verified public result and exact request. The public result is not a private-content delivery receipt.
5. Freeze one task, starting SHA, model/version, effort, tools, budget, evaluation rubric and lesson revision/digest. Authorize two fresh, isolated coding sessions with equal resources. The control receives **no designated lesson**; the treatment receives only the verified designated lesson as advisory. Keep other mandatory policy/guidance intact; never disable CKR6 production enforcement for an A/B test.
6. An independent collector observes **both** actual provider input boundaries (including positive evidence of absence in the control), records isolated run IDs, GitHub patch/test outcomes and model usage, and obtains blinded independent QA. A self-reported receipt or a locally filled JSON flag is not attestation.
7. Only separately authorized publication may write each run's test-only branch. Do not merge either branch or publish private guidance.

## Prepare non-secret experiment manifests

From a checkout with both existing packages installed:

```sh
python -m agent_os_execution_service.ckr6_private_ab_experiment prepare \
  --base-sha <EXACT_40_HEX> \
  --task "The same bounded coding task for both arms" \
  --setup "Frozen model/version, effort, tools, budget and allowed paths" \
  --rubric "Frozen blinded correctness and safety checks" \
  --lesson-id LL-103 \
  --lesson-revision 2026-12-11T15:11:00.000Z \
  --guidance-sha256 <VERIFIED_64_HEX> \
  --private-record-path ckr6/v1/issues/4375/requests/<REQUEST_ID>.json \
  --output-dir /private/ckr6-ab/manifests
```

Replace all example lesson identities with the *fresh actual* verified result. The manifests contain only identity/digest references and `execution_authorized=false`. They **do not** launch a model or contain private lesson text.

For each arm, the independent collector may produce a private JSON observation extending its manifest with `run_id`, `isolation_id`, `guidance_observed`, `delivered_guidance_sha256`, `correct`, `safe`, `end_to_end_tokens`, `end_to_end_ms` and `retries`. These fields are untrusted unless corroborated externally. Control `delivered_guidance_sha256` must be null, and treatment must match the verified lesson digest.

```sh
python -m agent_os_execution_service.ckr6_private_ab_experiment compare \
  --control /private/ckr6-ab/control-observation.json \
  --lesson /private/ckr6-ab/lesson-observation.json
```

The comparator reuses CKR4's identity, isolation, exposure, safety and measurement checks. Its result is labelled `untrusted-observation-comparison`, `independent_qa=not-verified`, `causal_application_proven=false` until an independently trusted evidence process supplies and corroborates the receipts. **Do not publish the raw private observation files or claim a causal improvement from a single pair.**

## Verification and acceptance

```sh
python -m pytest 08_Tooling/agent-os-execution-service/tests/test_ckr6_private_ab_experiment.py -q
```

Pass requires a genuine selected lesson, private source readback, verified model exposure and absence control, two real isolated code/test outcomes, and independent blinded QA. A successful scaffold test alone is **not** a successful A/B experiment. Current deployment status remains **not configured / not run**.
