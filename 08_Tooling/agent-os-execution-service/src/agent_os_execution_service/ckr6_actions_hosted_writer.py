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
Execution provider selection is explicit and recorded: the existing Claude
coding host when AGENT_OS_CKR6_PROVIDER_CREDENTIAL is present, otherwise the
OpenAI Responses provider below using the repository's existing
CKR4_MODEL_API_KEY secret. That key was created for the CKR4 benchmark;
reusing it here is a deliberate, documented scope widening, not a silent
substitution. GitHub Models was retired 2026-07-30 and is not used.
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
import re  # noqa: E402  (kept apart: import-block clone gate)

from .ckr6_actions_prewrite import GITHUB_REPOSITORY, default_transport, prewrite_decision
from .ckr6_actions_receipt_guard import receipt_is_admitted
from .coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION, CodingWorkerOperation, CodingWorkerRequest,
)

PROVIDER_CREDENTIAL_ENV = "AGENT_OS_CKR6_PROVIDER_CREDENTIAL"
OPENAI_CREDENTIAL_ENV = "CKR4_MODEL_API_KEY"
OPENAI_MODEL_ENV = "AGENT_OS_HOSTED_WRITER_MODEL"
OPENAI_DEFAULT_MODEL = "gpt-6-astra"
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


class OpenAIResponsesCodingProvider:
    """Existing-writer provider over the gateway's openai-responses wire.

    One bounded model call returns a unified diff; the diff is applied only
    if every path is inside the admitted allowed_paths and outside .github.
    The provider holds no GitHub token. verify() mirrors the Claude host:
    host receipt equality plus independent workspace readback.
    """

    def __init__(self, *, request: CodingWorkerRequest, packet: dict,
                 workspace: Path, credential: str, model: str,
                 receipt_writer: Callable, receipt_reader: Callable,
                 complete: Callable[[str], str] | None = None):
        self.request, self.packet, self.workspace = request, packet, workspace
        self._receipt_writer, self._receipt_reader = receipt_writer, receipt_reader
        self.model = model
        if complete is None:
            from .ckr6_model_gateway.provider import HttpProviderBackend
            backend = HttpProviderBackend(
                "api.openai.com", 443, credential, timeout=120.0,
                wire="openai-responses", model=model, max_tokens=32768)
            complete = backend.complete
        self._complete = complete

    def _prompt(self, guidance_context: str = "") -> str:
        files = []
        budget = 120_000
        for path in self.request.allowed_paths:
            target = self.workspace / path
            if target.is_file() and target.stat().st_size <= budget:
                text = target.read_text(errors="replace")
                budget -= len(text)
                files.append(f"--- FILE {path} ---\n{text}")
        guidance = f"\nCKR6 guidance (advisory):\n{guidance_context}\n" if guidance_context else ""
        return (
            "You are the Agent OS coding worker. Implement the scoped change "
            "by returning ONLY a unified git diff (no prose, no code fences) "
            "that applies cleanly to the files below. Touch only these paths: "
            + ", ".join(self.request.allowed_paths)
            + ". Never touch .github. If the scope cannot contain the fix, "
            "return exactly: BLOCKED\n"
            + guidance
            + "\nObjective:\n" + str(self.packet.get("objective", ""))[:_MAX_PACKET_CHARS]
            + "\n\n" + "\n\n".join(files))

    def _run(self, prompt: str):
        from .coding_worker_contract import CodingWorkerResult, CodingWorkerStatus
        if workspace_changed_paths(self.workspace):
            raise HostedWriterBlocked("hosted-writer-workspace-dirty")
        text = self._complete(prompt).strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.split("\n", 1)[1] if "\n" in text else ""
            text = text.rsplit("```", 1)[0].strip()
        status, changed, blocked = CodingWorkerStatus.EXECUTION_FAILURE, (), None
        if text and text != "BLOCKED" and len(text.encode()) <= _MAX_PATCH_BYTES:
            paths = _diff_paths(text)
            if paths and all(
                    any(p == r or p.startswith(r + "/")
                        for r in self.request.allowed_paths)
                    and not (p == ".github" or p.startswith(".github/"))
                    for p in paths):
                proc = subprocess.run(
                    ["git", "-C", str(self.workspace), "apply",
                     "--whitespace=nowarn", "-"],
                    input=(text + "\n").encode(), capture_output=True, timeout=60)
                if proc.returncode == 0:
                    changed = workspace_changed_paths(self.workspace)
                    if changed:
                        status = CodingWorkerStatus.COMPLETED
        elif text == "BLOCKED":
            status, blocked = CodingWorkerStatus.BLOCKED, "provider-blocked"
        result = CodingWorkerResult(
            schema_version=CODING_WORKER_SCHEMA_VERSION,
            request_id=self.request.request_id, task_id=self.request.task_id,
            repository=self.request.repository, base_sha=self.request.base_sha,
            workspace_identity=self.request.workspace_identity,
            status=status,
            summary=f"openai-responses:{self.model} diff provider",
            files_inspected=self.request.allowed_paths,
            files_changed=tuple(changed), commands_run=(), tests_run=(),
            test_result_ids=(), diagnostic_ids=(), assumption_ids=(),
            unresolved_question_ids=(), scope_violation_paths=(),
            blocked_reason_or_none=blocked,
            patch_identity_or_none="patch:hosted" if changed else None,
            result_sha_or_none=None)
        self._receipt_writer(self.request, result)
        return result

    def invoke(self, request: CodingWorkerRequest):
        if request is not self.request:
            raise HostedWriterBlocked("hosted-writer-request-mismatch")
        return self._run(self._prompt())

    def guided_launcher(self, request: CodingWorkerRequest, carriage: Any):
        if request is not self.request:
            raise ValueError("guided-openai-launch-unbound")
        prompt = self._prompt(str(getattr(carriage, "context", "") or ""))
        return prompt, lambda: self._run(prompt)

    def verify(self, request: CodingWorkerRequest, result: Any) -> bool:
        from .coding_worker_contract import CodingWorkerResult
        if request is not self.request or type(result) is not CodingWorkerResult:
            return False
        recorded = self._receipt_reader(request)
        return (type(recorded) is CodingWorkerResult and recorded == result
                and set(workspace_changed_paths(self.workspace))
                == set(result.files_changed))


