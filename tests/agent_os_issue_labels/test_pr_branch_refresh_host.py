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


def test_second_pr_on_same_issue_waits_without_writing_either_comment():
    host = Connector()
    host.prs[1] = replace(host.prs[1], issue_number=102)
    results = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION)
    assert [(r.pr_number, r.status) for r in results] == [(2, "submitted"), (1, "shared-issue-deferred")]
    assert [c.target for c in host.posts] == [2, 102]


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


def _result_readback(*, status="converged", run_change=None, result_change=None,
                     receipt_change=None, artifact_change=None, pr_change=None, approval_actor=32861845,
                     trigger_actor=32861845, zip_name="result.json", fill=0, receipt_unverified=False,
                     approval_change=None, approval_url=None):
    import hashlib
    import io
    from zipfile import ZIP_DEFLATED, ZipFile

    host = Connector()
    submission, = host.submit(1)
    if approval_change:
        from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_renderer import (
            render_refresh_authorization_comment,
        )
        original_payload = json.loads(host.posts[0].body.splitlines()[1])
        mutable = dict(original_payload, **approval_change)
        for key in ("authorization_id", "schema_version", "side_effects_performed", "base_branch"):
            mutable.pop(key)
        for key in ("allowed_changed_paths", "forbidden_paths", "required_validation_command_ids"):
            mutable[key] = tuple(mutable[key])
        host.posts[0] = replace(host.posts[0], body=render_refresh_authorization_comment(**mutable))
    authorization_id = json.loads(host.posts[0].body.splitlines()[1])["authorization_id"]
    repo = {"id": 1289370915}
    connector, payloads, posts = _rest_refresh_fixture([{"filename": "1.py"}], changed_files=1)
    root = "https://api.github.com/repos/Blummer92/agent-os/"
    run_id = 501
    name = f"agent-os-refresh-{run_id}-1"
    run_route = f"actions/runs/{run_id}"
    payloads[run_route] = {
        "id": run_id, "workflow_id": 336237141, "event": "issue_comment",
        "repository": repo, "head_repository": repo, "status": "completed",
        "actor": {"id": 32861845}, "head_branch": "main", "head_sha": "a" * 40,
        "run_attempt": 1,
        "conclusion": "failure" if receipt_unverified or status == "validation-failing" else "success",
        **(run_change or {}),
    }
    for posted, actor in zip(host.posts, (approval_actor, trigger_actor), strict=True):
        payloads[f"issues/comments/{posted.comment_id}"] = {
            "id": posted.comment_id, "issue_url": (
                approval_url if approval_url is not None and posted.target == 1
                else root + f"issues/{posted.target}"
            ),
            "user": {"id": actor}, "body": posted.body,
        }
    payloads["pulls/1"]["head"]["sha"] = "b" * 40
    payloads["pulls/1"].update(pr_change or {})
    blocked = status == "blocked"
    receipt = {
        "authorization_id": authorization_id, "old_head_sha": "1" * 40, "admitted_main_sha": "a" * 40,
        "status": status,
        "new_head_sha": "b" * 40, "final_current_proven": True, "validation_head_sha": "b" * 40,
        "validation_status": "failing" if status == "validation-failing" else "green",
        **(receipt_change or {}),
    }
    result = {
        "repository": "Blummer92/agent-os", "pr_number": 1, "invocation_id": f"actions:{run_id}:1",
        "trigger_comment_id": submission.trigger_comment_id,
        "status": "needs-decision" if receipt_unverified else status,
        "authorization_receipt_published": not receipt_unverified,
        "authorization_receipt_comment_id": None if receipt_unverified else 12345,
        "reason_codes": ["authorization.receipt-publication-failed"] if receipt_unverified else [],
        "authorization_id": None if blocked else authorization_id, "mutation_count": 0 if blocked else 1,
        "side_effects_performed": not blocked, "refresh_receipt": None if blocked else receipt,
        **(result_change or {}),
    }
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(zip_name, json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n" + " " * fill)
    raw = buffer.getvalue()
    artifact = {
        "id": 42, "name": name, "expired": False, "workflow_run": {"id": run_id},
        "size_in_bytes": len(raw), "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
        **(artifact_change or {}),
    }
    payloads[f"{run_route}/artifacts?name={name}&per_page=2"] = {"total_count": 1, "artifacts": [artifact]}
    return replace(connector, download_artifact=lambda _: raw), submission, run_id, posts


@pytest.mark.parametrize("status, expected", [
    ("converged", "refreshed"),
    ("validation-failing", "refreshed-validation-failing"),
    ("blocked", "workflow-blocked"),
])
def test_outcome_reports_authenticated_result_without_posting(status, expected):
    connector, submission, run_id, posts = _result_readback(status=status)
    result = connector.read_refresh_outcome(submission, run_id=run_id)
    assert result.status == expected
    assert result.run_id == run_id
    assert result.new_head_sha == (None if status == "blocked" else "b" * 40)
    assert not posts


@pytest.mark.parametrize("changes", [
    {"run_change": {"workflow_id": 999}},
    {"run_change": {"run_attempt": 2}},
    {"run_change": {"status": "in_progress"}},
    {"run_change": {"conclusion": "cancelled"}},
    {"receipt_change": {"status": "validation-failing"}},
    {"run_change": {"head_sha": "c" * 40}},
    {"run_change": {"head_repository": {"id": 4}}},
    {"run_change": {"actor": {"id": 4}}},
    {"result_change": {"trigger_comment_id": 40}},
    {"result_change": {"repository": "other/repo"}},
    {"result_change": {"invocation_id": "actions:99:1"}},
    {"result_change": {"mutation_count": True}},
    {"result_change": {"side_effects_performed": False}},
    {"result_change": {"status": "needs-decision"}},
    {"receipt_change": {"final_current_proven": False}},
    {"receipt_change": {"validation_head_sha": "d" * 40}},
    {"receipt_change": {"validation_status": "failing"}},
    {"receipt_change": {"new_head_sha": "d" * 40}},
    {"artifact_change": {"digest": "sha256:" + "0" * 64}},
    {"artifact_change": {"workflow_run": {"id": 777}}},
    {"artifact_change": {"expired": True}},
    {"pr_change": {"changed_files": 2}},
    {"approval_actor": 123},
    {"approval_url": "1"},
    {"approval_change": {"state": "rejected"}},
    {"approval_change": {"branch_refresh_authorized": False}},
    {"receipt_unverified": True, "result_change": {"reason_codes": ["unknown"]}},
    {"receipt_unverified": True, "receipt_change": {"final_current_proven": False}},
    {"trigger_actor": 123},
    {"zip_name": "../result.json"},
    {"fill": 65536},
])
def test_outcome_fails_closed_when_proof_is_stale_incomplete_or_unbound(changes):
    connector, submission, run_id, posts = _result_readback(**changes)
    result = connector.read_refresh_outcome(submission, run_id=run_id)
    assert result.status == "workflow-unverified"
    assert result.run_id is None and result.new_head_sha is None
    assert not posts


def test_outcome_with_no_artifact_capability_performs_no_reads_or_writes():
    def unexpected(*_):
        pytest.fail("unsupported readback must make no connector calls")

    _, submission, run_id, _ = _result_readback()
    assert GitHubRefreshConnector(unexpected, unexpected).read_refresh_outcome(
        submission, run_id=run_id,
    ).status == "workflow-unverified"


@pytest.mark.parametrize("nested_status, validation", [("converged", "green"), ("validation-failing", "failing")])
def test_proven_update_with_unverified_receipt_stays_separate(nested_status, validation):
    connector, submission, run_id, posts = _result_readback(status=nested_status, receipt_unverified=True)
    result = connector.read_refresh_outcome(submission, run_id=run_id)
    assert (result.status, result.new_head_sha, result.validation_status) == (
        "refreshed-receipt-unverified", "b" * 40, validation,
    )
    assert not posts


def test_post_only_legacy_artifact_never_marks_batch_complete():
    connector, submission, run_id, posts = _result_readback(
        result_change={"authorization_receipt_comment_id": None},
    )
    summary = connector.read_refresh_batch_outcome((submission,), run_ids={1: run_id})
    assert not summary.complete
    assert summary.status_counts == (("refreshed-receipt-unverified", 1),)
    assert summary.outcomes[0].validation_status == "green"
    assert not posts


def test_batch_summary_does_not_lose_pending_or_deferred_members():
    connector, submission, run_id, posts = _result_readback()
    complete = connector.read_refresh_batch_outcome((submission,), run_ids={1: run_id})
    deferred = replace(submission, pr_number=2, status="shared-issue-deferred")
    pending = replace(submission, pr_number=3)
    summary = connector.read_refresh_batch_outcome((deferred, submission, pending), run_ids={1: run_id})
    assert complete.complete and not summary.complete
    assert [item.pr_number for item in summary.outcomes] == [2, 1, 3]
    assert summary.status_counts == (
        ("refreshed", 1), ("shared-issue-deferred", 1), ("workflow-unverified", 1),
    )
    assert not posts


def test_forged_submission_status_cannot_mark_batch_complete():
    connector, submission, run_id, posts = _result_readback()
    with pytest.raises(ValueError, match="expected one bounded batch"):
        connector.read_refresh_batch_outcome(
            (replace(submission, status="refreshed"),), run_ids={1: run_id},
        )
    assert not posts
