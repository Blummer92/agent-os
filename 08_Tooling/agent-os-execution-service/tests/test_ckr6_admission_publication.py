"""Host admission status: exact output, exact-head binding and recovery after a lost post."""
import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_mutation_gate as gate
from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production.admission_status import CONTEXT, AdmissionStatusWriter
from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
from agent_os_execution_service.ckr6_production.github_transport import GitHubTransportError
from test_ckr6_autonomous_e2e import (  # noqa: F401
    A, B, ISSUE, PR, REPO, WRITER, _admission_harness, _admission_rows, registered, world,
)

ADMIT = gate.GateDecision(True, gate.ADMITTED, operation="issue-start", status="sufficient")
DENY = gate.GateDecision(False, "ckr6-gate-request-missing")
ADMITTED_ROW = ("success", "ckr6 admitted: issue-start/sufficient")
DENIED_ROW = ("failure", "ckr6 blocked: ckr6-gate-request-missing")
ENABLED = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_ADMISSION_RECONCILE": "enabled",
           "AGENT_OS_CKR6_STATUS_TOKEN": "status-token"}


def _pull(**changes):
    return {"number": PR, "state": "open", "body": f"Part of #{ISSUE}", "draft": True,
            "head": {"sha": A, "ref": "branch", "repo": {"full_name": REPO}}, **changes}


# ------------------------------------------------------------ one verdict
class Host:
    """The service reads one publication needs, with every argument recorded."""

    posted = []

    def __init__(self, *, live=A, pulls=None, recorded=None, live_parent=ISSUE, link_error=None):
        self.live, self.recorded, self.reads, self.lookups = live, recorded, [], []
        self.live_parent, self.link_error = live_parent, link_error
        self.pulls = pulls or {}
        self._transport = SimpleNamespace(read_pull=self.read_pull)

    def read_pull(self, pr):
        value = self.pulls.get(pr, _pull(number=pr))
        if isinstance(value, Exception):
            raise value
        return value

    def read_live_head(self, pr):
        return self.read_live_binding(pr)[0]

    def read_live_binding(self, pr):
        self.reads.append(pr)
        return self.live, self.live_parent, self.link_error

    def read_admission_status(self, head):
        self.lookups.append(head)
        if Host.posted and Host.posted[-1][0] == head:
            return cli.admission_status(Host.posted[-1][1])
        return self.recorded


@pytest.fixture
def posts(monkeypatch):
    made = []

    def writer(env, *, head_sha):
        assert env["AGENT_OS_CKR6_STATUS_TOKEN"] == "status-token"

        def publish(decision):
            made.append((head_sha, decision))
            return cli.admission_status(decision)[0]
        return SimpleNamespace(publish=publish)

    monkeypatch.setattr(cli, "_admission_writer", writer)
    Host.posted = made
    return made


def _lines(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("decision,code,state", [(ADMIT, 0, "success"), (DENY, 1, "failure")])
def test_a_published_verdict_reports_its_full_binding(posts, capsys, decision, code, state):
    host = Host()
    assert cli._publish_verdict(host, ENABLED, gate.GateRun(decision, PR, A, ISSUE)) == code
    assert _lines(capsys) == [{"state": "published", "context": CONTEXT, "status_state": state,
                               "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
                               "decision": decision.as_dict()}]
    assert posts == [(A, decision)] and host.reads == [PR]


def test_a_moved_head_is_reported_and_never_posted(posts, capsys):
    assert cli._publish_verdict(Host(live=B), ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{"state": "not-published", "reason": "ckr6-admission-head-moved",
                               "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
                               "decision": ADMIT.as_dict()}]
    assert posts == []


def test_a_rejected_post_reports_the_transport_reason(monkeypatch, capsys):
    def publish(_decision):
        raise GitHubTransportError("github-rate-limited")

    monkeypatch.setattr(cli, "_admission_writer", lambda env, *, head_sha: SimpleNamespace(publish=publish))
    assert cli._publish_verdict(Host(), ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{"state": "not-published", "reason": "ckr6-admission-github-rate-limited",
                               "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
                               "decision": ADMIT.as_dict()}]


def test_an_unreadable_event_reports_the_gate_decision(tmp_path, capsys):
    event = tmp_path / "event.json"
    event.write_text("{}")
    assert cli._publish_admission(Host(), {}, str(event)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-event-invalid",
        "decision": gate.GateDecision(False, gate.EVENT_INVALID,
                                      detail="event carries no pull_request record").as_dict()}]