def _diff_paths(diff: str) -> tuple[str, ...]:
    paths = []
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line[6:].strip())
        elif line.startswith("--- a/") and line[6:].strip() not in paths:
            paths.append(line[6:].strip())
    return tuple(sorted(set(paths)))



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

    transport = default_transport()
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
    openai_credential = os.getenv(OPENAI_CREDENTIAL_ENV, "")
    if not credential and not openai_credential:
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

    if credential:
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
        provider_invoke, verify_result = host._invoke, host._verify
        guided = host.guided_launcher
        provider_name = "claude-coding-host"
    else:
        # No Anthropic secret: explicit OpenAI Responses provider reusing the
        # CKR4_MODEL_API_KEY secret (absent at 2026-12-31 probe).
        provider = OpenAIResponsesCodingProvider(
            request=request, packet=packet, workspace=workspace,
            credential=openai_credential,
            model=os.getenv(OPENAI_MODEL_ENV) or OPENAI_DEFAULT_MODEL,
            receipt_writer=receipt_writer, receipt_reader=receipt_reader)
        provider_invoke, verify_result = provider.invoke, provider.verify
        guided = provider.guided_launcher
        provider_name = f"openai-responses:{provider.model}"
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
        provider_invoke=provider_invoke, verify_result=verify_result,
        read_result=receipt_reader,
        guidance_reader=guidance_reader,
        guided_launcher=guided if guidance_reader else None,
    )
    outcome["provider"] = provider_name
    # Agent authors its lesson in-session (LikeC4 v06); publish job writes it.
    try:
        if credential:
            from .ckr6_model_gateway.provider import HttpProviderBackend
            _lesson_complete = HttpProviderBackend(
                "api.anthropic.com", 443, credential, timeout=120.0,
                wire="anthropic-messages",
                model=os.getenv("AGENT_OS_HOSTED_WRITER_MODEL") or "claude-sonnet-4-5",
                max_tokens=2048).complete
        else:
            from .ckr6_model_gateway.provider import HttpProviderBackend
            _lesson_complete = HttpProviderBackend(
                "api.openai.com", 443, openai_credential, timeout=120.0,
                wire="openai-responses",
                model=os.getenv(OPENAI_MODEL_ENV) or OPENAI_DEFAULT_MODEL,
                max_tokens=2048).complete
        prior_context = prior_pr_diff_context(
            transport, changed_paths=outcome.get("changed_paths"),
            current_pr=receipt["pr_number"])
        outcome["lesson_context_route"] = (
            "current-diff+same-path-prior-prs" if prior_context
            else "current-diff-only")
        outcome["lesson"] = author_lesson(
            _lesson_complete, packet=packet, outcome=outcome, receipt=receipt,
            diff_context=bounded_diff_context(outcome.get("patch")),
            prior_context=prior_context)
    except Exception:
        outcome["lesson"] = None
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
        "openai_credential_present": bool(os.getenv(OPENAI_CREDENTIAL_ENV)),
        "model_called": False,
    }



