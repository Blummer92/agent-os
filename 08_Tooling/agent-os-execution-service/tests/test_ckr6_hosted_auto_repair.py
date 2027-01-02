"""Verified hosted red CI reenters existing CKR6 only under original owner scope."""
import re
from pathlib import Path

import pytest
import yaml

from agent_os_execution_service import ckr6_hosted_auto_repair as auto

HEAD = "a" * 40
PREV = "b" * 40
SCOPE = "c" * 64
ISSUE, PR, ROOT = 4570, 4571, 44


def publication(head=HEAD, *, iteration=0, root=ROOT, author=41898282,
                scope=SCOPE, edited=False):
    return {
        "id": 85, "user": {"id": author, "login": "github-actions[bot]"},
        "created_at": "2027-01-01T00:00:00Z",
        "updated_at": "2027-01-01T00:01:00Z" if edited else "2027-01-01T00:00:00Z",
        "body": "Hosted writer published one commit under the reserved claim.\n\n"
                + "- New head: " + chr(96) + head + chr(96) + "\n"
                + f"<!-- agent-os-hosted-publish:v1 root={root} iteration={iteration} "
                + f"head={head} scope={scope} -->",
    }


class Reader:
    def __init__(self, comments):
        self.comments = comments

    def list_issue_comments(self, repository, pr):
        assert repository == "Blummer92/agent-os" and pr == PR
        return self.comments


def test_bot_lineage_is_bounded_and_rejects_forgeries():
    row = publication()
    assert auto.published_lineage(Reader([row]), PR, HEAD) == {
        "root_selector_id": ROOT, "iteration": 0,
        "head_sha": HEAD, "scope": SCOPE, "comment_id": 85,
    }
    assert auto.published_lineage(Reader([publication(author=999)]), PR, HEAD) is None
    assert auto.published_lineage(Reader([publication(edited=True)]), PR, HEAD) is None
    assert auto.published_lineage(Reader([row]), PR, PREV) is None
    with pytest.raises(auto.AutoRepairBlocked, match="auto-repair-publication-ambiguous"):
        auto.published_lineage(Reader([row, row]), PR, HEAD)


def test_publication_evidence_reader_refuses_non_record_rows():
    assert auto._published_commit_evidence(None, HEAD) is None
    assert auto._published_commit_evidence("not-a-comment", HEAD) is None
    assert auto._published_commit_evidence([], HEAD) is None
    assert auto._published_commit_evidence(publication(), HEAD)["root_selector_id"] == ROOT


def test_untrusted_wakeup_never_starts_a_read():
    class NoRead:
        def read_workflow_run(self, run):
            pytest.fail("invalid wake called the GitHub API")
    for event in ({}, {"workflow_run": {"id": True}},
                  {"workflow_run": {"id": 0}}):
        with pytest.raises(auto.AutoRepairBlocked, match="auto-repair"):
            auto.plan(event, NoRead())


def test_failure_cannot_launch_without_hosted_run_identity():
    class GitHub:
        def read_workflow_run(self, run):
            return {
                "id": 71, "display_title": f"agent-os-hosted-validation:{PR}:{HEAD}",
                "status": "completed", "conclusion": "failure",
                "event": "pull_request", "path": ".github/workflows/agent-os-validation.yml",
                "head_branch": "main", "run_attempt": 1,
            }
    with pytest.raises(auto.AutoRepairBlocked, match="auto-repair-untrusted-validation"):
        auto.plan({"workflow_run": {"id": 71, "run_attempt": 1,
                                  "display_title": f"agent-os-hosted-validation:{PR}:{HEAD}",
                                  "conclusion": "failure"}}, GitHub())


@pytest.mark.parametrize("iteration,can_retry", [(0, True), (1, True), (2, True), (3, False)])
def test_automatic_repair_has_a_hard_limit(iteration, can_retry):
    assert (iteration < auto._MAX_AUTO_REPAIRS) is can_retry


def test_default_branch_workflow_uses_owner_token_only_for_authenticated_comments():
    root = next(p for p in Path(__file__).resolve().parents
                if (p / ".github/workflows/agent-os-ckr6-auto-repair.yml").exists())
    spec = yaml.load(
        (root / ".github/workflows/agent-os-ckr6-auto-repair.yml").read_text(),
        Loader=yaml.BaseLoader)
    assert "workflow_run" in spec["on"]
    job = spec["jobs"]["retry"]
    assert "AGENT_OS_CKR6_AUTO_REPAIR_ENABLED" in job["if"]
    assert job["permissions"]["contents"] == "write"
    steps = job["steps"]
    secret_users = [s["name"] for s in steps
                    if "AGENT_OS_CKR6_OWNER_AUTO_REPAIR_TOKEN" in str(s)]
    assert secret_users == [
        "Verify owner delegation before reserving",
        "Post owner-authored verified CKR6 repair request",
        "Post verified owner selector into existing writer",
    ]
    assert all("AGENT_OS_CKR6_PROVIDER_CREDENTIAL" not in str(s)
               and "CKR4_MODEL_API_KEY" not in str(s) for s in steps)


