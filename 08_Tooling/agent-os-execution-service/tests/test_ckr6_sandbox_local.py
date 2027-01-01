"""Sandbox lifecycle using production evaluator and a simulated GitHub provider."""
import pytest

from ckr6_autonomy_cases import support as fixtures
from test_ckr6_autonomous_e2e import A, B, PR, APPROVAL_KEY, RECEIPT_KEY, registered, world
from agent_os_execution_service.ckr6_production.autonomous_dispatch import DurableHeadDispatcher
from agent_os_execution_service.ckr6_production.github_transport import GitHubTransportError
from agent_os_execution_service.ckr6_production.sandbox_local import REPO, LocalQualification, SandboxRead, is_sandbox_build, main


@pytest.fixture(autouse=True)
def sandbox_provider_binding(monkeypatch):
    monkeypatch.setattr(fixtures, "REPO", REPO)


def local(world, *, cls=LocalQualification):
    transport = SandboxRead(world.gh, repository=REPO, token_source=lambda: "read-token")
    return cls(queue=DurableHeadDispatcher(world.state / "heads.db"), store=world.store,
               transport=transport, metadata=world.host.assignment,
               approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY, clock=world.host._clock)


@pytest.mark.skipif(not is_sandbox_build(), reason="requires a separate sandbox-bound build")
def test_one_grant_two_real_evaluations_and_no_rewind(world):
    registered(world)
    outputs = []
    for head in (A, B):
        world.gh.head = head
        assert local(world).advance(PR, stage="produce") == {
            "state": "sealed-local-receipt", "head_sha": head}
        with pytest.raises(ValueError, match="head-not-latest-completed"):
            local(world).inspect(PR, head)
        result = local(world).advance(PR, stage="publish")
        assert result["state"] == "sandbox-verified-no-status"
        assert result["head_sha"] == head
        assert result["execution_authorized"] is False
        assert result["merge_authorized"] is False
        assert local(world).inspect(PR, head) == result  # new process objects
        outputs.append(result)
        world.tick()
    assert outputs[0]["receipt_digest"] != outputs[1]["receipt_digest"]
    world.gh.head = A
    with pytest.raises(ValueError, match="head-not-forward"):
        local(world).advance(PR, stage="produce")
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        local(world).inspect(PR, A)
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert world.gh.writes == [] and world.gh.dispatches == []


@pytest.mark.parametrize("method,path", [
    ("POST", "/repos/Blummer92/test-ckr/statuses/1"),
    ("GET", "/repos/Blummer92/agent-os/pulls/1"),
    ("GET", "/repos/Blummer92/test-ckr/../agent-os/pulls/1"),
    ("GET", "/repos/Blummer92/test-ckr/%2E%2E/agent-os/pulls/1"),
    ("GET", "/repos/Blummer92/test-ckr-other/pulls/1"),
])
def test_transport_refuses_before_credentials(world, method, path):
    transport = SandboxRead(world.gh, repository=REPO,
                            token_source=lambda: pytest.fail("looked up credential"))
    with pytest.raises(GitHubTransportError, match="sandbox-request-refused"):
        transport._call(method, path)


@pytest.mark.skipif(not is_sandbox_build(), reason="requires a separate sandbox-bound build")
def test_superseded_worker_cannot_commit_cursor(world, monkeypatch):
    from contextlib import contextmanager
    from test_ckr6_autonomous_e2e import ISSUE

    registered(world)
    assert local(world).advance(PR, stage="produce")["state"] == "sealed-local-receipt"
    verifier = local(world)
    actual_fence = verifier.queue.cursor_fence

    @contextmanager
    def supersede_before_local_commit(claim):
        world.gh.head = B
        verifier.queue.enqueue_current(transport=verifier.transport, repository=REPO,
                                       pr_number=PR, issue_number=ISSUE,
                                       now=int(world.host._clock().timestamp()))
        with actual_fence(claim):
            yield

    monkeypatch.setattr(verifier.queue, "cursor_fence", supersede_before_local_commit)
    with pytest.raises(ValueError, match="claim-stale"):
        verifier.advance(PR, stage="publish")
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    assert local(world).advance(PR, stage="produce")["head_sha"] == B
    assert local(world).advance(PR, stage="publish")["head_sha"] == B
    assert world.gh.writes == []


@pytest.mark.skipif(not is_sandbox_build(), reason="requires a separate sandbox-bound build")
def test_revoked_sandbox_grant_stops_read_and_poll(world):
    approval = registered(world)
    local(world).advance(PR, stage="produce")
    local(world).advance(PR, stage="publish")
    world.authorize(approval, active=False)
    with pytest.raises(ValueError, match="revoked"):
        local(world).inspect(PR, A)
    with pytest.raises(ValueError, match="revoked"):
        local(world).advance(PR, stage="produce")
    assert world.gh.writes == []



@pytest.mark.skipif(is_sandbox_build(), reason="requires the production-bound build")
def test_standalone_cli_refuses_production_build_before_reading_credentials(monkeypatch, capsys):
    from agent_os_execution_service.ckr6_production import sandbox_local

    monkeypatch.setattr(sandbox_local, "UrllibHttpClient",
                        lambda **_: pytest.fail("attempted to compose transport"))
    assert main(["bootstrap"]) == 1
    assert 'ckr6-sandbox-build-required' in capsys.readouterr().out


def test_sandbox_reads_owner_authorization_through_scoped_transport(world):
    from agent_os_execution_service.ckr6_production.owner_authorization import strict_owner_read_json
    from agent_os_execution_service.host_github_read_transport import HostGitHubReadTransport

    transport = SandboxRead(world.gh, repository=REPO, token_source=lambda: "read-token")
    reader = HostGitHubReadTransport(read_json=strict_owner_read_json(transport.read_json))
    source = reader.read_authorization_source(REPO, 4254)
    assert source.owner_login == "Blummer92"
    assert source.comments_complete
    assert world.gh.writes == []
