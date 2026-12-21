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


def test_trigger_timeout_never_reposts_and_replay_sees_the_trigger():
    host = Connector()
    host.fail_target = 101
    assert host.submit(1)[0].status == "trigger-unconfirmed"
    assert len(host.posts) == 2
    replay = host.submit(1)[0]
    assert (replay.status, replay.reason_codes, replay.approval_comment_id) == (
        "decision-already-recorded", ("host.decision-recorded:trigger-present",), 1,
    )
    assert len(host.posts) == 2


def test_approval_timeout_never_reposts_and_same_turn_replay_posts_only_the_trigger():
    host = Connector()
    host.fail_target = 1
    assert host.submit(1)[0].status == "approval-unconfirmed"
    assert len(host.posts) == 1
    host.fail_target = None
    replay = host.submit(1)[0]
    assert (replay.status, replay.approval_comment_id, replay.trigger_comment_id, replay.resumed) == (
        "submitted", 1, 2, True,
    )
    assert [(c.target, c.body) for c in host.posts[1:]] == [(101, "/agent-os refresh-pr 1")]
    again = host.submit(1)[0]
    assert (again.status, again.reason_codes) == (
        "decision-already-recorded", ("host.decision-recorded:trigger-present",),
    )
    assert len(host.posts) == 2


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
    pr = {"number": 1, "state": "open", "title": "Refresh candidate", "body": "Part of #101",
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



@pytest.mark.parametrize(("title", "body"), [
    ("Refresh candidate (fixes #102)", "Part of #101"),
    ("Refresh candidate", "Part of #101\nClosed #102 originally tracked this."),
    ("Refresh candidate", "Part of #101\nThis does not close #101."),
])
def test_rest_connector_refuses_closing_metadata_before_any_refresh_write(title, body):
    connector, payloads, posts = _rest_refresh_fixture([{"filename": "1.py"}], changed_files=1)
    payloads["pulls/1"].update(title=title, body=body)
    result, = submit_refresh_batch(connector, pr_numbers=(1,), decision_reference=DECISION)
    assert result.status == "scope-unverified"
    assert posts == []

@pytest.mark.parametrize("title", [None, "", [], 1])
def test_rest_connector_refuses_missing_or_invalid_title(title):
    connector, payloads, posts = _rest_refresh_fixture([{"filename": "1.py"}], changed_files=1)
    payloads["pulls/1"]["title"] = title
    result, = submit_refresh_batch(connector, pr_numbers=(1,), decision_reference=DECISION)
    assert result.status == "scope-unverified"
    assert posts == []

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

    result = host.submit(1)[0]
    assert (result.status, result.reason_codes, result.evidence_comment_id) == (
        "authorization-record-malformed", ("host.trusted-record-malformed",), 1,
    )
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


# -- QA findings on #4440 (F-01, F-02, F-05) -------------------------------

OTHER_DECISION = "owner-chat:sha256:" + "c" * 64
BOT = 41898282


def _record(*, decision=DECISION, head="1" * 40, main="a" * 40, pr=1, paths=("1.py",)):
    from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_renderer import (
        render_refresh_authorization_comment,
    )

    return render_refresh_authorization_comment(
        repository="Blummer92/agent-os", pr_number=pr,
        expected_head_sha=head, expected_main_sha=main,
        allowed_changed_paths=paths, forbidden_paths=(),
        required_validation_command_ids=("pytest:pr-branch-refresh",),
        branch_refresh_authorized=True, label_write_authorized=False,
        owner_decision_reference=decision, state="authorized",
    )


def _receipt_body(record_body, *, pr=1, repository="Blummer92/agent-os"):
    from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_source import (
        RefreshAuthorizationReceipt,
        serialize_refresh_authorization_receipt,
    )

    record = json.loads(record_body.splitlines()[1])
    return serialize_refresh_authorization_receipt(RefreshAuthorizationReceipt(
        schema_version="1.0", repository=repository, pr_number=pr,
        authorization_id=record["authorization_id"],
        admitted_head_sha=record["expected_head_sha"],
        admitted_main_sha=record["expected_main_sha"],
        mutation_attempted=True, mutation_succeeded=True,
        terminal_status="converged", reason_codes=("refresh.rebased",),
    ))


def _seed(host, target, author, body):
    host.posts.append(RefreshComment(len(host.posts) + 1, target, author, body))
    return len(host.posts)


def test_new_turn_never_stacks_a_second_applicable_authorization():
    host = Connector()
    host.fail_target = 1
    assert host.submit(1)[0].status == "approval-unconfirmed"
    host.fail_target = None
    result = submit_refresh_batch(host, pr_numbers=(1,), decision_reference=OTHER_DECISION)[0]
    assert (result.status, result.reason_codes, result.evidence_comment_id, result.approval_comment_id) == (
        "prior-authorization-current", ("host.prior-authorization-current",), 1, None,
    )
    assert len(host.posts) == 1


def test_resume_refuses_when_another_applicable_identity_sits_next_to_it():
    host = Connector()
    own = _seed(host, 1, 32861845, _record())
    other = _seed(host, 1, 32861845, _record(decision=OTHER_DECISION))
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.evidence_comment_id) == (
        "prior-authorization-current", own, other,
    )
    assert len(host.posts) == 2