def test_protected_completion_refuses_a_proof_for_another_target():
    proof = SimpleNamespace(repository=REPO, pr_number=PR, issue_number=ISSUE, head_sha=A, status="sufficient")
    completion = cli._protected_completion(SimpleNamespace(verify_completed=lambda pr, head: proof))
    assert completion(REPO, PR, ISSUE, A) == "sufficient"
    for other in ((REPO + "x", PR, ISSUE, A), (REPO, PR + 1, ISSUE, A), (REPO, PR, ISSUE + 1, A),
                  (REPO, PR, ISSUE, B)):
        with pytest.raises(ValueError, match="^ckr6-aggregate-binding-mismatch$"):
            completion(*other)


def test_the_writer_uses_only_the_status_credential_and_bounded_http(monkeypatch):
    clients = []
    monkeypatch.setattr(cli, "UrllibHttpClient", lambda **options: clients.append(options))
    sources = []
    monkeypatch.setattr(cli, "env_token_source", sources.append)
    writer = cli._admission_writer({"AGENT_OS_CKR6_STATUS_TOKEN": "write", "GITHUB_TOKEN": "read"}, head_sha=A)
    assert writer.head_sha == A
    assert clients == [{"timeout": 30, "max_response_bytes": 4194304}]
    assert sources == [{"GITHUB_TOKEN": "write"}]
    for missing in ({}, {"AGENT_OS_CKR6_STATUS_TOKEN": " "}, {"AGENT_OS_CKR6_STATUS_TOKEN": 1}):
        with pytest.raises(cli.ConfigError, match="^agent_os_ckr6_status_token-missing$"):
            cli._admission_writer(missing, head_sha=A)


def test_an_invalid_writer_head_has_a_stable_reason():
    with pytest.raises(ValueError, match="^ckr6-admission-head-invalid$"):
        AdmissionStatusWriter(None, head_sha="main")


# --------------------------------------------------------------- the sweep
@pytest.fixture
def sweep(monkeypatch, posts):
    """Run ``_reconcile_admission`` with one fixed verdict per evaluated PR."""
    def run(host, outcomes, decision=ADMIT, env=ENABLED, run_pr=None, issue=ISSUE):
        def decide(argv, *, env, protected_completion, event_payload):
            assert argv == ["--repository", REPO] and env is not None
            pull = event_payload["pull_request"]
            assert protected_completion(REPO, PR, ISSUE, A) == "sufficient"
            return gate.GateRun(decision, run_pr or pull["number"], pull["head"]["sha"], issue)

        host.verify_completed = lambda pr, head: SimpleNamespace(
            repository=REPO, pr_number=pr, issue_number=ISSUE, head_sha=head, status="sufficient")
        monkeypatch.setattr(gate, "decide", decide)
        return cli._reconcile_admission(host, env, tuple(
            SimpleNamespace(pr_number=pr, state=state, head_sha=head) for pr, state, head in outcomes))
    return run


@pytest.mark.parametrize("state,head", [
    ("idle", None), ("coding-continuation-reconciled", A), ("completion-pending", A),
    ("verified-current-head", B),
])
def test_an_admitted_head_without_a_recorded_status_is_posted_on_any_later_sweep(sweep, posts, state, head):
    host = Host()
    assert sweep(host, [(PR, state, head)]) == 0
    assert posts == [(A, ADMIT)] and host.lookups == [A, A]  # recorded read + readback


@pytest.mark.parametrize("decision,recorded", [
    (ADMIT, ADMITTED_ROW), (DENY, DENIED_ROW), (DENY, None),
])
def test_a_recorded_or_unfinished_head_stays_silent(sweep, posts, capsys, decision, recorded):
    assert sweep(Host(recorded=recorded), [(PR, "idle", None)], decision) == 0
    assert posts == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("decision,recorded,code", [(DENY, ADMITTED_ROW, 1), (ADMIT, DENIED_ROW, 0)])
def test_a_changed_verdict_replaces_the_recorded_status(sweep, posts, decision, recorded, code):
    assert sweep(Host(recorded=recorded), [(PR, "withdrawn", A)], decision) == code
    assert posts == [(A, decision)]


def test_the_verified_transition_posts_without_reading_old_statuses(sweep, posts):
    host = Host(recorded=ADMITTED_ROW)
    assert sweep(host, [(PR, "verified-current-head", A)], DENY) == 1
    assert posts == [(A, DENY)] and host.lookups == [A]  # readback only, never the old row


def test_one_failing_target_never_stops_or_hides_the_others(sweep, posts, capsys):
    host = Host(pulls={PR + 1: _pull(number=PR + 1, state="closed"),
                       PR + 2: RuntimeError("private transport detail")})
    outcomes = [(PR + 1, "idle", None), (PR + 2, "idle", None), (PR, "idle", None)]
    assert sweep(host, outcomes) == 1
    failed, published = _lines(capsys)
    assert failed == {"state": "not-published", "reason": "ckr6-admission-unavailable", "pr_number": PR + 2}
    assert published["pr_number"] == PR and posts == [(A, ADMIT)]


