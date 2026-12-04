from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from scripts.agent_os_issue_labels.pr_branch_refresh_actions import BranchRefreshActionsTrigger
from scripts.agent_os_issue_labels.pr_branch_refresh_actions_runner import (
    _append_owner_approval_summary,
    format_refresh_result_line,
    run_branch_refresh_actions,
)
from scripts.agent_os_issue_labels.pr_branch_refresh_authorization import (
    RefreshAuthorization,
    RefreshAuthorizationState,
)
from scripts.agent_os_issue_labels.pr_branch_refresh_authorization_source import (
    AUTHORIZATION_MARKER,
    RECEIPT_MARKER,
    serialize_refresh_authorization_comment,
)

REPO = "Blummer92/agent-os"
HEAD = "1" * 40
MAIN = "2" * 40


def authorization(**overrides) -> RefreshAuthorization:
    values = dict(
        schema_version="1.0",
        repository=REPO,
        pr_number=1619,
        base_branch="main",
        expected_head_sha=HEAD,
        expected_main_sha=MAIN,
        allowed_changed_paths=("a.py",),
        forbidden_paths=(".github/workflows/",),
        required_validation_command_ids=("pytest:pr-branch-refresh",),
        branch_refresh_authorized=True,
        # Justified historical fixture: this is the persisted RefreshAuthorization
        # authorization-source record, not a caller-supplied lifecycle grant (#2218).
        label_write_authorized=True,
        owner_decision_reference="github-owner-decision:1619",
        state=RefreshAuthorizationState.AUTHORIZED,
    )
    values.update(overrides)
    return RefreshAuthorization(**values)


@dataclass
class FakeComment:
    id: int
    body: str
    login: str = "Blummer92"

    @property
    def user(self):
        return SimpleNamespace(login=self.login)

    @property
    def created_at(self):
        return datetime(2026, 9, 4, tzinfo=timezone.utc)


class FakeIssue:
    def __init__(self, comments):
        self.comments = list(comments)
        self.created = []
        self.create_error = None
        self.persist = lambda receipt: receipt
        self.after_create_error = None
        self.read_error = None
        self.read = lambda receipt: receipt
        self.attempts = 0
        self.readbacks = []

    def get_comments(self):
        return iter(self.comments)

    def create_comment(self, body):
        self.attempts += 1
        if self.create_error is not None:
            raise self.create_error
        self.created.append(body)
        comment_id = 99 + self.attempts
        receipt = SimpleNamespace(
            id=comment_id, body=body, issue_url=f"https://api.github.com/repos/{REPO}/issues/1619",
            user=SimpleNamespace(id=41898282, login="github-actions[bot]"),
            performed_via_github_app=SimpleNamespace(id=15368, slug="github-actions"),
            created_at=datetime(2026, 9, 4, tzinfo=timezone.utc),
            updated_at=datetime(2026, 9, 4, tzinfo=timezone.utc),
        )
        stored = self.persist(receipt)
        if stored is not None:
            self.comments.append(stored)
        if self.after_create_error is not None:
            raise self.after_create_error
        # The acknowledgement deliberately cannot prove any persisted field.
        return SimpleNamespace(id=comment_id)

    def get_comment(self, comment_id):
        self.readbacks.append(comment_id)
        if self.read_error is not None:
            raise self.read_error
        return self.read(next(comment for comment in self.comments if comment.id == comment_id))


class FakeRepo:
    def __init__(self, comments):
        self.owner = SimpleNamespace(login="Blummer92", type="User")
        self.issue = FakeIssue(comments)
        self.pr = SimpleNamespace(
            head=SimpleNamespace(sha=HEAD, repo=SimpleNamespace(full_name=REPO)),
            base=SimpleNamespace(ref="main"),
            state="open",
            changed_files=1,
            get_files=lambda: [SimpleNamespace(filename="a.py")],
        )

    def get_issue(self, number):
        assert number == 1619
        return self.issue

    def get_pull(self, number):
        assert number == 1619
        return self.pr

    def get_branch(self, name):
        assert name == "main"
        return SimpleNamespace(commit=SimpleNamespace(sha=MAIN))


class FakeGithub:
    def __init__(self, comments):
        self.repo = FakeRepo(comments)

    def get_repo(self, repository):
        assert repository == REPO
        return self.repo


def trigger():
    return BranchRefreshActionsTrigger(
        status="accepted",
        reason="finite-refresh-operation-requested",
        pr_number=1619,
        repository=REPO,
    )


