"""Tests for merge_applicability.py: dispatch-time applicability consumer.

Every authorization artifact is built through the canonical producers; the
fake GitHub surface is read-only. The consumer emits merge_authorized=true
only when every dispatch check passes AND the canonical evaluator returns
applicable for a typed MergeProposal; every negative case below must keep
merge_authorized false, and no case in this file performs a merge.
"""
from __future__ import annotations

import importlib.util
from dataclasses import replace
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import pytest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.agent_os_issue_acceptance import (  # noqa: E402
    MergeCheckEvidence,
    MergeReviewEvidence,
    record_merge_authorization_decision,
)
from scripts.agent_os_issue_acceptance.merge_authorization_source import (  # noqa: E402
    serialize_merge_authorization_comment,
)
from scripts.agent_os_issue_acceptance.merge_authorization import (  # noqa: E402
    build_merge_authorization_candidate_from_pr,
    changed_scope_fingerprint,
    pr_metadata_fingerprint,
)
from scripts import agent_os_aggregate_gate as _gate  # noqa: E402
from scripts.agent_os_issue_acceptance import merge_authorization as _mauth  # noqa: E402
from scripts.agent_os_issue_acceptance.merge_applicability import (  # noqa: E402
    evaluate_merge_dispatch_applicability,
    _unresolved_review_threads,
)

_HERE = Path(__file__).parent
_spec = importlib.util.spec_from_file_location("_tauth", _HERE / "test_merge_authorization.py")
_tauth = importlib.util.module_from_spec(_spec)
sys.modules["_tauth"] = _tauth
_spec.loader.exec_module(_tauth)

OWNER = "Blummer92"
REPO = "blummer92/agent-os"
PR_NUMBER = 630
HEAD = "a" * 40
BASE = "b" * 40
FILE_SHA = "c" * 40
NOW = "2026-07-26T15:00:00Z"
TITLE, BODY = "Merge the thing", "Body text"
BODY_SHA = sha256(BODY.encode("utf-8")).hexdigest()




ALLOWED_FILE = "scripts/agent_os_issue_acceptance/merge_authorization.py"


def _authorized_record(bundle, decision_at="2026-07-26T14:30:00Z",
                       expires_at="2026-07-26T15:30:00Z", **changes):
    scope = changed_scope_fingerprint([(ALLOWED_FILE, FILE_SHA)])
    values = dict(
        repository=REPO, pull_request_number=PR_NUMBER, head_sha=HEAD,
        base_branch="main", base_sha_or_evidence_id=BASE, draft=False,
        ready_for_review=True, proposed_merge_method="squash",
        changed_scope_fingerprint=scope,
        required_checks=(
            MergeCheckEvidence(
                context="CI", app_identity="github-actions",
                tested_sha=HEAD, evidence_id="", state="success"),
            MergeCheckEvidence(
                context="agent-os/authoritative-aggregate",
                app_identity=_mauth.AUTHORITATIVE_AGGREGATE_APP_IDENTITY,
                tested_sha=HEAD, evidence_id="", state="success"),
        ),
        review_evidence=MergeReviewEvidence(
            blocking_review_present=False, unresolved_conversation_count=0,
            exact_head_reviewed=True),
        evidence_id="", pr_title=TITLE, pr_body=BODY,
        pr_metadata_sha256=pr_metadata_fingerprint(TITLE, BODY),
        closure_admissions=(),
    )
    values.update(changes)
    evidence = _tauth._pr(bundle, **values)
    candidate = build_merge_authorization_candidate_from_pr(
        evidence,
        authorizer_id=OWNER, decision_id="merge-request",
        decision_at=decision_at, expires_at=expires_at,
    )
    return record_merge_authorization_decision(
        candidate, state=_tauth.MergeAuthorizationState.AUTHORIZED,
        decision_id="authz-decision", authorizer_id=OWNER,
        decision_at=decision_at,
    )


# ---------------------------------------------------------------- fakes
class _User:
    def __init__(self, login):
        self.login = login


class _Comment:
    def __init__(self, cid, body, author=OWNER):
        self.id = cid
        self.body = body
        self.user = _User(author)
        self.created_at = datetime(2026, 7, 26, 14, 50, tzinfo=timezone.utc)


class _File:
    def __init__(self, filename, sha):
        self.filename = filename
        self.sha = sha


class _CheckRun:
    def __init__(self, name, conclusion, app_slug="github-actions",
                 app_id=15368, run_id=100):
        self.name = name
        self.conclusion = conclusion
        self.app = type("App", (), {"slug": app_slug, "id": app_id})()
        self.id = run_id


# The authoritative aggregate's publisher and attempt binding come from the
# identity contract, so these fixtures hold in every cutover phase.
CURRENT_RUN, CURRENT_ATTEMPT = 7, 1


def _aggregate_publisher():
    return _gate.AUTHORITATIVE_PUBLISHER


class _Status:
    def __init__(self, context, state, creator=None, creator_id=None, status_id=100,
                 target_url=None):
        if creator is None:
            publisher = (_aggregate_publisher() if context == _gate.AUTHORITATIVE_STATUS_CONTEXT
                         else _gate.GITHUB_ACTIONS_PUBLISHER)
            creator, creator_id = publisher.login, publisher.user_id
        self.context = context
        self.state = state
        self.id = status_id
        self.target_url = target_url or _gate.attempt_url(REPO, CURRENT_RUN, CURRENT_ATTEMPT)
        self.creator = type("Creator", (), {
            "login": creator, "id": creator_id
        })()