def test_an_already_recorded_target_does_not_end_the_sweep(sweep, posts):
    host = Host()
    host.read_admission_status = lambda head: (
        DENIED_ROW if posts or not host.lookups.append(head) and len(host.lookups) == 1
        else ADMITTED_ROW)
    assert sweep(host, [(PR + 1, "idle", None), (PR, "idle", None)], DENY) == 1
    assert posts == [(A, DENY)] and len(host.lookups) == 2


def test_a_verdict_for_another_pull_request_is_never_posted(sweep, posts, capsys):
    assert sweep(Host(), [(PR, "idle", None)], run_pr=PR + 1) == 1
    assert _lines(capsys)[0]["reason"] == "ckr6-admission-unavailable" and posts == []


@pytest.mark.parametrize("mode", [None, "", "disabled"])
def test_the_sweep_is_off_unless_enabled(mode):
    env = {} if mode is None else {"AGENT_OS_CKR6_ADMISSION_RECONCILE": mode}
    assert cli._reconcile_admission(None, env, (SimpleNamespace(),)) == 0


def test_an_unknown_mode_has_a_stable_reason():
    with pytest.raises(cli.ConfigError, match="^agent_os_ckr6_admission_reconcile-invalid$"):
        cli._reconcile_admission(None, {"AGENT_OS_CKR6_ADMISSION_RECONCILE": "yes"}, ())


# ------------------------------------------- real service, fake GitHub only
def _host_sweep(world, monkeypatch, tmp_path):
    _admission_harness(world, monkeypatch, tmp_path)  # real writer path over FakeGitHub

    def run():
        world.tick()
        return cli._reconcile_admission(world.host, ENABLED, world.host.reconcile())
    return run


