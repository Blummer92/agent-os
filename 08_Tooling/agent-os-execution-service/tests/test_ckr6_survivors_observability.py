"""Survivor remediation for production observability (``ckr6_production.observability``).

Each test names the surviving broad mutants (``Bxxx``) it is designed to observe. The module's contract is
that only finite codes, allow-listed event names, SHA-256 digests and bounded integers are ever exported, so
the negative cases feed credential-shaped values and assert that they never reach metrics, logs or the audit
trail. Every negative case has a positive control showing the legitimate value is still exported.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone

from agent_os_execution_service.ckr6_production.observability import (
    AlertEvaluator, AuditLog, Ckr6Observer, LATENCY_BUCKETS_MS, Metrics, finite_code, opaque_id, sanitize_event,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
SECRET = "Bearer ghs_SECRET token"  # not a finite code: uppercase and spaces
DIGEST = "ab" * 32


def _observer(tmp_path, log=None):
    audit = AuditLog(str(tmp_path / "audit" / "audit.jsonl"))
    observer = Ckr6Observer(metrics=Metrics(), audit=audit, alerts=AlertEvaluator(clock=lambda: NOW), log=log,
                            clock=lambda: NOW)
    return observer, tmp_path / "audit" / "audit.jsonl"


def _records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# --------------------------------------------------------------- finite codes (B091, B101)
def test_finite_codes_pass_and_everything_else_is_redacted():  # B091
    for code in ("result-consumed", "a:b_c-d", "x", "0" * 96):
        assert finite_code(code) == code
    for value in (SECRET, "", "UPPER", "has space", "a" * 97, "-leading-dash", 123, None, b"bytes", ["x"], True):
        assert finite_code(value) == "redacted", value


def test_a_credential_shaped_reason_never_reaches_metrics_logs_or_the_audit_trail(tmp_path):  # B091
    lines: list[str] = []
    observer, audit_path = _observer(tmp_path, log=lines.append)
    observer.gateway_outcome(entry="gateway", admitted=False, reason=SECRET, events=[])
    observer.gateway_outcome(entry="gateway", admitted=False, reason="stale-binding", events=[])
    assert observer.observer_errors == 0
    blob = json.dumps(observer.metrics.snapshot()) + audit_path.read_text() + "".join(lines)
    assert "ghs_SECRET" not in blob and "Bearer" not in blob
    assert observer.metrics.get("ckr6_gateway_denied_total", "redacted") == 1
    assert observer.metrics.get("ckr6_gateway_denied_total", "stale-binding") == 1  # control
    assert [r["reason"] for r in _records(audit_path)] == ["redacted", "stale-binding"]


def test_event_code_fields_are_redacted_unless_they_are_finite_codes():  # B101
    event = {"event": "request-posted", "reason": SECRET, "status": 404, "scope": None, "kind": "x y",
             "source": "ok-code", "selection_provenance": ["list"]}
    assert sanitize_event(event) == {"event": "request-posted", "reason": "redacted", "status": "redacted",
                                     "scope": "redacted", "kind": "redacted", "source": "ok-code",
                                     "selection_provenance": "redacted"}


# ------------------------------------------------------------ bounded integers (B092)
def test_event_integer_fields_are_bounded_non_negative_exact_ints():  # B092
    top = 2**63 - 1
    kept = {"event": "request-posted", "comment_id": 0, "request_comment_id": top, "seq": 7}
    assert sanitize_event(kept) == kept
    for bad in (-1, top + 1, 10**30, True, False, 1.0, "5", None, [5]):
        assert "comment_id" not in sanitize_event({"event": "request-posted", "comment_id": bad}), bad


def test_audit_request_comment_id_is_null_unless_a_bounded_int(tmp_path):  # B092
    observer, audit_path = _observer(tmp_path)
    for value in (-1, 2**63, True, 5):
        observer.gateway_outcome(entry="gateway", admitted=True, reason="admitted", events=[],
                                 request_comment_id=value)
    assert [r["request_comment_id"] for r in _records(audit_path)] == [None, None, None, 5]


# ------------------------------------------------------------- opaque identifiers (B093)
def test_opaque_ids_are_sixteen_hex_digits_of_the_sha256_and_never_the_raw_id():  # B093
    assert opaque_id("task-1") == hashlib.sha256(b"task-1").hexdigest()[:16]
    assert re.fullmatch(r"[0-9a-f]{16}", opaque_id("task-1")) and opaque_id("task-1") != opaque_id("task-2")
    assert opaque_id("") is None and opaque_id(5) is None and opaque_id(None) is None


def test_audit_correlation_ids_are_the_sixteen_digit_opaque_form(tmp_path):  # B093
    observer, audit_path = _observer(tmp_path)
    observer.gateway_outcome(entry="gateway", admitted=True, reason="admitted", events=[],
                             invocation_id="inv-secret-1", attempt_id="attempt-secret-1")
    record, = _records(audit_path)
    assert record["invocation"] == hashlib.sha256(b"inv-secret-1").hexdigest()[:16]
    assert record["attempt"] == hashlib.sha256(b"attempt-secret-1").hexdigest()[:16]
    assert "inv-secret-1" not in audit_path.read_text()


# ------------------------------------------------------------------- metrics (B094, B095)
def test_counters_are_monotonic_and_a_negative_increment_is_ignored():  # B094
    metrics = Metrics()
    metrics.inc("ckr6_x_total", by=-5)
    assert metrics.get("ckr6_x_total") == 0
    metrics.inc("ckr6_x_total", by=3)
    metrics.inc("ckr6_x_total", by=-2)
    assert metrics.get("ckr6_x_total") == 3
    metrics.inc("ckr6_x_total", "label-a")
    assert metrics.snapshot()["counters"] == {"ckr6_x_total": 3, "ckr6_x_total{label-a}": 1}


def test_a_latency_beyond_the_last_edge_lands_in_the_overflow_bucket():  # B095
    metrics = Metrics()
    metrics.observe_ms("ckr6_lat", 10.0)
    try:
        metrics.observe_ms("ckr6_lat", 10**9)
        error = None
    except Exception as exc:  # noqa: BLE001 - asserted below
        error = exc
    assert error is None
    buckets = metrics.snapshot()["latency_ms_buckets"]["ckr6_lat"]
    assert len(buckets) == len(LATENCY_BUCKETS_MS) + 1
    assert buckets[0] == 1 and buckets[-1] == 1 and sum(buckets) == 2


def test_an_overlong_task_start_is_counted_not_swallowed_as_an_observer_error(tmp_path):  # B095
    observer, audit_path = _observer(tmp_path)
    observer.task_start(task_id="t-1", reason="result-consumed", request_comment_id=1, polls=1,
                        journal_state="done", latency_ms=10**9, mode="enforce")
    assert observer.observer_errors == 0
    assert observer.metrics.snapshot()["latency_ms_buckets"]["ckr6_task_start_latency"][-1] == 1
    assert len(_records(audit_path)) == 1


# --------------------------------------------------------------------- alerts (B096)
def test_alert_rules_ignore_reasons_they_do_not_name():  # B096
    alerts = AlertEvaluator(clock=lambda: NOW)
    alerts.record("result-consumed", denied=False)
    alerts.record("admitted", denied=False)
    assert alerts.firing == set()  # thresholds of 1 would fire immediately if unrelated reasons were counted


def test_alert_rules_fire_on_the_reasons_they_name_and_on_denial_volume():  # B096 controls
    alerts = AlertEvaluator(clock=lambda: NOW)
    alerts.record("result-reread-mismatch", denied=True)
    assert alerts.firing == {"ckr6-reread-mismatch"}
    spike = AlertEvaluator(clock=lambda: NOW)
    for _ in range(19):
        spike.record("some-denial", denied=True)
    assert spike.firing == set()
    spike.record("some-denial", denied=True)
    assert spike.firing == {"ckr6-denied-spike"}
    quiet = AlertEvaluator(clock=lambda: NOW)
    for _ in range(40):
        quiet.record("some-denial", denied=False)  # not denials: never counted towards the denied spike
    assert quiet.firing == set()


# ------------------------------------------------------------------ audit trail (B098)
def test_every_audit_record_is_fsynced_on_the_audit_file(tmp_path, monkeypatch):  # B098
    path = tmp_path / "audit" / "audit.jsonl"
    audit = AuditLog(str(path))
    synced: list[int] = []
    real_fsync = os.fsync

    def spy_fsync(fd):
        synced.append(os.fstat(fd).st_ino)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    audit.write({"kind": "one"})
    audit.write({"kind": "two"})
    assert synced == [os.stat(path).st_ino] * 2  # once per record, on the audit file itself
    assert [r["kind"] for r in _records(path)] == ["one", "two"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ------------------------------------------------- allow-listed names and digests (B099, B100)
def test_only_allow_listed_event_names_are_kept():  # B099
    assert sanitize_event({"event": "totally-unknown-event", "reason": "x"}) is None
    assert sanitize_event({"event": "", "reason": "x"}) is None
    assert sanitize_event({"event": "receipt-issued", "reason": "x"}) == {"event": "receipt-issued", "reason": "x"}


def test_unlisted_events_never_reach_the_audit_trail_or_counters(tmp_path):  # B099
    observer, audit_path = _observer(tmp_path)
    observer.gateway_outcome(entry="gateway", admitted=True, reason="admitted",
                             events=[{"event": "leaked-prompt-text", "reason": "x"}, {"event": "receipt-issued"}])
    record, = _records(audit_path)
    assert [e["event"] for e in record["events"]] == ["receipt-issued"]
    assert "leaked-prompt-text" not in audit_path.read_text()
    assert observer.metrics.get("ckr6_receipts_issued_total") == 1


def test_hash_fields_must_be_exact_lowercase_sha256_hex():  # B100
    kept = {"event": "result-selected", "result_sha256": DIGEST, "body_sha256": DIGEST, "context_sha256": DIGEST}
    assert sanitize_event(kept) == kept
    for bad in ("not-a-digest SECRET", DIGEST.upper(), DIGEST[:-1], DIGEST + "a", "", 5, None):
        assert "result_sha256" not in sanitize_event({"event": "result-selected", "result_sha256": bad}), bad


def test_the_audit_result_digest_is_null_unless_it_is_sha256_hex(tmp_path):  # adjacent check in gateway_outcome; no survivor maps here
    observer, audit_path = _observer(tmp_path)
    for value in (DIGEST, "ghs_SECRET-not-a-digest"):
        observer.gateway_outcome(entry="gateway", admitted=True, reason="admitted", events=[], result_sha256=value)
    assert [r["result_sha256"] for r in _records(audit_path)] == [DIGEST, None]
    assert "ghs_SECRET" not in audit_path.read_text()