def test_identical_own_records_are_one_identity_and_resume_once():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    _seed(host, 1, 32861845, _record())
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.trigger_comment_id, result.resumed) == (
        "submitted", 1, 3, True,
    )


def test_resume_rechecks_scope_before_the_trigger():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    host.drift_at = 2
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.resumed) == ("scope-changed", 1, True)
    assert len(host.posts) == 1


def test_resume_trigger_timeout_is_unconfirmed_and_never_reposted():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    host.fail_target = 101
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.resumed) == ("trigger-unconfirmed", 1, True)
    assert len(host.posts) == 2


def test_trigger_older_than_the_approval_does_not_count_as_its_trigger():
    host = Connector()
    _seed(host, 101, 32861845, "/agent-os refresh-pr 1")
    _seed(host, 101, 99, "/agent-os refresh-pr 1")
    approval = _seed(host, 1, 32861845, _record())
    _seed(host, 101, 99, "/agent-os refresh-pr 1")
    _seed(host, 101, 32861845, "/agent-os refresh-pr 2")
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.resumed) == ("submitted", approval, True)
    assert host.posts[-1].body == "/agent-os refresh-pr 1" and host.posts[-1].target == 101


def test_own_record_with_terminal_receipt_is_recorded_and_frees_nothing_to_post():
    host = Connector()
    own = _seed(host, 1, 32861845, _record())
    _seed(host, 1, BOT, _receipt_body(_record()))
    result = host.submit(1)[0]
    assert (result.status, result.reason_codes, result.approval_comment_id, result.evidence_comment_id) == (
        "decision-already-recorded", ("host.decision-recorded:receipt-present",), own, own,
    )
    assert len(host.posts) == 2


def test_own_record_no_longer_current_is_recorded_without_posting():
    host = Connector()
    _seed(host, 1, 32861845, _record(head="9" * 40))
    result = host.submit(1)[0]
    assert (result.status, result.reason_codes) == (
        "decision-already-recorded", ("host.decision-recorded:authorization-not-current",),
    )
    assert len(host.posts) == 1


@pytest.mark.parametrize("stale", [{"head": "9" * 40}, {"main": "b" * 40}, {"paths": ("other.py",)}])
def test_prior_authorization_that_is_not_applicable_does_not_block(stale):
    host = Connector()
    _seed(host, 1, 32861845, _record(decision=OTHER_DECISION, **stale))
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.resumed) == ("submitted", 2, False)


def test_non_owner_authorization_record_is_ignored():
    host = Connector()
    _seed(host, 1, 99, _record(decision=OTHER_DECISION))
    _seed(host, 1, 99, "agent-os-pr-refresh-authorization/v1\nnot json")
    assert host.submit(1)[0].status == "submitted"


@pytest.mark.parametrize("body", [
    "agent-os-pr-refresh-authorization/v1\nnot json",
    "agent-os-pr-refresh-authorization/v1\n{}",
    "agent-os-pr-refresh-authorization-receipt/v1\nnot json",
    "agent-os-pr-refresh-authorization-receipt/v1\n" + json.dumps({"x": 1}),
])
def test_owner_marker_garbage_refuses_with_a_reason_and_zero_posts(body):
    host = Connector()
    _seed(host, 1, 32861845, body)
    result = host.submit(1)[0]
    assert (result.status, result.reason_codes, result.evidence_comment_id) == (
        "authorization-record-malformed", ("host.trusted-record-malformed",), 1,
    )
    assert len(host.posts) == 1


def test_owner_receipt_bound_to_another_pr_refuses_like_the_actions_source():
    host = Connector()
    _seed(host, 1, 32861845, _receipt_body(_record(), pr=2))
    assert host.submit(1)[0].status == "authorization-record-malformed"


def test_owner_canonical_receipt_is_accepted_by_the_scan():
    host = Connector()
    _seed(host, 1, 32861845, _receipt_body(_record(decision=OTHER_DECISION)))
    assert host.submit(1)[0].status == "submitted"


def _malformed_record(**changes):
    payload = json.loads(_record().splitlines()[1])
    payload.pop("state")
    payload.update(changes)
    return "agent-os-pr-refresh-authorization/v1\n" + json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
    )