def test_a_lost_post_is_retried_once_and_a_revocation_replaces_it(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()  # the one verified transition; its admission post was lost
    run = _host_sweep(world, monkeypatch, tmp_path)
    assert _admission_rows(world, A) == []

    assert run() == 0
    rows = _admission_rows(world, A)
    assert [row["state"] for row in rows] == ["success"] and rows[0]["creator"]["login"] == WRITER
    assert run() == 0
    assert _admission_rows(world, A) == rows  # recorded, so never posted twice

    world.authorize(world.proposal(), active=False)
    run()
    assert _admission_rows(world, A)[0]["state"] == "failure"
    capsys.readouterr()


def test_a_status_from_another_account_is_not_a_recorded_admission(world, monkeypatch, tmp_path):
    registered(world)
    world.cycle()
    run = _host_sweep(world, monkeypatch, tmp_path)
    assert run() == 0
    recorded = world.host.read_admission_status(A)
    assert recorded == ("success", "ckr6 admitted: issue-start/not-needed")
    genuine = world.gh.statuses[A][0]
    for changed in ({"creator": {**genuine["creator"], "id": genuine["creator"]["id"] + 1}}, {"id": 0}):
        world.gh.statuses[A][0] = {**genuine, **changed}
        with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
            world.host.read_admission_status(A)
    world.gh.statuses[A] = []
    assert world.host.read_admission_status(A) is None  # verified absence only
    for unreadable in (None, [1]):
        monkeypatch.setattr(world.host._transport, "list_commit_statuses", lambda _head, r=unreadable: r)
        with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
            world.host.read_admission_status(A)


# ------------------------------------------------------------ live head read
@pytest.mark.parametrize("pull", [
    None, [], _pull(number=PR + 1), _pull(state="closed"), _pull(head=None), _pull(head="x"),
    _pull(head={}), _pull(head={"sha": None}), _pull(head={"sha": 1}), _pull(head={"sha": A[:-1]}),
    _pull(head={"sha": A.upper()}) if A.upper() != A else _pull(head={"sha": "A" * 40}),
])
def test_the_live_head_read_refuses_anything_but_one_open_exact_head(pull):
    service = object.__new__(Ckr6AutonomyService)
    service._transport = SimpleNamespace(read_pull=lambda pr: pull)
    with pytest.raises(ValueError, match="^ckr6-admission-live-head-unavailable$"):
        service.read_live_head(PR)


# ----------------------------------------------------------- gate evaluation
def _decide(payload, *extra, **options):
    return gate.decide(["--repository", REPO, *extra], env={}, event_payload=payload, **options)


@pytest.mark.parametrize("payload,detail", [
    ([], "event payload must be a mapping"),
    ({}, "event carries no pull_request record"),
    (_pull(number="1"), "event pull_request number must be a positive integer"),
    (_pull(number=0), "event pull_request number must be a positive integer"),
    (_pull(number=True), "event pull_request number must be a positive integer"),
    (_pull(head=None), "event pull_request carries no head record"),
    *[(_pull(head={**_pull()["head"], field: bad}), detail)
      for field, detail in (("sha", "event pull_request head sha must be non-empty exact text"),
                            ("ref", "event pull_request head ref must be non-empty exact text"))
      for bad in (None, 7, " ")],
    *[(_pull(head={**_pull()["head"], "repo": bad}),
       "event pull_request head repo must be exact owner/name text")
      for bad in (None, "text", {}, {"full_name": 7}, {"full_name": "no-owner"})],
])
def test_each_malformed_event_names_its_own_defect(payload, detail):
    pull = payload if isinstance(payload, list) or not payload else {"pull_request": payload}
    assert _decide(pull) == gate.GateRun(gate.GateDecision(False, gate.EVENT_INVALID, detail=detail))


@pytest.mark.parametrize("body,code", [
    ("no link", gate.ISSUE_LINK_MISSING), (f"Part of #{PR}", gate.ISSUE_LINK_AMBIGUOUS),
])
def test_an_unusable_issue_link_blocks_without_detail(body, code):
    # A1: the validated PR/head identity survives the link denial so
    # reconciliation can supersede a prior success on that exact head.
    assert _decide({"pull_request": _pull(body=body)}) == gate.GateRun(
        gate.GateDecision(False, code, detail=""), PR, A, None)


def test_the_pull_request_thread_override_requires_an_unlinked_draft():
    override = ("--issue-number", str(PR))
    ready = _decide({"pull_request": _pull(draft=False, body=None)}, *override)
    assert ready.decision == gate.GateDecision(
        False, gate.EVENT_INVALID, detail="PR-thread override requires a Draft")
    for number in (ISSUE, PR):
        linked = _decide({"pull_request": _pull(body=f"Part of #{number}")}, *override)
        assert linked.decision == gate.GateDecision(False, gate.ISSUE_LINK_AMBIGUOUS, detail="")


def test_the_evaluated_pull_request_reaches_the_gate_unchanged(monkeypatch):
    seen = {}
    monkeypatch.setattr(gate, "PaginatedIssueCommentReader",
                        lambda *, token_provider: token_provider.get_installation_token())
    monkeypatch.setattr(gate, "run_gate", lambda **kwargs: seen.update(kwargs) or DENY)
    monkeypatch.setattr(gate, "apply_direct_evidence", lambda decision, **_kwargs: decision)
    run = gate.decide(["--repository", REPO, "--allowed-actor", "someone"], env={"GITHUB_TOKEN": "read"},
                      event_payload={"pull_request": _pull(number=1)})
    assert run == gate.GateRun(DENY, 1, A, ISSUE)
    assert seen == {"reader": "read", "repository": REPO, "issue_number": ISSUE, "pr_number": 1,
                    "allowed_actor": "someone", "head_repository": REPO, "head_branch": "branch",
                    "head_sha": A}


def test_command_line_requires_event_and_repository_and_documents_them(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "500")
    with pytest.raises(SystemExit) as missing_event:
        gate.decide(["--repository", REPO], env={})
    assert missing_event.value.code == 2 and "required: --event" in capsys.readouterr().err
    with pytest.raises(SystemExit) as missing_repository:
        gate.decide([], env={}, event_payload={})
    assert missing_repository.value.code == 2 and "required: --repository" in capsys.readouterr().err
    with pytest.raises(SystemExit) as shown:
        gate.decide(["--help"], env={})
    assert shown.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    for expected in (
        "Fail-closed CKR6 mutation-boundary gate (landing only). options:",
        "--event EVENT Path to the GitHub event payload JSON --repository",
        "Explicit request thread. The trusted workflow may use the PR thread only after "
        "verifying the exact-file Draft grant. Without an override, one authoritative "
        "linked issue is required. --allowed-actor",
    ):
        assert expected in text


# Independent MStack/pstack regression: the GitHub status endpoint returns
# up to 100 rows per page. Absence in the first page is not complete absence.
def test_status_history_walks_past_first_page_before_revocation(sweep, posts):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    head = A
    later = [
        {"id": 1000 - n, "context": "unrelated-check",
         "state": "success", "description": "unrelated",
         "creator": {"login": WRITER, "type": "Bot", "id": 42}}
        for n in range(101)
    ]
    old = {"id": 1, "context": CONTEXT, "state": "success",
           "description": ADMITTED_ROW[1],
           "creator": {"login": WRITER, "type": "Bot", "id": 42}}
    pages = later + [old]
    client = GitHubRestTransport.__new__(GitHubRestTransport)
    client._repository = REPO
    calls = []
    def fetch(method, path):
        assert method == "GET" and f"/commits/{head}/statuses?" in path
        assert "per_page=100&page=" in path
        page = int(path.rsplit("page=", 1)[1])
        calls.append(page)
        return pages[(page - 1) * 100:page * 100]
    client._call = fetch
    read = GitHubRestTransport.list_commit_statuses(client, A)
    assert read[-1] == old and calls == [1, 2]
    service = SimpleNamespace(_writer_id=42, _writer=WRITER, _transport=client)
    observed = Ckr6AutonomyService._newest_written_status(service, A, CONTEXT)
    assert observed == ADMITTED_ROW
    assert sweep(Host(recorded=observed), [(PR, "withdrawn", A)], DENY) == 1
    assert posts == [(A, DENY)]


def test_full_status_history_bound_refuses_unprovable_absence():
    from agent_os_execution_service.ckr6_production.github_transport import (
        GitHubRestTransport, GitHubTransportError,
    )
    client = GitHubRestTransport.__new__(GitHubRestTransport)
    client._repository = REPO
    calls = []
    def fetch(method, path):
        page = int(path.rsplit("page=", 1)[1])
        calls.append(page)
        return [{"id": page * 100 + i, "context": "other"} for i in range(100)]
    client._call = fetch
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        GitHubRestTransport.list_commit_statuses(client, A)
    assert calls == list(range(1, 21))


def test_revoked_verdict_posts_failure_even_if_status_history_is_incomplete(sweep, posts):
    host = Host()
    def unknown(_head):
        raise GitHubTransportError("github-status-history-incomplete")
    host.read_admission_status = unknown
    assert sweep(host, [(PR, "withdrawn", A)], DENY) == 1
    assert posts == [(A, DENY)]



def test_incomplete_history_for_one_target_does_not_skip_later_denials(sweep, posts):
    """LL-6: regression for the exact mutmut break-vs-continue survivor.

    A denied target whose status history is unprovable must publish a new
    failure and then continue to independently reconcile the next PR.
    """
    host = Host()
    looked_up = []

    def unknown(head):
        looked_up.append(head)
        raise GitHubTransportError("github-status-history-incomplete")

    host.read_admission_status = unknown
    outcomes = [(PR + 1, "withdrawn", A), (PR, "withdrawn", A)]
    assert sweep(host, outcomes, DENY) == 1
    assert looked_up == [A, A, A, A]  # recorded read + readback per target
    assert posts == [(A, DENY), (A, DENY)]


def test_incomplete_status_history_never_publishes_a_success(sweep, posts):
    host = Host()
    def unknown(_head):
        raise GitHubTransportError("github-status-history-incomplete")
    host.read_admission_status = unknown
    assert sweep(host, [(PR, "idle", None)], ADMIT) == 1
    assert posts == []


# ------------------------------------- causal QA A1-A4 regressions (2026-12-30)
@pytest.mark.parametrize("body,link_error", [
    ("no link", None),
    (f"Part of #{ISSUE}\nPart of #{ISSUE + 1}", gate.ISSUE_LINK_AMBIGUOUS),
])
def test_a_changed_issue_link_supersedes_the_prior_success_once(sweep, posts, body, link_error):
    """A1: a link denial on the same live head replaces the stale success."""
    decision = gate.decide(["--repository", REPO], env={},
                           event_payload={"pull_request": _pull(body=body)}).decision
    host = Host(recorded=ADMITTED_ROW, live_parent=None, link_error=link_error)
    assert sweep(host, [(PR, "idle", None)], decision, issue=None) == 1
    assert posts == [(A, decision)]
    assert sweep(host, [(PR, "idle", None)], decision, issue=None) == 0  # recorded: no duplicate
    assert posts == [(A, decision)]


@pytest.mark.parametrize("sha", ["xyz", "A" * 40, A[:-1]])
def test_malformed_identity_stays_unbound_on_a_link_denial(sha):
    pull = _pull(body="no link", head={"sha": sha, "ref": "branch", "repo": {"full_name": REPO}})
    run = _decide({"pull_request": pull})
    assert run.pr_number is None and run.head_sha is None and run.issue_number is None
    assert run.decision.reason_code == gate.ISSUE_LINK_MISSING


@pytest.mark.parametrize("live_parent,link_error", [
    (None, None), (ISSUE + 1, None), (None, gate.ISSUE_LINK_AMBIGUOUS),
    (ISSUE, gate.EVENT_INVALID),
])
def test_parent_drift_after_evaluation_never_publishes_success(posts, capsys, live_parent, link_error):
    """A2: the final read compares the parent binding, not the SHA alone."""
    host = Host(live_parent=live_parent, link_error=link_error)
    assert cli._publish_verdict(host, ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-binding-changed",
        "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
        "decision": ADMIT.as_dict()}]
    assert posts == []


