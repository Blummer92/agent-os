"""End-to-end CKR6 production path, offline.

host -> durable journal -> GitHub transport (real TLS, loopback REST simulator whose
producer runs the real bridge) -> guidance gateway -> separate worker OS process over
gateway RPC -> provider (real TLS, loopback) -> CI lesson-fulfillment check reading the
exact producer result plus exact-head Actions evidence.

Not demonstrated here: kernel isolation of the worker (network namespace, uid drop,
no_new_privs). That needs a privileged Linux host; on other hosts the worker is a plain
subprocess that holds only the RPC fd, and ``spawn_isolated_worker`` itself refuses to run.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
from datetime import timedelta

import pytest

from agent_os_execution_service import ckr6_fulfillment_ci as ci
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_model_gateway import worker_client
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
from agent_os_execution_service.ckr6_production.host import TaskNotStarted
from agent_os_execution_service.ckr6_production.http import HttpResponse, UrllibHttpClient
from agent_os_execution_service.ckr6_request_composer import compose_request_comment

from ckr6_github_api_sim import GitHubApiSim, LoopbackRewrite
from ckr_v2_fixtures import GITHUB_TOKEN, PROVIDER_CREDENTIAL, notion_adapter, write_config
from ckr6_tls_server import CA_FILE, tls_server
from ckr_v2_fixtures import GUIDANCE, FakeClock, PagedNotion, iso, lesson
from test_ckr6_fulfillment_ci import FAILING_XML, PASSING_XML, _zip, write_policy
from test_ckr6_production_gateway import ProviderServer
from test_ckr6_trusted_host import meta

REPO = bridge.GITHUB_REPOSITORY
ISSUE, PR = 4026, 4300
HEAD = "c0ffee0123456789abcdef0123456789abcdef01"
NEW_HEAD = "beef0123456789abcdef0123456789abcdef0123"
RUN_ID, ATTEMPT, JOB_ID, ARTIFACT_ID = 9100, 1, 9200, 9300
VALIDATION = ".github/workflows/agent-os-validation.yml"
BLOB = "https://blob.example.test/junit.zip?sig=x"
API = "https://api.github.com"

WORKER = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from worker_client import GatewayClient
    client = GatewayClient(int(os.environ["AOS_GATEWAY_FD"]))
    out = {"env_keys": sorted(os.environ), "first": client.invoke(),
           "replay": client.invoke(),
           "spoof": client.raw({"method": "invoke", "kind": "normal", "prompt": "x", "key": "k2",
                                "repository": "evil/agent-os"})}
    print(json.dumps(out))
""")


def stage_worker_script(script, source=WORKER):
    shutil.copy(worker_client.__file__, script.with_name("worker_client.py"))
    script.write_text(source)
    return script


def assert_observation_and_worker_requests(sim, service, observation):
    # Fresh admission independently rereads and reuses the one host request.
    assert sim.posts == 1
    (reused,) = [e["comment_id"] for e in service.gateway.trace_log if e["event"] == "staged-request-reused"]
    assert reused == observation.request_comment_id
    assert not any(e["event"] == "request-posted" for e in service.gateway.trace_log)
    requests = {c["id"] for c in sim.comments if c["body"].startswith(bridge.COMMAND_PREFIX)}
    assert requests == {observation.request_comment_id}


