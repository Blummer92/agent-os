# Option B — Step 1: dedicated persistent Workflow Scheduler host

**Status: source/QA preparation only. Cloud resources, IAM, guest OS, package
installation, durable SQLite store, service endpoint, and deployment are NOT
created by this PR.** Ubuntu `agentosumbuto` stays a testing-only VM.

## Non-negotiable design

```text
GitHub-hosted Actions (ephemeral, no coding authority)
  -> future authenticated read-only / fixed-action host transport [NOT INSTALLED]
  -> dedicated independently approved Scheduler controller
     -> exactly ONE private SQLiteRepository on a non-boot persistent disk
     -> existing canonical atomic claim/one-use launch/recovery methods
     -> NO direct agent credentials or Git publishing by default
```

This is not a new Scheduler. Reuse:
- `workflow_scheduler.repository.SQLiteRepository.try_claim_execution`,
  `reserve_coding_worker_launch`, and original-claim recovery.
- `ckr6_scheduler_dispatch.require_protected_scheduler_store` at every
  privileged admission before any actual coding work.
- The previously reviewed main-owned host runtime installation mechanism
  only under separate authorization. The historical #1238 automatic
  `install-host-runtime` route is retired and MUST NOT be reactivated.

The existing GCE `agent-os-test` is a shared stopped-by-default test host and
is NOT the proposed production controller. The existing #1217 WIF identity is
strictly bound to another workflow and does not authorize this host.

## Proposed cloud resources — owner approval and billing review required

**Example only, nothing here has been created or verified live.** A dedicated
GCE VM in project `agent-os-502614`, zone `us-central1-a`, would be named
`agent-os-scheduler-control` with an independently provisioned persistent
non-boot disk `agent-os-scheduler-state`.

Before cloud creation, independently inspect the actual project, billing
account, current resources, network isolation, quotas, IAM, instance security,
allowed geographic location, backup retention, and cost. Reuse no browser
session, shared testing VM, preexisting state disk, broad owner service
account, publication credentials or long-lived GitHub token.

The guest should use a qualified Debian version compatible with the existing
reviewed Workflow Scheduler installation. Google Cloud documents creation of a
separate VM and attachment of a non-boot persistent disk:

- https://docs.cloud.google.com/compute/docs/instances/create-vm-from-public-image
- https://docs.cloud.google.com/compute/docs/disks/attach-disks

An approved administrator may create the **dedicated** VM and **separate**
persistent disk with a private network, no public IP, restricted identity and
explicit disk auto-delete disabled. The storage disk must survive guest restarts
and replacement of the VM. Use a reviewed machine/image profile, not an
untrusted PR-controlled startup script or metadata command. No incoming
Scheduler service port is opened in Step 1.

### Proposed GCE operator commands (not executed by this PR)

The following is an **operator-reviewed example**, not an instruction for CI or
the unprivileged testing VM. Substitute a known approved private network and
subnet. Do not run create commands without separately confirming billing,
quota, existing resources and IAM authority. Fail rather than using the default
VPC or public IP.

```bash
PROJECT=agent-os-502614
ZONE=us-central1-a
VM=agent-os-scheduler-control
DISK=agent-os-scheduler-state
SUBNET=REPLACE_WITH_APPROVED_PRIVATE_SUBNET

# Read-only initial inventory.
gcloud compute instances list --project="$PROJECT" --zones="$ZONE"
gcloud compute disks list --project="$PROJECT" --zones="$ZONE"

# Owner/admin-controlled cloud mutations ONLY after separate approval.
gcloud compute disks create "$DISK" \\
  --project="$PROJECT" --zone="$ZONE" --type=pd-balanced --size=20GB

gcloud compute instances create "$VM" \\
  --project="$PROJECT" --zone="$ZONE" --machine-type=e2-small \\
  --image-project=debian-cloud --image-family=debian-12 \\
  --subnet="$SUBNET" --no-address \\
  --no-service-account --no-scopes \\
  --shielded-secure-boot --deletion-protection

gcloud compute instances attach-disk "$VM" \\
  --project="$PROJECT" --zone="$ZONE" \\
  --disk="$DISK" --device-name="$DISK"

# Independent cloud readback.
gcloud compute instances describe "$VM" \\
  --project="$PROJECT" --zone="$ZONE"
gcloud compute disks describe "$DISK" \\
  --project="$PROJECT" --zone="$ZONE"
```

Do not execute the create commands if either proposed resource already exists,
the network is not qualified, or cloud IAM/billing authority is missing.
Debian package installation on a no-public-IP VM additionally requires a
reviewed private package source or controlled Cloud NAT; none is provisioned
here. Disk attachment is not formatting: leave an existing disk's contents
untouched. Verify the non-boot disk's auto-delete policy and stable cloud
resource ID before proceeding with guest changes.

## Guest storage contract — administrator only, after disk identity verification

The fixed mount and SQLite file are:

```
/var/lib/agent-os/ckr6-scheduler/
/var/lib/agent-os/ckr6-scheduler/scheduler.sqlite
```

