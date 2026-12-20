"""Chat-host binding tests: mocked GitHub I/O only, no network.

Each test drives the one approval entry point
``approve_refresh_from_chat`` against an in-memory fake of the host's
owner-connected GitHub connector (``get`` / ``post_comment``) plus a
simulated Actions runner that reacts to the trigger comment the way
``pr_branch_refresh_actions_runner`` does: it may publish the canonical
authorization-consumption receipt comment as github-actions[bot] and
move the PR head.
"""
import json
import re

import pytest

from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_source import (
    RefreshAuthorizationReceipt,
    serialize_refresh_authorization_receipt,
)
from scripts.agent_os_issue_labels.pr_branch_refresh_chat_host import (
    OwnerChatTurn,
    approve_refresh_from_chat,
    derive_decision_reference,
)

OWNER_ID = 32861845
ACTIONS_BOT_ID = 41898282
ROOT = "https://api.github.com/repos/Blummer92/agent-os"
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
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeGitHub:
    """In-memory owner-connected connector plus simulated Actions runner."""

    def __init__(self, *, body="Part of #101", rows=None, changed_files=1):
        self.head_sha = HEAD
        self.main_sha = MAIN
        self.body = body
        self.rows = rows if rows is not None else [{"filename": "one.py", "status": "modified"}]
        self.changed_files = changed_files
        self.comments = []  # dicts: id, target, author_id, body
        self.posts = []  # (target, body) owner post attempts, in order
        self.gets = []
        # Behaviour switches set by individual tests.
        self.actions_mode = "success"  # success|validation-failing|refusal|none|head-only
        self.wrong_actor = False
        self.fail_approval_after_recording = False
        self.drift_head_after_approval = False
        self.scope_changes_on_refresh = False
        self.main_in_new_head_history = True

    # -- connector boundary injected into the host module -----------------
    def get(self, url):
        self.gets.append(url)
        route = url.removeprefix(ROOT + "/")
        repo = {"id": 1289370915}
        if route == f"pulls/{PR}":
            return {
                "number": PR, "state": "open", "title": "Refresh candidate",
                "body": self.body,
                "base": {"ref": "main", "repo": repo},
                "head": {"repo": repo, "sha": self.head_sha},
                "changed_files": self.changed_files,
            }
        if route == f"issues/{ISSUE}":
            return {"number": ISSUE, "state": "open", "repository_url": ROOT}
        if route == f"pulls/{PR}/files?per_page=100&page=1":
            return [dict(row) for row in self.rows]
        if route == "branches/main":
            return {"commit": {"sha": self.main_sha}}
        match = re.fullmatch(r"issues/(\d+)/comments\?per_page=100&page=1", route)
        if match:
            target = int(match.group(1))
            return [self._row(c) for c in self.comments if c["target"] == target]
        match = re.fullmatch(r"issues/comments/(\d+)", route)
        if match:
            comment_id = int(match.group(1))
            return self._row(next(c for c in self.comments if c["id"] == comment_id))
        match = re.fullmatch(r"commits\?sha=([0-9a-f]{40})&per_page=100&page=1", route)
        if match:
            history = [match.group(1), "b" * 40]
            if self.main_in_new_head_history:
                history.append(MAIN)
            return [{"sha": sha} for sha in history]
        raise AssertionError(f"unexpected GET {url}")

    def post_comment(self, target, body):
        self.posts.append((target, body))
        comment = {
            "id": len(self.comments) + 1,
            "target": target,
            "author_id": 99 if self.wrong_actor else OWNER_ID,
            "body": body,
        }
        self.comments.append(comment)
        if target == PR and self.drift_head_after_approval:
            self.head_sha = "9" * 40
        if target == PR and self.fail_approval_after_recording:
            raise TimeoutError("connector timed out after recording the comment")
        if target == ISSUE and body == f"/agent-os refresh-pr {PR}":
            self._run_actions()
        return comment["id"]

    # -- simulated governed Actions runner --------------------------------
    def _run_actions(self):
        if self.actions_mode == "none":
            return
        if self.actions_mode == "head-only":
            self.head_sha = NEW_HEAD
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
            if self.scope_changes_on_refresh:
                self.rows = [{"filename": "other.py", "status": "modified"}]
            failing = self.actions_mode == "validation-failing"
            receipt = RefreshAuthorizationReceipt(
                schema_version="1.0", repository="Blummer92/agent-os", pr_number=PR,
                authorization_id=record["authorization_id"],
                admitted_head_sha=record["expected_head_sha"],
                admitted_main_sha=record["expected_main_sha"],
                mutation_attempted=True, mutation_succeeded=True,
                terminal_status="validation-failing" if failing else "converged",
                reason_codes=(
                    ("refresh.rebased", "validation.failing") if failing
                    else ("branch.current-proven", "refresh.rebased")
                ),
            )
        self.comments.append({
            "id": len(self.comments) + 1,
            "target": PR,
            "author_id": ACTIONS_BOT_ID,
            "body": serialize_refresh_authorization_receipt(receipt),
        })

    @staticmethod
    def _row(comment):
        return {
            "id": comment["id"],
            "issue_url": f"{ROOT}/issues/{comment['target']}",
            "user": {"id": comment["author_id"]},
            "body": comment["body"],
        }

    def approve(self, clock=None, turn=TURN, pr_numbers=(PR,)):
        clock = clock or FakeClock()
        return approve_refresh_from_chat(
            pr_numbers=pr_numbers, turn=turn,
            get=self.get, post_comment=self.post_comment,
            poll_timeout_seconds=30.0, poll_interval_seconds=10.0,
            clock=clock, sleeper=clock.sleep,
        )