class _Commit:
    def __init__(self, runs=(), statuses=()):
        self._runs = runs
        self._statuses = statuses

    def get_check_runs(self):
        return list(self._runs)

    def get_statuses(self):
        return list(self._statuses)


class _Review:
    def __init__(self, state, commit_id):
        self.state = state
        self.commit_id = commit_id


class _Label:
    def __init__(self, name):
        self.name = name


class _Ref:
    def __init__(self, ref, sha):
        self.ref = ref
        self.sha = sha


class _PR:
    def __init__(self, **changes):
        self.number = PR_NUMBER
        self.state = "open"
        self.draft = False
        self.merged = False
        self.mergeable = True
        self.title = TITLE
        self.body = BODY
        self.head = _Ref("feat", HEAD)
        self.base = _Ref("main", BASE)
        self._files = [_File(ALLOWED_FILE, FILE_SHA)]
        self._reviews = [_Review("APPROVED", HEAD)]
        self._labels = []
        self.__dict__.update(changes)

    def get_files(self):
        return list(self._files)

    def get_reviews(self):
        return list(self._reviews)

    def get_labels(self):
        return list(self._labels)

    @property
    def commits(self):
        """GitHub's true PR commit count (not capped like the listing)."""
        return self.__dict__.get("_true_commits", len(self._messages()))

    def _messages(self):
        return getattr(self, "_commit_messages", ("Implement the change",))

    def get_commits(self):
        return _Commits(self._messages(), head=self.head.sha)


class _Commits(list):
    """PyGithub PaginatedList shape: iterable plus ``totalCount``."""

    def __init__(self, messages, total=None, head=HEAD):
        super().__init__(
            SimpleNamespace(sha=head if index == len(messages) - 1 else f"{index + 1:040x}",
                            commit=SimpleNamespace(message=m))
            for index, m in enumerate(messages))
        self.totalCount = len(messages) if total is None else total


class _Issue:
    def __init__(self, comments):
        self._comments = comments

    def get_comments(self):
        return list(self._comments)


class _Owner:
    def __init__(self, login):
        self.login = login
        self.type = "User"


class _ValidationRun:
    def __init__(self, head):
        self.id, self.run_attempt = CURRENT_RUN, CURRENT_ATTEMPT
        self.head_sha, self.event, self.path = head, "pull_request", _gate.VALIDATION_WORKFLOW_PATH
        self.created_at, self.status, self.conclusion = "2026-07-26T14:00:00Z", "completed", "success"


class _ValidationWorkflow:
    def __init__(self, head):
        self._head = head

    def get_runs(self, head_sha, event):
        return [_ValidationRun(head_sha)] if head_sha == self._head else []


class _Repo:
    full_name = REPO

    def __init__(self, pr, comments, commit=None, include_aggregate=True):
        self.owner = _Owner(OWNER)
        self._pr = pr
        self._comments = comments
        self._commit = commit or _Commit(runs=[_CheckRun("CI", "success")])
        if include_aggregate:
            self._commit._statuses = [
                *_Commit(statuses=self._commit._statuses).get_statuses(),
                _Status("agent-os/authoritative-aggregate", "success"),
            ]

    def get_pull(self, number):
        assert number == PR_NUMBER
        return self._pr

    def get_issue(self, number):
        assert number == PR_NUMBER
        return _Issue(self._comments)

    def get_commit(self, sha):
        assert sha == self._pr.head.sha
        return self._commit

    def get_workflow(self, name):
        assert name == _gate.VALIDATION_WORKFLOW_PATH.rsplit("/", 1)[1]
        return _ValidationWorkflow(self._pr.head.sha)


class _Requester:
    def __init__(self, pages=None):
        self.pages = pages if pages is not None else [[{"isResolved": True}]]
        self.calls = []

    linked = ()

    def graphql_query(self, query, variables):
        if "closingIssuesReferences" in query:
            nodes = [{"number": n, "repository": {"nameWithOwner": r}} for r, n in self.linked]
            return {}, {"data": {"repository": {"pullRequest": {
                "closingIssuesReferences": {"totalCount": len(nodes), "nodes": nodes},
            }}}}
        self.calls.append(variables)
        index = 0 if variables["cursor"] is None else int(variables["cursor"])
        if index >= len(self.pages):
            raise ValueError("missing review-thread page")
        data = {
            "data": {"repository": {"pullRequest": {
                "reviewThreads": {
                    "nodes": self.pages[index],
                    "pageInfo": {
                        "hasNextPage": index < len(self.pages) - 1,
                        "endCursor": str(index + 1) if index < len(self.pages) - 1 else None,
                    },
                },
            }}},
        }
        return {}, data


class _Client:
    def __init__(self, repo, requester=None):
        self._repo = repo
        self.requester = requester or _Requester()

    def get_repo(self, name):
        assert name == REPO
        return self._repo


def _pending_for(record):
    pending = replace(
        record, authorization_revision="", revision_number=1,
        previous_revision=None, state=_tauth.MergeAuthorizationState.PENDING,
        decision_id="merge-request", reason_codes=(), details=(),
    )
    assert pending.authorization_revision == record.previous_revision
    return pending


def _comments_for(bundle, record, start=11):
    # Native 1.2 dispatch needs only the merge authorization chain;
    # planning approval/applicability/projection comments are not
    # consulted (#3734). `bundle` is accepted for call-site compatibility.
    return [
        _Comment(start, serialize_merge_authorization_comment(_pending_for(record))),
        _Comment(start + 1, serialize_merge_authorization_comment(record)),
    ]