def test_pr_thread_override_binding_and_unbound_success(posts, capsys):
    assert cli._publish_verdict(Host(live_parent=None), ENABLED,
                                gate.GateRun(ADMIT, PR, A, PR)) == 0
    assert posts == [(A, ADMIT)]
    assert cli._publish_verdict(Host(live_parent=ISSUE), ENABLED,
                                gate.GateRun(ADMIT, PR, A, PR)) == 1
    assert cli._publish_verdict(Host(), ENABLED, gate.GateRun(ADMIT, PR, A)) == 1
    assert cli._publish_verdict(Host(), ENABLED, gate.GateRun(DENY, PR, A)) == 1
    assert posts == [(A, ADMIT)]
    assert [line["reason"] for line in _lines(capsys)[1:]] == ["ckr6-admission-binding-changed"] * 3


@pytest.mark.parametrize("body,expected", [
    (f"Part of #{ISSUE}", (A, ISSUE, None)),
    ("no link", (A, None, None)),
    (f"Part of #{ISSUE}\nPart of #{ISSUE + 1}", (A, None, gate.ISSUE_LINK_AMBIGUOUS)),
    (7, (A, None, gate.EVENT_INVALID)),
])
def test_live_binding_resolves_parent_from_the_same_read(body, expected):
    service = object.__new__(Ckr6AutonomyService)
    service._transport = SimpleNamespace(read_pull=lambda pr: _pull(body=body))
    assert service.read_live_binding(PR) == expected
    assert service.read_live_head(PR) == A