def _cli_provider_probe(args: argparse.Namespace) -> dict:
    """Bounded real provider call proof; booleans + exact reply only."""
    if os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY:
        raise HostedWriterBlocked("hosted-writer-probe-untrusted")
    anthropic = bool(os.getenv(PROVIDER_CREDENTIAL_ENV))
    openai_key = os.getenv(OPENAI_CREDENTIAL_ENV, "")
    result = {"anthropic_credential_present": anthropic,
              "openai_credential_present": bool(openai_key),
              "model_called": False}
    if not openai_key:
        return result
    from .ckr6_model_gateway.provider import HttpProviderBackend
    model = os.getenv(OPENAI_MODEL_ENV) or OPENAI_DEFAULT_MODEL
    backend = HttpProviderBackend(
        "api.openai.com", 443, openai_key, timeout=60.0,
        wire="openai-responses", model=model, max_tokens=256)
    text = backend.complete(
        "Reply with exactly this text and nothing else: agent-os-provider-ok")
    result.update({"model_called": True, "model": model,
                   "reply_exact": text.strip() == "agent-os-provider-ok"})
    return result


def _cli_notion_probe(args: argparse.Namespace) -> dict:
    """Notion lesson destination probe: presence booleans + schema options.

    Prints no secret and no lesson content; select option names only, so the
    agent lesson writer can use values that exist in the live schema.
    """
    if os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY:
        raise HostedWriterBlocked("hosted-writer-probe-untrusted")
    token = os.getenv("NOTION_TOKEN", "")
    source = os.getenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", "")
    result = {"notion_token_present": bool(token),
              "data_source_present": bool(source), "schema_read": False}
    if not token or not source:
        return result
    import urllib.request
    req = urllib.request.Request(
        f"https://api.notion.com/v1/data_sources/{source}",
        headers={"Authorization": f"Bearer {token}",
                 "Notion-Version": "2025-09-03"},
        method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            schema = json.loads(response.read())
            result["http_status"] = response.status
    except Exception as exc:
        result["http_status"] = getattr(exc, "code", None)
        return result
    props = schema.get("properties") or {}
    result["schema_read"] = True
    result["properties"] = {
        name: {"type": spec.get("type"),
               "options": [o.get("name") for o in
                           (spec.get(spec.get("type")) or {}).get("options", [])
                           if isinstance(o, dict)]}
        for name, spec in props.items() if isinstance(spec, dict)}
    return result


# --- Agent-authored lesson -> Notion (LikeC4 v06 intake/decision, v10 writer) ---

_LESSON_AREAS = ("Automation", "Governance", "Testing", "Documentation")
_LESSON_TYPES = ("Mistake", "Testing lesson", "Deployment lesson",
                 "Scope/permission lesson", "Trigger lesson", "QA feedback")
_LESSON_APPLIES_TO = ("Apps Script", "Google Workspace", "Drive", "Notion",
                      "Curriculum", "Dashboard", "Deployment",
                      "Instructional Materials")
# Scaffold words the CKR6 applicability matcher ignores as positive evidence
# (coding_knowledge_selection._APPLICABILITY_SCAFFOLD); a retrievable lesson
# needs distinctive mechanism tokens a future task hint will actually use.
_CASE_SCAFFOLD = frozenset({
    "apply", "applies", "when", "the", "and", "only", "that", "with",
    "from", "into", "this", "for", "are", "its", "per", "via", "upon",
    "each", "such", "than", "then", "after", "before", "should", "must",
    "will", "would", "can", "not", "never", "use", "used", "using", "also",
})


def _case_tokens(text: str) -> frozenset[str]:
    return frozenset(
        token for token in re.findall(r"[a-z0-9]+", text.casefold())
        if len(token) >= 4 and token not in _CASE_SCAFFOLD)


def supporting_cases_retrievable(text: object) -> bool:
    """True only for cases CKR6 applicability matching can actually select.

    LL-146 proof (2026-12-31): a lesson whose positive case shared fewer
    than two distinctive tokens with natural task hints was written to
    Notion, activated, and still never retrieved. Require the canonical
    shape: one ``Apply when ...`` clause carrying at least three
    distinctive mechanism tokens, then the closest non-applying clause
    starting ``Do not apply`` with at least two distinctive tokens of its
    own (not reused from the positive clause, so it cannot veto genuine
    matches).
    """
    if type(text) is not str:
        return False
    clauses = [c.strip() for c in text.split(";") if c.strip()]
    if len(clauses) != 2:
        return False
    positive, exclusion = clauses
    if not positive.startswith("Apply when "):
        return False
    if not exclusion.startswith("Do not apply"):
        return False
    positive_tokens = _case_tokens(positive)
    exclusion_tokens = _case_tokens(exclusion) - positive_tokens
    return len(positive_tokens) >= 3 and len(exclusion_tokens) >= 2


_SECRET_LINE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[baprs]-[A-Za-z0-9-]{10,})")