def _transport(**changes):
    values = dict(
        status="accepted", reason="accepted-merge-admission-envelope",
        repository=REPO, issue_number=3463, comment_id=101, actor=OWNER,
        logical_trigger_id_or_none="issue-comment-trigger:" + "e" * 64,
        run_attempt=1,
        merge_admission_pr_number_or_none=PR_NUMBER,
        merge_admission_head_sha_or_none=HEAD,
        merge_admission_body_sha256_or_none=BODY_SHA,
        merge_admission_method_or_none="squash",
    )
    values.update(changes)
    return values


def _run(bundle=None, record=None, pr=None, comments=None, transport=None,
         evaluated_at=NOW, commit=None):
    bundle = bundle
    record = record or _authorized_record(bundle)
    pr = pr or _PR()
    comments = comments if comments is not None else _comments_for(bundle, record)
    client = _Client(_Repo(pr, comments, commit=commit))
    return evaluate_merge_dispatch_applicability(
        transport or _transport(), repository=REPO,
        github_client=client, evaluated_at=evaluated_at,
    )


# ---------------------------------------------------------------- tests
def test_all_verifiable_checks_pass_authorizes_via_canonical_applicability():
    receipt = _run()
    assert receipt["dispatch_checks_passed"] is True
    assert receipt["status"] == "awaiting-human-attestation"
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["human-origin-attestation-required"]
    assert receipt["verified"] == [
        "transport-and-record", "native-merge-record", "file-scope",
        "checks", "reviews", "review-threads", "closing-channels", "lifecycle-admission",
        "canonical-applicability",
    ]
    assert receipt["missing_interfaces"] == []
    assert receipt["canonical_applicability_evaluated"] is True
    canonical = receipt["canonical_applicability_result"]
    assert canonical is not None
    assert canonical["status"] == "applicable"
    assert canonical["merge_authorized"] is True
    assert canonical["changed_bindings"] == []
    assert canonical["reason_codes"] == []
    assert canonical["authorization_id"] == receipt["authorization_id"]
    assert receipt["expected_head_sha"] == HEAD
    assert receipt["authorization_expires_at"] is not None
    lifecycle = receipt["lifecycle_mutation_authorization"]
    assert lifecycle is not None
    assert lifecycle["expected_source_head"] == HEAD
    assert lifecycle["authorized_mutations"] == ["merge"]
    assert lifecycle["state"] == "authorized"


def test_merge_receipt_binds_exact_nonclosing_message_and_rejects_custom_text():
    from scripts.agent_os_issue_acceptance.merge_applicability import (
        require_bound_merge_message,
    )

    receipt = _run()
    bound = receipt["human_origin_attestation"]["binding"]
    expected = bound["merge_message"]
    assert expected == {
        "commit_title": f"Agent OS governed merge PR {PR_NUMBER}",
        "commit_message": f"Approved source head: {HEAD}",
    }
    require_bound_merge_message(receipt, **expected)
    for title, message in (
        (None, None),
        ("Fixes #999", expected["commit_message"]),
        (expected["commit_title"], "Closes #999"),
        (expected["commit_title"], None),
    ):
        with pytest.raises(ValueError, match="merge-message-not-admitted"):
            require_bound_merge_message(
                receipt, commit_title=title, commit_message=message,
            )
    with pytest.raises(ValueError, match="merge-message-admission-unverified"):
        require_bound_merge_message({**receipt, "status": "blocked"}, **expected)


def test_governed_native_executor_uses_only_exact_bound_message_after_human_card():
    from scripts.agent_os_issue_acceptance.governed_merge_executor import execute_governed_merge

    receipt = _run()
    merged, approval, refreshes = [], [], []
    def fresh():
        refreshes.append(True)
        return _run()
    def approve(bound):
        approval.append(bound)
        return True
    def merge(**kwargs):
        merged.append(kwargs)
        return {"merged": True, "sha": "d" * 40}

    result = execute_governed_merge(
        receipt, evaluate_current=fresh, request_human_approval=approve,
        native_merge=merge,
    )
    assert result["status"] == "merge-api-reported-success"
    assert result["merge_commit_sha"] == "d" * 40
    assert len(refreshes) == 2 and len(approval) == 1 and len(merged) == 1
    assert approval[0] == receipt["human_origin_attestation"]["binding"]
    assert merged[0] == {
        "repository_full_name": REPO, "pr_number": PR_NUMBER,
        "merge_method": "squash", "expected_head_sha": HEAD,
        "commit_title": f"Agent OS governed merge PR {PR_NUMBER}",
        "commit_message": f"Approved source head: {HEAD}",
    }


@pytest.mark.parametrize("approval", [False, None, "true", 1])
def test_governed_executor_refuses_missing_or_untrusted_human_card(approval):
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeBlocked, execute_governed_merge,
    )
    original = _run()
    merges = []
    with pytest.raises(GovernedMergeBlocked, match="human-approval-required"):
        execute_governed_merge(
            original, evaluate_current=lambda: _run(),
            request_human_approval=lambda _binding: approval,
            native_merge=lambda **kw: merges.append(kw),
        )
    assert merges == []


@pytest.mark.parametrize("field,value", [
    ("status", "blocked"),
    ("expected_head_sha", "f" * 40),
    ("authorization_id", "merge-authorization:" + "f" * 64),
    ("merge_authorized", True),
])
def test_governed_executor_refuses_mutated_receipt_before_human_card(field, value):
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeBlocked, execute_governed_merge,
    )
    old = {**_run(), field: value}
    calls = []
    with pytest.raises(GovernedMergeBlocked):
        execute_governed_merge(
            old, evaluate_current=lambda: _run(),
            request_human_approval=lambda binding: calls.append(binding) or True,
            native_merge=lambda **kw: calls.append(kw),
        )
    assert calls == []