def test_one_actionable_hosted_failure_creates_bound_request_not_coding(monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_hosted_writer as writer

    run = {
        "id": 71, "run_attempt": 1, "status": "completed",
        "conclusion": "failure", "event": "workflow_dispatch",
        "path": ".github/workflows/agent-os-validation.yml",
        "head_branch": "main",
        "display_title": f"agent-os-hosted-validation:{PR}:{HEAD}",
    }

    class GitHub:
        def read_workflow_run(self, run_id):
            assert run_id == "71"
            return run

        def read_pull(self, pr):
            assert pr == PR
            return {"head": {"sha": HEAD}}

    monkeypatch.setattr(auto, "_pr_binding",
                        lambda pull, pr, head: (ISSUE, "fix/4570"))
    monkeypatch.setattr(auto, "published_lineage", lambda *_: {
        "iteration": 1, "root_selector_id": ROOT, "scope": auto.scope_digest(("src/a.py",))})
    monkeypatch.setattr(writer, "_pr_files", lambda *_: ("src/a.py",))
    monkeypatch.setattr(auto, "_root_owner_selector", lambda *_: None)

    class Verified:
        def __init__(self, transport):
            pass

        def read_hosted_failure(self, metadata, pr, attempt):
            assert (pr, attempt) == (PR, "ci-71-attempt-1")
            return SimpleNamespace(result_summary="Run 71 failed: Run aggregate validation")

    monkeypatch.setattr(auto, "TrustedCIFailureSource", Verified)
    seen = []

    def compose(payload, **kwargs):
        seen.append((payload, kwargs))
        return "canonical repair request"

    monkeypatch.setattr(auto, "compose_request_comment", compose)
    event = {"workflow_run": {k: run[k] for k in
                             ("id", "run_attempt", "conclusion", "display_title")}}
    result = auto.plan(event, GitHub())
    assert result["state"] == "auto-repair-verified"
    assert result["attempt_id"] == "ci-71-attempt-1"
    assert result["iteration"] == 2
    assert result["request_body"] == "canonical repair request"
    assert result["merge_authorized"] is False
    assert result["claim_ref"].startswith("refs/heads/agent-os-auto-repairs/")
    assert seen[0][0]["operation"] == "failed-repair"
    assert seen[0][0]["attempt_id"] == "ci-71-attempt-1"
    assert seen[0][1] == {"pr_number": PR, "head_sha": HEAD,
                          "linked_issue_number": ISSUE}


def test_post_request_checks_owner_claim_before_any_comment(monkeypatch):
    class GitHub:
        def __init__(self):
            self.posts = 0
            self.claim = PREV

        def read_branch_head(self, branch):
            return self.claim

        def post_pr_request(self, pr, body, *, verify_current):
            self.posts += 1
            return 89

        def read_comment(self, comment):
            return {"body": "request", "user": {"id": auto.DEFAULT_ALLOWED_ACTOR_ID},
                    "created_at": "2027-01-01T00:00:00Z",
                    "updated_at": "2027-01-01T00:00:00Z"}

    g = GitHub()
    receipt = {"pr_number": PR, "head_sha": HEAD,
               "claim_ref": "refs/heads/agent-os-auto-repairs/xyz",
               "request_body": "request", "attempt_id": "ci-71-attempt-1"}
    monkeypatch.setattr(auto, "_current", lambda *args: receipt)
    with pytest.raises(auto.AutoRepairBlocked, match="auto-repair-claim-unverified"):
        auto.post_request({}, g, receipt, HEAD)
    assert g.posts == 0
    g.claim = HEAD
    result = auto.post_request({}, g, receipt, HEAD)
    assert result["request_comment_id"] == 89
    assert g.posts == 1



def test_queued_selector_requires_owner_readback(monkeypatch):
    monkeypatch.setattr(auto, "selector", lambda *_: "/agent-os begin-coding test")

    class GitHub:
        owner = True
        posts = 0

        def post_pr_request(self, pr, body, *, verify_current):
            assert pr == PR and body == "/agent-os begin-coding test"
            verify_current()
            self.posts += 1
            return 123

        def read_comment(self, comment):
            assert comment == 123
            return {
                "id": comment, "body": "/agent-os begin-coding test",
                "user": {"id": auto.DEFAULT_ALLOWED_ACTOR_ID if self.owner else 0,
                         "login": auto.DEFAULT_ALLOWED_ACTOR},
                "created_at": "2027-01-01T00:00:00Z",
                "updated_at": "2027-01-01T00:00:00Z",
            }

    gh = GitHub()
    receipt = {"pr_number": PR, "attempt_id": "ci-71-attempt-1"}
    ready = auto.post_selector({}, gh, receipt, 88, "/agent-os begin-coding test")
    assert ready["state"] == "auto-repair-queued"
    assert ready["merge_authorized"] is False
    gh.owner = False
    with pytest.raises(auto.AutoRepairBlocked, match="auto-repair-selector-post-unverified"):
        auto.post_selector({}, gh, receipt, 88, "/agent-os begin-coding test")
    assert gh.posts == 2  # A failed readback cannot report a queued retry.


def test_actionable_qa_enters_the_same_head_claim_and_never_grants_merge(monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service import ckr6_actions_hosted_writer as writer

    class GitHub:
        def read_pull(self, pr):
            assert pr == PR
            return {"head": {"sha": HEAD}}

        def post_pr_request(self, *args, **kwargs):
            pytest.fail("planning must not write to GitHub")

    monkeypatch.setattr(auto, "_pr_binding", lambda *_: (ISSUE, "fix/4570"))
    monkeypatch.setattr(auto, "published_lineage", lambda *_: {
        "iteration": 1, "root_selector_id": ROOT, "scope": auto.scope_digest(("src/a.py",))})
    monkeypatch.setattr(writer, "_pr_files", lambda *_: ("src/a.py",))
    monkeypatch.setattr(auto, "_root_owner_selector", lambda *_: None)
    monkeypatch.setattr(auto, "observe_signed_qa", lambda *_: {
        "state": "signed-qa-fail", "pr_number": PR, "head_sha": HEAD, "status_id": 99})
    monkeypatch.setattr(auto, "read_hosted_qa_failure", lambda *_: SimpleNamespace(
        result_summary="failed-test core tests.core::test_bind; missing-test core tests.core::test_scope"))
    github = GitHub()
    event = {"context": "agent-os/independent-qa-v2"}
    planned = auto.plan(event, github)
    assert planned["attempt_id"] == "qa-99"
    assert planned["merge_authorized"] is False
    assert "test_bind" in planned["request_body"] and "test_scope" in planned["request_body"]
    monkeypatch.setattr(auto, "observe_signed_qa", lambda *_: {
        "state": "signed-qa-fail", "pr_number": PR, "head_sha": HEAD, "status_id": 100})
    assert auto.plan(event, github)["claim_ref"] == planned["claim_ref"]
    monkeypatch.setattr(auto, "read_hosted_qa_failure", lambda *_: None)
    with pytest.raises(auto.AutoRepairBlocked, match="auto-repair-qa-findings-unverified"):
        auto.plan(event, github)


def test_qa_status_runs_read_only_planning_before_owner_token_exists():
    root = next(p for p in Path(__file__).resolve().parents
                if (p / ".github/workflows/agent-os-ckr6-auto-repair.yml").exists())
    spec = yaml.load(
        (root / ".github/workflows/agent-os-ckr6-auto-repair.yml").read_text(),
        Loader=yaml.BaseLoader)
    job = spec["jobs"]["retry"]
    assert "status" in spec["on"]
    assert "agent-os/independent-qa-v2" in job["if"]
    names = [step["name"] for step in job["steps"]]
    assert names.index("Verify failure, owner scope, and hosted publication") < names.index(
        "Verify owner delegation before reserving") < names.index(
        "Create one durable GitHub claim before posting")


def test_cli_dispatch_preserves_all_hosted_repair_actions(monkeypatch):
    """CLI refactor must keep the same action and owner-verification routing."""
    args = auto.argparse.Namespace(
        command="plan", receipt="receipt", request="request", selector="selector")
    event = {"valid": True}
    calls = []

    class Transport:
        def _verified_owner_token(self):
            calls.append("owner")

    transport = Transport()
    monkeypatch.setattr(auto, "plan", lambda *_: {"state": "planned"})
    monkeypatch.setattr(auto, "_read", lambda path: {
        "receipt": {"pr_number": PR},
        "request": {"request_comment_id": 99},
        "selector": {"selector": "command"},
    }[path])
    monkeypatch.setattr(auto, "post_request", lambda *a: {
        "request_comment_id": 99})
    monkeypatch.setattr(auto, "selector", lambda *a: "command")
    monkeypatch.setattr(auto, "post_selector", lambda *a: {
        "state": "auto-repair-queued"})

    assert auto._execute_command(args, event, transport) == {"state": "planned"}
    args.command = "verify-owner"
    assert auto._execute_command(args, event, transport) == {
        "state": "owner-delegation-verified"}
    assert calls == ["owner"]
    args.command = "post-request"
    assert auto._execute_command(args, event, transport) == {
        "request_comment_id": 99}
    args.command = "selector"
    assert auto._execute_command(args, event, transport) == {"selector": "command"}
    args.command = "post-selector"
    assert auto._execute_command(args, event, transport) == {
        "state": "auto-repair-queued"}