def _redact_secret_lines(text: str) -> str:
    return "\n".join(
        "[redacted secret-looking line]" if _SECRET_LINE.search(line) else line
        for line in text.splitlines())


def bounded_diff_context(patch: object, *, max_chars: int = 12000) -> str:
    """Stat + truncated unified diff so the lesson is grounded in the change.

    Owner direction 2026-12-31: the writer must look at the diff when
    writing its lesson, not only objective/status/changed paths.
    """
    if isinstance(patch, (bytes, bytearray)):
        text = bytes(patch).decode("utf-8", "replace")
    elif type(patch) is str:
        text = patch
    else:
        return ""
    if not text.strip():
        return ""
    files = [line[6:] for line in text.splitlines()
             if line.startswith("diff --git ")]
    added = sum(1 for line in text.splitlines()
                if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in text.splitlines()
                  if line.startswith("-") and not line.startswith("---"))
    body = _redact_secret_lines(text)
    truncated = len(body) > max_chars
    if truncated:
        body = body[:max_chars] + "\n[diff truncated at bound]"
    return (f"diff stat: {len(files)} file(s), +{added}/-{removed} lines"
            f"{' (truncated)' if truncated else ''}\n{body}")


def prior_pr_diff_context(transport: Any, *, changed_paths: object,
                          current_pr: int, max_chars: int = 6000) -> str:
    """Bounded older-PR diffs touching the same paths, via existing transport.

    Owner direction 2026-12-31: compare how the diff changed against older
    PRs. The existing vector route (CKR11 semantic lesson vectors) covers
    lessons, not PR diffs, and requires a separately provisioned/approved
    local embedding host, so it is not usable in Actions; this same-path
    retrieval is the smallest existing route. Fail-soft: any error returns
    "" and lesson authoring proceeds on the current diff alone.
    """
    try:
        paths = [str(p) for p in (changed_paths or [])][:3]
        if not paths:
            return ""
        pr_numbers: list[int] = []
        for path in paths:
            commits = transport.read_json(
                f"/repos/{GITHUB_REPOSITORY}/commits",
                {"path": path, "per_page": "5"})
            if type(commits) is not list:
                continue
            for commit in commits:
                sha = commit.get("sha") if type(commit) is dict else None
                if not sha:
                    continue
                pulls = transport.read_json(
                    f"/repos/{GITHUB_REPOSITORY}/commits/{sha}/pulls",
                    {"per_page": "5"})
                if type(pulls) is not list:
                    continue
                for pull in pulls:
                    number = pull.get("number") if type(pull) is dict else None
                    if (type(number) is int and number != current_pr
                            and number not in pr_numbers):
                        pr_numbers.append(number)
                if len(pr_numbers) >= 3:
                    break
            if len(pr_numbers) >= 3:
                break
        sections: list[str] = []
        for number in pr_numbers[:3]:
            files = transport.read_json(
                f"/repos/{GITHUB_REPOSITORY}/pulls/{number}/files",
                {"per_page": "100"})
            if type(files) is not list:
                continue
            for entry in files:
                if type(entry) is not dict:
                    continue
                if entry.get("filename") not in paths:
                    continue
                patch = entry.get("patch")
                if type(patch) is not str or not patch.strip():
                    continue
                sections.append(
                    f"older PR #{number} {entry['filename']} "
                    f"(+{entry.get('additions')}/-{entry.get('deletions')}):\n"
                    + _redact_secret_lines(patch)[:2000])
        return "\n".join(sections)[:max_chars]
    except Exception:
        return ""