@pytest.mark.parametrize("base_sha", ["g" * 40, "A" * 40, " " * 40])
def test_governed_executor_rejects_non_hex_observed_base_sha(base_sha):
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeBlocked, execute_governed_merge,
    )
    from copy import deepcopy
    # The human-approval binding and the current evaluation both carry the
    # same malformed base, so no equality check can refuse it: only the
    # executor's own lowercase-hex check stands between it and the merge.
    old = deepcopy(_run())
    old["observed_base_sha"] = base_sha
    old["human_origin_attestation"]["binding"]["base_sha"] = base_sha
    calls = []
    with pytest.raises(GovernedMergeBlocked, match="merge-executor-binding-invalid"):
        execute_governed_merge(
            old, evaluate_current=lambda: dict(old),
            request_human_approval=lambda binding: calls.append(binding) or True,
            native_merge=lambda **kw: calls.append(kw),
        )
    assert calls == []


def test_governed_executor_rechecks_head_and_scope_after_human_approval():
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeBlocked, execute_governed_merge,
    )
    original = _run()
    reads, merges = [], []
    def live():
        reads.append(True)
        if len(reads) == 1:
            return _run()
        changed = _run()
        return {**changed, "observed_head_sha": "f" * 40}
    with pytest.raises(GovernedMergeBlocked):
        execute_governed_merge(
            original, evaluate_current=live,
            request_human_approval=lambda _binding: True,
            native_merge=lambda **kw: merges.append(kw),
        )
    assert len(reads) == 2 and merges == []


def test_governed_executor_rejects_unbound_custom_message_and_rebase():
    from copy import deepcopy
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeBlocked, execute_governed_merge,
    )
    original = _run()
    for kind in ("closing-title", "closing-message", "rebase"):
        changed = deepcopy(original)
        bound = changed["human_origin_attestation"]["binding"]
        if kind == "closing-title":
            bound["merge_message"]["commit_title"] = "Fixes #9999"
        elif kind == "closing-message":
            bound["merge_message"]["commit_message"] = "Closes #9999"
        else:
            changed["expected_method"] = "rebase"
            bound["merge_method"] = "rebase"
        calls = []
        with pytest.raises(GovernedMergeBlocked):
            execute_governed_merge(
                changed, evaluate_current=lambda: _run(),
                request_human_approval=lambda binding: calls.append(binding) or True,
                native_merge=lambda **kw: calls.append(kw),
            )
        assert calls == []


@pytest.mark.parametrize("reported_sha", [
    "z" * 40, "A" * 40, "short", None, True, "d" * 39 + "g",
])
def test_governed_executor_rejects_malformed_native_merge_sha(reported_sha):
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeUnconfirmed, execute_governed_merge,
    )
    invocations = []
    def merge(**kwargs):
        invocations.append(kwargs)
        return {"merged": True, "sha": reported_sha}
    with pytest.raises(GovernedMergeUnconfirmed, match="merge-executor-native-unconfirmed"):
        execute_governed_merge(
            _run(), evaluate_current=lambda: _run(),
            request_human_approval=lambda _binding: True,
            native_merge=merge,
        )
    assert len(invocations) == 1
    assert invocations[0]["commit_message"] == f"Approved source head: {HEAD}"


@pytest.mark.parametrize("outcome", ["timeout", "rejected"])
def test_governed_executor_never_retries_ambiguous_merge(outcome):
    from scripts.agent_os_issue_acceptance.governed_merge_executor import (
        GovernedMergeUnconfirmed, execute_governed_merge,
    )
    calls = []
    def native(**kwargs):
        calls.append(kwargs)
        if outcome == "timeout":
            raise TimeoutError("response may have been lost")
        return {"merged": False}
    with pytest.raises(GovernedMergeUnconfirmed):
        execute_governed_merge(
            _run(), evaluate_current=lambda: _run(),
            request_human_approval=lambda _binding: True,
            native_merge=native,
        )
    assert len(calls) == 1


def test_wrong_merge_method_blocked():
    receipt = _run(transport=_transport(merge_admission_method_or_none="merge"))
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]


def test_base_not_main_blocked():
    receipt = _run(pr=_PR(base=_Ref("dev", BASE)))
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]
    assert "base-not-main" in receipt["reason_codes"]


def test_non_mergeable_protected_target_blocked():
    receipt = _run(pr=_PR(mergeable=False))
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert "pr-mergeability-not-clean" in receipt["reason_codes"]


class _BrokenClient:
    def get_repo(self, name):
        raise RuntimeError("provider unavailable")


def test_provider_error_fails_closed():
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=_BrokenClient(),
        evaluated_at=NOW,
    )
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    # _receipt sorts reason codes.
    assert receipt["reason_codes"] == [
        "canonical-github-evidence-unavailable",
        "merge-dispatch-blocked-by-admission",
    ]


def test_unauthorized_closing_reference_body_change_blocked():
    # A record built for the clean body cannot be reused after the live
    # body gains an unauthorized closing reference: the admission layer
    # already blocks on the metadata binding drift, before any canonical
    # step. The canonical evaluator independently refuses the same drift
    # (see test_merge_proposal.test_unauthorized_closing_reference_and_dual_claim_block).
    bundle = None
    body = "Fixes #999"
    receipt = _run(
        bundle=bundle, pr=_PR(body=body),
        transport=_transport(
            merge_admission_body_sha256_or_none=sha256(body.encode("utf-8")).hexdigest()
        ),
    )
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]
    assert "pull-request.metadata-changed" in receipt["reason_codes"]


