"""Startup caller library + guarded CLI: first non-canary path task -> model.

Why this module exists
----------------------
The CKR6 building blocks (production factory, ``TrustedCoderHost``, model
gateway) were complete internally, but the only production caller was the
manual delivery canary. A real coding agent at startup never constructed the
trusted host, so a selected lesson never reached a model outside a canary
run. This module is that missing caller, and nothing more.

What it does, step by step
--------------------------
1. Build and validate ``TrustedTaskMetadata`` from explicit host inputs.
   Exactly one linked issue is required; ambiguity fails closed.
2. Ask the trusted host to start the task. The host posts the one
   ``/agent-os ckr6`` request comment itself and consumes the result.
3. Read the result status:
   - ``sufficient``: lessons were selected; dispatch the worker.
   - ``not-needed``: verified no-lesson-needed; dispatch nothing, say so.
   - anything else (``insufficient``, ``manual-review``, malformed):
     dispatch nothing. A lesson that could not be verified must never
     reach a model dressed as guidance.
4. Spawn the one-shot gateway worker with a prompt binding derived from
   the task (never the canary's generic default). The gateway composes
   the selected guidance into the provider request; the worker cannot
   override the host-fixed prompt.
5. Return ``{admitted, reason, output}`` to the host caller, plus a
   text-free report (identities and digests only -- never lesson, prompt,
   or model text).

What it does not do
-------------------
It grants no authority: lessons stay advisory. It does not prove the model
used the lesson (that is the applied-evidence layer), does not run a
multi-turn coding session, and does not deploy anything. Live use needs a
protected host with ENFORCE config and credentials; the CLI refuses a live
run unless ``--confirm-issue`` repeats the issue number.

Honest wiring status (QA 2026-12-16): no governed agent-startup entry
point calls ``run_startup`` yet. The MCP server, scheduler dispatch, and
autonomous host each own admission/authority decisions this module must
not bypass, and the autonomous host files are owned by draft #4379.
So this ships as a library plus the installed ``agent-os-ckr6-startup``
console entry a protected host invokes; automatic invocation from agent
startup is deployment/host wiring, not claimed here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import ckr6_github_bridge as bridge
from .ckr6_application_review import gateway_delivery_inputs, gateway_delivery_state
from .ckr6_delivery_canary import _audit_records, preflight
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_model_gateway import worker_client
from .ckr6_production.factory import build_production_ckr6_service
from .ckr6_production.host import TaskNotStarted, TrustedTaskMetadata, WorkerRefused
from .ckr_guidance_delivery import DeliveryRefused, selection_from_verified_result

# The worker is deliberately tiny: it holds only the gateway RPC file
# descriptor, makes the one host-bound invoke, and prints the result as
# JSON for the host. It never sees credentials, lessons, or the prompt.
_WORKER = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from worker_client import GatewayClient
    out = GatewayClient(int(os.environ["AOS_GATEWAY_FD"])).invoke()
    print(json.dumps({"admitted": out.get("admitted"),
                      "reason": out.get("reason"),
                      "output": out.get("output")}))
""")


class StartupRefused(ValueError):
    """The startup inputs are not safe to dispatch. ``args[0]`` is a code."""


@dataclass(frozen=True)
class StartupOutcome:
    """What the host caller gets back.

    ``output`` is the model's text and belongs to the caller; it is never
    copied into ``report``. The report is text-free evidence: identities,
    digests, and named reasons only.
    """

    admitted: bool
    reason: str
    output: str | None
    report: dict[str, Any]
    # True only when the gateway audit record proves the provider
    # received the guidance (receiving-boundary pass). Downstream
    # coding sessions must require this, not ``admitted`` alone.
    delivery_verified: bool = False


def build_metadata(
    *,
    task_id: str,
    linked_issue_numbers: Sequence[int],
    task_reference: str,
    hints: Mapping[str, Sequence[str]] | None = None,
) -> TrustedTaskMetadata:
    """Build task metadata from explicit host inputs, failing closed.

    The host owns its task record, so the host supplies these values --
    they are never parsed out of task prose. Exactly one linked issue is
    required: zero means the lesson lookup has nothing to bind to, and
    more than one means the binding is ambiguous.
    """
    issues = tuple(linked_issue_numbers)
    if len(issues) != 1:
        raise StartupRefused("task-issue-link-not-unique")
    metadata = TrustedTaskMetadata(
        task_id=task_id,
        repository=bridge.GITHUB_REPOSITORY,
        linked_issue_numbers=issues,
        task_reference=task_reference,
        hints={name: tuple(values) for name, values in (hints or {}).items()},
    )
    # validate() raises ValueError with a reason code on any bad shape.
    metadata.validate()
    return metadata