@pytest.mark.parametrize(("changes", "status"), [
    ({"expected_head_sha": "9" * 40}, "submitted"),
    ({"expected_main_sha": "b" * 40}, "submitted"),
    ({}, "authorization-record-malformed"),
    ({"expected_head_sha": "9" * 40, "pr_number": 2}, "authorization-record-malformed"),
    ({"expected_head_sha": "9" * 40, "repository": "other/agent-os"}, "authorization-record-malformed"),
    ({"expected_head_sha": "bad"}, "authorization-record-malformed"),
])
def test_malformed_record_is_tolerated_only_when_provably_historical(changes, status):
    host = Connector()
    _seed(host, 1, 32861845, _malformed_record(**changes))
    assert host.submit(1)[0].status == status


def test_bot_receipt_garbage_and_foreign_receipts_do_not_affect_submission():
    host = Connector()
    _seed(host, 1, BOT, "agent-os-pr-refresh-authorization-receipt/v1\nnot json")
    _seed(host, 1, BOT, _receipt_body(_record(), pr=2))
    _seed(host, 1, BOT, _receipt_body(_record(), repository="other/agent-os"))
    _seed(host, 1, BOT, "agent-os-pr-refresh-authorization/v1\nnot json")
    result = host.submit(1)[0]
    assert (result.status, result.resumed) == ("submitted", False)


def test_foreign_bound_bot_receipt_does_not_mark_own_record_terminal():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    _seed(host, 1, BOT, _receipt_body(_record(), pr=2))
    result = host.submit(1)[0]
    assert (result.status, result.resumed) == ("submitted", True)


def test_shared_issue_lane_is_released_only_by_a_terminal_receipt():
    host = Connector()
    host.prs[1] = replace(host.prs[1], issue_number=102)
    first = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION)
    assert [(r.status, r.reason_codes) for r in first] == [
        ("submitted", ()), ("shared-issue-deferred", ("host.linked-issue-lane-held",)),
    ]
    # Same turn, same set, no receipt yet: the lane stays held.
    held = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION)
    assert [(r.status, r.reason_codes) for r in held] == [
        ("decision-already-recorded", ("host.decision-recorded:trigger-present",)),
        ("shared-issue-deferred", ("host.linked-issue-lane-held",)),
    ]
    assert len(host.posts) == 2
    # Actions publishes the terminal receipt: the same call now submits #1.
    _seed(host, 2, BOT, _receipt_body(host.posts[0].body, pr=2))
    released = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION)
    assert [(r.pr_number, r.status) for r in released] == [
        (2, "decision-already-recorded"), (1, "submitted"),
    ]
    assert [c.target for c in host.posts[3:]] == [1, 102]


@pytest.mark.parametrize("status", ["authorization-record-malformed", "prior-authorization-current"])
def test_zero_post_refusals_still_hold_the_issue_lane(status):
    host = Connector()
    host.prs[1] = replace(host.prs[1], issue_number=102)
    body = "agent-os-pr-refresh-authorization/v1\nnot json" if status.startswith("authorization") else (
        _record(decision=OTHER_DECISION, head="2" * 40, pr=2, paths=("2.py",))
    )
    _seed(host, 2, 32861845, body)
    results = submit_refresh_batch(host, pr_numbers=(2, 1), decision_reference=DECISION)
    assert [r.status for r in results] == [status, "shared-issue-deferred"]


def _view(result):
    return (
        result.pr_number, result.status, result.approval_comment_id, result.trigger_comment_id,
        result.reason_codes, result.evidence_comment_id, result.resumed,
    )


@pytest.mark.parametrize(("seed", "expected"), [
    (lambda h: _seed(h, 1, 32861845, "agent-os-pr-refresh-authorization/v1\nnot json"),
     (1, "authorization-record-malformed", None, None, ("host.trusted-record-malformed",), 1, False)),
    (lambda h: _seed(h, 1, 32861845, _record(decision=OTHER_DECISION)),
     (1, "prior-authorization-current", None, None, ("host.prior-authorization-current",), 1, False)),
    (lambda h: (_seed(h, 1, 32861845, _record()), _seed(h, 1, BOT, _receipt_body(_record()))),
     (1, "decision-already-recorded", 1, None, ("host.decision-recorded:receipt-present",), 1, False)),
    (lambda h: _seed(h, 1, 32861845, _record(head="9" * 40)),
     (1, "decision-already-recorded", 1, None, ("host.decision-recorded:authorization-not-current",), 1, False)),
    (lambda h: (_seed(h, 1, 32861845, _record()), _seed(h, 101, 32861845, "/agent-os refresh-pr 1")),
     (1, "decision-already-recorded", 1, None, ("host.decision-recorded:trigger-present",), 1, False)),
    (lambda h: (_seed(h, 1, 32861845, _record()), _seed(h, 1, 32861845, _record(decision=OTHER_DECISION))),
     (1, "prior-authorization-current", 1, None, ("host.prior-authorization-current",), 2, False)),
    (lambda h: _seed(h, 1, 32861845, _record()),
     (1, "submitted", 1, 2, (), None, True)),
])
def test_every_conversation_decision_reports_exactly(seed, expected):
    host = Connector()
    seed(host)
    before = len(host.posts)
    assert _view(host.submit(1)[0]) == expected
    assert len(host.posts) == before + (1 if expected[1] == "submitted" else 0)