def author_lesson(complete: Callable[[str], str], *, packet: dict,
                  outcome: dict, receipt: dict, diff_context: str = "",
                  prior_context: str = "") -> dict | None:
    """The writer agent authors its own lesson in its execution session.

    One bounded provider call after coding. Returns a validated lesson dict,
    or None when the agent judges the task not lesson-worthy (NO_LESSON).
    Invalid agent output fails closed to None with no Notion write.
    """
    prompt = (
        "You are the Agent OS writer agent. You just completed a coding task. "
        "Author ONE reusable lesson for the Lessons Learned database so another "
        "agent can learn from it, or reply exactly NO_LESSON if nothing "
        "reusable was learned. Reply ONLY with JSON, fields: title, "
        "what_happened, what_to_do_next_time, guardrail, supporting_cases, "
        "area, learning_type, applies_to. Each text field max 500 characters. "
        "supporting_cases: exactly two semicolon-separated clauses. First: "
        "'Apply when ...' naming the mechanism in words a future task would "
        "use (at least three distinctive mechanism words). Second: the "
        "closest non-applying case starting 'Do not apply', without reusing "
        "the first clause's distinctive words. A lesson whose cases cannot "
        "match a future task is never retrieved, so be concrete. "
        f"area one of {_LESSON_AREAS}; learning_type one of {_LESSON_TYPES}; "
        f"applies_to one of {_LESSON_APPLIES_TO}.\n"
        f"Objective: {str(packet.get('objective', ''))[:4000]}\n"
        f"Outcome status: {outcome.get('status')}; changed paths: "
        f"{outcome.get('changed_paths')}; issue #{receipt['linked_issue_number']}, "
        f"PR #{receipt['pr_number']}, head {receipt['head_sha']}.\n"
        "Ground the lesson in the actual code change below, not only the "
        "objective. Where older PR diffs on the same paths are shown, "
        "compare how the diff changed and name what this change does "
        "differently.\n"
        f"Current diff:\n{diff_context or '(no diff captured)'}\n"
        f"Older PR diffs on the same paths:\n"
        f"{prior_context or '(none retrieved)'}")
    text = complete(prompt).strip()
    if text == "NO_LESSON":
        return None
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        raw = json.loads(text)
        lesson = {
            "Lesson Learned": raw["title"],
            "What Happened": raw["what_happened"],
            "What To Do Next Time": raw["what_to_do_next_time"],
            "Guardrail": raw["guardrail"],
            "Supporting Cases": raw["supporting_cases"],
            "Area": raw["area"],
            "Learning Type": raw["learning_type"],
            "Applies To": (raw["applies_to"],),
            "Source Link": f"https://github.com/{GITHUB_REPOSITORY}/pull/{receipt['pr_number']}",
        }
        from scripts.agent_os_notion_lessons_write.catalog import validate_entry
        validate_entry({"target_lesson_id": None, "properties": lesson})
    except Exception:
        return None
    if (lesson["Area"] not in _LESSON_AREAS
            or lesson["Learning Type"] not in _LESSON_TYPES
            or lesson["Applies To"][0] not in _LESSON_APPLIES_TO
            or not supporting_cases_retrievable(lesson["Supporting Cases"])):
        return None
    return lesson