def test_changed_head_blocked_at_admission_layer():
    receipt = _run(pr=_PR(head=_Ref("refs/heads/feat", "f" * 40)))
    assert receipt["dispatch_checks_passed"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]
    assert "stale-head" in receipt["reason_codes"]


def test_expired_authorization_blocked():
    # The canonical producer forbids an authorization that outlives its
    # approval, so expiry is exercised at the authorization layer: both the
    # record and its approval are past expiry at evaluation time.
    bundle = None  # native 1.2: record expiry alone governs
    record = _authorized_record(
        bundle, decision_at="2026-07-26T14:30:00Z",
        expires_at="2026-07-26T14:44:00Z",
    )
    receipt = _run(bundle=bundle, record=record, evaluated_at="2026-07-26T15:00:00Z")
    assert receipt["dispatch_checks_passed"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]
    assert "authorization.expired" in receipt["reason_codes"]


def test_planning_approval_artifacts_are_not_required_for_v2():
    bundle = None
    record = _authorized_record(bundle)
    comments = [
        _Comment(10, serialize_merge_authorization_comment(_pending_for(record))),
        _Comment(11, serialize_merge_authorization_comment(record)),
    ]
    receipt = _run(bundle=bundle, record=record, comments=comments)
    assert receipt["dispatch_checks_passed"] is True
    assert receipt["status"] == "awaiting-human-attestation"
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["human-origin-attestation-required"]


def test_foreign_planning_approval_is_not_merge_authority():
    bundle = None
    other = None
    record = _authorized_record(bundle)
    comments = _comments_for(other, record)
    receipt = _run(bundle=other, record=record, comments=comments)
    assert receipt["dispatch_checks_passed"] is True
    assert receipt["status"] == "awaiting-human-attestation"
    assert receipt["merge_authorized"] is False


def test_failed_check_blocked():
    commit = _Commit(runs=[_CheckRun("CI", "failure")])
    receipt = _run(commit=commit)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_success_status_cannot_mask_failing_check_run():
    commit = _Commit(runs=[_CheckRun("CI", "failure")],
                    statuses=[_Status("CI", "success")])
    receipt = _run(commit=commit)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_failing_status_cannot_be_masked_by_success_run():
    commit = _Commit(runs=[_CheckRun("CI", "success")],
                    statuses=[_Status("CI", "failure")])
    receipt = _run(commit=commit)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_pending_duplicate_means_not_success():
    commit = _Commit(runs=[_CheckRun("CI", "success")],
                    statuses=[_Status("CI", "pending")])
    receipt = _run(commit=commit)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_skipped_run_cannot_ride_success_status():
    commit = _Commit(runs=[_CheckRun("CI", "skipped")],
                    statuses=[_Status("CI", "success")])
    receipt = _run(commit=commit)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_neutral_run_cannot_ride_success_status():
    commit = _Commit(runs=[_CheckRun("CI", "success")],
                    statuses=[_Status("CI", "success")],
                    )
    # control: all-success still passes (neutral added below instead)
    assert _run(commit=commit)["dispatch_checks_passed"] is True
    mixed = _Commit(runs=[_CheckRun("CI", "neutral")],
                   statuses=[_Status("CI", "success")])
    receipt = _run(commit=mixed)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.changed"]


def test_missing_required_check_blocked():
    receipt = _run(commit=_Commit(runs=[]))
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["checks.missing"]


def test_blocking_review_blocked():
    pr = _PR(_reviews=[_Review("CHANGES_REQUESTED", HEAD)])
    receipt = _run(pr=pr)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["review.changed"]


def test_missing_head_approval_not_blocking():
    # #3463 reviewer correction: APPROVED-at-head state is recorded,
    # not gated. A COMMENTED-only review set (no APPROVED review at the
    # head) must not block dispatch when no review is blocking and no
    # thread is unresolved; owner approval is the execution-time card
    # tap, not a review record.
    pr = _PR(_reviews=[_Review("COMMENTED", HEAD)])
    receipt = _run(pr=pr)
    assert receipt["dispatch_checks_passed"] is True
    assert receipt["status"] == "awaiting-human-attestation"
    canonical = receipt["canonical_applicability_result"]
    assert canonical["status"] == "applicable"
    assert canonical["changed_bindings"] == []
    assert canonical["reason_codes"] == []


def test_draft_drift_blocked():
    receipt = _run(pr=_PR(draft=True))
    assert receipt["dispatch_checks_passed"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]


def test_invalidated_record_blocks_replay():
    bundle = None
    record = _authorized_record(bundle)
    invalidated = _tauth.record_merge_authorization_decision(
        record, state=_tauth.MergeAuthorizationState.INVALIDATED,
        decision_id="invalidate", authorizer_id="repository-owner",
        decision_at="2026-07-26T15:00:00Z",
        reason_codes=("authorization.revoked",),
    )
    # Include the pending and authorized predecessors, then the terminal
    # invalidation. A terminal record cannot stand alone as a valid chain.
    comments = _comments_for(bundle, record)
    comments.append(_Comment(16, serialize_merge_authorization_comment(invalidated)))
    receipt = _run(bundle=bundle, record=invalidated, comments=comments)
    assert receipt["dispatch_checks_passed"] is False
    assert "merge-dispatch-blocked-by-admission" in receipt["reason_codes"]


def test_unauthorized_actor_blocked():
    receipt = _run(transport=_transport(actor="mallory"))
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["lifecycle.actor-not-owner"]