def converged_refresh(auth, calls):
    def refresh(**kwargs):
        calls.append(kwargs)
        return {
            "status": "converged",
            "authorization_id": auth.authorization_id,
            "authorization_consumed": True,
            "admitted_main_sha": MAIN,
            "old_head_sha": HEAD,
            "new_head_sha": "3" * 40,
            "mutation_count": 1,
            "validation_status": "green",
            "validation_head_sha": "3" * 40,
            "final_current_proven": True,
            "blockers": (),
            "reason_codes": ("branch.current-proven",),
            "rollback_posture": "restore-old-head-with-separate-authorization",
            "side_effects_performed": True,
        }
    return refresh


def test_actions_runner_reacquires_owner_authorization_and_invokes_facade_once():
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(auth, calls),
    )
    assert result.status == "converged"
    assert result.mutation_count == 1
    assert len(calls) == 1
    assert calls[0]["authorization_id"] == auth.authorization_id
    assert calls[0]["expected_head_sha"] == HEAD
    assert calls[0]["current_main_sha"] == MAIN
    assert github.repo.issue.created
    assert "secret" not in github.repo.issue.created[0]



def _published_receipt(github: FakeGithub) -> dict[str, object]:
    body = github.repo.issue.created[-1]
    marker, payload = body.split("\n", 1)
    assert marker == RECEIPT_MARKER
    return json.loads(payload)


def test_actions_runner_converged_receipt_records_proven_write():
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(auth, calls),
    )
    receipt = _published_receipt(github)
    assert result.status == "converged"
    assert receipt["mutation_attempted"] is True
    assert receipt["mutation_succeeded"] is True
    assert receipt["terminal_status"] == "converged"
    assert len(calls) == 1


def test_actions_runner_nonconverged_receipt_without_proof_does_not_claim_write():
    auth = authorization()
    fixtures = (
        ("blocked", "refresh.remote-head-mismatch"),
        ("stale", "main.moved"),
        ("validation-failing", "validation.aggregate-failed"),
    )
    for status, reason in fixtures:
        github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
        calls = []

        def refresh(**kwargs):
            calls.append(kwargs)
            return {
                "status": status,
                "authorization_id": auth.authorization_id,
                "authorization_consumed": True,
                "admitted_main_sha": MAIN,
                "old_head_sha": HEAD,
                "new_head_sha": "3" * 40,
                "mutation_count": 1,
                "reason_codes": (reason,),
                "side_effects_performed": True,
            }

        result = run_branch_refresh_actions(
            trigger=trigger(), github_client=github, repository_root="/repo",
            invocation_id=f"actions:{status}:1", environment={"GITHUB_TOKEN": "secret"},
            refresh_callable=refresh,
        )
        receipt = _published_receipt(github)
        assert result.status == status
        assert result.mutation_count == 1
        assert result.authorization_receipt_published is True
        assert receipt["mutation_attempted"] is True
        assert receipt["mutation_succeeded"] is False
        assert receipt["terminal_status"] == status
        assert receipt["reason_codes"] == [reason]
        assert len(calls) == 1


def test_actions_runner_ignores_only_provably_historical_malformed_authorization():
    historical = authorization(
        expected_head_sha="4" * 40,
        expected_main_sha="5" * 40,
        owner_decision_reference="historical",
    )
    payload = historical.to_dict()
    payload["authorization_id"] = "refresh-authorization:" + "0" * 64
    malformed = AUTHORIZATION_MARKER + "\n" + json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    )
    current = authorization(owner_decision_reference="fresh-main")
    github = FakeGithub([
        FakeComment(10, malformed),
        FakeComment(11, serialize_refresh_authorization_comment(current)),
    ])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:2950:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(current, calls),
    )
    assert result.status == "converged"
    assert result.authorization_id == current.authorization_id
    assert len(calls) == 1


def test_actions_runner_selects_fresh_authorization_over_stale_main_record():
    stale = authorization(expected_main_sha="4" * 40, owner_decision_reference="prior-main")
    current = authorization(owner_decision_reference="fresh-main")
    github = FakeGithub([
        FakeComment(10, serialize_refresh_authorization_comment(stale)),
        FakeComment(11, serialize_refresh_authorization_comment(current)),
    ])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1849:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(current, calls),
    )
    assert result.status == "converged"
    assert result.authorization_id == current.authorization_id
    assert result.mutation_count == 1
    assert len(calls) == 1
    assert calls[0]["authorization_id"] == current.authorization_id