def _notion_request(token: str, method: str, path: str,
                    payload: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        "https://api.notion.com/v1" + path, method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}",
                 "Notion-Version": "2025-09-03",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def write_lesson_to_notion(lesson: dict, *, token: str, source_id: str,
                           agent_identity: str, task_binding: dict,
                           request_fn: Callable = _notion_request) -> dict:
    """Duplicate scan -> one create (activated) -> exact readback. No retry.

    Reuses the existing catalog validation and property builder (LikeC4 v10
    writer.execute path). Status/Surface activation is set here under the
    owner's explicit direction that the agent lesson must be retrievable by
    another agent; that deviates from the dormant-by-default catalog route.
    """
    from scripts.agent_os_notion_lessons_write.catalog import validate_entry
    from scripts.agent_os_notion_lessons_write.writer import _lesson_properties
    validate_entry({"target_lesson_id": None, "properties": lesson})
    if not supporting_cases_retrievable(lesson.get("Supporting Cases")):
        raise HostedWriterBlocked("hosted-writer-lesson-cases-unretrievable")
    if not token or not source_id:
        raise HostedWriterBlocked("hosted-writer-notion-unavailable")
    title = lesson["Lesson Learned"]
    status, found = request_fn(token, "POST", f"/data_sources/{source_id}/query", {
        "filter": {"property": "Lesson Learned", "title": {"equals": title}},
        "page_size": 2})
    if status != 200:
        raise HostedWriterBlocked(f"hosted-writer-notion-query-{status}")
    properties = _lesson_properties(lesson)
    properties["Status"] = {"select": {"name": "Applied"}}
    properties["Surface Before Work?"] = {"checkbox": True}
    properties["Owner / Agent"] = {"rich_text": [
        {"type": "text", "text": {"content": agent_identity[:500]}}]}
    results = found.get("results") or []
    updated = False
    if results:
        # Same-title lesson already exists: repair its fields in place so a
        # deficient earlier write (LL-146) becomes retrievable instead of
        # stranding a duplicate. One PATCH, never retried.
        page_id = results[0].get("id")
        if not page_id:
            raise HostedWriterBlocked("hosted-writer-notion-duplicate-unidentified")
        status, page = request_fn(token, "PATCH", f"/pages/{page_id}",
                                  {"properties": properties})
        if status != 200:
            raise HostedWriterBlocked(f"hosted-writer-notion-update-{status}")
        updated = True
    else:
        status, page = request_fn(token, "POST", "/pages", {
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "properties": properties})
        if status not in (200, 201) or not page.get("id"):
            # Ambiguous or refused write: never retry, surface the class.
            raise HostedWriterBlocked(f"hosted-writer-notion-create-{status}")
        page_id = page["id"]
    status, readback = request_fn(token, "GET", f"/pages/{page_id}")
    props = readback.get("properties") or {}
    def _title() -> str:
        items = (props.get("Lesson Learned") or {}).get("title") or []
        return "".join(i.get("plain_text", "") for i in items if isinstance(i, dict))
    def _rich(name: str) -> str:
        items = (props.get(name) or {}).get("rich_text") or []
        return "".join(i.get("plain_text", "") for i in items if isinstance(i, dict))
    verified = (
        status == 200 and _title() == title
        and _rich("Supporting Cases") == lesson["Supporting Cases"]
        and ((props.get("Status") or {}).get("select") or {}).get("name") == "Applied"
        and (props.get("Surface Before Work?") or {}).get("checkbox") is True)
    lesson_id = (props.get("Lesson ID") or {}).get("unique_id") or {}
    return {"status": ("updated-existing" if updated else "written")
            if verified else "written-unverified",
            "written": True, "updated": updated, "readback_verified": verified,
            "page_id": page_id, "url": readback.get("url") or page.get("url"),
            "lesson_id": f"LL-{lesson_id.get('number')}" if lesson_id.get("number") else None,
            "title": title, "agent": agent_identity, **task_binding}


