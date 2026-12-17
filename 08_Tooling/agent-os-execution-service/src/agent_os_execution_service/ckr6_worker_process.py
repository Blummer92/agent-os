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
import os
import re
import signal
import subprocess
from typing import Any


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