def test_q04_owner_provenance_with_valid_owner_trigger():
    # Q04: the transport actor is the legitimate owner and the comment
    # chain is owner-authored, so no earlier actor guard may fire. Only
    # the record's authorizer_id is forged (mallory, not the repo owner).
    # The forged record is built through the canonical producers: a
    # pending revision with the forged authorizer, then the AUTHORIZED
    # decision with the same forged authorizer, so the chain, binding,
    # expiry, schema, and comment authorship all stay valid and the
    # owner-provenance guard is the first check that may reject it.
    # Replacing authorizer_id on an already-authorized record is not
    # used: its content-derived revision hash would no longer match.
    bundle = None
    original = _authorized_record(bundle)
    pending = replace(
        _pending_for(original), authorizer_id="mallory",
        authorization_revision="",
    )
    forged = record_merge_authorization_decision(
        pending, state=_tauth.MergeAuthorizationState.AUTHORIZED,
        decision_id="authz-decision", authorizer_id="mallory",
        decision_at=pending.decision_at,
    )
    assert forged.authorizer_id == "mallory"
    assert forged.authorizer_id != OWNER
    receipt = _run(bundle=bundle, record=forged)
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["authorization.owner-provenance-mismatch"]


def test_scope_expansion_blocked():
    pr = _PR(_files=[_File(ALLOWED_FILE, FILE_SHA), _File("evil.py", "f" * 40)])
    receipt = _run(pr=pr)
    assert receipt["dispatch_checks_passed"] is False
    assert "contract.scope-changed" in receipt["reason_codes"]


def test_malformed_clock_fails_closed():
    receipt = _run(evaluated_at="not-a-timestamp")
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["reason_codes"] == ["evaluator-clock-malformed"]


def test_repeated_evaluation_is_idempotent():
    first = _run()
    second = _run()
    assert first["dispatch_checks_passed"] is True
    assert first["receipt_id"] == second["receipt_id"]
    assert first["reason_codes"] == second["reason_codes"]



# Security regression checks: absence of positive review-thread evidence is
# never equivalent to zero unresolved threads.
def test_missing_graphql_review_thread_capability_fails_closed():
    class _RestOnlyClient:
        def __init__(self, repo):
            self._repo = repo

        def get_repo(self, name):
            return self._repo

    bundle = None
    record = _authorized_record(bundle)
    client = _RestOnlyClient(_Repo(_PR(), _comments_for(bundle, record)))
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["review.threads-unverifiable"]


def test_unresolved_thread_blocks_even_with_approved_head():
    bundle = None
    record = _authorized_record(bundle)
    client = _Client(
        _Repo(_PR(), _comments_for(bundle, record)),
        requester=_Requester([[{"isResolved": False}]]),
    )
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["review.unresolved"]


def test_review_threads_use_every_page():
    requester = _Requester([
        [{"isResolved": True}],
        [{"isResolved": False}, {"isResolved": True}],
    ])
    client = _Client(_Repo(_PR(), []), requester=requester)
    assert _unresolved_review_threads(client, REPO, PR_NUMBER) == 1
    assert [call["cursor"] for call in requester.calls] == [None, "1"]


@pytest.mark.parametrize("invalid_page", [
    [{"isResolved": "false"}],
    [None],
    [{"unexpected": True}],
])
def test_malformed_review_thread_page_fails_closed(invalid_page):
    client = _Client(_Repo(_PR(), []), requester=_Requester([invalid_page]))
    with pytest.raises(ValueError):
        _unresolved_review_threads(client, REPO, PR_NUMBER)


@pytest.mark.parametrize(
    "malformed_second_page",
    [
        [{"isResolved": "false"}],
        [None],
        [{"unexpected": True}],
    ],
)
def test_deep_d04_malformed_second_review_thread_page_blocks_dispatch(malformed_second_page):
    """Ledger DEEP-D04: later-page corruption is not zero unresolved threads.

    The first page is well formed and contains only resolved threads; a
    malformed second page must fail closed at the real dispatch consumer,
    not merely raise when the pagination helper is called independently.
    """
    record = _authorized_record(None)
    requester = _Requester([
        [{"isResolved": True}],
        malformed_second_page,
    ])
    client = _Client(
        _Repo(_PR(), _comments_for(None, record)),
        requester=requester,
    )
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO,
        github_client=client, evaluated_at=NOW,
    )
    assert [call["cursor"] for call in requester.calls] == [None, "1"]
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["review.threads-unverifiable"]


def test_forbidden_path_rechecked_even_when_authorized_fingerprint_matches():
    bundle = None
    original = _authorized_record(bundle)
    # The record is content-addressed and trusted, but its own forbidden
    # contract was not enforced at admission time. Current scope did not drift.
    forbidden_binding = replace(original.binding, forbidden_paths=("scripts/*",))
    pending = replace(
        _pending_for(original), binding=forbidden_binding,
        authorization_id="", authorization_revision="",
    )
    record = record_merge_authorization_decision(
        pending, state=_tauth.MergeAuthorizationState.AUTHORIZED,
        decision_id="authz-decision", authorizer_id=OWNER,
        decision_at=pending.decision_at,
    )
    comments = _comments_for(bundle, record)
    client = _Client(_Repo(_PR(), comments))
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    assert "contract.forbidden-paths-changed" in receipt["reason_codes"]