def task_prompt_binding(metadata: TrustedTaskMetadata, task_prompt: str) -> str:
    """Derive the host-fixed prompt from the task itself.

    The canary's generic "Write the patch now." tells the model nothing
    about the work. The startup caller binds the actual task reference
    and the host-supplied task prompt, so the guidance the gateway
    composes around it is guidance for this task.
    """
    if type(task_prompt) is not str or not task_prompt.strip():
        raise StartupRefused("task-prompt-invalid")
    issue = metadata.linked_issue_numbers[0]
    return (
        f"Task {metadata.task_id} for issue #{issue}: {metadata.task_reference}\n\n"
        f"{task_prompt.strip()}"
    )


def stage_startup_worker(directory: Path) -> list[str]:
    """Argv of the one-invoke worker; it holds only the gateway RPC fd."""
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copy(worker_client.__file__, directory / "worker_client.py")
    script = directory / "startup_worker.py"
    script.write_text(_WORKER)
    return [sys.executable, "-I", str(script)]


def _stderr_evidence(err: Any) -> dict[str, Any]:
    """Text-free worker stderr evidence: size and digest, never the text."""
    raw = err.encode("utf-8", "replace") if type(err) is str else (err or b"")
    if not raw:
        return {}
    return {"stderr_bytes": len(raw), "stderr_sha256": hashlib.sha256(raw).hexdigest()}


def _text_evidence(text: str | None) -> dict[str, Any]:
    """Text-free evidence about model output: size and digest only."""
    if not text:
        return {"output_bytes": 0, "output_sha256": None}
    raw = text.encode("utf-8")
    return {"output_bytes": len(raw), "output_sha256": hashlib.sha256(raw).hexdigest()}


_REASON_CODE = re.compile(r"[a-z][a-z0-9-]{0,63}")

# Finite reason vocabulary (round-3 QA): a clean slug is still a
# covert channel -- 64 chars of worker-chosen lowercase text in a
# text-free report. Only reasons the gateway/host actually produce
# pass through; an unknown clean slug collapses to "other", and a
# non-slug is "worker-reason-invalid". New gateway reasons must be
# added here deliberately, which is the point.
WORKER_REASONS = frozenset({
    "admitted", "denied", "guidance-mismatch", "closed", "bad-frame",
    "gateway-connection-closed", "dispatch-refused",
    "provider-call-failed", "admitted-model-failed", "invalid-request",
    "stream-not-started", "stream-consumed", "stream-aborted-no-retry",
    "session-admitted", "child-session-admitted", "unknown-session",
    "session-expired-needs-new-admission", "subagent-limit-reached",
    "session-turn-budget-exhausted", "composition-claim-not-unique",
    "provider-receipt-unsupported", "provider-request-id-missing",
    "invocation-id-reuse-mismatch", "invocation-in-flight",
    "ckr6-not-enforcing", "task-start-required-before-edit",
    "task-id-binding-mismatch", "task-start-failed",
    "task-preflight-not-enforcing", "task-preflight-not-admitted",
    "issue-link-not-unique", "one-shot-pilot-prompt-unbound",
    "one-shot-pilot-requires-guidance",
    "task-start-receipt-unavailable",
    "selection-incoherent-with-result", "knowledge-not-needed",
    "delivery-unverified", "worker-timeout", "worker-output-not-object",
    "worker-exit-nonzero", "worker-reason-invalid", "other",
})


def _bounded_reason(value: Any) -> str:
    """A worker-supplied reason only from the finite vocabulary."""
    if type(value) is str and value in WORKER_REASONS:
        return value
    if type(value) is str and _REASON_CODE.fullmatch(value):
        return "other"
    return "worker-reason-invalid"


# Bounded reap after a kill (round-3 QA, finding M): a grandchild
# inheriting stdout keeps the pipe open after the worker dies, so an
# unbounded communicate() hangs forever. Kill the whole process
# group when the worker leads its own (the spawner must use
# start_new_session=True; the canary's plain spawner does), then
# reap with a deadline and give up on the pipes rather than hang.
_REAP_TIMEOUT = 2.0


