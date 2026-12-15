"""Production factory + gateway: real transport at the HTTP seam, real TLS provider on loopback."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import timedelta

import pytest

from agent_os_execution_service.ckr6_model_gateway.contract import StopBoundary, sha256_text
from agent_os_execution_service.ckr6_production.config import ConfigError
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service

from ckr6_github_api_sim import GitHubApiSim, SimHttpClient
from ckr_v2_fixtures import GITHUB_TOKEN, NOTION_TOKEN, PROVIDER_CREDENTIAL, notion_adapter, write_config
from ckr6_tls_server import CA_FILE, json_response, tls_server
from ckr_v2_fixtures import GUIDANCE, FakeClock, PagedNotion, issue_start, lesson


class ProviderServer:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.auth: list[str | None] = []
        self.lock = threading.Lock()

    def route(self, method, path, headers, body):
        with self.lock:
            self.auth.append(headers.get("authorization"))
            if path != "/v1/complete":
                return json_response(404, {"error": "unknown"})
            self.prompts.append(json.loads(body)["prompt"])
            return json_response(200, {"text": f"model-output-{len(self.prompts)}"})


@contextmanager
def production(tmp_path, *, rows=None, mode="enforce", route=None, **config_overrides):
    """``route(provider)`` optionally replaces the provider's default HTTP route."""
    clock = FakeClock()
    pager = PagedNotion(rows if rows is not None else [lesson()])
    sim = GitHubApiSim(clock, notion=pager)
    provider = ProviderServer()
    with tls_server(provider.route if route is None else (lambda *a: route(provider)(*a))) as base:
        env = write_config(tmp_path, mode=mode, provider_base=base, ca_file=CA_FILE, **config_overrides)
        logs: list[str] = []
        service = build_production_ckr6_service(
            env, github_http=SimHttpClient(sim), notion_adapter=notion_adapter(pager), clock=clock,
            sleep=clock.sleep, monotonic=lambda: clock().timestamp(), wait=clock.sleep, log=logs.append)
        yield service, sim, provider, clock, pager, logs


def audit_lines(tmp_path):
    path = tmp_path / "ckr6" / "audit" / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_factory_admits_through_real_transport_and_tls_provider(tmp_path):
    with production(tmp_path) as (service, sim, provider, *_):
        outcome = service.gateway.invoke(issue_start())
        stats = service.gateway.stats.snapshot()
    assert outcome.admitted and outcome.reason == "admitted"
    assert sim.posts == 1 and len(provider.prompts) == 1
    assert provider.auth == ["Bearer " + PROVIDER_CREDENTIAL]
    prompt = provider.prompts[0]
    assert prompt.startswith("HOST INSTRUCTIONS (authoritative):") and GUIDANCE in prompt
    assert prompt.endswith("TASK:\nWrite the patch now.")
    assert stats["receipts_issued"] == stats["receipts_consumed"] == stats["backend_calls"] == 1


def test_stale_revision_after_selection_denies_with_zero_backend_calls(tmp_path):
    with production(tmp_path) as (service, sim, provider, clock, pager, _):
        produce = sim._produce

        def produce_then_edit(req):
            body = produce(req)
            for row in pager.rows:
                row["last_edited_time"] = "2026-11-30T00:00:00.000Z"
            return body
        sim._produce = produce_then_edit
        outcome = service.gateway.invoke(issue_start())
        assert service.gateway.stats.backend_calls == 0
    assert not outcome.admitted and outcome.reason == "guidance-stale-lesson-revision"
    assert provider.prompts == []
    assert "ckr6-stale-binding" in service.observer.alerts.firing


@pytest.mark.parametrize("mode", ["observe", "off", "garbage"])
def test_kill_switch_refuses_admission_without_any_side_effect(tmp_path, mode):
    with production(tmp_path, mode=mode) as (service, sim, provider, *_):
        outcome = service.gateway.invoke(issue_start())
        opened = service.gateway.open_session(issue_start(inv="s"))
        launched = service.gateway.gate_launch(issue_start(inv="l"), binding_sha256=sha256_text("x"),
                                               launcher=lambda: pytest.fail("launched"))
        with pytest.raises(StopBoundary, match="ckr6-not-enforcing"):
            next(service.gateway.invoke_stream(issue_start(inv="st")))
        stats = service.gateway.stats.snapshot()
    assert {o.reason for o in (outcome, opened, launched)} == {"ckr6-not-enforcing"}
    assert sim.posts == 0 and provider.prompts == [] and stats["receipts_issued"] == stats["backend_calls"] == 0