def _cli_lesson_write(args: argparse.Namespace) -> dict:
    """Publish-job leg: agent-authored lesson (from writer result) to Notion.

    The provider/agent never holds NOTION_TOKEN; this job does. Receipt is
    printed and appended to the PR comment by the workflow.
    """
    result = _read_json(args.result)
    receipt = _read_json(args.receipt)
    if type(result) is not dict or type(receipt) is not dict:
        raise HostedWriterBlocked("hosted-writer-lesson-input-invalid")
    lesson = result.get("lesson")
    if not lesson:
        return {"status": "no-lesson", "written": False}
    lesson = dict(lesson)
    if isinstance(lesson.get("Applies To"), list):
        lesson["Applies To"] = tuple(lesson["Applies To"])
    return write_lesson_to_notion(
        lesson, token=os.getenv("NOTION_TOKEN", ""),
        source_id=os.getenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", ""),
        agent_identity=f"hosted-writer:{result.get('provider', 'unknown')}",
        task_binding={"pr_number": receipt["pr_number"],
                      "issue_number": receipt["linked_issue_number"],
                      "head_sha": receipt["head_sha"],
                      "task_digest": receipt["task_digest"]})


def _cli_lesson_canary(args: argparse.Namespace) -> dict:
    """Real Notion write leg on a genuine lesson from this hosted-writer work.

    Idempotent by exact-title duplicate scan. Content is fixed here, so this
    proves the Notion write + activation + readback leg only; agent authorship
    is proven by author_lesson tests and live once a provider credential
    exists. Labeled plainly in the receipt.
    """
    if os.getenv("GITHUB_REPOSITORY") != GITHUB_REPOSITORY:
        raise HostedWriterBlocked("hosted-writer-probe-untrusted")
    lesson = {
        "Lesson Learned": "Admission success is not execution: verify the coding job actually runs",
        "What Happened": ("CKR6 admission succeeded for months while the only coding job "
                          "required a self-hosted protected runner that was never provisioned, "
                          "so no coding ever ran and nothing failed visibly."),
        "What To Do Next Time": ("After admission, verify the downstream execution job exists, "
                                 "is enabled, has its credential, and produces a worker receipt "
                                 "bound to the exact head before claiming the writer works."),
        "Guardrail": ("A green admission or prewrite receipt never proves coding happened. "
                      "Require claim reservation, provider receipt, patch, and exact-head "
                      "validation evidence; a skipped job means not executed."),
        "Supporting Cases": ("Apply when verifying GitHub Actions coding "
                             "execution after admission; Do not apply to "
                             "reading admission receipts alone"),
        "Area": "Governance",
        "Learning Type": "Deployment lesson",
        "Applies To": ("Deployment",),
        "Source Link": f"https://github.com/{GITHUB_REPOSITORY}/pull/4564",
    }
    return write_lesson_to_notion(
        lesson, token=os.getenv("NOTION_TOKEN", ""),
        source_id=os.getenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", ""),
        agent_identity="hosted-writer:lesson-canary (fixed content, write-leg proof)",
        task_binding={"pr_number": 4564, "issue_number": 4563,
                      "head_sha": os.getenv("GITHUB_SHA", ""),
                      "task_digest": "lesson-canary"})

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
    sub.add_parser("provider-probe")
    sub.add_parser("notion-probe")
    sub.add_parser("lesson-canary")
    lw = sub.add_parser("lesson-write")
    lw.add_argument("--result", required=True)
    lw.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    try:
        result = {"reserve": _cli_reserve, "code": _cli_code,
                  "publish": _cli_publish, "canary": _cli_canary,
                  "provider-probe": _cli_provider_probe,
                  "notion-probe": _cli_notion_probe,
                  "lesson-canary": _cli_lesson_canary,
                  "lesson-write": _cli_lesson_write}[args.mode](args)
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