def _status_client(pages):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    client = GitHubRestTransport.__new__(GitHubRestTransport)
    client._repository = REPO
    client._call = lambda method, path: pages[int(path.rsplit("page=", 1)[1])]
    return client


@pytest.mark.parametrize("final", [
    [{"id": 1, "context": CONTEXT}],                      # duplicate across pages
    [{"id": 101, "context": CONTEXT}, {"id": 101, "context": "x"}],  # duplicate on final page
    [{"id": 0, "context": CONTEXT}],
    [{"id": True, "context": CONTEXT}],
    [{"context": CONTEXT}],
])
def test_final_page_status_ids_are_validated(final):
    """A3: a short final page cannot smuggle duplicate/malformed ids."""
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    pages = {1: [{"id": i, "context": "x"} for i in range(1, 101)], 2: final}
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        GitHubRestTransport.list_commit_statuses(_status_client(pages), A)


def test_short_clean_status_history_is_verified_absence():
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    rows = [{"id": 2, "context": "x"}, {"id": 1, "context": "y"}]
    assert GitHubRestTransport.list_commit_statuses(_status_client({1: rows}), A) == rows
    assert GitHubRestTransport.list_commit_statuses(_status_client({1: []}), A) == []


@pytest.mark.parametrize("rows,writer_id", [
    ([{"id": 2, "context": CONTEXT, "state": "success", "description": "s",
       "creator": {"login": "mallory", "type": "Bot", "id": 99}}], 42),          # wrong writer
    ([{"id": 2, "context": CONTEXT, "state": "success", "description": "s",
       "creator": {"login": WRITER, "type": "Bot", "id": 42}},
      {"id": 2, "context": CONTEXT, "state": "failure", "description": "s",
       "creator": {"login": WRITER, "type": "Bot", "id": 42}}], 42),             # duplicate id
    ([{"id": 2, "context": CONTEXT, "state": 7, "description": "s",
       "creator": {"login": WRITER, "type": "Bot", "id": 42}}], 42),             # malformed state
    ([], None),                                                                   # no writer identity
    (None, 42),                                                                   # unreadable history
])
def test_unknown_status_history_never_collapses_into_absence(rows, writer_id):
    service = SimpleNamespace(_writer_id=writer_id, _writer=WRITER,
                              _transport=SimpleNamespace(list_commit_statuses=lambda head: rows))
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        Ckr6AutonomyService._newest_written_status(service, A, CONTEXT)


