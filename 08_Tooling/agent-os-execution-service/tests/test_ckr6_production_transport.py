"""Production GitHub transport at the HTTP seam (mock HTTP + real loopback TLS), no FakeGitHub."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_model_gateway.admission import Ckr6Admitter
from agent_os_execution_service.ckr6_model_gateway.contract import GatewayConfig, StopBoundary, Trace
from agent_os_execution_service.ckr6_production.github_transport import (
    GitHubRestTransport, GitHubTransportError, env_token_source,
)
from agent_os_execution_service.ckr6_production.http import HttpResponse, HttpTransportError, UrllibHttpClient

from ckr6_github_api_sim import GitHubApiSim, LoopbackRewrite, SimHttpClient
from ckr6_tls_server import CA_FILE, tls_server
from ckr_v2_fixtures import FakeClock, PagedNotion, issue_start, lesson

TOKEN = "ghs_test_token"
REPO = "Blummer92/agent-os"


def make(sim=None, token=TOKEN):
    clock = FakeClock()
    sim = sim or GitHubApiSim(clock, notion=PagedNotion([lesson()]))
    transport = GitHubRestTransport(SimHttpClient(sim), repository=REPO,
                                    token_source=env_token_source({"GITHUB_TOKEN": token}))
    return clock, sim, transport


class Scripted:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers, body=None):
        self.calls.append((method, url, dict(headers), body))
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def scripted_transport(*responses):
    http = Scripted(*responses)
    return http, GitHubRestTransport(http, repository=REPO, token_source=lambda: TOKEN)


def test_post_is_one_request_with_auth_and_independent_readback():
    _, sim, t = make()
    cid = t.post_comment(4026, "hello")
    record = t.read_comment(cid)
    assert record["body"] == "hello" and sim.posts == 1
    assert sim.requests == [("GET", "/user"), ("POST", f"/repos/{REPO}/issues/4026/comments"),
                            ("GET", f"/repos/{REPO}/issues/comments/{cid}")]


@pytest.mark.parametrize("status, headers, code", [
    (500, {}, "github-unavailable"), (503, {}, "github-unavailable"),
    (429, {}, "github-rate-limited"), (403, {"x-ratelimit-remaining": "0"}, "github-rate-limited"),
    (403, {}, "github-unauthorized"), (401, {}, "github-unauthorized"),
    (302, {"location": "https://evil.example/"}, "github-redirect-refused"),
    (404, {}, "github-not-found"), (422, {}, "github-unexpected-status"),
])
def test_failed_post_is_bounded_and_never_retried(status, headers, code):
    http, t = scripted_transport(
        HttpResponse(200, {}, b'{"id":32861845,"login":"Blummer92"}'), HttpResponse(status, headers, b"{}"),
    )
    with pytest.raises(GitHubTransportError, match=code):
        t.post_comment(4026, "body")
    assert [call[0] for call in http.calls] == ["GET", "POST"]


@pytest.mark.parametrize("field,value", [("id", 7), ("login", "not-the-owner")])
def test_task_start_transport_refuses_an_unverified_actor_before_post(field, value):
    _, sim, transport = make()
    sim.authenticated_actor[field] = value
    with pytest.raises(GitHubTransportError, match="github-request-actor-untrusted"):
        transport.post_issue_comment(REPO, 4026, "body")
    assert sim.requests == [("GET", "/user")]
    assert sim.posts == 0


def test_task_start_post_reuses_the_credential_it_verified():
    http = Scripted(
        HttpResponse(200, {}, b'{"id":32861845,"login":"Blummer92"}'),
        HttpResponse(201, {}, b'{"id":99}'),
    )
    tokens = iter((TOKEN, "unverified-rotated-token"))
    transport = GitHubRestTransport(http, repository=REPO, token_source=lambda: next(tokens))
    assert transport.post_comment(4026, "body") == 99
    assert [(method, headers["Authorization"]) for method, _, headers, _ in http.calls] == [
        ("GET", "Bearer " + TOKEN), ("POST", "Bearer " + TOKEN),
    ]


def test_transport_errors_carry_finite_codes_and_never_the_token():
    http, t = scripted_transport(HttpTransportError("http-timeout"), HttpResponse(200, {}, b"not json"))
    with pytest.raises(GitHubTransportError) as first:
        t.read_issue(1)
    with pytest.raises(GitHubTransportError) as second:
        t.read_issue(1)
    assert first.value.reason_code == "github-timeout" and second.value.reason_code == "github-response-invalid"
    for text in (str(first.value), str(second.value), repr(t)):
        assert TOKEN not in text
    assert http.calls[0][2]["Authorization"] == "Bearer " + TOKEN


def test_missing_token_fails_before_any_request():
    http = Scripted()
    t = GitHubRestTransport(http, repository=REPO, token_source=env_token_source({"GITHUB_TOKEN": " "}))
    with pytest.raises(GitHubTransportError, match="github-token-unavailable"):
        t.read_issue(1)
    assert http.calls == []


def test_identifiers_repository_and_pages_are_bounded():
    _, _, t = make()
    for bad in (0, -1, True, "1"):
        with pytest.raises(GitHubTransportError, match="github-identifier-invalid"):
            t.read_comment(bad)
    with pytest.raises(GitHubTransportError, match="github-repository-not-allowed"):
        t.list_issue_comments("evil/agent-os", 4026)
    with pytest.raises(GitHubTransportError, match="github-page-out-of-bounds"):
        t.read_comment_page(4026, 51)


def test_readback_id_mismatch_is_refused():
    http, t = scripted_transport(HttpResponse(200, {}, json.dumps({"id": 2}).encode()))
    with pytest.raises(GitHubTransportError, match="github-readback-id-mismatch"):
        t.read_comment(1)


def test_listing_paginates_completely_and_rejects_duplicate_ids():
    page = [{"id": i} for i in range(1, 101)]
    http, t = scripted_transport(
        HttpResponse(200, {}, json.dumps(page).encode()),
        HttpResponse(200, {}, json.dumps([{"id": 101}]).encode()),
        HttpResponse(200, {}, json.dumps(page).encode()),
        HttpResponse(200, {}, json.dumps([{"id": 101}]).encode()),
    )
    assert len(t.list_issue_comments(REPO, 7)) == 101 and len(http.calls) == 4
    http, t = scripted_transport(HttpResponse(200, {}, json.dumps(page).encode()),
                                 HttpResponse(200, {}, json.dumps([{"id": 5}]).encode()))
    with pytest.raises(GitHubTransportError, match="github-comment-population-incomplete"):
        t.list_issue_comments(REPO, 7)


def test_listing_never_exceeds_the_page_bound():
    full = HttpResponse(200, {}, b"[]")
    pages = [HttpResponse(200, {}, json.dumps([{"id": p * 1000 + i} for i in range(100)]).encode())
             for p in range(1, 51)]
    http, t = scripted_transport(*pages, full)
    with pytest.raises(GitHubTransportError, match="github-comment-population-incomplete"):
        t.list_issue_comments(REPO, 7)
    assert len(http.calls) == 50


# ------------------------------------------------- Ckr6Admitter over real transport
def admitter(clock, transport):
    cfg = GatewayConfig(allowed_repositories=(REPO,), request_author_login="Blummer92")
    return Ckr6Admitter(transport, cfg, clock, clock.sleep)


def test_admitter_over_production_transport_admits_real_producer_result():
    clock, sim, t = make()
    proof, result = admitter(clock, t).admit(issue_start(), Trace(clock))
    assert proof.result_status == "sufficient" and result["selected_lesson_ids"] == ["LL-1"]
    assert sim.posts == 1


@pytest.mark.parametrize("field, value, reason", [
    ("body", "/agent-os ckr6 {}", "request-readback-mismatch:body"),
    ("updated_at", "2030-01-01T00:00:00Z", "request-readback-mismatch:edited"),
    ("user", {"login": "mallory", "id": 1, "type": "User"}, "request-readback-mismatch:author"),
])
def test_readback_mismatch_and_hidden_edit_stop(field, value, reason):
    clock, sim, t = make()

    def tamper(kind, rec):
        if kind == "get_comment" and rec["user"]["login"] == "Blummer92":
            rec[field] = value
        return rec
    sim.tamper = tamper
    with pytest.raises(StopBoundary, match=reason):
        admitter(clock, t).admit(issue_start(), Trace(clock))


def test_clock_skew_stops():
    clock, sim, t = make()
    real_add = sim.add_comment

    def skewed(issue, body, **kw):
        kw.setdefault("created", clock() - timedelta(seconds=600))
        return real_add(issue, body, **kw)
    sim.add_comment = skewed
    with pytest.raises(StopBoundary, match="request-readback-mismatch:clock-skew"):
        admitter(clock, t).admit(issue_start(), Trace(clock))


def test_result_edited_between_selection_and_reread_stops():
    clock, sim, t = make()
    state = {"lists": 0}

    def tamper(kind, rec):
        if kind == "list" and rec["user"]["login"] == bridge.CKR6_PRODUCER_LOGIN:
            state["lists"] += 1
            if state["lists"] > 1:  # the independent reread sees a different result body
                rec["body"] = rec["body"].replace('"sufficient"', '"insufficient"')
        return rec
    sim.tamper = tamper
    with pytest.raises(StopBoundary, match="result-reread-mismatch|result-rejected"):
        admitter(clock, t).admit(issue_start(), Trace(clock))


def test_transport_failure_during_reread_is_a_stop_not_an_escape():
    clock, sim, t = make()
    seen = {"result": False}
    real = t.list_issue_comments

    def flaky(repo, issue):
        if seen["result"]:  # the independent reread after selection fails at the transport
            raise GitHubTransportError("github-unavailable")
        comments = real(repo, issue)
        seen["result"] = any(c["user"]["login"] == bridge.CKR6_PRODUCER_LOGIN for c in comments)
        return comments
    t.list_issue_comments = flaky
    with pytest.raises(StopBoundary, match="result-reread-mismatch"):
        admitter(clock, t).admit(issue_start(), Trace(clock))


def test_rate_limited_post_is_a_terminal_stop_with_no_retry():
    clock, sim, t = make()
    sim.fail_next["post"] = 403
    with pytest.raises(StopBoundary, match="ingress-post-failed"):
        admitter(clock, t).admit(issue_start(), Trace(clock))
    assert sim.posts == 0 and [r for r in sim.requests if r[0] == "POST"] == [("POST", f"/repos/{REPO}/issues/4026/comments")]


def test_real_tls_loopback_transport_round_trip():
    clock = FakeClock()
    sim = GitHubApiSim(clock, notion=PagedNotion([lesson()]))
    with tls_server(sim.route) as base:
        http = LoopbackRewrite(UrllibHttpClient(timeout=5, max_response_bytes=1 << 20, ca_file=CA_FILE), base)
        t = GitHubRestTransport(http, repository=REPO, token_source=lambda: TOKEN)
        proof, _ = admitter(clock, t).admit(issue_start(), Trace(clock))
    assert proof.result_status == "sufficient" and sim.posts == 1


@pytest.mark.parametrize("flag", sorted(bridge._AUTHORITY_FLAGS))
def test_decision_backstop_refuses_authority_even_when_r07_would_admit(flag):
    """ckr6_result_admits_boundary does not inspect authority flags; the admitter's own
    decision step must, independently of the upstream selector that normally rejects first."""
    clock, sim, t = make()
    a = admitter(clock, t)
    proof, result = a.admit(issue_start(), Trace(clock))
    forged = {**result, flag: True}
    assert bridge.ckr6_result_admits_boundary(forged)  # the shared predicate alone would admit
    with pytest.raises(StopBoundary, match="authority-flag-missing-or-nonfalse"):
        a._decide(issue_start(), forged, True, True, Trace(clock))


def test_read_pull_commits_pages_and_fails_closed_on_shape():
    body = json.dumps([{"commit": {"message": "x"}}]).encode()
    http, t = scripted_transport(HttpResponse(200, {}, body))
    assert t.read_pull_commits(4533, 1) == [{"commit": {"message": "x"}}]
    assert http.calls[0][1].endswith(f"/repos/{REPO}/pulls/4533/commits?per_page=100&page=1")
    _, t = scripted_transport(HttpResponse(200, {}, b'{"not": "a list"}'))
    with pytest.raises(GitHubTransportError, match="github-response-invalid"):
        t.read_pull_commits(4533, 1)
    with pytest.raises(GitHubTransportError, match="github-page-out-of-bounds"):
        t.read_pull_commits(4533, 0)