def test_a_one_approval_posts_two_comments_and_verifies_refreshed():
    # 1. Arrange a valid PR and a succeeding Actions runner.
    github = FakeGitHub()

    # 2. Act: one owner approval turn.
    outcome, = github.approve()

    # 3. Assert exactly two owner comments: authorization on the PR,
    #    then the refresh command on the linked issue.
    actual_targets = [target for target, _ in github.posts]
    assert actual_targets == [PR, ISSUE], f"expected approval+trigger posts, got {actual_targets}"
    approval_body, trigger_body = (body for _, body in github.posts)
    assert trigger_body == f"/agent-os refresh-pr {PR}"
    record = json.loads(approval_body.splitlines()[1])
    assert record["owner_decision_reference"] == derive_decision_reference(TURN, (PR,))
    assert record["expected_head_sha"] == HEAD and record["expected_main_sha"] == MAIN
    assert record["allowed_changed_paths"] == ["one.py"]

    # 4. Assert the outcome is verified refreshed via receipt + readback,
    #    correlated to this submission's authorization.
    assert outcome.status == "verified-refreshed", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is True
    assert outcome.submission.status == "submitted"
    assert outcome.authorization_id == record["authorization_id"]
    assert outcome.receipt_terminal_status == "converged"
    assert outcome.reason_codes == ("branch.current-proven", "refresh.rebased")
    assert outcome.expected_head_sha == HEAD
    assert outcome.observed_head_sha == NEW_HEAD
    assert outcome.observed_main_sha == MAIN
    assert outcome.ancestry_evidence == "commit-membership"
    assert any(f"/commits?sha={NEW_HEAD}" in url for url in github.gets), (
        "expected a commit-membership search of the new head history"
    )


def test_b_stale_head_after_approval_binding_refuses_without_trigger():
    # 1. Arrange: the head moves after the approval comment lands, before
    #    the trigger would post.
    github = FakeGitHub()
    github.drift_head_after_approval = True

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert refusal with zero trigger comments.
    assert outcome.status == "scope-changed", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    actual_targets = [target for target, _ in github.posts]
    assert ISSUE not in actual_targets, f"trigger must not post on stale scope, got {actual_targets}"
    assert actual_targets == [PR]


@pytest.mark.parametrize(("rows", "changed_files"), [
    # Rename row missing previous_filename: projector cannot prove scope.
    ([{"filename": "new.py", "status": "renamed"}], 1),
    # Row-count mismatch: file list is incomplete against changed_files.
    ([{"filename": "one.py", "status": "modified"}], 2),
])
def test_c_incomplete_rename_scope_refuses_before_any_comment(rows, changed_files):
    # 1. Arrange an unprovable changed-file scope.
    github = FakeGitHub(rows=rows, changed_files=changed_files)

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert the canonical projector refusal fires through the entry
    #    point before any comment is posted.
    assert outcome.status == "preflight-unavailable", f"unexpected outcome {outcome}"
    assert github.posts == [], f"expected no comments, got {github.posts}"


@pytest.mark.parametrize("body", [
    "No linked issue here.",
    "Part of #101\nPart of #102",
    "~~~text\nPart of #101\n~~~",
])
def test_d_missing_or_invalid_part_of_link_refuses_without_comments(body):
    # 1. Arrange a PR without exactly one canonical Part of link.
    github = FakeGitHub(body=body)

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert refusal and no comments.
    assert outcome.status == "scope-unverified", f"unexpected outcome {outcome}"
    assert github.posts == [], f"expected no comments, got {github.posts}"


def test_e_wrong_actor_on_readback_stops_without_trigger():
    # 1. Arrange: comments land under a non-owner author id.
    github = FakeGitHub()
    github.wrong_actor = True

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert the approval is unconfirmed, reconciliation does not
    #    accept the non-owner record, and no trigger posts.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert outcome.reconciled_comment_id is None
    assert [target for target, _ in github.posts] == [PR]


def test_f_uncertain_write_reconciles_by_readback_without_duplicate():
    # 1. Arrange: the approval post raises after recording the comment.
    github = FakeGitHub()
    github.fail_approval_after_recording = True

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert reconciliation found the landed record, exactly one
    #    comment exists, and nothing was blindly retried.
    assert outcome.status == "approval-unconfirmed", f"unexpected outcome {outcome}"
    assert outcome.reconciled_comment_id == 1
    assert outcome.reason_codes == (
        "host.uncertain-write-reconciled:authorization-record-present",
    )
    assert len(github.posts) == 1, f"expected no duplicate post, got {github.posts}"

    # 4. Replaying the same turn records the decision instead of reposting.
    github.fail_approval_after_recording = False
    replay, = github.approve()
    assert replay.status == "decision-already-recorded"
    assert len(github.posts) == 1