def test_verified_absence_and_digest_readback_stay_false_not_unknown():
    service = object.__new__(Ckr6AutonomyService)
    service._writer_id, service._writer = 42, WRITER
    service._transport = SimpleNamespace(list_commit_statuses=lambda head: [
        {"id": 1, "context": "other", "state": "success", "description": "s",
         "creator": {"login": WRITER, "type": "Bot", "id": 42}}])
    assert service.read_admission_status(A) is None
    assert service.read_status(A, CONTEXT, "success", "0" * 64) is False
    service._transport = SimpleNamespace(list_commit_statuses=lambda head: (_ for _ in ()).throw(
        GitHubTransportError("github-status-history-incomplete")))
    assert service.read_status(A, CONTEXT, "success", "0" * 64) is False


def test_identical_role_credentials_are_refused_without_logging_them():
    with pytest.raises(cli.ConfigError, match="^agent_os_ckr6_status_token-not-distinct$"):
        cli._admission_writer(
            {"AGENT_OS_CKR6_STATUS_TOKEN": "same", "GITHUB_TOKEN": " same "}, head_sha=A)
    writer = cli._admission_writer(
        {"AGENT_OS_CKR6_STATUS_TOKEN": "write", "GITHUB_TOKEN": " "}, head_sha=A)
    assert writer.head_sha == A


@pytest.mark.parametrize("recorded", [None, DENIED_ROW])
def test_unconfirmed_publication_is_not_reported_as_published(posts, capsys, recorded):
    """A4: a post with no matching stored writer row stays unconfirmed."""
    host = Host(recorded=recorded)
    host.read_admission_status = lambda head: recorded
    assert cli._publish_verdict(host, ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-unconfirmed",
        "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
        "decision": ADMIT.as_dict()}]
    assert posts == [(A, ADMIT)]  # exactly one post, never a blind retry


def test_readback_from_another_writer_is_unconfirmed(posts, capsys):
    host = Host()
    def unknown(head):
        raise GitHubTransportError("github-status-history-incomplete")
    host.read_admission_status = unknown
    assert cli._publish_verdict(host, ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-unconfirmed",
        "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
        "decision": ADMIT.as_dict()}]
    assert posts == [(A, ADMIT)]


@pytest.mark.parametrize("status_id", [None, 0, -1, True, "7"])
def test_writer_requires_a_positive_status_id(status_id):
    writer = AdmissionStatusWriter(
        SimpleNamespace(create_commit_status=lambda *a, **k: status_id), head_sha=A)
    with pytest.raises(ValueError, match="^ckr6-admission-unconfirmed$"):
        writer.publish(ADMIT)
    writer = AdmissionStatusWriter(
        SimpleNamespace(create_commit_status=lambda *a, **k: 7), head_sha=A)
    assert writer.publish(ADMIT) == "success"


@pytest.mark.parametrize("record", [
    {"id": 7, "state": "failure", "context": CONTEXT, "description": "d"},
    {"id": 7, "state": "success", "context": "other", "description": "d"},
    {"id": 7, "state": "success", "context": CONTEXT, "description": "other"},
    {"id": 0, "state": "success", "context": CONTEXT, "description": "d"},
])
def test_transport_confirms_the_echoed_status_record(record):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    client = _status_client({})
    client._call = lambda method, path, payload, expect: record
    with pytest.raises(GitHubTransportError, match="^github-(status-unconfirmed|identifier-invalid)$"):
        GitHubRestTransport.create_commit_status(
            client, A, state="success", context=CONTEXT, description="d")
    client._call = lambda method, path, payload, expect: {
        "id": 7, "state": "success", "context": CONTEXT, "description": "d"}
    assert GitHubRestTransport.create_commit_status(
        client, A, state="success", context=CONTEXT, description="d") == 7


def test_writer_reads_the_exact_role_credential_keys():
    """Kill env-key/default mutants: distinctness must consult GITHUB_TOKEN."""
    calls = []

    class RecordingEnv(dict):
        def get(self, key, default=None):
            calls.append((key, default))
            return super().get(key, default)

    env = RecordingEnv({"AGENT_OS_CKR6_STATUS_TOKEN": "write", "GITHUB_TOKEN": "read"})
    assert cli._admission_writer(env, head_sha=A).head_sha == A
    assert ("AGENT_OS_CKR6_STATUS_TOKEN", None) in calls
    assert ("GITHUB_TOKEN", "") in calls
    # A non-text read credential is not a distinctness match.
    writer = cli._admission_writer(
        {"AGENT_OS_CKR6_STATUS_TOKEN": "write", "GITHUB_TOKEN": 7}, head_sha=A)
    assert writer.head_sha == A


@pytest.mark.parametrize("creator", [
    {"login": WRITER, "type": "User", "id": 42},
    {"login": WRITER, "type": "Bot", "id": "42"},
    {"login": WRITER, "type": "Bot"},
    "mallory",
])
def test_newest_status_pins_the_full_writer_identity(creator):
    rows = [{"id": 2, "context": CONTEXT, "state": "success", "description": "s",
             "creator": creator}]
    service = SimpleNamespace(_writer_id=42, _writer=WRITER,
                              _transport=SimpleNamespace(list_commit_statuses=lambda head: rows))
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        Ckr6AutonomyService._newest_written_status(service, A, CONTEXT)


