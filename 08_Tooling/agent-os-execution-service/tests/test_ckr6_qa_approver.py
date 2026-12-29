"""Adversarial tests for the QA-verdict approver (F-01 slice 2, D2/E1).

Synthetic and offline. The approval is a machine projection of the
signed QA verdict, never human review; these tests prove it is
reachable only from a verified signed pass at the exact live head and
that stale own approvals are dismissed on contradiction or head move.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production.qa_approver import (
    IndependentQAApprover,
)
from agent_os_execution_service.ckr6_production.qa_status_publisher import (
    decide_qa_verdict,
)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
PR = 4267
TASK = "task-qa-1"
LOGIN = "agent-os-qa-approver[bot]"


def outcome(verdict="pass", **overrides):
    fields = {"assignment_id": TASK, "pr_number": PR, "head_sha": HEAD,
              "qa_verdict": verdict, "qa_evidence_id": "qa-run:456.1:789"}
    fields.update(overrides)
    return SimpleNamespace(**fields)


def digest_for(verdict_outcome, head=HEAD):
    return decide_qa_verdict(lambda pr: TASK, lambda task: verdict_outcome,
                             PR, head)[2]


def own_review(review_id=7, *, commit_id=HEAD, digest=None, state="APPROVED",
               login=LOGIN):
    body = ("Independent QA verdict projection (report-only): signed QA pass "
            f"at exact head {commit_id}. qa-verdict-projection "
            f"sha256:{digest or digest_for(outcome())}")
    return {"id": review_id, "state": state, "commit_id": commit_id,
            "body": body, "user": {"login": login}}


class FakePorts:
    def __init__(self, *, assignment=TASK, verdict=outcome(), head=HEAD,
                 reviews=(), post_error=None, dismiss_error=None,
                 heads=None, list_error=None):
        self.assignment, self.verdict, self.head = assignment, verdict, head
        self.heads = list(heads) if heads is not None else None
        self.reviews = list(reviews)
        self.post_error, self.dismiss_error = post_error, dismiss_error
        self.list_error = list_error
        self.posted, self.dismissed = [], []

    def approver(self):
        return IndependentQAApprover(
            resolve_assignment=lambda pr: self.assignment,
            read_outcome=lambda task: self.verdict,
            read_live_head=self._live_head,
            list_reviews=self._list,
            post_review=self._post, dismiss_review=self._dismiss,
            approver_login=LOGIN)

    def _live_head(self, pr):
        if self.heads is not None:
            return self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
        return self.head

    def _list(self, pr):
        if self.list_error is not None:
            raise self.list_error
        return list(self.reviews)

    def _post(self, pr, commit_id, event, body):
        if self.post_error is not None:
            # Simulate a POST that landed despite the error when asked.
            if getattr(self.post_error, "landed", False):
                self.reviews.append(own_review(99, commit_id=commit_id))
            raise self.post_error
        self.posted.append((pr, commit_id, event, body))
        self.reviews.append(own_review(100 + len(self.posted),
                                        commit_id=commit_id))

    def _dismiss(self, pr, review_id, message):
        if self.dismiss_error is not None:
            if getattr(self.dismiss_error, "landed", False):
                self.reviews = [r for r in self.reviews if r["id"] != review_id]
            raise self.dismiss_error
        self.dismissed.append((pr, review_id, message))
        self.reviews = [r for r in self.reviews if r["id"] != review_id]


def approve(ports, **kwargs):
    return ports.approver().approve(PR, **kwargs)


# ------------------------------------------------------------------ approve

def test_signed_pass_approves_exact_head_with_honest_body():
    ports = FakePorts()
    result = approve(ports)
    assert result.action == "approved" and result.posted, result
    pr, commit_id, event, body = ports.posted[0]
    assert (pr, commit_id, event) == (PR, HEAD, "APPROVE")
    assert "machine projection" in body and "not independent human review" in body
    assert HEAD in body


def test_double_approve_is_noop():
    ports = FakePorts(reviews=[own_review()])
    result = approve(ports)
    assert result.action == "already-approved" and not ports.posted, result


def test_conflicting_own_approval_at_head_refused():
    ports = FakePorts(reviews=[own_review(digest="0" * 16)])
    result = approve(ports)
    assert result.action == "refused" and not ports.posted, result
    assert "conflicting" in result.reason


def test_foreign_approval_does_not_block_or_count():
    ports = FakePorts(reviews=[own_review(login="someone-else[bot]")])
    result = approve(ports)
    assert result.action == "approved" and len(ports.posted) == 1, result


def test_head_move_race_refuses():
    ports = FakePorts(heads=[HEAD, OTHER_HEAD])
    result = approve(ports)
    assert result.action == "refused" and result.reason == "head-moved"
    assert not ports.posted


def test_unknown_post_reconciled_by_readback():
    error = RuntimeError("boom")
    error.landed = True
    ports = FakePorts(post_error=error)
    result = approve(ports)
    assert result.action == "approved" and result.posted, result
    assert result.reason == "post-reconciled-by-readback"


def test_unknown_post_not_landed_refused():
    ports = FakePorts(post_error=RuntimeError("boom"))
    result = approve(ports)
    assert result.action == "refused" and result.reason == "post-outcome-unknown"


def test_dry_run_posts_nothing():
    ports = FakePorts()
    result = approve(ports, dry_run=True)
    assert result.action == "would-approve" and not ports.posted, result


# ------------------------------------------------------------------ withhold

@pytest.mark.parametrize("verdict,assignment", [
    (outcome("fail"), TASK),
    (None, TASK),                                    # absent/refused/stale
    (outcome(head_sha=OTHER_HEAD), TASK),            # wrong head
    (outcome(pr_number=9999), TASK),                 # wrong PR
    (outcome(assignment_id="other-task"), TASK),     # wrong assignment
    (outcome("cancelled"), TASK),
    (outcome(), None),                               # no assignment (D3)
])
def test_non_pass_withholds(verdict, assignment):
    ports = FakePorts(verdict=verdict, assignment=assignment)
    result = approve(ports)
    assert result.action == "withheld" and not ports.posted, result


def test_signed_fail_dismisses_stale_own_approval():
    ports = FakePorts(verdict=outcome("fail"), reviews=[own_review()])
    result = approve(ports)
    assert result.action == "dismissed" and ports.dismissed, result
    assert not ports.posted and ports.reviews == []


def test_head_move_dismisses_old_head_approval_then_approves_new():
    # Verdict now binds the new head; old approval is stale.
    ports = FakePorts(head=OTHER_HEAD,
                      verdict=outcome(head_sha=OTHER_HEAD),
                      reviews=[own_review(commit_id=HEAD)])
    result = approve(ports)
    assert result.action == "approved", result
    assert ports.dismissed and ports.posted[0][1] == OTHER_HEAD


def test_dismiss_unknown_outcome_reconciled():
    error = RuntimeError("boom")
    error.landed = True
    ports = FakePorts(verdict=outcome("fail"), reviews=[own_review()],
                      dismiss_error=error)
    result = approve(ports)
    assert result.action == "dismissed", result


def test_dismiss_unknown_not_landed_reported():
    ports = FakePorts(verdict=outcome("fail"), reviews=[own_review()],
                      dismiss_error=RuntimeError("boom"))
    result = approve(ports)
    assert result.action == "dismiss-outcome-unknown", result


def test_review_listing_unavailable_refuses():
    ports = FakePorts(list_error=RuntimeError("boom"))
    result = approve(ports)
    assert result.action == "refused" and not ports.posted, result


def test_dry_run_would_dismiss_posts_nothing():
    ports = FakePorts(verdict=outcome("fail"), reviews=[own_review()])
    result = approve(ports, dry_run=True)
    assert result.action == "would-dismiss" and not ports.dismissed, result


@pytest.mark.parametrize("login", ["", "agent-os-qa-approver", "not a login"])
def test_unconfigured_approver_login_refused(login):
    ports = FakePorts()
    with pytest.raises(ValueError, match="qa-approver-login-invalid"):
        IndependentQAApprover(
            resolve_assignment=lambda pr: TASK,
            read_outcome=lambda task: outcome(),
            read_live_head=lambda pr: HEAD,
            list_reviews=lambda pr: [], post_review=ports._post,
            dismiss_review=ports._dismiss, approver_login=login)


def test_invalid_pr_refused():
    assert FakePorts().approver().approve(0).action == "refused"


# ------------------------------------------------------- transport + CLI wiring

def test_transport_review_endpoints_are_exact():
    import json as _json
    from agent_os_execution_service.ckr6_production.github_transport import (
        GitHubRestTransport)
    from agent_os_execution_service.ckr6_production.http import HttpResponse

    calls = []

    class FakeHttp:
        def request(self, method, url, *, headers, body=None):
            calls.append((method, url, _json.loads(body) if body else None))
            payload = [] if method == "GET" else {"id": 5}
            return HttpResponse(200, {}, _json.dumps(payload).encode())

    transport = GitHubRestTransport(
        FakeHttp(), repository="Blummer92/agent-os",
        token_source=lambda: "synthetic")
    assert transport.list_pull_reviews(PR) == []
    transport.create_pull_review(PR, commit_id=HEAD, event="APPROVE", body="b")
    transport.dismiss_pull_review(PR, 5, message="m")
    assert calls == [
        ("GET", f"https://api.github.com/repos/Blummer92/agent-os/pulls/{PR}"
                "/reviews?per_page=100&page=1", None),
        ("POST", f"https://api.github.com/repos/Blummer92/agent-os/pulls/{PR}"
                 "/reviews",
         {"commit_id": HEAD, "event": "APPROVE", "body": "b"}),
        ("PUT", f"https://api.github.com/repos/Blummer92/agent-os/pulls/{PR}"
                "/reviews/5/dismissals", {"message": "m"}),
    ], calls


def test_cli_partial_app_config_refused_and_unconfigured_is_none():
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli
    from agent_os_execution_service.ckr6_production.github_app_minter import (
        CAPABILITY_QA_APPROVER)
    assert cli._app_minter(
        {}, prefix="AGENT_OS_QA_APPROVER", capability=CAPABILITY_QA_APPROVER,
        default_slug="agent-os-qa-approver") is None
    with pytest.raises(cli.ConfigError, match="installation_id-invalid"):
        cli._app_minter(
            {"AGENT_OS_QA_APPROVER_APP_ID": "123"},
            prefix="AGENT_OS_QA_APPROVER", capability=CAPABILITY_QA_APPROVER,
            default_slug="agent-os-qa-approver")


# ------------------------------------------------------- QA P2 regressions

def test_head_move_during_post_dismisses_just_posted_approval():
    # Heads: initial, final recheck, post-POST verification.
    ports = FakePorts(heads=[HEAD, HEAD, OTHER_HEAD])
    result = approve(ports)
    assert result.action == "refused", result
    assert result.reason == "head-moved-after-post", result
    assert ports.posted and ports.dismissed, "posted then self-dismissed"
    assert ports.reviews == [], "no approval may stand for the moved head"


def test_verdict_flip_during_listing_never_posts():
    ports = FakePorts()
    original_list = ports._list

    def flipping_list(pr):
        ports.verdict = outcome("fail")
        return original_list(pr)

    ports._list = flipping_list
    result = approve(ports)
    assert result.action == "refused", result
    assert result.reason == "verdict-changed", result
    assert not ports.posted


def test_verdict_flip_during_post_dismisses_just_posted_approval():
    ports = FakePorts()
    original_post = ports._post

    def flipping_post(pr, commit_id, event, body):
        original_post(pr, commit_id, event, body)
        ports.verdict = outcome("fail")

    ports._post = flipping_post
    result = approve(ports)
    assert result.action == "refused", result
    assert result.reason == "verdict-changed-after-post", result
    assert ports.dismissed and ports.reviews == []


@pytest.mark.parametrize("row,expected", [
    (own_review(commit_id=None), "dismissed"),
    (own_review(commit_id=HEAD.upper()), "dismissed"),
    (own_review(login="Agent-OS-QA-Approver[bot]"), "dismissed"),
    (own_review(review_id=True), "refused"),
    (own_review(review_id=None), "refused"),
])
def test_malformed_own_approval_never_plain_withheld(row, expected):
    ports = FakePorts(verdict=outcome("fail"), reviews=[row])
    result = approve(ports)
    assert result.action == expected, result
    if expected == "dismissed":
        assert ports.dismissed and ports.reviews == []
    else:
        assert result.reason == "review-listing-unavailable", result


def test_approved_row_with_unknown_author_refuses():
    row = own_review()
    row["user"] = None
    ports = FakePorts(verdict=outcome("fail"), reviews=[row])
    result = approve(ports)
    assert result.action == "refused", result
    assert result.reason == "review-listing-unavailable", result


def _transport(pages):
    import json as _json
    from agent_os_execution_service.ckr6_production.github_transport import (
        GitHubRestTransport)
    from agent_os_execution_service.ckr6_production.http import HttpResponse

    calls = []

    class FakeHttp:
        def request(self, method, url, *, headers, body=None):
            calls.append(url)
            page = int(url.rsplit("page=", 1)[1])
            return HttpResponse(200, {}, _json.dumps(pages[page]).encode())

    transport = GitHubRestTransport(
        FakeHttp(), repository="Blummer92/agent-os",
        token_source=lambda: "synthetic")
    return transport, calls


def test_review_listing_paginates_past_100():
    page1 = [{"id": i, "state": "COMMENTED"} for i in range(1, 101)]
    page2 = [own_review(review_id=101)]
    transport, calls = _transport({1: page1, 2: page2})
    rows = transport.list_pull_reviews(PR)
    assert len(rows) == 101 and rows[-1]["id"] == 101, rows[-1]
    assert len(calls) == 2 and calls[1].endswith("page=2"), calls


def test_review_listing_bound_fails_closed():
    from agent_os_execution_service.ckr6_production.github_transport import (
        GitHubTransportError)
    full = [{"id": i, "state": "COMMENTED"} for i in range(1, 101)]
    pages = {page: [dict(row, id=row["id"] + (page - 1) * 100)
                    for row in full] for page in range(1, 25)}
    transport, _calls = _transport(pages)
    with pytest.raises(GitHubTransportError,
                       match="review-population-incomplete"):
        transport.list_pull_reviews(PR)


def test_cli_repository_id_required_and_wired(tmp_path):
    import os
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli
    from agent_os_execution_service.ckr6_production.github_app_minter import (
        CAPABILITY_QA_APPROVER)
    key_file = tmp_path / "approver.pem"
    key_file.write_bytes(b"synthetic-key-bytes")
    os.chmod(key_file, 0o600)
    env = {"AGENT_OS_QA_APPROVER_APP_ID": "123",
           "AGENT_OS_QA_APPROVER_INSTALLATION_ID": "456",
           "AGENT_OS_QA_APPROVER_KEY_FILE": str(key_file)}
    with pytest.raises(cli.ConfigError, match="repository_id-invalid"):
        cli._app_minter(env, prefix="AGENT_OS_QA_APPROVER",
                        capability=CAPABILITY_QA_APPROVER,
                        default_slug="agent-os-qa-approver")
    env["AGENT_OS_QA_APPROVER_REPOSITORY_ID"] = "424242"
    minter = cli._app_minter(env, prefix="AGENT_OS_QA_APPROVER",
                             capability=CAPABILITY_QA_APPROVER,
                             default_slug="agent-os-qa-approver")
    assert minter.config.repository_id == 424242, minter.config


def test_cli_approver_login_derived_from_slug():
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli
    assert cli._approver_login({}) == "agent-os-qa-approver[bot]"
    assert cli._approver_login(
        {"AGENT_OS_QA_APPROVER_SLUG": "agent-os-qa-approver-zb"}
    ) == "agent-os-qa-approver-zb[bot]"
    assert cli._approver_login(
        {"AGENT_OS_QA_APPROVER_SLUG": "agent-os-qa-approver-zb",
         "AGENT_OS_QA_APPROVER_LOGIN": "custom[bot]"}
    ) == "custom[bot]"
