# Governed Resume Host Entrypoint

Issue #1238 freezes the installed path as `/usr/local/libexec/agent-os-governed-resume`.

The public argv contract is exactly:

```text
--handoff-id executor-handoff:<64-lowercase-hex>
```

The installed wrapper supplies the already-qualified delegated topology:
`systemd-run --user --scope -p Delegate=yes`. It forwards argv unchanged to the
Python entrypoint and never evaluates command text.

`run_governed_resume(...)` first calls the existing #1218/#1253 reconstruction
composition supplied by the host binding. Only an `admitted` result carrying a
current `pilot_input` may be passed once to the existing Workflow Scheduler
dispatch boundary. Blocked, stale, ambiguous, malformed, or incomplete results
perform zero dispatches.

The entrypoint is not a Scheduler, lease owner, retry loop, queue, state store,
authorization source, provider selector, or shell-command interface. Currentness,
authorization, checkpoint/ResumePlan, dependency readiness, and lease truth stay
with their existing canonical owners.

## Module/CLI execution path

`main(argv=None, *, bindings=None)` is the real entrypoint `__main__` calls, so
`python3 -m agent_os_execution_service.governed_resume_entrypoint "$@"` (what the
installed wrapper runs) genuinely parses argv, reconstructs, and dispatches at
most once instead of silently completing as a no-op. Argv parsing (and its
rejection of anything other than one canonical `--handoff-id`) runs before any
production factory import, host configuration read, GitHub transport creation,
repository verification, reconstruction, or Scheduler dispatch.

