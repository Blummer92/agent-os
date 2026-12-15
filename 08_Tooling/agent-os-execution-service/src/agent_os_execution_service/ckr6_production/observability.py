"""Production observability for CKR6: metrics, structured logs, alerts, audit trail.

Non-influence invariant: every function here runs AFTER the decision it
describes, receives copies of finite fields only, and swallows its own
failures (counted in ``observer_errors``). Nothing here can admit, deny,
retry, or delay a call. Diagnostics never admit a blocked mutation.

Only finite reason codes, allow-listed event names, SHA-256 digests, and
bounded integers are emitted. Prompts, lesson text, comment bodies, cursors,
provider output, exception text, and credentials are never accepted: values
that do not match the allow-list are replaced by ``"redacted"``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

from ..ckr6_model_gateway.provider import PROVIDER_REQUEST_ID
from .config import _is_private_directory

_REASON = re.compile(r"[a-z0-9][a-z0-9:_\-]{0,95}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
AUDIT_EVENTS = frozenset({
    "materiality-classified", "request-prepared", "request-posted", "staged-request-reused",
    "request-readback-verified", "result-selected", "result-reread-verified",
    "nonmaterial-classification-verified", "canonical-unavailability-verified",
    "failed-attempt-record-verified", "repository-r07-boundary-admitted", "advisory-guidance-composed",
    "receipt-issued", "receipt-consumed", "model-call-started", "model-call-completed", "model-call-failed",
    "model-stream-started", "model-stream-completed", "model-stream-cancelled",
    "model-stream-failed-after-partial", "session-opened", "child-session-opened", "launch-started",
    "launch-failed", "boundary-stopped", "provider-guidance-received", "provider-guidance-unverified",
})
_SAFE_INT_FIELDS = frozenset({"comment_id", "request_comment_id", "lesson_count", "chunks_delivered",
                              "turns", "depth", "seq"})
_SAFE_HASH_FIELDS = frozenset({"result_sha256", "body_sha256", "context_sha256", "guidance_identity_sha256"})
_SAFE_CODE_FIELDS = frozenset({"reason", "status", "scope", "kind", "source", "selection_provenance",
                               "classification"})
_MAX_INT = 2**63 - 1
LATENCY_BUCKETS_MS = (50, 100, 250, 500, 1000, 5000, 30_000, 120_000, 400_000)


def finite_code(value: object) -> str:
    return value if type(value) is str and _REASON.fullmatch(value) else "redacted"


def _bounded_int(value: object) -> int | None:
    return value if type(value) is int and not isinstance(value, bool) and 0 <= value <= _MAX_INT else None


def opaque_id(value: object) -> str | None:
    """Correlate caller-chosen identifiers without exporting their text."""
    if type(value) is not str or not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


class Metrics:
    """Thread-safe counters and latency histograms keyed by finite labels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[tuple[str, str], int] = {}
        self.histograms: dict[str, list[int]] = {}

    def inc(self, name: str, label: str = "", by: int = 1) -> None:
        key = (finite_code(name), finite_code(label) if label else "")
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + max(0, int(by))

    def observe_ms(self, name: str, value_ms: float) -> None:
        bucket = next((i for i, edge in enumerate(LATENCY_BUCKETS_MS) if value_ms <= edge), len(LATENCY_BUCKETS_MS))
        with self._lock:
            hist = self.histograms.setdefault(finite_code(name), [0] * (len(LATENCY_BUCKETS_MS) + 1))
            hist[bucket] += 1

    def get(self, name: str, label: str = "") -> int:
        with self._lock:
            return self.counters.get((name, label), 0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": {f"{n}{{{l}}}" if l else n: v for (n, l), v in sorted(self.counters.items())},
                "latency_ms_buckets": {"edges": list(LATENCY_BUCKETS_MS), **{k: list(v) for k, v in self.histograms.items()}},
            }


@dataclass(frozen=True, slots=True)
class AlertRule:
    name: str
    reasons: frozenset[str]
    threshold: int
    window_seconds: int


