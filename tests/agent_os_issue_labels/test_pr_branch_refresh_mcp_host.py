"""GitHub MCP host-shim tests: MCP-shaped mocked fakes only, no network.

Each test drives ``approve_refresh_from_chat_via_mcp`` against an
in-memory fake of the owner-connected GitHub MCP tools plus a simulated
Actions runner. The fake deliberately returns MCP shapes, not REST
shapes: string comment ids, no ``issue_url`` / ``repository_url`` /
``pull_request`` fields, and ``repo.full_name`` without ``repo.id``.
"""
import json

import pytest

from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_source import (
    RefreshAuthorizationReceipt,
    serialize_refresh_authorization_receipt,
)
from scripts.agent_os_issue_labels.pr_branch_refresh_chat_host import OwnerChatTurn
from scripts.agent_os_issue_labels.pr_branch_refresh_mcp_host import (
    McpRefreshBinding,
    approve_refresh_from_chat_via_mcp,
)

OWNER_ID = 32861845
ACTIONS_BOT_ID = 41898282
PR = 1
ISSUE = 101
HEAD = "1" * 40
NEW_HEAD = "2" * 40
MAIN = "a" * 40
TURN = OwnerChatTurn(host_name="muse", turn_id="turn-0001", owner_id=OWNER_ID)