`build_governed_resume_bindings(...)` composes the real
`reconstruct_governed_invocation` (#1218) and `run_single_issue_pilot` (#758/#1253)
functions -- imported directly, never duplicated -- into the single-argument
`GovernedResumeBindings` shape this module requires. Every argument it takes
(descriptor loader, current-evidence resolver, lease reader, lease/workspace/
executor/validator adapters, cancellation probe) is an existing canonical
protocol implementation supplied by the caller; this function performs no
reconstruction or dispatch logic of its own and invents no adapter.

One handoff executes the Pilot at most once across sequential deliveries.
`run_governed_resume` consults an optional completion store bound on
`GovernedResumeBindings` (`completion_store`, default `None`): a completed
receipt for the handoff returns blocked `invocation-already-completed`
without dispatching, and a completed dispatch records its receipt
afterwards. In production the Pilot runs validation-only
(`ConcreteRuntimeConfiguration.bind_candidate` hardcodes
`execution_mode="validation-only"`; the standard-mode executor is never
bound on this path), so what the receipt dedups is duplicate validation-only
execution — lease acquisition, git-worktree workspace creation, and the
frozen test commands — not duplicate executor execution. The
post-completion race is closed by a durable execution claim: a delivery
publishes a claim under `invocations/claims/` before dispatching, and a
second delivery that finds another delivery's claim waits up to
`claim_wait_seconds` (default 5s) for the receipt instead of dispatching;
a completed dispatch records its receipt while still holding the claim,
then releases it. Failed, quarantined, or blocked runs release the claim
and record nothing, so explicitly failed attempts stay retryable. If the
receipt cannot be recorded after completed work, the claim remains and the
completed result is reported with `completion-receipt-unrecorded`.
A waiting delivery never replaces another delivery's claim just because
`claim_wait_seconds` elapsed; an exception or crash can leave an
orphaned claim needing evidence-backed operator recovery. This avoids
automatic duplicate validation, but exactly-once is not claimed. The
production bootstrap binds the store from the checkpoint store root
(`$AGENT_OS_CHECKPOINT_STORE_ROOT/invocations/receipts/` plus the sibling
`claims/`) and probe-verifies it writable at binding time — a permanently
broken store fails binding before any execution instead of silently
running without dedup (see `GOVERNED_RESUME_RECEIPT_RECOVERY.md` for the
operator runbook); bindings without a store preserve the previous
behavior. A record failure after a completed run never misreports the
run: it is surfaced as `completion-receipt-unrecorded` in the evidence
and on stderr with the store path, and its claim is retained to prevent
automatic re-execution. A pilot input naming more than one issue cannot
be receipted (a receipt requires exactly one issue), so such a
completed run leaves no receipt, remains claimed pending reconciliation,
and is marked `completion-receipt-unrecorded`.

AOS-GCE1 (#1217) now gives normal installed execution its production default.
When `bindings` is omitted, `main()` validates the immutable handoff ID and then
calls `production_governed_resume_factory.build_production_governed_resume_bindings_for_handoff(...)`.
That factory reconstructs only the canonical evidence required to instantiate
the existing #1319 `ProductionHostBootstrap`, then returns the existing #1287
production bindings. Explicit injected bindings remain unchanged for tests and
governed callers. Unavailable or invalid production host composition is
surfaced through the established `host-supplied` fail-closed diagnostic with
zero Scheduler dispatch. See `PRODUCTION_GOVERNED_RESUME_FACTORY.md` for the exact
#1217 evidence binding and rollback.

## Installation contract

The installer defaults to root:root mode `0755` at the frozen path. Re-running
with identical content is idempotent. It refuses unrelated target names and uses
`install` rather than broad recursive mutation.

For offline installer tests, `TARGET`, `OWNER`, `GROUP`, and `MODE` may be set to
a temporary controlled location. Production deployment must use the frozen path
and separately authorized host mutation.

## Rollback

Remove only `/usr/local/libexec/agent-os-governed-resume`. Do not delete or alter
checkpoint descriptors, ResumePlans, dependency-readiness evidence, Scheduler
leases, workspaces, or audit records.

Actual installation/verification on `agent-os-test`, SSH/IAP use, IAM/WIF,
workflow changes, production activation, merge, and issue closure remain outside
this repository-only slice.

## Production host composition (#1287 / AOS-GCE2B)

`production_host_composition.build_production_governed_resume_bindings(...)`
supplies the smallest production wiring for the two adapters above.
`build_governed_resume_bindings` cannot be reused directly: it needs
`lease`/`workspace`/`executor`/`validator` eagerly, but those depend on the
`ConcreteRuntimeConfiguration` for the exact `pilot_input` reconstruction
admits, which is not known until after admission. So this module builds
`GovernedResumeBindings` directly: `reconstruct` is a `functools.partial` of
`reconstruct_governed_invocation` bound to production readers
(`HostCurrentInvocationSources`, `CanonicalCurrentInvocationResolver`,
`load_invocation_descriptor`); `dispatch` builds the concrete adapters via
`build_concrete_runtime_adapters` only once an admitted `pilot_input` exists,
then calls `run_single_issue_pilot` once for that delivery (the at-most-once
guarantee across deliveries is the completion receipt + execution claim,
not this call shape).

The checkpoint store root comes only from `AGENT_OS_CHECKPOINT_STORE_ROOT`
(no default, no caller override), matching the existing hook-adapter
convention. A host-local `lease_directory` is required; both the
reconstruction-time lease observation and the dispatch-time lease adapter use
`HostLocalLeaseAdapter` exclusively. If the runtime configuration bound to an
admitted pilot input would select any other lease directory (including
`None`, which selects `InMemoryLeaseAdapter`), dispatch fails closed instead.
No new Scheduler, lease, store, router, or transport system is introduced.

Installing that dependency graph on the qualified host -- which distribution owns
each module, the declared runtime dependencies, and the native Scheduler
extension build -- is `HOST_RUNTIME_INSTALLATION.md` (#1300 / AOS-GCE2C).
#1304 (AOS-GCE2E) made the four artifacts `HostCurrentInvocationSources` still needs concrete readers for -- route decision, full handoff, checkpoint-by-id, `ResumePlan` -- durably persist/read-by-id; wiring those readers here remains #1303's scope.

## Production host bootstrap (#1319 / AOS-GCE2E)

`production_host_bootstrap.build_production_host_bootstrap(...)` is the one
repository-owned boundary that turns trusted host state into the #1303
`ProductionHostStateSources`, and
`ProductionHostBootstrap.governed_resume_bindings(...)` hands those seven source
methods to the #1287 composition above. It composes only: no reconstruction,
authorization, Scheduler, lease, store, checkpoint, router, retry, or
transport-control-plane semantics live here.

### Host configuration

Static host locations come from the process environment only -- never from
argv, issue text, issue-comment text, or a handoff payload -- extending the
existing `AGENT_OS_CHECKPOINT_STORE_ROOT` convention rather than opening a
second configuration source of truth:

| Variable | Required | Meaning |
|---|---|---|
| `AGENT_OS_CHECKPOINT_STORE_ROOT` | yes | Checkpoint/descriptor/capsule store root (the same variable `production_host_composition` binds). |
| `AGENT_OS_REPOSITORY_ROOT` | yes | Absolute path of the governed checkout the canonical verifier runs in. |
| `AGENT_OS_WORKSPACE_PARENT` | yes | Absolute parent directory for Scheduler workspaces. |
| `AGENT_OS_LEASE_DIRECTORY` | yes | The one host-local Scheduler lease directory. |
| `AGENT_OS_DELEGATED_PARENT_CGROUP` | no | The already-qualified delegated cgroup the #1238 wrapper establishes. |
| `AGENT_OS_REPOSITORY_HOST` | no | Git host for the repository identity. Defaults to `github.com`. |

Every required path must be absolute, and a missing or blank value fails closed
naming the variable. `governed_resume_bindings(...)` re-checks that the bound
store root still matches `AGENT_OS_CHECKPOINT_STORE_ROOT` so two store
locations can never be composed. The one configured `lease_directory` reaches
both the #1303 sources (which bind it into the runtime configuration) and the
#1287 composition (which observes and dispatches against it), so
reconstruction-time and dispatch-time lease directories cannot diverge.

`evaluated_at` comes from `canonical_evaluated_at()` -- the host clock at
bootstrap, in canonical UTC seconds -- never from caller-controlled input. A
naive datetime fails closed instead of being assumed to be UTC.

### Read transports

`host_github_read_transport.HostGitHubReadTransport` is the smallest reusable
adapter over the GitHub access boundary this repository already has. Current
`main` has canonical read-only PyGithub transports
(`scripts/agent_os_github_issue_provider`, `scripts/agent_os_github_git_objects`)
but neither exposes a single-issue read or an issue-comments read, so one
object over one injected JSON read callable satisfies **both** contracts rather
than two independent clients:

- `get_issue(...)` satisfies `SingleIssueTransport`; `LiveIssueReader` (#1155)
  stays the sole owner of issue normalization and fail-closed status mapping.
- `read_authorization_source(...)` satisfies
  `ExecutionAuthorizationSourceTransport`; `reacquire_execution_authorization(...)`
  stays the sole owner of trust, currentness, binding, and revocation. A
  comment page budget that cannot cover the snapshot's own bound reports
  `comments_complete=False`, which that owner already maps to
  `source-incomplete` / `needs-decision`.

`build_host_github_read_transport_from_environment(...)` reuses the existing
`GITHUB_TOKEN`/`GH_TOKEN` convention (`scripts/agent_os_github_git_objects/cli.py`)
and the existing PyGithub auth boundary. No new credential, IAM, GitHub App, or
network control plane is introduced, and the token is never stored on, logged
by, or echoed from any object here. Both new modules import `github` and
`subprocess` locally, so offline tests import them with no process, network, or
credential machinery.

### Repository observation

`build_repository_observation_reader(...)` runs the canonical
`scripts/verify-repo-state.sh` with a fixed argv (`shell=False`, no
caller-supplied command, no caller-supplied root) under the configured
repository root, and assembles the result through the canonical
`build_repository_observation_from_verifier_stdout(...)`. Git state is never
reimplemented: the script is the only thing that runs Git, and only its
documented exit code enters diagnostics -- its stderr never becomes governed
evidence. The branch pair comes from the trusted restart capsule (#1303
consumes `observation.base_sha` as `evaluated_repository_sha`, so the verifier
is asked for the base branch the candidate packet is pinned to), and every
field the assembler leaves to the caller is bound from an existing canonical
owner: `correlation_id` from the descriptor's `invocation_id`,
`contract_fingerprint` from the approval record's
`implementation_contract_fingerprint`, `freshness_boundary` from the candidate
packet, `requested_ref`/`requested_sha` from the pinned base branch and base
SHA (so live base drift fails closed), and `tested_sha`/`pushed_sha`/
`proposed_pr_sha`/`synthetic_merge_sha` as explicit `None` because the verifier
does not observe them.

### AOS-GCE2F dependency

`required_environment_spec_reader` is #1320's
`build_required_environment_spec_reader(store_root)`, composed without learning
its source-of-truth internals. `repository_evidence_reader` is a **required**
argument and is #1320's `LiveRepositoryEvidenceReader` (or another canonical
`RepositoryEvidenceReader`): this bootstrap supplies no default and no
substitute, because inventing an evidence source would be exactly the second
source of truth #1319 forbids. An absent binding fails closed before any
Scheduler dispatch is reachable.

### Known cross-contract gap

`verify-repo-state.sh` prints `BASE_REF=origin/<base>` while the repository
stage compares `base_ref` against the planning handoff's plain `<base>`. That
vocabulary difference is latent in current `main` -- it predates this bootstrap,
in the canonical assembler and the verifier contract -- and is owned by those
contracts, not by this composition boundary. Until it is reconciled, a live
governed resume reaches the repository stage and fails closed there rather than
admitting; offline composition, binding, and fail-closed behaviour are
unaffected. Live qualification remains #1239.

### Rollback for this slice

Revert `production_host_bootstrap.py`, `host_github_read_transport.py`, their
focused tests, this section, the `scripts.agent_os_candidate_packet_live_input`
packaging entry, and the CHANGELOG record. Leave #1303, #1287, #1320, #1300,
#1238, #1218/#1253, Scheduler leases, checkpoint evidence, and external
resources unchanged.

## CKR6-protected production coding boundary

The fixed governed-resume entrypoint is **validation-only**. Standard-mode
coding handoffs return `blocked` with reason
`ckr6-protected-scheduler-required` before completion claims and before
process-executor dispatch. Production composition independently refuses
non-validation-only mode for direct callers. The legacy Pilot path is not an
alternative coding authority.

Coding instead goes through the existing `agent-os-ckr6-prewrite.yml`
workflow and its protected Scheduler Executor, with exact-head CKR6 producer
verification, a durable claim and an independent recheck before provider
invocation. The existing `ckr6_model_gateway.ModelGateway` can compose
verified selected lesson guidance into its provider prompt; a real protected
provider and runner must still be provisioned and tested before claiming
runtime delivery. Direct GitHub MCP write capability requires separate
host-level restrictions; these Python checks do not control GitHub credentials.


### Fail-closed legacy mode guard

The public entrypoint and its direct-composition helper accept only an
explicit `validation-only` pilot execution mode. Missing, unknown and `standard`
modes are denied **before** any completion claim, worker launch or mutation;
callers cannot bypass this by invoking the composed dispatch directly. The
legacy validation/recovery fixtures remain intact and explicitly designate
validation-only inputs. The protected `agent-os-ckr6-prewrite.yml` Scheduler
path, not this legacy Pilot, owns coding; its runner, separate publisher and
model provider still require independent qualification and installation.
