"""Bounded CKR6 delivery canary: one selected lesson, one model call, one text-free report (#4310).

This only sequences components that already exist: the production factory,
``TrustedCoderHost`` (task start, one-shot gateway RPC worker), ``ModelGateway``
with its receiving-boundary check, the durable audit log, and
``review_lesson_application``. It adds no selector, provider adapter, evidence
store or classifier, and it grants no authority.

``preflight`` reads local configuration only: no network, no spend, no secrets in
its output. ``run_canary`` posts the host's one task-start request, makes the
gateway's one provider call and reads back the audit record; pointed at the real
Anthropic endpoint that is a live, billed call, so the CLI refuses it unless
``--confirm-issue`` repeats the issue number. The report carries identities,
digests, the provider's request id and ordered event names; never lesson, prompt
or model text.

``provider_received`` here means exactly what the gateway recorded: the bytes it
transmitted carried the selected guidance and the provider acknowledged them
with its own request id. Provider-side log corroboration, the model's use of the
lesson, and independent QA are separate and are reported as not established.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import hashlib
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from . import ckr6_github_bridge as bridge
from .ckr6_application_review import gateway_audit_delivery_inputs, review_lesson_application
from .ckr6_lesson_fulfillment import LandingSubject, LookupEvidence
from .ckr6_model_gateway import supervisor, worker_client
from .ckr6_model_gateway.contract import canonical_json, sha256_text
from .ckr6_production.config import ConfigError, Ckr6Mode, ModeSwitch, load_config
from .ckr6_production.factory import build_production_ckr6_service
from .ckr6_production.host import TaskNotStarted, TrustedTaskMetadata, WorkerRefused
from .ckr_guidance_delivery import DeliveryRefused, selection_from_verified_result

ANTHROPIC_HOST = "api.anthropic.com"
_WORKER = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from worker_client import GatewayClient
    out = GatewayClient(int(os.environ["AOS_GATEWAY_FD"])).invoke()
    print(json.dumps({"admitted": out.get("admitted"), "reason": out.get("reason")}))
""")