def test_actions_runner_blocks_genuine_two_current_authorization_ambiguity():
    first = authorization(owner_decision_reference="current-a")
    second = authorization(owner_decision_reference="current-b")
    github = FakeGithub([
        FakeComment(10, serialize_refresh_authorization_comment(first)),
        FakeComment(11, serialize_refresh_authorization_comment(second)),
    ])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=lambda **kwargs: calls.append(kwargs),
    )
    assert result.status == "blocked"
    assert result.reason_codes == ("authorization.ambiguous",)
    assert result.mutation_count == 0
    assert not calls


def test_actions_runner_blocks_without_canonical_authorization_before_facade():
    github = FakeGithub([])
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=lambda **kwargs: calls.append(kwargs),
    )
    assert result.status == "blocked"
    assert result.mutation_count == 0
    assert not calls


def test_actions_runner_rejects_moved_head_before_facade():
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    github.repo.pr.head.sha = "4" * 40
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=lambda **kwargs: calls.append(kwargs),
    )
    assert result.status == "blocked"
    assert "head.moved" in result.reason_codes
    assert not calls


def test_actions_runner_never_publishes_receipt_when_no_mutation_attempted():
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])

    def refresh(**kwargs):
        return {
            "status": "blocked",
            "authorization_id": auth.authorization_id,
            "authorization_consumed": False,
            "old_head_sha": HEAD,
            "new_head_sha": None,
            "mutation_count": 0,
            "reason_codes": ("branch.refresh-not-required-or-unknown",),
            "side_effects_performed": False,
        }

    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=refresh,
    )
    assert result.status == "blocked"
    assert result.mutation_count == 0
    assert not github.repo.issue.created


def test_receipt_publication_failure_preserves_refresh_result_and_http_status():
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    github.repo.issue.create_error = SimpleNamespace(status=403)

    class PublicationError(Exception):
        status = 403

    github.repo.issue.create_error = PublicationError("forbidden")
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(auth, calls),
    )

    assert result.status == "needs-decision"
    assert result.refresh_receipt is not None
    assert result.refresh_receipt["status"] == "converged"
    assert result.receipt_publication_http_status == 403
    assert "authorization.receipt-publication-failed" in result.reason_codes
    assert "authorization.receipt-publication-http-403" in result.reason_codes
    assert result.authorization_receipt_published is False


def test_missing_authorization_prepares_copyable_exact_owner_draft(tmp_path):
    github = FakeGithub([])
    calls = []
    request = replace(trigger(), trigger_comment_id=100)
    result = run_branch_refresh_actions(
        trigger=request, github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "do-not-print"},
        refresh_callable=converged_refresh(authorization(), calls),
    )
    assert result.status == "blocked" and result.reason_codes == ("authorization.absent",)
    assert result.mutation_count == 0 and not result.side_effects_performed
    assert not calls and not github.repo.issue.created and result.authorization_id is None
    draft = result.owner_approval_draft
    assert draft is not None
    marker, payload = draft.split("\n")
    body = json.loads(payload)
    assert marker == AUTHORIZATION_MARKER
    assert body["expected_head_sha"] == HEAD and body["expected_main_sha"] == MAIN
    assert body["allowed_changed_paths"] == ["a.py"]
    assert body["branch_refresh_authorized"] is True and body["label_write_authorized"] is False
    assert "do-not-print" not in draft
    assert draft not in format_refresh_result_line(result)
    summary = tmp_path / "summary.md"
    _append_owner_approval_summary(str(summary), result)
    assert draft in summary.read_text()
    assert "not a GitHub approval" in summary.read_text()

    # Exposing the text does not admit it. Only the existing owner-source reader can.
    github.repo.issue.comments = [FakeComment(11, draft, login="github-actions[bot]")]
    bot = run_branch_refresh_actions(
        trigger=request, github_client=github, repository_root="/repo",
        invocation_id="actions:2:1", environment={}, refresh_callable=converged_refresh(authorization(), calls),
    )
    assert bot.status == "blocked" and not calls and not github.repo.issue.created

    github.repo.issue.comments = [FakeComment(12, draft)]
    grant = authorization(
        forbidden_paths=(), label_write_authorized=False,
        required_validation_command_ids=tuple(body["required_validation_command_ids"]),
        owner_decision_reference=body["owner_decision_reference"],
    )
    assert body["authorization_id"] == grant.authorization_id
    owner = run_branch_refresh_actions(
        trigger=request, github_client=github, repository_root="/repo",
        invocation_id="actions:3:1", environment={}, refresh_callable=converged_refresh(grant, calls),
    )
    assert owner.status == "converged" and len(calls) == 1
    assert owner.owner_approval_draft is None and len(github.repo.issue.created) == 1


