"""PR-6 local-staging witness: exact verified guidance reaches the receiving boundary before work; STOP dispatches nothing.

Drives the reference host (``TrustedCoderHost``) end to end over the production stack fixture: trusted task start,
a separate worker process whose only capability is the gateway RPC fd, the real-TLS provider stand-in, and the
text-free audit log. The witness binds three independently computed values:

* the selected identity ``(lesson_id, source_revision, guidance_sha256)`` from the CKR6 producer's public result,
  with ``guidance_sha256`` recomputed from the lesson source text;
* ``guidance_identity_sha256`` in the receiving-boundary audit record, recomputed here without the production helper;
* ``context_sha256`` in the audit record against the SHA-256 of the exact prompt the provider received.

This is local staging evidence only. It is not a live Coder-host witness and it does not prove that guidance was used.
"""
from __future__ import annotations

import hashlib
import json
import sys

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from ckr_v2_fixtures import GUIDANCE, lesson, selected_reader
from test_ckr6_production_e2e import (
    assert_observation_and_worker_requests, plain_subprocess_spawner, stack, stage_worker_script,  # noqa: F401
)
from test_ckr6_trusted_host import meta
from agent_os_execution_service.ckr6_production.host import TaskNotStarted

GUARDRAIL = "Never leak a patched clock across tests."  # the lesson() fixture's guardrail text


def _independent_identity_sha256(selected):
    rows = [{"lesson_id": s["lesson_id"], "source_revision": s["source_revision"],
             "guidance_sha256": s["guidance_sha256"]} for s in selected]
    text = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run_worker(host, task_id, tmp_path):
    script = stage_worker_script(tmp_path / f"{task_id}-worker.py")
    proc, _server = host.spawn_worker(task_id, [sys.executable, "-I", str(script)],
                                      prompt_binding="Write the patch now.")
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    return json.loads(out)


def _audit(service, tmp_path):
    assert service.observer.wait_for_output(2), "audit writer did not drain"
    lines = (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def _producer_results(sim):
    return [bridge.parse_ckr6_result_comment(c["body"]) for c in sim.comments
            if c["user"]["login"] == bridge.CKR6_PRODUCER_LOGIN]


def test_receiving_boundary_binds_selected_guidance_identity_to_the_exact_received_context(stack):  # noqa: F811
    service, sim, provider, clock, tmp_path = stack
    host = service.host(spawn_worker=plain_subprocess_spawner)
    assert host.start_task(meta(task_id="task-rb")).observation.reason == "result-consumed"
    report = _run_worker(host, "task-rb", tmp_path)
    assert report["first"]["admitted"] is True
    host.edit("task-rb", str(tmp_path / "patched.py"), b"fixed\n")

    # Selection: every sufficient producer result names the same single lesson; its digest is the source text's.
    selections = {json.dumps(r["selected_lessons"], sort_keys=True) for r in _producer_results(sim)
                  if r["status"] == "sufficient"}
    assert len(selections) == 1
    (selected,) = json.loads(selections.pop())
    lesson_id, revision, digest = selected["lesson_id"], selected["source_revision"], selected["guidance_sha256"]
    assert digest == guidance_digest(lesson_id, revision, GUIDANCE, GUARDRAIL)

    # Receiving boundary: exactly one provider call, carrying the exact identity and the source text.
    (received,) = provider.prompts
    assert f"id={lesson_id} revision={revision} digest={digest}" in received
    assert GUIDANCE in received and GUARDRAIL in received
    assert received.index(GUIDANCE) < received.index("TASK:\nWrite the patch now.")
    assert service.gateway.stats.snapshot()["backend_calls"] == 1

    # The text-free audit binds both, recomputed independently of the production helpers.
    records = _audit(service, tmp_path)
    (gate,) = [r for r in records if r["kind"] == "ckr6-gateway" and r["admitted"]]
    (composed,) = [e for e in gate["events"] if e["event"] == "advisory-guidance-composed"]
    assert composed["lesson_count"] == 1
    assert composed["context_sha256"] == hashlib.sha256(received.encode("utf-8")).hexdigest()
    assert composed["guidance_identity_sha256"] == _independent_identity_sha256([selected])

    # Ordering: task start is audited before the gateway call; inside the call, composition precedes the receipt,
    # the receipt precedes dispatch; the host's first edit follows task start and the worker.
    kinds = [r["kind"] for r in records]
    assert kinds.index("ckr6-task-start") < records.index(gate)
    names = [e["event"] for e in gate["events"]]
    order = ("advisory-guidance-composed", "receipt-issued", "receipt-consumed", "model-call-started",
             "model-call-completed")
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)
    assert [e for e, _ in host.events] == ["task-start-completed", "worker-spawned", "edit"]

    # No lesson text or prompt in the audit.
    raw = (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text()
    assert GUIDANCE not in raw and GUARDRAIL not in raw and received not in raw


@pytest.mark.parametrize(("rows", "code"), [
    ([], "guidance-missing"),
    ([lesson(revision="2026-11-21T10:00:00.000Z")], "guidance-stale-lesson-revision"),
    ([lesson(next_time="Changed guidance under the same source revision.")], "guidance-guidance-digest-mismatch"),
    ([lesson(), lesson()], "guidance-read-failed"),
])
def test_stop_at_the_receiving_boundary_dispatches_zero_provider_calls(stack, monkeypatch, rows, code):  # noqa: F811
    service, sim, provider, clock, tmp_path = stack
    host = service.host(spawn_worker=plain_subprocess_spawner)
    host.start_task(meta(task_id="task-stop"))
    # The guidance read at composition time returns something other than the selected revision and digest.
    monkeypatch.setattr(service.gateway, "_guidance_read_rows", selected_reader(rows))
    report = _run_worker(host, "task-stop", tmp_path)
    assert report["first"]["admitted"] is False
    assert code in report["first"]["reason"]

    assert provider.prompts == []
    stats = service.gateway.stats.snapshot()
    assert stats["backend_calls"] == 0 and stats["receipts_issued"] == 0
    records = _audit(service, tmp_path)
    (denial,) = [r for r in records if r["kind"] == "ckr6-gateway"]
    assert denial["admitted"] is False and code in denial["reason"]
    for record in records:
        names = {e["event"] for e in record.get("events", ())}
        assert not names & {"advisory-guidance-composed", "receipt-issued", "model-call-started"}
        assert all("guidance_identity_sha256" not in e for e in record.get("events", ()))
    host.edit("task-stop", str(tmp_path / "still-working.py"), b"")  # the denial never blocks the host's work


def test_completed_no_match_delivers_no_lesson_and_dispatches_zero_provider_calls(stack):  # noqa: F811
    service, sim, provider, clock, tmp_path = stack
    sim.notion.rows = []  # nothing applicable in the Lessons Learned source
    host = service.host(spawn_worker=plain_subprocess_spawner)
    observation = host.start_task(meta(task_id="task-none")).observation
    assert observation.completed_no_match
    # A blocked no-match is BLOCKED under ENFORCE: no worker is spawned at all.
    assert host.preflight_verdict("task-none") == "blocked"
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        _run_worker(host, "task-none", tmp_path)
    assert sim.posts == 1
    assert provider.prompts == []
    assert service.gateway.stats.snapshot()["backend_calls"] == 0