def test_g_replay_of_same_turn_posts_no_second_pair():
    # 1. Arrange and act: a successful approval turn.
    github = FakeGitHub()
    first, = github.approve()
    assert first.status == "verified-refreshed"
    posts_after_first = list(github.posts)

    # 2. Act: replay the identical turn material.
    replay, = github.approve()

    # 3. Assert decision-already-recorded and no second pair of comments.
    assert replay.status == "decision-already-recorded", f"unexpected outcome {replay}"
    assert replay.decision_reference == first.decision_reference
    assert github.posts == posts_after_first


def test_h_actions_refusal_receipt_returns_exact_reasons_not_refreshed():
    # 1. Arrange: Actions consumes the authorization and refuses.
    github = FakeGitHub()
    github.actions_mode = "refusal"

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert the exact refusal reasons, head unchanged, not refreshed.
    assert outcome.status == "actions-refused", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.receipt_terminal_status == "blocked"
    assert outcome.reason_codes == ("refresh.conflict", "scope.changed")
    assert outcome.observed_head_sha == HEAD


def test_i_receipt_never_arrives_is_unverified_not_refreshed():
    # 1. Arrange: trigger posts but no receipt ever appears.
    github = FakeGitHub()
    github.actions_mode = "none"
    clock = FakeClock()

    # 2. Act with a bounded poll.
    outcome, = github.approve(clock=clock)

    # 3. Assert an explicit unverified outcome after the bound.
    assert outcome.status == "unverified", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.reason_codes == ("host.receipt-not-observed",)
    assert clock.now == 30.0, f"poll must stop at its bound, slept to {clock.now}"


def test_j_changed_head_without_matching_receipt_is_not_verified():
    # 1. Arrange: the head moves but no receipt is published.
    github = FakeGitHub()
    github.actions_mode = "head-only"

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert the changed head is observed yet explicitly not verified.
    assert outcome.status == "unverified", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.observed_head_sha == NEW_HEAD
    assert outcome.receipt_comment_id is None


def test_decision_reference_is_deterministic_per_turn_and_pr_set():
    # 1. Same turn and PR set, any order: same reference (replay-safe).
    expected = derive_decision_reference(TURN, (1, 2))
    assert derive_decision_reference(TURN, (2, 1)) == expected
    assert re.fullmatch(r"owner-chat:sha256:[0-9a-f]{64}", expected)

    # 2. Different turn or different PR set: different reference.
    other_turn = OwnerChatTurn(host_name="muse", turn_id="turn-0002", owner_id=OWNER_ID)
    assert derive_decision_reference(other_turn, (1, 2)) != expected
    assert derive_decision_reference(TURN, (1,)) != expected


def test_non_owner_turn_material_refuses_before_any_io():
    # 1. Arrange turn material that does not identify the owner.
    github = FakeGitHub()
    impostor = OwnerChatTurn(host_name="muse", turn_id="turn-0001", owner_id=99)

    # 2. Act and assert refusal with zero reads or writes.
    with pytest.raises(ValueError, match="canonical repository owner"):
        github.approve(turn=impostor)
    assert github.gets == [] and github.posts == []


def test_validation_failing_receipt_is_applied_but_surfaced_verbatim():
    # 1. Arrange: refresh applied, validation failing on the new head.
    github = FakeGitHub()
    github.actions_mode = "validation-failing"

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert verified as refreshed with the failing status visible,
    #    never collapsed into a generic success.
    assert outcome.status == "verified-refreshed", f"unexpected outcome {outcome}"
    assert outcome.receipt_terminal_status == "validation-failing"
    assert outcome.reason_codes == ("refresh.rebased", "validation.failing")


def test_scope_mismatch_after_receipt_fails_verification():
    # 1. Arrange: receipt proves a write, but readback scope widened.
    github = FakeGitHub()
    github.scope_changes_on_refresh = True

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert verification fails closed despite the success receipt.
    assert outcome.status == "verification-failed", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.reason_codes == ("host.changed-path-scope-mismatch",)


def test_expected_main_absent_from_history_is_unverified_not_refused():
    # 1. Arrange: receipt and scope pass, but the expected main is absent
    #    from the new head's complete commit history.
    github = FakeGitHub()
    github.main_in_new_head_history = False

    # 2. Act.
    outcome, = github.approve()

    # 3. Assert unverified with the explicit membership reason: never
    #    verified, and never a fabricated refusal.
    assert outcome.status == "unverified", f"unexpected outcome {outcome}"
    assert outcome.verified_refreshed is False
    assert outcome.ancestry_evidence == "commit-membership"
    assert outcome.reason_codes == ("host.ancestry-unproven:commit-membership-absent",)