class FakeClock:
    """Injectable clock/sleeper: sleeping advances time instantly."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeMcp:
    """In-memory GitHub MCP tools plus simulated Actions runner."""

    def __init__(self, *, rows=None, changed_files=1):
        self.head_sha = HEAD
        self.main_sha = MAIN
        self.rows = rows if rows is not None else [{"filename": "one.py", "status": "modified"}]
        self.changed_files = changed_files
        self.comments = []  # dicts: id, target, author_id, body
        self.posts = []  # (target, body) add_issue_comment attempts
        self.calls = []  # (tool_name, arguments)
        # Behaviour switches set by individual tests.
        self.actions_mode = "success"  # success|refusal|none
        self.wrong_actor = False
        self.append_footer = False
        self.fail_approval_after_recording = False
        self.drift_head_after_approval = False
        self.head_full_name = "Blummer92/agent-os"
        self.base_full_name = "Blummer92/agent-os"
        self.head_repo_id = None
        self.base_repo_id = None
        self.issue_html_kind = "issues"  # issues|pull|missing
        self.post_response_shape = "id"  # id|comment|bad
        self.corrupt_comment_html = False
        self.fail_ancestry = False
        self.history = [NEW_HEAD, "b" * 40, MAIN]

    # -- injected MCP boundary -----------------------------------------
    def __call__(self, tool_name, arguments):
        self.calls.append((tool_name, dict(arguments)))
        assert arguments["owner"] == "Blummer92" and arguments["repo"] == "agent-os"
        if tool_name == "pull_request_read":
            return self._pull_request_read(arguments)
        if tool_name == "issue_read":
            return self._issue_read(arguments)
        if tool_name == "list_commits":
            return self._list_commits(arguments)
        if tool_name == "add_issue_comment":
            return self._add_issue_comment(arguments)
        raise AssertionError(f"unexpected MCP tool {tool_name}")

    def _pull_request_read(self, arguments):
        method = arguments["method"]
        if method == "get":
            assert arguments["pullNumber"] == PR
            return {
                "number": PR, "state": "open", "title": "Refresh candidate",
                "body": f"Part of #{ISSUE}",
                "html_url": f"https://github.com/Blummer92/agent-os/pull/{PR}",
                "base": {"ref": "main", "sha": self.main_sha,
                         "repo": self._repo(self.base_full_name, self.base_repo_id)},
                "head": {"ref": "feature", "sha": self.head_sha,
                         "repo": self._repo(self.head_full_name, self.head_repo_id)},
                "changed_files": self.changed_files,
            }
        if method == "get_files":
            return self._slice(self.rows, arguments)
        if method == "get_comments":
            return self._comment_rows(arguments["pullNumber"], arguments)
        raise AssertionError(f"unexpected pull_request_read method {method}")

    def _issue_read(self, arguments):
        method = arguments["method"]
        if method == "get":
            assert arguments["issue_number"] == ISSUE
            payload = {"number": ISSUE, "state": "open", "title": "Linked issue"}
            if self.issue_html_kind != "missing":
                payload["html_url"] = (
                    f"https://github.com/Blummer92/agent-os/{self.issue_html_kind}/{ISSUE}"
                )
            return payload
        if method == "get_comments":
            return self._comment_rows(arguments["issue_number"], arguments)
        raise AssertionError(f"unexpected issue_read method {method}")

    def _list_commits(self, arguments):
        if arguments["sha"] == "main":
            assert arguments["perPage"] == 1
            return [{"sha": self.main_sha}]
        if self.fail_ancestry:
            raise RuntimeError("list_commits unavailable")
        assert arguments["sha"] == NEW_HEAD
        page, per_page = arguments["page"], arguments["perPage"]
        chunk = self.history[(page - 1) * per_page: page * per_page]
        return [{"sha": sha} for sha in chunk]

    def _add_issue_comment(self, arguments):
        target, body = arguments["issue_number"], arguments["body"]
        self.posts.append((target, body))
        stored = body + "\n\n---\n_Generated by Some Host_" if self.append_footer else body
        comment = {
            "id": len(self.comments) + 1,
            "target": target,
            "author_id": 99 if self.wrong_actor else OWNER_ID,
            "body": stored,
        }
        self.comments.append(comment)
        if target == PR and self.drift_head_after_approval:
            self.head_sha = "9" * 40
        if target == PR and self.fail_approval_after_recording:
            raise TimeoutError("MCP timed out after recording the comment")
        if target == ISSUE and body == f"/agent-os refresh-pr {PR}":
            self._run_actions()
        if self.post_response_shape == "id":
            return {"id": str(comment["id"])}
        if self.post_response_shape == "comment":
            return {"comment": {"id": comment["id"]}}
        if self.post_response_shape == "leading-zero":
            return {"id": "0" + str(comment["id"])}
        return {"unexpected": True}

    # -- simulated governed Actions runner ------------------------------
    def _run_actions(self):
        if self.actions_mode == "none":
            return
        approval = next(
            c for c in self.comments
            if c["target"] == PR and c["body"].startswith("agent-os-pr-refresh-authorization/v1\n")
        )
        record = json.loads(approval["body"].splitlines()[1])
        if self.actions_mode == "refusal":
            receipt = RefreshAuthorizationReceipt(
                schema_version="1.0", repository="Blummer92/agent-os", pr_number=PR,
                authorization_id=record["authorization_id"],
                admitted_head_sha=record["expected_head_sha"],
                admitted_main_sha=record["expected_main_sha"],
                mutation_attempted=True, mutation_succeeded=False,
                terminal_status="blocked",
                reason_codes=("refresh.conflict", "scope.changed"),
            )
        else:
            self.head_sha = NEW_HEAD
            receipt = RefreshAuthorizationReceipt(
                schema_version="1.0", repository="Blummer92/agent-os", pr_number=PR,
                authorization_id=record["authorization_id"],
                admitted_head_sha=record["expected_head_sha"],
                admitted_main_sha=record["expected_main_sha"],
                mutation_attempted=True, mutation_succeeded=True,
                terminal_status="converged",
                reason_codes=("branch.current-proven", "refresh.rebased"),
            )
        self.comments.append({
            "id": len(self.comments) + 1,
            "target": PR,
            "author_id": ACTIONS_BOT_ID,
            "body": serialize_refresh_authorization_receipt(receipt),
        })

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _repo(full_name, repo_id):
        repo = {"full_name": full_name}
        if repo_id is not None:
            repo["id"] = repo_id
        return repo

    @staticmethod
    def _slice(rows, arguments):
        page, per_page = arguments["page"], arguments["perPage"]
        return [dict(row) for row in rows[(page - 1) * per_page: page * per_page]]

    def _comment_rows(self, target, arguments):
        kind = "pull" if target == PR else "issues"
        rows = []
        for comment in self.comments:
            if comment["target"] != target:
                continue
            html_target = target + 1 if self.corrupt_comment_html else target
            rows.append({
                "id": str(comment["id"]),
                "body": comment["body"],
                "user": {"login": "someone", "id": comment["author_id"]},
                "html_url": (
                    f"https://github.com/Blummer92/agent-os/{kind}/{html_target}"
                    f"#issuecomment-{comment['id']}"
                ),
            })
        return self._slice(rows, arguments)

    def seed_comments(self, count, target=PR):
        for _ in range(count):
            self.comments.append({
                "id": len(self.comments) + 1,
                "target": target,
                "author_id": 99,
                "body": "filler",
            })

    def approve(self, clock=None, turn=TURN):
        clock = clock or FakeClock()
        return approve_refresh_from_chat_via_mcp(
            pr_numbers=(PR,), turn=turn, mcp_call=self,
            poll_timeout_seconds=30.0, poll_interval_seconds=10.0,
            clock=clock, sleeper=clock.sleep,
        )


def test_happy_path_two_posts_and_verified_through_mcp_shim():
    # 1. Arrange MCP shapes: string comment ids, no repo.id /
    #    repository_url / pull_request / issue_url fields.
    mcp = FakeMcp()

    # 2. Act: one owner approval turn through the MCP binding.
    outcome, = mcp.approve()

    # 3. Assert exactly two add_issue_comment posts, approval then trigger.
    actual_targets = [target for target, _ in mcp.posts]
    assert actual_targets == [PR, ISSUE], f"expected two posts, got {actual_targets}"
    assert mcp.posts[1][1] == f"/agent-os refresh-pr {PR}"

    # 4. Assert verified refreshed, ancestry named honestly, main read
    #    via list_commits sha=main perPage=1.
    assert outcome.status == "verified-refreshed", f"unexpected outcome {outcome}"
    assert outcome.ancestry_evidence == "commit-membership"
    assert outcome.observed_head_sha == NEW_HEAD
    assert outcome.observed_main_sha == MAIN
    main_reads = [
        args for tool, args in mcp.calls
        if tool == "list_commits" and args.get("sha") == "main"
    ]
    assert main_reads and all(args["perPage"] == 1 for args in main_reads)


@pytest.mark.parametrize("shape", ["id", "comment"])
def test_post_response_id_shapes_are_extracted_and_validated(shape):
    # 1. Arrange each accepted add_issue_comment response shape.
    mcp = FakeMcp()
    mcp.post_response_shape = shape

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert the id was extracted and the refresh verified.
    assert outcome.status == "verified-refreshed", f"shape {shape}: {outcome}"
    assert outcome.submission.approval_comment_id == 1
    assert outcome.submission.trigger_comment_id == 2


def test_bad_post_response_shape_fails_closed_without_repost():
    # 1. Arrange an add_issue_comment response with no usable id.
    mcp = FakeMcp()
    mcp.post_response_shape = "bad"

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert one attempt only, unconfirmed, reconciled by readback.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert len(mcp.posts) == 1, f"expected no repost, got {mcp.posts}"
    assert outcome.reconciled_comment_id == 1


def test_footer_appended_body_is_unconfirmed_and_never_reposted():
    # 1. Arrange a host that appends an unknown attribution footer.
    mcp = FakeMcp()
    mcp.append_footer = True

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert byte-exact readback fails closed: no trigger, no repost.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert [target for target, _ in mcp.posts] == [PR]
    assert outcome.reconciled_comment_id is None


def test_uncertain_write_reconciles_by_readback_then_replay_resumes_trigger():
    # 1. Arrange: approval post raises after recording the comment.
    mcp = FakeMcp()
    mcp.fail_approval_after_recording = True

    # 2. Act, then replay the same turn.
    outcome, = mcp.approve()
    mcp.fail_approval_after_recording = False
    replay, = mcp.approve()

    # 3. Assert reconciliation found the record, and the replay posted
    #    only the trigger under it (no second authorization) and verified.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert outcome.reconciled_comment_id == 1
    assert replay.status == "verified-refreshed", f"unexpected outcome {replay}"
    assert replay.submission.resumed is True
    assert [target for target, _ in mcp.posts] == [PR, ISSUE]


@pytest.mark.parametrize("side", ["head", "base"])
def test_full_name_mismatch_fails_closed_before_any_post(side):
    # 1. Arrange a repo full_name that does not prove the canonical repo.
    mcp = FakeMcp()
    setattr(mcp, f"{side}_full_name", "someone-else/agent-os")

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert scope rejection with zero posts.
    assert outcome.status == "scope-unverified", f"unexpected outcome {outcome}"
    assert mcp.posts == [], f"expected no posts, got {mcp.posts}"


@pytest.mark.parametrize(("kind", "expected"), [
    ("pull", "scope-unverified"),       # linked target proven to be a PR
    ("missing", "preflight-unavailable"),  # issue kind unproven: raise
])
def test_issue_kind_must_be_proven_by_html_url(kind, expected):
    # 1. Arrange the linked-issue html_url shape.
    mcp = FakeMcp()
    mcp.issue_html_kind = kind

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert fail-closed refusal with zero posts.
    assert outcome.status == expected, f"unexpected outcome {outcome}"
    assert mcp.posts == [], f"expected no posts, got {mcp.posts}"


def test_pagination_completeness_across_files_and_comments():
    # 1. Arrange 150 changed files and 150 pre-existing PR comments, so
    #    both lists need a second page under the short-final-page rule.
    rows = [{"filename": f"file-{i}.py", "status": "modified"} for i in range(150)]
    mcp = FakeMcp(rows=rows, changed_files=150)
    mcp.seed_comments(150)

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert verified, and page 2 was actually read for both lists.
    assert outcome.status == "verified-refreshed", f"unexpected outcome {outcome}"
    file_pages = {
        args["page"] for tool, args in mcp.calls
        if tool == "pull_request_read" and args.get("method") == "get_files"
    }
    comment_pages = {
        args["page"] for tool, args in mcp.calls
        if tool == "pull_request_read" and args.get("method") == "get_comments"
    }
    assert file_pages == {1, 2}, f"expected two file pages, got {file_pages}"
    assert 2 in comment_pages, f"expected second comment page, got {comment_pages}"


def test_oversized_comment_list_fails_closed_before_any_post():
    # 1. Arrange more PR comments than the 512 cap.
    mcp = FakeMcp()
    mcp.seed_comments(513)

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert refusal with zero posts.
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert mcp.posts == [], f"expected no posts, got {mcp.posts}"


def test_oversized_file_list_fails_closed_before_any_post():
    # 1. Arrange more changed files than the 256 cap.
    rows = [{"filename": f"file-{i}.py", "status": "modified"} for i in range(257)]
    mcp = FakeMcp(rows=rows, changed_files=257)

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert refusal with zero posts.
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert mcp.posts == [], f"expected no posts, got {mcp.posts}"


@pytest.mark.parametrize(("history", "fail", "expected_reason"), [
    # Complete history without the expected main: absent.
    ([NEW_HEAD, "b" * 40], False,
     "host.ancestry-unproven:commit-membership-absent"),
    # Budget exhausted on full pages: incomplete, not absent.
    ([NEW_HEAD] + [f"{i:040x}" for i in range(3, 1003)], False,
     "host.ancestry-unproven:commit-membership-incomplete"),
    # list_commits failure: unavailable.
    ([NEW_HEAD, MAIN], True,
     "host.ancestry-unproven:commit-membership-unavailable"),
])
def test_unproven_membership_is_unverified_never_refused(history, fail, expected_reason):
    # 1. Arrange a successful receipt but unprovable ancestry membership.
    mcp = FakeMcp()
    mcp.history = history
    mcp.fail_ancestry = fail

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert unverified with the exact reason, receipt still reported.
    assert outcome.status == "unverified", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.ancestry_evidence == "commit-membership"
    assert outcome.reason_codes == (expected_reason,)
    assert outcome.receipt_terminal_status == "converged"


def test_replay_of_same_turn_posts_no_second_pair():
    # 1. Arrange and act: a successful approval turn.
    mcp = FakeMcp()
    first, = mcp.approve()
    assert first.status == "verified-refreshed"
    posts_after_first = list(mcp.posts)

    # 2. Act: replay the identical turn material.
    replay, = mcp.approve()

    # 3. Assert decision-already-recorded and no second pair.
    assert replay.status == "decision-already-recorded", f"unexpected outcome {replay}"
    assert mcp.posts == posts_after_first


def test_wrong_actor_on_readback_stops_without_trigger():
    # 1. Arrange comments landing under a non-owner author id.
    mcp = FakeMcp()
    mcp.wrong_actor = True

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert unconfirmed approval and no trigger post.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert [target for target, _ in mcp.posts] == [PR]


def test_stale_head_after_approval_refuses_without_trigger():
    # 1. Arrange the head moving after the approval comment lands.
    mcp = FakeMcp()
    mcp.drift_head_after_approval = True

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert scope-changed with zero trigger comments.
    assert outcome.status == "scope-changed", f"unexpected outcome {outcome}"
    assert [target for target, _ in mcp.posts] == [PR]


def test_actions_refusal_receipt_returns_exact_reasons():
    # 1. Arrange Actions consuming the authorization and refusing.
    mcp = FakeMcp()
    mcp.actions_mode = "refusal"

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert exact refusal reasons, head unchanged, not refreshed.
    assert outcome.status == "actions-refused", f"unexpected outcome {outcome}"
    assert outcome.reason_codes == ("refresh.conflict", "scope.changed")
    assert outcome.observed_head_sha == HEAD


def test_single_comment_read_unknown_id_fails_closed():
    # 1. Arrange a binding that has seen no comments.
    binding = McpRefreshBinding(FakeMcp())

    # 2. Act and assert: unknown comment id raises, never guesses a target.
    with pytest.raises(ValueError, match="unknown"):
        binding.get("https://api.github.com/repos/Blummer92/agent-os/issues/comments/4242")


def test_comment_html_url_mismatch_fails_closed():
    # 1. Arrange comment rows whose html_url names a different target.
    mcp = FakeMcp()
    mcp.corrupt_comment_html = True
    mcp.seed_comments(1)

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert refusal before any post.
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert mcp.posts == [], f"expected no posts, got {mcp.posts}"


# -- QA findings on #4440 (F-01, F-02, F-07) -------------------------------

@pytest.mark.parametrize("shape", ["bad", "leading-zero"])
def test_unproven_post_shape_then_same_turn_replay_posts_only_the_trigger(shape):
    # 1. Arrange: the approval lands but its response shape is unproven.
    mcp = FakeMcp()
    mcp.post_response_shape = shape
    outcome, = mcp.approve()
    assert (outcome.status, outcome.reconciled_comment_id) == ("approval-unconfirmed", 1)

    # 2. Act: replay the same turn once the connector answers normally.
    mcp.post_response_shape = "id"
    replay, = mcp.approve()

    # 3. Assert only the trigger posted, under the landed approval.
    assert replay.status == "verified-refreshed", f"unexpected outcome {replay}"
    assert (replay.submission.approval_comment_id, replay.submission.resumed) == (1, True)
    assert [target for target, _ in mcp.posts] == [PR, ISSUE]


def test_footered_record_then_new_turn_refuses_with_reason_not_silently():
    # 1. Arrange: a footer-appended approval record sits on the PR.
    mcp = FakeMcp()
    mcp.append_footer = True
    first, = mcp.approve()
    assert first.status == "approval-unconfirmed"

    # 2. Act: a later turn, footer or not.
    mcp.append_footer = False
    other_turn = OwnerChatTurn(host_name="muse", turn_id="turn-0002", owner_id=OWNER_ID)
    second, = mcp.approve(turn=other_turn)

    # 3. Assert an explicit refusal naming the blocking comment, no post.
    assert (second.status, second.reason_codes, second.submission.evidence_comment_id) == (
        "authorization-record-malformed", ("host.trusted-record-malformed",), 1,
    )
    assert [target for target, _ in mcp.posts] == [PR]


@pytest.mark.parametrize("side", ["head", "base"])
def test_canonical_repo_id_under_another_full_name_is_a_contradiction(side):
    # 1. Arrange: canonical numeric id, but a full_name naming another repo.
    mcp = FakeMcp()
    setattr(mcp, f"{side}_full_name", "evil/agent-os")
    setattr(mcp, f"{side}_repo_id", 1289370915)

    # 2. Act.
    outcome, = mcp.approve()

    # 3. Assert the contradiction raises before any post.
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert mcp.posts == []


@pytest.mark.parametrize(("full_name", "repo_id", "expected"), [
    ("Blummer92/agent-os", 1289370915, "verified-refreshed"),
    ("blummer92/AGENT-OS", "1289370915", "verified-refreshed"),
    ("Blummer92/agent-os", 7, "preflight-unavailable"),
    ("someone-else/agent-os", 7, "scope-unverified"),
])
def test_repo_id_and_full_name_must_agree(full_name, repo_id, expected):
    mcp = FakeMcp()
    mcp.head_full_name, mcp.head_repo_id = full_name, repo_id
    outcome, = mcp.approve()
    assert outcome.status == expected, f"unexpected outcome {outcome}"


@pytest.mark.parametrize("full_name", ["", None, 7])
def test_missing_full_name_is_unproven_not_merely_mismatched(full_name):
    mcp = FakeMcp()
    mcp.head_full_name = full_name
    outcome, = mcp.approve()
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert mcp.posts == []


@pytest.mark.parametrize(("repo", "message"), [
    ([], "^MCP pull request head repo payload is not an object$"),
    ({}, "^MCP pull request head repo has no full_name$"),
    ({"full_name": "Blummer92/agent-os", "id": "x"}, "^MCP head repo id is not a positive integer id$"),
    ({"full_name": "evil/agent-os", "id": 1289370915}, "^MCP pull request head repo id contradicts full_name$"),
])
def test_repo_identity_refusals_name_the_side_and_reason(repo, message):
    from scripts.agent_os_issue_labels.pr_branch_refresh_mcp_host import McpRefreshBinding

    with pytest.raises(ValueError, match=message):
        McpRefreshBinding._repo_id(repo, "head")