DEFAULT_ALERT_RULES = (
    AlertRule("ckr6-denied-spike", frozenset({"*denied*"}), threshold=20, window_seconds=600),
    AlertRule("ckr6-timeout-spike", frozenset({"bounded-wait-expired", "result-timeout", "deadline-expired-before-admission"}),
              threshold=5, window_seconds=900),
    AlertRule("ckr6-reread-mismatch", frozenset({"result-reread-mismatch", "request-readback-inconsistent"}),
              threshold=1, window_seconds=3600),
    AlertRule("ckr6-stale-binding", frozenset({"stale-binding", "stale-lesson-revision", "guidance-stale-lesson-revision",
                                               "guidance-digest-mismatch"}), threshold=1, window_seconds=3600),
)


class AlertEvaluator:
    """Sliding-window alert rules over finite denial reasons. Advisory only."""

    def __init__(self, rules: Iterable[AlertRule] = DEFAULT_ALERT_RULES,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._rules = tuple(rules)
        self._clock = clock
        self._lock = threading.Lock()
        self._events: dict[str, deque[datetime]] = {rule.name: deque() for rule in self._rules}

    def _active_window(self, rule: AlertRule, now: datetime) -> deque[datetime]:
        window = self._events[rule.name]
        floor = now - timedelta(seconds=rule.window_seconds)
        while window and window[0] < floor:
            window.popleft()
        return window

    @property
    def firing(self) -> set[str]:
        with self._lock:
            now = self._clock()
            return {rule.name for rule in self._rules if len(self._active_window(rule, now)) >= rule.threshold}

    def record(self, reason: str, *, denied: bool) -> None:
        with self._lock:
            now = self._clock()
            for rule in self._rules:
                if (denied and "*denied*" in rule.reasons) or reason in rule.reasons:
                    self._active_window(rule, now).append(now)


class AuditLog:
    """Append-only JSON-lines audit trail with fsync per record (0600)."""

    @staticmethod
    def _verify_fd(fd: int) -> None:
        """Reject replaced, hard-linked, or insufficiently private audit files."""
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError("audit-file-untrusted")

    def __init__(self, path: str) -> None:
        self._path = path
        self._directory = os.path.dirname(path)
        self._lock = threading.Lock()
        os.makedirs(self._directory, mode=0o700, exist_ok=True)
        self._verify_directory()
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            self._verify_fd(fd)
        finally:
            os.close(fd)

    def _verify_directory(self) -> None:
        if not _is_private_directory(self._directory):
            raise PermissionError("audit-directory-untrusted")

    def write(self, record: Mapping[str, Any]) -> None:
        line = (json.dumps(dict(record), sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
        with self._lock:
            self._verify_directory()
            fd = os.open(self._path, os.O_WRONLY | os.O_NONBLOCK | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                self._verify_fd(fd)
                remaining = memoryview(line)
                while remaining:
                    written = os.write(fd, remaining)
                    if written <= 0:
                        raise OSError("audit-write-incomplete")
                    remaining = remaining[written:]
                os.fsync(fd)
            finally:
                os.close(fd)


def sanitize_event(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """Keep only allow-listed event names and finite field values."""
    name = event.get("event")
    if name not in AUDIT_EVENTS:
        return None
    out: dict[str, Any] = {"event": name}
    for key, value in event.items():
        if key in _SAFE_INT_FIELDS and _bounded_int(value) is not None:
            out[key] = value
        elif key in _SAFE_HASH_FIELDS and type(value) is str and _HEX64.fullmatch(value):
            out[key] = value
        elif key in _SAFE_CODE_FIELDS:
            out[key] = finite_code(value)
        elif (key == "provider_request_id" and type(value) is str
              and PROVIDER_REQUEST_ID.fullmatch(value)):
            out[key] = value
        elif key in ("expected_material",) and type(value) is bool:
            out[key] = value
    return out


class Ckr6Observer:
    """Count decisions inline; deliver sanitized records on one bounded writer."""

    _MAX_PENDING = 64

    def __init__(self, *, metrics: Metrics, audit: AuditLog | None, alerts: AlertEvaluator,
                 log: Callable[[str], None] | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.metrics = metrics
        self.audit = audit
        self.alerts = alerts
        self._log = log
        self._clock = clock
        self.observer_errors = 0
        self._output_ready = threading.Condition()
        self._pending: deque[Callable[[], None]] = deque()
        self._writer_active = False

    def defer_output(self, job: Callable[[], None]) -> bool:
        """Queue best-effort output without waiting for a sink."""
        with self._output_ready:
            if len(self._pending) >= self._MAX_PENDING:
                self.metrics.inc("ckr6_observer_dropped_total")
                return False
            if not self._writer_active:
                self._writer_active = True
                try:
                    threading.Thread(target=self._write_pending, daemon=True, name="ckr6-observer").start()
                except RuntimeError:
                    self._writer_active = False
                    self.observer_errors += 1
                    return False
            self._pending.append(job)
            self._output_ready.notify()
            return True

    def _write_pending(self) -> None:
        while True:
            with self._output_ready:
                if not self._output_ready.wait_for(lambda: self._pending, timeout=1.0):
                    self._writer_active = False
                    return
                job = self._pending.popleft()
            self._safe(job)

    def wait_for_output(self, timeout: float) -> bool:
        """Bounded drain for diagnostics and tests, never on a response path."""
        done = threading.Event()
        return self.defer_output(done.set) and done.wait(timeout)

    def _safe(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 - observability can never change an outcome
            self.observer_errors += 1

    def _emit(self, record: dict[str, Any]) -> None:
        if self.audit is None and self._log is None:
            return
        record = {"ts": self._clock().isoformat(), **record}

        def write() -> None:
            if self.audit is not None:
                self._safe(lambda: self.audit.write(record))
            if self._log is not None:
                self._log(json.dumps(record, sort_keys=True, separators=(",", ":")))

        self.defer_output(write)

    def gateway_outcome(self, *, entry: str, admitted: bool, reason: str, events: Iterable[Mapping[str, Any]],
                        invocation_id: str | None = None, attempt_id: str | None = None,
                        request_comment_id: int | None = None, result_sha256: str | None = None,
                        latency_ms: float | None = None) -> None:
        def run() -> None:
            code = finite_code(reason)
            m = self.metrics
            m.inc("ckr6_gateway_admitted_total" if admitted else "ckr6_gateway_denied_total", code)
            clean = [e for e in (sanitize_event(e) for e in events) if e is not None]
            for e in clean:
                if e["event"] == "receipt-issued":
                    m.inc("ckr6_receipts_issued_total")
                elif e["event"] == "receipt-consumed":
                    m.inc("ckr6_receipts_consumed_total")
                elif e["event"] in ("model-call-started", "model-stream-started"):
                    m.inc("ckr6_backend_calls_total")
                elif e["event"] == "request-posted":
                    m.inc("ckr6_github_posts_total")
                elif e["event"] == "provider-guidance-received":
                    m.inc("ckr6_provider_guidance_received_total")
                elif e["event"] == "provider-guidance-unverified":
                    m.inc("ckr6_provider_guidance_unverified_total", finite_code(e.get("reason")))
            if latency_ms is not None:
                m.observe_ms("ckr6_gateway_latency", latency_ms)
            self.alerts.record(code, denied=not admitted)
            self._emit({
                "kind": "ckr6-gateway", "entry": finite_code(entry), "admitted": bool(admitted), "reason": code,
                "invocation": opaque_id(invocation_id), "attempt": opaque_id(attempt_id),
                "request_comment_id": _bounded_int(request_comment_id),
                "result_sha256": result_sha256 if type(result_sha256) is str and _HEX64.fullmatch(result_sha256) else None,
                "events": clean,
            })
        self._safe(run)

    def task_start(self, *, task_id: str, reason: str, request_comment_id: int | None, polls: int,
                   journal_state: str, latency_ms: float, mode: str) -> None:
        def run() -> None:
            code = finite_code(reason)
            self.metrics.inc("ckr6_task_start_total", code)
            self.metrics.inc("ckr6_task_start_polls_total", by=max(0, min(int(polls), 1000)))
            self.metrics.observe_ms("ckr6_task_start_latency", latency_ms)
            self.alerts.record(code, denied=code not in ("result-consumed", "disabled"))
            self._emit({"kind": "ckr6-task-start", "task": opaque_id(task_id), "reason": code, "mode": finite_code(mode),
                        "request_comment_id": _bounded_int(request_comment_id), "polls": max(0, min(int(polls), 1000)),
                        "journal_state": finite_code(journal_state)})
        self._safe(run)