@pytest.mark.parametrize("case", ["incomplete-scope", "fork", "closed", "wrong-base", "moved-head", "moved-main"])
def test_missing_authorization_omits_draft_without_stable_verified_scope(case):
    github = FakeGithub([])
    pr = github.repo.pr
    if case == "incomplete-scope":
        pr.changed_files = 2
    elif case == "fork":
        pr.head.repo.full_name = "other/agent-os"
    elif case == "closed":
        pr.state = "closed"
    elif case == "wrong-base":
        pr.base.ref = "stack-parent"
    elif case == "moved-head":
        reads = iter((pr, SimpleNamespace(**(vars(pr) | {"head": SimpleNamespace(sha="3" * 40, repo=pr.head.repo)}))))
        github.repo.get_pull = lambda number: next(reads)
    else:
        reads = iter((MAIN, "3" * 40))
        github.repo.get_branch = lambda name: SimpleNamespace(commit=SimpleNamespace(sha=next(reads)))
    calls = []
    result = run_branch_refresh_actions(
        trigger=replace(trigger(), trigger_comment_id=100), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={}, refresh_callable=converged_refresh(authorization(), calls),
    )
    # An incomplete GitHub file list is rejected at evidence acquisition, before
    # any authorization is considered; every other unstable-scope shape still
    # blocks as authorization-absent with no draft. Either way no draft is made.
    expected = (
        ("actions.current-evidence-unavailable",)
        if case == "incomplete-scope"
        else ("authorization.absent",)
    )
    assert result.status == "blocked" and result.reason_codes == expected
    assert result.owner_approval_draft is None and not calls and not github.repo.issue.created


# --- Rename-aware scope projection (PR #4189: 45 rows, 47 Git paths) ---

def _rename_pr(github):
    github.repo.pr.changed_files = 2
    github.repo.pr.get_files = lambda: [
        SimpleNamespace(filename="new.py", status="renamed", previous_filename="old.py"),
        SimpleNamespace(filename="kept.py", status="modified"),
    ]


def test_actions_runner_converges_only_with_expanded_rename_scope():
    auth = authorization(allowed_changed_paths=("kept.py", "new.py", "old.py"))
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    _rename_pr(github)
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(auth, calls),
    )
    assert result.status == "converged"
    assert len(calls) == 1


def test_actions_runner_does_not_widen_raw_scope_to_cover_rename_source():
    auth = authorization(allowed_changed_paths=("kept.py", "new.py"))
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    _rename_pr(github)
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=converged_refresh(auth, calls),
    )
    assert result.status == "blocked"
    assert "scope.expanded" in result.reason_codes
    assert not calls


def test_missing_authorization_draft_lists_expanded_rename_scope():
    github = FakeGithub([])
    _rename_pr(github)
    calls = []
    result = run_branch_refresh_actions(
        trigger=replace(trigger(), trigger_comment_id=100), github_client=github,
        repository_root="/repo", invocation_id="actions:1:1", environment={},
        refresh_callable=converged_refresh(authorization(), calls),
    )
    assert result.status == "blocked" and result.reason_codes == ("authorization.absent",)
    assert not calls
    marker, payload = result.owner_approval_draft.split("\n")
    assert marker == AUTHORIZATION_MARKER
    assert json.loads(payload)["allowed_changed_paths"] == ["kept.py", "new.py", "old.py"]


def test_actions_runner_blocks_incomplete_file_list_and_missing_rename_source():
    for mutate in ("incomplete", "missing-source"):
        github = FakeGithub([])
        if mutate == "incomplete":
            github.repo.pr.changed_files = 3
            github.repo.pr.get_files = lambda: [
                SimpleNamespace(filename="new.py", status="renamed", previous_filename="old.py"),
                SimpleNamespace(filename="kept.py", status="modified"),
            ]
        else:
            github.repo.pr.changed_files = 1
            github.repo.pr.get_files = lambda: [
                SimpleNamespace(filename="new.py", status="renamed"),
            ]
        calls = []
        result = run_branch_refresh_actions(
            trigger=trigger(), github_client=github, repository_root="/repo",
            invocation_id="actions:1:1", environment={},
            refresh_callable=lambda **kwargs: calls.append(kwargs),
        )
        assert result.status == "blocked"
        assert result.reason_codes == ("actions.current-evidence-unavailable",)
        assert result.owner_approval_draft is None
        assert not calls