def preflight(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Finite readiness codes for one canary. Local reads only; never prints a secret."""
    env = os.environ if env is None else env
    try:
        config = load_config(env)
    except ConfigError as exc:
        return {"ready": False, "missing": [str(exc.args[0])]}
    missing: list[str] = []
    if not config.enabled:
        missing.append("ckr6-not-enabled")
    elif config.ceiling is not Ckr6Mode.ENFORCE:
        missing.append("ceiling-not-enforce")
    else:
        try:
            if ModeSwitch(config).current() is not Ckr6Mode.ENFORCE:
                missing.append("mode-file-not-enforce")
        except ConfigError as exc:
            missing.append(str(exc.args[0]))
    provider = config.provider
    if provider is None:
        missing.append("provider-unconfigured")
    elif provider.wire != "anthropic-messages":
        missing.append("wire-not-anthropic-messages")
    isolated = supervisor.isolation_available()
    return {
        "ready": not missing, "missing": missing,
        "live_provider": provider is not None and urlsplit(provider.base_url).hostname == ANTHROPIC_HOST,
        "worker_isolation": "kernel-isolated" if isolated else "unavailable-on-this-host",
    }


def stage_worker(directory: Path) -> list[str]:
    """argv of the canary's one-invoke worker; it holds only the gateway RPC fd."""
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copy(worker_client.__file__, directory / "worker_client.py")
    script = directory / "canary_worker.py"
    script.write_text(_WORKER)
    return [sys.executable, "-I", str(script)]


def plain_worker_spawner(argv, *, pass_fds, env):
    """Credential-free subprocess for hosts without kernel isolation (reported as such).

    ``start_new_session=True`` puts the worker in its own process
    group so a timeout can kill the whole group -- a grandchild
    inheriting stdout otherwise keeps the pipe open and hangs the
    reap (round-3 QA, finding M).
    """
    assert set(env) == {"AOS_GATEWAY_FD"}
    return subprocess.Popen(argv, pass_fds=pass_fds, env={"PATH": "/usr/bin:/bin", **env},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)


def _audit_records(service) -> list[dict[str, Any]]:
    if not service.observer.wait_for_output(2):
        return []
    with open(service.config.audit_log_path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _result_comment_id(service, issue: int, request_comment_id: int, result_sha256: str) -> int | None:
    """The one producer comment answering this request whose result hashes to the audited digest."""
    found = []
    for comment in service.transport.list_issue_comments(bridge.GITHUB_REPOSITORY, issue):
        # GitHub comments are external input. An unrelated malformed entry
        # must not prevent inspecting a later matching producer result.
        if not isinstance(comment, Mapping):
            continue
        user = comment.get("user")
        if (not isinstance(user, Mapping)
                or user.get("login") != bridge.CKR6_PRODUCER_LOGIN
                or type(comment.get("id")) is not int):
            continue
        try:
            parsed = bridge.parse_ckr6_result_comment(comment.get("body"))
        except (TypeError, ValueError):
            continue
        if (parsed.get("request_comment_id") == request_comment_id
                and sha256_text(canonical_json(parsed)) == result_sha256):
            found.append(comment["id"])
    return found[0] if len(found) == 1 else None


_REASON_CODE = re.compile(r"[a-z][a-z0-9-]{0,63}")

# Finite reason vocabulary (round-3 QA): a clean slug is still a
# covert channel -- 64 chars of worker-chosen lowercase text in a
# text-free report. Only reasons the gateway/host actually produce
# pass through; an unknown clean slug collapses to "other", and a
# non-slug is "worker-reason-invalid". Kept in step with
# ckr6_startup_caller.WORKER_REASONS.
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
# group when the worker leads its own, then reap with a deadline
# and give up on the pipes rather than hang.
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


def _stderr_evidence(err: Any) -> dict[str, Any]:
    """Text-free worker stderr evidence: size and digest only, never the text.

    The digest is over the original bytes exactly; lossy UTF-8 decoding
    would hash different bytes than the worker actually wrote.
    """
    raw = err.encode("utf-8") if type(err) is str else (err or b"")
    if not raw:
        return {}
    return {"stderr_bytes": len(raw), "stderr_sha256": hashlib.sha256(raw).hexdigest()}


def run_canary(service, metadata: TrustedTaskMetadata, subject: LandingSubject, worker_argv: Sequence[str], *,
               spawner: Callable | None = None, prompt_binding: str = "Write the patch now.",
               timeout: float = 180) -> dict[str, Any]:
    """Run one task start + one gateway call and review the durable audit record."""
    host = service.host(**({} if spawner is None else {"spawn_worker": spawner}))
    observation = host.start_task(metadata).observation
    report: dict[str, Any] = {
        "task_start": observation.reason, "request_comment_id": observation.request_comment_id,
        "selected": [], "worker": None, "events": [], "gateway": {}, "review": None,
        "provider_received": False, "applied_proven": False, "independent_qa": "not-verified",
        "provider_log_corroboration": "not-checked",
    }
    result = observation.result
    if type(result) is not dict or result.get("status") != "sufficient":
        return report
    try:
        selected = selection_from_verified_result(result)
    except DeliveryRefused as exc:
        # A sufficient-but-incoherent selection is a bounded refusal report,
        # never a crash and never a worker dispatch.
        report["review"] = {"reason": exc.reason}
        return report
    report["selected"] = [{"lesson_id": s.lesson_id, "source_revision": s.source_revision,
                           "guidance_sha256": s.guidance_sha256} for s in selected]
    before = len(_audit_records(service))
    try:
        proc, _server = host.spawn_worker(metadata.task_id, list(worker_argv), prompt_binding=prompt_binding)
    except (TaskNotStarted, WorkerRefused) as exc:
        report["worker"] = {"returncode": None, "reason": _bounded_reason(str(exc))}
        return report
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = _kill_and_reap(proc)
        report["worker"] = {"returncode": proc.returncode, "reason": "worker-timeout",
                            **_stderr_evidence(err)}
        return report
    try:
        parsed = json.loads(out)
    except (TypeError, ValueError):
        parsed = None
    if type(parsed) is dict:
        # Allowlist only: arbitrary worker stdout fields (e.g. model text
        # under a custom key) must never enter the text-free report.
        report["worker"] = {
            "returncode": proc.returncode,
            # An unknown reason vocabulary cannot declare admission.
            "admitted": (parsed.get("admitted") is True
                         and parsed.get("reason") in WORKER_REASONS),
            "reason": _bounded_reason(parsed.get("reason")),
        }
    else:
        report["worker"] = {"returncode": proc.returncode, "reason": "worker-output-not-object"}
    report["worker"].update(_stderr_evidence(err))
    # The audit log is append-only: the one-shot worker's call is the one gateway record added since `before`.
    records = [r for r in _audit_records(service)[before:] if r.get("kind") == "ckr6-gateway"]
    if len(records) != 1:
        report["gateway"] = {"audit_records": len(records)}
        return report
    (record,) = records
    if record.get("admitted") is not True:
        report["gateway"] = {"admitted": False, "reason": record.get("reason")}
        report["events"] = [e.get("event") for e in record.get("events", ())]
        return report
    report["events"] = [e.get("event") for e in record.get("events", ())]
    report["gateway"] = {"admitted": record.get("admitted"), "reason": record.get("reason")}
    comment_id = _result_comment_id(service, metadata.linked_issue_numbers[0], observation.request_comment_id,
                                    record.get("result_sha256"))
    if comment_id is None:
        report["review"] = {"reason": "result-comment-unlocated"}
        return report
    lookup = LookupEvidence(subject, observation.request_comment_id, sha256_text(canonical_json(result)), selected)
    inputs = gateway_audit_delivery_inputs(record, lookup)
    review = review_lesson_application(lookup=lookup, result=result, result_comment_id=comment_id, **inputs)
    steps = dict(review.steps)
    delivery = inputs.get("provider_delivery", {})
    report["gateway"].update({
        "context_sha256": inputs.get("provider_claim", {}).get("context_sha256"),
        "guidance_identity_sha256": inputs.get("provider_claim", {}).get("guidance_identity_sha256"),
        "request_body_sha256": delivery.get("body_sha256"),
        "provider_request_id": delivery.get("provider_request_id"),
    })
    report["review"] = review.as_dict()
    report["provider_received"] = bool(steps.get("provider_received"))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preflight", action="store_true", help="local readiness check only; no network, no spend")
    parser.add_argument("--run", action="store_true", help="LIVE: one task-start request and one provider call")
    parser.add_argument("--issue", type=int)
    parser.add_argument("--confirm-issue", type=int, help="must repeat --issue to authorize the live run")
    parser.add_argument("--pr", type=int)
    parser.add_argument("--head", help="exact 40-hex head of the canary Draft PR")
    parser.add_argument("--task-id", default="ckr6-delivery-canary")
    parser.add_argument("--task-reference", default="")
    parser.add_argument("--hint", action="append", default=[], metavar="FIELD=VALUE")
    parser.add_argument("--worker", choices=("isolated", "plain"), default="isolated")
    args = parser.parse_args(argv)
    ready = preflight()
    if args.preflight or not args.run:
        print(json.dumps(ready, sort_keys=True))
        return 0 if ready["ready"] else 1
    if not ready["ready"]:
        print(json.dumps(ready, sort_keys=True))
        return 1
    if args.worker == "isolated" and ready["worker_isolation"] != "kernel-isolated":
        print(json.dumps({**ready, "ready": False, "missing": ["worker-isolation-unavailable"]}, sort_keys=True))
        return 1
    if (args.issue is None or args.confirm_issue != args.issue or args.pr is None or not args.head
            or not args.task_reference.strip()):
        print(json.dumps({"ready": False, "missing": ["live-run-arguments-incomplete"]}))
        return 1
    hints: dict[str, list[str]] = {}
    for item in args.hint:
        name, _sep, value = item.partition("=")
        hints.setdefault(name, []).append(value)
    metadata = TrustedTaskMetadata(args.task_id, bridge.GITHUB_REPOSITORY, (args.issue,), args.task_reference,
                                   {k: tuple(v) for k, v in hints.items()})
    subject = LandingSubject(bridge.GITHUB_REPOSITORY, (args.issue,), args.pr, args.head, args.task_id)
    with tempfile.TemporaryDirectory() as tmp:
        report = run_canary(build_production_ckr6_service(), metadata, subject, stage_worker(Path(tmp)),
                            spawner=plain_worker_spawner if args.worker == "plain" else None)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["provider_received"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
