"""The hosted signed-QA observer consumes App-owned status, not event claims."""
from dataclasses import dataclass

import pytest

from scripts import agent_os_required_check as trust
from agent_os_execution_service.ckr6_github_bridge import GITHUB_REPOSITORY
from agent_os_execution_service.ckr6_hosted_qa_handoff import observe_signed_qa

SHA = "a" * 40
CONTEXT = trust.INDEPENDENT_QA_STATUS_CONTEXT
BOT = trust.StatusPublisher("qa-test[bot]", 121, "qa-test", 122)


@dataclass
class GitHub:
    state: str = "success"
    moved: bool = False

    def __post_init__(self):
        self.statuses = [{"id": 71, "context": CONTEXT, "state": self.state,
                          "creator": {"login": BOT.login, "id": BOT.user_id}}]
        self.pr = {"number": 4571, "state": "open",
                   "head": {"sha": SHA, "repo": {"full_name": GITHUB_REPOSITORY}},
                   "base": {"ref": "main", "repo": {"full_name": GITHUB_REPOSITORY}}}

    def list_commit_statuses(self, head):
        assert head == SHA
        return list(self.statuses)

    def list_pulls_for_commit(self, head):
        assert head == SHA
        return [self.pr]

    def read_pull(self, number):
        assert number == 4571
        return {**self.pr, "head": {**self.pr["head"], "sha":
                                   "b" * 40 if self.moved else SHA}}


def event(**fields):
    return {"sha": SHA, "context": CONTEXT, "id": 71, **fields}


def test_unconfigured_publisher_never_authorizes_qa(monkeypatch):
    monkeypatch.setattr(trust, "QA_APP_PUBLISHER",
                        trust.StatusPublisher("", 0, "", 0))
    assert observe_signed_qa(event(), GitHub())["state"] == "qa-not-verified"


@pytest.mark.parametrize("state,expected", [
    ("success", "signed-qa-pass"),
    ("failure", "signed-qa-fail"),
])
def test_authenticated_exact_head_status_is_consumed(monkeypatch, state, expected):
    monkeypatch.setattr(trust, "QA_APP_PUBLISHER", BOT)
    assert observe_signed_qa(event(), GitHub(state)) == {
        "state": expected, "pr_number": 4571, "head_sha": SHA,
        "status_id": 71, "merge_authorized": False,
    }


@pytest.mark.parametrize("tamper", [
    "wrong-id", "wrong-creator", "newer-status", "moved-pr",
    "wrong-head", "invalid-event", "wrong-context",
])
def test_untrusted_or_stale_status_never_reports_qa(monkeypatch, tamper):
    monkeypatch.setattr(trust, "QA_APP_PUBLISHER", BOT)
    gh, ev = GitHub(), event()
    if tamper == "wrong-id":
        ev["id"] = 80
    elif tamper == "wrong-creator":
        gh.statuses[0]["creator"]["id"] += 1
    elif tamper == "newer-status":
        gh.statuses.append({"id": 99, "context": CONTEXT, "state": "failure",
                            "creator": {"login": BOT.login, "id": BOT.user_id}})
    elif tamper == "moved-pr":
        gh.moved = True
    elif tamper == "wrong-head":
        gh.pr["head"]["sha"] = "b" * 40
    elif tamper == "invalid-event":
        ev["id"] = True
    elif tamper == "wrong-context":
        ev["context"] = "agent-os/authoritative-aggregate"
    result = observe_signed_qa(ev, gh)
    assert result["state"] == "qa-not-verified"
    assert result["merge_authorized"] is False


def test_status_workflow_is_read_only_until_verified():
    from pathlib import Path
    import yaml

    root = next(p for p in Path(__file__).resolve().parents
                if (p / ".github/workflows/agent-os-ckr6-prewrite.yml").exists())
    workflow = yaml.load(
        (root / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text(),
        Loader=yaml.BaseLoader)
    assert "status" in workflow["on"]
    job = workflow["jobs"]["hosted-qa-observe"]
    assert job["permissions"] == {
        "contents": "read", "statuses": "read",
        "pull-requests": "read", "issues": "write",
    }
    assert "github.event.context == 'agent-os/independent-qa-v2'" in job["if"]
    assert "github.event.repository.default_branch" in str(job["steps"])
    assert "ckr6_hosted_qa_handoff" in str(job["steps"])
    assert "steps.verify.outputs.observed == 'true'" in str(job["steps"])
