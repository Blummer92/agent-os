# PR #4281: Protected GitHub Actions coding host

**Status: source-connected, deployment not authorized or qualified.**
This is not a substitute for the CKR6 landing gate. This Actions-to-Scheduler
route is the deployed-path candidate; `TrustedCoderHost` is not involved in
it, and the separate host route is undeployed source that never claims or
dispatches a Scheduler task.

## Minimum production trust chain

1. An owner-authored `/agent-os ckr6` issue-start request produces the
   canonical sufficient/not-needed CKR6 result on **the exact PR head**.
2. The trusted default-branch producer uploads its immutable result and
   run/attempt-bound attestation and posts one server-created result comment.
3. The read-only `issue_comment` prewrite job consumes a separate,
   owner-authored `/agent-os begin-coding ...` selector. It independently
   confirms the CKR6 result, producer attestation, PR head and task digest.
4. The job uploads its bounded **non-authorizing** receipt. No Git write or
   provider execution happens in this job.
5. Only when the administrator enables
   `AGENT_OS_CKR6_PROTECTED_HOST_ENABLED=true` may the new
   `claim-bound-coding` job attempt dispatch. The job requires the
   protected `agent-os-ckr6-protected` self-hosted runner label and the
   `agent-os-ckr6-protected` GitHub Environment with reviewers.
6. The self-hosted job checks out trusted *default-branch* source without
   persisted checkout credentials, downloads this run's bounded receipt,
   and calls `ckr6_actions_protected_host.main()`.
7. The host independently reruns live CKR6 and compares the receipt
   **before** loading any privileged task. It loads only the owner-installed
   `/opt/agent-os/ckr6_host_bindings.py`, after checking owner and mode.
8. The host binding exposes exactly
   `load_admitted_execution(receipt) -> ExecutionBindings`. It resolves an
   existing approved Production Scheduler task and its claim, a
   runner-independent persistent `SQLiteRepository`, and actual non-Claude,
   non-Pilot provider `invoke` / independent `verify` callbacks. The
   canonical `run_admitted_coding_stage` binds them through the existing
   `Executor`; no new scheduler, coding queue or direct callback launch.
9. Provider process runs in isolated OS/container security context with no
   GitHub publication token and no inherited `GITHUB_TOKEN`. Read-only
   CKR6 credentials must be inaccessible to untrusted worker instructions.
   No provider is installed or approved by this PR.
10. Code publication happens **later** on an independently privileged
    host through `ckr6_scoped_publisher`. It independently reads the
    immutable workspace bytes/modes, recomputes Git blob SHAs, rechecks
    current CKR6 and a separate owner grant at every write, and requires
    one atomic GitHub GraphQL `updateRefs` operation containing both the
    exact-old-SHA code branch update and a no-op expected-OID condition
    for the owner's dedicated CKR6 authorization ref. The Git token is
    never accessible to the coding provider.

## Operator provisioning and acceptance

Before enabling the host job, the administrator must:

- Provide an **approved coding engine** and authentication (for example a
  supported Codex provider on an isolated host) without embedding credentials
  in PR checkout code, test commands, workflow inputs or logs.
- Install the host bindings module in `/opt/agent-os` as root-owned mode
  0644 (readable by the non-root service, writable by nobody else) or
  service-owned mode 0600/0400; root-owned 0600 is refused for a non-root
  service because it cannot be opened. Install the rest of the bound host
  provider **outside the repository checkout**. The host module must return
  a real `ExecutionBindings` from
  `agent_os_execution_service.ckr6_actions_protected_host`.
- Provision a private, persistent `SQLiteRepository` file and owning
  directory that survive **different jobs, process crashes and runner
  restarts**. A GitHub-hosted runner temp file is not durable. Implement
  read-only uncertain-outcome reconciliation; never relaunch a reserved task.
- Isolate the host process from other same-uid processes: the host pops
  `GITHUB_TOKEN` from `os.environ` before loading owner bindings so children
  do not inherit it, but that does **not** erase the initial
  `/proc/<pid>/environ` snapshot, which a same-uid process can still read.
  Same-uid isolation (dedicated service user, no untrusted same-uid code)
  is a deployment requirement, not something the pop provides.
- Configure the restricted self-hosted runner label and protected GitHub
  Environment approval; prevent untrusted PR workflow code and arbitrary
  users from obtaining the runner or its persistent storage. Ensure only
  the default-branch canonical workflow can run the host.
- Deploy the CKR6 producer-attestation uploader and prewrite workflow
  through protected-main required checks. Candidate workflow files in PR
  #4281 do **not** receive `issue_comment` events before deployment.
- Make the standalone CKR6 mutation boundary required by the main
  ruleset **or** prove that the current required authoritative aggregate
  irreversibly includes the same exact-head check. Merely requiring
  `agent-os/authoritative-aggregate` is not proof.
- Verify the live producer attestation, request/result comment ID, head SHA,
  and real host-owned claim on one disposable task. Prove zero launches when
  CKR6 is insufficient, expired, or revoked, and that a second host cannot
  launch a reserved claim.
- Qualify a *separate* GitHub publisher service with its own short-lived
  permission-limited credential, immutable workspace snapshot and current
  owner publication grant. Protect
  `refs/heads/agent-os/ckr6-grants/<SHA256(request_id)>` so ONLY the
  authorized grant/revocation service can advance it. All revocations
  must advance this ref atomically before claiming revocation complete.
  The protected publisher requires a two-ref GraphQL compare-and-swap,
  checking both feature-head and authorization-ref OIDs. A grant comment
  or in-memory revocation without the ref update is NOT a reliable fence.
  No protected first-write claim is established until an authenticated
  remote denied/admitted/revoked GitHub branch canary passes.

## Known limitations

The Actions-to-Scheduler source seam has unit and cross-composition tests,
but no real Codex/OpenAI provider, host `/opt/agent-os` installation,
persistent runner storage, separate Git publisher, or privileged runtime
credentials were available to qualify. Exact-head CKR6 returned
`insufficient/no-relevant-candidate` on the latest observed owner request before
#4539; a completed search with no applicable lesson now returns `not-needed`.
The source must continue to refuse launches until a genuine current
admission exists. Do not fabricate a lesson result, weaken
`specialized_knowledge_required`, or mark an in-memory canary as a live
GitHub publication test.