class TestChangedScopeFingerprint:
    def test_deterministic_and_order_independent(self):
        left = changed_scope_fingerprint([("b.py", "a" * 40), ("a.py", "b" * 40)])
        right = changed_scope_fingerprint([("a.py", "b" * 40), ("b.py", "a" * 40)])
        assert left == right and len(left) == 64

    def test_sensitive_to_path_and_sha(self):
        base = changed_scope_fingerprint([("a.py", "b" * 40)])
        assert changed_scope_fingerprint([("a.py", "c" * 40)]) != base
        assert changed_scope_fingerprint([("z.py", "b" * 40)]) != base

    def test_empty_rejected(self):
        with pytest.raises(ValueError):
            changed_scope_fingerprint([])


# Native schema 1.2 adversarial checks: the old source only checked names.
def test_correct_context_from_wrong_app_is_not_authority():
    receipt = _run(commit=_Commit(
        runs=[_CheckRun("CI", "success", app_slug="untrusted-app")]))
    assert receipt["merge_authorized"] is False
    assert "checks.publisher-unverifiable" in receipt["reason_codes"]


def test_forged_aggregate_commit_status_is_not_authority():
    bundle = None
    record = _authorized_record(bundle)
    commit = _Commit(
        runs=[_CheckRun("CI", "success")],
        statuses=[_Status("agent-os/authoritative-aggregate", "success",
                          creator="mallory", creator_id=999)],
    )
    client = _Client(_Repo(_PR(), _comments_for(bundle, record),
                           commit=commit, include_aggregate=False))
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    # Filtered by source before selection: a forged aggregate is invisible,
    # so the trusted aggregate is simply missing.
    assert "checks.missing" in receipt["reason_codes"]


def test_missing_live_aggregate_blocks():
    bundle = None
    record = _authorized_record(bundle)
    client = _Client(_Repo(
        _PR(), _comments_for(bundle, record),
        commit=_Commit(runs=[_CheckRun("CI", "success")]),
        include_aggregate=False,
    ))
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    assert "checks.missing" in receipt["reason_codes"]


def test_latest_commit_status_overrides_old_failure():
    from scripts.agent_os_issue_acceptance.merge_applicability import _latest_evidence
    commit = _Commit(statuses=[
        _Status("agent-os/authoritative-aggregate", "success", status_id=3),
        _Status("agent-os/authoritative-aggregate", "failure", status_id=2),
    ])
    assert _latest_evidence(commit)["agent-os/authoritative-aggregate"] == (
        "success", _mauth.AUTHORITATIVE_AGGREGATE_APP_IDENTITY, True,
    )


def test_latest_commit_status_failure_overrides_old_success():
    from scripts.agent_os_issue_acceptance.merge_applicability import _latest_evidence
    commit = _Commit(statuses=[
        _Status("agent-os/authoritative-aggregate", "failure", status_id=3),
        _Status("agent-os/authoritative-aggregate", "success", status_id=2),
    ])
    assert _latest_evidence(commit)["agent-os/authoritative-aggregate"][0] == "failure"


def test_extra_authorized_allowlist_paths_are_not_drift():
    from dataclasses import replace
    bundle = None
    original = _authorized_record(bundle)
    binding = replace(original.binding, allowed_files=(
        ALLOWED_FILE, "scripts/also-authorized.py",
    ))
    pending = replace(
        _pending_for(original), binding=binding,
        authorization_id="", authorization_revision="",
    )
    record = record_merge_authorization_decision(
        pending, state=_tauth.MergeAuthorizationState.AUTHORIZED,
        decision_id="authz-decision", authorizer_id=OWNER,
        decision_at=pending.decision_at,
    )
    receipt = _run(bundle=bundle, record=record)
    assert receipt["status"] == "awaiting-human-attestation"
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["human-origin-attestation-required"]


def test_missing_publisher_fails_closed():
    receipt = _run(commit=_Commit(
        runs=[_CheckRun("CI", "success", app_slug=None)]))
    assert receipt["merge_authorized"] is False
    assert "checks.publisher-unverifiable" in receipt["reason_codes"]


# ---------------------------------------------------------------------------
# 2026-10-29 finish campaign (Workstream B2): duplicate check-run ordering.
#
# The pre-existing file tested latest *commit-status* ordering and single
# check-run vs status combinations, but never multiple check runs sharing
# one context. _latest_evidence selects by check-run ID (max wins, ties or
# missing IDs collapse to "unknown"), never by list position. Each case
# below is run in both API iteration orders where order could matter, so a
# last-element-wins mutant is detected by the reversed-order case.
# ---------------------------------------------------------------------------


def _duplicate_check_runs(runs):
    from scripts.agent_os_issue_acceptance.merge_applicability import (
        _latest_evidence,
    )

    return _latest_evidence(_Commit(runs=runs))


@pytest.mark.parametrize(
    "runs",
    [
        [_CheckRun("CI", "failure", run_id=10), _CheckRun("CI", "success", run_id=20)],
        [_CheckRun("CI", "success", run_id=20), _CheckRun("CI", "failure", run_id=10)],
    ],
)
def test_duplicate_check_runs_newer_success_wins_regardless_of_order(runs):
    assert _duplicate_check_runs(runs)["CI"] == ("success", "github-actions", False)


@pytest.mark.parametrize(
    "runs",
    [
        [_CheckRun("CI", "success", run_id=10), _CheckRun("CI", "failure", run_id=20)],
        [_CheckRun("CI", "failure", run_id=20), _CheckRun("CI", "success", run_id=10)],
    ],
)
def test_duplicate_check_runs_newer_failure_wins_regardless_of_order(runs):
    assert _duplicate_check_runs(runs)["CI"] == ("failure", "github-actions", False)