def plain_subprocess_spawner(argv, *, pass_fds, env):
    """Stands in for spawn_isolated_worker on hosts that cannot isolate (env is still allow-listed)."""
    assert set(env) == {"AOS_GATEWAY_FD"}
    return subprocess.Popen(argv, pass_fds=pass_fds, env={"PATH": "/usr/bin:/bin", **env},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class CiSeam:
    """CI-side HTTP seam: issue comments come from the same GitHub simulator (real producer
    records); pulls and Actions evidence are exact-URL routes."""

    def __init__(self, sim: GitHubApiSim, routes: dict) -> None:
        self.sim, self.routes, self.calls = sim, routes, []

    def request(self, method, url, *, headers, body=None):
        self.calls.append((method, url))
        assert method == "GET"
        if url.startswith(f"{API}/repos/{REPO}/issues/") and "/comments" in url:
            status, hdrs, data = self.sim.handle(method, url, headers, b"")
            return HttpResponse(status, {k.lower(): v for k, v in hdrs.items()}, data)
        route = self.routes.get(url)
        if route is None:
            return HttpResponse(404, {}, b'{"message":"Not Found"}')
        return route


def actions_routes(head: str, zip_bytes: bytes, observed_at: str) -> dict:
    def r(status, payload=None, headers=None, body=None):
        return HttpResponse(status, {k.lower(): v for k, v in (headers or {}).items()},
                            body if body is not None else json.dumps(payload).encode())
    gate = {"id": 8800, "path": ".github/workflows/agent-os-ckr6-hosted-refresh.yml", "event": "pull_request",
            "head_sha": head, "head_branch": "coder/task-e2e", "repository": {"full_name": REPO},
            "pull_requests": [{"number": PR}], "created_at": observed_at, "status": "completed",
            "conclusion": "failure", "run_attempt": 1}
    validation = {**gate, "id": RUN_ID, "path": VALIDATION, "conclusion": "success", "run_attempt": ATTEMPT}
    artifact = {"id": ARTIFACT_ID, "name": f"junit-plan-focused-{ATTEMPT}", "expired": False,
                "size_in_bytes": len(zip_bytes), "workflow_run": {"id": RUN_ID, "head_sha": head},
                "digest": "sha256:" + hashlib.sha256(zip_bytes).hexdigest()}
    return {
        f"{API}/repos/{REPO}/pulls/{PR}": r(200, {"number": PR, "body": f"Closes #{ISSUE}",
                                                 "head": {"sha": head, "ref": "coder/task-e2e", "repo": {"full_name": REPO}},
                                                 "base": {"repo": {"full_name": REPO}}}),
        f"{API}/repos/{REPO}/actions/runs?head_sha={head}&event=pull_request&per_page=100&page=1":
            r(200, {"total_count": 2, "workflow_runs": [gate, validation]}),
        f"{API}/repos/{REPO}/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs?per_page=100": r(200, {"jobs": [{
            "id": JOB_ID, "name": "Run validation plan", "run_id": RUN_ID, "run_attempt": ATTEMPT, "head_sha": head,
            "status": "completed", "conclusion": "success"}]}),
        f"{API}/repos/{REPO}/actions/runs/{RUN_ID}/artifacts?per_page=100&name=junit-plan-focused-{ATTEMPT}":
            r(200, {"total_count": 1, "artifacts": [artifact]}),
        f"{API}/repos/{REPO}/actions/artifacts/{ARTIFACT_ID}/zip": r(302, headers={"Location": BLOB}, body=b""),
        BLOB: r(200, body=zip_bytes),
    }


@pytest.fixture()
def stack(tmp_path, request):
    yield from _build_stack(tmp_path, getattr(request, "param", False))


def _build_stack(tmp_path, opt):
    clock = FakeClock()
    pager = PagedNotion([lesson()])
    sim = GitHubApiSim(clock, notion=pager)
    provider = ProviderServer()
    with tls_server(sim.route) as github_base, tls_server(provider.route) as provider_base:
        env = write_config(
            tmp_path, provider_base=provider_base, ca_file=CA_FILE,
            ceiling="observe" if opt == "advisory" else "enforce",
            allow_verified_nonmaterial_issue_start=(opt is True),
            require_verified_task_preflight=(opt == "strict"),
        )
        github_http = LoopbackRewrite(UrllibHttpClient(timeout=10, max_response_bytes=1 << 22, ca_file=CA_FILE),
                                      github_base)
        service = build_production_ckr6_service(
            env, github_http=github_http, notion_adapter=notion_adapter(pager), clock=clock, sleep=clock.sleep,
            monotonic=lambda: clock().timestamp(), wait=clock.sleep)
        sim.install_actions_reads(service.transport)
        yield service, sim, provider, clock, tmp_path


def post_exact_head_request(service, clock, head):
    body = compose_request_comment({"operation": "issue-start", "repository": REPO, "issue_number": ISSUE,
                                    "task_reference": f"Implement PR #{PR} at head {head}",
                                    "ecosystem_hints": ["python"], "capability_keywords": ["testing"],
                                    "known_knowledge_refs": ["LL-1"]})
    service.transport.post_comment(ISSUE, body)
    clock.advance(60)  # the producer workflow answers


def latest_result(sim):
    records = [c for c in sim.comments if c["user"]["login"] == bridge.CKR6_PRODUCER_LOGIN]
    return bridge.parse_ckr6_result_comment(records[-1]["body"])


def approve_policy(tmp_path, result):
    """The owner approves a requirement plan for the exact selected lesson revision and digest."""
    (selected,) = result["selected_lessons"]
    root = write_policy(tmp_path / "policy", lessons={})  # copies the pinned verifier
    sha = hashlib.sha256((root / "verifiers" / "junit_testcase_passed.py").read_bytes()).hexdigest()
    criterion = {"criterion_id": "restores-clock", "verifier": "junit_testcase_passed.py", "verifier_sha256": sha,
                 "workflow_path": VALIDATION, "job_name": "Run validation plan",
                 "artifact_name": "junit-plan-focused-{run_attempt}",
                 "arguments": {"junit_member": "exec.xml", "testcase": "tests.test_clock::test_restores_clock"}}
    return write_policy(root, lessons={selected["lesson_id"]: {
        "source_revision": selected["source_revision"], "guidance_sha256": selected["guidance_sha256"],
        "criteria": [criterion]}})


def run_ci(service, sim, clock, root, *, head, zip_xml=PASSING_XML, event_head=None):
    observed = iso(clock() - timedelta(hours=1))
    artifact = _zip(zip_xml)
    seam = CiSeam(sim, actions_routes(head, artifact, observed))
    event = {"pull_request": {"number": PR, "head": {"sha": event_head or head}}}
    # Exercise the verifier contract with synthetic provenance. The public
    # launcher has no authenticated producer and cannot accept this fixture.
    binding = ci.ProducerBinding(REPO, PR, head, VALIDATION, RUN_ID, ATTEMPT,
                                 JOB_ID, ARTIFACT_ID, hashlib.sha256(artifact).hexdigest())

    def read_fixture(repository, run_id, attempt, artifact_id):
        if (repository, run_id, attempt, artifact_id) == (REPO, RUN_ID, ATTEMPT, ARTIFACT_ID):
            return binding
        return None

    return ci._run_fulfillment(seam, GITHUB_TOKEN, repository=REPO, event=event,
                               policy_root=root, producer=read_fixture)


def test_full_production_path_host_to_fulfillment(stack):
    service, sim, provider, clock, tmp_path = stack
    host = service.host(spawn_worker=plain_subprocess_spawner)

    # 1. trusted task start through journal + real-TLS GitHub transport, before any edit
    session = host.start_task(meta(task_id="task-e2e"))
    assert session.observation.reason == "result-consumed" and session.journal_state == "recorded"
    assert sim.posts == 1

    # 2. worker as a separate OS process; its only capability is the gateway RPC fd
    script = stage_worker_script(tmp_path / "worker.py")
    # The prompt originates from the trusted host, never from a worker RPC frame.
    proc, _server = host.spawn_worker(
        "task-e2e", [sys.executable, "-I", str(script)],
        prompt_binding="Write the patch now.",
    )
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    report = json.loads(out)
    # The spawner passed exactly {PATH, AOS_GATEWAY_FD}; the interpreter may add locale keys itself.
    assert "AOS_GATEWAY_FD" in report["env_keys"]
    assert not {"GITHUB_TOKEN", "NOTION_TOKEN", "AGENT_OS_CKR6_PROVIDER_CREDENTIAL", "AGENT_OS_CKR6_CONFIG",
                "ANTHROPIC_API_KEY"} & set(report["env_keys"])
    assert report["first"]["admitted"] is True and report["first"]["output"] == "model-output-1"
    assert report["replay"]["admitted"] is False
    assert report["replay"]["reason"] == "one-shot-pilot-already-used"
    assert report["spoof"]["admitted"] is False
    assert report["spoof"]["reason"] == "bad-frame"
    assert_observation_and_worker_requests(sim, service, session.observation)

    # 3. provider received exactly one TLS call with the composed, receipt-bound context
    assert len(provider.prompts) == 1 and GUIDANCE in provider.prompts[0]
    assert provider.prompts[0].endswith("TASK:\nWrite the patch now.")
    assert provider.auth == ["Bearer " + PROVIDER_CREDENTIAL]
    stats = service.gateway.stats.snapshot()
    assert stats["receipts_issued"] == stats["receipts_consumed"] == stats["backend_calls"] == 1

    # 4. host edit happens only after task start (ordering evidence)
    host.edit("task-e2e", str(tmp_path / "patched.py"), b"fixed\n")
    assert [e for e, _ in host.events] == ["task-start-completed", "worker-spawned", "edit"]

    # 5. landing: exact-head CKR6 lookup + protected policy + exact-head Actions evidence
    post_exact_head_request(service, clock, HEAD)
    result = latest_result(sim)
    assert result["status"] == "sufficient" and result["selected_lesson_ids"] == ["LL-1"]
    root = approve_policy(tmp_path, result)
    check, subject = run_ci(service, sim, clock, root, head=HEAD)
    assert check.passed and check.reason == "all-criteria-independently-verified"
    assert subject.head_sha == HEAD and subject.linked_issue_numbers == (ISSUE,)
    (proof,) = check.proofs
    assert (proof.workflow_run_id, proof.job_id, proof.artifact_id) == (RUN_ID, JOB_ID, ARTIFACT_ID)

    # 6. unmet requirement on the same head stays red
    failing, _ = run_ci(service, sim, clock, root, head=HEAD, zip_xml=FAILING_XML)
    assert not failing.passed and failing.reason == "criterion-not-independently-verified"

    # 7. a new head invalidates the proof until a fresh exact-head lookup exists
    stale, _ = run_ci(service, sim, clock, root, head=NEW_HEAD)
    assert not stale.passed

    # 8. the audit trail covers task start and the admitted call, with no secrets or text
    assert service.observer.wait_for_output(2)
    audit = (tmp_path / "ckr6" / "audit" / "audit.jsonl").read_text()
    assert '"kind":"ckr6-task-start"' in audit and '"kind":"ckr6-gateway"' in audit
    for secret in (GITHUB_TOKEN, PROVIDER_CREDENTIAL, GUIDANCE):
        assert secret not in audit


def test_e2e_confirmed_no_match_passes_landing_without_lessons(stack):
    service, sim, provider, clock, tmp_path = stack
    sim.notion.rows = []  # nothing applicable in the Lessons Learned source
    session = service.host().start_task(meta(task_id="task-nomatch"))
    assert session.observation.completed_no_match
    post_exact_head_request(service, clock, HEAD)
    root = write_policy(tmp_path / "policy-empty", lessons={})
    check, _ = run_ci(service, sim, clock, root, head=HEAD)
    assert check.passed and check.reason == "verified-complete-no-match"


@pytest.fixture()
def advisory_stack(tmp_path):
    yield from _build_stack(tmp_path, "advisory")


def test_e2e_unavailable_lookup_keeps_landing_red_without_blocking_work(advisory_stack):
    service, sim, provider, clock, tmp_path = advisory_stack
    sim.producer_enabled = False
    host = service.host(write_file=lambda p, d: None)
    assert host.start_task(meta()).observation.reason == "result-timeout"
    assert host.preflight_verdict(meta().task_id) == "observe-only"
    host.edit(meta().task_id, "x.py", b"")
    post_exact_head_request(service, clock, HEAD)
    check, _ = run_ci(service, sim, clock, write_policy(tmp_path / "p"), head=HEAD)
    assert not check.passed and check.reason == "lookup-unavailable"


def test_e2e_lowering_protected_mode_does_not_enable_work(stack):
    """An ENFORCE deployment cannot turn a missing result into work by lowering its mode."""
    from pathlib import Path

    service, sim, provider, clock, tmp_path = stack
    Path(service.config.mode_file).write_text("observe")
    sim.producer_enabled = False  # the producer workflow never answers
    host = service.host(write_file=lambda p, d: None)
    session = host.start_task(meta(task_id="task-down"))
    assert session.observation.reason == "result-timeout" and session.polls <= 12
    assert host.preflight_verdict("task-down") == "blocked"
    with pytest.raises(TaskNotStarted, match="task-preflight-not-enforcing"):
        host.edit("task-down", "x.py", b"")


def test_e2e_unavailable_lookup_blocks_work_and_keeps_landing_red(stack):
    service, sim, provider, clock, tmp_path = stack
    sim.producer_enabled = False  # the producer workflow never answers
    host = service.host(write_file=lambda p, d: pytest.fail("edit reached the workspace"))
    session = host.start_task(meta(task_id="task-down"))
    assert session.observation.reason == "result-timeout" and session.polls <= 12
    # ENFORCE is a real startup gate: a missing result is BLOCKED and no edit runs.
    assert host.preflight_verdict("task-down") == "blocked"
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("task-down", "x.py", b"")
    assert ("edit", "task-down") not in host.events
    post_exact_head_request(service, clock, HEAD)
    check, _ = run_ci(service, sim, clock, write_policy(tmp_path / "p"), head=HEAD)
    assert not check.passed and check.reason == "lookup-unavailable"

@pytest.mark.parametrize("stack", [False, True], indirect=True)
def test_routine_worker_requires_opt_in_and_verified_nonmaterial_receipt(stack):
    from dataclasses import replace

    service, sim, provider, _, tmp_path = stack
    # The opt-in nonmaterial route requires an actual complete negative read.
    # Do not let the default fixture's unrelated lesson cause an unverified
    # insufficient response for a completely unsignaled typo request.
    sim.notion.rows.clear()
    host = service.host(spawn_worker=plain_subprocess_spawner)
    assignment = replace(meta(task_id="routine"), task_reference="Fix a typo.", hints={})
    session = host.start_task(assignment)
    assert session.observation.result["status"] == "not-needed"
    script = stage_worker_script(tmp_path / "routine.py")
    proc, _server = host.spawn_worker("routine", [sys.executable, "-I", str(script)], prompt_binding="Fix the typo.")
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    report = json.loads(out)
    assert sim.posts == 1
    if service.config.allow_verified_nonmaterial_issue_start:
        assert report["first"]["admitted"] is True
        (prompt,) = provider.prompts
        assert "Fix the typo." in prompt and "Do not merge or push." in prompt
        assert GUIDANCE not in prompt
        assert len(sim.producer_runs) == 1 and sim.producer_runs[0]["selected"] == []
        assert sim.notion.queries  # independent assessment read was performed
    else:
        assert report["first"]["admitted"] is False
        assert report["first"]["reason"] == "one-shot-pilot-guidance-required"
        assert not provider.prompts


def test_worker_does_not_replace_a_changed_preflight_request(stack):
    service, sim, provider, _, tmp_path = stack
    host = service.host(spawn_worker=plain_subprocess_spawner)
    obs = host.start_task(meta(task_id="changed")).observation
    row = next(x for x in sim.comments if x["id"] == obs.request_comment_id)
    row["body"] += " "
    script = stage_worker_script(tmp_path / "changed.py")
    with pytest.raises(TaskNotStarted, match="task-preflight-not-admitted"):
        host.spawn_worker("changed", [sys.executable, "-I", str(script)], prompt_binding="Write the patch.")
    assert ("worker-spawned", "changed") not in host.events
    assert sim.posts == 1 and not provider.prompts and service.gateway.stats.receipts_issued == 0

@pytest.mark.parametrize("stack", ["strict"], indirect=True)
def test_strict_preflight_refuses_unavailable_result_before_work_or_edit(stack):
    from agent_os_execution_service.ckr6_production.host import TaskNotStarted

    service, sim, provider, _, _ = stack
    sim.producer_enabled = False
    written = []
    host = service.host(write_file=lambda *item: written.append(item))
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.run(meta(task_id="blocked"), lambda *_: written.append("work"))
    with pytest.raises(TaskNotStarted, match="^task-preflight-not-admitted$"):
        host.edit("blocked", "x.py", b"no")
    assert not written and not provider.prompts and sim.posts == 1


@pytest.mark.parametrize("stack", ["strict"], indirect=True)
def test_strict_preflight_admits_correlated_result_before_work(stack):
    service, sim, _, _, _ = stack
    edits = []
    host = service.host(write_file=lambda *item: edits.append(item))
    def work(h, session):
        assert session.observation.reason == "result-consumed"
        assert session.observation.result["request_comment_id"] == session.observation.request_comment_id
        h.edit(session.metadata.task_id, "x.py", b"ok")
    host.run(meta(task_id="allowed"), work)
    assert edits == [("x.py", b"ok")] and sim.posts == 1