1. Verify the attached disk is the *new, intended, unformatted* persistent
   volume, including cloud resource identity, device symlink and size.
   **Never format, wipe, or reuse an existing state disk.** Formatting is a
   separate irreversible administrator action and must not be automated from
   repository code.
2. Create a separate non-login OS user `agent-os-scheduler` (non-root). Keep
   `/var/lib/agent-os` and all ancestors root-owned and not writable by
   non-root users. Mount the qualified dedicated filesystem **exactly** at
   `/var/lib/agent-os/ckr6-scheduler`; bind mounts, overlay, tmpfs, NFS or
   a directory on the boot volume are not acceptable.
3. Use ext4 or XFS and an exact `UUID=...` boot mount entry in
   `/etc/fstab`. Do not specify `noauto`; the preflight rejects a missing
   active mount. Consider `nodev,nosuid,noexec`. Prefer explicit failure
   over silently mounting on the root filesystem.
4. With the persistent disk mounted, make the mount directory owned by
   `agent-os-scheduler` and mode **0700**. The database must be an existing
   regular file owned by that same UID and mode **0600**. The coding worker
   and publication service identities must not have access to this directory.
5. Install the existing reviewed `workflow-scheduler` runtime from an
   independently approved canonical-main artifact using the established
   privileged installation process. Do not import privileged modules from
   the PR checkout. Initialize **a new, empty database only once** with
   `SQLiteRepository`, running as the service UID with `umask 077`.
   Never use `:memory:`, truncate an existing DB, delete `-wal`/`-shm`
   files manually, or copy an active SQLite database to independent runners.
6. After review/merge, an approved administrator may install the **exact
   reviewed main-source** read-only verifier in a trusted root-owned location
   (not from a PR checkout or untrusted mount). Run it as the service UID;
   the script emits JSON to stdout and does not write the database:

   ```bash
   sudo install -o root -g root -m 0755 \
     scripts/agent_os_scheduler_host_storage_preflight.py \
     /usr/local/libexec/agent-os-scheduler-storage-preflight
   sudo -u agent-os-scheduler /usr/bin/python3 \
     /usr/local/libexec/agent-os-scheduler-storage-preflight
   ```

   The command's *filesystem-preflight-pass* means local path, ownership,
   mount and schema evidence agrees. It is **not** proof of boot persistence,
   approved cloud identity, OIDC access, Scheduler authorization, or coding.
   Refusal returns exit code 2 and must not trigger auto-repair.

## Required independent persistence acceptance

Run **all** checks on the actually provisioned host, never in a CI fixture:

- Provider readback: correct VM, disk resource ID, attachment mode, zone,
  persistent non-boot disk auto-delete policy and IAM/network configuration.
- Local readback: fixed mount path, UUID boot entry, mount source/device,
  service UID, owner/mode and intact Schema; retain bounded evidence.
- Host reboot/restart: independently verify the exact attached cloud disk ID,
  mount UUID and original DB are still present, with all previously recorded
  Scheduler task/claim state preserved.
- Restart with a deliberately reserved *synthetic* Gate task: the existing
  `try_claim_execution` refuses a second claim after host restart. Do not
  clear or expire an uncertain claim automatically.
- Backup/restore runbook and snapshot policy reviewed. Live database copying
  or unsynchronized sqlite file-level snapshots are not valid backup proof;
  use a safe, explicitly qualified SQLite backup/checkpoint procedure.
- A second ephemeral GitHub runner has **no** local copy of the database.
  Cross-run behavior requires a separately authenticated controller,
  developed and approved under the next stage.

Record the tested **host source SHA, VM/disk resource identity, UUID, observed
claim state, exact test timestamp and verifier** without tokens or private task
content. If any evidence is missing, mark Step 1 *NOT PROVISIONED / NOT
QUALIFIED*. Do not start coding or the publisher.

## What the PR implements

- `scripts/agent_os_scheduler_host_storage_preflight.py` is **read-only**
  and has a fixed database location; it does not bootstrap SQLite or import
  provider code. It rejects unsafe/missing mounts, unexpected filesystem type,
  symlinked storage, UID/mode mismatch, an absent startup UUID binding, or a
  missing Scheduler schema.
- `tests/test_agent_os_scheduler_host_storage_preflight.py` contains
  positive **synthetic** and adversarial negative controls.
- `.github/workflows/agent-os-scheduler-host-storage-qa.yml` tests the
  source on hosted Actions; it does not inspect the actual protected host.

**Not in this scope:** cloud resource creation, cost approval, GCE IAM/WIF
settings, protected host installation, service activation, new Scheduler API,
worker/provider credentials, PR publishing, or switching the protected
`claim-bound-coding` job to `ubuntu-latest`.

## Separation and next steps

Stage 2A PR #4419 implements read-only run/task binding and synthetic
single-store qualification; PR #4418 owns multi-agent readiness. PR #4374
owns CI debug/repair continuation. This Step 1 PR edits none of their files.

Step 1 becomes complete only when an operator supplies independent live
persistent-host proof described above. Step 2 then implements a separately
reviewed, OIDC-scoped fixed-action remote control port that preserves the
original Scheduler claim and cannot route arbitrary commands or providers.