def _kill_and_reap(proc) -> tuple[Any, Any]:
    pid = getattr(proc, "pid", None)
    killed_group = False
    if type(pid) is int and pid > 0:
        try:
            pgid = os.getpgid(pid)
        except (ProcessLookupError, PermissionError, OSError):
            pgid = None
        # Never signal our own process group: only a distinct group
        # (worker spawned with start_new_session=True) is safe.
        if pgid is not None and pgid != os.getpgrp():
            try:
                os.killpg(pgid, signal.SIGKILL)
                killed_group = True
            except (ProcessLookupError, PermissionError, OSError):
                killed_group = False
    if not killed_group:
        proc.kill()
    try:
        return proc.communicate(timeout=_REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        for stream in (getattr(proc, "stdout", None),
                       getattr(proc, "stderr", None)):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001 - giving up on the pipe
                pass
        return "", ""


def _delivery_evidence(service, *, before: int, request_comment_id: Any,
                       result: Any) -> dict[str, Any]:
    """Verified-delivery evidence from the gateway's durable audit log.

    Exactly one new ``ckr6-gateway`` record must answer this request and
    result, and its trace must show the receiving-boundary pass
    (``gateway_delivery_inputs``). Anything else -- no record, several
    records, an unverified receipt -- is named and not verified. This
    mirrors the canary's audit machinery; the worker's own claim of
    admission is never delivery evidence.
    """
    try:
        records = [r for r in _audit_records(service)[before:]
                   if type(r) is dict and r.get("kind") == "ckr6-gateway"]
    except Exception:  # noqa: BLE001 - unreadable audit log proves nothing
        return {"state": "audit-unreadable", "provider_received": False,
                "audit_records": 0}
    if len(records) != 1:
        return {"state": "audit-record-count-invalid", "provider_received": False,
                "audit_records": len(records)}
    (record,) = records
    state = gateway_delivery_state(record.get("events"))
    inputs = gateway_delivery_inputs(record.get("events"))
    bound = (
        record.get("admitted") is True
        and record.get("request_comment_id") == request_comment_id
        and record.get("result_sha256") == sha256_text(canonical_json(result))
        and bool(inputs)
        and state.get("state") == "provider-received"
    )
    claim = inputs.get("provider_claim", {}) if bound else {}
    delivery = inputs.get("provider_delivery", {}) if bound else {}
    return {
        "state": state.get("state", "invalid-trace"),
        "provider_received": bool(bound),
        "audit_records": 1,
        "guidance_identity_sha256": claim.get("guidance_identity_sha256"),
        "context_sha256": claim.get("context_sha256"),
        "provider_request_id": delivery.get("provider_request_id"),
    }


def run_startup(
    service,
    metadata: TrustedTaskMetadata,
    worker_argv: Sequence[str],
    *,
    task_prompt: str,
    spawner: Callable | None = None,
    timeout: float = 180,
) -> StartupOutcome:
    """Run one task start and, when lessons were selected, one model call.

    Every failure mode returns a ``StartupOutcome`` with a named reason
    instead of raising, so a host starting an agent always gets a bounded
    answer it can log and act on.
    """
    # Step 1: the prompt is derived before anything is dispatched, so a
    # bad prompt fails before the host posts any request comment.
    prompt_binding = task_prompt_binding(metadata, task_prompt)

    report: dict[str, Any] = {
        "task_id": metadata.task_id,
        "issue": metadata.linked_issue_numbers[0],
        "task_start": None,
        "request_comment_id": None,
        "status": None,
        "selected": [],
        "worker": None,
        "dispatched": False,
        "delivery": {"state": "not-dispatched", "provider_received": False},
        "applied_proven": False,
    }

    # Step 2: start the task. The host posts the CKR6 request and
    # consumes the verified result; we only read the observation.
    host = service.host(**({} if spawner is None else {"spawn_worker": spawner}))
    try:
        observation = host.start_task(metadata).observation
    except (TaskNotStarted, WorkerRefused) as exc:
        # A refused task start is a bounded outcome, never an escape.
        return StartupOutcome(False, _bounded_reason(str(exc)), None, report)
    report["task_start"] = observation.reason
    report["request_comment_id"] = observation.request_comment_id

    # Step 3: only a verified "sufficient" result may dispatch a worker.
    result = observation.result
    status = result.get("status") if type(result) is dict else None
    report["status"] = status
    if status == "not-needed":
        # Verified: no lesson is needed for this task. That is a clean
        # outcome, not a failure -- and no worker is spawned.
        return StartupOutcome(False, "knowledge-not-needed", None, report)
    if status != "sufficient":
        # Insufficient, manual-review, unavailable, or malformed: the
        # lesson lookup did not produce verified guidance, so nothing
        # is dispatched.
        return StartupOutcome(False, f"lesson-status-{status or 'malformed'}", None, report)

    # Step 4: the selection must be coherent with the verified result.
    try:
        selected = selection_from_verified_result(result)
    except DeliveryRefused as exc:
        report["review"] = {"reason": exc.reason}
        return StartupOutcome(False, exc.reason, None, report)
    report["selected"] = [
        {"lesson_id": item.lesson_id,
         "source_revision": item.source_revision,
         "guidance_sha256": item.guidance_sha256}
        for item in selected
    ]

    try:
        audit_before = len(_audit_records(service))
    except Exception:  # noqa: BLE001 - delivery check will fail closed
        audit_before = 0

    # Step 5: spawn the one-shot worker. The gateway composes the
    # selected guidance into the provider request behind this call.
    try:
        proc, _server = host.spawn_worker(
            metadata.task_id, list(worker_argv), prompt_binding=prompt_binding)
    except (TaskNotStarted, WorkerRefused) as exc:
        report["worker"] = {"returncode": None, "reason": _bounded_reason(str(exc))}
        return StartupOutcome(False, _bounded_reason(str(exc)), None, report)
    report["dispatched"] = True

    # Step 6: wait with a deadline. A hung worker is killed and reaped,
    # never leaked.
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = _kill_and_reap(proc)
        report["worker"] = {"returncode": proc.returncode,
                            "reason": "worker-timeout", **_stderr_evidence(err)}
        return StartupOutcome(False, "worker-timeout", None, report)

    # Step 7: read the worker's answer defensively. Only a JSON object
    # with the expected shape counts; anything else is a named refusal.
    try:
        parsed = json.loads(out)
    except (TypeError, ValueError):
        parsed = None
    if type(parsed) is not dict:
        report["worker"] = {"returncode": proc.returncode,
                            "reason": "worker-output-not-object",
                            **_stderr_evidence(err)}
        return StartupOutcome(False, "worker-output-not-object", None, report)

    # Step 8: the worker does not get to declare itself admitted. All
    # three must hold: clean exit, admitted flag, bounded reason code --
    # and the gateway audit must prove the provider received guidance.
    worker_admitted = (
        proc.returncode == 0
        and parsed.get("admitted") is True
        and parsed.get("reason") in WORKER_REASONS
    )
    reason = _bounded_reason(parsed.get("reason"))
    if proc.returncode != 0:
        reason = "worker-exit-nonzero"
    output = parsed.get("output") if type(parsed.get("output")) is str else None
    delivery = _delivery_evidence(
        service, before=audit_before,
        request_comment_id=observation.request_comment_id, result=result)
    report["delivery"] = delivery
    delivery_verified = bool(delivery["provider_received"])
    admitted = worker_admitted and delivery_verified
    if worker_admitted and not delivery_verified:
        reason = "delivery-unverified"
    report["worker"] = {
        "returncode": proc.returncode,
        "admitted": admitted,
        "reason": reason,
        **_text_evidence(output),
        **_stderr_evidence(err),
    }
    return StartupOutcome(admitted, reason, output if admitted else None,
                          report, delivery_verified=delivery_verified)


def main(argv: Sequence[str] | None = None) -> int:
    """Guarded CLI, mirroring the canary's live-run discipline.

    ``preflight`` reads local configuration only. A live run posts a real
    request comment and makes a real provider call, so it refuses unless
    ``--confirm-issue`` repeats the issue number. The model's output is
    printed for the operator who asked for it; the report line before it
    stays text-free.
    """
    parser = argparse.ArgumentParser(prog="ckr6-startup-caller")
    parser.add_argument("command", choices=("preflight", "run"))
    parser.add_argument("--task-id", default="")
    parser.add_argument("--issue", type=int, default=None)
    parser.add_argument("--confirm-issue", type=int, default=None)
    parser.add_argument("--task-reference", default="")
    parser.add_argument("--task-prompt", default="")
    parser.add_argument("--hint", action="append", default=[])
    args = parser.parse_args(argv)

    if args.command == "preflight":
        ready = preflight()
        print(json.dumps(ready, sort_keys=True))
        return 0 if ready["ready"] else 1

    ready = preflight()
    if not ready["ready"]:
        print(json.dumps({**ready, "ready": False}, sort_keys=True))
        return 1
    if args.issue is None or args.confirm_issue != args.issue:
        print(json.dumps({"ready": False, "missing": ["confirm-issue-mismatch"]}))
        return 1

    hints: dict[str, list[str]] = {}
    for item in args.hint:
        name, _sep, value = item.partition("=")
        hints.setdefault(name, []).append(value)
    try:
        metadata = build_metadata(
            task_id=args.task_id,
            linked_issue_numbers=(args.issue,),
            task_reference=args.task_reference,
            hints=hints,
        )
    except ValueError as exc:
        print(json.dumps({"ready": False, "missing": [str(exc)]}))
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        outcome = run_startup(
            build_production_ckr6_service(), metadata,
            stage_startup_worker(Path(tmp)), task_prompt=args.task_prompt)
    print(json.dumps(outcome.report, sort_keys=True))
    if outcome.output:
        print(outcome.output)
    return 0 if outcome.admitted else 2


if __name__ == "__main__":
    raise SystemExit(main())