def test_kill_switch_flip_takes_effect_without_restart_and_task_start_only_observes(tmp_path):
    from test_ckr6_trusted_host import meta
    with production(tmp_path, mode="observe") as (service, sim, provider, clock, *_):
        session = service.host().start_task(meta())
        assert session.observation.reason == "result-consumed" and sim.posts == 1  # observation only
        assert service.gateway.invoke(issue_start()).reason == "ckr6-not-enforcing"
        (tmp_path / "ckr6" / "mode").write_text("enforce")
        assert service.gateway.invoke(issue_start(inv="inv-2")).admitted
        (tmp_path / "ckr6" / "mode").write_text("observe")
        assert service.gateway.invoke(issue_start(inv="inv-3")).reason == "ckr6-not-enforcing"
    assert len(provider.prompts) == 1


def test_kill_switch_flipped_during_admission_burns_receipt_without_dispatch(tmp_path):
    with production(tmp_path) as (service, sim, provider, clock, pager, _):
        produce = sim._produce

        def produce_then_kill(req):
            body = produce(req)
            (tmp_path / "ckr6" / "mode").write_text("off")
            return body
        sim._produce = produce_then_kill
        outcome = service.gateway.invoke(issue_start())
        stats = service.gateway.stats.snapshot()
    assert outcome.reason == "ckr6-not-enforcing" and provider.prompts == []
    assert stats["receipts_issued"] == stats["receipts_consumed"] == 1 and stats["backend_calls"] == 0


