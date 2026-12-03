import json
from dataclasses import replace

import pytest

from scripts.agent_os_issue_labels.pr_branch_refresh_host import (
    RefreshComment,
    RefreshScope,
    submit_refresh_batch,
)

DECISION = "owner-chat:sha256:" + "a" * 64


class Connector:
    def __init__(self):
        self.posts = []
        self.scope_reads = {}
        self.prs = {
            pr: RefreshScope(1289370915, 1289370915, pr, pr + 100, True,
                             str(pr) * 40, "a" * 40, 1, (f"{pr}.py",))
            for pr in (1, 2)
        }
        self.fail_target = None
        self.wrong_actor = False
        self.drift_at = None

    def read_scope(self, pr_number):
        n = self.scope_reads[pr_number] = self.scope_reads.get(pr_number, 0) + 1
        scope = self.prs[pr_number]
        return replace(scope, main_sha="b" * 40) if n == self.drift_at else scope

    def read_comments(self, pr_number):
        return tuple(row for row in self.posts if row.target == pr_number)

    def post_comment(self, target, body):
        c = RefreshComment(len(self.posts) + 1, target,
                           99 if self.wrong_actor else 32861845, body)
        self.posts.append(c)
        if target == self.fail_target:
            raise TimeoutError()
        return c.comment_id

    def read_comment(self, comment_id):
        return self.posts[comment_id - 1]

    def submit(self, *prs):
        return submit_refresh_batch(self, pr_numbers=prs, decision_reference=DECISION)


def test_batch_binds_each_pr_then_posts_on_its_linked_issue_and_does_not_repost():
    host = Connector()
    result = host.submit(2, 1)
    assert [(r.pr_number, r.status, r.approval_comment_id, r.trigger_comment_id) for r in result] == [
        (2, "submitted", 1, 2), (1, "submitted", 3, 4),
    ]
    for pr, i in ((2, 0), (1, 2)):
        approval, trigger = host.posts[i:i + 2]
        assert (approval.target, trigger.target, trigger.body) == (pr, pr + 100, f"/agent-os refresh-pr {pr}")
        data = json.loads(approval.body.splitlines()[1])
        assert data["pr_number"] == pr
        assert data["expected_head_sha"] == str(pr) * 40
        assert data["expected_main_sha"] == "a" * 40
        assert data["allowed_changed_paths"] == [f"{pr}.py"]
        assert data["branch_refresh_authorized"] is True
        assert data["label_write_authorized"] is False
    assert all(r.status == "decision-already-recorded" for r in host.submit(2, 1))
    assert len(host.posts) == 4


@pytest.mark.parametrize("changes", [
    {"repository_id": 1}, {"head_repository_id": 1}, {"pr_number": 2},
    {"issue_number": 1}, {"open_main_target_and_linked_issue": False},
    {"head_sha": "1"}, {"main_sha": "a"}, {"changed_file_count": 2},
    {"changed_paths": ("one\n.py",)},
])
def test_bad_member_does_not_prevent_valid_member_or_write_for_bad_pr(changes):
    host = Connector()
    host.prs[1] = replace(host.prs[1], **changes)
    assert [r.status for r in host.submit(1, 2)] == ["scope-unverified", "submitted"]
    assert [c.target for c in host.posts] == [2, 102]


@pytest.mark.parametrize(("drift", "posts"), [(2, 0), (3, 1)])
def test_scope_drift_stops_before_trigger(drift, posts):
    host = Connector()
    host.drift_at = drift
    assert host.submit(1)[0].status == "scope-changed"
    assert len(host.posts) == posts


@pytest.mark.parametrize(("target", "status", "posts"), [
    (1, "approval-unconfirmed", 1), (101, "trigger-unconfirmed", 2),
])
def test_timeout_never_reposts_or_issues_a_trigger_without_readback(target, status, posts):
    host = Connector()
    host.fail_target = target
    assert host.submit(1)[0].status == status
    assert len(host.posts) == posts
    assert host.submit(1)[0].status == "decision-already-recorded"
    assert len(host.posts) == posts


def test_wrong_actor_refuses_trigger():
    host = Connector()
    host.wrong_actor = True
    assert host.submit(1)[0].status == "approval-unconfirmed"
    assert [c.target for c in host.posts] == [1]