def test_newest_own_record_is_named_when_several_are_not_current():
    host = Connector()
    _seed(host, 1, 32861845, _record(head="8" * 40))
    _seed(host, 1, 32861845, _record(head="9" * 40))
    assert _view(host.submit(1)[0])[2:6] == (
        2, None, ("host.decision-recorded:authorization-not-current",), 2,
    )


def test_resume_scope_change_reports_pr_and_approval():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    host.drift_at = 2
    assert _view(host.submit(1)[0]) == (1, "scope-changed", 1, None, (), None, True)


@pytest.mark.parametrize("first", [
    lambda h: _seed(h, 1, BOT, "not a receipt at all"),
    lambda h: _seed(h, 1, BOT, "agent-os-pr-refresh-authorization-receipt/v1\nnot json"),
    lambda h: _seed(h, 1, BOT, _receipt_body(_record(decision=OTHER_DECISION))),
    lambda h: _seed(h, 1, 99, "anything"),
    lambda h: _seed(h, 1, 32861845, "an ordinary owner comment"),
    lambda h: _seed(h, 1, 32861845, _receipt_body(_record(decision=OTHER_DECISION))),
    lambda h: _seed(h, 1, 32861845, _malformed_record(expected_head_sha="9" * 40)),
    lambda h: _seed(h, 1, 32861845, _record(decision=OTHER_DECISION, head="9" * 40)),
])
def test_scan_keeps_reading_past_every_skippable_comment(first):
    host = Connector()
    first(host)
    own = _seed(host, 1, 32861845, _record())
    result = host.submit(1)[0]
    assert (result.status, result.approval_comment_id, result.resumed) == ("submitted", own, True)


def test_scan_keeps_reading_past_bot_garbage_to_a_terminal_receipt():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    _seed(host, 1, BOT, "agent-os-pr-refresh-authorization-receipt/v1\nnot json")
    _seed(host, 1, BOT, _receipt_body(_record(), pr=2))
    _seed(host, 1, BOT, _receipt_body(_record()))
    assert host.submit(1)[0].reason_codes == ("host.decision-recorded:receipt-present",)


def test_comment_from_another_target_refuses_with_a_reason():
    host = Connector()
    host.read_comments = lambda pr: (RefreshComment(7, pr + 1, 32861845, "x"),)
    assert _view(host.submit(1)[0]) == (
        1, "preflight-unavailable", None, None, ("host.comment-target-mismatch",), None, False,
    )
    assert host.posts == []


def test_trigger_must_be_strictly_newer_than_the_approval():
    host = Connector()
    _seed(host, 1, 32861845, _record())
    original = host.read_comments

    def with_same_id_trigger(target):
        rows = original(target)
        if target == 101:
            rows += (RefreshComment(1, 101, 32861845, "/agent-os refresh-pr 1"),)
        return rows

    host.read_comments = with_same_id_trigger
    assert host.submit(1)[0].resumed is True


@pytest.mark.parametrize("decision", [None, 7, "owner-chat:sha256:" + "a" * 63, "x" + DECISION])
def test_bad_decision_reference_is_refused_before_any_io(decision):
    host = Connector()
    with pytest.raises(ValueError, match="^expected bounded, unique PR targets and a trusted host decision reference$"):
        submit_refresh_batch(host, pr_numbers=(1,), decision_reference=decision)
    assert not host.scope_reads and not host.posts


def test_batch_of_ten_is_accepted():
    host = Connector()
    host.prs = {pr: replace(host.prs[1], pr_number=pr, issue_number=pr + 100) for pr in range(1, 11)}
    assert [r.status for r in host.submit(*range(1, 11))] == ["submitted"] * 10


def test_deferred_member_does_not_stop_later_members():
    host = Connector()
    host.prs[3] = replace(host.prs[1], pr_number=3, issue_number=103)
    host.prs[2] = replace(host.prs[2], issue_number=101)
    results = host.submit(1, 2, 3)
    assert [r.status for r in results] == ["submitted", "shared-issue-deferred", "submitted"]
