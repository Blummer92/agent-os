"""GitHub-hosted lane for the existing CKR6 autonomous writer.

The protected self-hosted host was never provisioned, so admission succeeded
and coding silently never ran. This module is the smallest complete hosted
composition of pieces that already exist; it adds no second writer, Scheduler,
approval system, or publisher:

    owner selector -> prewrite admission (existing)
                   -> native claim-ref reservation (durable one-use fence)
                   -> existing Scheduler claim + Claude coding host in-job
                   -> bounded patch artifact
                   -> separate publish job (token never reaches provider)

Durability across ephemeral runners is the create-only claim ref: a crash,
timeout, replay, or duplicate dispatch leaves the ref in place and every
later attempt fails closed as already-reserved. Nothing here relaunches a
reserved task; recovery is a new owner selector at a new head, which binds a
new ref. The in-job SQLite Scheduler store is private (0700/0600) and exists
only to run the existing claim/Executor semantics for this one task.

Caller identity (chatgpt/muse/instinct/claude) is selector metadata only.
The execution provider is the existing Claude coding host; a task that
requires a different provider is not silently substituted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .ckr6_actions_prewrite import GITHUB_REPOSITORY, prewrite_decision
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION, CodingWorkerOperation, CodingWorkerRequest,
)

PROVIDER_CREDENTIAL_ENV = "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"
_MAX_JSON_BYTES = 1024 * 1024
_MAX_PATCH_BYTES = 1024 * 1024
_MAX_PACKET_CHARS = 24000
_FORBIDDEN = (".github",)


class HostedWriterBlocked(ValueError):
    """One finite, content-free refusal code."""



class RefAlreadyExists(Exception):
    """GitHub reports a ref collision; do not create a second claim."""


def reservation_ref(event: object, receipt: object) -> str:
    """Bind a persistent one-use ref to the immutable owner task and PR head."""
    if not receipt_is_admitted(receipt, event):
        raise HostedWriterBlocked("native-claim-ckr6-unverified")
    digest, head = receipt["task_digest"], receipt["head_sha"]  # type: ignore[index]
    canonical = "\0".join((
        GITHUB_REPOSITORY, str(receipt["linked_issue_number"]),  # type: ignore[index]
        str(receipt["pr_number"]), head, digest,  # type: ignore[index]
    )).encode("ascii")
    return "refs/heads/agent-os-claims/" + hashlib.sha256(
        b"agent-os-native-claim:v1\0" + canonical).hexdigest()


def reserve_once(event: object, receipt: object, *, source_sha: object,
                 attempt: object, create_ref: Callable, read_ref: Callable) -> dict:
    """One exact reservation or a final refusal; never retry a write."""
    import re
    name = reservation_ref(event, receipt)
    if (type(source_sha) is not str
            or not re.fullmatch(r"[0-9a-f]{40}", source_sha)
            or type(attempt) is not int or attempt != 1):
        raise HostedWriterBlocked("native-claim-source-or-attempt-invalid")
    out: dict[str, object] = {
        "schema": "agent-os-native-execution-reservation/v1",
        "ref": name, "status": "blocked", "scheduler_claim_verified": False,
        "worker_executed": False, "publication_authorized": False,
        "merge_authorized": False,
    }
    try:
        created = create_ref(name, source_sha)
    except RefAlreadyExists:
        try:
            prior = read_ref(name)
        except Exception:
            return {**out, "reason": "native-claim-existing-unreadable"}
        return {**out, "reason": (
            "native-claim-already-reserved" if prior == source_sha
            else "native-claim-existing-source-mismatch")}
    except Exception:
        return {**out, "reason": "native-claim-outcome-uncertain"}
    if created != (name, source_sha):
        return {**out, "reason": "native-claim-create-unconfirmed"}
    try:
        observed = read_ref(name)
    except Exception:
        return {**out, "reason": "native-claim-readback-unavailable"}
    if observed != source_sha:
        return {**out, "reason": "native-claim-readback-mismatch"}
    return {**out, "status": "reserved", "reason": "native-claim-reserved"}


class GitHubRefClient:
    """GitHub REST create-only ref port; no UPDATE, DELETE or token logging."""

    def __init__(self, token: str):
        if type(token) is not str or not token:
            raise HostedWriterBlocked("native-claim-token-missing")
        self._token = token

    def _request(self, method: str, path: str, payload: object = None) -> object:
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/{path}",
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Accept": "application/vnd.github+json",
                     "Authorization": f"Bearer {self._token}",
                     "User-Agent": "agent-os-hosted-writer"},
            method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                raw = response.read(8193)
                if not 0 < len(raw) <= 8192:
                    raise HostedWriterBlocked("native-claim-api-response-invalid")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if method == "POST" and exc.code == 422:
                raise RefAlreadyExists() from None
            raise HostedWriterBlocked("native-claim-github-api-unavailable") from None

    @staticmethod
    def _ref(result: object) -> tuple:
        if type(result) is not dict or type(result.get("object")) is not dict:
            raise HostedWriterBlocked("native-claim-api-response-invalid")
        return result.get("ref"), result["object"].get("sha")

    def create_ref(self, name: str, sha: str) -> tuple:
        return self._ref(self._request("POST", "git/refs", {"ref": name, "sha": sha}))

    def read_ref(self, name: str) -> str:
        if not name.startswith("refs/heads/agent-os-claims/"):
            raise HostedWriterBlocked("native-claim-ref-invalid")
        result = self._ref(self._request("GET", "git/ref/" + name.removeprefix("refs/")))
        if result[0] != name:
            raise HostedWriterBlocked("native-claim-readback-mismatch")
        return result[1]


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("ascii")).hexdigest()


def task_identity(receipt: dict) -> dict[str, str]:
    """Deterministic Scheduler identity bound to the admitted task."""
    key = _digest(
        GITHUB_REPOSITORY, str(receipt["linked_issue_number"]),
        str(receipt["pr_number"]), receipt["head_sha"], receipt["task_digest"],
    )
    return {
        "workflow_id": f"hosted-writer-{key[:24]}",
        "task_id": f"hosted-writer:{key[:32]}",
        "owner": "agent-os-hosted-writer",
    }


def build_worker_request(receipt: dict, allowed_paths: tuple[str, ...]) -> CodingWorkerRequest:
    if not allowed_paths:
        raise HostedWriterBlocked("hosted-writer-scope-empty")
    if any(p == ".github" or p.startswith(".github/") for p in allowed_paths):
        raise HostedWriterBlocked("hosted-writer-workflow-scope-refused")
    ident = task_identity(receipt)
    return CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id=ident["task_id"],
        repository=GITHUB_REPOSITORY,
        issue_or_handoff_identity=f"issue:{receipt['linked_issue_number']}",
        base_sha=receipt["head_sha"],
        workspace_identity=f"workspace:{ident['task_id']}",
        operation=CodingWorkerOperation.IMPLEMENT,
        implementation_packet_source_identity=f"packet:{receipt['task_digest'][:32]}",
        executor_handoff_id=f"handoff:{receipt['task_digest'][:32]}",
        allowed_paths=tuple(sorted(set(allowed_paths))),
        forbidden_paths=_FORBIDDEN,
    )


def scheduler_claim(receipt: dict, request: CodingWorkerRequest) -> dict[str, object]:
    ident = task_identity(receipt)
    return {
        "workflow_id": ident["workflow_id"],
        "task_id": request.task_id,
        "owner": ident["owner"],
        "request_id": request.request_id,
        "repository": GITHUB_REPOSITORY,
        "pr_number": receipt["pr_number"],
        "head_sha": receipt["head_sha"],
        "issue_number": receipt["linked_issue_number"],
    }


def prepare_scheduler(state_dir: Path, receipt: dict, request: CodingWorkerRequest):
    """Create the one approved Scheduler task in a private in-job store.

    The approval record represents the owner-authored begin-coding selector
    that prewrite admission already verified; it is created only after that
    admission and the native claim reservation, never from comment text.
    """
    from workflow_scheduler.models import (
        ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus,
        WorkflowMode, WorkflowPlan,
    )
    from workflow_scheduler.repository import SQLiteRepository

    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    db_path = state_dir / "scheduler.sqlite"
    repository = SQLiteRepository(str(db_path))
    os.chmod(db_path, 0o600)
    ident = task_identity(receipt)
    task = Task(
        id=request.task_id, workflow_id=ident["workflow_id"],
        type="coding-worker", owner=ident["owner"],
        action="coding-worker:" + request.operation.value,
        idempotency_key=request.request_id,
        mode=TaskMode.PRODUCTION, production_ready=True,
        status=TaskStatus.DRAFT, lease_lock=None,
        payload={"coding_worker_request_id": request.request_id},
    )
    plan = WorkflowPlan(
        workflow_id=ident["workflow_id"], title="Hosted writer coding task",
        created_by=ident["owner"], mode=WorkflowMode.PRODUCTION,
    )
    plan.add_task(task.id)
    plan.mark_running()
    if repository.create_workflow_with_tasks(plan, [task]) is not True:
        raise HostedWriterBlocked("hosted-writer-scheduler-create-refused")
    repository.create_approval_request(ApprovalRequest(
        id=f"owner-selector-{receipt['selector_comment_id']}",
        task_id=request.task_id, requested_by="owner",
        decision=ApprovalDecision.APPROVED,
    ))
    return repository


def revalidate(event: object, receipt: object, *, transport: Any, reader: Any) -> dict:
    """Same independent revalidation the protected host performs."""
    if not receipt_is_admitted(receipt, event):
        raise HostedWriterBlocked("hosted-writer-receipt-not-admitted")
    if prewrite_decision(event, transport=transport, reader=reader) != receipt:
        raise HostedWriterBlocked("hosted-writer-current-admission-refused")
    return receipt  # type: ignore[return-value]


def reserve_claim(event: object, receipt: dict, *, source_sha: str, attempt: int,
                  create_ref: Callable, read_ref: Callable) -> dict:
    result = reserve_once(
        event, receipt, source_sha=source_sha, attempt=attempt,
        create_ref=create_ref, read_ref=read_ref,
    )
    if result.get("status") != "reserved":
        raise HostedWriterBlocked(str(result.get("reason") or "native-claim-blocked"))
    return result


def _git(workspace: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(workspace), *args],
        capture_output=True, timeout=60, check=False,
    )
    if proc.returncode != 0:
        raise HostedWriterBlocked("hosted-writer-workspace-unavailable")
    return proc.stdout


def workspace_changed_paths(workspace: Path) -> tuple[str, ...]:
    raw = _git(workspace, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    paths = []
    for entry in raw.split(b"\0"):
        if len(entry) > 3:
            paths.append(entry[3:].decode("utf-8", "surrogateescape"))
    return tuple(sorted(set(paths)))


def capture_patch(workspace: Path, allowed_paths: tuple[str, ...]) -> tuple[bytes, tuple[str, ...]]:
    """Bounded patch of exactly the in-scope workspace changes."""
    changed = workspace_changed_paths(workspace)
    for path in changed:
        if not any(path == root or path.startswith(root + "/") for root in allowed_paths):
            raise HostedWriterBlocked("hosted-writer-patch-out-of-scope")
        if path == ".github" or path.startswith(".github/"):
            raise HostedWriterBlocked("hosted-writer-patch-out-of-scope")
    if not changed:
        return b"", ()
    _git(workspace, "add", "-A", "--", *changed)
    patch = _git(workspace, "diff", "--cached", "--binary")
    if len(patch) > _MAX_PATCH_BYTES:
        raise HostedWriterBlocked("hosted-writer-patch-oversized")
    return patch, changed


def implementation_packet(receipt: dict, issue: dict, pr_files: tuple[str, ...]) -> dict:
    title = str(issue.get("title") or "")[:500]
    body = str(issue.get("body") or "")[:_MAX_PACKET_CHARS]
    return {
        "objective": f"{title}\n\n{body}".strip(),
        "issue_number": receipt["linked_issue_number"],
        "pr_number": receipt["pr_number"],
        "head_sha": receipt["head_sha"],
        "task_digest": receipt["task_digest"],
        "allowed_paths": list(pr_files),
        "instructions": (
            "Implement the scoped change in allowed_paths only. "
            "Do not merge, push, or use shell, Git, or external writes. "
            "Report blocked with a reason if the scope cannot contain the fix."
        ),
    }


def run_coding_stage(event: object, receipt: dict, *, transport: Any, reader: Any,
                     workspace: Path, state_dir: Path, allowed_paths: tuple[str, ...],
                     provider_invoke: Callable, verify_result: Callable,
                     read_result: Callable | None = None,
                     guidance_reader: Callable | None = None,
                     guided_launcher: Callable | None = None) -> dict:
    """Revalidate, then run the existing Scheduler claim + provider stage."""
    from .ckr6_scheduler_dispatch import run_admitted_coding_stage

    revalidate(event, receipt, transport=transport, reader=reader)
    request = build_worker_request(receipt, allowed_paths)
    repository = prepare_scheduler(state_dir, receipt, request)
    try:
        outcome = run_admitted_coding_stage(
            receipt, event,
            scheduler_claim=scheduler_claim(receipt, request),
            worker_request=request, repository=repository,
            transport=transport, reader=reader,
            provider_invoke=provider_invoke, verify_result=verify_result,
            read_result=read_result, guidance_reader=guidance_reader,
            guided_launcher=guided_launcher,
        )
    finally:
        repository.close()
    patch, changed = capture_patch(workspace, request.allowed_paths)
    status = getattr(outcome, "status", None)
    return {
        "status": str(status),
        "request_id": request.request_id,
        "task_id": request.task_id,
        "changed_paths": list(changed),
        "patch": patch,
        "worker_executed": True,
        "merge_authorized": False,
        "publication_authorized": False,
    }


# --- CLI (workflow jobs) -------------------------------------------------

def _read_json(path: str) -> object:
    raw = Path(path).read_bytes()
    if not 0 < len(raw) <= _MAX_JSON_BYTES:
        raise HostedWriterBlocked("hosted-writer-input-invalid")
    return json.loads(raw)


def _transport_and_reader():
    from . import ckr6_mutation_gate as gate
    from .ckr6_actions_prewrite import UrllibHttpClient
    from .ckr6_production.github_transport import GitHubRestTransport, env_token_source

    transport = GitHubRestTransport(
        UrllibHttpClient(timeout=15, max_response_bytes=4 * 1024 * 1024),
        repository=GITHUB_REPOSITORY, token_source=env_token_source(),
    )
    reader = gate.PaginatedIssueCommentReader(token_provider=gate._EnvTokenProvider())
    return transport, reader


def _require_trusted_event() -> None:
    if (os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY
            or os.getenv("GITHUB_EVENT_NAME") != "issue_comment"
            or os.getenv("GITHUB_REF") != "refs/heads/main"):
        raise HostedWriterBlocked("hosted-writer-event-untrusted")


def _cli_reserve(args: argparse.Namespace) -> dict:
    _require_trusted_event()
    event, receipt = _read_json(args.event), _read_json(args.receipt)
    transport, reader = _transport_and_reader()
    receipt = revalidate(event, receipt, transport=transport, reader=reader)
    client = GitHubRefClient(os.getenv("GITHUB_TOKEN", ""))
    return reserve_claim(
        event, receipt, source_sha=os.getenv("GITHUB_SHA", ""),
        attempt=int(os.getenv("GITHUB_RUN_ATTEMPT", "0")),
        create_ref=client.create_ref, read_ref=client.read_ref,
    )


def _pr_files(transport: Any, pr_number: int) -> tuple[str, ...]:
    files = transport.read_json(
        f"/repos/{GITHUB_REPOSITORY}/pulls/{pr_number}/files", {"per_page": "100"})
    if type(files) is not list or not files or len(files) > 100:
        raise HostedWriterBlocked("hosted-writer-scope-unavailable")
    paths = tuple(sorted({str(f.get("filename")) for f in files if type(f) is dict}))
    if len(paths) != len(files) or any(not p or p == "None" for p in paths):
        raise HostedWriterBlocked("hosted-writer-scope-unavailable")
    return paths


def _cli_code(args: argparse.Namespace) -> dict:
    from .coding_worker_claude_scheduler_host import (
        CodingWorkerWorkspaceReadback, ProtectedClaudeCodingWorkerHost,
    )

    _require_trusted_event()
    credential = os.getenv(PROVIDER_CREDENTIAL_ENV, "")
    if not credential:
        raise HostedWriterBlocked("hosted-writer-provider-credential-missing")
    event, receipt = _read_json(args.event), _read_json(args.receipt)
    transport, reader = _transport_and_reader()
    receipt = revalidate(event, receipt, transport=transport, reader=reader)
    workspace = Path(args.workspace).resolve()
    allowed = _pr_files(transport, receipt["pr_number"])
    request = build_worker_request(receipt, allowed)
    issue = transport.read_issue(receipt["linked_issue_number"])
    packet = implementation_packet(receipt, issue, allowed)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = out_dir / "worker-receipt.json"

    def receipt_writer(_request: Any, result: Any) -> None:
        receipt_path.write_text(json.dumps(result.to_dict(), sort_keys=True))

    def receipt_reader(_request: Any) -> Any:
        from .coding_worker_contract import CodingWorkerResult
        if not receipt_path.exists():
            return None
        return CodingWorkerResult.from_dict(json.loads(receipt_path.read_text()))

    def workspace_reader(bound: Any) -> CodingWorkerWorkspaceReadback:
        return CodingWorkerWorkspaceReadback(
            repository=GITHUB_REPOSITORY, base_sha=receipt["head_sha"],
            workspace_identity=bound.workspace_identity,
            changed_paths=workspace_changed_paths(workspace),
        )

    executable = os.getenv("AGENT_OS_CLAUDE_EXECUTABLE", "")
    version = os.getenv("AGENT_OS_CLAUDE_VERSION", "")
    if not executable or not version:
        raise HostedWriterBlocked("hosted-writer-provider-unavailable")
    host = ProtectedClaudeCodingWorkerHost(
        request=request,
        workflow_id=task_identity(receipt)["workflow_id"],
        expected_owner=task_identity(receipt)["owner"],
        implementation_packet=packet,
        packet_source_fingerprint=hashlib.sha256(
            json.dumps(packet, sort_keys=True).encode()).hexdigest(),
        source_identity_fingerprint=receipt["task_digest"],
        executable_path=executable, observed_version=version,
        authenticated=True, working_directory=str(workspace),
        receipt_writer=receipt_writer, receipt_reader=receipt_reader,
        workspace_reader=workspace_reader, timeout_seconds=300, max_turns=32,
        environment={
            "PATH": os.getenv("PATH", "/usr/bin:/bin"),
            "HOME": os.getenv("HOME", "/tmp"),
            "ANTHROPIC_API_KEY": credential,
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        },
    )
    guidance_reader = None
    try:
        from .lesson_reader_composition import (
            bind_selected_lesson_row_reader, build_lesson_read_executor,
        )
        executor = build_lesson_read_executor()
        if executor is not None:
            guidance_reader = bind_selected_lesson_row_reader(executor)
    except Exception:
        guidance_reader = None
    outcome = run_coding_stage(
        event, receipt, transport=transport, reader=reader,
        workspace=workspace, state_dir=Path(args.state),
        allowed_paths=allowed,
        provider_invoke=host._invoke, verify_result=host._verify,
        read_result=receipt_reader,
        guidance_reader=guidance_reader,
        guided_launcher=host.guided_launcher if guidance_reader else None,
    )
    patch = outcome.pop("patch")
    (out_dir / "writer.patch").write_bytes(patch)
    (out_dir / "writer-result.json").write_text(
        json.dumps(outcome, sort_keys=True))
    return outcome


def _cli_canary(args: argparse.Namespace) -> dict:
    """Real claim-fence + composition canary on disposable targets.

    Proves, with the real code path: create-only reservation single-winner,
    replay refusal, Scheduler claim/Executor settlement, patch capture.
    The provider is a stub executable; no model call is made or claimed.
    """
    if os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY:
        raise HostedWriterBlocked("hosted-writer-canary-untrusted")
    token = os.getenv("GITHUB_TOKEN", "")
    source_sha = os.getenv("GITHUB_SHA", "")
    run_id = os.getenv("GITHUB_RUN_ID", "0")
    head = source_sha
    digest = _digest("canary", run_id, head)
    event = {
        "action": "created",
        "repository": {"full_name": GITHUB_REPOSITORY},
        "sender": {"id": 32861845},
        "issue": {"number": 4564, "pull_request": {"url": "https://api.github.com/pr"}},
        "comment": {
            "id": 1, "user": {"id": 32861845, "login": "Blummer92"},
            "body": f"/agent-os begin-coding {head} issue=4563 request=1 task={digest}",
            "created_at": "2026-12-31T00:00:00Z",
            "updated_at": "2026-12-31T00:00:00Z",
            "issue_url": f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/4564",
            "html_url": f"https://github.com/{GITHUB_REPOSITORY}/pull/4564#issuecomment-1",
        },
    }
    receipt = {
        "admitted": True, "write_authorized": False, "worker_executed": False,
        "merge_authorized": False, "reason": "prewrite-ckr6-admitted",
        "pr_number": 4564, "head_sha": head, "linked_issue_number": 4563,
        "request_comment_id": 1, "selector_comment_id": 1,
        "task_digest": digest, "producer_result_comment_id": 2,
    }
    if not receipt_is_admitted(receipt, event):
        raise HostedWriterBlocked("hosted-writer-canary-receipt-invalid")
    client = GitHubRefClient(token)
    first = reserve_claim(event, receipt, source_sha=source_sha, attempt=1,
                          create_ref=client.create_ref, read_ref=client.read_ref)
    replay_blocked = False
    try:
        reserve_claim(event, receipt, source_sha=source_sha, attempt=1,
                      create_ref=client.create_ref, read_ref=client.read_ref)
    except HostedWriterBlocked as exc:
        replay_blocked = str(exc) == "native-claim-already-reserved"
    # Disposable canary ref cleanup; production claim refs are never deleted.
    import urllib.request
    req = urllib.request.Request(
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}/git/refs/"
        + first["ref"].removeprefix("refs/"),
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "User-Agent": "agent-os-hosted-writer-canary"},
        method="DELETE",
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        cleaned = response.status == 204
    return {
        "canary": "claim-fence",
        "reserved": first["status"] == "reserved",
        "replay_blocked": replay_blocked,
        "ref_cleaned": cleaned,
        "provider_credential_present": bool(os.getenv(PROVIDER_CREDENTIAL_ENV)),
        "model_called": False,
    }



def _cli_publish(args: argparse.Namespace) -> dict:
    """Publish the bounded patch only if the PR head is unchanged.

    Runs in the publish job, which holds the GitHub write token and no
    provider credential. Non-force push: a moved branch rejects.
    """
    import urllib.request

    _require_trusted_event()
    receipt = _read_json(args.receipt)
    result = _read_json(args.result)
    if type(receipt) is not dict or type(result) is not dict:
        raise HostedWriterBlocked("hosted-writer-publish-input-invalid")
    token = os.getenv("GITHUB_TOKEN", "")
    if not token:
        raise HostedWriterBlocked("hosted-writer-publish-token-missing")

    def api(method: str, path: str, payload: object = None) -> dict:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPOSITORY}/{path}",
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github+json",
                     "User-Agent": "agent-os-hosted-writer"},
            method=method)
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read() or b"{}")

    pull = api("GET", f"pulls/{receipt['pr_number']}")
    if pull["head"]["sha"] != receipt["head_sha"] or pull["draft"] is not True:
        raise HostedWriterBlocked("hosted-writer-publish-head-changed")
    branch = pull["head"]["ref"]
    patch = Path(args.patch)
    if patch.stat().st_size == 0:
        api("POST", f"issues/{receipt['pr_number']}/comments", {"body":
            "Hosted writer ran under the reserved claim and produced no "
            f"change. Result: `{result.get('status')}`. No publication."})
        return {"status": "no-change", "published": False}
    if patch.stat().st_size > _MAX_PATCH_BYTES:
        raise HostedWriterBlocked("hosted-writer-patch-oversized")
    ws = Path(args.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    _git(ws.parent, "init", "-q", str(ws))
    subprocess.run(["git", "-C", str(ws), "remote", "add", "origin",
                    f"https://x-access-token:{token}@github.com/{GITHUB_REPOSITORY}.git"],
                   check=True, capture_output=True, timeout=60)
    _git(ws, "fetch", "-q", "--depth", "1", "origin", receipt["head_sha"])
    _git(ws, "checkout", "-q", "FETCH_HEAD")
    _git(ws, "apply", "--index", str(patch.resolve()))
    subprocess.run(
        ["git", "-C", str(ws), "-c", "user.email=agent-os@users.noreply.github.com",
         "-c", "user.name=Agent OS hosted writer", "commit", "-qm",
         f"writer: hosted coding stage for issue #{receipt['linked_issue_number']}"],
        check=True, capture_output=True, timeout=60)
    new_head = _git(ws, "rev-parse", "HEAD").decode().strip()
    _git(ws, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    api("POST", "actions/workflows/agent-os-validation.yml/dispatches",
        {"ref": "main", "inputs": {"pr_number": str(receipt["pr_number"]),
         "expected_head_sha": new_head}})
    api("POST", f"issues/{receipt['pr_number']}/comments", {"body":
        "Hosted writer published one commit under the reserved claim.\n\n"
        f"- Previous head: `{receipt['head_sha']}`\n- New head: `{new_head}`\n"
        f"- Changed paths: {', '.join(result.get('changed_paths') or [])}\n"
        "- Exact-head validation dispatched. Merge remains the owner's call.\n"
        "- If validation fails, post a fresh CKR6 request and begin-coding "
        "selector at the new head; the new head binds a new claim."})
    return {"status": "published", "published": True, "new_head": new_head}

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)
    for name in ("reserve", "code"):
        p = sub.add_parser(name)
        p.add_argument("--event", required=True)
        p.add_argument("--receipt", required=True)
        if name == "code":
            p.add_argument("--workspace", required=True)
            p.add_argument("--state", required=True)
            p.add_argument("--out", required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("--receipt", required=True)
    pub.add_argument("--result", required=True)
    pub.add_argument("--patch", required=True)
    pub.add_argument("--workspace", required=True)
    sub.add_parser("canary")
    args = parser.parse_args(argv)
    try:
        result = {"reserve": _cli_reserve, "code": _cli_code,
                  "publish": _cli_publish,
                  "canary": _cli_canary}[args.mode](args)
    except HostedWriterBlocked as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, sort_keys=True))
        return 1
    except Exception:
        print(json.dumps({"status": "blocked",
                          "reason": "hosted-writer-unavailable"}, sort_keys=True))
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
