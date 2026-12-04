import json
from dataclasses import replace

import pytest

from scripts.agent_os_issue_labels.pr_branch_refresh_host import (
    GitHubRefreshConnector,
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


def _rest_refresh_fixture(rows, *, changed_files, issue_change=None):
    root = "https://api.github.com/repos/Blummer92/agent-os"
    repo = {"id": 1289370915}
    pr = {"number": 1, "state": "open", "body": "Part of #101",
          "base": {"ref": "main", "repo": repo}, "head": {"repo": repo, "sha": "1" * 40},
          "changed_files": changed_files}
    payloads = {
        "pulls/1": pr,
        "issues/101": {"number": 101, "state": "open", "repository_url": root, **(issue_change or {})},
        "issues/1/comments?per_page=100&page=1": [],
        "pulls/1/files?per_page=100&page=1": rows,
        "branches/main": {"commit": {"sha": "a" * 40}},
    }
    posts = []

    def post(target, body):
        posts.append((target, body))
        return len(posts)

    return GitHubRefreshConnector(lambda url: payloads[url.removeprefix(root + "/")], post), payloads, posts


def test_rest_connector_rejects_ambiguous_links_and_fetches_all_file_pages():
    connector, payloads, _ = _rest_refresh_fixture(
        [{"filename": f"{i}.py"} for i in range(100)], changed_files=101,
    )
    pr = payloads["pulls/1"]
    payloads["pulls/1/files?per_page=100&page=2"] = [{"filename": "100.py"}]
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
    connector, _, posts = _rest_refresh_fixture(
        [{"filename": "1.py"}], changed_files=1, issue_change=issue_change,
    )
    assert submit_refresh_batch(connector, pr_numbers=(1,), decision_reference=DECISION)[0].status == "scope-unverified"
    assert posts == []


@pytest.mark.parametrize("rows", [(1, 2), (1, 1)])
def test_rest_connector_rejects_mismatched_or_repeated_comment_rows(rows):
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


def test_two_independent_issues_overlap_but_return_in_request_order():
    from threading import Barrier, Lock

    barrier = Barrier(2, timeout=3)
    lock = Lock()

    class ParallelConnector(Connector):
        def post_comment(self, target, body):
            if target in {1, 2}:
                barrier.wait()
            with lock:
                return super().post_comment(target, body)

    host = ParallelConnector()
    results = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION, max_issue_workers=2)
    assert [(r.pr_number, r.status) for r in results] == [(2, "submitted"), (1, "submitted")]
    assert [host.read_comment(r.trigger_comment_id).target for r in results] == [102, 101]


@pytest.mark.parametrize("workers", [1, 4])
def test_second_pr_on_same_issue_waits_without_writing_either_comment(workers):
    host = Connector()
    host.prs[1] = replace(host.prs[1], issue_number=102)
    results = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION, max_issue_workers=workers)
    assert [(r.pr_number, r.status) for r in results] == [(2, "submitted"), (1, "shared-issue-deferred")]
    assert [c.target for c in host.posts] == [2, 102]


@pytest.mark.parametrize("workers", [0, 5, True, "2"])
def test_unbounded_or_noncanonical_parallelism_never_reads_or_posts(workers):
    host = Connector()
    with pytest.raises(ValueError):
        submit_refresh_batch(host, pr_numbers=(1,), decision_reference=DECISION, max_issue_workers=workers)
    assert not host.scope_reads and not host.posts


@pytest.mark.parametrize(("rows", "changed_files", "expected"), [
    ([{"filename": "new.py", "previous_filename": "old.py", "status": "renamed"}], 1, ("new.py", "old.py")),
    ([{"filename": "new.py", "previous_filename": "old.py", "status": "copied"}], 1, ("new.py",)),
    ([{"filename": "new.py", "status": "renamed"}], 1, None),
    ([{"filename": "new.py", "previous_filename": "old.py", "status": "renamed"}], 2, None),
    ([{"filename": "new.py"}], True, None),
])
def test_rest_host_projects_same_exact_rename_scope_as_runner(rows, changed_files, expected):
    connector, _, _ = _rest_refresh_fixture(rows, changed_files=changed_files)
    if expected is None:
        with pytest.raises((TypeError, ValueError)):
            connector.read_scope(1)
    else:
        scope = connector.read_scope(1)
        assert scope.changed_paths == expected and scope.changed_file_count == len(expected)


@pytest.mark.parametrize("change", ["trailing-text", "wrong-pr", "wrong-repo"])
def test_uncanonical_owner_decision_stops_before_writes(change):
    from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_renderer import (
        render_refresh_authorization_comment,
    )

    host = Connector()
    body = render_refresh_authorization_comment(
        repository="Blummer92/agent-os" if change != "wrong-repo" else "other/agent-os",
        pr_number=2 if change == "wrong-pr" else 1,
        expected_head_sha="1" * 40,
        expected_main_sha="a" * 40,
        allowed_changed_paths=("1.py",),
        forbidden_paths=(),
        required_validation_command_ids=("pytest:pr-branch-refresh",),
        branch_refresh_authorized=True,
        label_write_authorized=False,
        owner_decision_reference=DECISION,
        state="authorized",
    )
    if change == "trailing-text":
        body += "\nnot a canonical footer"
    host.posts.append(RefreshComment(1, 1, 32861845, body))

    assert host.submit(1)[0].status == "preflight-unavailable"
    assert len(host.posts) == 1


@pytest.mark.parametrize("bad", ["A" * 40, "g" * 40, "a" * 40 + "\n", "ａ" * 40])
@pytest.mark.parametrize("field", ["head_sha", "main_sha"])
def test_each_approval_sha_requires_canonical_hex(field, bad):
    host = Connector()
    host.prs[1] = replace(host.prs[1], **{field: bad})
    assert host.submit(1)[0].status == "scope-unverified"
    assert not host.posts


@pytest.mark.parametrize(("failed_read", "approval_id", "targets"), [
    (1, None, []), (2, None, []), (3, 1, [1]),
])
def test_unavailable_scope_stops_before_next_post(failed_read, approval_id, targets):
    class UnavailableScope(Connector):
        def read_scope(self, pr_number):
            scope = super().read_scope(pr_number)
            if self.scope_reads[pr_number] == failed_read:
                raise TimeoutError()
            return scope

    host = UnavailableScope()
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.trigger_comment_id) == (
        "preflight-unavailable", approval_id, None,
    )
    assert [comment.target for comment in host.posts] == targets
