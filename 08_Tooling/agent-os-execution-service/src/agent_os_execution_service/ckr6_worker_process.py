"""Shared one-shot worker-process handling for the CKR6 callers.

The delivery canary and the startup caller both spawn one gateway
worker, wait with a deadline, and fold its answer into a text-free
report. This module owns the pieces that must not drift between them:
the finite worker-reason vocabulary, the bounded kill/reap on timeout,
and the digest-only stderr/output evidence. It grants no authority and
never copies worker, lesson, prompt, or model text into evidence.
"""
from __future__ import annotations

import hashlib
import json
import operator
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .ckr6_model_gateway import worker_client


def sha256_bytes(data: bytes) -> str:
    """Hex SHA-256 of the exact bytes given; no decoding, no loss."""
    return hashlib.sha256(data).hexdigest()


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


def bounded_reason(value: Any) -> str:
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
REAP_TIMEOUT = 2.0


def kill_and_reap(proc) -> tuple[Any, Any]:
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
        return proc.communicate(timeout=REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        for stream in (getattr(proc, "stdout", None),
                       getattr(proc, "stderr", None)):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001 - giving up on the pipe
                pass
        return "", ""


def stderr_evidence(err: Any) -> dict[str, Any]:
    """Text-free worker stderr evidence: size and digest only, never the text.

    The digest is over the original bytes exactly; lossy UTF-8 decoding
    would hash different bytes than the worker actually wrote.
    """
    raw = err.encode("utf-8") if type(err) is str else (err or b"")
    if not raw:
        return {}
    return {"stderr_bytes": len(raw), "stderr_sha256": sha256_bytes(raw)}


def text_evidence(text: str | None) -> dict[str, Any]:
    """Text-free evidence about model output: size and digest only."""
    if not text:
        return {"output_bytes": 0, "output_sha256": None}
    raw = text.encode("utf-8")
    return {"output_bytes": len(raw), "output_sha256": sha256_bytes(raw)}


def stage_gateway_worker(directory: Path, *, script_name: str, source: str) -> list[str]:
    """Stage a one-invoke gateway worker and return its argv.

    The worker directory holds a copy of ``worker_client`` and the
    caller's tiny script; the worker holds only the gateway RPC fd.
    """
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copy(worker_client.__file__, directory / "worker_client.py")
    script = directory / script_name
    script.write_text(source)
    return [sys.executable, "-I", str(script)]


def parse_hints(items: Iterable[str]) -> dict[str, list[str]]:
    """``FIELD=VALUE`` CLI hints grouped by field, in order given.

    Only the first ``=`` splits; an item without one is a field with an
    empty value. Field names are validated by ``TrustedTaskMetadata``.
    """
    hints: dict[str, list[str]] = {}
    for item in items:
        name, _sep, value = item.partition("=")
        hints.setdefault(name, []).append(value)
    return hints


def gateway_records_since(records: Sequence[Any], before: int) -> list[dict[str, Any]]:
    """Gateway audit records appended after the first ``before`` entries.

    ``before`` must be a real record count (``operator.index``): an
    unknown start is refused, never silently read as "from the start".
    Anything that is not a ``ckr6-gateway`` dict is ignored.
    """
    return [r for r in records[operator.index(before):]
            if type(r) is dict and r.get("kind") == "ckr6-gateway"]


def worker_reply(out: Any) -> dict[str, Any] | None:
    """The worker's stdout as a JSON object, or ``None`` for anything else."""
    try:
        parsed = json.loads(out)
    except (TypeError, ValueError):
        return None
    return parsed if type(parsed) is dict else None


def worker_claim(reply: Mapping[str, Any]) -> tuple[bool, str]:
    """``(claims_admitted, bounded_reason)`` from a worker reply.

    A worker claims admission only with ``admitted: true`` and a reason
    already in the finite vocabulary; an unknown or malformed reason is
    sanitized and never admitted. A claim is not delivery evidence.
    """
    raw_reason = reply.get("reason")
    reason = bounded_reason(raw_reason)
    return reply.get("admitted") is True and raw_reason == reason, reason


def run_gateway_worker(host, task_id: str, argv: Sequence[str], *,
                       prompt_binding: str, timeout: float,
                       refused: tuple[type[BaseException], ...]):
    """Spawn the one-shot worker and wait with a deadline.

    Returns ``(proc, out, err, failure)``. ``failure`` is ``None`` when
    the worker ran to completion; otherwise it is the text-free worker
    report for a refused spawn (``proc`` is ``None``) or a timeout (the
    worker is killed and reaped, never leaked).
    """
    try:
        proc, _server = host.spawn_worker(task_id, list(argv), prompt_binding=prompt_binding)
    except refused as exc:
        reason = bounded_reason(str(exc))
        return None, None, None, {"returncode": None, "reason": reason}
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = kill_and_reap(proc)
        return proc, out, err, {"returncode": proc.returncode, "reason": "worker-timeout",
                                **stderr_evidence(err)}
    return proc, out, err, None