def test_duplicate_check_runs_skipped_and_pending_do_not_mask_latest():
    assert _duplicate_check_runs(
        [_CheckRun("CI", "skipped", run_id=10), _CheckRun("CI", "success", run_id=20)]
    )["CI"][0] == "success"
    assert _duplicate_check_runs(
        [_CheckRun("CI", "success", run_id=10), _CheckRun("CI", "skipped", run_id=20)]
    )["CI"][0] == "skipped"
    assert _duplicate_check_runs(
        [_CheckRun("CI", "success", run_id=10), _CheckRun("CI", None, run_id=20)]
    )["CI"][0] == "pending"


def test_duplicate_check_runs_missing_or_equal_ids_are_unknown_not_success():
    assert _duplicate_check_runs(
        [_CheckRun("CI", "success", run_id=None), _CheckRun("CI", "failure", run_id=None)]
    )["CI"][0] == "unknown"
    assert _duplicate_check_runs(
        [_CheckRun("CI", "success", run_id=20), _CheckRun("CI", "failure", run_id=20)]
    )["CI"][0] == "unknown"
    assert _duplicate_check_runs(
        [_CheckRun("CI", "success", run_id=None), _CheckRun("CI", "failure", run_id=20)]
    )["CI"][0] == "unknown"


def test_duplicate_check_runs_newer_success_from_other_publisher_is_recorded():
    result = _duplicate_check_runs(
        [
            _CheckRun("CI", "failure", run_id=10),
            _CheckRun("CI", "success", app_slug="other-app", app_id=999, run_id=20),
        ]
    )["CI"]
    assert result == ("success", "other-app", False)


def test_duplicate_check_runs_run_status_publisher_disagreement_is_unknown():
    from scripts.agent_os_issue_acceptance.merge_applicability import (
        _latest_evidence,
    )

    commit = _Commit(
        runs=[_CheckRun("CI", "success", run_id=20)],
        statuses=[_Status("CI", "success", creator="other[bot]", creator_id=1)],
    )
    assert _latest_evidence(commit)["CI"][0] == "unknown"


@pytest.mark.parametrize(
    "runs",
    [
        [_CheckRun("CI", "failure", run_id=10), _CheckRun("CI", "success", run_id=20)],
        [_CheckRun("CI", "success", run_id=20), _CheckRun("CI", "failure", run_id=10)],
    ],
)
def test_duplicate_check_runs_downstream_dispatch_uses_latest_success(runs):
    receipt = _run(commit=_Commit(runs=runs))
    assert receipt["dispatch_checks_passed"] is True
    assert receipt["status"] == "awaiting-human-attestation"
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["human-origin-attestation-required"]


def test_duplicate_check_runs_downstream_dispatch_blocks_latest_failure():
    receipt = _run(
        commit=_Commit(
            runs=[
                _CheckRun("CI", "success", run_id=10),
                _CheckRun("CI", "failure", run_id=20),
            ]
        )
    )
    assert receipt["dispatch_checks_passed"] is False
    assert receipt["merge_authorized"] is False
    assert "checks.changed" in receipt["reason_codes"]


# ------------------------------------------- commit / linked closing channels
@pytest.mark.parametrize("message", [
    "Fix parser\n\nCloses #2772",
    "fixes Blummer92/agent-os#2772",
    "Resolve https://github.com/Blummer92/agent-os/issues/2772 here",
])
def test_commit_message_closing_keyword_blocks_dispatch(message):
    """Squash/merge/rebase all land commit text on main; GitHub closes from it."""
    receipt = _run(pr=_PR(_commit_messages=("Prepare", message)))
    assert receipt["merge_authorized"] is False
    assert "pull-request.unauthorized-closing-reference" in receipt["reason_codes"]


def test_manually_linked_issue_blocks_dispatch():
    record = _authorized_record(None)
    requester = _Requester()
    requester.linked = (("Blummer92/agent-os", 2772),)
    client = _Client(_Repo(_PR(), _comments_for(None, record)), requester=requester)
    receipt = evaluate_merge_dispatch_applicability(
        _transport(), repository=REPO, github_client=client, evaluated_at=NOW,
    )
    assert receipt["merge_authorized"] is False
    assert "pull-request.unauthorized-closing-reference" in receipt["reason_codes"]


@pytest.mark.parametrize("total", [251, 3])
def test_unbounded_or_partial_commit_listing_never_proves_no_closing_keyword(total):
    class _Partial(_PR):
        def get_commits(self):
            return _Commits(("one", "two"), total=total)
    receipt = _run(pr=_Partial())
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["pull-request.closing-channels-unverified"]


@pytest.mark.parametrize("case", ["capped-listing", "true-count-over-bound", "stale-head",
                                  "missing-true-count"])
def test_capped_or_stale_commit_listing_never_proves_no_closing_keyword(case):
    # GitHub lists at most 250 PR commits and reports that capped count.
    listed = tuple(f"commit {n}" for n in range(250))
    if case == "capped-listing":
        pr = _PR(_commit_messages=listed, _true_commits=300)
    elif case == "true-count-over-bound":
        pr = _PR(_commit_messages=listed + ("one more",), _true_commits=251)
    elif case == "stale-head":
        class _Stale(_PR):
            def get_commits(self):
                return _Commits(self._messages(), head="f" * 40)
        pr = _Stale()
    else:
        pr = _PR(_true_commits=None)
    receipt = _run(pr=pr)
    assert receipt["merge_authorized"] is False
    assert receipt["reason_codes"] == ["pull-request.closing-channels-unverified"]


def test_non_closing_commit_messages_keep_dispatch_admissible():
    receipt = _run(pr=_PR(_commit_messages=("Part of #2772", "Refs #2772")))
    assert receipt["status"] == "awaiting-human-attestation"
