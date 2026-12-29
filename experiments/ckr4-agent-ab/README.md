# CKR4 coding-agent A/B pilot

Part of #4520; coordinate with #4218, #1146, #4375 and #4054.

## Present capability

The offline workflow qualifies historical tasks in fresh detached worktrees.
It uses zero model credentials and makes zero model calls. Its report contains
the tested harness commit, manifest and fixture digests, and individual test
outcomes.

Development cases are historical LL-37 and LL-38 bugs already repaired in
PR #4512. The source baseline, public historical test revision and expected
case outcomes are frozen in `tasks.json`. Qualification requires the named
assertions to fail before the fix, the named controls to pass both times, and
every case to pass on the repaired reference. The checked-in tests are
developmental fixtures. An eventual live experiment needs independently selected
unseen tasks for effectiveness claims.

## Execution

```
python -m unittest discover -s experiments/ckr4-agent-ab -p 'test_*.py' -v
python experiments/ckr4-agent-ab/preflight.py --offline \
  --expected-sha "$(git rev-parse HEAD)" --report /tmp/ckr4-agent-ab-offline.json
```

GitHub Actions [manual offline dispatch](/.github/workflows/ckr4-real-coding-ab-qualification.yml)
requires `expected_sha` and uses `contents: read`. A PR can run the
no-cost offline qualification without exposing secrets.

## Hosted execution boundary

An owner-dispatched GitHub-hosted job can orchestrate a future run. Passing an
OpenAI key into Codex alongside a PR checkout would put the credential-bearing
harness, task code and generated commands on the same runner. GitHub job
permissions and Codex workspace-write mode alone leave that proposed boundary
unverified.

Use a trusted harness from a reviewed immutable commit and a separate,
credential-free worker for each arm. The credential-bearing harness owns model
transport, request budgets, verified guidance and receipt capture. Workers
receive a history-free copy of the same frozen task source and use the same
tool policy. Keep independent grading on a fresh credential-free runner.
Transfer only the scoped patch and validated run identity to grading. Keep the
tests and fixed reference out of the coding workspaces and keep provider traces
and private lesson text out of public artifacts. Before enabling execution,
independently verify filesystem and network isolation and how tool inputs and
outputs are kept from transferring private guidance to a worker.

The candidate CLI is [Codex 0.180.0](https://github.com/openai/codex/releases/tag/rust-v0.180.0).
Its [checked-in model catalog](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/models.json#L182)
lists `gpt-6.2-sol` and its noninteractive `exec --json` interface emits
structured events. Pin the release binary and verify its platform digest. Use
identical model, reasoning effort, tool, time, turn and token settings in both
arms. Account access, receipt readback and budget enforcement remain live
qualification gates. A CLI timeout is a wall-clock ceiling. A paid dispatch
also requires an owner-approved spend amount and independent provider
enforcement.

## Existing owners and experiment outcomes

- CKR2 owns relevance selection. Use the [lesson retrieval orchestrator](/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_retrieval_orchestrator.py)
  and the existing [CKR6 preflight](/08_Tooling/agent-memory-context-manager/CKR6_LESSON_PREFLIGHT.md).
  The treatment request comes from the task without a designated LL-37 or
  LL-38 ID. Record selection, completed abstention and incomplete retrieval as
  distinct outcomes.
- Reuse [verified private guidance resolution](/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_private_coder_delivery.py)
  for the exact source revision, digest and approved request binding. Extend the
  reviewed [ModelGateway provider boundary](/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_model_gateway/provider.py)
  only after selecting a supported credential-separated transport for Codex.
  The current transports are Agent OS v1 and Anthropic Messages. Provider
  request and receipt evidence must bind the treatment guidance before the
  first coding action.
- The existing [CKR6 pair preparation](/08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_private_ab_experiment.py)
  binds a designated guidance revision for offline comparison. When autonomous
  selection yields verified guidance and both arms are independently graded,
  use [lesson impact](/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_impact.py)
  to compare the matched results. Record abstentions and failures in the total
  attempted population. Keep selection accuracy separate from the matched
  outcome of verified delivery.
- Use fresh sessions and counterbalanced arm order. Record first-attempt repair,
  independent test outcomes, retries, elapsed time, input and output tokens,
  retrieval overhead, observed billing, and safety failures. Report provider
  delivery and independent application evidence separately. One historical
  pair qualifies feasibility. Generalization requires independently selected,
  previously unseen work.

## Gate C/D no-cost contract (not a live agent runner)

The `gate_cd_contract.py` contract consumes a Gate A report from the **same
exact tested commit and manifest**. It freezes a counterbalanced schedule for
the two developmental tasks, distinct per-arm run and isolation IDs, held-out
fixture identities and the permitted case names. The Actions workflow now
generates that unrun plan after its original red/green preflight.

`provisional_grades` rejects extra worker-supplied fields, swapped identities,
missing and extra cases, timeouts misrepresented as success, and duplicate arm
reports. Its output is **untrusted grading observations**, not independent
scoring or a CKR4 lesson-effectiveness comparison. The real grader must own
the hidden-test bytes, use isolated fresh workspaces and attest to actual
provider and grading evidence before invoking the existing
`lesson_impact.py` comparator.

This change does not connect Codex or enable any model dispatch. Its plan
unconditionally contains `api_spending_authorized: false`,
`execution_enabled: false`, `model_calls: 0`, `matched_pairs: 0`, and
`lesson_effectiveness_measured: false`. The owner must separately authorize
spend, and the protected credential-separated provider transport, authenticated
guidance receipt, enforceable budget, and private independent grader remain
unqualified.
