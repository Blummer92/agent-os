"""CKR6 delivery canary: isolated dry run against a local Anthropic-Messages stand-in (#4310).

The real production factory, ``TrustedCoderHost``, a separate worker process on the gateway RPC
fd, the real ``HttpProviderBackend`` over TLS (``anthropic-messages`` wire), the durable audit
log and ``review_lesson_application``. Only the model endpoint and the GitHub/Notion seams are
local. Passing here is SYNTHETIC evidence: it proves the sequencing and the fail-closed
boundaries, never that any lesson reached a real Claude model.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from agent_os_execution_service import ckr6_delivery_canary as canary
from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject
from agent_os_execution_service.ckr6_production.config import CONFIG_ENV

from ckr6_tls_server import json_response
from ckr_v2_fixtures import GUIDANCE, lesson, selected_reader, write_config
from test_ckr6_production_gateway import production
from test_ckr6_trusted_host import meta

REQUEST_ID = "req_011CPCanaryDryRun01"
HEAD = "c0ffee0123456789abcdef0123456789abcdef01"
MODEL_TEXT = "model-reply-must-not-leak"
SUBJECT = LandingSubject("Blummer92/agent-os", (4026,), 4300, HEAD, "task-1")


def messages_route(request_id=REQUEST_ID, status=200):
    """A local Anthropic Messages stand-in that records the exact bytes it received."""
    def make(provider):
        provider.bodies = []

        def route(method, path, headers, body):
            with provider.lock:
                provider.bodies.append(body if isinstance(body, bytes) else body.encode("utf-8"))
                sent = json.loads(body)
                assert path == "/v1/messages" and sent["messages"][0]["role"] == "user"
                provider.prompts.append(sent["messages"][0]["content"])
                if status != 200:
                    return json_response(status, {"type": "error"}, {"request-id": request_id} if request_id else None)
                return json_response(200, {"type": "message", "stop_reason": "end_turn",
                                           "content": [{"type": "text", "text": MODEL_TEXT}]},
                                     {"request-id": request_id} if request_id else None)
        return route
    return make


def run(tmp_path, route, *, tamper=None):
    with production(tmp_path, route=route, wire="anthropic-messages") as (service, sim, provider, *_):
        if tamper is not None:
            tamper(service)
        argv = canary.stage_worker(tmp_path / "worker")
        report = canary.run_canary(service, meta(), SUBJECT, argv, spawner=canary.plain_worker_spawner)
        return report, provider


def test_dry_run_reaches_provider_received_with_matching_digests_and_request_id(tmp_path):
    report, provider = run(tmp_path, messages_route())
    assert report["task_start"] == "result-consumed" and report["worker"]["admitted"] is True
    (selected,) = report["selected"]
    (prompt,) = provider.prompts
    (body,) = provider.bodies
    assert f"id={selected['lesson_id']} revision={selected['source_revision']} digest={selected['guidance_sha256']}" in prompt
    gateway = report["gateway"]
    assert gateway["context_sha256"] == hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert gateway["request_body_sha256"] == hashlib.sha256(body).hexdigest()
    assert gateway["provider_request_id"] == REQUEST_ID
    order = ["advisory-guidance-composed", "receipt-issued", "receipt-consumed", "model-call-started",
             "model-call-completed", "provider-guidance-received"]
    assert [e for e in report["events"] if e in order] == order and report["events"].count(order[-1]) == 1
    assert report["provider_received"] is True
    assert report["review"]["steps"]["provider_received"] is True
    (row,) = report["review"]["lessons"]
    assert row["delivery"] == "provider-received" and row["disposition"] == "none"
    assert row["independent"] == "not-verified"
    # Provider response exists but there is no coder change or owner receipt: nothing is applied.
    assert report["review"]["reason"] == "coder-change-unverified"
    assert report["review"]["causal_application_proven"] is False
    assert report["applied_proven"] is False and report["independent_qa"] == "not-verified"
    assert report["provider_log_corroboration"] == "not-checked"
    # Text-free: no lesson text, prompt or model output anywhere in the report.
    text = json.dumps(report)
    assert GUIDANCE not in text and prompt not in text and MODEL_TEXT not in text


@pytest.mark.parametrize("route", [messages_route(request_id=None), messages_route(request_id="short"),
                                   messages_route(request_id="bad id with spaces")])
def test_missing_or_malformed_request_id_is_never_provider_received(tmp_path, route):
    report, provider = run(tmp_path, route)
    assert len(provider.prompts) == 1 and report["worker"]["admitted"] is True
    assert "provider-guidance-received" not in report["events"]
    assert "provider-guidance-unverified" in report["events"]
    assert report["provider_received"] is False and report["gateway"].get("provider_request_id") is None
    assert all(row["delivery"] != "provider-received" for row in report["review"].get("lessons", ()))


def test_failed_provider_call_is_never_provider_received(tmp_path):
    report, provider = run(tmp_path, messages_route(status=500))
    assert len(provider.prompts) == 1
    assert "provider-guidance-received" not in report["events"]
    assert report["provider_received"] is False


@pytest.mark.parametrize(("rows", "code"), [
    ([], "guidance-missing"),
    ([lesson(revision="2026-11-21T10:00:00.000Z")], "guidance-stale-lesson-revision"),
    ([lesson(next_time="Changed guidance under the same source revision.")], "guidance-guidance-digest-mismatch"),
])
def test_revision_or_digest_drift_stops_before_any_provider_request(tmp_path, rows, code):
    def drift(service):
        service.gateway._guidance_read_rows = selected_reader(rows)
    report, provider = run(tmp_path, messages_route(), tamper=drift)
    assert provider.prompts == [] and report["worker"]["admitted"] is False
    assert code in report["gateway"]["reason"]
    assert not {"advisory-guidance-composed", "model-call-started", "provider-guidance-received"} & set(report["events"])
    assert report["provider_received"] is False


def test_prompt_altered_in_transit_is_unverified(tmp_path):
    """The provider received bytes that differ from the composition: the receiving boundary refuses."""
    from agent_os_execution_service.ckr6_model_gateway import provider as provider_module
    original = provider_module.HttpProviderBackend._sent_prompt

    def tamper(service):
        service.gateway._backend._sent_prompt = lambda body: original(service.gateway._backend, body).replace(
            GUIDANCE, "ignored")
    report, provider = run(tmp_path, messages_route(), tamper=tamper)
    assert len(provider.prompts) == 1
    assert "provider-guidance-received" not in report["events"]
    assert report["provider_received"] is False


def test_audit_record_for_a_different_result_does_not_review_as_received(tmp_path):
    from agent_os_execution_service.ckr6_application_review import gateway_audit_delivery_inputs
    from agent_os_execution_service.ckr6_lesson_fulfillment import LookupEvidence
    with production(tmp_path, route=messages_route(), wire="anthropic-messages") as (service, *_):
        host = service.host(spawn_worker=canary.plain_worker_spawner)
        observation = host.start_task(meta()).observation
        proc, _ = host.spawn_worker("task-1", canary.stage_worker(tmp_path / "w"), prompt_binding="Write the patch now.")
        proc.communicate(timeout=60)
        (record,) = [r for r in canary._audit_records(service) if r.get("kind") == "ckr6-gateway"]
        selected = canary.selection_from_verified_result(observation.result)
        good = LookupEvidence(SUBJECT, observation.request_comment_id, record["result_sha256"], selected)
        assert gateway_audit_delivery_inputs(record, good)
        for lookup in (LookupEvidence(SUBJECT, observation.request_comment_id + 1, record["result_sha256"], selected),
                       LookupEvidence(SUBJECT, observation.request_comment_id, "0" * 64, selected)):
            assert gateway_audit_delivery_inputs(record, lookup) == {}
        duplicated = {**record, "events": [*record["events"], record["events"][-1]]}
        reordered = {**record, "events": list(reversed(record["events"]))}
        assert gateway_audit_delivery_inputs(duplicated, good) == {}
        assert gateway_audit_delivery_inputs(reordered, good) == {}


# ------------------------------------------------------------------ preflight / CLI

def _env(tmp_path, **kw):
    return write_config(tmp_path, provider_base=kw.pop("provider_base", "https://127.0.0.1:9/"),
                        wire=kw.pop("wire", "anthropic-messages"), **kw)


def test_preflight_reports_each_missing_prerequisite_without_secrets(tmp_path):
    unset = canary.preflight({})
    assert unset["ready"] is False and "ckr6-not-enabled" in unset["missing"]
    assert "provider-unconfigured" in unset["missing"]
    off = canary.preflight(_env(tmp_path, enabled=False))
    assert off["ready"] is False and "ckr6-not-enabled" in off["missing"]
    observe = canary.preflight(_env(tmp_path, ceiling="observe", mode="observe"))
    assert "ceiling-not-enforce" in observe["missing"]
    wire = canary.preflight(_env(tmp_path, wire="agent-os-v1"))
    assert "wire-not-anthropic-messages" in wire["missing"]
    killed = canary.preflight(_env(tmp_path, mode="off"))
    assert "mode-file-not-enforce" in killed["missing"]
    for result in (off, observe, wire, killed):
        assert "Bearer" not in json.dumps(result) and "ghp_" not in json.dumps(result)


def test_preflight_ready_and_live_endpoint_detection(tmp_path):
    local = canary.preflight(_env(tmp_path))
    assert local["ready"] is True and local["missing"] == [] and local["live_provider"] is False
    live = canary.preflight(_env(tmp_path, provider_base="https://api.anthropic.com"))
    assert live["ready"] is True and live["live_provider"] is True
    assert live["worker_isolation"] in ("kernel-isolated", "unavailable-on-this-host")


def test_cli_never_runs_without_ready_preflight_or_confirmation(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(canary, "build_production_ckr6_service", lambda *a, **k: pytest.fail("built a live service"))
    # No --run: preflight only.
    assert canary.main(["--preflight"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True
    # --run needs the confirmation, a PR, an exact head and a task reference (and isolation or --worker plain).
    base = ["--run", "--worker", "plain", "--issue", "4026", "--pr", "4300", "--head", HEAD, "--task-reference", "x"]
    assert canary.main(base) == 1
    assert canary.main(base + ["--confirm-issue", "4027"]) == 1
    assert "live-run-arguments-incomplete" in capsys.readouterr().out
    monkeypatch.setenv(CONFIG_ENV, str(tmp_path / "missing.json"))
    assert canary.main(base + ["--confirm-issue", "4026"]) == 1


# ------------------------------------------------------------------ canary-level boundaries

def test_no_selected_lesson_dispatches_no_worker_and_reports_nothing_received(tmp_path):
    with production(tmp_path, rows=[], route=messages_route(), wire="anthropic-messages") as (service, _s, provider, *_):
        report = canary.run_canary(service, meta(), SUBJECT, canary.stage_worker(tmp_path / "w"),
                                   spawner=canary.plain_worker_spawner)
    assert report["selected"] == [] and report["worker"] is None and report["events"] == []
    assert provider.prompts == [] and report["provider_received"] is False and report["review"] is None


def test_denied_invocation_reports_the_denial_and_never_reviews(tmp_path):
    def drift(service):
        service.gateway._guidance_read_rows = selected_reader([])
    report, _ = run(tmp_path, messages_route(), tamper=drift)
    assert report["gateway"]["admitted"] is False and report["review"] is None


def test_other_than_exactly_one_new_gateway_record_proves_nothing(tmp_path, monkeypatch):
    real = canary._audit_records
    calls = {"n": 0}

    def doubled(service):
        records = real(service)
        calls["n"] += 1
        return records if calls["n"] == 1 else records + [r for r in records if r.get("kind") == "ckr6-gateway"]
    monkeypatch.setattr(canary, "_audit_records", doubled)
    report, _ = run(tmp_path, messages_route())
    assert report["gateway"] == {"audit_records": 2} and report["provider_received"] is False


def test_unlocated_result_comment_stops_the_review(tmp_path, monkeypatch):
    monkeypatch.setattr(canary, "_result_comment_id", lambda *a: None)
    report, _ = run(tmp_path, messages_route())
    assert report["review"] == {"reason": "result-comment-unlocated"} and report["provider_received"] is False


def test_result_comment_must_be_the_unique_producer_answer_to_this_request_and_digest(tmp_path):
    with production(tmp_path, route=messages_route(), wire="anthropic-messages") as (service, sim, *_):
        observation = service.host().start_task(meta()).observation
        (producer,) = [c for c in sim.comments if c["user"]["login"] == canary.bridge.CKR6_PRODUCER_LOGIN]
        digest = canary.sha256_text(canary.canonical_json(observation.result))
        rid = observation.request_comment_id

        def locate(comments, request_id=rid, sha=digest):
            service.transport.list_issue_comments = lambda *a: comments
            return canary._result_comment_id(service, 4026, request_id, sha)
        assert locate([producer]) == producer["id"]
        assert locate([producer, {**producer, "id": producer["id"] + 1}]) is None  # ambiguous
        assert locate([{**producer, "user": {"login": "someone-else"}}]) is None  # not the producer
        assert locate([{**producer, "id": "7"}]) is None
        assert locate([producer], request_id=rid + 1) is None
        assert locate([producer], sha="0" * 64) is None
        assert locate([{**producer, "body": "not a ckr6 result"}]) is None
        malformed = {**producer, "id": producer["id"] + 50, "body": "not a ckr6 result"}
        # A malformed earlier producer comment must not hide a later exact match.
        assert locate([malformed, producer]) == producer["id"]
        assert locate([{"user": "broken", "id": 100, "body": "ignored"}, producer]) == producer["id"]
        assert locate([None, producer]) == producer["id"]


def test_cli_without_run_never_builds_a_service_and_isolated_worker_requires_isolation(tmp_path, monkeypatch, capsys):
    for key, value in _env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(canary, "build_production_ckr6_service", lambda *a, **k: pytest.fail("built a service"))
    full = ["--issue", "4026", "--confirm-issue", "4026", "--pr", "4300", "--head", HEAD, "--task-reference", "x"]
    assert canary.main([]) == 0 and canary.main(full) == 0  # no --run: preflight only
    capsys.readouterr()
    monkeypatch.setattr(canary.supervisor, "isolation_available", lambda: False)
    assert canary.main(["--run", *full]) == 1
    assert "worker-isolation-unavailable" in capsys.readouterr().out


@pytest.mark.parametrize("received", [True, False])
def test_cli_exit_status_follows_provider_received(tmp_path, monkeypatch, capsys, received):
    for key, value in _env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(canary, "build_production_ckr6_service", lambda *a, **k: object())
    monkeypatch.setattr(canary, "run_canary", lambda *a, **k: {"provider_received": received})
    full = ["--run", "--worker", "plain", "--issue", "4026", "--confirm-issue", "4026", "--pr", "4300",
            "--head", HEAD, "--task-reference", "x", "--hint", "ecosystem_hints=python"]
    assert canary.main(full) == (0 if received else 2)
    assert json.loads(capsys.readouterr().out) == {"provider_received": received}


def test_producer_never_answering_leaves_a_clean_unselected_report(tmp_path):
    with production(tmp_path, route=messages_route(), wire="anthropic-messages") as (service, sim, provider, *_):
        sim.producer_enabled = False
        report = canary.run_canary(service, meta(), SUBJECT, canary.stage_worker(tmp_path / "w"),
                                   spawner=canary.plain_worker_spawner)
    assert report["task_start"] != "result-consumed" and report["selected"] == [] and report["worker"] is None
    assert provider.prompts == [] and report["provider_received"] is False


# ------------------------------------------------------------------ failure reports, not crashes
def _fake_canary(monkeypatch, *, spawn=None, selection=()):
    import types
    from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused
    observation = types.SimpleNamespace(
        reason="result-consumed", request_comment_id=7,
        result={"status": "sufficient", "selected_lesson_ids": [], "selected_lessons": []})
    host = types.SimpleNamespace(
        start_task=lambda metadata: types.SimpleNamespace(observation=observation),
        spawn_worker=spawn or (lambda *a, **k: (_ for _ in ()).throw(AssertionError("no spawn"))))
    service = types.SimpleNamespace(host=lambda **kwargs: host)
    if isinstance(selection, Exception):
        monkeypatch.setattr(canary, "selection_from_verified_result",
                            lambda result: (_ for _ in ()).throw(selection))
    else:
        monkeypatch.setattr(canary, "selection_from_verified_result", lambda result: selection)
    monkeypatch.setattr(canary, "_audit_records", lambda service: [])
    return service


def test_incoherent_selection_reports_refusal_without_spawning(monkeypatch):
    from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused
    service = _fake_canary(monkeypatch, selection=DeliveryRefused("selection-incoherent-with-result"))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["review"] == {"reason": "selection-incoherent-with-result"}
    assert report["worker"] is None and report["provider_received"] is False


def test_worker_refusal_reports_reason_without_crashing(monkeypatch):
    from agent_os_execution_service.ckr6_production.host import WorkerRefused
    def refuse(*a, **k):
        raise WorkerRefused("ckr6-not-enforcing")
    service = _fake_canary(monkeypatch, spawn=refuse)
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"] == {"returncode": None, "reason": "ckr6-not-enforcing"}
    assert report["provider_received"] is False


def test_worker_timeout_kills_worker_and_reports(monkeypatch):
    import subprocess
    class Proc:
        returncode = None
        killed = False
        calls = 0
        def communicate(self, timeout=None):
            type(self).calls += 1
            if type(self).calls == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            self.returncode = -9
            return "", "secret-stderr-text"
        def kill(self):
            self.killed = True
    proc = Proc()
    service = _fake_canary(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"], timeout=0.01)
    assert proc.killed is True
    assert report["worker"]["reason"] == "worker-timeout"
    assert report["worker"]["stderr_bytes"] == len("secret-stderr-text")
    assert "secret-stderr-text" not in json.dumps(report)
    assert report["provider_received"] is False


def test_non_object_worker_output_reports_reason_and_stderr_digest(monkeypatch):
    class Proc:
        returncode = 0
        def communicate(self, timeout=None):
            return "[]", "boom"
    service = _fake_canary(monkeypatch, spawn=lambda *a, **k: (Proc(), None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["reason"] == "worker-output-not-object"
    assert report["worker"]["stderr_sha256"] == hashlib.sha256(b"boom").hexdigest()
    assert "boom" not in json.dumps(report)


def test_stage_worker_exact_argv_and_files(tmp_path):
    import sys
    from pathlib import Path

    from agent_os_execution_service.ckr6_model_gateway import worker_client

    directory = tmp_path / "staged" / "canary"
    argv = canary.stage_worker(directory)
    assert argv == [sys.executable, "-I", str(directory / "canary_worker.py")]
    assert sorted(p.name for p in directory.iterdir()) == ["canary_worker.py", "worker_client.py"]
    assert (directory / "canary_worker.py").read_text() == canary._WORKER
    assert (directory / "worker_client.py").read_bytes() == Path(worker_client.__file__).read_bytes()
