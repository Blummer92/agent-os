# Units for the autonomous assignment lifecycle

**Templates only. Nothing here is installed, enabled or verified on any host.** Every switch ships off. Installing these files, creating credentials and turning a switch on are separate owner decisions.

| Unit | Command | May change | Credentials in its own `/etc/agent-os/<unit>.env` |
| --- | --- | --- | --- |
| `agent-os-ckr6-reconcile` | `reconcile` | Producer dispatch, CKR6 commit status, Scheduler claim, one worker launch, private learning journal | `GITHUB_TOKEN` (read, Actions dispatch), `AGENT_OS_CKR6_STATUS_TOKEN`, status-writer identity, `AGENT_OS_QA_*` (to check signed records), settings for the learning host |
| `agent-os-ckr6-publish-result` | `publish-result` | One commit on the approved PR branch | `GITHUB_TOKEN` (read), `AGENT_OS_CKR6_PUBLISH_TOKEN` (contents write) |
| `agent-os-ckr6-qa-sweep` | `qa-sweep` | The private store of signed QA records | `GITHUB_TOKEN` (read), `AGENT_OS_QA_SIGNING_KEY_FILE`, `AGENT_OS_QA_WORKFLOW_ID`, `AGENT_OS_QA_JOB_NAME` |
| `agent-os-learning-publisher.timer` | Runs the [publisher service](../../../../docs/4269-protected-learning-notion-connection.md#supervisor-reference-default-off-not-deployed) | At most one dormant Notion page per reservation | Publisher-owned; a different user |

All three services also need `AGENT_OS_CKR6_STATE_DIR`, `AGENT_OS_CKR6_WITNESS_FILE`, `AGENT_OS_CKR6_APPROVAL_KEY_FILE`, `AGENT_OS_CKR6_RECEIPT_KEY_FILE`, `AGENT_OS_CKR6_STATUS_WRITER` and `AGENT_OS_CKR6_STATUS_WRITER_ID`. Leave `AGENT_OS_CKR6_CONTINUATION` unset for the last two.

`reconcile` refuses to start while `AGENT_OS_CKR6_PUBLISH_TOKEN` is set, because it launches the worker. `publish-result` refuses a token shared with another role.

## What the owner must install

`/opt/agent-os/ckr6_host_bindings.py` in one of two trusted shapes: **root-owned, mode 0644** (readable by the non-root service, writable by nobody else — the tamper-resistant shape, since code running as the service user cannot rewrite it), or **service-user-owned, mode 0600/0400**. Root-owned 0600 is refused when the service is non-root because the service cannot open it; group/other-writable and service-owned group/other-readable files are always refused. Ancestor directories must be root- or service-owned and not group/other-writable.

```python
import json
import os
from pathlib import Path

from agent_os_execution_service.ckr6_production.autonomous_cli import independent_qa_reader
from agent_os_execution_service.ckr6_production.continuation import (
    AssignmentConnection, ResultPublication, git_objects,
)
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.observability import AuditLog
from agent_os_execution_service.coding_worker_contract import CodingWorkerRequest
from agent_os_execution_service.coding_worker_workspace import GitWorkspace
from workflow_scheduler.repository import SQLiteRepository

STATE = Path("/var/lib/agent-os")


def connection(learning):
    # Written by the owner when the assignment was approved. One assignment at a time.
    a = json.loads((STATE / "assignment.json").read_text())
    request = CodingWorkerRequest.from_dict(a["worker_request"])
    return AssignmentConnection(
        scheduler_repository=SQLiteRepository(str(STATE / "scheduler" / "tasks.sqlite")),
        scheduler_claim=a["scheduler_claim"],
        worker_request=request,
        task_metadata=TrustedTaskMetadata(
            task_id=request.task_id, repository=request.repository,
            linked_issue_numbers=(a["scheduler_claim"]["issue_number"],),
            task_reference=a["task_reference"]),
        lesson_reader=learning.lesson_reader,
        workspace=GitWorkspace(
            work_tree=str(STATE / "workspaces" / "current"),
            git_dir=str(STATE / "workspace-git" / "current"),
            repository=request.repository, workspace_identity=request.workspace_identity,
            base_sha=request.base_sha, head_sha=a["scheduler_claim"]["head_sha"]),
        output_journal=FileTaskRequestJournal(
            str(STATE / "worker-output"), task_id="coding-worker-output"),
        worker_environment=a["worker_environment"],
        implementation_packet=a["implementation_packet"],
        packet_source_fingerprint=a["packet_source_fingerprint"],
        source_identity_fingerprint=a["source_identity_fingerprint"],
        executable_path="/opt/agent-os/worker/claude",
        observed_version=a["worker_version"], authenticated=True)


def load_autonomous_continuation(service):
    learning = build_production_ckr6_service()
    read_qa = independent_qa_reader(service)
    connection(learning).install(
        service,
        trusted_coder_host=learning.host(
            read_verified_learning_outcome=read_qa,
            read_verified_learning_head=lambda pr, head: service.verify_coding_head(pr, head)[0],
            read_existing_lessons=learning.existing_lesson_catalogue),
        read_verified_qa=read_qa,
        read_transport=learning.transport,
        git_reader=git_objects(os.environ["GITHUB_TOKEN"]),
        audit_log=AuditLog(str(STATE / "audit" / "terminal.jsonl")))


def load_result_publication(service):
    # The owner's publication grant has no issuer in this repository. Until one
    # is installed, nothing is published.
    return ResultPublication(
        connection(build_production_ckr6_service()), current_publish_grant=lambda: None)
```

`/opt/agent-os/learning_publisher_bindings.py`, for the separate publisher user, must define `load_publication_ports()` returning exactly `policy_is_current`, `novel_policy_is_current`, `novel_grant_is_current` and `read_novel_qualification`. It is read only while publishing is switched on.

`/opt/agent-os/worker/claude`, owned by root, mode 0755. Put the real Claude Code program in `/opt/agent-os/worker/bin/claude`:

```python
#!/opt/agent-os/venv/bin/python -I
import sys
from agent_os_execution_service.coding_worker_sandbox import main

sys.exit(main(
    sys.argv[1:],
    executable="/opt/agent-os/worker/bin/claude",
    workspaces="/var/lib/agent-os/workspaces"))
```

The service user can read the signing keys, so the worker must never run without this wrapper. Copy it exactly: `reconcile` compares the installed file with `coding_worker_sandbox.LAUNCHER` each time it starts, and refuses with a `coding-worker-sandbox-…` reason, before using the claim, if the file differs, if it or the program can be changed by another user, or if the sandbox could not work. The wrapper gives the worker its checkout and a new private home (read and write), the system programs and libraries (read), and outgoing TCP to port 443. Of the variables in `worker_environment`, only `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_MODEL` are passed on. It needs Linux 6.7 or later with Landlock switched on, and no root or host setup. Without that, or from any directory that is not inside `workspaces`, it exits with 126 and starts nothing.

Still needed from outside this repository:

- **A publication grant issuer.** The grant is an exact record plus a Git ref, `refs/heads/agent-os/ckr6-grants/<sha256 of the request id>`. GitHub compares that ref in the same atomic update that moves the PR branch, so deleting or advancing it revokes the grant.
- **Permission for the independent QA workflow to run.** `.github/workflows/agent-os-independent-qa.yml` is the workflow to pin: put its numeric ID in `AGENT_OS_QA_WORKFLOW_ID` and `Independent QA` in `AGENT_OS_QA_JOB_NAME`. It uses `pull_request_target`, because only that event records the PR head and takes the definition from `main`. GitHub blocks the event in public repositories, and every PR then shows a failed start, until the owner adds an Actions policy (Settings, Actions, Policies) that allows it. Target only this workflow file.
- **A Scheduler claim, checkout and `assignment.json` for each assignment.** One connection serves one assignment.

## Limits to know first

- The worker sandbox protects files, secrets and other processes' memory. It is not an egress firewall: the worker needs its model credential and could send that, or the checkout, to any HTTPS server or by UDP. Give it a credential of its own with a low spending limit. Before Landlock ABI 6 (Linux 6.12) it could also signal, and so stop, other processes of the service user.
- The QA record uses a shared-key signature, so the process that checks it could also forge it. `reconcile` and `qa-sweep` are separate processes with separate environments, but the stores require one user for both.
- The QA workflow passes a head only if the full suite is green and every test that ran on the base still runs, so renaming or skipping a test fails it. It gives no verdict, and nothing is signed, without a current owner record on the linked issue, if the PR changes test or CI configuration or any path in `touches_authority`, or if a suite did not finish. The tests run the PR's own code, so a worker that set out to forge test results could: this is evidence about honest mistakes, not proof against a hostile author.
- That workflow never claims a reusable rule, because running tests cannot prove one. Its outcome is journaled once as `learning-outcome-recorded` with the label `no-lesson-warranted`. Staging a lesson draft (`learning-proposal-staged`) needs a reviewer that can state and support a rule, and none exists yet.
- A deleted file cannot be published. The existing Git writer supports only added and changed regular files.
- A hard timeout leaves the claim or the branch update uncertain. The next run reads the receipt or the branch. It never launches the worker again or retries an unread write.

## Rollback

1. Stop and disable the timers, then the services.
2. Set `AGENT_OS_CKR6_AUTONOMY`, `AGENT_OS_CKR6_CONTINUATION` and `AGENT_OS_CKR6_RESULT_PUBLISH` to `disabled`, and turn the learning publisher's switches off.
3. Delete the grant ref and revoke the publish token.
4. Keep `/var/lib/agent-os`, the receipts and the Notion create reservations. Deleting them loses the proof that a write already happened.
5. Revert the pull request. New journal files use a new name prefix and older code ignores them.