def test_eight_concurrent_duplicate_invokes_post_once_and_call_backend_once(tmp_path):
    with production(tmp_path) as (service, sim, provider, *_):
        barrier, outcomes = threading.Barrier(8), []

        def call():
            barrier.wait()
            outcomes.append(service.gateway.invoke(issue_start(inv="dup")))

        threads = [threading.Thread(target=call) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stats = service.gateway.stats.snapshot()
    fresh = [o for o in outcomes if o.admitted and not o.replayed]
    others = [o for o in outcomes if o not in fresh]
    assert sim.posts == 1 and stats["backend_calls"] == 1 and len(provider.prompts) == 1
    assert len(fresh) == 1 and len(outcomes) == 8
    assert all(o.replayed or o.reason == "invocation-in-flight" for o in others)


def test_every_invoke_kind_gets_its_own_fresh_admission(tmp_path):
    kinds = ["normal", "retry", "resume", "tool-continuation", "subagent"]
    with production(tmp_path) as (service, sim, provider, *_):
        results = [service.gateway.invoke(issue_start(inv=f"k-{k}").with_(kind=k)) for k in kinds]
        stats = service.gateway.stats.snapshot()
    assert all(r.admitted and not r.replayed for r in results)
    assert sim.posts == 5 and stats["receipts_issued"] == stats["receipts_consumed"] == stats["backend_calls"] == 5


def test_receipt_rules_are_enforced_by_the_production_gateway(tmp_path):
    with production(tmp_path) as (service, sim, provider, clock, *_):
        gw = service.gateway
        with pytest.raises(StopBoundary, match="receipt-unknown-or-used"):
            gw.dispatch("forged", "p")
        proof, result = gw._admitter.admit(issue_start(inv="r"), gw._trace())
        prompt = gw._admitted_prompt(issue_start(inv="r"), proof, result, gw._trace())
        rid = gw._issue_receipt(gw._trace(), issue_start(inv="r"), proof, kind="normal",
                                binding_sha256=sha256_text(prompt), session_id=None)
        receipt = gw._receipts[rid][0]
        assert receipt.scope == "ckr6-model-entry" and receipt.prompt_sha256 == sha256_text(prompt)
        assert receipt.expires_at <= clock() + timedelta(seconds=service.config.receipt_ttl_seconds)
        with pytest.raises(StopBoundary, match="receipt-binding-mismatch"):
            gw.dispatch(rid, prompt + " tampered")
        with pytest.raises(StopBoundary, match="receipt-unknown-or-used"):
            gw.dispatch(rid, prompt)  # burned even though the earlier check refused
        rid2 = gw._issue_receipt(gw._trace(), issue_start(inv="r"), proof, kind="normal",
                                 binding_sha256=sha256_text(prompt), session_id=None)
        clock.advance(service.config.receipt_ttl_seconds + 1)
        with pytest.raises(StopBoundary, match="receipt-expired"):
            gw.dispatch(rid2, prompt)
    assert provider.prompts == []


def test_observer_failure_never_changes_an_outcome(tmp_path):
    with production(tmp_path) as (service, sim, provider, *_):
        def boom(_record):
            raise OSError("disk full")
        service.observer.audit.write = boom
        outcome = service.gateway.invoke(issue_start())
        assert service.observer.wait_for_output(2)
    assert outcome.admitted and len(provider.prompts) == 1
    assert service.observer.observer_errors >= 1


def test_audit_trail_records_admission_chain_without_text_or_secrets(tmp_path):
    with production(tmp_path) as (service, sim, provider, clock, pager, logs):
        outcome = service.gateway.invoke(issue_start())
        service.flush_metrics()
        assert service.observer.wait_for_output(2)
    records = [r for r in audit_lines(tmp_path) if r["kind"] == "ckr6-gateway"]
    assert len(records) == 1
    rec = records[0]
    events = [e["event"] for e in rec["events"]]
    for required in ("materiality-classified", "result-reread-verified", "repository-r07-boundary-admitted",
                     "receipt-issued", "receipt-consumed", "model-call-started"):
        assert required in events
    from agent_os_execution_service.ckr6_production.observability import opaque_id
    assert rec["invocation"] == opaque_id("inv-1")
    assert rec["request_comment_id"] == outcome.admission.request_comment_id
    assert rec["result_sha256"] == outcome.admission.result_sha256
    raw = (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text() + "".join(logs)
    raw += (tmp_path / "ckr6" / "metrics.json").read_text()
    for forbidden in (GUIDANCE, "Write the patch now.", GITHUB_TOKEN, NOTION_TOKEN, PROVIDER_CREDENTIAL,
                      "receipt_id", "inv-1", "Fix flaky pytest"):
        assert forbidden not in raw
    metrics = json.loads((tmp_path / "ckr6" / "metrics.json").read_text())["counters"]
    assert metrics["ckr6_gateway_admitted_total{admitted}"] == 1
    assert metrics["ckr6_receipts_issued_total"] == metrics["ckr6_backend_calls_total"] == 1


def test_denials_are_terminal_and_counted_with_finite_codes(tmp_path):
    with production(tmp_path, rows=[]) as (service, sim, provider, *_):
        first = service.gateway.invoke(issue_start())
        again = service.gateway.invoke(issue_start())
    assert not first.admitted and again.replayed and sim.posts == 1 and provider.prompts == []
    counters = service.metrics.snapshot()["counters"]
    assert counters.get(f"ckr6_gateway_denied_total{{{first.reason}}}") == 1


@pytest.mark.parametrize("override, env_edit, code", [
    ({"host_instructions": ""}, {}, "config-host-instructions-invalid"),
    ({}, {"AGENT_OS_CKR6_PROVIDER_CREDENTIAL": ""}, "config-provider-credential-missing"),
    ({"data_source_id": None}, {}, "config-data-source-id-required"),
])
def test_incomplete_policy_is_a_startup_crash(tmp_path, override, env_edit, code):
    env = write_config(tmp_path, **override)
    env.update(env_edit)
    with pytest.raises(ConfigError, match=code):
        build_production_ckr6_service(env, github_http=SimHttpClient(GitHubApiSim(FakeClock(), notion=None)))


def test_factory_refuses_a_non_canonical_notion_adapter(tmp_path):
    class Imposter:
        pass
    with pytest.raises(ConfigError, match="notion-adapter-not-canonical"):
        build_production_ckr6_service(write_config(tmp_path), notion_adapter=Imposter())


def test_provider_credential_never_reaches_trace_audit_or_repr(tmp_path):
    with production(tmp_path) as (service, sim, provider, *_):
        service.gateway.invoke(issue_start())
        blob = repr(service.gateway._backend) + json.dumps(service.gateway.trace_log, default=str)
        assert service.observer.wait_for_output(2)
    blob += (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text()
    assert PROVIDER_CREDENTIAL not in blob


def test_a_raising_or_non_true_mode_gate_is_off(tmp_path):
    from ckr_v2_fixtures import env as fixture_env, CFG, RecordingProvider, selected_reader, HOST
    from agent_os_execution_service.ckr6_model_gateway import ModelGateway

    def boom():
        raise OSError("mode file unreadable")
    for gate in (boom, lambda: 1, lambda: "enforce"):
        clock, github = fixture_env([lesson()])
        provider = RecordingProvider()
        gw = ModelGateway(github, provider, config=CFG, clock=clock, sleep=clock.sleep,
                          guidance_read_rows=selected_reader([lesson()]), guidance_host_instructions=HOST,
                          mode_gate=gate)
        assert gw.invoke(issue_start()).reason == "ckr6-not-enforcing"
        assert github.posts == 0 and provider.prompts == []


def test_a_raising_observer_inside_the_gateway_never_changes_an_outcome():
    from ckr_v2_fixtures import env as fixture_env, CFG, RecordingProvider, selected_reader, HOST
    from agent_os_execution_service.ckr6_model_gateway import ModelGateway

    def observer(**_kw):
        raise RuntimeError("metrics backend down")
    clock, github = fixture_env([lesson()])
    provider = RecordingProvider()
    gw = ModelGateway(github, provider, config=CFG, clock=clock, sleep=clock.sleep,
                      guidance_read_rows=selected_reader([lesson()]), guidance_host_instructions=HOST,
                      mode_gate=lambda: True, observer=observer)
    assert gw.invoke(issue_start()).admitted and len(provider.prompts) == 1
    assert gw.invoke(issue_start(inv="x", prompt="")).admitted  # second decision also unaffected
    with pytest.raises(StopBoundary):
        gw.dispatch("forged", "p")  # the dispatch-denial path notifies too and still raises StopBoundary


def test_observer_receives_only_outcome_fields():
    from ckr_v2_fixtures import env as fixture_env, CFG, RecordingProvider, selected_reader, HOST
    from agent_os_execution_service.ckr6_model_gateway import ModelGateway
    seen = []
    clock, github = fixture_env([lesson()])
    gw = ModelGateway(github, RecordingProvider(), config=CFG, clock=clock, sleep=clock.sleep,
                      guidance_read_rows=selected_reader([lesson()]), guidance_host_instructions=HOST,
                      mode_gate=lambda: True, observer=lambda **kw: seen.append(kw))
    out = gw.invoke(issue_start())
    (record,) = seen
    assert set(record) == {"admitted", "reason", "events", "request_comment_id", "result_sha256", "attempt_id", "invocation_id", "latency_ms"}
    assert record["invocation_id"] == "inv-1"
    assert record["request_comment_id"] == out.admission.request_comment_id and record["admitted"] is True
    assert "Write the patch now." not in json.dumps(record, default=str)


def test_revision_differing_only_in_seconds_is_stale(tmp_path):
    with production(tmp_path) as (service, sim, provider, clock, pager, _):
        produce = sim._produce

        def produce_then_touch(req):
            body = produce(req)
            for row in pager.rows:  # same date and minute; only the seconds move
                row["last_edited_time"] = row["last_edited_time"].replace(":00.000Z", ":01.000Z")
            return body
        sim._produce = produce_then_touch
        outcome = service.gateway.invoke(issue_start())
    assert outcome.reason == "guidance-stale-lesson-revision" and provider.prompts == []


def test_result_claiming_any_authority_never_admits(tmp_path):
    from agent_os_execution_service import ckr6_github_bridge as bridge
    for flag in bridge._AUTHORITY_FLAGS:
        (tmp_path / flag).mkdir()
        with production(tmp_path / flag) as (service, sim, provider, *_):
            def tamper(kind, rec, flag=flag):
                if rec["user"]["login"] == bridge.CKR6_PRODUCER_LOGIN:
                    rec["body"] = rec["body"].replace(f'"{flag}":false', f'"{flag}":true')
                return rec
            sim.tamper = tamper
            outcome = service.gateway.invoke(issue_start())
        assert not outcome.admitted and provider.prompts == [], flag