@pytest.mark.parametrize(("overrides", "succeeded"), [
    ({}, True),
    ({"final_current_proven": False}, False),
    ({"side_effects_performed": False}, False),
    ({"new_head_sha": HEAD, "validation_head_sha": HEAD}, False),
    ({"new_head_sha": "g" * 40, "validation_head_sha": "g" * 40}, False),
    ({"old_head_sha": "7" * 40}, False),
    ({"admitted_main_sha": "8" * 40}, False),
    ({"authorization_id": "unbound"}, False),
    ({"validation_head_sha": HEAD}, False),
    ({"validation_status": "green"}, False),
])
def test_published_receipt_separates_proven_write_from_failed_validation(overrides, succeeded):
    auth = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(auth))])
    calls = []
    baseline = converged_refresh(auth, calls)

    def refresh(**kwargs):
        return baseline(**kwargs) | {
            "status": "validation-failing",
            "validation_status": "failing",
            "reason_codes": ("branch.current-proven", "refresh.rebased"),
        } | overrides

    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={"GITHUB_TOKEN": "secret"},
        refresh_callable=refresh,
    )
    receipt = _published_receipt(github)
    assert result.status == receipt["terminal_status"] == "validation-failing"
    assert receipt["mutation_attempted"] is True
    assert receipt["mutation_succeeded"] is succeeded
    assert len(calls) == 1

@pytest.mark.parametrize("fault", [
    "none", "missing", "wrong-body", "wrong-target", "wrong-login", "wrong-account",
    "wrong-app", "edited", "wrong-readback-id", "read-error", "timeout-after-write",
])
def test_receipt_publication_requires_exact_independent_readback(fault):
    grant = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(grant))])
    issue = github.repo.issue
    changes = {
        "wrong-body": {"body": "unrelated"},
        "wrong-target": {"issue_url": f"https://api.github.com/repos/{REPO}/issues/1620"},
        "wrong-login": {"user": SimpleNamespace(id=41898282, login="other")},
        "wrong-account": {"user": SimpleNamespace(id=1, login="github-actions[bot]")},
        "wrong-app": {"performed_via_github_app": SimpleNamespace(id=1, slug="github-actions")},
        "edited": {"updated_at": datetime(2026, 9, 5, tzinfo=timezone.utc)},
    }
    issue.persist = lambda receipt: (
        None if fault == "missing" else SimpleNamespace(**(vars(receipt) | changes.get(fault, {})))
    )
    if fault == "wrong-readback-id":
        issue.read = lambda receipt: SimpleNamespace(**(vars(receipt) | {"id": 999}))
    if fault == "read-error":
        issue.read_error = TimeoutError()
    if fault == "timeout-after-write":
        issue.after_create_error = TimeoutError()
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={},
        refresh_callable=converged_refresh(grant, calls),
    )
    assert result.authorization_receipt_published is (fault == "none")
    assert result.authorization_receipt_comment_id == (100 if fault == "none" else None)
    assert result.status == ("converged" if fault == "none" else "needs-decision")
    assert result.mutation_count == 1 and result.side_effects_performed is True
    assert result.refresh_receipt["new_head_sha"] == "3" * 40
    assert issue.attempts == len(calls) == 1
    assert issue.readbacks == ([] if fault == "timeout-after-write" else [100])


def test_prior_canonical_actions_receipt_stops_reexecution_at_same_admitted_head():
    grant = authorization()
    github = FakeGithub([FakeComment(10, serialize_refresh_authorization_comment(grant))])
    calls = []
    args = dict(trigger=trigger(), github_client=github, repository_root="/repo",
                environment={}, refresh_callable=converged_refresh(grant, calls))

    assert run_branch_refresh_actions(**args, invocation_id="actions:1:1").status == "converged"
    repeated = run_branch_refresh_actions(**args, invocation_id="actions:2:1")
    assert repeated.status == "blocked"
    assert "authorization.prior-actions-receipt" in repeated.reason_codes
    assert github.repo.issue.attempts == len(calls) == 1


def test_incomplete_conversation_blocks_before_branch_or_receipt_write(monkeypatch):
    from scripts.agent_os_issue_labels import pr_branch_refresh_actions_runner as runner

    grant = authorization()
    github = FakeGithub([
        FakeComment(10, serialize_refresh_authorization_comment(grant)),
        FakeComment(11, "the source is known to be incomplete"),
    ])
    monkeypatch.setattr(runner, "MAX_COMMENTS", 1)
    calls = []
    result = run_branch_refresh_actions(
        trigger=trigger(), github_client=github, repository_root="/repo",
        invocation_id="actions:1:1", environment={}, refresh_callable=converged_refresh(grant, calls),
    )
    assert result.status == "blocked" and result.reason_codes == ("source.incomplete",)
    assert not calls and not github.repo.issue.attempts