def test_newest_status_requires_text_description():
    rows = [{"id": 2, "context": CONTEXT, "state": "success", "description": 7,
             "creator": {"login": WRITER, "type": "Bot", "id": 42}}]
    service = SimpleNamespace(_writer_id=42, _writer=WRITER,
                              _transport=SimpleNamespace(list_commit_statuses=lambda head: rows))
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        Ckr6AutonomyService._newest_written_status(service, A, CONTEXT)


def test_writer_value_error_is_unconfirmed_not_published(monkeypatch, capsys):
    def publish(_decision):
        raise ValueError("ckr6-admission-unconfirmed")
    monkeypatch.setattr(cli, "_admission_writer",
                        lambda env, *, head_sha: SimpleNamespace(publish=publish))
    assert cli._publish_verdict(Host(), ENABLED, gate.GateRun(ADMIT, PR, A, ISSUE)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-unconfirmed",
        "pr_number": PR, "head_sha": A, "issue_number": ISSUE,
        "decision": ADMIT.as_dict()}]


# --------------------------------- negative-lane survivor killers (run 52694578846)
def test_live_binding_parent_equal_to_pr_is_ambiguous():
    service = object.__new__(Ckr6AutonomyService)
    service._transport = SimpleNamespace(read_pull=lambda pr: _pull(body=f"Part of #{PR}"))
    assert service.read_live_binding(PR) == (A, None, gate.ISSUE_LINK_AMBIGUOUS)


@pytest.mark.parametrize("bad_id", [0, -1, "2", True, None])
def test_newest_status_requires_positive_int_ids(bad_id):
    rows = [{"id": bad_id, "context": CONTEXT, "state": "success", "description": "s",
             "creator": {"login": WRITER, "type": "Bot", "id": 42}}]
    service = SimpleNamespace(_writer_id=42, _writer=WRITER,
                              _transport=SimpleNamespace(list_commit_statuses=lambda head: rows))
    with pytest.raises(GitHubTransportError, match="^github-status-history-incomplete$"):
        Ckr6AutonomyService._newest_written_status(service, A, CONTEXT)


@pytest.mark.parametrize("kwargs", [
    {"sha": 7}, {"sha": "xyz"}, {"state": "green"}, {"context": 7}, {"context": ""},
    {"description": 7}, {"description": ""}, {"description": "x" * 141},
])
def test_create_commit_status_validates_every_field(kwargs):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    client = _status_client({})
    client._call = lambda *a, **k: pytest.fail("invalid status must not be posted")
    call = {"sha": A, "state": "success", "context": CONTEXT, "description": "d", **kwargs}
    with pytest.raises(GitHubTransportError, match="^github-status-invalid$"):
        GitHubRestTransport.create_commit_status(client, **call)


@pytest.mark.parametrize("description", ["x", "x" * 140])
def test_create_commit_status_accepts_description_bounds(description):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    client = _status_client({})
    client._call = lambda method, path, payload, expect: {
        "id": 7, "state": "success", "context": CONTEXT, "description": description}
    assert GitHubRestTransport.create_commit_status(
        client, A, state="success", context=CONTEXT, description=description) == 7


@pytest.mark.parametrize("sha", [7, "xyz", A.upper()])
def test_list_commit_statuses_validates_sha(sha):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    with pytest.raises(GitHubTransportError, match="^github-identifier-invalid$"):
        GitHubRestTransport.list_commit_statuses(_status_client({1: []}), sha)


@pytest.mark.parametrize("batch", [
    {"id": 1}, [{"id": i} for i in range(1, 102)], [{"id": 1}, "row"],
])
def test_list_commit_statuses_validates_batch_shape(batch):
    from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
    with pytest.raises(GitHubTransportError, match="^github-response-invalid$"):
        GitHubRestTransport.list_commit_statuses(_status_client({1: batch}), A)


def test_admitted_link_reason_without_issue_never_publishes(posts, capsys):
    decision = gate.GateDecision(True, gate.ISSUE_LINK_MISSING)
    host = Host(live_parent=None)
    assert cli._publish_verdict(host, ENABLED, gate.GateRun(decision, PR, A)) == 1
    assert _lines(capsys) == [{
        "state": "not-published", "reason": "ckr6-admission-binding-changed",
        "pr_number": PR, "head_sha": A, "issue_number": None,
        "decision": decision.as_dict()}]
    assert posts == []