@pytest.mark.parametrize("targets", [(), (True,), (0,), (1, 1), tuple(range(1, 12))])
def test_invalid_batch_does_not_read_or_write(targets):
    host = Connector()
    with pytest.raises(ValueError):
        host.submit(*targets)
    assert not host.scope_reads and not host.posts


def test_rest_connector_rejects_ambiguous_links_and_fetches_all_file_pages():
    from scripts.agent_os_issue_labels.pr_branch_refresh_host import GitHubRefreshConnector

    root = "https://api.github.com/repos/Blummer92/agent-os/"
    repo = {"id": 1289370915}
    pr = {"number": 1, "state": "open", "body": "Part of #101",
          "base": {"ref": "main", "repo": repo}, "head": {"repo": repo, "sha": "1" * 40},
          "changed_files": 101}
    payloads = {
        "pulls/1": pr,
        "issues/101": {"number": 101, "state": "open", "repository_url": root.rstrip("/")},
        "pulls/1/files?per_page=100&page=1": [{"filename": f"{i}.py"} for i in range(100)],
        "pulls/1/files?per_page=100&page=2": [{"filename": "100.py"}],
        "branches/main": {"commit": {"sha": "a" * 40}},
    }
    connector = GitHubRefreshConnector(lambda url: payloads[url.removeprefix(root)], lambda *_: 1)
    scope = connector.read_scope(1)
    assert scope.open_main_target_and_linked_issue and scope.issue_number == 101
    assert len(scope.changed_paths) == 101 and "100.py" in scope.changed_paths
    pr["body"] += "\nPart of #102"
    assert not connector.read_scope(1).open_main_target_and_linked_issue
    pr["body"] = "Part of #101\n* Part of other/repo#102"
    assert not connector.read_scope(1).open_main_target_and_linked_issue
    pr["body"] = "~~~text\nPart of #101\n~~~"
    assert not connector.read_scope(1).open_main_target_and_linked_issue


@pytest.mark.parametrize("issue_change", [
    {"repository_url": "https://api.github.com/repos/example/another-repository"},
    {"pull_request": {"url": "https://api.github.com/repos/Blummer92/agent-os/pulls/101"}},
])
def test_rest_connector_does_not_post_for_an_ineligible_linked_issue(issue_change):
    from scripts.agent_os_issue_labels.pr_branch_refresh_host import GitHubRefreshConnector

    root = "https://api.github.com/repos/Blummer92/agent-os"
    repo = {"id": 1289370915}
    payloads = {
        "pulls/1": {"number": 1, "state": "open", "body": "Part of #101",
                    "base": {"ref": "main", "repo": repo}, "head": {"repo": repo, "sha": "1" * 40},
                    "changed_files": 1},
        "issues/101": {"number": 101, "state": "open", "repository_url": root, **issue_change},
        "pulls/1/files?per_page=100&page=1": [{"filename": "1.py"}],
        "branches/main": {"commit": {"sha": "a" * 40}},
    }
    payloads["issues/1/comments?per_page=100&page=1"] = []
    posts = []

    def post(target, body):
        posts.append((target, body))
        return len(posts)

    connector = GitHubRefreshConnector(lambda url: payloads[url.removeprefix(root + "/")], post)
    assert submit_refresh_batch(connector, pr_numbers=(1,), decision_reference=DECISION)[0].status == "scope-unverified"
    assert posts == []


@pytest.mark.parametrize("rows", [(1, 2), (1, 1)])
def test_rest_connector_rejects_mismatched_or_repeated_comment_rows(rows):
    from scripts.agent_os_issue_labels.pr_branch_refresh_host import GitHubRefreshConnector

    comment_id, second_target = rows
    root = "https://api.github.com/repos/Blummer92/agent-os/issues/"
    connector = GitHubRefreshConnector(
        lambda _: [
            {"id": 1, "issue_url": root + "1", "user": {"id": 99}, "body": "normal comment"},
            {"id": comment_id if second_target == 1 else 2, "issue_url": root + str(second_target),
             "user": {"id": 99}, "body": "normal comment"},
        ],
        lambda *_: pytest.fail("read-only transport check must not post"),
    )
    with pytest.raises(ValueError, match="pagination or target mismatch"):
        connector.read_comments(1)
