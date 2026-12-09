# CKR6 controlled ChatGPT coding ingress (review-only)

This candidate adds an isolated MCP profile, `chatgpt-ckr6-controlled-coding`,
containing exactly one tool:
`submit_agent_os_ckr6_controlled_task_tool(task_id)`.

It does **not** expand the existing four-tool `chatgpt-ckr6-opt-in` profile.
It does not create a new coding provider, Scheduler, grant, CLI shell, workspace
path, arbitrary command, GitHub writer, or model callback.

## Protected host responsibility

The protected host must install a `ControlledCodingEntrypoint` before
starting the MCP listener. The controller must be built from
`build_production_ckr6_service().host()` with CKR6 enabled, effective mode
`enforce`, and `require_verified_task_preflight=true`.

The installed host supplies **three** privileged adapters, never MCP arguments:

- `authenticate_caller()`: independently authenticate the invoking client.
  The MCP tool argument is not an identity or authorization.
- `lookup_protected_task(task_id)`: read the original owner-approved
  `ScopedTaskApproval` and trusted `TrustedTaskMetadata` from protected
  state; never infer either from chat prose, PR body, or tool input.
- `verify_current()` and `run_claimed(...)` on the returned task:
  revalidate the original authenticated grant, revocation, exact live PR/head,
  issue criteria and approved paths; then execute only a protected,
  **durable Scheduler-claim-bound, single-use** coding callback.

The controller checks the trusted assignment before CKR6, invokes the existing
`TrustedCoderHost.run`, and rechecks the assignment immediately before the
protected coding callback. Missing, blocked, untrusted or stale evidence
refuses dispatch. An uncertain callback never triggers an automatic retry.
The response never claims independent QA, verified edits, merge or execution
authority.

**Deployment is blocked:** this PR does not install real protected adapters
or demonstrate an authenticated MCP client, a durable Scheduler claim,
a capable worker, or a hosted sentinel-file run. It provides a bounded
host-composition seam and offline regression fixtures, not a complete
production integration. The in-memory duplicate guard is not crash durable;
the supplied Scheduler callback must enforce at-most-once execution itself.

## Native ChatGPT limitation

The MCP profile does not make native ChatGPT invoke the tool automatically.
Other connected GitHub, shell, code, or workspace-writing tools remain possible
bypasses unless the ChatGPT host removes them or routes them through this
controller. Agent OS cannot prove such exclusivity from repository code.

## Qualification before enabling

Run the new focused tests plus existing trusted-host, MCP-publication and
production CKR6 suites against the exact branch head. Then run an independently
authenticated hosted end-to-end test: submit a retrieval-required task without
CKR6 instructions, withhold the producer result, and confirm zero writes and
zero worker launches. Repeat with a fresh trusted sufficient result and prove
the verified CKR6 result precedes the first write. Probe all alternate coding
routes and confirm they are absent or fail closed. Do not enable, merge or
claim native ChatGPT-wide enforcement without that evidence.

## Repair follow-up (2026-12-09)

- F1: protected-host composition is now available through
  `compose_protected_coding_entrypoint` and
  `compose_protected_scheduler_entrypoint`, which call the canonical
  `build_production_ckr6_service()` and refuse non-strict/non-enforce
  configurations. A real deployment still must supply authenticated
  stdio transport and trusted adapters; the default MCP launcher cannot
  fabricate them and remains fail-closed.
- F2: `protected_task_lookup` reuses the existing `ProtectedApprovalState`,
  `OwnerAuthorizedIntake` and `bind_current_task_head`. The
  `scheduler_claimed_dispatch` port calls the existing
  `workflow_scheduler.execution.executor.Executor.execute`, which
  acquires and settles its durable task claim. It refuses Noop/fake adapters,
  non-Production or unapproved tasks, and mismatched repository, issue, PR
  or head. The host must supply an independently qualified coding adapter,
  a protected task-to-PR index and an authenticated peer.
- F3: an in-process preflight failure releases the local submission lock,
  and `TrustedCoderHost.run(retry_incomplete=True)` rereads the original
  journaled CKR6 request without reposting. Any possible coding callback
  remains uncertain and cannot automatically redispatch.
- F4: returned verified head identity now checks the canonical
  `task_approval_identity`, exact base SHA, issue digest, valid head SHA,
  nonempty paths and exact approved path subset.
- F5: additional real-host simulator and negative head/retry tests were
  added. A hosted exact-head test and real protected end-to-end sentinel
  remain required; fake unit tests are not proof of native enforcement.
- F6: native ChatGPT cannot be forced to choose this MCP tool by Agent OS
  source alone. Other write-capable connected tools remain outside this
  profile. The claim is strictly scoped to the Agent OS controlled entrypoint.

**Still blocked:** No deployed authenticated ChatGPT-facing listener,
no proven production coding adapter, no installed task-to-PR protected
index, no end-to-end worker/sentinel test, and no host-level exclusion
of other native ChatGPT write tools. Do not enable, merge, or claim full
operational enforcement from these source changes.
